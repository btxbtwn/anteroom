# Repository Guidelines

- **Publishing invariant:** Never publish, update live listings, or delist automatically by default. Ad-hoc actions must name explicit marketplaces and require `confirm: true`. Keep all opt-in automation settings (`autodelist`, `auto_adjust_quantity`, `auto_relist`, MCP `marketplaces` permission, `PLAN_LIMITS_ENFORCED`) OFF/`none` by default.
- **Release & safety:** Merging to `main` deploys hosted Fly.io + Alembic migrations + Mac release. Never point tests or scripts at real seller data (`anteroom/data/` or `~/Library/Application Support/Anteroom`). PRs need a `Closes #<n>` link; apply `hold-merge` only to deploy-sensitive PRs (see `docs/ci.md`), PRs waiting on a dependency, or approval holds.
- **Verification:** Run `./check.sh` (`./check.sh --fast` while iterating) for CI checks. Use `./sandbox.sh` for offline UI/API testing.
- **API & UI:** Shared web/iPhone schemas live in `anteroom/server/anteroom/routes/api_contract.py` (regenerate with `python anteroom/scripts/api-contract.py`). Direct marketplace tabs mirror each marketplace's native form 1:1 with no editor fallback rows.
