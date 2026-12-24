"""Read-only structured visual blocks attached to business assistant answers.

An answer about comparisons, trends, rankings, or lists of items may end with
one ``visuals`` fenced JSON block holding up to three typed display blocks:
``metric_strip``, ``bar_chart``, and ``listing_table``. Everything here is
strictly validated server-side before saving: malformed blocks are dropped,
counts and strings are bounded, and any ``listing_id`` is checked against the
seller's real listings so links never point to invented or foreign IDs.
"""

from __future__ import annotations

import json
import math
from typing import Any

from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation

MAX_BLOCKS = 3
MAX_METRICS = 6
MAX_BARS = 18
MAX_COLUMNS = 6
MAX_ROWS = 25
MAX_TEXT_CHARS = 160

VALID_TONES = frozenset({"neutral", "positive", "negative"})
VALID_UNITS = frozenset({"currency", "count", "percent", "days"})

INSTRUCTIONS = (
    "Visuals: when a comparison, trend, ranking, or list of items is clearer as a compact visual than as prose alone, "
    "you may end the reply with one ```visuals block holding a JSON array of 1 to 3 read-only blocks (put it before "
    "any ```memory block). Skip it for simple one-sentence answers.\n"
    "Allowed block shapes:\n"
    '- Metric strip (2-6 KPIs): {"type": "metric_strip", "title": "...", "metrics": [{"label": "Revenue", "value": "$1,420", "change": "+18%", "tone": "positive", "hint": "28 sales"}]}\n'
    '  (`tone` is "neutral", "positive", or "negative"; `title`, `change`, `hint`, and `tone` are optional.)\n'
    '- Bar chart (2-18 bars): {"type": "bar_chart", "title": "...", "unit": "currency", "note": "...", "bars": [{"label": "Patagonia", "value": 420.5, "detail": "12 sales"}]}\n'
    '  (`unit` is "currency", "count", "percent", or "days"; `value` is a number, negative allowed for losses; `note` and `detail` are optional.)\n'
    '- Listing table (2-6 columns, up to 25 rows): {"type": "listing_table", "title": "...", "columns": ["Title", "Brand", "Asking", "Days"], "rows": [{"listing_id": "LISTING-ID", "cells": ["...", "...", "$48", "142d"]}]}\n'
    "  (Include `listing_id` only from real ids in the summary or a lookup so the row links to the listing.)\n"
    "- Every figure must match your text and the shop data. Never invent values or listing ids. Do not mention the ```visuals block.\n"
)


def _clean_text(value: Any, *, limit: int = MAX_TEXT_CHARS) -> str:
    if value is None or isinstance(value, (bool, dict, list)):
        return ""
    text = " ".join(str(value).split())
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _clean_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        try:
            num = float(value.strip().replace(",", ""))
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(num):
        return None
    return round(num, 2)


def _raw_listing_ids(blocks: list[Any]) -> set[str]:
    ids: set[str] = set()
    for block in blocks:
        if not isinstance(block, dict):
            continue
        kind = str(block.get("type") or "").strip().lower()
        if kind == "bar_chart" and isinstance(block.get("bars"), list):
            for bar in block["bars"][:MAX_BARS]:
                if isinstance(bar, dict) and isinstance(bar.get("listing_id"), str):
                    candidate = bar["listing_id"].strip()
                    if candidate:
                        ids.add(candidate)
        elif kind == "listing_table" and isinstance(block.get("rows"), list):
            for row in block["rows"][:MAX_ROWS]:
                if isinstance(row, dict) and isinstance(row.get("listing_id"), str):
                    candidate = row["listing_id"].strip()
                    if candidate:
                        ids.add(candidate)
    return ids


def _existing_listing_ids(db: Session, candidates: set[str]) -> set[str]:
    if not candidates:
        return set()
    rows = db.query(Conversation.id).filter(Conversation.id.in_(candidates)).all()
    return {row_id for (row_id,) in rows if isinstance(row_id, str)}


