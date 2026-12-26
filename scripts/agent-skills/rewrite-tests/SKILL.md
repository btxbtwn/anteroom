---
name: rewrite-tests
description: Behavior-preserving test rewrite workflow for Anteroom — use to speed up slow or flaky Python/frontend test areas, eliminate test-hygiene debt (real sleeps, wall-clock dependence, waitFor polling, test IDs), and verify outcomes with test-diagnose.py and mutation_audit.py.
---

# Rewrite Tests (`rewrite-tests`)

**Core principle:** Judge tests by measurable outcomes — **behavioral coverage (mutation score), isolation, determinism, and speed** — enforced by the testing harness rather than prose guidance.

## 1. Pick a target area and capture the baseline

Find high-debt files:

```bash
cd anteroom
.venv/bin/python scripts/check-test-hygiene.py --top 15
```

Baseline the target file(s) with the diagnostic runner (add `--target <python-module>` for backend modules so mutation kill rate is measured alongside speed and hygiene):

```bash
cd anteroom
.venv/bin/python scripts/test-diagnose.py <test-file> --check-determinism \
  --target <optional-python-module> --max-mutants 20
```

Record:
- Total wall time and slow test count (`>= 250ms`)
- Hygiene findings (`py-real-sleep`, `py-async-sleep`, `py-wall-clock`, `py-tautology-test`, `ts-real-timer`, `ts-wall-clock`, `ts-wait-for`, `ts-test-id`)
- Determinism across shifted timezones (`UTC`, `Pacific/Kiritimati`, `America/New_York`)
- Baseline mutation kill rate (when `--target` is applicable)

## 2. Inventory every observable behavior

Before deleting or rewriting any test, list every distinct observable behavior the current test file covers:
- Edge cases, error paths, and regression invariants (especially safety/publishing/delisting gates).
- Drop only true duplicates, tautologies (`assert True`), or internal-implementation assertions that do not protect user-visible behavior.

## 3. Rewrite against the testing harness

Rewrite the tests to cover every inventoried behavior while hitting **0 hygiene findings** in `check-test-hygiene.py`:

- **Shift down the pyramid where possible:** Prefer pure unit tests (no DB/network/DOM) for decision logic, component tests for UI state, and reserve full integration/E2E tests for real wiring boundaries.
- **No real sleeps or timers:** Replace `time.sleep()` / non-zero `asyncio.sleep()` with `threading.Event`, `asyncio.Event`, `await asyncio.sleep(0)`, or injected fake clocks. In Vitest, use `vi.useFakeTimers()` + `vi.advanceTimersByTime(...)`.
- **No unpinned wall clock:** Pass fixed UTC `datetime(...)` objects in Python, or `vi.useFakeTimers(); vi.setSystemTime(...)` / explicit timestamps in TypeScript.
- **No `waitFor` polling or `data-testid`:** Flush microtasks/fake timers deterministically and query by accessible role, label, or text (`getByRole`, `getByLabelText`, `getByText`). If an element lacks an accessible name, add one to the component instead of reaching for `data-testid`.

## 4. Verify outcomes and shrink the baseline

Re-run the diagnostic runner with the exact same arguments as Step 1:

```bash
cd anteroom
.venv/bin/python scripts/test-diagnose.py <test-file> --check-determinism \
  --target <optional-python-module> --max-mutants 20
```

Confirm:
1. **0 hygiene findings** on the rewritten file(s).
2. **Faster wall time** and fewer/zero slow tests.
3. **All timezone determinism checks pass.**
4. **Mutation kill rate held or improved** (when `--target` applies).

Shrink the committed baseline so the debt never returns:

```bash
cd anteroom
.venv/bin/python scripts/check-test-hygiene.py --write-baseline
.venv/bin/python scripts/check-test-hygiene.py
```

Include the before/after metrics (wall time, hygiene count, determinism, mutation score) in the PR description.
