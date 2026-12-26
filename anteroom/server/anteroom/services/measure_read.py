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
from anteroom.models.sizes import parse_size
from anteroom.services import category_lookup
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

# Plausibility bounds for flat pit-to-pit (inches) on adult tops. These are sanity
# checks, not a size chart: each range is wider than the usual measurement for that
# size so a garment cut small or oversized is still accepted, while a clear misread
# (12.5" on a women's 8 or M) is flagged for the seller. Children's sizes and
# one-size items are not checked: their usual ranges are much smaller and vary more.
_PIT_TO_PIT_WOMENS_LETTERS: dict[str, tuple[float, float]] = {
    "3XS": (12.0, 19.0),
    "2XS": (12.5, 19.5),
    "XS": (13.5, 21.0),
    "S": (14.0, 22.0),
    "M": (14.0, 24.0),
    "L": (15.0, 26.0),
    "XL": (16.0, 28.0),
    "2XL": (17.0, 30.0),
    "3XL": (18.0, 32.0),
    "4XL": (19.0, 34.0),
    "5XL": (20.0, 36.0),
    "6XL": (21.0, 38.0),
    "7XL": (22.0, 40.0),
    "8XL": (23.0, 42.0),
    "9XL": (24.0, 44.0),
}
_PIT_TO_PIT_MENS_LETTERS: dict[str, tuple[float, float]] = {
    "3XS": (14.5, 22.0),
    "2XS": (15.0, 23.0),
    "XS": (16.0, 24.0),
    "S": (17.0, 25.0),
    "M": (18.0, 27.0),
    "L": (19.0, 29.0),
    "XL": (20.0, 31.0),
    "2XL": (21.0, 33.0),
    "3XL": (22.0, 36.0),
    "4XL": (23.0, 38.0),
    "5XL": (24.0, 40.0),
    "6XL": (25.0, 42.0),
    "7XL": (26.0, 44.0),
    "8XL": (27.0, 46.0),
    "9XL": (28.0, 48.0),
}
_KIDS_TEXT_RE = re.compile(
    r"\b(?:kid|kids|child|children|youth|toddler|baby|infant|newborn|girls?|boys?)\b",
    re.I,
)
_BARE_NUMERIC_RANGE_RE = re.compile(r"\d(?:\.\d+)?\s*[-/]\s*\d")
_SIZE_PREFIX_RE = re.compile(
    r"^(?:(?:us|usa|size|sz|women'?s?|womens?|ladies'?|men'?s?|mens?|juniors?'?)\s+)+",
    re.I,
)
_SIZE_SUFFIX_RE = re.compile(
    r"(?:\s+(?:petites?|maternity|tall|big|big\s*&\s*tall|juniors?'?|women'?s?|mens?|plus(?:\s+size)?|regular|standard))+$",
    re.I,
)
_COUNTED_PLUS_SIZE_RE = re.compile(r"^([1-9])\s*X$", re.I)


def _womens_numeric_pit_to_pit(number: float) -> tuple[float, float]:
    if number <= 2:
        return 12.5, 21.0
    if number <= 6:
        return 13.5, 23.0
    if number <= 10:
        return 14.0, 25.0
    if number <= 14:
        return 15.0, 27.0
    if number <= 18:
        return 16.0, 29.0
    if number <= 22:
        return 17.0, 31.0
    return 18.0, 33.0


def _letter_bounds(
    letters: frozenset[str], table: dict[str, tuple[float, float]],
) -> tuple[float, float] | None:
    found = [table[letter] for letter in letters if letter in table]
    if not found:
        return None
    return min(low for low, _high in found), max(high for _low, high in found)


def _measurement_size_label(
    raw_size: str, *, has_letters: bool, department: str, assumed_womens_numeric: bool,
) -> str:
    size = re.sub(r"\s+", " ", raw_size).strip()
    cleaned = _SIZE_PREFIX_RE.sub("", size).strip()
    size = cleaned or size
    if department == "women":
        return f"women's {size}" if has_letters else f"women's size {size}"
    if department == "men":
        return f"men's {size}" if has_letters else f"men's size {size}"
    if assumed_womens_numeric:
        return f"women's size {size}"
    return f"size {size}"