def _normalize_metric_strip(raw: dict[str, Any]) -> dict[str, Any] | None:
    raw_metrics = raw.get("metrics")
    if not isinstance(raw_metrics, list):
        return None
    metrics: list[dict[str, Any]] = []
    for item in raw_metrics:
        if len(metrics) >= MAX_METRICS:
            break
        if not isinstance(item, dict):
            continue
        label = _clean_text(item.get("label"), limit=64)
        value = _clean_text(item.get("value"), limit=64)
        if not label or not value:
            continue
        entry: dict[str, Any] = {"label": label, "value": value}
        change = _clean_text(item.get("change"), limit=64)
        if change:
            entry["change"] = change
        hint = _clean_text(item.get("hint"), limit=96)
        if hint:
            entry["hint"] = hint
        tone = str(item.get("tone") or "neutral").strip().lower()
        entry["tone"] = tone if tone in VALID_TONES else "neutral"
        metrics.append(entry)
    if not metrics:
        return None
    block: dict[str, Any] = {"type": "metric_strip", "metrics": metrics}
    title = _clean_text(raw.get("title"), limit=96)
    if title:
        block["title"] = title
    note = _clean_text(raw.get("note"))
    if note:
        block["note"] = note
    return block


def _normalize_bar_chart(raw: dict[str, Any], valid_ids: set[str]) -> dict[str, Any] | None:
    raw_bars = raw.get("bars")
    if not isinstance(raw_bars, list):
        return None
    unit = str(raw.get("unit") or "count").strip().lower()
    if unit not in VALID_UNITS:
        unit = "count"
    bars: list[dict[str, Any]] = []
    for item in raw_bars:
        if len(bars) >= MAX_BARS:
            break
        if not isinstance(item, dict):
            continue
        label = _clean_text(item.get("label"), limit=64)
        value = _clean_number(item.get("value"))
        if not label or value is None:
            continue
        entry: dict[str, Any] = {"label": label, "value": value}
        detail = _clean_text(item.get("detail"), limit=120)
        if detail:
            entry["detail"] = detail
        listing_id = item.get("listing_id")
        if isinstance(listing_id, str) and listing_id.strip() in valid_ids:
            entry["listing_id"] = listing_id.strip()
        bars.append(entry)
    if len(bars) < 2:
        return None
    block: dict[str, Any] = {"type": "bar_chart", "unit": unit, "bars": bars}
    title = _clean_text(raw.get("title"), limit=96)
    if title:
        block["title"] = title
    note = _clean_text(raw.get("note"))
    if note:
        block["note"] = note
    return block


def _normalize_listing_table(raw: dict[str, Any], valid_ids: set[str]) -> dict[str, Any] | None:
    raw_columns = raw.get("columns")
    raw_rows = raw.get("rows")
    if not isinstance(raw_columns, list) or not isinstance(raw_rows, list):
        return None
    columns = [_clean_text(col, limit=48) for col in raw_columns[:MAX_COLUMNS]]
    columns = [col for col in columns if col]
    if len(columns) < 2:
        return None
    width = len(columns)
    rows: list[dict[str, Any]] = []
    for item in raw_rows:
        if len(rows) >= MAX_ROWS:
            break
        if not isinstance(item, dict):
            continue
        raw_cells = item.get("cells")
        if not isinstance(raw_cells, list):
            continue
        cells = [_clean_text(cell, limit=120) for cell in raw_cells[:width]]
        while len(cells) < width:
            cells.append("")
        if not any(cells):
            continue
        entry: dict[str, Any] = {"cells": cells}
        listing_id = item.get("listing_id")
        if isinstance(listing_id, str) and listing_id.strip() in valid_ids:
            entry["listing_id"] = listing_id.strip()
        rows.append(entry)
    if not rows:
        return None
    block: dict[str, Any] = {"type": "listing_table", "columns": columns, "rows": rows}
    title = _clean_text(raw.get("title"), limit=96)
    if title:
        block["title"] = title
    note = _clean_text(raw.get("note"))
    if note:
        block["note"] = note
    return block


