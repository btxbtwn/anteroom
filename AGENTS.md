# Repository Guidelines

Run `./scripts/setup-agent-tools.sh --pre-push` first in each trusted clone. Follow [CONTRIBUTING.md](CONTRIBUTING.md) for isolated tasks, verification, and independent review.

## Repository Overview

**Merging is a release.** Merging to `main` runs **Version**, the macOS release build, and `deploy-hosted.yml` (`alembic upgrade head` on production Postgres + Fly.io deploy). Hosted deploy skips only while an open issue carries `production-hold` ([docs/ci.md](docs/ci.md)); open one only for a failed deploy or production incident, state why, and never close one you did not open. Ready PRs targeting `main` auto-queue and merge once required `CI` passes ([docs/ci.md](docs/ci.md)); keep unfinished work as a draft PR.

**Invariant:** Automation must never publish listings by default. Generation, category resolution, and draft creation stop at a saved draft. Normal ad-hoc publishing, updating, and delisting require explicit named marketplaces and `confirm` (`native-marketplaces/{marketplace}/list|update`, `marketplace-listings/delist`, and eBay actions). No code path may publish everywhere by default, on a queue, on a retry, or as a side effect. Only four strictly scoped, seller-enabled opt-in exceptions (all **OFF / `none` by default**) are approved:

1. **Delist after a sale & Auto-Adjust Quantity** (approved 2026-11-20 / 2026-11-22): when **Delist the other marketplaces** is enabled, a detected sale delists the item on the seller's other live marketplaces without per-sale confirmation (never the sold marketplace, cancelled/refunded orders, or items with remaining stock). When **Auto-adjust quantity** is also enabled and `remaining > 0`, it decrements quantity on other live marketplaces instead of delisting (relisting a fresh quantity-1 listing on Mercari). Unconfirmed post-sale delists retry on a widening schedule (`services/sale_delist_followup.py`) for sales within two weeks, pinned strictly to the listing IDs left up when the sale was first seen (changed/relisted listings are alerted, never auto-delisted; the setting is re-read before each delist). Absent listings are recorded as absent, never as sales.
2. **Scheduled Draft Publishing** (approved 2026-11-22): when a seller marks a validated draft **Ready to list** and schedules a future date/time for named marketplace(s), the scheduler publishes to those named marketplaces at that time (`confirm` recorded at schedule time and re-checked before execution). Editing a scheduled draft unschedules it first.
3. **Unattended Auto-Relist & eBay Auto-Recreate** (approved 2026-11-22): when enabled per marketplace, the scheduler may delist and relist eligible stale listings within the seller's daily cap (max 100/day/marketplace) and filters, updating the tracked listing ID atomically so post-sale auto-delisting stays pinned. Relisting ends any open buyer offers on the old listing (approved 2026-11-24). General natural-language automations keep approval-queue mode.
4. **MCP agents the seller allowed** (approved 2026-11-24): an MCP client (`/api/mcp`, `services/mcp_marketplace_tools.py`) may save drafts, publish (now or via Scheduled Draft Publishing), update live listings, or delist only when the seller granted that token/app the **Marketplaces** permission (`none` by default; `draft` allows drafts only). Each call names explicit marketplaces (never `"all"`), carries `confirm` for publish/update/delist, runs the same service/checks as the UI, records `requested_by = mcp:<name>`, reports only marketplace-confirmed results, enforces revoked/lowered permissions immediately, and never retries or queues.

No other automatic publish or delist is allowed.

## Source of Truth

- **`skills/`** — Canonical listing rules, templates, and research loops; do not duplicate across components.
- **`ANTEROOM_SPEC.md`** & **`DESIGN.md`** — Product architecture spec and web UI design rules.
- **`anteroom/server/anteroom/routes/api_contract.py`** — Shared web/iPhone API contract; regenerate with `python anteroom/scripts/api-contract.py` and never edit generated contract files by hand.
- **[docs/mcp.md](docs/mcp.md)** — MCP tool design rules (≤ 64-tool ceiling) and hosted MCP connector usage rules.
- **[docs/market-watch.md](docs/market-watch.md)** — Marketplace API, form, policy, fee, and feature change procedures.
- **[docs/review-guidelines.md](docs/review-guidelines.md)** — Pre-PR review checklist, severity rubric, and review evals.

