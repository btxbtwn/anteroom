"""Streamable HTTP Model Context Protocol (MCP) server for Anteroom.

Works identically on both hosted ``myanteroom.com`` (authenticated per seller
via personal access token or seller session with PostgreSQL RLS) and local
Mac desktop.

Safety invariant (AGENTS.md): the tools here only read, or change Anteroom's
own drafts, saved edits and alerts. Saving marketplace drafts, publishing,
updating live listings and delisting live in ``mcp_marketplace_tools`` and reach
only an access token or connected app the seller granted the ``marketplaces``
permission (off by default), each call naming its marketplaces and carrying
``confirm`` (approved by the seller 2026-11-24).
"""
from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from anteroom.config import MAX_PHOTO_COUNT
from anteroom.database import json_value
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation, Photo
from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import LIVE_STATES, UNSETTLED_STATES, MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ConversationRepo, ListingRepo, RevisionConflict
from anteroom.services import (
    draft_scheduling,
    home_dashboard,
    inventory_labels,
    item_status,
    listing_editor,
    mcp_automation_tools,
    mcp_catalog_tools,
    mcp_favorite_tools,
    mcp_feedback_tools,
    mcp_finance_tools,
    mcp_generation_tools,
    mcp_import_match_tools,
    mcp_marketplace_tools,
    mcp_organize_tools,
    mcp_photo_tools,
    mcp_reading_tools,
    mcp_sourcing_tools,
    mcp_tokens,
    native_contract,
)
from anteroom.services.background_tasks import ACTIVE as ACTIVE_TASK_STATUSES
from anteroom.services.etsy_audit import etsy_not_allowed_live
from anteroom.services.etsy_fields import etsy_eligible
from anteroom.services.hosted_listing_contract import (
    MARKETS,
    ROOTS as EDITABLE_ROOTS,
    editable_listing,
    remove_photo_selections,
    stored_listing_fields,
)
from anteroom.services.inventory_analytics import inventory_analytics
from anteroom.services.marketplace_delist import removed_marketplaces
from anteroom.services.offer_analytics import offer_analytics, offer_log
from anteroom.services.mcp_schema import (
    CONV_ID_SCHEMA as _CONV_ID_SCHEMA,
    DELETE_ANNOTATIONS as _DELETE_ANNOTATIONS,
    IDEMPOTENT_WRITE_ANNOTATIONS as _IDEMPOTENT_WRITE_ANNOTATIONS,
    WRITE_ANNOTATIONS as _WRITE_ANNOTATIONS,
    prop,
    tool_def,
)
from anteroom.services.photos import cover_thumb_url
from anteroom.services.pending_edits import pending_edit_ids
from anteroom.services.marketplaces import KNOWN_MARKETPLACES, get_selected_marketplaces
from anteroom.services.vendoo_import import merge_notes, parse_notes
from anteroom.version import app_version

SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
LATEST_PROTOCOL_VERSION = "2025-06-18"

_HOSTED_SCOPE = (
    "Anteroom MCP server for the seller's hosted Anteroom account (myanteroom.com) only — "
    "not the Mac desktop app or any local database. "
)
_DESKTOP_SCOPE = (
    "Anteroom MCP server for the Anteroom app on this Mac: it reads and edits this Mac's "
    "Anteroom database, not the seller's hosted account at myanteroom.com. "
)
_INSTRUCTIONS_BODY = (
    "Covers reselling inventory, analytics, sourcing ROI, Needs Attention triage, "
    "and Anteroom draft editing. "
    "For wholesale sourcing (e.g. PaperCrane boxes), call get_sourcing_profile first for "
    "clean COG > 0 store comps, then search_sourcing_lots to rank active drops, "
    "get_sourcing_lot for full details, and get_sourcing_lot_photos to visually inspect "
    "photos/video keyframes before recommending a purchase. "
    "create_draft_listing, edit_listing and the other listing tools change only "
    "Anteroom's own drafts and stage unsent edits in Anteroom; they never reach a marketplace. "
    "Only when the seller has allowed it for this connection, save_marketplace_draft, "
    "publish_listing, send_unsent_edits and delist_listing act on the marketplaces you "
    "name: use them only for the item and marketplaces the seller asked for, with "
    "confirm=true only after the seller confirmed. They return once the action has "
    "started; never tell the seller something is live, updated or delisted until "
    "get_action_status reports it. If it reports uncertain, call check_marketplace_status "
    "first; if it stays uncertain, pass on what to check and do not try again."
)


def server_instructions(hosted: bool) -> str:
    """Initialize instructions naming the database this server actually reads."""
    return (_HOSTED_SCOPE if hosted else _DESKTOP_SCOPE) + _INSTRUCTIONS_BODY

_SPECIFICS_KEYS = frozenset(f"{market}_specifics" for market in MARKETS)
_MERGED_DICT_KEYS = _SPECIFICS_KEYS | {"direct_category_ids"}
_ALLOWED_MCP_FIELDS = EDITABLE_ROOTS | {"color", "category"}

# The permission area and level each tool needs (``services/mcp_tokens.py``).
TOOL_PERMISSIONS: dict[str, tuple[str, str]] = {
    "search_inventory": ("listings", "read"),
    "get_listing": ("listings", "read"),
    "get_listing_photos": ("listings", "read"),
    "create_draft_listing": ("listings", "write"),
    "edit_listing": ("listings", "write"),
    "manage_listing_photos": ("listings", "write"),
    "manage_labels_and_notes": ("listings", "write"),
    "delete_draft_listing": ("listings", "write"),
    "get_sales_analytics": ("analytics", "read"),
    "get_offer_activity": ("analytics", "read"),
    "run_etsy_audit": ("analytics", "read"),
    "get_needs_attention": ("attention", "read"),
    "manage_attention_items": ("attention", "write"),
    **mcp_favorite_tools.PERMISSIONS,
    **mcp_catalog_tools.PERMISSIONS,
    **mcp_import_match_tools.PERMISSIONS,
    **mcp_marketplace_tools.PERMISSIONS,
    **mcp_organize_tools.PERMISSIONS,
    **mcp_finance_tools.PERMISSIONS,
    **mcp_feedback_tools.PERMISSIONS,
    **mcp_photo_tools.PERMISSIONS,
    **mcp_reading_tools.PERMISSIONS,
    **mcp_generation_tools.PERMISSIONS,
    **mcp_sourcing_tools.PERMISSIONS,
    **mcp_automation_tools.PERMISSIONS,
}

MAX_ATTENTION_KEYS = 100

# Photos an agent views are downscaled: big enough to read a care tag, small
# enough that a listing's photos fit in one response.
MIN_PHOTO_SIDE = 256
DEFAULT_PHOTO_SIDE = 1024
MAX_PHOTO_SIDE = 1600
# Marks an image item whose bytes are read after the call's database session closes.
_PHOTO_PLACEHOLDER = "_anteroom_photo"

_AREA_NAMES = {"listings": "Listings", "analytics": "Analytics", "attention": "Needs Attention",
               "marketplaces": "Marketplaces", mcp_tokens.ANY_AREA: "at least one area"}
_LEVEL_NAMES = {"read": "Read", "write": "Read and write", "draft": "Save drafts on marketplaces",
                "publish": "Publish, update and delist"}


def _tool_allowed(name: str, permissions: dict[str, str] | None) -> bool:
    """``permissions`` is None for the seller's own session (or the Mac without a token).

    That reaches every tool except marketplace actions, which only a token or
    app the seller granted them reaches.
    """
    entry = TOOL_PERMISSIONS.get(name)
    if entry is None:
        return False
    area, level = entry
    if permissions is None:
        return area not in mcp_marketplace_tools.GRANTED_ONLY_AREAS
    return mcp_tokens.allows(permissions, area, level)


def _refusal(name: str, permissions: dict[str, str] | None) -> str:
    area, level = TOOL_PERMISSIONS[name]
    if permissions is None:
        return (
            f"{name} needs an MCP access token or connected app that the seller allowed to act on "
            f"marketplaces. In Anteroom Settings → Agents, set its Marketplaces access to {_LEVEL_NAMES[level]}."
        )
    return (
        f"This access token is not allowed to use {name}. To allow it, set "
        f"{_AREA_NAMES[area]} to {_LEVEL_NAMES[level]} for this token in "
        "Anteroom Settings → Agents."
    )


class McpToolError(Exception):
    """Expected user-facing tool error surfaced with MCP ``isError: true``."""


