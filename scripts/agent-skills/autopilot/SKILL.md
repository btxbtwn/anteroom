---
name: autopilot
description: Execute an autonomous build from a signed-off Preflight Brief, check the living mistake checklist before coding, hard-stop on unanticipated one-way doors, and run a reflexive post-flight review to prevent repeat mistakes.
---

# Autopilot

Run end-to-end autonomous implementation once `preflight` has cleared all
one-way doors, hard-to-reverse technical decisions, meat-proxy prerequisites,
and design iteration.

## Phase 1: Pre-flight check (before editing)

1. **Verify the Preflight Brief:** Locate the signed-off brief (linked GitHub
   issue body, approved plan, or explicit user sign-off). If any of the four
   `preflight` buckets is still open, stop and run `preflight` first.
2. **Read the Mistake Checklist:** Open
   `scripts/agent-skills/autopilot/references/checklist.md` and note every item
   that applies to the files and subsystems you are about to touch.

## Phase 2: Autonomous build and ship

Follow `AGENTS.md` and `CONTRIBUTING.md` without pausing for routine decisions:

1. Work in a clean worktree off `origin/main` on a `<issue>-<slug>` branch.
2. Reproduce or specify behavior with failing tests first.
3. Implement the simplest modular solution that satisfies the **Done when**
   criteria and respects every relevant item from `references/checklist.md`.
4. Verify locally with `./check.sh` (plus `code-proof` Breeze on high-stakes
   decision/state-transition logic). Add `changelog.d/<slug>.md` whenever
   touching `anteroom/`.
5. Run **one** fresh read-only pre-PR review pass, fix any verified Critical or
   Major findings, and re-run `./check.sh`.
6. Open a PR starting with `Closes #<n>`, stay until checks pass, and let
   `queue-ready-prs.py` / `CI` complete the merge lane.

## Phase 3: Hard-stop boundary (never guess)

Stop autonomous shipping and hand back if execution uncovers an
**unanticipated**:

- one-way door or product-direction change not covered by the Preflight Brief;
- destructive live-data migration or publishing/delisting invariant tension;
- missing meat-proxy prerequisite (credential, sign-in, external dashboard, or
  paid resource).

When hard-stopping, push work in progress as a **Draft PR** (so it cannot
auto-queue) and state the exact decision or prerequisite needed to resume.

## Phase 4: Reflexive post-flight review

At the end of a cycle — or whenever a pre-PR review, CI failure, revert, or
fix-forward catches a real mistake:

1. Review what tripped up the cycle (review findings, failed checks, or recent
   hotspots via `python3 .github/scripts/outcome_tracker.py --days 14`).
2. Turn each verified, recurring mistake into one of two durable upgrades:
   - **Mechanical check (preferred):** Add a pytest/Vitest/CI invariant so the
     mistake cannot recur.
   - **Checklist item:** If it requires judgment, add one short, concrete bullet
     to `scripts/agent-skills/autopilot/references/checklist.md` naming the
     failure mode and how to check for it.
3. **Prune bloat:** Delete any bullet in `references/checklist.md` that is now
   enforced automatically by a test or CI check.
