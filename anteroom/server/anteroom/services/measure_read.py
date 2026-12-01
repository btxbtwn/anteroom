"""Read garment measurements from photos with yardsticks laid on the item.

The reading method is the measure-this skill's: its script finds each yardstick and
cuts enlarged tiles along it, the photo model reads the tiles twice without seeing the
other read, and only measurements whose two reads agree within a quarter inch come
back. The rest come back empty with the reason, for the seller to measure by hand.
Nothing here writes to a listing; the seller confirms what the bulk upload shows.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import re
import sys
import tempfile
import threading
from functools import lru_cache
from pathlib import Path
from types import ModuleType

from anteroom.config import skills_dir
from anteroom.services import image_decode

log = logging.getLogger(__name__)

MAX_RULER_PHOTOS = 3  # pants take two; a third covers a sleeve shot
WOOD_SHARE = 0.008  # single narrow folding rulers cover ~1% of a full-garment shot
TILES_PER_MEASURE = 2  # the locate step picks at most this many
MAX_TILES_SHOWN = 4  # the read step also sees their neighbours, as a reader scanning along the stick would

# A bulk read asks for every item at once. Searching an item's full-size photos holds
# several decoded copies of each in memory, so only this many searches run together in
# a process; the model calls, which take most of the time, are not limited.
PHOTO_SEARCHES_AT_ONCE = 2
_photo_searches = threading.BoundedSemaphore(PHOTO_SEARCHES_AT_ONCE)

# Skill measurement keys -> the bulk upload's field keys (garmentMeasurements.ts).
FIELD_KEYS = {"pit_to_pit": "pitToPit", "leg_opening": "legOpening"}


@lru_cache(maxsize=1)
def ruler() -> ModuleType:
    path = skills_dir() / "measure-this" / "scripts" / "ruler.py"
    spec = importlib.util.spec_from_file_location("measure_this_ruler", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise RuntimeError(f"The measure-this skill is missing at {path}.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up while the class is built
    try:
        spec.loader.exec_module(module)
    except ImportError as exc:
        sys.modules.pop(spec.name, None)
        raise RuntimeError(f"Reading measurements is not available in this build: {exc}") from exc
    return module


@lru_cache(maxsize=1)
def reading_rules() -> str:
    """The skill's photo protocol and reading steps, so Studio reads the way the skill says."""
    text = (skills_dir() / "measure-this" / "SKILL.md").read_text(encoding="utf-8")
    start = text.index("## Photo protocol")
    end = text.index("### 4.")
    rules = text[start:end]
    # Step 1 is the script, which Studio has already run.
    return re.sub(r"### 1\. Cut crops[\s\S]*?(?=### 2\.)", "", rules).strip()


def _has_wood(path: Path) -> bool:
    try:
        image, _size = image_decode.decode(path.read_bytes(), max_side=160)
        image = image.convert("RGB")
    except Exception:
        return False
    module = ruler()
    mask_fn = getattr(module, "any_wood_mask", module.wood_mask)
    return float(mask_fn(image).mean()) > WOOD_SHARE


def _search_photos(paths: list[Path], out: Path) -> list[dict]:
    with _photo_searches:
        return find_ruler_photos(paths, out)


def reader_name(provider) -> str:
    """The provider and photo model that read, for the server log only.

    Sellers see neutral notes ("Filled from photos"): a model name in a note
    reads as part of the listing and was being copied into it.
    """
    from anteroom.services.provider_deadlines import provider_label

    label = provider_label(getattr(provider, "name", None))
    model = getattr(provider, "vision_model", None)
    return f"{label} ({model})" if isinstance(model, str) and model else label