def tool_definitions() -> list[dict[str, Any]]:
    """Curated MCP tool catalog exposed to Claude, ChatGPT, Gemini, and Cursor.

    Each title also goes into the annotations, where 2025-03-26 clients read it.
    """
    attn_keys = {"item_keys": prop("array", items=prop("string", max_length=200), min_items=1, max_items=MAX_ATTENTION_KEYS)}
    str_prop = prop("string")
    obj_prop = prop("object")
    labels_prop = prop("array", items=str_prop, max_items=30)
    tools: list[dict[str, Any]] = [
        tool_def(
            "search_inventory",
            "Search inventory",
            "Search and filter the seller's Anteroom inventory by keyword "
            "(title, SKU, brand, labels, private notes), status, marketplace, "
            "unsent edits, schedule state, or favorites. Each item's draft_hold_reason "
            "is set while the seller has the draft on hold; skip those when scheduling or publishing.",
            {
                "query": prop("string", "Optional text search across title, SKU, brand, labels, and notes."),
                "status": prop("string", "Filter by inventory status.", enum=["draft", "active", "sold"]),
                "marketplace": prop("string", "Filter to items currently listed on this marketplace.", enum=sorted(MARKETS)),
                "unsent_edits_only": prop("boolean", "If true, return only items with Anteroom edits not yet sent to live marketplaces."),
                "unscheduled_only": prop("boolean", "If true, return only items that are not currently scheduled to publish."),
                "favorites_only": prop("boolean", "If true, return only items the seller starred."),
                "limit": prop("integer", minimum=1, maximum=100, default=25),
                "offset": prop("integer", minimum=0, default=0),
            },
        ),
        tool_def(
            "get_listing",
            "Get listing details",
            "Inspect full Anteroom listing details, fields, marketplace specifics, "
            "validation errors/warnings, Etsy eligibility, live/sold marketplace "
            "status, private notes, labels, photo metadata/URLs, and draft_hold_reason "
            "(set while the draft is on hold: it can't be marked ready, scheduled or published).",
            {"conversation_id": _CONV_ID_SCHEMA},
            required=["conversation_id"],
        ),
        tool_def(
            "get_listing_photos",
            "View listing photos",
            "View a listing's photos as images, in display order, to check its fields "
            "against them (brand and size tags, fabric content, flaws, measurements). "
            "Pass photo_ids to view only some. Read-only.",
            {
                "conversation_id": _CONV_ID_SCHEMA,
                "photo_ids": prop(
                    "array", "Only these photos (IDs from get_listing). Default: every photo.",
                    items=str_prop, min_items=1, max_items=MAX_PHOTO_COUNT,
                ),
                "max_side": prop(
                    "integer", "Longest side of each returned image in pixels. Raise it to read small tag text.",
                    minimum=MIN_PHOTO_SIDE, maximum=MAX_PHOTO_SIDE, default=DEFAULT_PHOTO_SIDE,
                ),
            },
            required=["conversation_id"],
        ),
        tool_def(
            "get_sales_analytics",
            "Get sales analytics",
            "Read sales and inventory analytics KPIs (units sold, revenue, profit, "
            "average price, median days to sell, margin, active inventory value, "
            "marketplace breakdown, and aging/stale items).",
            {
                "range": prop("string", enum=["7d", "30d", "90d", "ytd", "all", "custom"], default="30d"),
                "start": prop("string", "ISO date YYYY-MM-DD (used when range is custom)."),
                "end": prop("string", "ISO date YYYY-MM-DD (used when range is custom)."),
            },
        ),
        tool_def(
            "get_offer_activity",
            "Get offer activity",
            "Read marketplace offer analytics and recent sent offer log across "
            "eBay, Poshmark, Mercari, and Depop.",
            {
                "start": prop("string", "Start ISO date YYYY-MM-DD (defaults to 29 days ago)."),
                "end": prop("string", "End ISO date YYYY-MM-DD (defaults to today UTC)."),
                "timezone": prop("string", "IANA timezone name, e.g. America/Chicago.", default="UTC"),
                "limit": prop("integer", minimum=1, maximum=100, default=25),
            },
        ),
        tool_def(
            "run_etsy_audit",
            "Audit Etsy listings",
            "Run the read-only Etsy Not-Allowed audit to find unsold Etsy listings "
            "that fail Etsy Creativity Standards eligibility. Never delists.",
        ),
        tool_def(
            "get_needs_attention",
            "Get items that need attention",
            "Read the seller's Home Command Center snapshot: today's activity summary, "
            "seller goals progress, and high-priority Needs Attention inbox items "
            "(sold elsewhere/still listed, expired sessions, failed jobs, unsent edits, "
            "pending automation approvals/relist gaps, and potential duplicates).",
            {"timezone": prop("string", "IANA timezone name, e.g. America/Chicago.", default="UTC")},
        ),
        tool_def(
            "manage_attention_items",
            "Manage Needs Attention items",
            "Act on Needs Attention alerts in Anteroom (never changes listings or marketplaces). "
            f"dismiss snoozes item_keys for {home_dashboard.DISMISS_TTL_DAYS} days; resolve hides handled "
            "item_keys; restore returns hidden item_keys; mark_not_duplicate marks a pair distinct "
            "(item_key='duplicate:…' or first_id+second_id).",
            {
                "action": prop("string", "Action to perform.", enum=["dismiss", "resolve", "restore", "mark_not_duplicate"]),
                **attn_keys,
                "item_key": prop("string", "For mark_not_duplicate: potential duplicate alert key (duplicate:…).", max_length=200),
                "first_id": prop("string", "For mark_not_duplicate: first listing conversation_id.", max_length=200),
                "second_id": prop("string", "For mark_not_duplicate: second listing conversation_id.", max_length=200),
            },
            required=["action"],
            annotations=_IDEMPOTENT_WRITE_ANNOTATIONS,
        ),
        tool_def(
            "create_draft_listing",
            "Create draft listing",
            "Create an Anteroom draft; never publishes (publish_listing when approved). "
            "A passed title is locked and kept by generation; omit it for generation to write one. "
            "Bin/folder placeholder titles (e.g. A7-1) name only the draft. "
            "Add photos: add_listing_photos or create_photo_upload_url."
            + mcp_catalog_tools.WRITE_GUIDANCE,
            {
                "title": prop(
                    "string",
                    "Optional draft title. A title passed here is kept by generation; "
                    "omit it to let generate_listings write the title. A folder/bin "
                    "placeholder title (such as A7-1) is used only as the draft name "
                    "until generation writes the listing title.",
                    max_length=200,
                ),
                "description": prop("string", max_length=20000),
                **{k: prop("number", minimum=0) for k in ("price", "originalPrice", "cost")},
                "quantity": prop("integer", minimum=1),
                **{k: str_prop for k in (
                    "condition", "brand", "size", "primaryColor", "secondaryColor", "sku",
                    "category_path", "department",
                )},
                "tags": prop("array", items=str_prop),
                **{k: str_prop for k in ("material", "style", "care", "flaws")},
                "measurements": obj_prop,
                "labels": labels_prop,
                "private_notes": prop("string", max_length=10000),
                **{f"{m}_specifics": obj_prop for m in ("ebay", "poshmark", "mercari", "depop", "etsy")},
            },
            annotations=_WRITE_ANNOTATIONS,
        ),
        tool_def(
            "edit_listing",
            "Edit listing",
            "Stage field edits on an Anteroom listing or release locks via unlock_fields for "
            "generate_listings. Edited fields are locked in seller_fields unless unlocked; "
            "only set sku to a seller-provided value. Never pushes to live marketplaces "
            "(use send_unsent_edits)."
            + mcp_catalog_tools.WRITE_GUIDANCE,
            {
                "conversation_id": prop("string", "Listing / conversation ID to edit."),
                "expected_revision_id": prop("string", "Optional optimistic concurrency revision ID from get_listing."),
                "fields": prop(
                    "object",
                    "Partial dictionary of editable listing fields to update "
                    "(title, description, condition, price, originalPrice, quantity, "
                    "cost, sku, brand, size, primaryColor, secondaryColor, category_path, "
                    "department, tags, material, style, care, flaws, measurements, "
                    "labels, direct_category_ids, seller_fields, and <marketplace>_specifics).",
                ),
                "unlock_fields": prop(
                    "array",
                    "Optional list of field paths to remove from seller_fields (e.g. ['title'] "
                    "or ['title', 'ebay_specifics.title']) so generate_listings can rewrite them. "
                    "Can be passed on its own or alongside fields (e.g. fields={'title': ''}).",
                    items=prop("string", max_length=200),
                    min_items=1,
                    max_items=200,
                ),
            },
            required=["conversation_id"],
            annotations=_WRITE_ANNOTATIONS,
        ),
        tool_def(
            "manage_listing_photos",
            "Manage listing photos",
            "Reorder or remove photos attached to a listing in Anteroom. "
            "Does not push changes to live marketplaces.",
            {
                "conversation_id": str_prop,
                "action": prop("string", enum=["reorder", "remove"]),
                "ordered_photo_ids": prop(
                    "array",
                    "Complete ordered list of general photo IDs (required when action is 'reorder').",
                    items=str_prop,
                ),
                "photo_id": prop("string", "Photo ID to remove (required when action is 'remove')."),
            },
            required=["conversation_id", "action"],
            annotations=_WRITE_ANNOTATIONS,
        ),
        tool_def(
            "manage_labels_and_notes",
            "Manage labels and notes",
            "Add, remove, or replace listing labels, update private seller notes, "
            "or put a draft on hold, in Anteroom without contacting marketplaces.",
            {
                "conversation_id": str_prop,
                "set_labels": labels_prop,
                "add_labels": labels_prop,
                "remove_labels": labels_prop,
                "private_notes": prop("string", "Replace private seller notes.", max_length=10000),
                "append_note": prop("string", "Append a new line to private seller notes.", max_length=5000),
                "draft_hold_reason": prop(
                    "string",
                    "Put the draft on hold with this short reason (e.g. 'Needs model photo') so it can't be "
                    "marked Ready to list, scheduled or published until the hold is cleared; holding a "
                    "scheduled draft unschedules it. Pass an empty string to clear the hold.",
                    max_length=120,
                ),
            },
            required=["conversation_id"],
            annotations=_WRITE_ANNOTATIONS,
        ),
        tool_def(
            "delete_draft_listing",
            "Delete draft listing",
            "Delete an Anteroom draft that is not live or sold, including drafts with "
            "failed/earlier jobs or unlisted marketplace records. Keeps sales records "
            "and never contacts marketplaces. Refuses running jobs or tasks, live "
            "listings, recorded sales, and unconfirmed marketplace actions, naming "
            "the blocker. Requires confirm=true.",
            {
                "conversation_id": str_prop,
                "confirm": prop("boolean", "Must be true to delete this Anteroom draft and its saved history."),
            },
            required=["conversation_id", "confirm"],
            annotations=_DELETE_ANNOTATIONS,
        ),
        *mcp_favorite_tools.TOOLS,
    ]
    tools.extend(mcp_catalog_tools.TOOLS)
    tools.extend(mcp_import_match_tools.TOOLS)
    tools.extend(mcp_marketplace_tools.TOOLS)
    tools.extend(mcp_organize_tools.TOOLS)
    tools.extend(mcp_finance_tools.TOOLS)
    tools.extend(mcp_feedback_tools.TOOLS)
    tools.extend(mcp_photo_tools.TOOLS)
    tools.extend(mcp_reading_tools.TOOLS)
    tools.extend(mcp_generation_tools.TOOLS)
    tools.extend(mcp_sourcing_tools.TOOLS)
    tools.extend(mcp_automation_tools.TOOLS)
    return [{**tool, "annotations": {**tool["annotations"], "title": tool["title"]}} for tool in tools]


