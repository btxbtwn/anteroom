---
name: verify
description: End-to-end verification skill for Anteroom changes — use before opening or marking a PR ready to plan diff-specific checks, boot an isolated sandbox, capture desktop + phone UI/console/network evidence, run formal edge-case checks, execute ./check.sh, and promote recurring failures into permanent harness guards.
---

# Verify Before PR (`verify`)

**Core rule: "Done" means recorded evidence that no agent can talk its way around.**
Never ask the user to manually test a change you can verify in an isolated sandbox.
Never point verification scripts at real seller data (`anteroom/data/`,
`~/Library/Application Support/Anteroom`, or live ports `4318`/`5173`).

## 1. Plan checks from the actual diff

Run the diff-aware planner from the repository root first:

```bash
python3 scripts/verify_change.py
```

Use `--json` for structured output or `--markdown` to generate the PR
`Verification Evidence` checklist. Every step it selects is mandatory before
marking the PR ready.

## 2. Run runtime & visual verification (when Web UI or hosted flows changed)

1. Boot the isolated sandbox indicated by the planner (`./sandbox.sh` for local,
   serving `http://127.0.0.1:5174`; `./sandbox.sh --hosted` for hosted
   auth/storage/Fly changes, serving `http://127.0.0.1:5175/cloud.html`). Wait
   until the sandbox UI responds on that URL.
2. Capture desktop (`1440x900`) + phone (`390x844`) screenshots and machine-readable
   console/pageerror/HTTP `>= 400` checks for the touched flows using the URL
   printed by the planner:

```bash
node anteroom/scripts/capture-evidence.mjs \
  --url <url-from-planner> \
  --flows <flows-from-planner> \
  --out /tmp/anteroom-evidence
```

3. Inspect the generated screenshots and `evidence.json`:
   - `totalErrors` must be `0` (zero `navigationError`, `consoleErrors`,
     `pageErrors`, or `failedRequests`).
   - Confirm layout, typography, spacing, and reduced-motion behavior match
     `DESIGN.md` on both desktop and phone.
4. Tear down the sandbox process cleanly before finishing.

## 3. Run high-stakes & component-specific verification

- **Pure decision / state-transition logic** (publishing/delisting gates,
  pricing/auto-relist math, scheduling/cadence, P&L): run a `code-proof` Breeze
  (`wp`) check and convert any confirmed counterexample into a unit test.
- **Shared API contract (`api_contract.py` / `contracts/`)**: run
  `python anteroom/scripts/api-contract.py --check`.
- **Alembic migrations / `models/`**: verify single-head history and run
  `server/tests/test_schema_migrations.py`.
- **Extension marketplace forms**: run form-sweep / matrix tests
  (`test_marketplace_value_matrix.py`, `marketplace-value-matrix.test.js`).
- **iPhone app (`anteroom-ios/`)**: run `./anteroom-ios/tools/test-models.sh`
  and `./anteroom-ios/test-sandbox.sh` on macOS.
- **Performance-sensitive changes**: record p50/p95 with
  `node anteroom/scripts/benchmark-web.mjs` or
  `anteroom/.venv/bin/python anteroom/scripts/benchmark-hotpaths.py`.

## 4. Loop on `./check.sh` until green

- Use `./check.sh --fast` while iterating, then run full `./check.sh` before
  opening the PR.
- If any check fails, fix the root cause and re-run—never guess-push or add
  lint/type suppressions to silence a failure.
- Report any skipped checks honestly with their exact reason.

## 5. Run clean-context review & attach evidence

1. Run **one** fresh read-only pre-PR review pass (`AGENTS.md` Review guidelines /
   `checker` skill) and fix verified **Critical** or **Major** findings once, then
   re-run `./check.sh`.
2. Include a compact **Verification Evidence** block in the PR description (from
   `python3 scripts/verify_change.py --markdown`) plus desktop + phone screenshots
   for any UI change.

## 6. Verify the final working tree

Finish cleanup before the last verification run. After review and cleanup,
run the exact `python3 scripts/verify_change.py --verified-tree …` command
printed by the successful `./check.sh` run. Use its original ID. If it fails,
inspect the diff and rerun verification on the files you will hand back.
The ID covers tracked and nonignored untracked files, including file contents,
executable bits and symlink targets. It excludes ignored environments such as
`.venv` and `node_modules`. If cleanup touched dependencies, rerun the affected
checks in a fresh process even when the ID matches. Record the final results.

## 7. Failure → Harness promotion

Whenever verification catches a subtle bug, or `python3 .github/scripts/outcome_tracker.py --days 14`
surfaces a revert, fix-forward, or broken `main` CI hotspot:

1. Do **not** leave the lesson as a one-off chat reply or vague prose.
2. Promote it into the smallest mechanical guard that prevents recurrence:
   - a regression test (`pytest`, Vitest, Playwright, or `test_repo_invariants.py`),
   - a new flow or assertion in `anteroom/scripts/capture-evidence.mjs`, or
   - a new diff-trigger rule in `scripts/verify_change.py`.