def parse(db: Session, block: str) -> list[dict[str, Any]] | None:
    """Validate and normalize a fenced ``visuals`` JSON block.

    Returns ``None`` when the JSON is unreadable or contains no valid blocks.
    """
    try:
        parsed = json.loads(block)
    except (TypeError, ValueError):
        return None
    if isinstance(parsed, dict):
        raw_blocks: list[Any] = [parsed]
    elif isinstance(parsed, list):
        raw_blocks = parsed
    else:
        return None

    valid_ids = _existing_listing_ids(db, _raw_listing_ids(raw_blocks))
    normalized: list[dict[str, Any]] = []
    for item in raw_blocks:
        if len(normalized) >= MAX_BLOCKS:
            break
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "").strip().lower()
        result: dict[str, Any] | None = None
        if kind == "metric_strip":
            result = _normalize_metric_strip(item)
        elif kind == "bar_chart":
            result = _normalize_bar_chart(item, valid_ids)
        elif kind == "listing_table":
            result = _normalize_listing_table(item, valid_ids)
        if result is not None:
            normalized.append(result)
    return normalized or None


def _format_bar_value(value: Any, unit: str) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    neg = "-" if num < 0 else ""
    abs_num = abs(num)
    if unit == "currency":
        formatted = f"{abs_num:,.0f}" if abs_num.is_integer() else f"{abs_num:,.2f}"
        return f"{neg}${formatted}"
    if unit == "percent":
        formatted = f"{abs_num:.0f}" if abs_num.is_integer() else f"{abs_num:.1f}"
        return f"{neg}{formatted}%"
    if unit == "days":
        formatted = f"{abs_num:.0f}" if abs_num.is_integer() else f"{abs_num:.1f}"
        return f"{neg}{formatted}d"
    formatted = f"{abs_num:,.0f}" if abs_num.is_integer() else f"{abs_num:,.2f}"
    return f"{neg}{formatted}"


def fallback_markdown(blocks: list[dict[str, Any]] | None) -> str:
    """Render a readable Markdown summary when a reply contains only visual blocks.

    Ensures clients that do not render ``visuals`` yet (such as older iPhone builds)
    still receive the substantive numbers and linked listings.
    """
    if not blocks:
        return ""
    sections: list[str] = []
    for block in blocks:
        kind = block.get("type")
        title = block.get("title")
        lines: list[str] = []
        if title:
            lines.append(f"**{title}**")
        if kind == "metric_strip":
            for metric in block.get("metrics") or []:
                parts = [f"- **{metric['label']}:** {metric['value']}"]
                if metric.get("change"):
                    parts.append(f"({metric['change']})")
                if metric.get("hint"):
                    parts.append(f"— {metric['hint']}")
                lines.append(" ".join(parts))
        elif kind == "bar_chart":
            unit = str(block.get("unit") or "count")
            for bar in block.get("bars") or []:
                label = (
                    f"[{bar['label']}](#listing-{bar['listing_id']})"
                    if bar.get("listing_id")
                    else str(bar["label"])
                )
                line = f"- {label}: {_format_bar_value(bar['value'], unit)}"
                if bar.get("detail"):
                    line += f" ({bar['detail']})"
                lines.append(line)
        elif kind == "listing_table":
            columns = block.get("columns") or []
            rows = block.get("rows") or []
            if columns and rows:
                lines.append("| " + " | ".join(str(c) for c in columns) + " |")
                lines.append("| " + " | ".join("---" for _ in columns) + " |")
                for row in rows:
                    cells = list(row.get("cells") or [])
                    if cells and row.get("listing_id"):
                        cells[0] = f"[{cells[0] or 'Open listing'}](#listing-{row['listing_id']})"
                    lines.append("| " + " | ".join(str(c) for c in cells) + " |")
        if block.get("note"):
            lines.append(f"_{block['note']}_")
        if lines:
            sections.append("\n".join(lines))
    return "\n\n".join(sections)


def history_note(blocks: list[dict[str, Any]] | None) -> str:
    """Compact summary of saved visual blocks appended to prior turns for follow-ups."""
    if not blocks:
        return ""
    rendered = fallback_markdown(blocks)
    if not rendered:
        return ""
    if len(rendered) > 2000:
        rendered = rendered[:1999].rstrip() + "…"
    return f"\n\n[Anteroom note: you also showed these visuals:\n{rendered}\n]"