MAX_RPC_BATCH_SIZE = 20


def handle_rpc_payload(
    db: Session,
    payload: Any,
    *,
    session_id: str | None = None,
    protocol_version: str | None = None,
    bearer_token: str | None = None,
    permissions: dict[str, str] | None = None,
    deferred_deletes: list[str] | None = None,
    expired: Callable[[], bool] | None = None,
    agent: str | None = None,
    agent_ref: str | None = None,
    hosted: bool = False,
) -> tuple[Any | None, int, dict[str, str]]:
    """Process a JSON-RPC 2.0 request object or batch.

    ``permissions`` are the calling token's; None means the seller's own
    session (or loopback on the Mac), which reaches every tool but marketplace
    actions. ``agent`` names the token or app, for the jobs it starts.
    ``hosted`` says whether this is the hosted API or the Mac app, so the
    instructions name the database the tools actually read.

    Returns ``(response_body_or_none, http_status, extra_headers)``.
    When ``response_body_or_none`` is None (notifications only), HTTP 202 is returned.
    """
    active_version = (
        protocol_version if protocol_version in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
    )
    headers: dict[str, str] = {"MCP-Protocol-Version": active_version}
    if session_id:
        headers["Mcp-Session-Id"] = session_id

    if isinstance(payload, list):
        if not payload:
            return _rpc_error(None, -32600, "Invalid Request: empty batch"), 400, headers
        if len(payload) > MAX_RPC_BATCH_SIZE:
            return (
                _rpc_error(None, -32600, f"Invalid Request: batch exceeds maximum size of {MAX_RPC_BATCH_SIZE}"),
                400,
                headers,
            )
        responses: list[dict[str, Any]] = []
        for item in payload:
            if expired is not None and expired():
                raise TimeoutError
            resp, negotiated = _handle_single(
                db,
                item,
                headers=headers,
                bearer_token=bearer_token,
                permissions=permissions,
                deferred_deletes=deferred_deletes,
                agent=agent,
                agent_ref=agent_ref,
                hosted=hosted,
            )
            if negotiated:
                headers["MCP-Protocol-Version"] = negotiated
            if resp is not None:
                responses.append(resp)
        if not responses:
            return None, 202, headers
        return responses, 200, headers

    if not isinstance(payload, dict):
        return _rpc_error(None, -32600, "Invalid Request: expected JSON object"), 400, headers

    if expired is not None and expired():
        raise TimeoutError
    resp, negotiated = _handle_single(
        db,
        payload,
        headers=headers,
        bearer_token=bearer_token,
        permissions=permissions,
        deferred_deletes=deferred_deletes,
        agent=agent,
        agent_ref=agent_ref,
        hosted=hosted,
    )
    if negotiated:
        headers["MCP-Protocol-Version"] = negotiated
    if resp is None:
        return None, 202, headers
    return resp, 200, headers


def _handle_single(
    db: Session,
    message: Any,
    *,
    headers: dict[str, str],
    bearer_token: str | None,
    permissions: dict[str, str] | None,
    deferred_deletes: list[str] | None = None,
    agent: str | None = None,
    agent_ref: str | None = None,
    hosted: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "Invalid Request: jsonrpc must be '2.0'"), None

    method = message.get("method")
    msg_id = message.get("id")
    is_notification = "id" not in message
    params = message.get("params")
    if params is None:
        params = {}

    if not isinstance(method, str) or not method:
        return _rpc_error(msg_id, -32600, "Invalid Request: missing method"), None
    if not isinstance(params, dict):
        return _rpc_error(msg_id, -32602, "Invalid params: expected object"), None

    # Notifications (no id) require no JSON-RPC response body.
    if is_notification or method.startswith("notifications/"):
        return None, None

    if method == "initialize":
        requested = params.get("protocolVersion")
        negotiated = (
            requested if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS
            else LATEST_PROTOCOL_VERSION
        )
        headers.setdefault("Mcp-Session-Id", uuid.uuid4().hex)
        return _rpc_result(msg_id, {
            "protocolVersion": negotiated,
            "capabilities": {
                "tools": {"listChanged": False},
            },
            "serverInfo": {
                "name": "anteroom",
                "title": "Anteroom",
                "version": app_version(),
            },
            "instructions": server_instructions(hosted),
        }), negotiated

    if method == "ping":
        return _rpc_result(msg_id, {}), None

    if method == "tools/list":
        tools = [tool for tool in tool_definitions() if _tool_allowed(tool["name"], permissions)]
        return _rpc_result(msg_id, {"tools": tools}), None

    if method == "resources/list":
        return _rpc_result(msg_id, {"resources": []}), None

    if method == "prompts/list":
        return _rpc_result(msg_id, {"prompts": []}), None

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments")
        if not isinstance(name, str) or not name:
            return _rpc_error(msg_id, -32602, "Invalid params: tool name is required"), None
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _rpc_error(msg_id, -32602, "Invalid params: arguments must be an object"), None
        if name not in TOOL_PERMISSIONS:
            return _rpc_error(msg_id, -32602, f"Unknown tool: {name}"), None
        if not _tool_allowed(name, permissions):
            return _rpc_result(msg_id, _tool_error_result(_refusal(name, permissions))), None
        from anteroom.services import subscriptions

        try:
            subscriptions.require_feature(db, "mcp_access")
        except subscriptions.PlanLimitError as exc:
            return _rpc_result(msg_id, _tool_error_result(str(exc.detail))), None
        try:
            result_data = _dispatch_tool(
                db,
                name,
                arguments,
                bearer_token=bearer_token,
                deferred_deletes=deferred_deletes,
                agent=agent,
                agent_ref=agent_ref,
            )
        except KeyError:
            db.rollback()
            return _rpc_error(msg_id, -32602, f"Unknown tool: {name}"), None
        except (McpToolError, ValueError, RevisionConflict) as exc:
            db.rollback()
            return _rpc_result(msg_id, _tool_error_result(str(exc))), None
        except HTTPException as exc:
            db.rollback()
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            return _rpc_result(msg_id, _tool_error_result(detail)), None
        return _rpc_result(msg_id, _tool_success_result(result_data)), None

    return _rpc_error(msg_id, -32601, f"Method not found: {method}"), None


def _rpc_result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _rpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _tool_success_result(data: dict[str, Any]) -> dict[str, Any]:
    pending = data.pop(mcp_marketplace_tools.PENDING_KEY, None)
    if pending is not None:
        # Marketplace work runs once the call's session has closed (routes/mcp.py).
        return mcp_marketplace_tools.pending_result(pending)
    # Items after the JSON: photos, import links to check, or a feedback email
    # the route fills in once the session is closed (mcp_import_match_tools,
    # mcp_feedback_tools).
    extra = [*data.pop("_images", []), *data.pop("_after", []), *data.pop("_content", [])]
    return {
        "content": [{"type": "text", "text": json.dumps(data, indent=2, default=str)}, *extra],
        "isError": False,
    }


def _tool_error_result(message: str) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": message}],
        "isError": True,
    }


