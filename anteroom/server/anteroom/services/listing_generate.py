from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from anteroom.services import listing_persistence
from anteroom.models.registry import FieldRegistry  # noqa: F401
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services.registry import RegistryService
from anteroom.services.rn_lookup import apply_rn_brand

log = logging.getLogger("anteroom.listing_generate")

PHOTO_ANALYSIS_PREFIXES = ("Photo analysis:", "Photo analysis of the uploaded product images:")
PHOTO_ANALYSIS_RETRY_MESSAGE = "Photo analysis failed. Retry to analyze the photos again."
_FIELD_LINE_RE = re.compile(r"^-\s*\w[\w\s]*:", re.M)


class PhotoAnalysisError(RuntimeError):
    def __init__(self, message: str, *, logged: bool = False):
        super().__init__(message)
        self.logged = logged


def photo_analysis_failure(reason: object) -> PhotoAnalysisError:
    """The retry error, naming why the photos could not be read.

    A bare "failed" left a seller whose key or plan was the problem with
    nothing to fix, so the provider's own reason goes into the message.
    """
    if isinstance(reason, BaseException):
        reason = str(reason).strip() or type(reason).__name__
    detail = " ".join(str(reason or "").split())[:240].strip()
    if not detail:
        return PhotoAnalysisError(PHOTO_ANALYSIS_RETRY_MESSAGE)
    log.error("photo analysis failed: %s", detail)
    stop = "" if detail.endswith((".", "!", "?", '"')) else "."
    return PhotoAnalysisError(
        f"Photo analysis failed: {detail}{stop} Retry to analyze the photos again.",
        logged=True,
    )


def _evidence_value(field: Any) -> str | None:
    if isinstance(field, dict):
        raw = field.get("value")
    else:
        raw = field
    text = str(raw or "").strip()
    return text or None


def normalize_evidence(payload: Any) -> dict:
    """Unwrap common vision JSON shapes into a flat evidence dict."""
    if not isinstance(payload, dict):
        return {}
    nested = payload.get("evidence")
    if isinstance(nested, dict) and any(
        key in nested
        for key in ("brand", "size", "color", "material", "style", "category", "department", "condition")
    ):
        return nested
    return payload


def photo_analysis_usable(text: str | None) -> bool:
    """True when analysis has at least one real field line (not just the header)."""
    stripped = (text or "").strip()
    if not stripped.startswith(PHOTO_ANALYSIS_PREFIXES):
        return False
    return bool(_FIELD_LINE_RE.search(stripped))


def photo_fingerprint(photos: list[Any]) -> str:
    """Bind a reading to the ordered photo contents, including rendered edits."""
    payload = [(p.id, p.stored_filename, p.checksum) for p in photos]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def current_photo_analysis(repo: ConversationRepo, conv_id: str) -> str | None:
    return latest_photo_analysis(repo.get_messages(conv_id), fingerprint=photo_fingerprint(repo.get_photos(conv_id)))


def latest_photo_analysis(messages: list[Any], *, fingerprint: str | None = None) -> str | None:
    for msg in reversed(messages):
        text = (getattr(msg, "text", None) or "").strip()
        if (getattr(msg, "role", None) == "system" and photo_analysis_usable(text)
                and (fingerprint is None or getattr(msg, "photo_fingerprint", None) == fingerprint)):
            return text
    return None


def notes_fingerprint(notes: str | None) -> str:
    """Bind a generation's photo reading to the Item Details it was given."""
    return hashlib.sha256(seller_item_details(notes).encode()).hexdigest()


def generation_reading(messages: list[Any], *, photos: str, notes: str | None) -> Any | None:
    """The photo reading a generation may reuse: these photos, read with these Item Details."""
    key = notes_fingerprint(notes)
    for msg in reversed(messages):
        if (getattr(msg, "role", None) == "system" and photo_analysis_usable(getattr(msg, "text", None))
                and getattr(msg, "photo_fingerprint", None) == photos
                and getattr(msg, "notes_fingerprint", None) == key):
            return msg
    return None


def regenerate_reading(db, conv_id: str) -> str | None:
    """The reading Regenerate keeps: the current photos, read with the current Item Details."""
    repo = ConversationRepo(db)
    conv = repo.get(conv_id)
    reading = generation_reading(repo.get_messages(conv_id), photos=photo_fingerprint(repo.get_photos(conv_id)),
                                 notes=conv.notes if conv else None)
    return str(reading.id) if reading else None


def restamp_reading(db, message_id: str, notes: str | None) -> None:
    """Regenerate moved the listing's own facts into Item Details; the photos it read did not change.

    Those facts came from the listing this reading produced, so they are not a
    seller edit that calls for reading the photos again.
    """
    from sqlalchemy import update

    from anteroom.models.conversation import Message

    db.execute(update(Message).where(Message.id == message_id).values(notes_fingerprint=notes_fingerprint(notes)))


FLAWS_HEADING = (
    "- flaws seen in the photos (disclose every one in the description's Flaws block, "
    "one per line, keeping its location and count):"
)


def _photo_numbers(value: Any) -> str:
    numbers = [str(item).strip() for item in (value if isinstance(value, list) else [value]) if str(item or "").strip()]
    if not numbers:
        return ""
    return f"photo{'s' if len(numbers) > 1 else ''} {', '.join(numbers)}"


def _flaw_line(flaw: Any) -> str:
    """One flaw as the listing writer reads it: what, how many, where, and which photos show it."""
    if not isinstance(flaw, dict):
        return " ".join(str(flaw or "").split())
    description = " ".join(str(flaw.get("description") or "").split())
    if not description:
        return ""
    count = " ".join(str(flaw.get("count") if flaw.get("count") is not None else "").split())
    if count.isdigit():
        if int(count) > 1 and not description.startswith(count):
            description = f"{count} × {description}"
    elif count and count.lower() not in ("one", "a", "an", "single") and count.lower() not in description.lower():
        # A count in words ("several", "three") is the quantity too.
        description = f"{description} (count: {count})"
    location = " ".join(str(flaw.get("location") or "").split())
    photos = _photo_numbers(flaw.get("photos"))
    return description + (f" — {location}" if location else "") + (f" ({photos})" if photos else "")


def _flaw_key(flaw: Any) -> str:
    text = str(flaw.get("description") if isinstance(flaw, dict) else flaw)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def _photo_set(value: Any) -> set[str]:
    return {str(item).strip() for item in (value if isinstance(value, list) else [value]) if str(item or "").strip()}


# A review that found nothing, in the wordings models use ("none", "No visible
# flaws", "none observed", "no defects noted", "N/A"), matched on `_flaw_key`.
_NO_FLAWS = re.compile(
    r"^(?:none|no|nothing|n a|na)"
    r"(?: (?:visible|observed|apparent|noted|obvious|notable|found|seen|known))?"
    r"(?: (?:flaws?|damage|issues?|defects?|problems?|wear))?"
    r"(?: (?:visible|observed|apparent|noted|found|seen|detected))?$"
)


def _flaw_lines(condition: Any) -> list[str]:
    """Every flaw on its own line, so none is merged into another or lost in a comma list."""
    if not isinstance(condition, dict):
        return []
    review = [entry for entry in condition.get("photoReview") or [] if isinstance(entry, dict)]
    summary = [flaw for flaw in condition.get("visibleFlaws") or [] if _flaw_line(flaw)]
    flaws = [_flaw_line(flaw) for flaw in summary]
    # The per-photo pass is evidence too: a flaw it saw that the summary dropped
    # still reaches the listing writer, which never sees the photos. A review
    # flaw is one already listed only when the names match (one contains the
    # other) and both sit on the same photo, or the listed one names no photo:
    # two stains on different photos are two flaws.
    known = [(_flaw_key(flaw), _photo_set(flaw.get("photos")) if isinstance(flaw, dict) else set())
             for flaw in summary]
    for entry in review:
        photo = _photo_set(entry.get("photo"))
        photos = _photo_numbers(entry.get("photo"))
        entry_flaws = entry.get("flaws")
        if isinstance(entry_flaws, str):
            # A free-JSON reading may send one flaw as a plain string.
            entry_flaws = [entry_flaws] if entry_flaws.strip() else []
        for flaw in entry_flaws if isinstance(entry_flaws, list) else []:
            text = _flaw_line(flaw)
            key = _flaw_key(flaw)
            if not text or _NO_FLAWS.match(key):
                continue
            seen_on = _photo_set(flaw.get("photos")) if isinstance(flaw, dict) and flaw.get("photos") else photo
            if any((key in seen or seen in key) and (not where or not seen_on or seen_on & where)
                   for seen, where in known):
                continue
            known.append((key, seen_on))
            flaws.append(text if isinstance(flaw, dict) and flaw.get("photos") else
                         text + (f" ({photos})" if photos else ""))
    lines = [FLAWS_HEADING, *(f"  - {flaw}" for flaw in flaws)] if flaws else []
    checked = [
        f"{entry.get('photo')} {' '.join(str(entry.get('view') or '').split())}".strip()
        for entry in review if str(entry.get("photo") or "").strip()
    ]
    if checked:
        lines.append(f"- photos checked for flaws: {'; '.join(checked)}")
    return lines


def format_photo_analysis(evidence: dict) -> str:
    evidence = normalize_evidence(evidence)
    parts = ["Photo analysis:"]
    # department before category: the trees split on it, and a reader — human or
    # model — should see who the item is for before what it is.
    for field_key in (
        "brand", "size", "color", "material", "style", "graphic", "department", "category", "condition",
    ):
        fd = evidence.get(field_key)
        value = _evidence_value(fd)
        if not value:
            continue
        extra = ""
        if isinstance(fd, dict) and fd.get("source"):
            extra = f" (source: {fd.get('source')})"
        parts.append(f"- {field_key}: {value}{extra}")
        if isinstance(fd, dict):
            detail = []
            if fd.get("evidence"):
                detail.append(f"evidence: {fd['evidence']}")
            if fd.get("evidencePhotoIds"):
                detail.append(f"photo ids: {fd['evidencePhotoIds']}")
            if fd.get("confidence") is not None:
                detail.append(f"model confidence (not verified): {fd['confidence']}")
            if detail:
                parts.append(f"Evidence for {field_key}: {'; '.join(detail)}")
    parts.extend(_flaw_lines(evidence.get("condition")))
    for measurement in evidence.get("measurements") or []:
        if isinstance(measurement, dict):
            label = str(measurement.get("label") or "").strip()
            value = str(measurement.get("value") or "").strip()
            if label and value:
                source = f" (source: {measurement['source']})" if measurement.get("source") else ""
                parts.append(f"- {label}: {value}{source}")
    tag_text = evidence.get("tag_text")
    if isinstance(tag_text, dict):
        tag_parts = [
            f'{label} "{str(tag_text.get(key) or "").strip()}"'
            for key, label in (
                ("brand_label", "brand label"),
                ("size_tag", "size tag"),
                ("care_tag", "care tag"),
                ("rn_number", "RN"),
            )
            if str(tag_text.get(key) or "").strip()
        ]
        if tag_parts:
            parts.append("- tag text: " + "; ".join(tag_parts))
    slab = evidence.get("slab_label")
    if isinstance(slab, dict):
        for key, label in (("grader", "professional grader"), ("grade", "grade"), ("certification_number", "certification number")):
            value = slab.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(f"- {label}: {value.strip()} (source: slab label)")
    uncertainties = evidence.get("uncertainties") or []
    if uncertainties:
        parts.append("- uncertainties: " + ", ".join(
            f"{u.get('field', 'item')}: {u.get('issue', 'uncertain')}"
            if isinstance(u, dict) else str(u) for u in uncertainties
        ))
    return "\n".join(parts)


def require_photo_analysis(result: Any) -> tuple[dict, str]:
    """Return usable photo evidence or stop the listing flow for a retry."""
    if not isinstance(result, dict):
        raise photo_analysis_failure("the AI returned no answer")
    if result.get("error"):
        raise photo_analysis_failure(result["error"])
    evidence = normalize_evidence(result.get("evidence", {}) or {})
    # A care tag's RN# names the brand when no brand label is in the photos.
    # It goes into the reading itself, so the listing writer, categories,
    # comps and a reused reading all see the same brand and its source.
    apply_rn_brand(evidence)
    analysis_text = format_photo_analysis(evidence)
    if not photo_analysis_usable(analysis_text):
        # The reply is the only clue to why: a model that cannot see images
        # says so in prose, which leaves nothing to parse.
        reply = " ".join(str(result.get("raw") or "").split())
        if reply:
            log.warning("photo analysis reply had no details: %s", reply[:4000])
            raise photo_analysis_failure(f'the AI did not describe the photos. It replied: "{reply[:150]}"')
        log.warning("photo analysis returned no details: %s", json.dumps(evidence, default=str)[:4000])
        raise photo_analysis_failure("the AI read no details from the photos")
    return evidence, analysis_text