## Engineering Principles

- Study established patterns first; choose the simplest modular design and reuse existing dependencies.
- Do not keep backward-compatibility shims inside one deployable unit—delete obsolete paths. Across separately deployed clients (hosted API ↔ iPhone, Chrome extension, Mac, webhook relay), keep the old shape only for a stated, dated transition window with a removal note. Schema changes always go through forward-only Alembic revisions (SQLite + Postgres); test against a prior release DB copy and back up SQLite only with `VACUUM INTO`, never raw file copies.
- Finish database reads/writes and release the connection before awaiting anything outside the app (Chrome, marketplaces, AI models, streams). Async routes never take a request DB session (`get_db`, `get_seller_db`); use `database.in_worker_session` / `hosted_database.in_seller_session`, or make the route plain `def`.
- Every external await (AI provider, Chrome, Keychain, marketplace) must have a deadline (idle timeout for streams, overall timeout for single calls; AI providers use `services/provider_deadlines.py`) and clear busy state in a `finally` path.
- Make long-term architectural fixes; temporary mitigations are allowed only for production incidents, labeled as such, and followed by a root-cause fix.
- Direct marketplace tabs (eBay, Poshmark, Mercari, Depop) mirror each marketplace's native listing form 1:1 (exact fields, labels, order, sections, `width: "half"`) with no hand-kept or fallback editor rows.
- For web UI, follow `DESIGN.md` and [ui-motion-design](scripts/agent-skills/ui-motion-design/SKILL.md). Test normal and reduced motion, and include desktop + phone sandbox screenshots in the PR and reply.
- **Maintainer parity:** Never leave agent rules, workflows, skills, or helper tool setups local-only. Commit instructions in `AGENTS.md` and wire reproducible setup into `scripts/setup-agent-tools.sh`.

## Responsiveness and concurrent work

- Apply [docs/performance.md](docs/performance.md) (recorded gaps in [docs/responsiveness.md](docs/responsiveness.md)): target `<100 ms` visible input acknowledgement and `<200 ms` cached navigation; verify p50/p95 and errors under concurrent multi-seller load.
- Keep independent drafts and accounts running concurrently—no product quotas, global single-job gates, or fixed batch limits. **Exception (approved 2026-11-26):** hosted plans meter per-account monthly Smart Credits and Free-tier first-time listed items (`services/subscriptions.py`), with `PLAN_LIMITS_ENFORCED = False` by default until an approved release ships with an upgrade path (`deploy/fly/README.md`).
- Before changing hosted capacity, DB pools, workers, storage, or deployment, follow [docs/hosted-production.md](docs/hosted-production.md) (isolate web requests from background work, budget DB connections across replicas, prove cross-replica Mac/Chrome routing).

## Workflow & Verification