def _pit_to_pit_bounds(
    size: str | None,
    *,
    title: str | None = None,
    category: str | None = None,
    department: str | None = None,
) -> tuple[float, float, str] | None:
    """Usual adult pit-to-pit bounds and a seller-facing size label, or None to skip."""
    raw_size = str(size or "").strip()
    if not raw_size:
        return None
    text = " ".join(part for part in (raw_size, title or "", category or "", department or "") if part)
    if _KIDS_TEXT_RE.search(text):
        return None
    # A bare numeric range like 8/10 is children's sizing or an ambiguous dual size.
    if _BARE_NUMERIC_RANGE_RE.search(raw_size) and not re.search(r"[A-Za-z]", raw_size):
        return None
    stripped_size = _SIZE_SUFFIX_RE.sub("", _SIZE_PREFIX_RE.sub("", raw_size).strip()).strip()
    counted_plus = _COUNTED_PLUS_SIZE_RE.match(stripped_size)
    if counted_plus:
        number = counted_plus.group(1)
        letters = frozenset({"XL" if number == "1" else f"{number}XL"})
        numbers: tuple[tuple[float, float], ...] = ()
    else:
        spec = parse_size(raw_size)
        if (
            spec is None
            or spec.one_size
            or spec.months is not None
            or spec.years is not None
            or spec.bra_band is not None
            or spec.bra_cups
            or spec.inseam is not None
            or spec.system
        ):
            return None
        letters, numbers = spec.letters, spec.numbers
    # A lettered size that parsed to numbers is not a women's numeric size: 6X is
    # women's plus 6XL (or girls' 6X, skipped above), never numeric size 6.
    if not letters and numbers and re.search(r"[A-Za-z]", raw_size):
        return None
    dept = category_lookup.category_department(text)
    if dept in {"girls", "boys"}:
        return None
    if dept not in {"women", "men"}:
        dept = ""

    bounds: tuple[float, float] | None = None
    assumed_womens_numeric = False
    if letters:
        if dept == "women":
            bounds = _letter_bounds(letters, _PIT_TO_PIT_WOMENS_LETTERS)
        elif dept == "men":
            bounds = _letter_bounds(letters, _PIT_TO_PIT_MENS_LETTERS)
        else:
            womens = _letter_bounds(letters, _PIT_TO_PIT_WOMENS_LETTERS)
            mens = _letter_bounds(letters, _PIT_TO_PIT_MENS_LETTERS)
            if womens and mens:
                bounds = (min(womens[0], mens[0]), max(womens[1], mens[1]))
            else:
                bounds = womens or mens
    if bounds is None and numbers and not letters:
        ranges: list[tuple[float, float]] = []
        for low, high in numbers:
            if dept == "men" and 30.0 <= low <= high <= 60.0:
                ranges.append((low / 2.0 - 2.0, high / 2.0 + 3.0))
            elif dept in {"", "women"} and 0.0 <= low <= high <= 24.0:
                ranges.append((_womens_numeric_pit_to_pit(low)[0], _womens_numeric_pit_to_pit(high)[1]))
                assumed_womens_numeric = dept == ""
        if ranges:
            bounds = (min(low for low, _high in ranges), max(high for _low, high in ranges))
    if bounds is None:
        return None
    low, high = bounds
    label = _measurement_size_label(
        raw_size, has_letters=bool(letters), department=dept, assumed_womens_numeric=assumed_womens_numeric,
    )
    return low, high, label


def implausible_reason(
    garment: str,
    measure: str,
    value: float,
    *,
    size: str | None = None,
    title: str | None = None,
    category: str | None = None,
    department: str | None = None,
) -> str | None:
    """Why an agreed value is far outside the usual range for the garment and size, or None."""
    if garment != "top" or measure != "pit_to_pit":
        return None
    bounds = _pit_to_pit_bounds(size, title=title, category=category, department=department)
    if bounds is None:
        return None
    low, high, label = bounds
    if low <= value <= high:
        return None
    side = "below" if value < low else "above"
    return f"{side} the usual {low:g}–{high:g} in for a {label} top"