def _dispatch_tool(
    db: Session,
    name: str,
    args: dict[str, Any],
    *,
    bearer_token: str | None,
    deferred_deletes: list[str] | None = None,
    agent: str | None = None,
    agent_ref: str | None = None,
) -> dict[str, Any]:
    marketplace_handler = mcp_marketplace_tools.HANDLERS.get(name)
    if marketplace_handler is not None:
        return marketplace_handler(db, args, agent=agent, agent_ref=agent_ref)
    feedback_handler = mcp_feedback_tools.HANDLERS.get(name)
    if feedback_handler is not None:
        return feedback_handler(db, args, agent=agent)
    handlers = {
        "search_inventory": _tool_search_inventory,
        "get_listing": _tool_get_listing,
        "get_listing_photos": _tool_get_listing_photos,
        "get_sales_analytics": _tool_get_sales_analytics,
        "get_offer_activity": _tool_get_offer_activity,
        "run_etsy_audit": _tool_run_etsy_audit,
        "get_needs_attention": _tool_get_needs_attention,
        "manage_attention_items": _tool_manage_attention_items,
        "create_draft_listing": _tool_create_draft_listing,
        "edit_listing": _tool_edit_listing,
        "manage_listing_photos": _tool_manage_listing_photos,
        "manage_labels_and_notes": _tool_manage_labels_and_notes,
        "delete_draft_listing": _tool_delete_draft_listing,
        **mcp_favorite_tools.HANDLERS,
        **mcp_catalog_tools.HANDLERS,
        **mcp_organize_tools.HANDLERS,
        **mcp_import_match_tools.HANDLERS,
        **mcp_finance_tools.HANDLERS,
        **mcp_photo_tools.HANDLERS,
        **mcp_reading_tools.HANDLERS,
        **mcp_generation_tools.HANDLERS,
        **mcp_sourcing_tools.HANDLERS,
        **mcp_automation_tools.HANDLERS,
    }
    handler = handlers.get(name)
    if handler is None:
        raise KeyError(name)
    return handler(db, args, bearer_token=bearer_token, deferred_deletes=deferred_deletes)


# ---------------------------------------------------------------------------
# Read-only tools
# ---------------------------------------------------------------------------


