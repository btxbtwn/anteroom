# Anteroom MCP Tool Design Guidelines

Anteroom exposes a Streamable HTTP MCP server at `/api/mcp` (`anteroom/server/anteroom/services/mcp_http.py` and `mcp_*_tools.py`). Follow these rules whenever adding or changing MCP tools.

## Hard Ceiling: ≤ 64 Tools

**Total registered MCP tools (`len(mcp_http.tool_definitions())`) must stay at or below 64** (enforced by `test_mcp_tool_count_stays_within_client_cap` in `anteroom/server/tests/test_mcp_http.py`).

Why:
- Major MCP clients enforce hard per-server or session tool caps (e.g., Antigravity caps at 64 tools per server and drops overflow tools; Cursor warns/caps at 40).
- Every tool schema costs ~300–600 prompt tokens on every turn. Keeping the tool list compact preserves context budget and prevents tool-selection degradation.

If adding a capability would push the count near or above 64, **consolidate related operations first** instead of raising the limit.

## Tool Design Principles

1. **Consolidate mutations by resource/workflow, not 1:1 CRUD endpoints.**
   - Avoid the "tool zoo" anti-pattern (`create_X`, `update_X`, `delete_X` as three separate top-level tools).
   - Prefer a single resource tool with an explicit `operation` / `action` / `decision` enum:
     - `manage_expense(operation="create"|"update"|"delete")`
     - `manage_attention_items(action="dismiss"|"resolve"|"restore"|"mark_not_duplicate")`
     - `manage_label(action="rename"|"delete")`
     - `review_import_match(decision="confirm"|"reject")`
     - `read_listing_details(kind="size_tag"|"measurements")`
     - `manage_promotion_automation(operation=...)`
2. **Keep read-only tools separate from mutations.**
   - Read-only tools carry `readOnlyHint: true` so MCP clients can auto-approve them safely without prompting.
   - Do not fold a read query into a destructive/mutating tool.
3. **Keep marketplace safety boundaries distinct.**
   - `save_marketplace_draft` (`marketplaces: draft`) and `publish_listing`, `send_unsent_edits`, `delist_listing` (`marketplaces: publish`) remain separate tools with explicit named marketplaces (never `"all"`) and `confirm=true` on publish/update/delist.
4. **Enforce least-privilege permissions and optimistic concurrency.**
   - Every tool must declare an entry in `TOOL_PERMISSIONS` (`listings`, `analytics`, `attention`, `marketplaces`, or `ANY_AREA`).
   - New write capabilities must not silently escalate existing read-only tokens.
   - Mutations on versioned records (listings, expenses) require `expected_revision` / `expected_revision_id`, and permanent deletes require `confirm=true`.
5. **Keep schemas and payloads bounded.**
   - Always paginate list endpoints (`limit`/`offset`) and cap maximum ranges.
   - Never return buyer PII (names, addresses, emails, messages) or secrets/tokens.
   - Keep descriptions concise (≤ 400 characters, enforced by `test_mcp_http.py`): what the tool does, required params per action, and which neighboring tool to use instead.
