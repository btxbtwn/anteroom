"""Which photos show the whole item, a measurement shot, or a tag close-up.

A listing's cover photo is what buyers see first. A yardstick shot or a tag
close-up is useful evidence but a poor cover. Validation uses this module to
warn (never block) when the cover is not a whole-item photo, and to suggest
moving a later whole-item photo to the front.

Roles come from the photo reading generation already stores on the draft (the
per-photo ``view`` list in the analysis message), so validation never calls a
vision model. When no usable reading exists, the stored photo files are checked
with the measure-this skill's deterministic ruler detector on the Mac, and
upload filenames that clearly name a tag or measurement shot are used as a
last resort. Unknown photos are treated as ordinary item photos only when
there is no reading at all, so a draft is never called coverless on a guess.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

FULL = "full"
MEASUREMENT = "measurement"
TAG = "tag"
CLOSEUP = "closeup"
UNKNOWN = "unknown"

NON_FULL = frozenset({MEASUREMENT, TAG, CLOSEUP})

_REVIEW_LINE = "- photos checked for flaws:"
_MEASURE_RE = re.compile(
    r"\b(?:measure|measures|measured|measuring|measurement|measurements|ruler|rulers|"
    r"yardstick|yardsticks|yard\s+stick|yard\s+sticks)\b|tape\s+measure|measuring\s+tape",
    re.I,
)
_TAG_RE = re.compile(r"\b(?:tag|tags|tagged|label|labels)\b", re.I)
_CLOSEUP_RE = re.compile(r"\b(?:close[\s-]?up|closeup|macro|detail|details)\b", re.I)
_WHOLE_RE = re.compile(
    r"\b(?:whole|entire|full|overall|front|back|side|laid|flat\s*lay|hanger|mannequin|"
    r"model|wearing|worn|three[\s-]?quarter|3/4|outside|item|garment|outfit)\b",
    re.I,
)
_PART_RE = re.compile(
    r"\b(?:placket|seam|seams|cuff|cuffs|hem|pocket|pockets|button|buttons|zipper|"
    r"fabric|lining|collar|neck|waistband|sleeve|sleeves|logo|graphic|print|tag|label)\b",
    re.I,
)
_TAG_FILENAME_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:size[\s_-]*tag|care[\s_-]*tag|neck[\s_-]*tag|brand[\s_-]*label|"
    r"tag|tags|label|labels)(?:[^a-z0-9]|$)",
    re.I,
)
_MEASUREMENT_FILENAME_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:measure|measures|measurement|measurements|measuring|ruler|rulers|"
    r"yardstick|yardsticks|tape)(?:[^a-z0-9]|$)",
    re.I,
)
_SEGMENT_RE = re.compile(r"(?:^|;)\s*(\d+)(?:\s+([^;]*))?")


def classify_view(view: str | None) -> str:
    """One stored per-photo view label as a photo role.

    Measurement cues win over everything (a flat lay with yardsticks is still a
    measurement shot), then explicit close-ups and tags, then whole-item cues.
    A described photo that names none of these is an ordinary item photo.
    """
    text = " ".join(str(view or "").split())
    if not text or text.casefold() in {"unknown", "unreadable", "n/a", "na", "not visible", "obscured"}:
        return UNKNOWN
    if _MEASURE_RE.search(text):
        return MEASUREMENT
    if _CLOSEUP_RE.search(text):
        return TAG if _TAG_RE.search(text) else CLOSEUP
    if _TAG_RE.search(text) and not _WHOLE_RE.search(text):
        return TAG
    if _WHOLE_RE.search(text):
        return FULL
    if _TAG_RE.search(text):
        return TAG
    if _PART_RE.search(text):
        return CLOSEUP
    return FULL


def parse_analysis_views(analysis: str | None) -> dict[int, str]:
    """Photo number -> stored view label from a formatted photo analysis.

    ``format_photo_analysis`` records the per-photo review as
    ``- photos checked for flaws: 1 front; 2 measurement view; 3 tag``.
    """
    if not analysis:
        return {}
    for raw_line in str(analysis).splitlines():
        line = raw_line.strip()
        if not line.startswith(_REVIEW_LINE):
            continue
        rest = line[len(_REVIEW_LINE):].strip()
        views: dict[int, str] = {}
        for match in _SEGMENT_RE.finditer(rest):
            try:
                number = int(match.group(1))
            except ValueError:
                continue
            if number > 0:
                views[number] = " ".join((match.group(2) or "").split()) or UNKNOWN
        return views
    return {}


def _fallback_role(photo: Any, *, unknown_default: bool = False) -> str:
    """Deterministic role for one photo when no stored view describes it."""
    if _is_measurement_photo(photo):
        return MEASUREMENT
    name = str(getattr(photo, "original_filename", "") or "")
    stem = Path(name).stem
    if _TAG_FILENAME_RE.search(stem):
        return TAG
    if _MEASUREMENT_FILENAME_RE.search(stem):
        return MEASUREMENT
    return UNKNOWN if unknown_default else FULL


def roles_from_analysis(analysis: str | None, photos: Sequence[Any]) -> list[str] | None:
    """Roles in photo order from a stored reading, or None when it has no review line."""
    views = parse_analysis_views(analysis)
    if not views:
        return None
    roles: list[str] = []
    for index, photo in enumerate(photos, start=1):
        view = views.get(index)
        classified = classify_view(view) if view else UNKNOWN
        if classified == UNKNOWN:
            role = _fallback_role(photo, unknown_default=True)
        else:
            role = classified
        roles.append(role)
    override_measurement_cover(roles, photos)
    return roles


def fallback_roles(photos: Sequence[Any]) -> list[str]:
    """Roles from stored photo files and filenames when no analysis exists.

    Only a detected ruler shot or a clearly named tag/measurement upload is
    marked non-item; every other upload is treated as an item photo so the
    warning never fires on a draft whose cover is simply unknown.
    """
    roles = [_fallback_role(photo) for photo in photos]
    override_measurement_cover(roles, photos)
    return roles


def override_measurement_cover(roles: list[str], photos: Sequence[Any]) -> None:
    """Let the deterministic ruler detector mark a cover a reading called full.

    A photo reading can describe the garment without noticing the yardstick
    across it. The ruler detector does not call a vision model and only looks
    at local photo files, so on hosted drafts without a local file this is a
    no-op. The analysis wording still drives every other photo's role.
    """
    if roles and len(roles) == len(photos) and roles[0] == FULL and _is_measurement_photo(photos[0]):
        roles[0] = MEASUREMENT


def roles_for_conversation(
    db: Any,
    conv_id: str,
    photos: Sequence[Any] | None = None,
    *,
    messages: Sequence[Any] | None = None,
) -> list[str]:
    """The roles of a draft's item photos in display order."""
    from anteroom.repositories.queries import ConversationRepo

    repo = ConversationRepo(db)
    rows = list(photos) if photos is not None else repo.get_photos(conv_id)
    if not rows:
        return []
    analysis = None
    try:
        from anteroom.models.conversation import Message
        from anteroom.services.listing_generate import latest_photo_analysis, photo_fingerprint

        if messages is None:
            system_messages = (db.query(Message)
                               .filter(Message.conversation_id == conv_id, Message.role == "system")
                               .order_by(Message.created_at).all())
        else:
            system_messages = [msg for msg in messages if getattr(msg, "role", None) == "system"]
        analysis = latest_photo_analysis(system_messages, fingerprint=photo_fingerprint(rows))
    except Exception:
        analysis = None
    roles = roles_from_analysis(analysis, rows) if analysis else None
    return roles if roles is not None else fallback_roles(rows)


