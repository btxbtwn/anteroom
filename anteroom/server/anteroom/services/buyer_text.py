"""Seller-only text that must never reach a buyer-visible listing field."""
from __future__ import annotations

import re
from typing import Any

# Phrases that identify notes meant for the seller or the assistant rather than buyers.
_INTERNAL_NOTE_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:internal|assistant|ai)\s+(?:note|notes|memo|use|only)\b"
    r"|\bnote\s+to\s+(?:self|seller|assistant|ai)\b"
    r"|\b(?:assistant|ai)[- ]only\b"
    r"|\bprivate\s+(?:note|notes|info|information)\b"
    r"|\bdo\s+not\s+(?:publish|share|show|list)\b"
    r"|\bplaceholder\b|\btodo\b"
    r"|\b(?:check|verify)\s+before\s+(?:listing|publishing)\b"
    r"|\bfor\s+the\s+seller(?:'s)?\s+(?:eyes|review)\b"
    r"|^\s*(?:internal|assistant|to\s+self|private)\s*:"
    r")",
    re.MULTILINE,
)

# Paths a buyer reads on the listing or in its marketplace copy.
BUYER_TEXT_PATHS = (
    "title",
    "description",
    "ebay_specifics.title",
    "ebay_specifics.description",
    "ebay_specifics.conditionDescription",
    "etsy_specifics.title",
    "etsy_specifics.description",
    "poshmark_specifics.title",
    "poshmark_specifics.description",
    "mercari_specifics.title",
    "mercari_specifics.description",
    "depop_specifics.title",
    "depop_specifics.description",
    # Poshmark's "Other Info": despite sitting under Additional Details, buyers see it.
    "poshmark_specifics.sellerNotes",
)


def internal_note_text(value: Any) -> str | None:
    """The seller-only marker in ``value``, or None when the text is buyer-safe."""
    if not isinstance(value, str):
        return None
    match = _INTERNAL_NOTE_RE.search(value)
    return match.group(0).strip() if match else None


def buyer_text_fields(payload: dict[str, Any] | None) -> list[tuple[str, str]]:
    """Every buyer-visible text field that currently has text, with its path."""
    if not isinstance(payload, dict):
        return []
    found: list[tuple[str, str]] = []
    for path in BUYER_TEXT_PATHS:
        value: Any = payload
        for part in path.split("."):
            if not isinstance(value, dict):
                value = None
                break
            value = value.get(part)
        if isinstance(value, str) and value.strip():
            found.append((path, value))
    return found


def _get_parent(listing: dict[str, Any], path: str) -> tuple[dict[str, Any] | None, str]:
    parts = path.split(".")
    parent: Any = listing
    for part in parts[:-1]:
        if not isinstance(parent, dict):
            return None, parts[-1]
        parent = parent.get(part)
    return parent if isinstance(parent, dict) else None, parts[-1]


def _clean_lines(value: str) -> str:
    kept = [line for line in value.splitlines() if not internal_note_text(line)]
    return "\n".join(kept).strip()


def clean_generated_buyer_text(listing: dict[str, Any], *, locked: set[str] | frozenset[str] = frozenset()) -> bool:
    """Drop generated seller-only notes from buyer-visible fields.

    Poshmark's Other Info/sellerNotes is cleared when it looks like a seller
    note; buyer copy with an internal-note line keeps its buyer-safe lines.
    Locked seller edits are never touched.
    """
    changed = False
    for path in BUYER_TEXT_PATHS:
        if path in locked:
            continue
        parent, leaf = _get_parent(listing, path)
        if parent is None:
            continue
        value = parent.get(leaf)
        if not isinstance(value, str) or not internal_note_text(value):
            continue
        if path == "poshmark_specifics.sellerNotes":
            parent.pop(leaf, None)
        else:
            cleaned = _clean_lines(value)
            if cleaned:
                parent[leaf] = cleaned
            else:
                parent.pop(leaf, None)
        changed = True
    return changed
