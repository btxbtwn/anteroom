"""MCP tools for tidying the inventory: unsent edits, labels and duplicate decisions.

``services/mcp_http.py`` lists these beside its own tools. Like every MCP tool
they never contact a marketplace: discarding unsent edits puts the local item
back to what its marketplaces already show, and labels and duplicate decisions
are private to Anteroom.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from anteroom.services import inventory_labels, label_costs, pending_edits
from anteroom.services.hosted_listing_contract import MARKETS, stored_listing_fields
from anteroom.services.mcp_schema import (
    DELETE_ANNOTATIONS,
    prop,
    tool_def,
)

MAX_PENDING_ITEMS = 50

_ID = prop("string", max_length=200)
_LABEL = prop("string", min_length=1, max_length=inventory_labels.MAX_LABEL_LENGTH)

TOOLS: list[dict[str, Any]] = [
    tool_def(
        "get_pending_edits",
        "Get unsent edits",
        "List items with Anteroom edits not yet sent to their live marketplaces: which live "
        "marketplaces are behind, and for each changed field the value live now and the new "
        "saved value (changes is null when Anteroom does not know which version a marketplace "
        "has). Each marketplace's classification is manual_pending for edits needing review "
        "or refresh_pending when Auto-Relist is handling all changes.",
        {
            "conversation_id": {**_ID, "description": "Only this item."},
            "limit": prop("integer", minimum=1, maximum=MAX_PENDING_ITEMS, default=25),
            "offset": prop("integer", minimum=0, default=0),
        },
    ),
    tool_def(
        "discard_pending_edits",
        "Discard unsent edits",
        "Pass marketplace to restore only its fields, category, photos and overrides while keeping General intact. "
        "Omit it to restore each live marketplace from its sent version and shared General fields only when all live "
        "versions agree. Returns remaining diffs. Pass expected_revision_id from get_listing or get_pending_edits. "
        "Unschedules scheduled drafts. Never contacts marketplaces.",
        {
            "conversation_id": _ID,
            "expected_revision_id": {**_ID, "description": "The item's current revision ID."},
            "marketplace": prop("string", enum=sorted(MARKETS)),
        },
        required=["conversation_id", "expected_revision_id"],
        annotations=DELETE_ANNOTATIONS,
    ),
    tool_def(
        "get_labels",
        "Get labels",
        "List every label in the seller's inventory with the number of items wearing it. "
        "Labels linked to inventory purchase expenses also include total spent, live per-item "
        "cost of goods, returned proceeds, profit, ROI and any warnings.",
    ),
    tool_def(
        "manage_label",
        "Rename or delete label",
        "Rename or delete a private inventory label across all matching items (case-insensitive; never "
        "sent to marketplaces). action='rename' needs new_label and updates linked inventory expenses. "
        "action='delete' needs confirm=true. To add labels to an item, use manage_labels_and_notes.",
        {
            "action": prop("string", "Action to perform.", enum=["rename", "delete"]),
            "label": _LABEL,
            "new_label": _LABEL,
            "confirm": prop("boolean", "For action='delete': must be true to remove the label."),
        },
        required=["action", "label"],
        annotations=DELETE_ANNOTATIONS,
    ),
]
# The permission area and level each tool needs (``services/mcp_tokens.py``).
PERMISSIONS: dict[str, tuple[str, str]] = {
    "get_pending_edits": ("listings", "read"),
    "discard_pending_edits": ("listings", "write"),
    "get_labels": ("listings", "read"),
    "manage_label": ("listings", "write"),
}


def _text(args: dict[str, Any], key: str, *, required: bool = True) -> str:
    value = args.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 200:
        raise ValueError(f"{key} is required: a non-empty string of at most 200 characters.")
    return value.strip()


def _count(args: dict[str, Any], key: str, *, default: int, maximum: int) -> int:
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} must be a non-negative integer.")
    return min(value, maximum)


def _get_pending_edits(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    conv_id = _text(args, "conversation_id", required=False) or None
    limit = max(1, _count(args, "limit", default=25, maximum=MAX_PENDING_ITEMS))
    offset = _count(args, "offset", default=0, maximum=100_000)
    items = pending_edits.pending_edits(db, conv_id)
    return {
        "total": len(items),
        "offset": offset,
        "limit": limit,
        "items": items[offset:offset + limit],
        "note": "Saved in Anteroom only. Nothing here was sent to marketplaces.",
    }


def _discard_pending_edits(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    conv_id = _text(args, "conversation_id")
    expected = _text(args, "expected_revision_id")
    marketplace = args.get("marketplace")
    if marketplace is not None and marketplace not in MARKETS:
        raise ValueError(f"marketplace must be one of: {', '.join(sorted(MARKETS))}.")
    result = pending_edits.discard_pending_edits(db, conv_id, expected_revision_id=expected, marketplace=marketplace)
    result["listing"] = stored_listing_fields(result["listing"])
    remaining = {
        row["marketplace"]: [change["field"] for change in row["changes"]] if row["changes"] is not None else None
        for item in pending_edits.pending_edits(db, conv_id) for row in item["marketplaces"]
    }
    note = "Restored saved fields." if result["discarded"] else "No fields changed."
    if marketplace:
        note += " General fields were kept."
    if remaining:
        note += " See remaining_changes for differences or unknown sent versions."
    return {
        "ok": True,
        "conversation_id": conv_id,
        **result,
        "marketplaces_still_behind": list(remaining),
        "remaining_changes": remaining,
        "pushed_to_marketplaces": False,
        "note": note + " No marketplace was contacted.",
    }


def _get_labels(db: Session, _args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    counts = inventory_labels.label_counts(db)
    snapshot = label_costs.load_label_cost_snapshot(db)
    by_key: dict[str, dict[str, Any]] = {row["label"].casefold(): dict(row) for row in counts}
    for pool in snapshot.ordered_pools():
        entry = by_key.setdefault(pool.key, {"label": pool.label, "items": pool.item_count})
        entry.update({
            "expense_count": pool.expense_count,
            "spent_cents": pool.total_spent_cents,
            "spent": pool.spent,
            "currency": pool.currency,
            "cost_per_unit": pool.cost_per_unit,
            "total_units": pool.total_units,
            "pooled_units": pool.pooled_units,
            "returned": pool.returned,
            "profit": pool.profit,
            "roi": pool.roi,
            "warnings": list(pool.warnings),
        })
    labels = sorted(by_key.values(), key=lambda row: (row["label"].casefold(), row["label"]))
    return {"total": len(labels), "labels": labels}


def _rename_label(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    return {"ok": True, **inventory_labels.rename_label(db, args.get("label"), args.get("new_label")),
            "pushed_to_marketplaces": False}


def _delete_label(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    if args.get("confirm") is not True:
        raise ValueError("Set confirm=true to remove this label from every item that wears it.")
    return {"ok": True, **inventory_labels.delete_label(db, args.get("label")), "pushed_to_marketplaces": False}


def _manage_label(db: Session, args: dict[str, Any], **kw: Any) -> dict[str, Any]:
    action = args.get("action")
    if action == "rename":
        return _rename_label(db, args, **kw)
    if action == "delete":
        return _delete_label(db, args, **kw)
    raise ValueError("action is required and must be 'rename' or 'delete'.")


HANDLERS = {
    "get_pending_edits": _get_pending_edits,
    "discard_pending_edits": _discard_pending_edits,
    "get_labels": _get_labels,
    "manage_label": _manage_label,
}
