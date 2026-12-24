# Autopilot Mistake Checklist

Read the relevant sections **before** coding in `autopilot` and review against
them before opening a PR.

> **Maintenance rule:** Keep this list short and high-signal. Only add verified
> mistakes from real cycles, reviews, or `outcome_tracker.py` regressions.
> Whenever a bullet can be enforced mechanically (a pytest/Vitest/CI check),
> promote it into a test and delete the prose bullet here.

## Migrations and Database

- [ ] New Alembic revisions work on **both** SQLite and Postgres and chain cleanly off `main`'s single head (`down_revision`).
- [ ] Destructive schema or data changes (`drop_table`, `drop_column`, bulk `DELETE`/`TRUNCATE`) were explicitly cleared in `preflight`.
- [ ] Every new or changed hosted table has per-seller Row-Level Security (`user_id`) and tested isolation.
- [ ] Database sessions are never held open across external awaits (`async def` routes never inject `get_db`/`get_seller_db`; use `in_worker_session` / `in_seller_session` or plain `def`).

## Async, External Calls, and Reliability

- [ ] Every external await (AI provider, Chrome Bridge, Keychain, marketplace HTTP/relay) has an explicit deadline/timeout and clears busy state in a `finally` block.
- [ ] Retry or followup loops stay pinned to the exact target ID and re-read seller opt-in settings before acting.

## Publishing, Delisting, and Security Invariants

- [ ] No code path publishes, updates, or delists live listings by default, on a retry, or as a side effect — explicit named marketplaces and `confirm` are preserved outside the four opt-in exceptions in `AGENTS.md`.
- [ ] Secrets, OAuth tokens, and sign-in cookies never enter the database in plain text, logs, frontend responses, or extension messages.
- [ ] New hosted endpoints require auth (Supabase session or scoped MCP token) unless explicitly listed in the public allowlist in `AGENTS.md`.

## Contracts, UI, and Boundary Logic

- [ ] Shared web/iPhone contract changes were regenerated with `python anteroom/scripts/api-contract.py` (no hand edits to generated files).
- [ ] Decision logic (pricing/rounding/floors, path prefix/substring checks, lock-merge state preservation) has boundary tests covering unchanged, modified, and removed keys.
- [ ] UI changes verify both normal and reduced motion and include desktop + phone sandbox verification when applicable.

## CI, Packaging, and Merge Lane

- [ ] Any PR touching `anteroom/` includes a `changelog.d/<slug>.md` note and never bumps `anteroom/VERSION` or edits `CHANGELOG.md`.
- [ ] Changes to `deploy/fly/fly.toml`, `Dockerfile`, or dependencies pass hosted image validation and respect Fly shared-CPU memory limits.
- [ ] PR description starts with `Closes #<n>` and has been verified with `./check.sh` and one fresh read-only pre-PR review pass.