def _stored_measurement_context(db, conversation_id: str) -> dict[str, str]:
    """The listing's tagged size and wording for plausibility checks, from Item Details notes."""
    from anteroom.models.conversation import Conversation
    from anteroom.repositories.queries import ListingRepo
    from anteroom.services.seller_overrides import is_locked
    from anteroom.services.vendoo_import import parse_notes

    conv = db.get(Conversation, conversation_id)
    if conv is None:
        return {}
    repo = ListingRepo(db)
    current = repo.get_current(conversation_id)
    revision = repo.get_revision(current.current_revision_id) if current and current.current_revision_id else None
    listing = revision.listing_json if revision is not None and isinstance(revision.listing_json, dict) else {}
    notes = parse_notes(conv.notes)
    size = str(notes.get("size") if notes.get("size") is not None else "").strip()
    if not size and is_locked(listing, "size") and str(listing.get("size") or "").strip():
        size = str(listing.get("size")).strip()
    parts = [
        listing.get("title"), listing.get("category_path"), listing.get("category"),
        listing.get("department"), conv.title,
    ]
    categories = listing.get("marketplace_categories")
    if isinstance(categories, dict):
        parts.extend(categories.values())
    return {
        "size": size,
        "title": str(listing.get("title") or conv.title or ""),
        "category": " ".join(str(part) for part in parts if part),
    }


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


def parse_json_object(text: str) -> dict | None:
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
    return parse_json_object("".join(text)) or {}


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
    size: str | None = None,
    title: str | None = None,
    category: str | None = None,
    department: str | None = None,
) -> dict:
    """Suggested measurements for one item, keyed like the bulk upload's fields."""
    from anteroom.database import claim_in_worker_session, in_worker_session
    from anteroom.services import subscriptions

    module = ruler()
    measures = [key for key, _ in module.MEASURES[garment]]
    context: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="measure-") as workdir:
        photos = await asyncio.to_thread(_search_photos, paths, Path(workdir))
        if not photos:
            log.info("measurement read: no yardstick photo among %d (%s)", len(paths), reader_name(provider))
            return {"photos_read": 0, "measurements": {}}

        explicit = {
            key: str(value).strip()
            for key, value in (
                ("size", size), ("title", title), ("category", category), ("department", department),
            )
            if value is not None and str(value).strip()
        }
        context = explicit
        if conversation_id and not explicit.get("size"):
            try:
                stored = await in_worker_session(_stored_measurement_context, conversation_id)
            except Exception:
                log.warning("measurement read: could not look up the size for %s", conversation_id, exc_info=True)
                stored = {}
            context = {**{key: value for key, value in stored.items() if value}, **explicit}

        async def _refund(claimed: subscriptions.CreditCharge | None) -> None:
            if claimed is None:
                return
            try:
                await in_worker_session(
                    lambda db: subscriptions.refund_measurement_credit(
                        db, claimed, conversation_id=conversation_id, reference_id=garment,
                    )
                )
            except Exception:
                log.exception("failed to refund %d measurement credits for %s", claimed.credits, conversation_id)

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
        settled = module.settle_one(*reads)
        if settled.get("status") == "accepted" and isinstance(settled.get("value"), (int, float)):
            problem = implausible_reason(
                garment,
                measure,
                float(settled["value"]),
                size=context.get("size"),
                title=context.get("title"),
                category=context.get("category"),
                department=context.get("department"),
            )
            if problem:
                settled = {**settled, "status": "check_by_hand", "reason": problem}
        measurements[FIELD_KEYS.get(measure, measure)] = settled
    accepted = sum(1 for read in measurements.values() if read.get("status") == "accepted")
    log.info("measurement read: %d of %d accepted from %d photos (%s)",
             accepted, len(measurements), len(photos), reader_name(provider))
    return {"photos_read": len(photos), "measurements": measurements}