def find_ruler_photos(paths: list[Path], out: Path) -> list[dict]:
    """Crops for each photo with one or more yardsticks on it, in upload order."""
    module = ruler()
    matches: list[tuple[int, float, Path, object, list]] = []
    for index, path in enumerate(paths):
        if not _has_wood(path):
            continue
        try:
            image, _size = image_decode.decode(path.read_bytes(), max_side=module.MAX_SIDE)
            image = image.convert("RGB")
            sticks = module.find_sticks(image)
        except Exception:
            log.exception("could not search %s for yardsticks", path.name)
            continue
        if not sticks:
            continue
        confidence = sum(float(getattr(s, "score", 0.0)) for s in sticks)
        matches.append((index, confidence, path, image, sticks))
        if len(matches) > MAX_RULER_PHOTOS:
            # Stable sort keeps the earlier upload when confidence ties.
            matches.sort(key=lambda item: item[1], reverse=True)
            matches.pop()
    matches.sort(key=lambda item: item[0])
    found: list[dict] = []
    for _index, _confidence, path, image, sticks in matches:
        number = len(found) + 1
        lines = [",".join(str(round(v)) for v in (s.x1, s.y1, s.x2, s.y2, s.width)) for s in sticks]
        report = module.crop(path, out / str(number), lines, set(), image=image)
        report["number"] = number
        found.append(report)
    return found


def image_part(url: str) -> dict:
    return {"type": "image_url", "image_url": {"url": url}}


def _json_object(text: str) -> dict | None:
    candidates = re.findall(r"```(?:json)?\s*([\s\S]*?)```", text or "", re.I)
    if match := re.search(r"\{[\s\S]*\}", text or ""):
        candidates.append(match.group())
    for raw in candidates:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


async def ask_vision_json(provider, system: str, parts: list[dict]) -> dict:
    """One photo-model answer, as the JSON object in it (empty when it gave none)."""
    from anteroom.providers.xiaomi_mimo import unpack_stream_item

    messages = [{"role": "system", "content": system}, {"role": "user", "content": parts}]
    text = []
    async for item in provider.vision_chat(messages):
        kind, piece = unpack_stream_item(item)
        if kind == "content" and piece:
            text.append(piece)
    return _json_object("".join(text)) or {}