_QUERY_CHUNK_SIZE = 400


def roles_for_conversations(
    db: Any,
    conv_ids: Sequence[str],
    photos_by_conv: Mapping[str, Sequence[Any]] | None = None,
    *,
    messages_by_conv: Mapping[str, Sequence[Any]] | None = None,
) -> dict[str, list[str]]:
    """The roles of each draft's item photos in display order, batched in O(1) queries per chunk."""
    ids = list(dict.fromkeys(conv_ids))
    if not ids:
        return {}

    if photos_by_conv is None:
        from anteroom.models.conversation import Photo

        loaded_photos: dict[str, list[Any]] = {cid: [] for cid in ids}
        for start in range(0, len(ids), _QUERY_CHUNK_SIZE):
            chunk = ids[start:start + _QUERY_CHUNK_SIZE]
            for photo in (
                db.query(Photo)
                .filter(Photo.conversation_id.in_(chunk), Photo.marketplace.is_(None))
                .order_by(Photo.display_order)
                .all()
            ):
                loaded_photos.setdefault(photo.conversation_id, []).append(photo)
        photos_map: Mapping[str, Sequence[Any]] = loaded_photos
    else:
        photos_map = photos_by_conv

    non_empty_ids = [cid for cid in ids if photos_map.get(cid)]
    if messages_by_conv is None:
        loaded_messages: dict[str, list[Any]] = {cid: [] for cid in non_empty_ids}
        if non_empty_ids:
            try:
                from anteroom.models.conversation import Message

                for start in range(0, len(non_empty_ids), _QUERY_CHUNK_SIZE):
                    chunk = non_empty_ids[start:start + _QUERY_CHUNK_SIZE]
                    for msg in (
                        db.query(Message)
                        .filter(Message.conversation_id.in_(chunk), Message.role == "system")
                        .order_by(Message.created_at)
                        .all()
                    ):
                        loaded_messages.setdefault(msg.conversation_id, []).append(msg)
            except Exception:
                loaded_messages = {cid: [] for cid in non_empty_ids}
        messages_map: Mapping[str, Sequence[Any]] = loaded_messages
    else:
        messages_map = messages_by_conv

    result: dict[str, list[str]] = {}
    for cid in ids:
        rows = photos_map.get(cid) or ()
        if not rows:
            result[cid] = []
            continue
        result[cid] = roles_for_conversation(
            db,
            cid,
            photos=rows,
            messages=messages_map.get(cid, ()),
        )
    return result