TAG_FIELDS = ("brand", "size", "material")
_UNREADABLE_VALUES = {"unreadable", "illegible", "unknown", "not visible", "not legible"}
_UNREADABLE_ISSUE_RE = re.compile(
    r"unreadable|illegible|not legible|blurr|too small|can(?:no|')t read|hard to read|low resolution",
    re.I,
)


def unreadable_tag_fields(evidence: dict) -> list[str]:
    """Tag-derived fields the vision pass could not read (blank brand alone is not a signal)."""
    evidence = normalize_evidence(evidence)
    flagged: list[str] = []
    for field_key in TAG_FIELDS:
        fd = evidence.get(field_key)
        value = (_evidence_value(fd) or "").casefold()
        source = str(fd.get("source") or "").casefold() if isinstance(fd, dict) else ""
        if value in _UNREADABLE_VALUES or source == "unreadable":
            flagged.append(field_key)
    for item in evidence.get("uncertainties") or []:
        if not isinstance(item, dict):
            continue
        field_key = str(item.get("field") or "").strip().casefold()
        if field_key in TAG_FIELDS and field_key not in flagged and _UNREADABLE_ISSUE_RE.search(
            str(item.get("issue") or "")
        ):
            flagged.append(field_key)
    return flagged


async def analyze_photos_with_tag_retry(provider, paths: list[str], **kwargs) -> Any:
    """Retry an empty answer once; resend originals when tag text was unreadable."""
    from anteroom.providers.xiaomi_mimo import VISION_MAX_SIDE, image_exceeds

    result = await provider.analyze_photos(paths, **kwargs)
    if not isinstance(result, dict) or result.get("error"):
        return result
    evidence = normalize_evidence(result.get("evidence") or {})
    if not evidence and not result.get("raw"):
        log.info("photo analysis returned no evidence; retrying once")
        try:
            return await provider.analyze_photos(paths, **kwargs)
        except Exception:
            log.exception("empty photo analysis retry failed")
            return result
    flagged = unreadable_tag_fields(evidence)
    if not flagged or not any(image_exceeds(path, VISION_MAX_SIDE) for path in paths):
        return result

    log.info("photo analysis could not read %s; retrying at full resolution", ", ".join(flagged))
    try:
        retry = await provider.analyze_photos(paths, max_side=None, **kwargs)
    except Exception:
        log.exception("full-resolution photo analysis retry failed")
        return result
    if not isinstance(retry, dict) or retry.get("error"):
        return result
    retry_evidence = normalize_evidence(retry.get("evidence") or {})
    still_flagged = set(unreadable_tag_fields(retry_evidence))
    resolved = [
        key for key in flagged
        if key not in still_flagged and _evidence_value(retry_evidence.get(key))
    ]
    if not resolved:
        return result
    merged = {**evidence, **{key: retry_evidence[key] for key in resolved}}
    merged["uncertainties"] = [
        item for item in (evidence.get("uncertainties") or [])
        if not (isinstance(item, dict) and str(item.get("field") or "").casefold() in resolved)
    ]
    return {**result, "evidence": merged}


IDENTITY_FIELDS = ("brand", "graphic", "style", "category", "department", "size", "color")
IDENTITY_PHOTOS = 3
IDENTITY_MAX_SIDE = 768
IDENTITY_TIMEOUT_SEC = 45
_IDENTITY_SYSTEM = (
    "Identify this secondhand item for a marketplace price search. Return ONLY JSON "
    '{"brand": "", "graphic": "", "style": "", "category": "", "department": "", '
    '"size": "", "color": ""}. Short values, empty when not visible. '
    "brand: the maker on the label or logo — never guess one. "
    "graphic: a named character, franchise, band, team or logo printed on it. "
    "style: the item style in at most three words. category: the item type, e.g. T-Shirt. "
    "department: Women, Men, Girls, Boys, Baby or Unisex. size: from the tag only."
)


async def quick_identity_read(provider, paths: list[str], notes: str = "") -> dict[str, str]:
    """Brand, item type and size from a few small photos — enough to search comps.

    The full photo analysis reads every photo at full detail; comps only need
    to know what the item is, so this runs beside it and lets comps start
    early. Empty when the provider has no vision chat or the read fails.
    """
    from anteroom.providers.xiaomi_mimo import encode_images, unpack_stream_item

    vision_chat = getattr(provider, "vision_chat", None)
    if vision_chat is None or not paths:
        return {}
    parts: list[dict] = [{"type": "text", "text": "Identify this item."}]
    if notes:
        parts[0]["text"] += f"\nSeller notes: {notes[:1000]}"
    for url in await encode_images(paths[:IDENTITY_PHOTOS], IDENTITY_MAX_SIDE):
        parts.append({"type": "image_url", "image_url": {"url": url}})
    messages = [{"role": "system", "content": _IDENTITY_SYSTEM}, {"role": "user", "content": parts}]
    text = ""
    async with asyncio.timeout(IDENTITY_TIMEOUT_SEC):
        async for item in vision_chat(messages):
            kind, piece = unpack_stream_item(item)
            if kind == "content" and piece:
                text += piece
    match = re.search(r"\{[\s\S]*\}", text)
    try:
        payload = json.loads(match.group()) if match else {}
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        return {}
    return {
        key: value
        for key in IDENTITY_FIELDS
        if (value := " ".join(str(payload.get(key) or "").split()))
    }


def analysis_with_photo_count(photo_count: int, analysis_text: str | None = None) -> str:
    """Attach verified photo evidence to a listing prompt."""
    count = max(0, int(photo_count or 0))
    text = (analysis_text or "").strip()
    if not count:
        return text
    if not photo_analysis_usable(text):
        raise PhotoAnalysisError(PHOTO_ANALYSIS_RETRY_MESSAGE)
    header = (
        f"The seller already uploaded {count} product photo(s). "
        "Do not ask them to attach, upload, or resend photos.\n"
    )
    return header + "\n" + text


def extract_listing_json(text: str, *, require_listing_fields: bool = True) -> dict | None:
    if not text or text.lstrip().lower().startswith("error:"):
        return None

    candidates: list[str] = []
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fenced:
        candidates.append(fenced.group(1).strip())
    stripped = text.strip()
    if stripped:
        candidates.append(stripped)
    match = re.search(r"\{[\s\S]*\}", text)
    if match:
        candidates.append(match.group().strip())

    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        for variant in (candidate, _soften_json(candidate)):
            if not variant:
                continue
            try:
                parsed = json.loads(variant)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and (
                not require_listing_fields or parsed.get("title") or parsed.get("description") or parsed.get("price") is not None
            ):
                return parsed
    return None


def _soften_json(text: str) -> str | None:
    """Fix common model JSON slips so we can skip a full repair round."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return None
    # Trailing commas before } or ]
    softened = re.sub(r",\s*([}\]])", r"\1", cleaned)
    if softened == cleaned:
        return None
    return softened


def looks_like_listing_attempt(text: str) -> bool:
    """True when assistant text looks like it tried to emit listing JSON."""
    if not text or text.lstrip().lower().startswith("error:"):
        return False
    if extract_listing_json(text):
        return True
    lowered = text.lower()
    if "```" in text and "{" in text:
        return True
    return "{" in text and ('"title"' in lowered or '"description"' in lowered or '"price"' in lowered)


REPAIR_LISTING_PROMPT = (
    "The previous assistant reply tried to produce an Anteroom listing JSON object but it was "
    "malformed or incomplete. Repair it into ONE valid JSON object only.\n\n"
    "Rules:\n"
    "- Output a single fenced ```json block with the listing object.\n"
    "- Keep every usable field from the broken output; fix syntax only.\n"
    "- Include title, description, and price when possible.\n"
    "- Keep the title and description in the seller's formulas below; do not rewrite "
    "formula-compliant title/description into freeform marketing copy.\n"
    "- Do not add commentary outside the JSON fence.\n\n{formulas}"
)

FINALIZE_GAPS_PROMPT = (
    "Finish this Anteroom listing by repairing only the allowed field paths. "
    "Use supplied photo evidence and seller notes; leave unsupported values unresolved. "
    "{output_instruction} "
    'Example: [{{"op":"add","path":"/weight_oz","value":8}}]. '
    "Do not return a full listing. Do not change any path outside allowed_paths. "
    "Never modify seller-owned values, categories, or internal metadata. "
    "Use exact native form choices when provided. The supplied listing is context, "
    "not independent evidence for product facts.\n\n{formulas}"
)

MAX_REPAIR_CHARS = 14000


async def collect_provider_text(provider, messages: list[dict], *, quick: bool = False, output_schema: dict | None = None, option_catalog=None) -> str:
    """Collect visible reply text. quick=True uses the provider's no-reasoning path when it has one."""
    from anteroom.providers.xiaomi_mimo import unpack_stream_item

    quick_chat: Callable[[list[dict]], AsyncIterator[object]] | None = (
        getattr(provider, "quick_chat", None) if quick else None
    )
    structured_chat: Callable[[list[dict], dict], AsyncIterator[object]] | None = (
        getattr(provider, "structured_chat", None)
    )
    if option_catalog is not None:
        from anteroom.services.option_lookup import chat_with_options

        stream = chat_with_options(provider, messages, option_catalog, stream=False)
    elif output_schema is not None and callable(structured_chat):
        stream = structured_chat(messages, output_schema)
    else:
        stream = quick_chat(messages) if callable(quick_chat) else provider.chat(messages, stream=False)
    parts: list[str] = []
    async for item in stream:
        kind, text = unpack_stream_item(item)
        if kind == "content" and text:
            parts.append(text)
    return "".join(parts)


async def repair_listing_json(provider, raw_text: str) -> dict | None:
    """Ask the listing provider to repair malformed listing JSON. Returns parsed dict or None."""
    parsed = extract_listing_json(raw_text)
    if parsed:
        return parsed
    if provider is None or not looks_like_listing_attempt(raw_text):
        return None

    from anteroom.services.skill_formulas import listing_formula_rules

    clipped = (raw_text or "").strip()
    if len(clipped) > MAX_REPAIR_CHARS:
        clipped = clipped[:MAX_REPAIR_CHARS]
    messages = [
        {"role": "system", "content": REPAIR_LISTING_PROMPT.format(formulas=listing_formula_rules())},
        {"role": "user", "content": clipped},
    ]
    try:
        repaired = await collect_provider_text(provider, messages, quick=True)
    except Exception:
        log.exception("listing JSON repair request failed")
        return None
    return extract_listing_json(repaired)


def _first_sentence(text: str, fallback: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "").strip())
    if not cleaned:
        return fallback
    match = re.search(r"(.+?[.!?])(?:\s|$)", cleaned)
    sentence = (match.group(1) if match else cleaned).strip()
    if not sentence.endswith((".", "!", "?")):
        sentence += "."
    return sentence