def _int_value(value: object) -> int | None:
    """Parse a positive integer photo/tile index, tolerating strings like '01'."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isascii() and text.isdigit():
            try:
                return int(text)
            except ValueError:
                return None
    return None


def _stick_name(value: object) -> str | None:
    """Normalize a stick identifier such as 'A', 'a', or 'Stick A'."""
    if not isinstance(value, str):
        return None
    text = re.sub(r"^stick\s+", "", value.strip(), flags=re.IGNORECASE).strip()
    return text.upper() or None


async def _read_once(provider, photos: list[dict], garment: str, measures: list[str]) -> dict:
    """One independent read: find where each measurement ends, then read those tiles."""
    from anteroom.providers.xiaomi_mimo import encode_images

    rules = reading_rules()
    wanted = ", ".join(measures)
    locate_parts: list[dict] = [{"type": "text", "text": f"Garment: {garment}. Measurements to read: {wanted}."}]
    for photo in photos:
        overview = await encode_images([photo["overview"]], 1200)
        locate_parts += [{"type": "text", "text": f"Photo {photo['number']}: overview, each stick's letter on it."}, image_part(overview[0])]
        for stick in photo["sticks"]:
            strip = await encode_images([stick["strip"]], 2000)
            locate_parts += [
                {"type": "text", "text": f"Photo {photo['number']}, stick {stick['stick']}: the straightened stick, tile numbers above it."},
                image_part(strip[0]),
            ]
    located = await ask_vision_json(
        provider,
        "You read garment measurements from photos where the seller laid yardsticks on the item.\n\n"
        f"{rules}\n\n"
        "Decide which photo and stick carries each measurement and which tiles show the garment edge "
        f"where it ends (at most {TILES_PER_MEASURE}). Some photos are not measurement shots. "
        'Return only JSON: {"<measurement>": {"photo": 1, "stick": "A", "tiles": [3]} or "cannot read"}.',
        locate_parts,
    )

    read_parts: list[dict] = [{"type": "text", "text": f"Garment: {garment}."}]
    asked: list[str] = []
    by_number = {photo["number"]: photo for photo in photos}
    for measure in measures:
        spot = located.get(measure)
        if not isinstance(spot, dict):
            continue
        photo_num = _int_value(spot.get("photo"))
        stick_id = _stick_name(spot.get("stick"))
        photo = by_number.get(photo_num) if photo_num is not None else None
        stick = next(
            (s for s in (photo or {}).get("sticks", []) if str(s["stick"]).upper() == stick_id),
            None,
        )
        if stick is None:
            continue
        assert photo is not None
        raw_tiles = spot.get("tiles")
        candidates = raw_tiles if isinstance(raw_tiles, list) else ([raw_tiles] if raw_tiles is not None else [])
        picked: list[int] = []
        for raw in candidates:
            tile_num = _int_value(raw)
            if tile_num is not None and 1 <= tile_num <= len(stick["tiles"]) and tile_num not in picked:
                picked.append(tile_num)
            if len(picked) >= TILES_PER_MEASURE:
                break
        if not picked:
            continue
        tiles = sorted({n + d for n in picked for d in (-1, 0, 1) if 1 <= n + d <= len(stick["tiles"])})
        if len(tiles) > MAX_TILES_SHOWN:
            centre = sum(picked) / len(picked)
            tiles = sorted(sorted(tiles, key=lambda n: abs(n - centre))[:MAX_TILES_SHOWN])
        urls = await encode_images([stick["strip"], *(stick["tiles"][n - 1] for n in tiles)], 1600)
        read_parts += [{"type": "text", "text": f"{measure}: photo {photo['number']}, stick {stick['stick']} (whole stick, then tiles {tiles})."}]
        read_parts += [image_part(url) for url in urls]
        asked.append(measure)
    if not asked:
        return {}
    return await ask_vision_json(
        provider,
        "You read garment measurements from enlarged crops of a yardstick laid on the item.\n\n"
        f"{rules}\n\n"
        "Read each measurement where its ending garment edge meets the tick edge, to the nearest 1/8 inch. "
        'Return only JSON: {"<measurement>": <inches as a number> or "cannot read"}.',
        read_parts,
    )


async def read_measurements(
    provider,
    paths: list[Path],
    garment: str,
    *,
    conversation_id: str | None = None,
) -> dict:
    """Suggested measurements for one item, keyed like the bulk upload's fields."""
    from anteroom.database import claim_in_worker_session, in_worker_session
    from anteroom.services import subscriptions

    module = ruler()
    measures = [key for key, _ in module.MEASURES[garment]]
    with tempfile.TemporaryDirectory(prefix="measure-") as workdir:
        photos = await asyncio.to_thread(_search_photos, paths, Path(workdir))
        if not photos:
            log.info("measurement read: no yardstick photo among %d (%s)", len(paths), reader_name(provider))
            return {"photos_read": 0, "measurements": {}}

        async def _refund(claimed: tuple[int, str]) -> None:
            credits, period = claimed
            if credits <= 0:
                return
            try:
                await in_worker_session(
                    lambda db: subscriptions.refund_measurement_credit(
                        db, credits, conversation_id=conversation_id, reference_id=garment, period=period,
                    )
                )
            except Exception:
                log.exception("failed to refund %d measurement credits for %s", credits, conversation_id)

        claimed = await claim_in_worker_session(
            lambda db: subscriptions.reserve_measurement_credit(db, conversation_id, reference_id=garment),
            _refund,
        )
        try:
            first, second = await asyncio.gather(
                _read_once(provider, photos, garment, measures),
                _read_once(provider, photos, garment, measures),
            )
            # When one read found a number and the other did not, a third independent read
            # settles it: a value still needs two independent reads within a quarter inch.
            split = [m for m in measures if (module.parse_inches(first.get(m)) is None) != (module.parse_inches(second.get(m)) is None)]
            third = await _read_once(provider, photos, garment, split) if split else {}
        except BaseException:
            await asyncio.shield(_refund(claimed))
            raise
    measurements = {}
    for measure in measures:
        reads = [first.get(measure, "cannot read"), second.get(measure, "cannot read")]
        if measure in split:
            found = next(r for r in reads if module.parse_inches(r) is not None)
            reads = [found, third.get(measure, "cannot read")]
        measurements[FIELD_KEYS.get(measure, measure)] = module.settle_one(*reads)
    accepted = sum(1 for read in measurements.values() if read.get("status") == "accepted")
    log.info("measurement read: %d of %d accepted from %d photos (%s)",
             accepted, len(measurements), len(photos), reader_name(provider))
    return {"photos_read": len(photos), "measurements": measurements}