- **Issue & branch:** Find or file an issue with testable **Done when** criteria; work in an isolated worktree off fresh `origin/main` named `<n>-<short-slug>`. For multi-step or unattended builds, run [preflight](scripts/agent-skills/preflight/SKILL.md) then [autopilot](scripts/agent-skills/autopilot/SKILL.md). Never point tests/sandboxes at real seller data (`anteroom/data/` or `~/Library/Application Support/Anteroom`) or mutate live seller listings.
- **Diagnose → test → fix:** State root cause in one sentence, reproduce as a failing test first, fix with the smallest change, and shrink baselines (`basedpyright --writebaseline`, `scripts/check-design.py --write-baseline`, `scripts/check-test-hygiene.py --write-baseline`, `ignore_imports`) when fixing debt—never silence checks. Never mix refactors with fixes/features.
- **Test hygiene & rewrites:** New or rewritten tests must pass `anteroom/scripts/check-test-hygiene.py` with zero new violations (no real sleeps/timers, unpinned wall-clock calls, `waitFor` polling, `data-testid`, or tautologies). Use `anteroom/scripts/test-diagnose.py` to inspect runtime, hygiene, timezone determinism, and mutation kill rate, and follow [rewrite-tests](scripts/agent-skills/rewrite-tests/SKILL.md) when rewriting slow/flaky test areas.
- **Verify & Local CI mirror:** Follow [verify](scripts/agent-skills/verify/SKILL.md) (`python3 scripts/verify_change.py`, `./sandbox.sh` / `--hosted`, `./check.sh --fast` while iterating, `./check.sh` before a PR, or `--all`). After cleanup, run the working-tree comparison printed by `./check.sh` and rerun affected checks if dependencies changed. Report failures and skips.
- **Formal edge-case checks:** On pure decision/state-transition changes in publishing/delisting gates, pricing/auto-relist math, scheduling/cadence, or P&L, run a `code-proof` **Breeze** (`wp`) check before opening the PR (keep `.code-proof/` untracked; turn counterexamples into regression tests).
- **Evals & hillclimbing:** Use [docs/evals.md](docs/evals.md) and `scripts/eval_hillclimb.py` for generation, skill, or model changes (keep `.hillclimb/` untracked; keep changes only when held-out test improves beyond noise without regressing guardrails).
- **Changelog & versions:** Never bump `anteroom/VERSION` or edit `CHANGELOG.md` in a PR. Any PR touching `anteroom/` must add `changelog.d/<branch-slug>.md` with seller-facing `- ` bullets (`anteroom/scripts/check-changelog.py --base origin/main`).
- **Marketplace forms & native checks:** Form-builder changes run `anteroom-extension/tools/form-sweep/<marketplace>/sweep.js` + `compare.js` and keep `test_marketplace_value_matrix.py` / `marketplace-value-matrix.test.js` green. iPhone checks follow [docs/xcode-cloud.md](docs/xcode-cloud.md). Deploy `webhook-relay/` only when asked.
- **Pre-PR review:** Follow [checker](scripts/agent-skills/checker/SKILL.md) (one fresh read-only review pass using [docs/review-guidelines.md](docs/review-guidelines.md); optional plan check on non-trivial changes), fix verified **Critical**/**Major** findings once, re-run `./check.sh`, and open the PR.
- **PRs & merge lane:** Link issues via `Closes #<n>` (`gh pr view <n> --json closingIssuesReferences`) and stay until `gh pr checks` pass. Follow [docs/ci.md](docs/ci.md) for auto-queuing, disarming (`gh pr merge <n> --disable-auto` + `Disarmed` comment before pushing to a queued PR), Alembic serialization, and keeping one first-parent commit per PR. When ~10 PRs are open, finish and merge existing PRs before opening new ones.

## Security & Product Invariants

- Never commit API keys, OAuth credentials, listing photos, generated diagnostics, or private exports.
- API keys and sign-in tokens never enter the database in plain text, logs, frontend responses, or extension messages (macOS Keychain on Mac; Supabase Vault on hosted, never returned to clients).
- On Mac, bind only to `127.0.0.1` (optional private Tailscale Serve only; never Funnel or `0.0.0.0`). Hosted Fly.io API requires a Supabase session (or scoped MCP token on `/api/mcp`) on every route except the explicitly tested public/self-authenticated endpoints in `anteroom/server/anteroom/hosted.py` (keep unsubscribe tokens out of logs). `/internal/` routes authenticate with `ANTEROOM_PROCESS_TOKEN` and must never be reachable from the public edge.
- Direct List, Update, and Save draft may run side by side (one per marketplace) but never alongside a delist.
- Do not introduce Redis, MongoDB, Celery, or provider substitutions unless explicitly requested.
- Approved cloud services ([docs/cloud-architecture.md](docs/cloud-architecture.md)): **Supabase** (accounts, Postgres with per-seller RLS keyed to `user_id`, photo storage, Realtime, Vault), **Fly.io** (hosted API Dockerfile only), **Resend** (opted-in email alerts), and **`webhook-relay/` on Cloudflare Workers** (outbound only, no listing actions or secret storage).
- **Using the Anteroom MCP connector:** Always use the hosted connector (`https://myanteroom.com/api/mcp`) and follow the connection, token, and permission rules in [docs/mcp.md](docs/mcp.md).