def _tool_search_inventory(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    query_text = str(args.get("query") or "").strip().casefold()
    status_filter = str(args.get("status") or "").strip().lower() or None
    if status_filter and status_filter not in {"draft", "active", "sold"}:
        raise McpToolError("status must be one of: draft, active, sold.")
    marketplace_filter = str(args.get("marketplace") or "").strip().lower() or None
    if marketplace_filter and marketplace_filter not in MARKETS:
        raise McpToolError(f"marketplace must be one of: {', '.join(sorted(MARKETS))}.")
    unsent_only = bool(args.get("unsent_edits_only"))
    unscheduled_only = bool(args.get("unscheduled_only"))
    favorites_only = bool(args.get("favorites_only"))
    limit = _bounded_int(args.get("limit"), default=25, minimum=1, maximum=100)
    offset = _bounded_int(args.get("offset"), default=0, minimum=0, maximum=10000)

    conv_query = select(Conversation).order_by(Conversation.updated_at.desc(), Conversation.id.desc())
    if favorites_only:
        conv_query = conv_query.where(Conversation.favorite.is_(True))
    convs = list(db.scalars(conv_query).all())
    if not convs:
        return {"total": 0, "offset": offset, "limit": limit, "items": []}

    has_conv_filter = bool(favorites_only)
    conv_ids = [c.id for c in convs]

    # Read compact stored inventory_fields plus only the two extra keys search_inventory
    # uses (condition and revision-only labels), avoiding ~35 KB full listing_json blobs.
    revisions_by_conv: dict[str, str] = {}
    fields_by_conv: dict[str, dict[str, Any]] = {}
    holds_by_conv: dict[str, str] = {}
    readiness_by_conv: dict[str, tuple[bool, str | None, Any, str | None, int | None]] = {}
    listing_query = (
        select(
            Listing.conversation_id,
            Listing.current_revision_id,
            Listing.ready_to_list,
            Listing.scheduled_status,
            Listing.scheduled_publish_at,
            Listing.validation_status,
            Listing.validation_errors,
            ListingRevision.inventory_fields,
            json_value(ListingRevision.listing_json, "condition"),
            json_value(ListingRevision.listing_json, "labels"),
            Listing.draft_hold_reason,
        )
        .outerjoin(ListingRevision, ListingRevision.id == Listing.current_revision_id)
    )
    if has_conv_filter:
        listing_rows = []
        for start in range(0, len(conv_ids), 500):
            batch = conv_ids[start : start + 500]
            listing_rows.extend(db.execute(listing_query.where(Listing.conversation_id.in_(batch))).all())
    else:
        listing_rows = db.execute(listing_query).all()
    for (
        conv_id,
        rev_id,
        ready_to_list,
        sched_status,
        sched_at,
        val_status,
        val_errors,
        inv_fields,
        condition,
        doc_labels,
        hold,
    ) in listing_rows:
        if rev_id:
            revisions_by_conv[conv_id] = rev_id
        if hold:
            holds_by_conv[conv_id] = hold
        if isinstance(val_errors, list):
            err_count: int | None = sum(
                1 for item in val_errors if not isinstance(item, dict) or item.get("severity") != "warning"
            )
        elif val_status == "valid":
            err_count = 0
        else:
            err_count = None
        readiness_by_conv[conv_id] = (bool(ready_to_list), sched_status, sched_at, val_status, err_count)
        if isinstance(inv_fields, dict):
            doc = dict(inv_fields)
            if condition is not None:
                doc["condition"] = condition
            if doc_labels is not None:
                doc["labels"] = doc_labels
            fields_by_conv[conv_id] = doc

    direct_summaries = MarketplaceListingRepo(db).summaries()
    notes_by_conv = {conv.id: parse_notes(conv.notes) for conv in convs}
    own_statuses = item_status.statuses(db, list(notes_by_conv.items()), whole_shop=not favorites_only)
    unsent_ids = pending_edit_ids(db, convs, revisions_by_conv, commit_backfill=False)

    photo_count_query = (
        select(Photo.conversation_id, func.count(Photo.id))
        .where(Photo.marketplace.is_(None))
        .group_by(Photo.conversation_id)
    )
    photo_counts: dict[str, int] = {}
    if has_conv_filter:
        for start in range(0, len(conv_ids), 500):
            batch = conv_ids[start : start + 500]
            for conv_id, count in db.execute(photo_count_query.where(Photo.conversation_id.in_(batch))).all():
                photo_counts[conv_id] = int(count)
    else:
        for conv_id, count in db.execute(photo_count_query).all():
            photo_counts[conv_id] = int(count)

    matched: list[dict[str, Any]] = []
    for conv in convs:
        doc = fields_by_conv.get(conv.id) or {}
        notes = notes_by_conv[conv.id]
        labels = inventory_labels.item_labels(notes, doc)
        direct = direct_summaries.get(conv.id) or {}
        sold = {m for m, rec in direct.items() if rec.get("state") == "sold"} | {
            str(m).lower()
            for m, when in ((notes.get("vendooDates") or {}).get("soldByMarketplace") or {}).items()
            if when
        }
        own_status = own_statuses.get(conv.id)
        if own_status is not None:
            sold.update(own_status.sold_on)
        if own_status is not None and (
            own_status.own
            or notes.get("vendooStatus") in item_status.VENDOO_STATUSES
            or conv.status not in item_status.VENDOO_STATUSES
        ):
            effective_status = own_status.status
        else:
            effective_status = conv.status
        if status_filter and effective_status != status_filter:
            continue
        # As the web app reads it: the import's marketplaces less the ones Anteroom
        # delisted or the seller marked not listed, plus Anteroom's own live
        # listings, less the marketplaces the item sold on.
        removed = set(removed_marketplaces(notes, {
            m: str(rec["listing_url"]) for m, rec in direct.items() if rec.get("listing_url")}))
        imported = {str(m).lower() for m in (notes.get("vendooMarketplaces") or []) if isinstance(m, str)}
        live_markets = sorted(
            ({m for m, rec in direct.items() if rec.get("state") in LIVE_STATES} | (imported - removed)) - sold
        )
        sold_markets = sorted(sold)
        has_unsent = conv.id in unsent_ids

        if marketplace_filter and marketplace_filter not in live_markets:
            continue
        if unsent_only and not has_unsent:
            continue
        ready_to_list, sched_status, sched_at, val_status, val_error_count = readiness_by_conv.get(
            conv.id, (False, None, None, None, None)
        )
        if unscheduled_only and sched_status in {"scheduled", "publishing"}:
            continue
        val_valid = True if val_status == "valid" else False if val_status == "error" else None

        title = str(doc.get("title") or conv.title or "Untitled")
        sku = str(doc.get("sku") or notes.get("sku") or "")
        brand = str(doc.get("brand") or "")
        seller_notes = str(notes.get("sellerNotes") or "")
        if query_text:
            haystack = " ".join([title, sku, brand, " ".join(labels), seller_notes]).casefold()
            if query_text not in haystack:
                continue

        matched.append({
            "conversation_id": conv.id,
            "title": title,
            "status": effective_status,
            "price": doc.get("price"),
            "cost": doc.get("cost"),
            "quantity": doc.get("quantity"),
            "sku": sku or None,
            "brand": brand or None,
            "condition": doc.get("condition") or None,
            "labels": labels,
            "live_marketplaces": live_markets,
            "sold_marketplaces": sold_markets,
            "unsent_edits": has_unsent,
            "draft_hold_reason": holds_by_conv.get(conv.id),
            "ready_to_list": ready_to_list,
            "scheduled_status": sched_status,
            "scheduled_publish_at": sched_at.isoformat() if sched_at else None,
            "validation_status": val_status,
            "validation_valid": val_valid,
            "validation_error_count": val_error_count,
            "photo_count": photo_counts.get(conv.id, 0),
            "favorite": bool(conv.favorite),
            "updated_at": conv.updated_at.isoformat() if conv.updated_at else None,
        })

    page = matched[offset : offset + limit]
    return {
        "total": len(matched),
        "offset": offset,
        "limit": limit,
        "items": page,
    }


def _checked_marketplaces(doc: dict[str, Any]) -> list[str]:
    forms = doc.get(native_contract.KEY)
    saved = [market for market in forms if market in KNOWN_MARKETPLACES] if isinstance(forms, dict) else []
    chosen = set(get_selected_marketplaces()) | set(saved)
    return [market for market in KNOWN_MARKETPLACES if market in chosen]


def _tool_get_listing(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    conv_id = _require_str(args, "conversation_id")
    conv = ConversationRepo(db).get(conv_id)
    if conv is None:
        raise McpToolError("Listing not found.")

    listing_repo = ListingRepo(db)
    current = listing_repo.get_current(conv_id)
    revision = listing_repo.get_revision(current.current_revision_id) if current and current.current_revision_id else None
    raw_doc = revision.listing_json if revision and isinstance(revision.listing_json, dict) else {}
    editable = stored_listing_fields(raw_doc) if raw_doc else {}
    if not editable.get("title"):
        editable["title"] = conv.title or ""

    photos = db.scalars(
        select(Photo)
        .where(Photo.conversation_id == conv_id)
        .order_by(Photo.display_order, Photo.created_at, Photo.id)
    ).all()
    photo_payload = [
        {
            "id": p.id,
            "display_order": p.display_order,
            "marketplace": p.marketplace,
            "width": p.width,
            "height": p.height,
            "size_bytes": p.size_bytes,
            "mime_type": p.mime_type,
            "has_crop": bool((p.edits or {}).get("crop")),
            "url": f"/api/photos/{p.id}",
            "thumb_url": cover_thumb_url(p.id, p.checksum),
        }
        for p in photos
    ]

    # The saved version as scheduling and publishing check it, marketplace forms
    # included, for every marketplace the seller sells on or has a form for.
    checked = _checked_marketplaces(raw_doc)
    validation = draft_scheduling.check_revision(db, conv_id, raw_doc, marketplaces=checked)
    notes = parse_notes(conv.notes)
    labels = inventory_labels.item_labels(notes, editable)
    direct = MarketplaceListingRepo(db).summaries(conv_id).get(conv_id, {})
    revisions_map = {conv_id: revision.id} if revision else {}
    has_unsent = conv_id in pending_edit_ids(db, [conv], revisions_map, commit_backfill=False)
    from anteroom.services import label_costs

    cost_of_goods = label_costs.describe_item_cost(db, conv, editable, notes)

    return {
        "conversation_id": conv.id,
        "status": conv.status,
        "current_revision_id": revision.id if revision else None,
        "created_at": conv.created_at.isoformat() if conv.created_at else None,
        "updated_at": conv.updated_at.isoformat() if conv.updated_at else None,
        "unsent_edits": has_unsent,
        "labels": labels,
        "cost_of_goods": cost_of_goods,
        "private_notes": str(notes.get("sellerNotes") or ""),
        "draft_hold_reason": current.draft_hold_reason if current else None,
        "listing": editable,
        "validation": {
            "valid": validation.valid,
            "can_send": validation.can_send,
            "errors": validation.errors,
            "warnings": validation.warnings,
            "marketplaces": checked,
        },
        "etsy_eligible": etsy_eligible(editable),
        "marketplaces": direct,
        "photos": photo_payload,
        "generation": mcp_generation_tools.generation_state(db, conv_id),
    }


def _tool_get_listing_photos(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    conv_id = _require_str(args, "conversation_id")
    if ConversationRepo(db).get(conv_id) is None:
        raise McpToolError("Listing not found.")
    max_side = _bounded_int(
        args.get("max_side"), default=DEFAULT_PHOTO_SIDE, minimum=MIN_PHOTO_SIDE, maximum=MAX_PHOTO_SIDE,
    )
    photos = db.scalars(
        select(Photo)
        .where(Photo.conversation_id == conv_id)
        .order_by(Photo.display_order, Photo.created_at, Photo.id)
    ).all()
    wanted = args.get("photo_ids")
    if wanted is not None:
        if (not isinstance(wanted, list) or not wanted or len(wanted) > MAX_PHOTO_COUNT
                or not all(isinstance(i, str) for i in wanted)):
            raise McpToolError(f"photo_ids must be a list of 1 to {MAX_PHOTO_COUNT} photo IDs.")
        unknown = sorted(set(wanted) - {p.id for p in photos})
        if unknown:
            raise McpToolError(f"Photo not found on this listing: {', '.join(unknown)}.")
        photos = [p for p in photos if p.id in set(wanted)]
    return {
        "conversation_id": conv_id,
        "photos": [
            {
                "id": p.id,
                "display_order": p.display_order,
                "marketplace": p.marketplace,
                "width": p.width,
                "height": p.height,
                "has_crop": bool((p.edits or {}).get("crop")),
            }
            for p in photos
        ],
        "pushed_to_marketplaces": False,
        "_images": [_photo_placeholder(p.id, p.stored_filename, max_side) for p in photos],
    }


def _photo_placeholder(photo_id: str, key: str, max_side: int) -> dict[str, Any]:
    return {"type": "image", "mimeType": "image/jpeg", "data": "",
            _PHOTO_PLACEHOLDER: {"id": photo_id, "key": key, "max_side": max_side}}


def pending_photos(body: Any) -> list[tuple[list[Any], int]]:
    """Where a response still holds photo placeholders, as (content list, index) pairs."""
    responses = body if isinstance(body, list) else [body]
    found = []
    for response in responses:
        result = response.get("result") if isinstance(response, dict) else None
        content = result.get("content") if isinstance(result, dict) else None
        if isinstance(content, list):
            found.extend(
                (content, index) for index, item in enumerate(content)
                if isinstance(item, dict) and _PHOTO_PLACEHOLDER in item
            )
    return found


def load_pending_photos(pending: list[tuple[list[Any], int]], *, deadline: float) -> None:
    """Replace each placeholder with its downscaled JPEG, or a line naming a photo that failed.

    Runs after the call's database session is closed: photo bytes may come from
    Storage over the network. ``deadline`` is a ``time.monotonic()`` value.
    """
    import base64
    import time

    from anteroom.services import image_decode

    for content, index in pending:
        photo = content[index][_PHOTO_PLACEHOLDER]
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            content[index] = {"type": "text", "text": f"Photo {photo['id']} was not loaded in time. Ask for it again."}
            continue
        try:
            # Mac uploads keep the camera's bytes, EXIF orientation included.
            jpeg = image_decode.jpeg(read_photo(photo["key"], timeout=remaining),
                                     max_side=photo["max_side"], quality=82)
        except Exception:  # noqa: BLE001 - one unreadable photo must not fail the others
            content[index] = {"type": "text", "text": f"Photo {photo['id']} could not be loaded."}
            continue
        content[index] = {"type": "image", "mimeType": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")}


def read_photo(key: str, *, timeout: float) -> bytes:
    from anteroom.services.hosted_context import HostedPhotoStore
    from anteroom.services.photo_store import photo_store

    store = photo_store()
    if not isinstance(store, HostedPhotoStore):
        return store.read(key)
    from anteroom.services import hosted_photos, hosted_storage

    token = store.storage_token()
    # A token Storage refuses (an MCP access token or a connected app's) reads
    # on the server key, which checks the key belongs to this seller.
    if token is None:
        return hosted_storage.photo_call("GET", key, timeout=min(timeout, 30.0))
    return hosted_photos.storage_call("GET", key, token, owner=store.owner, timeout=min(timeout, 20.0))


def _tool_get_sales_analytics(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    range_id = str(args.get("range") or "30d").strip().lower()
    start = _parse_optional_date(args.get("start"), "start")
    end = _parse_optional_date(args.get("end"), "end")
    try:
        payload = inventory_analytics(db, range_id=range_id, start=start, end=end)
    except ValueError as exc:
        raise McpToolError(str(exc)) from exc
    # Keep MCP output focused and within comfortable LLM context sizes.
    return {
        "range": payload.get("range"),
        "start": payload.get("start"),
        "end": payload.get("end"),
        "inventory": payload.get("inventory"),
        "sales": payload.get("sales"),
        "previous": payload.get("previous"),
        "marketplaces": payload.get("marketplaces"),
        "stale_top": (payload.get("stale") or [])[:15],
        "recent_sales": (payload.get("recent") or [])[:20],
    }


def _tool_get_offer_activity(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    today = datetime.now(UTC).date()
    end = _parse_optional_date(args.get("end"), "end") or today
    start = _parse_optional_date(args.get("start"), "start") or (end - timedelta(days=29))
    tz = str(args.get("timezone") or "UTC").strip() or "UTC"
    limit = _bounded_int(args.get("limit"), default=25, minimum=1, maximum=100)
    try:
        summary = offer_analytics(db, start=start, end=end, timezone=tz)
        log = offer_log(db, limit=limit)
    except Exception as exc:
        raise McpToolError(f"Could not read offer activity: {exc}") from exc
    return {
        "summary": summary,
        "recent_offers": log,
    }


def _tool_run_etsy_audit(db: Session, _args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    items = etsy_not_allowed_live(db)
    return {
        "count": len(items),
        "note": "Read-only audit. Review and delist any ineligible Etsy listings inside Anteroom.",
        "items": items,
    }


def _tool_get_needs_attention(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    tz = str(args.get("timezone") or "UTC").strip() or "UTC"
    return home_dashboard.home_summary(db, tz_name=tz)


def _attention_keys(args: dict[str, Any]) -> list[str]:
    raw = args.get("item_keys")
    if not isinstance(raw, list) or not raw:
        raise McpToolError("item_keys must list at least one Needs Attention item key.")
    if len(raw) > MAX_ATTENTION_KEYS:
        raise McpToolError(f"Send at most {MAX_ATTENTION_KEYS} item keys at a time.")
    keys: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 200:
            raise McpToolError("Each item key must be a non-empty string of at most 200 characters.")
        if value.strip() not in keys:
            keys.append(value.strip())
    return keys


def _tool_dismiss_attention_items(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    keys = _attention_keys(args)
    items = home_dashboard.attention_items(db)
    dismissed: list[dict[str, Any]] = []
    not_found: list[str] = []
    for key in keys:
        if key not in items:
            not_found.append(key)
            continue
        dismissed.append(home_dashboard.dismiss_attention_item(db, item_key=key, kind=items[key]["kind"]))
    return {"dismissed": dismissed, "not_found": not_found}


def _tool_resolve_attention_items(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import similar_items

    keys = _attention_keys(args)
    items = home_dashboard.attention_items(db)
    resolved: list[dict[str, Any]] = []
    not_found: list[str] = []
    for key in keys:
        item = items.get(key)
        if item is None:
            not_found.append(key)
            continue
        try:
            resolved.append(home_dashboard.resolve_attention_item(
                db, item_key=key, kind=item["kind"], fingerprint=item["fingerprint"],
            ))
        except similar_items.MergeError:
            not_found.append(key)
    return {"resolved": resolved, "not_found": not_found}


def _tool_restore_attention_items(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    keys = _attention_keys(args)
    restored = [key for key in keys if home_dashboard.restore_attention_item(db, item_key=key)]
    return {"restored": restored, "not_hidden": [key for key in keys if key not in restored]}


def _nonempty_id(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 200:
        raise McpToolError(f"{key} is required: a non-empty string of at most 200 characters.")
    return value.strip()


def _tool_mark_not_duplicate(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    """The same decision as Resolve → Not duplicates on Home: listed under Resolved for good."""
    from anteroom.services import similar_items

    key = args.get("item_key")
    if key is not None:
        prefix, _, rest = _nonempty_id(args, "item_key").partition(":")
        first, _, second = rest.partition(":")
        if prefix != "duplicate" or not first or not second:
            raise McpToolError("item_key must be a potential duplicate's key from get_needs_attention (duplicate:…).")
    else:
        first, second = _nonempty_id(args, "first_id"), _nonempty_id(args, "second_id")
    first, second = sorted((first, second))
    if first == second:
        raise McpToolError("first_id and second_id must name two different items.")
    try:
        home_dashboard.resolve_attention_item(
            db, item_key=f"duplicate:{first}:{second}", kind="duplicate_listing", fingerprint="",
        )
    except similar_items.MergeError as exc:
        raise McpToolError(str(exc)) from exc
    return {"ok": True, "first_id": first, "second_id": second, "not_duplicate": True}


def _tool_manage_attention_items(db: Session, args: dict[str, Any], **kw: Any) -> dict[str, Any]:
    action = args.get("action")
    if action == "dismiss":
        return _tool_dismiss_attention_items(db, args, **kw)
    if action == "resolve":
        return _tool_resolve_attention_items(db, args, **kw)
    if action == "restore":
        return _tool_restore_attention_items(db, args, **kw)
    if action == "mark_not_duplicate":
        return _tool_mark_not_duplicate(db, args, **kw)
    raise McpToolError("action is required and must be one of: dismiss, resolve, restore, mark_not_duplicate.")


# ---------------------------------------------------------------------------
# Local write tools: they change only Anteroom's drafts and saved edits, never a marketplace
# ---------------------------------------------------------------------------


def _normalize_incoming_fields(raw_fields: dict[str, Any]) -> dict[str, Any]:
    """Map convenient aliases and validate against the seller-editable contract."""
    mapped: dict[str, Any] = {}
    for key, value in raw_fields.items():
        if key not in _ALLOWED_MCP_FIELDS:
            raise McpToolError(f"Unsupported or operational field: {key}")
        target_key = "primaryColor" if key == "color" else "category_path" if key == "category" else key
        mapped[target_key] = value
    return mapped


def _normalize_unlock_fields(raw_unlock: Any) -> set[str]:
    if raw_unlock is None:
        return set()
    if not isinstance(raw_unlock, list) or not raw_unlock or len(raw_unlock) > 200:
        raise McpToolError("unlock_fields must be a non-empty list of up to 200 field paths.")
    paths: set[str] = set()
    for item in raw_unlock:
        if not isinstance(item, str) or not item.strip() or len(item.strip()) > 200:
            raise McpToolError("Each entry in unlock_fields must be a non-empty string of at most 200 characters.")
        path = item.strip()
        if path == "color":
            path = "primaryColor"
        elif path == "category":
            path = "category_path"
        paths.add(path)
    return paths


def _tool_create_draft_listing(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    raw_title = args.get("title")
    if raw_title is not None and not isinstance(raw_title, str):
        raise McpToolError("title must be a string.")
    title = raw_title.strip() if isinstance(raw_title, str) else ""
    if len(title) > 200:
        raise McpToolError("title must be at most 200 characters.")
    private_notes = args.get("private_notes")
    from anteroom.services.generation_schema import is_placeholder_title

    placeholder_title = bool(title) and is_placeholder_title(title)

    raw_fields = {k: v for k, v in args.items() if k not in {"private_notes", "title"}}
    listing_data = _normalize_incoming_fields(raw_fields)
    if title:
        listing_data["title"] = title
    editable_listing(listing_data)

    initial_notes_dict: dict[str, Any] = {}
    if isinstance(private_notes, str) and private_notes.strip():
        initial_notes_dict["sellerNotes"] = private_notes.strip()
    if isinstance(listing_data.get("labels"), list) and listing_data["labels"]:
        initial_notes_dict["vendooLabels"] = ", ".join(
            str(label).strip() for label in listing_data["labels"] if str(label).strip()
        )
    notes_str = json.dumps(initial_notes_dict) if initial_notes_dict else None

    conv = Conversation(title=title or None, notes=notes_str, status="draft")
    db.add(conv)
    db.flush()

    saved = listing_editor.save_listing_edit(
        conv.id, listing_data, db, source="mcp", commit=True,
        unlock_fields={"title"} if placeholder_title else None,
    )
    return {
        "ok": True,
        "conversation_id": conv.id,
        "status": "draft",
        "revision_id": saved["revision_id"],
        "listing": saved["listing"],
        "validation": saved["validation"],
        "published": False,
        "note": "Created as a draft in Anteroom only. Review and publish from "
        + ("Anteroom (myanteroom.com)." if hasattr(db, "user_id") else "the Anteroom app on this Mac."),
    }


def _tool_edit_listing(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services.seller_overrides import locked_paths

    conv_id = _require_str(args, "conversation_id")
    raw_fields = args.get("fields")
    if raw_fields is not None and not isinstance(raw_fields, dict):
        raise McpToolError("fields must be an object of listing fields to update.")
    unlock_paths = _normalize_unlock_fields(args.get("unlock_fields"))
    if not raw_fields and not unlock_paths:
        raise McpToolError("Provide fields to update and/or unlock_fields.")
    expected_revision_id = args.get("expected_revision_id")
    if expected_revision_id is not None and not isinstance(expected_revision_id, str):
        raise McpToolError("expected_revision_id must be a string.")

    conv = ConversationRepo(db).get(conv_id)
    if conv is None:
        raise McpToolError("Listing not found.")
    _assert_not_busy(db, conv_id)

    updates = _normalize_incoming_fields(raw_fields) if raw_fields else {}

    listing_repo = ListingRepo(db)
    current = listing_repo.get_current(conv_id)
    revision = listing_repo.get_revision(current.current_revision_id) if current and current.current_revision_id else None
    previous_doc = revision.listing_json if revision and isinstance(revision.listing_json, dict) else {}
    merged = copy.deepcopy(previous_doc)

    if "seller_fields" in updates and isinstance(updates["seller_fields"], list):
        requested = {str(path).strip() for path in updates["seller_fields"] if isinstance(path, str) and path.strip()}
        unlock_paths |= locked_paths(previous_doc) - requested

    for key, value in updates.items():
        if key in _MERGED_DICT_KEYS and isinstance(value, dict) and isinstance(merged.get(key), dict):
            combined = copy.deepcopy(merged[key])
            combined.update(value)
            merged[key] = combined
        else:
            merged[key] = value

    # Validate the seller-editable projection before passing to listing_editor.
    editable_listing(stored_listing_fields(merged))

    if expected_revision_id is None:
        expected_revision_id = revision.id if revision else ""
    saved = listing_editor.save_listing_edit(
        conv_id,
        merged,
        db,
        source="mcp",
        expected_revision_id=expected_revision_id,
        commit=False,
        unlock_fields=unlock_paths or None,
    )
    new_title = str(saved["listing"].get("title") or "").strip()
    if new_title and new_title != conv.title:
        conv.title = new_title
    elif "title" in updates and not new_title:
        conv.title = None
    db.commit()

    has_live = bool(
        db.scalar(
            select(MarketplaceListing.id)
            .where(MarketplaceListing.conversation_id == conv_id, MarketplaceListing.state.in_(LIVE_STATES))
            .limit(1)
        )
    )
    return {
        "ok": True,
        "conversation_id": conv_id,
        "revision_id": saved["revision_id"],
        "listing": stored_listing_fields(saved["listing"]),
        "validation": saved["validation"],
        "pushed_to_marketplaces": False,
        "unsent_live_edit": has_live,
        "note": (
            "Saved in Anteroom as an unsent edit. Live marketplaces were NOT updated; "
            "review and send from Anteroom."
            if has_live
            else "Saved to the Anteroom draft. Nothing was published."
        ),
    }


def _tool_manage_listing_photos(
    db: Session,
    args: dict[str, Any],
    *,
    bearer_token: str | None = None,
    deferred_deletes: list[str] | None = None,
) -> dict[str, Any]:
    from anteroom.services.draft_scheduling import unschedule_on_edit

    conv_id = _require_str(args, "conversation_id")
    action = str(args.get("action") or "").strip().lower()
    conv = ConversationRepo(db).get(conv_id)
    if conv is None:
        raise McpToolError("Listing not found.")
    _assert_not_busy(db, conv_id)

    if action == "reorder":
        ordered_ids = args.get("ordered_photo_ids")
        if not isinstance(ordered_ids, list) or not ordered_ids or not all(isinstance(i, str) for i in ordered_ids):
            raise McpToolError("ordered_photo_ids must be a non-empty list of photo IDs.")
        rows = db.scalars(
            select(Photo).where(Photo.conversation_id == conv_id, Photo.marketplace.is_(None))
        ).all()
        if len(set(ordered_ids)) != len(ordered_ids) or set(ordered_ids) != {r.id for r in rows}:
            raise McpToolError("ordered_photo_ids must include every general photo on this listing exactly once.")
        positions = {pid: idx for idx, pid in enumerate(ordered_ids)}
        for row in rows:
            row.display_order = positions[row.id]
        unschedule_on_edit(db, conv_id, reason="Photos changed after scheduling; review and reschedule before publishing.")
        db.commit()
        return {
            "ok": True,
            "conversation_id": conv_id,
            "action": "reorder",
            "ordered_photo_ids": ordered_ids,
            "pushed_to_marketplaces": False,
        }

    if action == "remove":
        photo_id = _require_str(args, "photo_id")
        photo = db.scalar(
            select(Photo).where(Photo.id == photo_id, Photo.conversation_id == conv_id)
        )
        if photo is None:
            raise McpToolError("Photo not found on this listing.")
        stored_key = photo.stored_filename
        source_key = photo.source_filename
        remove_photo_selections(db, conv_id, photo_id)
        db.delete(photo)
        unschedule_on_edit(db, conv_id, reason="Photos changed after scheduling; review and reschedule before publishing.")
        db.commit()
        _best_effort_delete_photo_files(
            db, stored_key, source_key, bearer_token=bearer_token, deferred_deletes=deferred_deletes,
        )
        remaining = db.scalars(
            select(Photo.id)
            .where(Photo.conversation_id == conv_id)
            .order_by(Photo.display_order, Photo.created_at, Photo.id)
        ).all()
        return {
            "ok": True,
            "conversation_id": conv_id,
            "action": "remove",
            "removed_photo_id": photo_id,
            "remaining_photo_ids": list(remaining),
            "pushed_to_marketplaces": False,
        }

    raise McpToolError("action must be 'reorder' or 'remove'.")


def _tool_manage_labels_and_notes(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    conv_id = _require_str(args, "conversation_id")
    conv = ConversationRepo(db).get(conv_id)
    if conv is None:
        raise McpToolError("Listing not found.")
    _assert_not_busy(db, conv_id)

    notes = parse_notes(conv.notes)
    listing_repo = ListingRepo(db)
    current = listing_repo.get_current(conv_id)
    revision = listing_repo.get_revision(current.current_revision_id) if current and current.current_revision_id else None
    doc = copy.deepcopy(revision.listing_json) if revision and isinstance(revision.listing_json, dict) else {}

    existing_labels = inventory_labels.item_labels(notes, doc)
    updated_labels = list(existing_labels)
    labels_changed = False

    if "set_labels" in args and args["set_labels"] is not None:
        if not isinstance(args["set_labels"], list):
            raise McpToolError("set_labels must be a list of strings.")
        updated_labels = _dedupe_labels(args["set_labels"])
        labels_changed = True
    if "add_labels" in args and args["add_labels"] is not None:
        if not isinstance(args["add_labels"], list):
            raise McpToolError("add_labels must be a list of strings.")
        updated_labels = _dedupe_labels(updated_labels + list(args["add_labels"]))
        labels_changed = True
    if "remove_labels" in args and args["remove_labels"] is not None:
        if not isinstance(args["remove_labels"], list):
            raise McpToolError("remove_labels must be a list of strings.")
        remove_set = {str(x).strip().casefold() for x in args["remove_labels"]}
        updated_labels = [lbl for lbl in updated_labels if lbl.casefold() not in remove_set]
        labels_changed = True

    if len(updated_labels) > 30:
        raise McpToolError("A listing may have at most 30 labels.")

    existing_note = str(notes.get("sellerNotes") or "")
    new_note = existing_note
    note_changed = False
    if "private_notes" in args and args["private_notes"] is not None:
        if not isinstance(args["private_notes"], str):
            raise McpToolError("private_notes must be a string.")
        new_note = args["private_notes"].strip()
        note_changed = True
    if "append_note" in args and args["append_note"] is not None:
        if not isinstance(args["append_note"], str):
            raise McpToolError("append_note must be a string.")
        addition = args["append_note"].strip()
        if addition:
            new_note = f"{new_note}\n{addition}".strip() if new_note else addition
            note_changed = True

    hold_changed = "draft_hold_reason" in args and args["draft_hold_reason"] is not None
    if hold_changed and not isinstance(args["draft_hold_reason"], str):
        raise McpToolError("draft_hold_reason must be a string.")

    if not labels_changed and not note_changed and not hold_changed:
        raise McpToolError("Provide at least one label, private_notes or draft_hold_reason change.")

    note_updates: dict[str, Any] = {}
    if labels_changed:
        note_updates["vendooLabels"] = ", ".join(updated_labels)
    if note_changed:
        note_updates["sellerNotes"] = new_note

    if labels_changed and revision is not None:
        doc["labels"] = updated_labels
        listing_editor.save_listing_edit(
            conv_id, doc, db, source="mcp", expected_revision_id=revision.id, commit=False,
        )

    hold = current.draft_hold_reason if current else None
    if hold_changed:
        try:
            hold = draft_scheduling.set_draft_hold(db, conv_id, args["draft_hold_reason"], commit=False)["draft_hold_reason"]
        except draft_scheduling.SchedulePublishError as exc:
            db.rollback()
            raise McpToolError(exc.detail) from exc

    if note_updates:
        conv.notes = merge_notes(conv.notes, note_updates)
    db.commit()

    return {
        "ok": True,
        "conversation_id": conv_id,
        "labels": updated_labels,
        "private_notes": new_note,
        "draft_hold_reason": hold,
        "pushed_to_marketplaces": False,
    }


def _tool_delete_draft_listing(
    db: Session,
    args: dict[str, Any],
    *,
    bearer_token: str | None = None,
    deferred_deletes: list[str] | None = None,
) -> dict[str, Any]:
    conv_id = _require_str(args, "conversation_id")
    if args.get("confirm") is not True:
        raise McpToolError("Set confirm=true to delete this unsent Anteroom draft.")

    hosted = hasattr(db, "user_id")
    # Hosted task submission takes the same lock. Keep it through the idle
    # check and commit so deletion cannot erase newly accepted work.
    conv = (
        db.get(Conversation, conv_id, populate_existing=True, with_for_update=True)
        if hosted else ConversationRepo(db).get(conv_id)
    )
    if conv is None:
        raise McpToolError("Listing not found.")

    from anteroom.services import bulk_delete

    review = bulk_delete.review_row(db, conv_id, hosted=hosted)
    if review.get("skip_reason"):
        raise McpToolError(_draft_delete_refusal(db, conv, review["skip_reason"]))
    if conv.status == "active":
        from anteroom.services import item_status

        derived = item_status.status_for(db, conv_id, parse_notes(conv.notes))
        if not (derived.own and derived.status == "draft"):
            raise McpToolError(_draft_delete_refusal(
                db, conv,
                "This item is marked as listed. Delist it or mark it not listed first; deleting it here would not take the listing down.",
            ))
    _assert_not_busy(db, conv_id)

    history = _draft_delete_history(db, conv_id)
    if hosted:
        from anteroom.services import hosted_listing_delete

        deleted_photos = db.scalar(select(func.count()).select_from(Photo).where(Photo.conversation_id == conv_id))
        storage_keys, _deleted_jobs = hosted_listing_delete.remove_draft(db, conv_id)
        db.commit()
        for key in storage_keys:
            _best_effort_delete_photo_files(
                db, key, None, bearer_token=bearer_token, deferred_deletes=deferred_deletes,
            )
    else:
        from anteroom.services.listing_delete import ListingBusy, delete_listing

        try:
            _, deleted_photos = delete_listing(db, conv_id)
        except (ListingBusy, LookupError) as exc:
            raise McpToolError(str(exc)) from exc

    return {
        "ok": True,
        "conversation_id": conv_id,
        "deleted": True,
        "deleted_photos": deleted_photos,
        "delisted_from_marketplaces": False,
        "cleared_history": history,
    }


_DRAFT_DELETE_NEXT_STEP = {
    "running_job": "Wait for the listing job to finish before deleting.",
    "active_task": "Wait for the draft task to finish, or stop it first.",
    "sales": "Recorded sales are kept; use the Anteroom app to review the sale.",
    "unsettled_marketplace_record": "Check the last marketplace action in Anteroom before deleting.",
    "live_listing": "Delist it or mark it not listed in Anteroom before deleting.",
    "blocked": "Open the item in Anteroom to resolve the blocker.",
}


def _draft_delete_history(db: Session, conv_id: str) -> dict[str, int]:
    """Inactive jobs and unlisted marketplace records this draft carries."""
    jobs = db.scalar(
        select(func.count()).select_from(Job).where(
            Job.conversation_id == conv_id, Job.status.notin_(ACTIVE_JOB_STATUSES),
        )
    ) or 0
    records = db.scalar(
        select(func.count()).select_from(MarketplaceListing).where(
            MarketplaceListing.conversation_id == conv_id,
            MarketplaceListing.state.notin_((*LIVE_STATES, *UNSETTLED_STATES)),
        )
    ) or 0
    return {"inactive_jobs": int(jobs), "unlisted_marketplace_records": int(records)}


def _draft_delete_refusal(db: Session, conv: Conversation, skip_reason: str) -> str:
    """Name the blocker category, why it blocks, and what still does not."""
    from anteroom.models.marketplace_sale import PAID_STATUSES
    from anteroom.services.bulk_marketplace import NAMES
    from anteroom.services.marketplace_delist import reported_sales

    reasons: list[dict[str, str]] = []
    if db.scalar(select(Job.id).where(
        Job.conversation_id == conv.id, Job.status.in_(ACTIVE_JOB_STATUSES),
    ).limit(1)):
        reasons.append({"code": "running_job", "message": "A listing job is running on this item."})
    if db.scalar(select(BackgroundTask.id).where(
        BackgroundTask.conversation_id == conv.id, BackgroundTask.status.in_(ACTIVE_TASK_STATUSES),
    ).limit(1)):
        reasons.append({"code": "active_task", "message": "A draft task is running on this item."})
    notes = parse_notes(conv.notes)
    has_paid_sales = bool(db.scalar(select(MarketplaceSale.id).where(
        MarketplaceSale.conversation_id == conv.id,
        MarketplaceSale.order_status.in_(PAID_STATUSES),
    ).limit(1)))
    if conv.status == "sold" or has_paid_sales or reported_sales(notes):
        reasons.append({"code": "sales", "message": "This item has recorded sales and cannot be deleted so your sales records stay intact."})
    records = MarketplaceListingRepo(db).for_conversation(conv.id)
    if "Still listed on" in skip_reason or "marked as listed" in skip_reason:
        reasons.append({"code": "live_listing", "message": skip_reason})
    else:
        still_live = [NAMES.get(name, name) for name, record in records.items() if record.get("state") in LIVE_STATES]
        if still_live:
            reasons.append({
                "code": "live_listing",
                "message": f"Still listed on {', '.join(still_live)}. Delist it or mark it not listed first; "
                           "deleting it here would not take the listing down.",
            })
    unsettled = [NAMES.get(name, name) for name, record in records.items() if record.get("state") in UNSETTLED_STATES]
    if skip_reason.startswith("Check the last "):
        reasons.append({"code": "unsettled_marketplace_record", "message": skip_reason})
    elif unsettled:
        reasons.append({
            "code": "unsettled_marketplace_record",
            "message": f"An unconfirmed marketplace action exists on {', '.join(unsettled)}. Check it first.",
        })
    if not reasons:
        reasons.append({"code": "blocked", "message": skip_reason})
    lines = ["Refused: this item cannot be deleted via MCP right now. Blockers:"]
    for reason in reasons:
        lines.append(
            f"- {reason['code']}: {reason['message']} "
            f"{_DRAFT_DELETE_NEXT_STEP[reason['code']]}"
        )
    history = _draft_delete_history(db, conv.id)
    parts = []
    if history["inactive_jobs"]:
        parts.append(f"{history['inactive_jobs']} inactive job(s)")
    if history["unlisted_marketplace_records"]:
        parts.append(f"{history['unlisted_marketplace_records']} unlisted marketplace record(s)")
    if parts:
        lines.append(
            f"Non-blocking history: {', '.join(parts)} do not prevent deletion. "
            "Historical or failed jobs do not count as running work."
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _assert_not_busy(db: Session, conv_id: str) -> None:
    if db.scalar(
        select(Job.id).where(Job.conversation_id == conv_id, Job.status.in_(ACTIVE_JOB_STATUSES)).limit(1)
    ):
        raise McpToolError("Wait for the active listing job to finish before editing.")
    if db.scalar(
        select(BackgroundTask.id)
        .where(BackgroundTask.conversation_id == conv_id, BackgroundTask.status.in_(ACTIVE_TASK_STATUSES))
        .limit(1)
    ):
        raise McpToolError("Wait for the active background task to finish before editing.")


def delete_hosted_storage_keys(
    keys: list[str],
    *,
    bearer_token: str | None,
    deadline_seconds: float = 15.0,
    server_key: bool = False,
) -> None:
    """Best-effort delete of hosted Storage objects outside any DB session, bounded by a deadline.

    ``server_key`` is for callers whose token Storage refuses: a connected app's
    (Claude, ChatGPT, Gemini) token never reaches Storage directly.
    """
    import time

    from anteroom.services import hosted_photos, hosted_storage

    if not keys:
        return
    deadline = time.monotonic() + deadline_seconds
    for key in dict.fromkeys(k for k in keys if k):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            if server_key or (bearer_token and bearer_token.startswith("arm_")):
                hosted_storage.photo_call("DELETE", key, timeout=min(remaining, 30.0))
            elif bearer_token:
                hosted_photos.storage_call("DELETE", key, bearer_token, timeout=min(remaining, 20.0))
        except Exception:
            continue


def _best_effort_delete_photo_files(
    db: Session,
    stored_key: str | None,
    source_key: str | None,
    *,
    bearer_token: str | None,
    deferred_deletes: list[str] | None = None,
) -> None:
    keys = [k for k in (stored_key, source_key) if k]
    if not keys:
        return
    if hasattr(db, "user_id"):
        if deferred_deletes is not None:
            deferred_deletes.extend(keys)
            return
        delete_hosted_storage_keys(keys, bearer_token=bearer_token)
        return
    from anteroom.services.photo_store import photo_store

    store = photo_store()
    for key in keys:
        try:
            store.delete(key)
        except Exception:
            continue


def _require_str(args: dict[str, Any], key: str, *, max_len: int = 500) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise McpToolError(f"{key} is required.")
    cleaned = val.strip()
    if len(cleaned) > max_len:
        raise McpToolError(f"{key} must be at most {max_len} characters.")
    return cleaned


def _bounded_int(val: Any, *, default: int, minimum: int, maximum: int) -> int:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int):
        raise McpToolError("Expected an integer.")
    return max(minimum, min(maximum, val))


def _parse_optional_date(val: Any, name: str) -> date | None:
    if val is None or val == "":
        return None
    if not isinstance(val, str):
        raise McpToolError(f"{name} must be an ISO date string (YYYY-MM-DD).")
    try:
        return date.fromisoformat(val.strip())
    except ValueError as exc:
        raise McpToolError(f"{name} must be an ISO date string (YYYY-MM-DD).") from exc


def _dedupe_labels(values: list[Any]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        label = str(raw or "").strip()
        if not label:
            continue
        folded = label.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        out.append(label)
    return out
