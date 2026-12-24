# Anteroom MCP Tool Design Guidelines

Anteroom exposes a Streamable HTTP MCP server at `/api/mcp` (`anteroom/server/anteroom/services/mcp_http.py` and `mcp_*_tools.py`). Follow these rules whenever adding or changing MCP tools.

## Connected Apps and OAuth Consent

Hosted apps that connect by signing in (Claude, ChatGPT, Gemini) receive a
Supabase OAuth JWT carrying a `client_id` claim; the hosted API accepts those
tokens on `/api/mcp` only (`anteroom/server/anteroom/hosted.py`). Access is
fail-closed:

- A `client_id` with no explicit consent approval row in
  `mcp_oauth_connections` is refused with `403` on every `/api/mcp` request.
  Anteroom never auto-provisions a connection or default read access.
- The consent page (`anteroom/src/cloud/AppConsentPage.tsx`) records the
  seller's chosen permissions through
  `PUT /api/settings/mcp-connections/{client_id}` before Supabase authorizes
  the app, so a legitimate first connection has its approval row before the
  token is issued. Settings → Agents records the same explicit approval and
  can change or turn access off.
- Existing connections with a recorded `mcp_oauth_connections` row are
  unaffected; a disconnected app (`revoked_at` set) is refused until the
  seller approves it again.
- **RFC 8707 resource indicators:** Supabase currently issues access tokens
  with `aud: "authenticated"`, not an audience bound to Anteroom. Once its
  OAuth server supports RFC 8707 resource indicators, validate the token's
  audience/resource against `https://myanteroom.com/api/mcp` (the configured
  public origin) in addition to the `client_id` approval-row check. Keep the
  existing `oauth_client_id` restriction in `hosted.py` so such tokens can
  only reach `/api/mcp` and never Settings, publishing or delisting.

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

## Using the Anteroom MCP Connector (Agents)

- **"The Anteroom MCP" means the hosted connector (`https://myanteroom.com/api/mcp`)**, never the Mac loopback MCP (`http://127.0.0.1:4318/api/mcp`), stdio `anteroom mcp serve`, or direct production DB access unless the seller asks for them by name.
- Reuse an existing connection before asking for a new one (connected MCP servers → client MCP config URL `https://myanteroom.com/api/mcp` → `ANTEROOM_MCP_TOKEN`). Only if none works, ask the seller to connect via **Settings → Agents** through a private secret prompt, never in chat.
- Tokens never leave where they are stored (never print, log, copy into files, commit, or put in issues/PRs/messages).
- Respect seller permissions: read tools are always safe; marketplace tools work only as granted (exception 4 in `AGENTS.md`); never ask to widen permissions for unrequested tasks.
- File an issue (after searching open `mcp` issues) for every connector bug, timeout, truncation, misleading description, or confusing setup step, including tool name, sanitized args, and response.