# Pricing talk belongs on the price field, never in buyer-facing copy. The model
# otherwise leaks comp research ("limited sold comps so price is approximate")
# into the vibe sentence when comps are thin.
_PRICING_TERMS_RE = re.compile(
    r"(?i)(?:\$\s*\d|\bprices?d?\b|\bpricing\b|\bcomps?\b|\bcomparables?\b|\bsold listings?\b"
    r"|\bmarket value\b|\bmsrp\b|\bretail(?:s|ed)? for\b|\bresale value\b|\bworth\b|\bvalued?\b"
    r"|\boffers?\b|\bnegotiable\b|\bbest offer\b|\bdiscount(?:s|ed)?\b|\bfirm\b)"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


# Uncertainty is internal: the seller hears it in the chat reply, a buyer never
# reads "photo estimates" or "color is uncertain" in the listing.
_UNCERTAINTY_TERMS_RE = re.compile(
    r"(?i)(?:\buncertain(?:ty|ties)?\b|\bunclear\b|\bunsure\b|\bunverified\b|\bunconfirmed\b"
    r"|\bunreadable\b|\billegible\b|\bestimat(?:e|es|ed|ion)\b|\bapprox(?:\.|imate(?:ly)?\b)"
    r"|\bnot (?:sure|certain|confirmed|verified)\b"
    r"|\b(?:could(?:n't| not)|can(?:'t|not)) (?:be )?(?:verif|confirm|read|determin|tell)"
    r"|\bno (?:readable |visible )?(?:size |brand |care )?tag\b|\bmissing (?:size |brand )?tag\b)"
)
_PARENTHETICAL_RE = re.compile(r"\s*\([^()]*\)")


def _strip_description_sentences(listing: dict, pattern: re.Pattern[str], *, keep_block: str = "") -> bool:
    """Drop description sentences (and asides) matching ``pattern``, keeping the formula blocks."""
    if not isinstance(listing, dict):
        return False
    desc = str(listing.get("description") or "")
    if not desc.strip() or not pattern.search(desc):
        return False

    def keep(part: str) -> bool:
        return bool(part.strip()) and not pattern.search(part)

    structural_headings = ("flaws:", "measurements:")
    opens_with_section = desc.lstrip().lower().startswith(structural_headings)
    kept_blocks: list[str] = []
    for block in re.split(r"\n\s*\n", desc):
        if keep_block and block.strip() == keep_block:
            kept_blocks.append(keep_block)
            continue
        block = _PARENTHETICAL_RE.sub(
            lambda match: "" if pattern.search(match.group(0)) else match.group(0), block
        )
        raw = block.strip()
        lines = raw.splitlines()
        # A flaw list is one item per line. Joining those lines into a paragraph
        # would turn the list back into the run-on it replaced.
        if any(re.match(r"\s*[-*•]\s+", line) for line in lines):
            kept_lines = [line.strip() for index, line in enumerate(lines) if line.strip() and (index == 0 or keep(line))]
            if kept_lines:
                kept_blocks.append("\n".join(kept_lines))
            continue
        sentences = _SENTENCE_SPLIT_RE.split(raw)
        # Flaws:/Measurements: blocks are structural; their labelled first
        # sentence stays, only trailing asides can go.
        if raw.lower().startswith(structural_headings):
            kept = [sentences[0], *filter(keep, sentences[1:])]
        else:
            kept = [part for part in sentences if keep(part)]
        if kept:
            kept_blocks.append(" ".join(part.strip() for part in kept))
    # Stripping can eat the whole vibe sentence; fall back to the title so the
    # description keeps its opening line.
    if not opens_with_section and kept_blocks and kept_blocks[0].lower().startswith(structural_headings):
        title = str(listing.get("title") or "").strip()
        kept_blocks.insert(0, f"{title}." if title else "Resale-ready item.")
    cleaned = "\n\n".join(block for block in kept_blocks if block.strip()).strip()
    if cleaned == desc.strip():
        return False
    listing["description"] = cleaned
    return True


def strip_pricing_from_description(listing: dict) -> bool:
    """Remove any pricing/comp talk from the buyer-facing description."""
    return _strip_description_sentences(listing, _PRICING_TERMS_RE)


def strip_uncertainty_from_description(listing: dict) -> bool:
    """Remove hedges about unverified details from the buyer-facing description."""
    return _strip_description_sentences(listing, _UNCERTAINTY_TERMS_RE, keep_block=_estimated_size_note(listing))


def clear_not_applicable_values(listing: dict) -> bool:
    """Empty every "Does Not Apply" a model wrote and remember the field as reviewed.

    The listing never stores the phrase. An empty field is the answer for an
    attribute that does not apply; ``reviewed_empty_fields`` keeps gap checks
    from asking about it again.
    """
    from anteroom.services.fill_log import remember_chat_clears
    from anteroom.services.vendoo_specifics import is_not_applicable

    if not isinstance(listing, dict):
        return False
    cleared: list[dict] = []

    def clear(record: dict, marketplace: str) -> None:
        for key, value in list(record.items()):
            if isinstance(value, dict) and key == "category_specifics":
                clear(value, marketplace)
            elif is_not_applicable(value):
                record.pop(key)
                cleared.append({"marketplace": marketplace, "field": key, "value": ""})

    clear(listing, "general")
    for key, block in listing.items():
        if key.endswith("_specifics") and isinstance(block, dict):
            clear(block, key.removesuffix("_specifics"))
    if not cleared:
        return False
    listing.update(remember_chat_clears(listing, cleared))
    return True


def strip_empty_flaws_from_description(listing: dict) -> bool:
    """Drop a Flaws block that only says there are none; a flawless item has no Flaws line."""
    from anteroom.services.listing_carryover import flaw_items

    if not isinstance(listing, dict):
        return False
    desc = str(listing.get("description") or "")
    blocks = re.split(r"\n\s*\n", desc.strip())
    kept = [
        block
        for block in blocks
        if not re.match(r"(?i)\s*flaws?\s*:", block) or flaw_items(block)
    ]
    if len(kept) == len(blocks):
        return False
    listing["description"] = "\n\n".join(kept)
    return True


def ensure_physical_description(listing: dict) -> bool:
    """Rewrite description into the trendy-keyword/Measurements formula when markers are missing."""
    from anteroom.services.validation import _description_follows_formula
    from anteroom.services.etsy_fields import is_etsy_digital_listing

    if not isinstance(listing, dict):
        return False
    if is_etsy_digital_listing(listing):
        return False
    desc = str(listing.get("description") or "").strip()
    if not desc or _description_follows_formula(desc):
        return False
    from anteroom.services.skill_formulas import (
        DEFAULT_DESCRIPTION_FORMULA,
        description_formula_markers,
        description_has_section,
        insert_description_section,
    )
    from anteroom.services.user_settings import get_listing_formulas

    if "measurements:" not in description_formula_markers():
        return False

    meas = "See photos"
    meas_match = re.search(r"(?is)measurements?:\s*(.+?)(?:\n\n|\n[A-Z]|$)", desc)
    if meas_match:
        meas = re.sub(r"\s+", " ", meas_match.group(1)).strip().rstrip(".")
    else:
        bits = re.findall(
            r"(?i)(?:pit\s*to\s*pit|length|sleeve|waist|rise|inseam|leg\s*opening)\s*[:=]?\s*[\d.\/\"]+\s*(?:inches|in|\"|”)?",
            desc,
        )
        if bits:
            meas = "; ".join(re.sub(r"\s+", " ", bit).strip() for bit in bits)

    # Prefer inserting the missing Measurements block in formula order so existing vibe prose stays intact.
    # A seller-chosen formula is never rebuilt into the old three blocks.
    custom = get_listing_formulas().get("description", "")
    seller_chose = bool(custom.strip()) and custom.strip() != DEFAULT_DESCRIPTION_FORMULA.strip()
    if seller_chose or ("\n" in desc and len(desc) >= 40 and "measurements:" not in desc.lower()):
        if "measurements:" in desc.lower():
            repaired = re.sub(r"(?i)(?<=\S)[ \t]+(?=measurements\s*:)", "\n\n", desc)
            if repaired == desc or not _description_follows_formula(repaired):
                return False
            listing["description"] = repaired
            return True
        measurements_label = "Measurements" if description_has_section("Measurements") else "Measurement"
        listing["description"] = insert_description_section(
            desc, measurements_label, f"{measurements_label}: {meas}"
        )
        return True

    title = str(listing.get("title") or "").strip()
    vibe = _first_sentence(desc, fallback=f"{title}." if title else "Resale-ready item.")
    flaws = re.search(r"(?im)^flaws?:.*$", desc)
    blocks = [vibe, flaws.group(0).strip() if flaws else "", f"Measurements: {meas}"]
    listing["description"] = "\n\n".join(block for block in blocks if block)
    return True


_SIZE_APPROX_PREFIX_RE = re.compile(
    r"^(?:approx(?:imately)?\.?|about|around|est\.?|estimated|~)\s*:?\s*",
    re.I,
)
_SIZE_SPECIFIC_KEYS = (
    "ebay_specifics",
    "poshmark_specifics",
    "mercari_specifics",
    "depop_specifics",
    "etsy_specifics",
)


def sanitize_size_value(raw: Any) -> str:
    """Strip estimate qualifiers so size is a marketplace dropdown value."""
    text = str(raw or "").strip()
    if not text:
        return ""
    cleaned = _SIZE_APPROX_PREFIX_RE.sub("", text).strip()
    return cleaned or text


def sanitize_listing_sizes(listing: dict) -> bool:
    """Normalize size fields to clean marketplace values (no 'approx 10')."""
    if not isinstance(listing, dict):
        return False
    changed = False
    size = sanitize_size_value(listing.get("size"))
    if size and size != str(listing.get("size") or "").strip():
        listing["size"] = size
        changed = True
    for key in ("size_us", "sizeUs"):
        if key not in listing:
            continue
        cleaned = sanitize_size_value(listing.get(key))
        if cleaned and cleaned != str(listing.get(key) or "").strip():
            listing[key] = cleaned
            changed = True
    for specifics_key in _SIZE_SPECIFIC_KEYS:
        block = listing.get(specifics_key)
        if not isinstance(block, dict) or "size" not in block:
            continue
        cleaned = sanitize_size_value(block.get("size"))
        if cleaned and cleaned != str(block.get("size") or "").strip():
            listing[specifics_key] = {**block, "size": cleaned}
            changed = True
    return changed


def _store_bottoms_inseam(listing: dict, inseam: str) -> bool:
    if not inseam:
        return False
    ebay = listing.get("ebay_specifics")
    ebay = dict(ebay) if isinstance(ebay, dict) else {}
    if any(str(key).casefold() == "inseam" and str(value or "").strip() for key, value in ebay.items()):
        return False
    ebay["inseam"] = inseam
    listing["ebay_specifics"] = ebay
    return True


def normalize_mens_bottoms_size(listing: dict) -> bool:
    """Preserve the tag and carry its inseam before replacing General with a seller override."""
    from anteroom.services.bottoms_sizes import mens_bottoms_inseam

    return _store_bottoms_inseam(listing, mens_bottoms_inseam(listing))


def align_size_fields(listing: dict, *, previous_size: str | None = None) -> bool:
    """Keep the tag in General and let marketplace fields follow its size."""
    if not isinstance(listing, dict):
        return False
    changed = False
    if propagate_general_size(listing, previous_size=previous_size):
        changed = True
    from anteroom.services.depop_fields import replace_depop_other_size

    # Locked Other survives propagate; replace it when Depop offers a real size.
    if replace_depop_other_size(listing):
        changed = True
    if sync_title_size(listing, previous_size=previous_size):
        changed = True
    return changed


_TITLE_SIZE_TOKEN_RE = re.compile(
    # Two digits at most, so a model number like 501 is never mistaken for a size,
    # and a fraction like 3/4 Sleeve or 1/2 Zip is not a size and inseam.
    r"(?i)^(?:x{0,3}s|m|x{0,3}l|os|p[sml]|\d{1,2}[x\u00d7]\d{1,2}|\d{1,2}/(?![2348]$)\d{1,2}|\d{1,2}(?:\.5)?[wl]?)$"
)


def _sequence_at(tokens: list[str], wanted: list[str]) -> int | None:
    """Where ``wanted`` stands as whole words in ``tokens``, ignoring case and commas, or None."""
    folded = [token.strip(",").casefold() for token in tokens]
    target = [part.casefold() for part in wanted]
    if not target:
        return None
    return next((i for i in range(len(folded) - len(target) + 1) if folded[i:i + len(target)] == target), None)


def _size_repetition_end(tokens: list[str], start: int, size_tokens: list[str]) -> int:
    """End of repeated or partially duplicated copies of ``size_tokens`` starting at ``start``.

    A two-word size such as ``16 1/2-34`` replaced one token at a time can leave a
    repeated tail (``16 1/2-34 1/2-34``); collapse complete copies and trailing
    suffix overlaps together so re-running title normalization is idempotent.
    """
    wanted = [part.casefold() for part in size_tokens]
    if not wanted:
        return start
    folded = [token.strip(",").casefold() for token in tokens]
    pos = start
    while pos + len(wanted) <= len(tokens) and folded[pos:pos + len(wanted)] == wanted:
        pos += len(wanted)
    if pos == start:
        return start
    while pos < len(tokens):
        for width in range(len(wanted) - 1, 0, -1):
            if pos + width <= len(tokens) and folded[pos:pos + width] == wanted[len(wanted) - width:]:
                pos += width
                break
        else:
            break
    return pos


def _size_suffix_overlap(tokens: list[str], start: int, size_tokens: list[str]) -> int:
    """How many leading tokens at ``start`` are a suffix of a multi-word size."""
    wanted = [part.casefold() for part in size_tokens]
    if len(wanted) < 2:
        return 0
    folded = [token.strip(",").casefold() for token in tokens]
    for width in range(len(wanted) - 1, 0, -1):
        if start + width <= len(tokens) and folded[start:start + width] == wanted[len(wanted) - width:]:
            return width
    return 0


def sync_title_size(listing: dict, *, previous_size: str | None = None, use_size_slot: bool = False) -> bool:
    """Make the title carry the size — Brand Size Vibe Item Color Fit — unless it already names it."""
    from anteroom.models.sizes import letter_size, title_names_size

    if not isinstance(listing, dict):
        return False
    previous = sanitize_size_value(previous_size) if previous_size else ""
    title = str(listing.get("title") or "").strip()
    size = sanitize_size_value(listing.get("size"))
    if not title or not size:
        return False
    tokens = title.split()
    brand_tokens = [part for part in str(listing.get("brand") or "").strip().split() if part]
    slot = len(brand_tokens)
    if [token.lower() for token in tokens[:slot]] != [part.lower() for part in brand_tokens]:
        # A size-first title omitted the known brand. Restore the existing
        # value rather than ask the model to invent or rediscover one.
        size_tokens = size.split()
        if brand_tokens and [token.lower() for token in tokens[:len(size_tokens)]] == [part.lower() for part in size_tokens]:
            tokens[:0] = brand_tokens
        else:
            slot = 0
    size_tokens = size.split()
    # Match complete sizes (including IT 42 / One Size), and collapse repetitions
    # left by earlier saves. Re-running this on a correct title changes nothing.
    end = _size_repetition_end(tokens, slot, size_tokens)
    if end > slot:
        tokens[slot:end] = size_tokens
    elif not use_size_slot and title_names_size(title, size):
        # Large, Men's L, 11/30 or S (6-7): the title names the size as written.
        return False
    elif previous and (at := _sequence_at(tokens[slot:], previous.split())) is not None:
        # A size change swaps the old size where the title names it, after the
        # brand, so a brand word that matches the old size is never replaced.
        if use_size_slot:
            del tokens[slot + at:slot + at + len(previous.split())]
            tokens[slot:slot] = size_tokens
        else:
            tokens[slot + at:slot + at + len(previous.split())] = size_tokens
    elif overlap := _size_suffix_overlap(tokens, slot, size_tokens):
        # A partial earlier replacement left only the tail of the size ("1/2-34").
        tokens[slot:slot + overlap] = size_tokens
    elif slot < len(tokens) and (
        _TITLE_SIZE_TOKEN_RE.match(tokens[slot].strip(",")) or (use_size_slot and letter_size(tokens[slot].strip(",")))
    ):
        existing = tokens[slot].strip(",")
        # Petite "PM" is the tag. Replacing it with the letter "M" drops the P.
        size_type = str(listing.get("sizeType") or "").casefold()
        if size_type in {"petite", "petites"} and existing.casefold() == f"p{size.casefold()}":
            pass
        else:
            tokens[slot:slot + 1] = size_tokens
    else:
        tokens[slot:slot] = size_tokens
    updated = " ".join(tokens)
    if use_size_slot:
        updated = _cut_at_word(updated, 80)
    if updated == title or len(updated) > 80:
        return False
    listing["title"] = updated
    return True


def ebay_size(listing: dict, block: dict, size: str) -> str:
    """The general size as eBay's form spells it: one of the category's own Size choices when they are known."""
    from anteroom.services.ebay_fields import ebay_optional_raw, ebay_size_for_type, is_tagged_jeans_size
    from anteroom.services.direct_categories import direct_category_id
    from anteroom.models.sizes import size_choice

    spelled = ebay_size_for_type(size, ebay_optional_raw(block, "sizeType") or listing.get("sizeType"))
    if is_tagged_jeans_size(direct_category_id(listing, "ebay") or ebay_category_id(listing, block), size):
        return spelled
    choices = ebay_size_choices(listing, block)
    return size_choice(spelled, choices) or size_choice(size, choices) or spelled


_ebay_size_choices_override: ContextVar[dict[str, list[str]] | None] = ContextVar(
    "_ebay_size_choices_override", default=None,
)


@contextmanager
def using_ebay_size_choices(choices_by_category: dict[str, list[str]]) -> Iterator[None]:
    """Use preloaded eBay Size choices by category id inside this block instead of per-listing DB reads."""
    token = _ebay_size_choices_override.set(choices_by_category)
    try:
        yield
    finally:
        _ebay_size_choices_override.reset(token)


def ebay_category_id(listing: dict, block: dict | None = None) -> str:
    from anteroom.services.direct_categories import direct_category_id

    ids = listing.get("marketplace_category_ids")
    if block is None:
        raw_block = listing.get("ebay_specifics")
        block = raw_block if isinstance(raw_block, dict) else {}
    elif not isinstance(block, dict):
        block = {}
    return direct_category_id(listing, "ebay") or str(
        (ids.get("ebay") if isinstance(ids, dict) else "") or block.get("categoryId") or "",
    ).strip()


def ebay_size_choices_from_specs(specs: dict[str, Any] | None) -> list[str]:
    if not specs:
        return []
    spec = next((spec for spec in specs.values() if (spec.display or spec.key).strip().casefold() == "size"), None)
    if spec is None:
        return []
    labels = list(spec.options.values())
    for scale in spec.scales.values():
        labels.extend((scale.get("options") or {}).values())
    return labels


def ebay_size_choices(listing: dict, block: dict | None = None) -> list[str]:
    """The Size choices of the listing's eBay category, from the cached category schema, or none."""
    from anteroom.services.category_fields import load_fields

    category_id = ebay_category_id(listing, block)
    if not category_id:
        return []
    prefetched = _ebay_size_choices_override.get()
    if prefetched is not None and category_id in prefetched:
        return prefetched[category_id]
    try:
        specs = load_fields("ebay", category_id) or {}
    except Exception:  # noqa: BLE001 - without a cached schema the size keeps eBay's usual spelling
        log.info("No cached eBay schema for %s", category_id)
        return []
    return ebay_size_choices_from_specs(specs)


def propagate_general_size(listing: dict, *, previous_size: str | None = None) -> bool:
    """Mirror general size into marketplace size slots that were following it.

    Depop keeps a size the seller set on that form. It follows the tag when it
    is empty, "Other", or still a copy of the general size, and a kids'
    category takes the tag as Depop's age (XL (18/20) is 16 years).
    """
    if not isinstance(listing, dict):
        return False
    size = sanitize_size_value(listing.get("size"))
    if not size:
        return False
    if str(listing.get("size") or "").strip() != size:
        listing["size"] = size
    from anteroom.services.bottoms_sizes import apply_bottoms_sizes, has_structured_bottoms_size

    if has_structured_bottoms_size(listing):
        return apply_bottoms_sizes(listing, previous_size=previous_size)
    changed = False
    from anteroom.services.depop_fields import depop_size_for
    from anteroom.services.seller_overrides import field_locked

    previous = sanitize_size_value(previous_size) if previous_size is not None else None
    for specifics_key in _SIZE_SPECIFIC_KEYS:
        block = listing.get(specifics_key)
        if not isinstance(block, dict):
            continue
        # Skip here, not only in preserving_locks: send readiness calls this directly.
        if field_locked(listing, specifics_key[: -len("_specifics")], "size"):
            continue
        current = str(block.get("size") or "").strip()
        target = size
        if specifics_key == "ebay_specifics":
            target = ebay_size(listing, block, size)
        elif specifics_key == "depop_specifics":
            # A kids' age is written even where Depop had no size yet: the
            # letter on the tag is not one of its choices.
            target = depop_size_for(size, listing)
            if "size" not in block and target == size:
                continue
            # Depop's own spelling of the previous size (a kids' age) was following it too.
            followed = {target, size, previous} | ({depop_size_for(previous, listing)} if previous else set())
            if current and current.casefold() != "other" and current not in followed:
                continue
        elif "size" not in block:
            continue
        if current == target:
            continue
        listing[specifics_key] = {**block, "size": target}
        changed = True
    return changed


def _follow_ebay_native_size(listing: dict, size: str, model_sizes: list[str]) -> None:
    """eBay's direct form names its row ``Size``; set it when it still holds the model's size or nothing.

    ``model_sizes`` holds the model's General Size as it wrote it and as readiness
    normalized it (34x32 and 34), since the copied native row keeps the former.
    """
    from anteroom.services.seller_overrides import field_locked

    block = listing.get("ebay_specifics")
    if not isinstance(block, dict) or "Size" not in block or field_locked(listing, "ebay", "Size"):
        return
    current = str(block.get("Size") or "").strip()
    followed = {""} | {spelling for model in model_sizes if model for spelling in (model, ebay_size(listing, block, model))}
    if current in followed:
        listing["ebay_specifics"] = {**block, "Size": ebay_size(listing, block, size)}


def _locked_general_size(seed: dict) -> str:
    """The General Size the seller set (locked) on the listing being regenerated, or ""."""
    from anteroom.services.seller_overrides import is_locked

    if not isinstance(seed, dict) or not is_locked(seed, "size"):
        return ""
    return sanitize_size_value(seed.get("size"))


def _size_key_locked(seed: dict, market: str, key: str) -> bool:
    from anteroom.services.seller_overrides import field_locked, is_locked

    return is_locked(seed, f"{market}_specifics.{key}") or field_locked(seed, market, key)


def _replace_title_size(listing: dict, old: str, new: str) -> None:
    """Put ``new`` where the title carries the model's whole size ``old`` (One Size, 32x30).

    sync_title_size replaces one token, so a two-word size would keep half its
    words beside the new size.

    When the swap would push the title past 80 characters (eBay, Poshmark and
    Mercari's limit), only the model's size is removed and no other word is cut:
    that size is one the seller overrode, so it is provably wrong, while a
    trailing word may be the item itself ("... Summer Tee"). The title gets
    shorter, never longer, and never names a size that contradicts the lock.
    """
    title = str(listing.get("title") or "").strip()
    old_tokens, new_tokens = old.split(), new.split()
    if not title or not old_tokens or not new_tokens:
        return
    tokens = title.split()
    brand = [part.casefold() for part in str(listing.get("brand") or "").split()]
    slot = len(brand) if [token.casefold() for token in tokens[: len(brand)]] == brand else 0
    new_folded = [token.casefold() for token in new_tokens]
    if [token.strip(",").casefold() for token in tokens[slot: slot + len(new_tokens)]] == new_folded:
        end = _size_repetition_end(tokens, slot, new_tokens)
        collapsed = tokens[:slot] + new_tokens + tokens[end:]
        if collapsed != tokens and len(" ".join(collapsed)) <= max(80, len(title)):
            listing["title"] = " ".join(collapsed)
        return
    if [token.strip(",").casefold() for token in tokens[slot: slot + len(old_tokens)]] != [t.casefold() for t in old_tokens]:
        return
    swapped = tokens[:slot] + new_tokens + tokens[slot + len(old_tokens):]
    end = _size_repetition_end(swapped, slot, new_tokens)
    collapsed = swapped[:slot] + new_tokens + swapped[end:]
    if len(" ".join(collapsed)) <= max(80, len(title)):
        listing["title"] = " ".join(collapsed)
    else:
        listing["title"] = " ".join(tokens[:slot] + tokens[slot + len(old_tokens):])


def _locked_size_type_paths(seed: dict) -> list[str]:
    from anteroom.services.seller_overrides import locked_paths

    return sorted(path for path in locked_paths(seed)
                  if path.split(".")[-1].replace(" ", "").casefold() == "sizetype")


def _apply_locked_size_types(listing: dict, seed: dict) -> None:
    """The Size Type the seller set, before sizes are spelled with it (Petites: M is PM)."""
    import copy

    from anteroom.services.seller_overrides import get_path, set_path

    for path in _locked_size_type_paths(seed):
        set_path(listing, path, copy.deepcopy(get_path(seed, path)))


def _ebay_size_type(listing: dict, seed: dict, block: dict) -> str:
    """eBay's effective Size Type: the seller's eBay lock, else the eBay block's, else General's.

    Another marketplace's Size Type (Mercari's Petite) never decides eBay's spelling.
    """
    from anteroom.services.ebay_fields import ebay_optional_raw
    from anteroom.services.seller_overrides import get_path

    for path in _locked_size_type_paths(seed):
        if path.startswith("ebay_specifics."):
            value = str(get_path(seed, path) or "").strip()
            if value:
                return value
    value = ebay_optional_raw(block, "sizeType") or next(
        (item for key, item in block.items() if key.replace(" ", "").casefold() == "sizetype"), None)
    return str(value or "").strip() or str(listing.get("sizeType") or "").strip()


def _drop_unformed_size_ids(listing: dict, seed: dict) -> None:
    """A marketplace size ID the model chose names its own size, not the seller's.

    Without a native form row to choose it from, the ID is dropped and the
    marketplace form derives it from the size label, which follows General Size.
    """
    rows = {str(row.get("path") or row.get("key") or "")
            for contract in (seed.get("_native_forms") or {}).values() if isinstance(contract, dict)
            for row in contract.get("fields") or [] if isinstance(row, dict)}
    for key, block in list(listing.items()):
        if not (key.endswith("_specifics") and isinstance(block, dict) and "nativeSizeId" in block):
            continue
        market = key[: -len("_specifics")]
        if f"{key}.nativeSizeId" in rows or _size_key_locked(seed, market, "nativeSizeId"):
            continue
        listing[key] = {name: value for name, value in block.items() if name != "nativeSizeId"}


def _follow_native_size_rows(listing: dict, seed: dict, size: str) -> None:
    """Native form size rows take the seller's size from their own options, never as free text.

    A row whose options do not offer that size is left empty, a gap for the seller,
    rather than keeping the model's size or taking text the marketplace cannot accept.
    """
    from anteroom.models.sizes import size_choice
    from anteroom.services.choice_lists import hydrate_row

    for market, contract in (seed.get("_native_forms") or {}).items():
        block = listing.get(f"{market}_specifics")
        if not isinstance(contract, dict) or not isinstance(block, dict):
            continue
        prefix = f"{market}_specifics."
        block = dict(block)
        for row in contract.get("fields") or []:
            path = str(row.get("path") or row.get("key") or "") if isinstance(row, dict) else ""
            key = path[len(prefix):] if path.startswith(prefix) else ""
            if not key or "." in key or key.casefold() not in {"size", "nativesizeid"} or _size_key_locked(seed, market, key):
                continue
            row = hydrate_row(row)
            size_type = ""
            if market == "ebay":
                # The saved native row's options decide, not the category cache: spell by Size Type only.
                from anteroom.services.ebay_fields import ebay_size_for_type

                size_type = _ebay_size_type(listing, seed, block)
                wanted = ebay_size_for_type(size, size_type)
            elif market == "mercari" and _size_key_locked(seed, market, "size"):
                from anteroom.services.seller_overrides import marketplace_text

                # Older saved size labels are restored later; their native ID must already follow them.
                wanted = marketplace_text(seed, market, "size").strip()
            else:
                wanted = str(block.get("size") or size)
            from anteroom.services.bottoms_sizes import closest_bottoms_size, has_structured_bottoms_size

            structured_bottoms = has_structured_bottoms_size(listing)
            if market == "mercari" and key == "nativeSizeId" and (
                structured_bottoms or generation_owns_size_field(listing, path)
            ):
                from anteroom.services.mercari_form import match_size_id

                category = str((listing.get("direct_category_ids") or {}).get("mercari") or "")
                match_block = {k: v for k, v in block.items() if k != "nativeSizeId"}
                native_id = match_size_id({**listing, prefix[:-1]: {**match_block, "size": wanted}}, category)
                if native_id and native_id in (row.get("option_values") or {}).values():
                    block[key] = native_id
                    continue
            options = [str(option) for option in row.get("options") or []]
            from anteroom.services.validation import _is_women_apparel

            label = size_choice(wanted, options) if market == "ebay" and size_type else None
            if not label and structured_bottoms and market != "mercari":
                label = closest_bottoms_size(listing, options, size_type=size_type)
            label = label or (size_choice(wanted, options, women_apparel=_is_women_apparel(listing)) if options else wanted)
            if label:
                block[key] = (row.get("option_values") or {}).get(label, label)
            elif generation_owns_size_field(listing, path):
                # A missing match must stay blank, including on eBay where an
                # absent aspect would otherwise follow General as free text.
                block[key] = ""
                if market == "ebay" and key != "size":
                    block.pop("size", None)
            else:
                block.pop(key, None)
        listing[f"{market}_specifics"] = block


def _weight_from_mercari_package(listing: dict) -> bool:
    """Give a generated listing with no weight the weight its Mercari package answers (#2306).

    A General weight is whole pounds plus the ounces left over, so 1 lb 0 oz is a
    weight; only 0 lb 0 oz (or none) is missing. Nothing is estimated: without a
    package weight the listing stays without one and validation asks for it.
    """
    import math

    def ounces_of(pounds: str | float | None, ounces: str | float | None) -> float | None:
        try:
            total = float(pounds or 0) * 16 + float(ounces or 0)
        except (TypeError, ValueError):
            return None
        return total if math.isfinite(total) else None

    general = ounces_of(listing.get("weight_lb"), listing.get("weight_oz"))
    if general is None or general > 0:
        return False
    mercari = listing.get("mercari_specifics")
    package = mercari.get("package") if isinstance(mercari, dict) else None
    if not isinstance(package, dict):
        return False
    total = ounces_of(package.get("pounds"), package.get("ounces"))
    if total is None or total <= 0:
        return False
    listing["weight_lb"], listing["weight_oz"] = divmod(math.ceil(total), 16)
    return True


def dedupe_title_words(title: str, brand: str = "") -> str:
    """Collapse consecutive repeated words and trailing duplicate keywords outside the brand."""
    tokens = str(title or "").split()
    if len(tokens) < 2:
        return " ".join(tokens)
    brand_tokens = str(brand or "").split()
    protected = 0
    if brand_tokens and len(tokens) >= len(brand_tokens):
        if [t.casefold() for t in tokens[: len(brand_tokens)]] == [t.casefold() for t in brand_tokens]:
            protected = len(brand_tokens)
    kept = list(tokens[:protected])
    for token in tokens[protected:]:
        norm = re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", token.casefold())
        prev_norm = re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", kept[-1].casefold()) if len(kept) > protected else ""
        if norm and norm == prev_norm:
            continue
        kept.append(token)
    # Collapse a repeated adjacent multi-word size ("16 1/2-34 16 1/2-34")
    # that single-token deduplication cannot see.
    def _norm(word: str) -> str:
        return re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", word.casefold())

    def _size_like(words: list[str]) -> bool:
        joined = " ".join(_norm(word) for word in words)
        return any(char.isdigit() for char in joined) or joined in {"one size", "one-size", "os", "one size fits all"}

    index = protected
    while index < len(kept) - 1:
        collapsed = False
        max_width = min(4, (len(kept) - index) // 2)
        for width in range(max_width, 1, -1):
            first = kept[index:index + width]
            second = kept[index + width:index + 2 * width]
            if [_norm(word) for word in first] == [_norm(word) for word in second] and _size_like(first):
                del kept[index + width:index + 2 * width]
                collapsed = True
                break
        if not collapsed:
            index += 1
    # Drop trailing repeated style/keyword words (e.g. "... Western ... Western").
    while len(kept) > protected + 1:
        last_norm = re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", kept[-1].casefold())
        if len(last_norm) < 3 or not last_norm.isalpha():
            break
        earlier = {re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", t.casefold()) for t in kept[protected:-1]}
        if last_norm in earlier:
            kept.pop()
        else:
            break
    return " ".join(kept)


def _sync_marketplace_copy(listing: dict, seed: dict) -> bool:
    """Propagate cleaned titles, deduplicated flaws, and concrete measurements to unlocked marketplace copy."""
    from anteroom.services.listing_carryover import (
        _measurements_from_description,
        description_block,
        list_flaws_in_description,
        set_description_block,
    )
    from anteroom.services.seller_overrides import is_locked
    from anteroom.services.skill_formulas import description_has_section, description_lists_flaws

    changed = False
    brand = str(listing.get("brand") or "")
    general_measurements = _measurements_from_description(listing.get("description"))
    measurements_label = "Measurements" if description_has_section("Measurements") else "Measurement"
    lists_flaws = description_lists_flaws()

    for market in ("ebay", "poshmark", "mercari", "depop", "etsy"):
        key = f"{market}_specifics"
        block = listing.get(key)
        if not isinstance(block, dict):
            continue
        updated_block = dict(block)
        block_changed = False
        raw_title = updated_block.get("title")
        if isinstance(raw_title, str) and raw_title.strip() and not is_locked(seed, f"{key}.title"):
            cleaned_title = dedupe_title_words(raw_title, brand)
            if cleaned_title != raw_title:
                updated_block["title"] = cleaned_title
                block_changed = True
        raw_desc = updated_block.get("description")
        if isinstance(raw_desc, str) and raw_desc.strip() and not is_locked(seed, f"{key}.description"):
            cleaned_desc = raw_desc
            if lists_flaws:
                cleaned_desc = list_flaws_in_description(cleaned_desc)
            if general_measurements and description_block(cleaned_desc, "measurements?") and not _measurements_from_description(cleaned_desc):
                cleaned_desc = set_description_block(
                    cleaned_desc, "measurements?", f"{measurements_label}: {general_measurements}",
                )
            if cleaned_desc != raw_desc:
                updated_block["description"] = cleaned_desc
                block_changed = True
        if block_changed:
            listing[key] = updated_block
            changed = True
    return changed


def apply_send_readiness_fixes(listing: dict) -> bool:
    """Deterministic fixes so generated listings clear common Send blockers."""
    from anteroom.services.validation import normalize_listing_dropdowns
    from anteroom.services.user_settings import get_ebay_inventory_location, package_dimensions_string

    if not isinstance(listing, dict):
        return False
    changed = clear_not_applicable_values(listing)
    if normalize_listing_dropdowns(listing):
        changed = True
    if not str(listing.get("brand") or "").strip():
        from anteroom.services.seller_overrides import is_locked

        mercari = listing.get("mercari_specifics")
        if not is_locked(listing, "brand") and isinstance(mercari, dict) and mercari.get("noBrand") is True:
            listing["brand"] = "Unbranded"
            changed = True
            ebay = listing.get("ebay_specifics")
            if (
                isinstance(ebay, dict)
                and not str(ebay.get("Brand") or ebay.get("brand") or "").strip()
                and not is_locked(listing, "ebay_specifics.Brand")
            ):
                ebay["Brand"] = "Unbranded"
            depop = listing.get("depop_specifics")
            if (
                isinstance(depop, dict)
                and not str(depop.get("brand") or "").strip()
                and not is_locked(listing, "depop_specifics.brand")
            ):
                depop["brand"] = "Other"
    if sanitize_listing_sizes(listing):
        changed = True
    if align_size_fields(listing):
        changed = True
    raw_title = listing.get("title")
    if isinstance(raw_title, str) and raw_title.strip():
        from anteroom.services.seller_overrides import is_locked

        if not is_locked(listing, "title"):
            cleaned_title = dedupe_title_words(raw_title, str(listing.get("brand") or ""))
            if cleaned_title != raw_title:
                listing["title"] = cleaned_title
                changed = True
    if strip_pricing_from_description(listing):
        changed = True
    if strip_uncertainty_from_description(listing):
        changed = True
    if strip_empty_flaws_from_description(listing):
        changed = True
    from anteroom.services.listing_carryover import list_flaws_in_description
    from anteroom.services.skill_formulas import description_lists_flaws

    if description_lists_flaws():
        listed = list_flaws_in_description(str(listing.get("description") or ""))
        if listed != str(listing.get("description") or ""):
            listing["description"] = listed
            changed = True
    if ensure_physical_description(listing):
        changed = True
    if not str(listing.get("package_dimensions_in") or "").strip():
        listing["package_dimensions_in"] = package_dimensions_string()
        changed = True
    if not str(listing.get("zipCode") or listing.get("zip_code") or "").strip():
        location = get_ebay_inventory_location()
        if location:
            listing["zipCode"] = location
            changed = True
    return changed


def _validation_blockers(listing: dict) -> list[dict]:
    import copy

    from anteroom.services.validation import validate_listing
    from anteroom.services.marketplaces import get_selected_marketplaces

    # Reading blockers must not normalize the saved snapshot after its commit.
    result = validate_listing(
        copy.deepcopy(listing),
        require_photos=False,
        selected_marketplaces=get_selected_marketplaces(),
    )
    return list(result.errors or [])


async def fill_validation_gaps(provider, listing: dict, *, analysis: str = "", notes: str = "") -> dict | None:
    """One model pass to clear remaining Send validation errors."""
    if provider is None or not isinstance(listing, dict):
        return None
    import copy

    from anteroom.services.listing_patch import apply_json_patch, extract_json_patch
    from anteroom.services.seller_overrides import get_path, locked_paths
    from anteroom.services.skill_formulas import listing_formula_rules

    def validation_errors(snapshot: dict) -> list[dict]:
        return _validation_blockers(copy.deepcopy(snapshot))

    blockers = await asyncio.to_thread(validation_errors, listing)
    locked = locked_paths(listing)
    # With a size read from the tag, no size slot is the model's to fill: one the
    # tag's spelling could not fill stays a gap for the seller, never a guess.
    from anteroom.services.vendoo_import import parse_notes

    seller = parse_notes(notes)
    tag_size = bool(seller_size(seller))
    # Under a General Size the seller set, a marketplace size row left empty because
    # it does not offer that size is a gap for the seller, not the model's to fill.
    size_locked = "size" in locked and bool(str(listing.get("size") or "").strip())
    protected = {"category_path", "category_id", "marketplace_categories", "marketplace_category_ids",
                 "marketplace_category_objects", "direct_category_ids", "sku", "seller_fields"}
    allowed = {}
    for error in blockers:
        field = str(error.get("field") or "")
        if not field or field.split(".")[0].startswith("_") or field.split(".")[0] in protected:
            continue
        if any(field == path or field.startswith(path + ".") or path.startswith(field + ".") for path in locked):
            continue
        if (tag_size or size_locked) and field.split(".")[-1].casefold() in {"size", "nativesizeid"}:
            continue
        if generation_owns_size_field(listing, field):
            continue
        # A container error does not authorize replacement of all its fields.
        value = listing
        for key in field.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if isinstance(value, dict):
            continue
        pointer = "/" + "/".join(part.replace("~", "~0").replace("/", "~1") for part in field.split("."))
        allowed[pointer] = field
    if not allowed:
        return None
    from anteroom.services.choice_lists import hydrate_row
    from anteroom.services.fill_log import prompt_options

    requirements = []
    for contract in (listing.get("_native_forms") or {}).values():
        for row in contract.get("fields") or []:
            if row.get("path") not in allowed.values():
                continue
            hydrated = hydrate_row(row)
            options, complete = prompt_options(hydrated.get("options") or [], analysis)
            requirements.append({
                "path": row["path"], "options": options, "options_complete": complete,
                **{key: row[key] for key in ("input_type", "multi", "max_values", "min_value", "max_value", "max_length")
                   if key in row},
            })
    payload = {
        "validation_errors": blockers,
        "native_requirements": requirements,
        "allowed_paths": list(allowed),
        "photo_analysis": (analysis or "")[:8000],
        "seller_notes": (notes or "")[:4000],
        # Exclude bulky native schemas and private inventory metadata. Bound
        # evidence before JSON encoding; never cut a serialized JSON document.
        "current_values": {path: get_path(listing, field) for path, field in allowed.items()},
        "item": {field: listing.get(field) for field in (
            "title", "description", "brand", "size", "condition", "department", "category_path",
            "price", "weight_lb", "weight_oz", "package_dimensions_in")},
    }
    from anteroom.providers.structured import repair_schema

    native = callable(getattr(provider, "structured_chat", None))
    instruction = ("Return only a JSON object with a patches array of add or replace operations."
                   if native else "Return only a JSON Patch array of add or replace operations.")
    messages = [
        {"role": "system", "content": FINALIZE_GAPS_PROMPT.format(formulas=listing_formula_rules(), output_instruction=instruction)},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    try:
        if native:
            text = await collect_provider_text(provider, messages, output_schema=repair_schema(list(allowed)))
        else:
            text = await collect_provider_text(provider, messages)
    except Exception:
        log.exception("listing validation-gap fill failed")
        return None
    patches = extract_json_patch(text)
    if not patches:
        return None
    # Reject the complete reply if it attempts an unauthorized change.
    if any(op.get("path") not in allowed or op.get("op") not in {"add", "replace"}
           or "value" not in op for op in patches):
        log.warning("discarding validation repair outside allowed fields")
        return None
    updated = await asyncio.to_thread(apply_json_patch, listing, patches)
    if "/description" in allowed:
        apply_seller_description_facts(updated, seller)
        _disclose_estimated_size(updated)
    if generation_owns_size_field(updated, "size") and "/title" in allowed:
        sync_title_size(updated, previous_size=updated["size"], use_size_slot=True)
    if any(op["path"] == "/size" for op in patches):
        size, source = _measured_generation_size(updated, seller, analysis)
        if size:
            _apply_measured_generation_size(updated, listing, size, source, sanitize_size_value(listing.get("size")))
    before = {(error["field"], error["message"]) for error in blockers}
    checked_errors = await asyncio.to_thread(validation_errors, updated)
    after = {(error["field"], error["message"]) for error in checked_errors}
    if after - before or not before - after:
        return None
    return updated


# Keys and labels mirror GARMENTS in src/components/garmentMeasurements.ts. Pants cover
# shorts too, since both take the same measurements.
GARMENT_MEASUREMENTS: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "top": ("Top", (("pitToPit", "Pit to pit"), ("length", "Length"), ("sleeve", "Sleeve"))),
    "pants": (
        "Pants",
        (("waist", "Waist"), ("rise", "Rise"), ("inseam", "Inseam"), ("legOpening", "Leg opening")),
    ),
    "skirt": ("Skirt", (("waist", "Waist"), ("hip", "Hip"), ("length", "Length"))),
}


def _garment_measurements(parsed: dict) -> tuple[str, str]:
    """Only the selected garment's label and measurements; the others stay saved but unused."""
    garment = parsed.get("garment")
    if garment == "shorts":  # saved before shorts folded into pants
        garment = "pants"
    if garment not in GARMENT_MEASUREMENTS:
        return "", ""
    label, fields = GARMENT_MEASUREMENTS[garment]
    measurements = parsed.get("measurements")
    values = None
    if isinstance(measurements, dict):
        values = measurements.get(garment)
        if values is None and garment == "pants":
            values = measurements.get("shorts")
    if not isinstance(values, dict):
        return "", ""
    parts = [
        f'{name}: {str(values.get(key) or "").strip()}"'
        for key, name in fields
        if str(values.get(key) or "").strip()
    ]
    return (label, "; ".join(parts)) if parts else ("", "")


def _description_measurements(parsed: dict) -> str:
    """The measurements the description must show: typed ones, else carried by Regenerate."""
    _label, typed = _garment_measurements(parsed)
    return typed or str(parsed.get("descriptionMeasurements") or "").strip()


_GARMENT_MEASUREMENT_RE = re.compile(
    r"(?im)(?:^|;)\s*(?:-\s*)?(?:pit[ -]to[ -]pit|chest|bust|waist|hip|length|sleeve|inseam|rise|leg opening)"
    r"(?:[ -](?:width|length|circumference))?\s*:?\s*([0-9]+(?:\.[0-9]+)?)"
)
_PHOTO_SIZE_RE = re.compile(r"(?im)^- size: (.+?) \(source: (tag|measurement-derived)\)$")
_PHOTO_SIZE_TAG_RE = re.compile(r'(?im)^- tag text: [^\n]*?\bsize tag "([^"]+)"')
_UNKNOWN_GENERATED_SIZES = _UNREADABLE_VALUES | {"other", "n/a", "none", "no size tag"}
# A tagless scarf, hat or bag is "One Size" whatever its length; measurements never estimate it.
_ONE_SIZE_VALUES = {"one size", "onesize", "os", "o/s", "osfa", "one size fits all", "one size fits most", "osfm"}
_GENERATION_SIZE_FIELDS = {"size", "nativesizeid", "inventoryrows", "sizetype", "sizegrouping", "sizesetid", "sizesystem"}


def generation_owns_size_field(listing: dict, path: str) -> bool:
    """The finalization agents may fill other fields while the resolved size stays fixed."""
    provenance = listing.get("_generation_size") if isinstance(listing, dict) else None
    if not isinstance(provenance, dict) or not provenance.get("value") or provenance["value"] != listing.get("size"):
        return False
    parts = path.split(".")
    return len(parts) <= 2 and parts[-1].replace(" ", "").replace("_", "").casefold() in _GENERATION_SIZE_FIELDS


def _measured_generation_size(listing: dict, seller: dict, analysis: str) -> tuple[str, str]:
    """Pick the confirmed tag or the one General estimate from the listing writer."""
    if not analysis or not any(float(match[1]) > 0 for match in _GARMENT_MEASUREMENT_RE.finditer(
        _description_measurements(seller) + "\n" + analysis
    )):
        return "", ""
    observed = _PHOTO_SIZE_RE.search(analysis)
    tag_text = _PHOTO_SIZE_TAG_RE.search(analysis)
    tag = seller_size(seller)
    if not tag and observed and observed[2].casefold() == "tag":
        tag = observed[1]
    if not tag and tag_text:
        tag = tag_text[1]
    if tag and tag.strip().casefold() not in _UNKNOWN_GENERATED_SIZES:
        return tag.strip(), "tag"
    estimate = sanitize_size_value(listing.get("size"))
    if (not estimate or estimate.casefold() in _UNKNOWN_GENERATED_SIZES) and observed and observed[2].casefold() == "measurement-derived":
        estimate = sanitize_size_value(observed[1])
    if estimate.casefold() in _UNKNOWN_GENERATED_SIZES or estimate.casefold() in _ONE_SIZE_VALUES:
        return "", ""
    return estimate, "measurement"


def _estimated_size_note(listing: dict) -> str:
    from anteroom.services.skill_formulas import estimated_size_disclosure_template

    if generation_owns_size_field(listing, "size") and listing["_generation_size"].get("source") == "measurement":
        return estimated_size_disclosure_template().replace("{SIZE}", listing["size"])
    return ""


def _disclose_estimated_size(listing: dict) -> None:
    note = _estimated_size_note(listing)
    if not note:
        return
    description = str(listing.get("description") or "").strip()
    if note in description.split("\n\n"):
        return
    strip_uncertainty_from_description(listing)
    description = fit_description(str(listing.get("description") or ""), DESCRIPTION_MAX - len(note) - 2)
    lead, _, rest = description.partition("\n\n")
    listing["description"] = "\n\n".join(part for part in (lead, note, rest) if part)


def _apply_measured_generation_size(listing: dict, seed: dict, size: str, source: str, previous_size: str) -> None:
    from anteroom.services.choice_lists import hydrate_row
    from anteroom.services.poshmark_form import initial_inventory
    from anteroom.services.seller_overrides import fold_key, propagated_size

    listing["size"] = size
    size = sanitize_size_value(listing["size"])
    listing["size"] = size
    listing["_generation_size"] = {"value": size, "source": source}
    sync_title_size(listing, previous_size=previous_size, use_size_slot=True)
    _disclose_estimated_size(listing)

    # Model-supplied marketplace copies (including native IDs) are independent
    # guesses. Rebuild the size answers after restoring the model's native blocks.
    forms = seed.get("_native_forms") or {}
    if forms and "direct_category_ids" in seed:
        listing["direct_category_ids"] = seed["direct_category_ids"]
    for market in ("ebay", "poshmark", "mercari", "depop"):
        key = f"{market}_specifics"
        block = listing.get(key)
        block = dict(block) if isinstance(block, dict) else {}
        replace = {"size", "nativesizeid"}
        if market == "poshmark":
            replace |= {"inventoryrows", "sizesetid"}
        if source == "measurement":
            replace |= {"title", "description"}
        for name in list(block):
            if fold_key(name) in replace and not _size_key_locked(seed, market, name):
                block.pop(name)
        if market == "ebay" and not _size_key_locked(seed, market, "size"):
            from anteroom.services.ebay_fields import flatten_ebay_specifics

            flattened = {key: block}
            flatten_ebay_specifics(flattened)
            block = {name: value for name, value in flattened[key].items() if fold_key(name) != "size"}
        listing[key] = block
        if not _size_key_locked(seed, market, "size"):
            block["size"] = propagated_size(listing, market)
        if market == "poshmark" and not _size_key_locked(seed, market, "inventoryRows"):
            inventory = next((hydrate_row(row) for row in forms.get(market, {}).get("fields", [])
                              if row.get("path") == f"{key}.inventoryRows"), {})
            if inventory.get("inventory_groups"):
                block["inventoryRows"] = initial_inventory(listing, inventory["inventory_groups"])
    _follow_native_size_rows(listing, seed, size)


def _comparable(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def apply_seller_description_facts(listing: dict, seller: dict) -> bool:
    """Write the seller's measurements and flaws into the description verbatim.

    The model is told both, but nothing else stops it writing "See photos" or
    "none noted" over them — which is how Regenerate used to lose them.
    """
    from anteroom.services.listing_carryover import (
        description_block,
        flaw_items,
        render_flaws_block,
        set_description_block,
        without_see_photos,
    )
    from anteroom.services.skill_formulas import (
        description_has_section,
        description_lists_flaws,
        insert_description_section,
    )

    if not isinstance(listing, dict):
        return False
    desc = str(listing.get("description") or "").strip()
    updated = desc
    flaws = without_see_photos(seller.get("knownFlaws"))
    # A model that names the seller's flaws and adds ones it saw keeps its block.
    seller_flaws = "; ".join(flaw_items(flaws))
    described = _comparable(description_block(updated, "flaws?"))
    flaws_label = "Flaws" if description_has_section("Flaws") else "Flaw"
    measurements_label = "Measurements" if description_has_section("Measurements") else "Measurement"
    if seller_flaws and description_has_section(flaws_label) and _comparable(seller_flaws) not in described:
        block = render_flaws_block(flaws, as_list=description_lists_flaws())
        if block:
            block = block.replace("Flaws:", f"{flaws_label}:", 1)
            if re.search(r"(?im)^[ \t]*flaws?\s*:", updated):
                updated = set_description_block(updated, "flaws?", block)
            else:
                updated = insert_description_section(updated, flaws_label, block)
    measurements = _description_measurements(seller)
    if (
        measurements
        and description_has_section(measurements_label)
        and description_block(updated, "measurements?") != measurements.rstrip(".")
    ):
        measurements_block = f"{measurements_label}: {measurements}"
        if re.search(r"(?im)^[ \t]*measurements?\s*:", updated):
            updated = set_description_block(updated, "measurements?", measurements_block)
        else:
            updated = insert_description_section(updated, measurements_label, measurements_block)
    if updated == desc:
        return False
    listing["description"] = updated
    return True


def _asking_price(notes: dict) -> float:
    """The price the seller confirmed, carried into Item Details by Regenerate."""
    try:
        amount = float(str(notes.get("askingPrice") or "").strip() or 0)
    except ValueError:
        return 0.0
    return amount if amount > 0 else 0.0


def seller_size(notes: dict) -> str:
    """The clothing size the seller confirmed in Item Details. 0 is a size; only blank is none.

    Not the shipping package size, which is ``packageDimensions``.
    """
    value = notes.get("size") if isinstance(notes, dict) else None
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()


def seller_item_details(notes: str | None) -> str:
    if not notes:
        return ""
    try:
        parsed = json.loads(notes)
    except json.JSONDecodeError:
        return f"Seller notes: {notes}"
    if not isinstance(parsed, dict):
        return f"Seller notes: {notes}"

    lines = []
    seller_notes = str(parsed.get("sellerNotes") or "").strip()
    if seller_notes:
        lines.append(f"- Notes: {seller_notes} (private Item Details notes; never copy into buyer-visible fields)")
    if parsed.get("condition"):
        lines.append(f"- Condition: {parsed['condition']}")
    category = str(parsed.get("categoryOverride") or "").strip()
    if category:
        lines.append(f"- Category: {category}")
    sku = str(parsed.get("sku") or "").strip()
    if sku:
        lines.append(f"- SKU: {sku} (keep this exact SKU)")
    size = seller_size(parsed)
    if size:
        lines.append(f"- Size: {size} (the clothing size on the item's tag, confirmed by the seller; use this exact size)")
    labels = str(parsed.get("vendooLabels") or "").strip()
    if labels:
        lines.append(f"- Labels: {labels}")
    if parsed.get("cog"):
        lines.append(f"- Cost of goods: ${parsed['cog']}")
    asking = _asking_price(parsed)
    if asking:
        lines.append(f"- List price: ${asking:g} (the seller set this — use it exactly)")
    if parsed.get("packageDimensions"):
        lines.append(f"- Package dimensions: {parsed['packageDimensions']}")
    label, measurements = _garment_measurements(parsed)
    if measurements:
        lines.append(f"- Measurements ({label.lower()}): {measurements}")
    else:
        # Carried off an earlier description by Regenerate: still seller facts.
        carried = str(parsed.get("descriptionMeasurements") or "").strip()
        if carried:
            lines.append(f"- Measurements: {carried}")
    flaws = str(parsed.get("knownFlaws") or "").strip()
    if flaws:
        lines.append(f"- Known flaws: {flaws}")
    if not lines:
        return ""
    return "Known item details from the seller:\n" + "\n".join(lines)


def listing_save_summary(
    db, conv_id: str, listing: dict, *, waiting: bool = False, repaired: bool = False
) -> str:
    """Honest post-save status based on validation and discovered field gaps."""
    from anteroom.services.validation import validate_listing
    from anteroom.services.listing_field_gaps import remaining_discovered_gap_count
    from anteroom.services.marketplaces import get_selected_marketplaces

    from anteroom.services.photo_roles import roles_for_conversation

    photos = ConversationRepo(db).get_photos(conv_id)
    validation = validate_listing(
        listing,
        len(photos),
        require_photos=False,
        selected_marketplaces=get_selected_marketplaces(),
        photo_roles=roles_for_conversation(db, conv_id, photos),
    )
    missing = len(validation.errors)
    discovered = remaining_discovered_gap_count(db, listing)
    lead = "Listing repaired and saved" if repaired else "Listing saved"
    if waiting:
        if missing or discovered:
            parts = []
            if missing:
                parts.append(f"{missing} required field(s) still missing in Anteroom")
            if discovered:
                parts.append("some discovered fields are still empty")
            return (
                f"{lead} with questions outstanding. "
                + " — ".join(parts)
                + ". Resolve the questions in chat and review the General and marketplace tabs before choosing List or Update."
            )
        return (
            f"{lead} with questions outstanding. Answer them in chat and review the General and marketplace tabs "
            "before choosing List or Update."
        )
    if missing or discovered:
        parts = []
        if missing:
            parts.append(f"{missing} required field(s) still missing in Anteroom")
        if discovered:
            # No count: the editor and chat would otherwise quote two different
            # numbers for "empty fields" and read as contradicting each other.
            parts.append("some discovered fields are still empty")
        return (
            f"{lead}. "
            + " — ".join(parts)
            + ". Complete missing fields in the General and marketplace tabs, or ask in chat, before choosing List or Update."
        )
    return (
        f"{lead}. Required and discovered Anteroom fields are filled. "
        "Review the General and marketplace tabs before choosing List or Update."
    )


def _ready_note(*, repaired: bool, finalized: bool, blockers: list) -> str:
    blocker_text = "; ".join(
        str(err.get("message") or err.get("field") or "issue") for err in (blockers or [])[:6]
    )
    if blockers:
        lead = "Listing repaired after a readiness pass" if repaired else "Listing extracted after a readiness pass"
        return f"{lead}. Remaining send blockers: {blocker_text}. Still ready for review."
    if repaired and finalized:
        return "Listing repaired and required fields filled. Ready for review."
    if finalized:
        return "Listing extracted and required fields filled. Ready for review."
    if repaired:
        return "Listing repaired from malformed model output and ready for review."
    return "Listing extracted and ready for review."


# Mercari and Depop cap the description at 1,000 and Poshmark at 1,500. Depop
# has no title, so the whole 1,000 is the description.
DESCRIPTION_MAX = 1000
_MEASUREMENTS_HEAD = re.compile(r"(?is)^measurements\s*:")


def _cut_at_word(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text.strip()
    if limit <= 0:
        return ""
    cut = text[:limit]
    space = cut.rfind(" ")
    if space > 0:
        cut = cut[:space]
    return cut.rstrip(" ,;:-").strip()


def fit_description(text: str, limit: int) -> str:
    """Shorten a description to ``limit`` without dropping its Measurements block."""
    text = str(text or "").strip()
    if len(text) <= limit:
        return text
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    measurements = ""
    body = paragraphs
    if paragraphs and _MEASUREMENTS_HEAD.match(paragraphs[-1]):
        measurements = paragraphs[-1]
        body = paragraphs[:-1]
    if measurements and len(measurements) + (2 if body else 0) > limit:
        return _cut_at_word(text, limit)
    room = limit - (len(measurements) + 2 if measurements else 0)
    kept: list[str] = []
    for para in body:
        gap = 2 if kept else 0
        if len(para) + gap <= room:
            kept.append(para)
            room -= len(para) + gap
            continue
        piece = _cut_at_word(para, room - gap)
        if piece:
            kept.append(piece)
        break
    fitted = "\n\n".join([*kept, *([measurements] if measurements else [])]).strip()
    if len(fitted) > limit:
        fitted = _cut_at_word(fitted, limit)
    return fitted


def cap_listing_description(listing: dict) -> bool:
    """Cut a generated description to the shortest marketplace limit."""
    if not isinstance(listing, dict):
        return False
    description = str(listing.get("description") or "")
    if len(description.strip()) <= DESCRIPTION_MAX:
        return False
    listing["description"] = fit_description(description, DESCRIPTION_MAX)
    return listing["description"] != description


def persist_generated_listing(
    db,
    conv_id: str,
    full_text: str,
    *,
    source: str = "model",
    parsed: dict | None = None,
    repaired: bool = False,
    provider_name: str = "xiaomi-mimo",
    model_name: str = "mimo-v2.5-pro",
    announce: bool = True,
    expected_revision_id: str | None = None,
    analysis: str | None = None,
) -> dict | None:
    repo = ConversationRepo(db)
    if full_text:
        repo.add_message(conv_id, "assistant", full_text, provider=provider_name, model=model_name)

    listing = parsed if isinstance(parsed, dict) else extract_listing_json(full_text)
    if not listing:
        log.warning("listing generation produced no JSON for %s", conv_id)
        return None
    listing.pop("_generation_size", None)
    # The shipping preset the model picked from the seller's plain-English conditions.
    from anteroom.services.shipping_presets import find_preset

    choice = listing.pop("shipping_preset", None)
    shipping_preset = find_preset(choice) if isinstance(choice, str) else None

    import copy

    revisions = ListingRepo(db).get_revisions(conv_id)
    seed = revisions[0].listing_json if revisions else {}
    native_blocks = {market: copy.deepcopy(listing.get(f"{market}_specifics") or {})
                     for market in seed.get("_native_forms") or {}}
    pinned_size: tuple[str, str | None] | None = None  # (the seller's tag size, the model's size)
    RegistryService(db).merge_learned_fields(listing)
    # Dimensions are a seller preference, not a model inference. Start every
    # generated listing from the saved default; an explicit per-listing value
    # in Item Details may override it below.
    from anteroom.services.user_settings import get_ebay_inventory_location, package_dimensions_string

    listing["package_dimensions_in"] = package_dimensions_string()
    if shipping_preset:
        from anteroom.services.shipping_presets import apply_package

        # The preset's box and weight replace the saved default; seller locks and
        # an Item Details package size below still win.
        apply_package(listing, shipping_preset, respect_locks=False)
    location = get_ebay_inventory_location()
    if location:
        listing["zipCode"] = location
    elif str(listing.get("zipCode") or "") == "70125":
        listing.pop("zipCode", None)
    # A General Size the seller set is restored at the end (restore_locked). Align to it
    # now, so the marketplace sizes and the title follow it instead of the model's size.
    locked_size = _locked_general_size(seed)
    # As the model wrote it: the restored native blocks still hold this spelling (32x30).
    raw_generated_size = sanitize_size_value(listing.get("size"))
    if locked_size:
        # Keep the model's inseam available when a seller supplies only a waist.
        normalize_mens_bottoms_size(listing)
    generated_size = sanitize_size_value(listing.get("size"))
    # Every unlocked marketplace size follows a locked General Size, even when the
    # model's General Size agreed: its slots or native rows can still name another.
    follow_locked_size = bool(locked_size)
    if follow_locked_size:
        # Depop spells kids' sizes as ages by category; map with the saved category
        # when the model's answer left it out (constrain_generated restores it later).
        seed_ids = seed.get("direct_category_ids")
        saved_depop = seed_ids.get("depop") if isinstance(seed_ids, dict) else None
        if saved_depop:
            current = listing.get("direct_category_ids")
            current_ids = dict(current) if isinstance(current, dict) else {}
            if current_ids.get("depop") != saved_depop:
                listing["direct_category_ids"] = {**current_ids, "depop": saved_depop}
        _apply_locked_size_types(listing, seed)
        if locked_size != raw_generated_size:
            _replace_title_size(listing, raw_generated_size, locked_size)
        if generated_size not in {raw_generated_size, locked_size}:
            _replace_title_size(listing, generated_size, locked_size)
        listing["size"] = locked_size
        align_size_fields(listing, previous_size=generated_size or None)
        _drop_unformed_size_ids(listing, seed)
    # Depop's derived parcel tier must see the same weight that will be saved.
    from anteroom.services.seller_overrides import is_locked

    for key in ("weight_lb", "weight_oz"):
        if is_locked(seed, key):
            listing[key] = seed.get(key)
    if not any(is_locked(seed, key) for key in ("weight_lb", "weight_oz")):
        _weight_from_mercari_package(listing)
    apply_send_readiness_fixes(listing)
    if revisions:
        selected = revisions[0].listing_json
        if selected.get("marketplace_categories"):
            listing["category_path"] = selected["category_path"]
            listing["marketplace_categories"] = dict(selected["marketplace_categories"])
    # Regenerate carries the seller's SKU, package size, confirmed price,
    # measurements and flaws into notes; keep them on the new listing even if
    # the model invents others. Every SKU is the seller's alone: none is made up.
    trusted_skus = copy.deepcopy(revisions[0].listing_json) if revisions and isinstance(
        revisions[0].listing_json, dict) else {}
    conv = repo.get(conv_id)
    measured_size = size_source = ""
    if conv:
        from anteroom.services.vendoo_import import parse_notes

        seller = parse_notes(conv.notes)
        if not locked_size:
            if analysis is None:
                analysis = current_photo_analysis(repo, conv_id) or ""
            measured_size, size_source = _measured_generation_size(listing, seller, analysis)
        apply_seller_description_facts(listing, seller)
        if "sku" in seller:
            # Item Details holds the seller's SKU, a deliberate blank included.
            seller_sku = str(seller.get("sku") or "").strip()
            if seller_sku:
                trusted_skus["sku"] = seller_sku
            else:
                trusted_skus.pop("sku", None)
        # The size the seller confirmed from the tag is General Size; marketplace
        # size slots that followed the model's size follow the seller's instead.
        # A Size the seller set in the editor (locked) wins over the tag everywhere,
        # not only on General after restore_locked.
        from anteroom.services.seller_overrides import is_locked as _is_locked

        size = seller_size(seller)
        if size and _is_locked(seed, "size"):
            size = ""
        model_size = None if listing.get("size") is None else str(listing.get("size"))
        if size and size != (model_size or "").strip():
            _replace_title_size(listing, raw_generated_size, size)
            if model_size and model_size != raw_generated_size:
                _replace_title_size(listing, model_size, size)
            listing["size"] = size
            align_size_fields(listing, previous_size=model_size)
        if size:
            # Even when the model agreed, a direct tab it left blank takes the tag size.
            pinned_size = (size, model_size)
        package = str(seller.get("packageDimensions") or "").strip()
        if package:
            listing["package_dimensions_in"] = package
        from anteroom.services.seller_overrides import materialize_prices

        previous_listing = revisions[0].listing_json if revisions and isinstance(revisions[0].listing_json, dict) else {}
        if previous_listing.get("seller_fields"):
            listing["seller_fields"] = list(previous_listing["seller_fields"])
        from anteroom.services.marketplace_media import keep_media

        keep_media(previous_listing, listing)
        asking = _asking_price(seller)
        if asking and not is_locked(listing, "price"):
            listing["price"] = asking
        elif is_locked(listing, "price") and previous_listing.get("price") is not None:
            listing["price"] = previous_listing.get("price")
        materialize_prices(listing)
        specifics = listing.get("poshmark_specifics")
        if not isinstance(specifics, dict):
            specifics = {}
        specifics["originalPrice"] = 0
        listing["poshmark_specifics"] = specifics
    from anteroom.services.native_contract import constrain_generated

    # Men's bottoms: normalization stored the inseam on the generated eBay block;
    # the model's native blocks (copied before it) are about to replace it.
    stored_inseam = str((listing.get("ebay_specifics") or {}).get("inseam") or "").strip() \
        if isinstance(listing.get("ebay_specifics"), dict) else ""
    for market, block in native_blocks.items():
        listing[f"{market}_specifics"] = block
    restored_ebay = native_blocks.get("ebay")
    if stored_inseam and isinstance(restored_ebay, dict) and not _size_key_locked(seed, "ebay", "inseam") \
            and not any(key.casefold() == "inseam" and str(value or "").strip() for key, value in restored_ebay.items()):
        listing["ebay_specifics"] = {**restored_ebay, "inseam": stored_inseam}
    restored_depop = native_blocks.get("depop")
    if isinstance(restored_depop, dict) and not is_locked(seed, "depop_specifics.parcelSize"):
        from anteroom.services.depop_fields import _infer_depop_parcel_size

        weight_parcel = _infer_depop_parcel_size(listing)
        if weight_parcel:
            cleaned_depop = {k: v for k, v in restored_depop.items() if k != "parcel_size"}
            listing["depop_specifics"] = {**cleaned_depop, "parcelSize": weight_parcel}
    if follow_locked_size and native_blocks:
        _apply_locked_size_types(listing, seed)
        # The direct tabs' blocks were copied from the model before alignment.
        propagate_general_size(listing, previous_size=raw_generated_size or generated_size or None)
        _follow_native_size_rows(listing, seed, sanitize_size_value(listing.get("size")) or locked_size)
        _drop_unformed_size_ids(listing, seed)
    elif pinned_size and native_blocks:
        # The direct tabs' blocks were copied from the model before the tag size
        # was set; the size slots that followed the model follow the seller too.
        propagate_general_size(listing, previous_size=pinned_size[1])
        # Use the General tag to look up the equivalent native choice.
        aligned = str(listing.get("size") or "").strip() or pinned_size[0]
        _follow_ebay_native_size(listing, aligned, [s for s in (pinned_size[1], generated_size) if s])
    if pinned_size:
        _follow_native_size_rows(listing, seed, sanitize_size_value(listing.get("size")) or pinned_size[0])
        _drop_unformed_size_ids(listing, seed)
    if measured_size:
        _apply_measured_generation_size(listing, seed, measured_size, size_source, raw_generated_size)
    _sync_marketplace_copy(listing, seed)
    constrain_generated(listing, seed)
    from anteroom.services.generation_schema import clear_placeholder_titles

    clear_placeholder_titles(listing)
    if shipping_preset:
        from anteroom.services.shipping_presets import apply_marketplace_shipping

        # After the native blocks are restored, so the preset's shipping choices stay.
        apply_marketplace_shipping(listing, shipping_preset, respect_locks=False)
    cap_listing_description(listing)
    from anteroom.services.ebay_fields import normalize_ebay_chest_size
    from anteroom.services.seller_overrides import preserving_locks

    # The seller's measurements reach the description after readiness fixes and
    # native blocks are restored late, so correct Chest Size against the final copy.
    preserving_locks(listing, normalize_ebay_chest_size)
    if revisions:
        from anteroom.services.seller_overrides import capture_locked, restore_locked, materialize_prices

        restore_locked(listing, capture_locked(revisions[0].listing_json))
        materialize_prices(listing)
    from anteroom.services.generation_defaults import apply_generation_defaults

    apply_generation_defaults(listing, shipping_preset=shipping_preset)
    from anteroom.services.sku_guard import keep_trusted_skus

    listing = keep_trusted_skus(listing, trusted_skus)
    revision = listing_persistence.save_revision(
        db, conv_id, listing, source=source, expected_revision_id=expected_revision_id, use_saved_defaults=True,
    )
    listing = revision.listing_json

    if announce:
        repo.add_message(
            conv_id,
            "system",
            _ready_note(repaired=repaired, finalized=False, blockers=_validation_blockers(listing)),
            provider="system",
            model="",
        )
    return listing


def _check_photos(db, conv_id: str, expected_photo_fingerprint: str | None) -> None:
    if expected_photo_fingerprint is not None:
        if photo_fingerprint(ConversationRepo(db).get_photos(conv_id)) != expected_photo_fingerprint:
            raise RuntimeError("Photos changed during generation. Generate again to read the current photos.")


def _ready_message(db, conv_id: str, *, repaired: bool, finalized: bool, listing: dict) -> None:
    ConversationRepo(db).add_message(
        conv_id,
        "system",
        _ready_note(repaired=repaired, finalized=finalized, blockers=_validation_blockers(listing)),
        provider="system",
        model="",
    )


async def persist_generated_listing_with_repair(
    conv_id: str,
    full_text: str,
    provider,
    *,
    source: str = "model",
    final_announce: bool = True,
    expected_revision_id: str | None = None,
    expected_photo_fingerprint: str | None = None,
) -> dict | None:
    """Persist listing JSON, repairing parse errors and clearing Send validation gaps.

    Each database step runs in a short session on a worker thread, so no
    connection is held while a model repairs the JSON or fills the gaps.
    """
    from anteroom.database import in_worker_session

    provider_name = getattr(provider, "name", "xiaomi-mimo")
    model_name = getattr(provider, "listing_model", "mimo-v2.5-pro")
    if expected_revision_id is None:
        expected_revision_id = await in_worker_session(
            lambda db: ConversationRepo(db).current_revision_id(conv_id)) or ""
    parsed = extract_listing_json(full_text)
    repaired = False
    if not parsed:
        repaired_json = await repair_listing_json(provider, full_text)
        if repaired_json:
            log.info("repaired malformed listing JSON for %s", conv_id)
            parsed = repaired_json
            repaired = True

    def save(db):
        _check_photos(db, conv_id, expected_photo_fingerprint)
        repo = ConversationRepo(db)
        analysis = current_photo_analysis(repo, conv_id) or ""
        listing = persist_generated_listing(
            db,
            conv_id,
            full_text,
            source=source,
            parsed=parsed,
            repaired=repaired,
            provider_name=provider_name,
            model_name=model_name,
            announce=False,
            expected_revision_id=expected_revision_id,
            analysis=analysis,
        )
        if not listing:
            return None
        conv = repo.get(conv_id)
        return listing, repo.current_revision_id(conv_id), analysis, str(getattr(conv, "notes", "") or "")

    saved = await in_worker_session(save)
    if saved is None:
        return None
    listing, expected_revision_id, analysis, notes = saved
    finalized = False
    if _validation_blockers(listing):
        updated = await fill_validation_gaps(provider, listing, analysis=analysis, notes=notes)
        if isinstance(updated, dict) and updated:
            from anteroom.services.sku_guard import keep_trusted_skus

            updated = keep_trusted_skus(updated, listing)
            from anteroom.services.generation_defaults import apply_generation_defaults

            apply_generation_defaults(updated, preserve_shipping_payer=True)
            def finalize(db):
                _check_photos(db, conv_id, expected_photo_fingerprint)
                return listing_persistence.save_revision(
                    db, conv_id, updated, source="generation_finalize", expected_revision_id=expected_revision_id,
                    use_saved_defaults=True,
                ).listing_json

            listing = await in_worker_session(finalize)
            finalized = True

    if final_announce:
        await in_worker_session(lambda db: _ready_message(db, conv_id, repaired=repaired, finalized=finalized, listing=listing))
    return listing