def _role_label(role: str) -> str:
    if role == MEASUREMENT:
        return "measurement"
    if role == TAG:
        return "tag"
    if role == CLOSEUP:
        return "close-up"
    return "measurement"


def warning_for_roles(roles: Sequence[str]) -> str | None:
    """The non-blocking photo-cover warning for roles in cover-first order, or None."""
    if not roles:
        return None
    cover = roles[0]
    if cover not in NON_FULL:
        return None
    full_at = next((index for index, role in enumerate(roles) if role == FULL), None)
    label = _role_label(cover)
    if full_at is not None:
        return f"Make photo {full_at + 1} the cover; it shows the whole item (the cover is a {label} photo)."
    if any(role not in NON_FULL for role in roles):
        # At least one photo could not be read; do not claim there is no whole-item shot.
        return None
    if cover == MEASUREMENT:
        return "Add a photo of the whole item; the cover is a measurement photo"
    return f"Add a photo of the whole item; the cover is a {label} photo"


@lru_cache(maxsize=512)
def _file_looks_like_measurement(path_text: str, mtime_ns: int, size: int) -> bool:
    """Deterministic ruler/yardstick detection on one local photo (never a vision model)."""
    try:
        if not Path(path_text).is_file():
            return False
        from anteroom.services import image_decode, measure_read

        path = Path(path_text)
        if not measure_read._has_wood(path):
            return False
        module = measure_read.ruler()
        image, _size = image_decode.decode(path.read_bytes(), max_side=module.MAX_SIDE)
        return bool(module.find_sticks(image.convert("RGB")))
    except Exception:
        return False


def _is_measurement_photo(photo: Any) -> bool:
    from anteroom.services.photo_store import LocalPhotoStore, photo_store

    store = photo_store()
    if not isinstance(store, LocalPhotoStore):
        # Hosted storage is downloaded through the network; validation stays offline.
        return False
    key = str(getattr(photo, "stored_filename", "") or "")
    if not key:
        return False
    try:
        path = store.local_path(key)
        stat = path.stat()
    except (FileNotFoundError, OSError, ValueError):
        return False
    return _file_looks_like_measurement(str(path), stat.st_mtime_ns, stat.st_size)
