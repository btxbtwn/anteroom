# CI and merging

The required `CI` check aggregates the jobs in `.github/workflows/ci.yml`.
All selected jobs must succeed. Jobs for unchanged inputs may skip; a failed
selector, failed job or cancelled job prevents `CI` from passing.

`hosted-image-validation.yml` separately builds the exact PR head's hosted
Dockerfile on a GitHub-hosted AMD64 runner. It checks native dependencies,
nonroot execution, packaged assets and actual server startup against a private
throwaway Postgres database. It uses synthetic public configuration, a read-only
token and no production environment, host mounts, published ports, image push
or deployment. Build/runtime logs and source/image identifiers are retained as
the `hosted-image-validation` artifact. Its check is reviewed alongside `CI`;
it is not included in the existing aggregate or production deploy triggers.

## Quick and full stages

A pull request runs CI in two stages. Until it is queued to merge, each push
runs the **quick stage**: changelog, repo checks, frontend, code health,
extension, relay and dependency audit, for the components the change touches.
The backend suites (SQLite and Postgres) and the browser suites wait. They take
most of CI's time, and agents run them with `./check.sh` before pushing. The
quick stage's gate reports as **Quick checks**, never as the required `CI`
check, so a PR cannot merge from it.

Queuing the PR (`gh pr merge <n> --auto --merge`, the `auto_merge_enabled`
event) runs the **full stage**: every selected suite, with the gate reported as
`CI`. A push to a PR that is still queued runs the full stage too. GitHub
merges the PR when that `CI` check passes. If it fails, disable auto-merge, fix
the PR and queue it again. Pushes to `main`, manual runs and Descendant
verification always run the full stage.

Optional **GitHub Merge Queue** support exists behind the repository variable
`MERGE_QUEUE_ENABLED=true`, but it is **unavailable on `btxbtwn/anteroom`**
today and `MERGE_QUEUE_ENABLED` **must stay unset**:

- GitHub's native merge queue requires an **organization-owned** repository
  ([GitHub docs](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue#who-can-use-this-feature));
  `btxbtwn/anteroom` is a public user-owned repository (`owner.type=User`), so
  active ruleset `26315517` on `main` requires the Actions `CI` check and has no
  `merge_queue` rule.
- **Never set `MERGE_QUEUE_ENABLED=true` unless a `merge_queue` rule is active
  on `main` first.** With `MERGE_QUEUE_ENABLED=true`, quick-stage `pull_request`
  runs report the required `CI` check so ready PRs can enter a merge queue; without
  a `merge_queue` rule blocking direct merges, setting the variable alone would
  let quick runs satisfy the required `CI` gate for a direct merge without full CI.
- On an eligible organization-owned repository with a `merge_queue` rule active
  on `main` and `MERGE_QUEUE_ENABLED=true`:
  - each `pull_request` push runs only the quick stage and reports `CI` to admit
    ready PRs into the merge queue;
  - GitHub triggers a separate `merge_group` full-stage CI build for each queued
    entry (GitHub's merge-limit settings do **not** combine multiple PRs into a
    single `merge_group` CI build; they only control how many green entries merge
    together once their individual `merge_group` builds pass);
  - `queue-ready-prs.py` enqueues ready PRs directly into the merge
    queue via `enqueuePullRequest` (pinned to `expectedHeadOid`), skips PRs
    already in `mergeQueueEntry` or evicted on the current head SHA
    (`beforeCommit.oid`), and keeps deploy-sensitive PRs (Alembic migrations,
    `deploy/fly/`, or release workflows/scripts) isolated
    from ordinary entries so they roll out solo.

Independent PRs can run useful checks concurrently. A manual CI run against
one held branch provides evidence for its exact head without enabling merge
or deployment. Use the protected PR run as the merge gate. CI cancels
superseded runs of the same PR only. Push CI on `main` runs to completion
for each commit.

Merging and releasing to production are separate steps. `Deploy hosted` ships
the newest commit on `main` that passed CI, and its first step
(`.github/scripts/deploy-gate.py`) skips the run while an open issue carries
the `production-hold` label: nothing is built, migrated or rolled out, and the
run's summary names the issue. To hold production, open an issue with that
label and say why. The coordinator keeps the next PR held until there is a
verified rollout. Closing the issue lifts the deploy hold. For a release
already waiting on `main`, the release owner follows the hosted runbook to
resume it. If the hold cannot be read, the run fails instead of deploying.

The hold covers the hosted deploy only. The Chrome Web Store upload, the
Version workflow and the macOS release build still start on merge. The
`production` environment keeps its secrets and its `main`-only branch rule and
has no required reviewer: an approval step was tried on 2026-11-29 with a
scheduled approver on the owner's Mac and removed, because it stalled whenever
that Mac or its permission prompts did.

A deploy that Fly would refuse should fail on the pull request, not at
rollout: `test_fly_gives_a_shared_cpu_machine_at_most_2048_mb_per_cpu` checks
`deploy/fly/fly.toml` against the limit that failed three rollouts in #2396.
`fly config validate` does not check Machine sizes.

The **Queue ready pull requests** workflow (`.github/workflows/queue-ready-prs.yml`,
`.github/scripts/queue-ready-prs.py`) queues open PRs automatically with no
merge holds so green PRs merge without manual intervention. It runs when a pull
request's CI or Linked issue check passes and every 15 minutes, always from
`main`. A run on `main`, a failed run and a cancelled run cannot make a PR
ready, so they start no pass. It queues a PR (`gh pr merge <n> --auto --merge`,
pinned to the head it read) when all of these hold:

- it is open, not a draft, from this repository, based on `main`, with no
  conflict;
- it links a closing issue, **Quick checks** and **Linked issue** passed on its
  current head (the newest run of each), and no `CI` run failed on that head;
- no review thread is open;
- no comment starting "Disarmed" is newer than its head commit;
- a dependency bot did not open it: those wait for a person.

It never merges directly, pushes, edits a PR or resolves a thread, and its run
summary gives the reason for every PR it left alone. Unfinished work stays a
draft PR; once marked ready and green, it queues automatically and GitHub
merges it when required `CI` passes.

It queues with `MERGE_LANE_TOKEN`, a fine-grained token for this repository
(pull requests and contents: read and write) kept in the `merge-lane`
environment, which only `main` can use. The workflow's own token must not be
used for this: GitHub starts no workflow from an event that token causes, so
queuing would not start the full stage, and the merge to `main` would start
neither CI, the Version bump nor the hosted deploy. Without the token the
workflow only reports what it would have queued.

PRs that add an Alembic revision merge one at a time. Two such PRs each pass
alone, and `main` does not require a branch to be up to date, so merging both
leaves two migration heads and stops the hosted deploy. The workflow queues
one only when no queued PR adds a revision and its `down_revision` is `main`'s
head, lowest PR number first. A queued PR with more files than one page counts
as adding one, and if `main` moved while the pass was running, revision PRs
wait for the next pass. The coordinator follows the same rule for a manual handoff.

Before this split, 46% of PR CI runs (172 of 371 from November 22 to 24) were
cancelled by a newer push after a median of nine minutes, and a PR got about
2.7 runs. Choosing backend tests from the changed files would not help:
`server/tests/conftest.py` imports the whole app, so every test file depends on
every backend module.

## Deploy-sensitive pull requests

Ready PRs merge automatically without merge holds once checks pass. When
optional GitHub Merge Queue mode (`MERGE_QUEUE_ENABLED=true`) is enabled,
`queue-ready-prs.py` isolates **deploy-sensitive** PRs so they roll out solo:

- an Alembic revision (`anteroom/server/anteroom/migrations/`);
- `deploy/fly/` (the Dockerfile, `fly.toml`, the release smoke check) or
  `.dockerignore`;
- `.github/workflows/deploy-hosted.yml`, `ci.yml`, `version.yml` or
  `queue-ready-prs.yml`, and the `.github/scripts/` those workflows run;
- hosted capacity, connections, workers or storage
  ([docs/hosted-production.md](hosted-production.md)).

## Optional release handoff verification

Normal PRs queue and merge automatically with no holds once **Quick checks**,
**Linked issue**, and required `CI` pass. When an operator optionally runs
`.github/scripts/queue-ready-prs.py --handoff` to check a specific PR against
the live hosted rollout:

1. Verify the PR's exact head, passing GitHub Actions **Quick checks** and
   **Linked issue**, linked closing issue, mergeability, and open review
   threads.
2. Confirm the prior normal hosted deploy from its `Deployed commit` notice,
   live app version and `/api/ready`, app and worker Fly Machines on the
   expected image, and the isolated synthetic seller draft save/reopen check in
   [Deploy hosted](../.github/workflows/deploy-hosted.yml). Use
   [the hosted release runbook](../deploy/fly/README.md#hosted-release-owner)
   for role checks, rollout failures, and rollback.

Record these intervals with the PR head, run/attempt IDs and deployed commit:

| Interval | Start and end |
| --- | --- |
| Required CI elapsed | Protected PR CI run created to the successful required `CI` check completed. Record runner queue time separately where available. |
| Green to merge | Required `CI` check completed to GitHub's merge timestamp. |
| Merge to healthy | GitHub's merge timestamp to verified app and worker rollout and successful draft save/reopen. |

Compare these intervals across a small batch and record retries, holds and
gaps in ownership. Leave unfinished intervals open. A PR can be merged
while its hosted release is still pending.

## CI timing budgets

Run `python3 .github/scripts/ci_performance.py` with an authenticated GitHub CLI
or open the daily **CI performance** workflow summary. It reads up to 150 recent
`ci.yml` runs. Only first-attempt successes contribute timings, since cancellations
and partial reruns distort job comparisons. Each PR stage runs from workflow
creation through its own gate. These measurements exclude time before Actions
creates a run, time between stages and any other workflows. Job queues run
from job creation to start. Job minutes measure runner occupancy, not billing.
WebKit setup includes everything before the sharded Playwright step.

The independent audit fails when a nearest-rank p95 exceeds its budget across
at least 20 observations. The initial budgets round up the December 18–24, 2026
baseline (116 qualifying runs). Tighten them after collecting new runner data.
The audit has read-only permissions and does not participate in merge or deploy.

| Measurement | Runs | p50 | p95 | Budget |
| --- | ---: | ---: | ---: | ---: |
| PR quick | 38 | 121 s | 204 s | 210 s |
| PR full | 26 | 682 s | 874 s | 900 s |
| Phone WebKit job | 48 | 645 s | 805 s | 810 s |

Phone WebKit was last to finish in 46 of 48 qualifying browser runs. To
compare shard layouts, group Playwright case durations by spec file from the
five most recent successful WebKit jobs starting with
[159194054018](https://github.com/btxbtwn/anteroom/actions/runs/51511554413/job/159194054018).
Assign each file to its shard from `npm run e2e -- --project=phone-webkit --list
--shard=i/n` in `anteroom/`, sum each shard, then take the longest per run.
The median longest shard was 565 s for two shards and an estimated 348 s for
four. This replay excludes startup and changes in resource contention. Compare
actual WebKit time, retries and full-stage p95 after rollout.

## Job selection

`.github/scripts/changed-components.py` selects jobs from the actual merge's
first parent on PRs and from the push's previous commit on `main`. `check.sh`
uses the same selector for committed and local changes. Renames count both
the old and new paths. An unavailable base runs every check group.

| Changed input | Required check groups |
| --- | --- |
| Backend runtime | Backend on SQLite and Postgres, code health, both browser suites |
| Backend tests only | Backend on SQLite and Postgres, code health |
| Frontend runtime | Frontend tests and both builds, code health (with cross-component backend contract tests), both browser suites |
| Frontend tests only | Frontend tests and both builds, code health (with cross-component backend contract tests) |
| Extension | Extension checks, code health (with cross-component backend contract tests), browser suites |
| Listing skills | Backend, code health, browser suites |
| Skill references (`skills/list-this/references/`) or the extension manifest | Also frontend and extension checks: the editor imports the field list and the manifest's version, and the extension's value matrix reads the option lists |
| iPhone tool installer or `anteroom-ios/ci_scripts/` | Backend, code health (a backend test reads them) |
| Python dependencies or their installer | Backend, code health, browser suites, dependency audit |
| npm dependencies | Frontend, backend, code health, browser suites, extension checks |
| Relay | Relay checks |
| CI workflow, selector or local check driver | All check groups |

Cross-component backend tests that inspect frontend, public, or extension
sources live in `.github/scripts/source-contract-tests.py` (enforced by
`test_ci_changed_components.py`) and run inside `Studio code health` when full
backend suites are skipped. Browser-test inputs also run frontend checks because
knip scans e2e imports. Generated API contracts keep their backend verification.
Unknown inputs conservatively run every Studio suite. Repo checks and changelog
validation always run. The changelog check fails a pull request that changes
`anteroom/` without adding `changelog.d/<branch-slug>.md`, so a missing note
shows up in Quick checks instead of after the full stage. Native iPhone checks remain in their separate workflow.

Backend jobs restore the Hugging Face cache under a key containing the
immutable `minishlab/potion-code-16M-v2` revision pinned in
`.github/scripts/semble-model.py`. They download that revision from the Hub
only on a cache miss, then run the backend tests offline against the cached
snapshot, so a Hub outage or 429 does not fail backend CI when the cache is
warm. Update the pin and both backend jobs' cache keys together;
`.github/scripts/test-semble-model.py` checks the configuration.

Every job in `ci.yml` and its reusable `dependency-audit.yml` job waits for
GitHub's git endpoint before checking out, with a bounded retry loop (20
attempts, a 15-second probe timeout, and 5-second backoff doubling to 60
seconds). A transient `github.com` outage that would otherwise fail `Changed
components` or another job at checkout delays the job instead of blocking the
hosted deploy; if GitHub stays unreachable past the bound the job still fails
closed and needs a rerun like any other failure.
`.github/scripts/test-required-checks.py` checks the workflow contract and the
retry behavior.

On PRs, standalone `*.e2e.ts` specs at the top of `anteroom/e2e/` or
`anteroom/hosted-e2e/` select their owning browser suite. Treat shared helpers
as inputs to both. For example, hosted specs import `e2e/fixtures.ts`. A rename
across suites selects both, as does a change to runtime code or shared inputs.
Main pushes and manual full verification retain both suites when browser tests
are selected. The local check driver exercises the push coverage.

The reusable `.github/workflows/dependency-audit.yml` audits the locked Python
packages for dev, hosted and Mac builds when their dependency inputs change.
It also runs daily at 08:23 UTC and supports manual dispatch, so newly reported
vulnerabilities are detected even when the lockfile has not changed. Dependency
PRs must pass the audit before merging; unrelated PRs do not wait on it.

The repository rules require passing `CI`, without requiring the PR branch to
be up to date with `main`. Update a PR for actual conflicts, failed checks or
a needed dependency, not solely because another PR merged. A passing PR can still interact badly with
another change; the checks on `main` verify the merged result. Pushes to
`main` never cancel each other's CI, and the hosted deploy ships only once CI
passed on every merge since the commit production runs
(`.github/scripts/wait-for-tested-code.py`), so a broken combination stops
before production even when a later merge's narrower checks pass. When a later
merge in the same `production..HEAD` span runs and passes (not skips) every job
that failed on an earlier commit's push CI, the gate treats that earlier
failure as superseded and re-verifies the later passing run before authorizing
the deploy. The
automatic branch-update workflow stays disabled.

`Deploy hosted` starts for a passed CI run of a push to this repository's
`main`, on a twice-hourly schedule (`17,47 * * * *`) to sweep batched commits,
and on manual dispatch; the event starts the run and nothing more. Automatic
and scheduled runs skip when production already runs the chosen commit or
deployed within the cooldown (`vars.DEPLOY_COOLDOWN_MINUTES`, default 45
minutes), reducing cutover churn and `/tmp` photo cache resets during merge
bursts (#2519); manual `workflow_dispatch` bypasses the cooldown and
already-deployed check. The run reads `main` and GitHub's CI results itself to
choose the commit and check the span. It does
not hold a runner while CI is queued or running on a merge it would ship: automatic and scheduled runs
end as **deferred** with a notice naming those commits, having built,
migrated and rolled out nothing, and the CI run that passes last (or the next
scheduled sweep) starts the deploy that ships. A failed or cancelled CI run in the span still fails the
deploy and opens the alert issue. That alert comes from the next deploy run a
passing CI starts (normally the failed merge's own release commit). A merge with no CI run at all still fails after ten minutes.
A manual run waits up to 40 minutes, as before.

## Hosted deploy blocker report

`.github/workflows/deploy-blocker-report.yml` runs read-only diagnostics when a
push `CI` run on `main` fails, and can be started by hand. It never reruns CI,
merges, deploys, opens a hold, exempts a blocker, or changes the hosted deploy
gate. The release owner is mentioned (`HOSTED_RELEASE_OWNER`, or the repository
owner when unset) in **one** deduplicated GitHub summary issue for each blocking
failure fingerprint, plus the run's job summary. Repeated runs with the same
blocker fingerprint find the existing open issue and create no duplicate;
a changed blocker gets a new summary.

`.github/scripts/deploy-blocker-report.py` reuses the hosted gate's exact span
logic through the shared `.github/scripts/deploy_span.py` helper extracted from
`.github/scripts/wait-for-tested-code.py`: the same production..candidate
first-parent span, release-commit filtering, production baseline, and latest
push CI run selection. It reports:

- the last verified deployed SHA/version and the candidate SHA;
- the first blocking SHA/PR, the failed check/test, and the direct CI run link;
- whether the gate stopped before build or migrations (with the latest
  `Deploy hosted` attempt's failed step when known, otherwise the gate's
  pre-build/pre-migration CI-check stop point);
- whether CI is **pending** (not a failure; wait, do not retry it as one), a
  **failed current candidate**, or a **failed ancestor** blocking a green
  descendant.

The next step is explicit: inspect the failed check/test first; use a normal CI
retry only for a demonstrated transient failure; and for a real regression
already fixed in a descendant, use the reviewed
[Corrected-descendant verification](#corrected-descendant-verification-evidence-only)
path (`.github/workflows/verify-corrected-descendant.yml`), which is evidence
only and does not automatically exempt or deploy. Run the same check locally
without publishing an issue:

```bash
python3 .github/scripts/deploy-blocker-report.py \
  --repo btxbtwn/anteroom --head HEAD \
  --health-url https://myanteroom.com/api/health
```

Its offline stdlib tests live in
`.github/scripts/test_deploy_blocker_report.py` and run in `Repo checks`.

## Corrected-descendant verification (evidence only)

`verify-corrected-descendant.yml` is a manual **Descendant verification**
workflow. It calls the same CI jobs with `full_verification: true`: every
Linux CI component runs, even for a release-only or narrowly selected target.
Ordinary PR/push CI selection is unchanged. The opt-in pytest collector captures
full collection before pytest-split and selected items afterward, hashes test
IDs, and validates both shard unions against full collection for SQLite and
Postgres (requiring every corrected backend test of the active incident to pass, not skip).
When `full_verification: true`, `Studio browser tests (sandbox)` also retains
a 30-day `verification-browser-<run_id>-<attempt>` inventory that proves exact
three-project (`desktop`, `phone`, `phone-webkit`) shard parity and that each
corrected browser case of the active incident ran in its project and passed on
its first attempt (`retry=0`, no skip or retry), without publishing raw test
titles. Other declared skips/expected failures remain visible in the evidence.

The operator selects a reviewed incident and provides full `expected_target`
and `production_base` SHAs. The target must equal the workflow event SHA
and checkout and follow the base on `main`'s first-parent line. Its incident
manifest must match Git at that target. Select `2742` to verify CI run
`47705575506` attempt 2 on `f71344b0`, corrected by #2759. Both unchanged
jeans-size specs must pass on their first attempt in all three browser
projects. Both full backend shard unions still run. The hosted checkpoint
continues to use #2617 and its pinned receipt. See
[Hosted deploy gate recovery checkpoint](#hosted-deploy-gate-recovery-checkpoint).
Select a `main` ref resolving to that exact SHA; moving `main` causes a
mismatch and failure, not an implicit update to a newer target.

Artifacts retained for 30 days bind repository, target/tree, declared production
base, workflow/CI blobs, unchanged browser regression test blob, run/attempt,
actual expanded GitHub jobs, backend shard inventories, and the sandbox browser
verification inventory. API job pagination must be complete; skips, failed or
cancelled jobs, missing shards, mismatched run attempts, an altered browser
test file, and a skipped or retried historical regression fail closed. Archive the run and
immutable artifact IDs/digests when using the evidence in a later review;
expired/missing artifacts cannot serve as verification. The receipt is generated
while its evidence job is still running, so future users must also confirm the
**whole workflow's final success** via GitHub rather than treat the existence of
a receipt as success.

This is **Linux verification evidence, not a deployment approval/checkpoint**.
The production base is supplied for the reviewed span, not independently
verified as live. Detected native changes are listed; the list is not exhaustive for shared
Python/packaging changes. Native impact assessment and pinned native receipts
remain separate requirements; hosted image validation, live schema/Machine reconciliation, backup
readiness and production load measurements are not established by this run.
This standalone workflow itself has no approval consumer, historical-CI
override, or deploy trigger (see
[Hosted deploy gate recovery checkpoint](#hosted-deploy-gate-recovery-checkpoint)
for how `Deploy hosted` consumes a pinned receipt).
No production secrets, write permissions, migration, image push or rollout are
available to this workflow. Its name is different from CI, so it does not match
Deploy hosted's workflow_run trigger. A CI workflow_dispatch also does not
satisfy the existing push-only historical gate.

Opening this implementation PR runs ordinary PR CI; its completion cannot
execute deployment because Deploy hosted requires a successful **push** CI.
Pushing this branch does not run Version, which listens to main. Merging is a
separate consequential action and is not authorized by verification work.
See [Hosted deploy gate recovery checkpoint](#hosted-deploy-gate-recovery-checkpoint)
for the current recovery and the earlier
[recovery proposal](proposals/historical-postgres-gate-recovery.md) for context.

Normal PR CI also exercises the optional collector against tiny standalone
pytest fixtures with real xdist/split, skips, expected failures and subtests.
Failed tests, failed subtests, collection errors and worker loss must not
publish successful inventories. These fixtures do not access app or seller data.


## Executable recovery-evidence inspection

`.github/scripts/recovery_evidence.py` itself remains a read-only receipt
validator (`deployment_authorized: false`, `require_runtime_authority` still
disabled). For how `Deploy hosted` consumes a pinned Descendant verification
receipt (see the `#2257`/`#2291` retarget below; the spent `23f8ab01` /
`0.1.1211` pin for `99c3b700` is cleared to `None`), see
[Hosted deploy gate recovery checkpoint](#hosted-deploy-gate-recovery-checkpoint)
below. When invoked standalone, `recovery_evidence.py` fetches GitHub metadata
and artifact archives through bounded GET-only `gh api` calls and reads local
Git objects; it never fetches/checks out a different application revision, reads
production secrets, authenticates to Fly/Supabase, claims approval, creates a
Deployment object, dispatches workflows or deploys. A failed read has no
alternate transport or retry. Run from a complete repo with an already refreshed
`origin/main`; the inspector does not change refs.

Every binding is mandatory: repository name/ID, trusted verification workflow
ID, original target/tree, production base, workflow/CI blobs, verification
run/attempt, unique receipt artifact ID and archive SHA-256 digest, plus
`--browser-regression-blob` for schema-2 browser-regression receipts (optional
when inspecting archived schema-1 receipts). The checker requires both the
latest run and pinned attempt to be finally successful, reconstructs source
coverage from the original target's Git objects, validates all exact-attempt
jobs, downloads all evidence artifacts (six for archived schema-1 receipts,
seven including `verification-browser-<run_id>-<attempt>` for schema-2
receipts), checks each archive's provenance/digest and bounded single-file
structure, recomputes both database shard unions (requiring the historical
Postgres regression to pass), and for schema-2 pins recomputes the 3-project
sandbox browser shard union and requires the unchanged `phone-webkit`
`chatStreaming.e2e.ts` regression test to pass on its first attempt (`retry=0`).
For schema-3 incident pins (`--incident-blob`) it instead rebuilds the source
from the incident manifest in Git at the target, requires every corrected
backend and browser case to pass (browser cases on the first attempt), and
reads each failed commit's push CI again, refusing a re-run or any change to
its non-passing jobs. It compares the receipt with
those independent observations and rechecks the latest run after downloads.
Missing/expired artifacts, unknown extra evidence artifacts, incomplete
pagination, later reruns, wrong IDs/blobs/trees or altered receipt/archives
fail closed. Unrelated screenshot/report artifacts are ignored.

The exact green receipt observed November 20 is run `44662061597`, attempt 1,
artifact `14596571781`, digest
`sha256:4d0f38c8b8125c78810c0eecfb9301e74bd73a8e3f2df148cb38879c328ed791`.
It covers only target `b28ba4b361071373731b93bc49c12b4bf78326e9`, tree
`07ff8975695a4182c00c2605b5679d56e493c67b`, base
`b73c534707b9ef9bd70e4dc589b9c4b10863a852`. The docs-only #1659 merge
`644fa65095840f5662fa606baa68bf19ac1eceba` is a different SHA/tree and cannot
use that receipt as its own verification. No later main is selected implicitly.
Pins for a read-only inspection of that archived schema-1 evidence are:

```bash
python3 .github/scripts/recovery_evidence.py \
  --repository btxbtwn/anteroom --repository-id 1183824317 \
  --workflow-id 422931456 \
  --target b28ba4b361071373731b93bc49c12b4bf78326e9 \
  --tree 07ff8975695a4182c00c2605b5679d56e493c67b \
  --production-base b73c534707b9ef9bd70e4dc589b9c4b10863a852 \
  --historical-failure fa824f9af17c7676458894df4b12c7af046b3e6c \
  --correcting-merge 5cc7fea11067baf1b93d1519b57b0fd93be2db19 \
  --workflow-blob a0a097906554252a26f35c957169ec6d0e3c93db \
  --ci-blob 3ee3a2df9cda1261e08aa55a2ee639ab9075c380 \
  --run-id 44662061597 --attempt 1 --receipt-artifact-id 14596571781 \
  --receipt-digest sha256:4d0f38c8b8125c78810c0eecfb9301e74bd73a8e3f2df148cb38879c328ed791
```

The pin carries its own `historical_failure` / `correcting_merge` pair (here the
spent `fa824f9a` / `#1653` pair). Module-level `verification_evidence.HISTORICAL`
/ `CORRECTED` name the active incident (#2617: `0818154e` / `82e9e90f`) and
must not replace the archived pair when inspecting an older receipt.

A successful standalone inspection explicitly returns `deployment_authorized: false`,
`runtime_authority: disabled` and `live_reconciliation: not performed`. On its
own, `recovery_evidence.py` does not authorize deployment, validate live
schema/Machines, or prove native, backup, or operational readiness;
`require_runtime_authority` rejects every input unconditionally.

The offline negative suite is `.github/scripts/test_recovery_evidence.py`; the
existing stdlib evidence-contract CI entry point also collects these tests.
It uses synthetic API/Git/ZIP fixtures and makes no network or application calls.
The CLI transport bounds output, memory-sized archives and wall time per command.

Earlier multi-reviewer approval ideas (dedicated approval environment,
two-person `prevent_self_review`, durable claim refs) remain archived in
[the recovery proposal](proposals/historical-postgres-gate-recovery.md) for
future multi-maintainer use and are not installed on this single-owner
repository.


## Hosted deploy gate recovery checkpoint

**Incident #2617 (1 December 2026).** Sixteen merges on `main` failed push CI
between production `3804f48e` (`0.1.1371`) and `82e9e90f`
([#2614](https://github.com/btxbtwn/anteroom/pull/2614)), so `Deploy hosted`
stops at the first of them, `0818154e`. Re-running them cannot pass: the
failing tests are in each commit's own tree.
`.github/recovery/incident-2617.json` is the reviewed record:

- every failed commit with its push CI run, attempt, non-passing job IDs and
  cause;
- the causes: a stale Depop Cloud expectation (5 commits, corrected by
  [#2571](https://github.com/btxbtwn/anteroom/pull/2571)); the women's jeans
  size expectations and an unused variable after #2560 (11 commits) and the
  phone accessibility fixture (4 of those), corrected by #2614; one desktop
  browser install failure;
- every file that was edited to go green, with its blob at a failed commit and
  at the correction, and a sentence saying what changed;
- the corrected tests that must pass at the verified target: four backend
  tests on Postgres and one on SQLite, and five browser cases across Chromium
  (`desktop`, `phone`) and WebKit (`phone-webkit`), each on its first attempt;
- `supplemental_browser`: one case that was not a failed job of its own. On
  `ed0eba34` the `phone-webkit` project retried `reloadMarketplaceFields.e2e.ts`
  ("…by returning to the tab") and it passed on the retry. The spec is
  unchanged, and the target must pass it on the first attempt too;
- `not_evidenced`: what this evidence does not show. In particular, the earlier
  assertion that General size L against eBay size 12 is refused **has not
  passed on any commit**; the corrected test asserts 10 against 12
  ([#2609](https://github.com/btxbtwn/anteroom/issues/2609)).

**Pinned receipt.** `HISTORICAL_RECOVERY_CHECKPOINT` in
`.github/scripts/wait-for-tested-code.py` pins the schema-3 receipt of
[Descendant verification run 46705397635](https://github.com/btxbtwn/anteroom/actions/runs/46705397635),
attempt 1, on `3cd0f188aa6d0511f08fc3aedc86b4885a71183d` (the merge of the
evidence change, #2621; tree `c93efcfca5e95377c4ecd5a29b613e1f59237690`):

- 21 of 21 jobs passed; receipt artifact `15519472549`, archive digest
  `sha256:3f30949c5fd9d7e8bbcf354682ca7d25ecb7f74d40b98ec475033e353c1ab3e4`;
  incident manifest blob `f0c9c4369f3c34754b2045ccac0df4104b009780`;
- SQLite and Postgres each collected 6,863 tests with both shard unions
  complete, and the five corrected backend tests passed;
- 417 browser cases across `desktop`, `phone` and `phone-webkit` with none
  retried; the six named cases each passed on the first attempt (jeans size on
  all three projects, the phone accessibility case on `phone` and
  `phone-webkit`, the supplemental reload case on `phone-webkit`);
- the sixteen failed push CI runs were read again and matched the manifest.

`recovery_evidence.py` verified every binding from GitHub and Git before the
pin was written. `3cd0f188`'s own push CI (run 46696519358) failed its first
attempt on a Postgres test unrelated to the incident
(`test_hosted_account_import_photo_slots_do_not_starve_other_sellers`,
`429 == 200`) and passed on one re-run of the failed job; the first attempt
stays on the run as evidence, and the cause is suspected timing, not proven.

**Merging the pin is the release decision.** Once it is on `main` and its push
CI passes, the next `Deploy hosted` run can ship. The artifacts expire on 31
December 2026; after that the pin fails closed.

With a pin, `Deploy hosted` supersedes those sixteen failures only when all of
the following hold inside its serialized `deploy-hosted` group:

- Recorded `production_commit` equals `3804f48e`, corroborated by HTTPS
  `HEALTH_URL` reporting `status: ok`, `service: anteroom-hosted` and version
  `0.1.1371`.
- Only commits in `HISTORICAL_RECOVERY_FAILURES` are eligible, each with push
  CI conclusion `failure`, all before `82e9e90f` and the verified target on
  `origin/main`'s first-parent line. A test holds that list to the manifest.
- Every other non-release commit in `production..HEAD`, including every commit
  merged after the verified target, passes its own push `CI` first.
- The receipt is re-verified live: run and attempt finally successful, every
  job passed, all seven artifacts match their digests, the source document is
  rebuilt from Git, both database shard unions and the three-project browser
  union are recomputed, every corrected case passed (browser cases on the first
  attempt), and the sixteen failed runs are read again and must be unchanged.
  The receipt must list exactly the gate's sixteen failures.
- Before any build push, migration, category-tree write or Fly rollout,
  `Reconcile live production base for recovery` re-verifies that recorded
  `production_commit` is still `3804f48e`, live `HEALTH_URL` still reports
  `0.1.1371`, **both** Fly `app` and `worker` Machines are `started` on image
  tag `v0.1.1371-3804f48e` with digest
  `sha256:c91731ce811ff476e0a52552dad4b532ba3141be592e2665120a4eaad8c5d381`,
  and the live Postgres Alembic revision is still `d2a6c81f3e57`.
- Workflow permissions stay read-only; no environment, ruleset or token is
  added.

Once a deploy migrates the database past `d2a6c81f3e57`, moves either Machine
off that image, or records a newer `Deployed commit`, the pin fails closed on
every later run. Remove it in a cleanup PR once production is verified past
`3804f48e`.

**If the recovery deploy rolled out and then failed its seller check.** This
happened on 1 December 2026: run 46719796281 built, migrated and rolled out
`02c66928` (`0.1.1399`), then "Verify seller inventory and draft save" failed
because the release seller's account had been deleted, so "Record the
deployed commit" never ran. Production serves the new release while the
recorded commit is still `3804f48e`, and the pin above then rejects every
deploy (the live version is no longer `0.1.1371`). `LIVE_RELEASE_RECONCILE` in
`wait-for-tested-code.py` pins that one release, and the **reconcile** job in
`deploy-hosted.yml` records it. Start **Deploy hosted** by hand from `main`
with `reconcile_live_release` ticked. In the deploy slot and the `production`
environment it:

1. proves, read-only, that the recorded commit is still `3804f48e`; that run
   46719796281 is still its original attempt 1 and shows the gate, build,
   migration, rollout and both rollout checks passed, the seller check
   failed and nothing was recorded; that health reports `0.1.1399`; that
   **both** Fly `app` and `worker` Machines are `started` on
   `v0.1.1399-02c66928` with digest `sha256:1400a386…8178aa`; and that the
   database is at `5d83c1a9f4e2`;
2. runs that release's own seller check (inventory read, draft save and
   reopen);
3. proves all of step 1 again, so nothing moved while the seller check ran;
4. writes the `Deployed commit` notice for `02c66928`.

It has no build, migration, category-tree or rollout step. The ordinary
deploy job in the same run chooses nothing and finishes first; the reconcile
job then takes the deploy slot. If a deploy queued by another run replaces it
while it waits, the run ends cancelled with nothing recorded: start it again. Only the seller check
and the Fly configuration it reads are taken from `02c66928`, each verified
against Git's object for that commit; everything else runs from the commit
the run was started on, not from a `main` that moved while it waited. Any
mismatch stops it before the notice. If the commit is already recorded it succeeds without
running the seller check or writing a second notice, so running it twice is
safe; if a re-run of 46719796281 is ever started, its evidence is gone and the
job refuses. While the pin is unrecorded, open a `production-hold` issue
before merging anything, so ordinary deploy runs skip instead of failing at
the gate; the reconcile job does not read the hold. Remove
`LIVE_RELEASE_RECONCILE` together with the checkpoint once a later deploy has
recorded a newer commit.

**If the recovery deploy fails after "Apply pending migrations".** The
database is then at `5d83c1a9f4e2` while no `Deployed commit` was recorded, so
every later run fails `Reconcile live production base for recovery` and the
sixteen failures block again. Do not re-run the deploy and do not edit
production by hand to get past it. Check what sellers see first: the migration
changes no table or column, so the old image keeps serving, with saved Depop
Cloud sign-ins gone. Then the release owner chooses one reviewed step: a small
PR that sets `HISTORICAL_BASE_DB_REVISION` to `5d83c1a9f4e2` after confirming
the live revision and that both Machines are still on `v0.1.1371-3804f48e`,
so the next deploy passes through this same gate; or the manual release in
[deploy/fly/README.md](../deploy/fly/README.md#hosted-release-owner). A
failure before that step changes nothing and the next deploy run starts
clean.

The span's one migration, `5d83c1a9f4e2`, deletes saved Depop Cloud sign-ins
and their operation records and has a no-op downgrade: rolling the image back
does not restore them.

The receipt is Linux evidence. Native iPhone checks, the Mac release build,
backups and load are separate (see
[Corrected-descendant verification](#corrected-descendant-verification-evidence-only)).
The offline tests live in `.github/scripts/test-verification-evidence.py`,
`test_wait_for_tested_code.py`, `test_recovery_evidence.py`,
`test_deploy_blocker_report.py` and `test-browser-evidence.mjs`, and run in
`Repo checks`. The earlier WebKit
incident (`cc22db3f` / #2291, receipt run 46093755351) is spent; its schema-2
receipt can still be inspected with `recovery_evidence.py`.

## CI timing and coverage

In a November 23 sample of eight successful CI runs that selected Studio
browser tests, median elapsed time from run creation to the last job finish
was 36.2 minutes. Completed jobs used a median of 73.2 runner-minutes per run.
The sandbox browser job took a median of 31.9 minutes and was the longest job
in all eight. Runner-minutes are summed job start-to-finish times from
GitHub Actions. The sample covers successful jobs in runs 45197680891,
45195598029, 45187548996, 45187288443, 45186367430, 45185833788, 45184199851
and 45183254721.

Install the engines each browser suite uses. The hosted job runs desktop and
phone Chromium. The offline sandbox also runs phone WebKit. The sandbox
assistant's slow-stream fixture applies to the current user turn so a test can
exercise cancellation and queueing without paying for a second slow reply
on an ordinary follow-up.

One local before/after pair ran the same 12 cases from
`e2e/chatStreaming.e2e.ts` across all three projects. Summed successful case
durations fell from 152.6 to 81.5 seconds. The baseline also needed two retries,
and the updated run passed on its first attempts. Compare job timestamps again
on GitHub-hosted runners to measure the effect on CI.

The sandbox matrix gives desktop Chromium, phone Chromium and phone WebKit
one Ubuntu runner each. Each runner installs dependencies and builds the bundle
once, then starts four single-worker Playwright shards against separate
sandboxes. Each shard has its own API/web ports, data, cache and report paths.
Hosted browser execution starts independently. The stable sandbox and hosted
checks still gate required CI.

Each sandbox project records an unfiltered full collection and its project
execution. The sandbox gate verifies all three projects against their exact
expected cases and rejects missing, duplicate, foreign or incomplete cases,
failed/cancelled/skipped project jobs, missing artifacts and mismatched source,
workflow, lockfiles, execution runtime, run or attempt. Execution runs use
vetted Node 22.23.5 on x64 Ubuntu 26 and must agree on Node, architecture and
OS image. Each parallel project records its own GitHub runner image revision
in the profile, because GitHub can assign different revisions while rolling
out an image. The `browser-single-vm-v2` contract also requires the same
random execution identity, hashed runner name, job, Python version, measured
Chromium/WebKit versions and runner image revision across all three records.
Source and installed package identity are checked again after execution.
`browser-projects-v1` receipts retain their three-job layout, selected by
workflow identity; the pinned pre-split receipt retains its own older layout.
The non-executing aggregate records its validator runtime separately; its Node
patch or rolling image does not have to match execution. Expected skips and
every retry attempt remain visible. The existing one-retry policy, 40-minute
test deadline, GitHub annotations, HTML reports, screenshots and failure traces
remain in effect. Report artifacts are now named
`studio-browser-report-sandbox-<project>`; profile and full-verification artifact
names remain unchanged. Upload deadlines and seven-day diagnostic retention
remain unchanged; full verification evidence retains its 30-day retention.

After fixing a browser verification failure, choose **Re-run all jobs** for the
workflow at the same commit. **Re-run failed jobs** and named-check reruns leave
successful project artifacts in an earlier attempt; the gate deliberately
rejects mixed attempts. The evidence CLI prints this recovery guidance.

Recovery job inventories use the trusted CI workflow blob's declared contract.
Each supported workflow identity retains its job layout. Unknown contracts,
missing jobs and extra jobs fail closed.

`check.sh` runs the two local sandbox shards in parallel against a prebuilt
frontend (`ANTEROOM_SANDBOX_PREBUILT=1`) and runs the hosted desktop and phone
suites concurrently on isolated ports; it covers the same unfiltered collection
and is not a substitute for exercising the CI matrix (4 backend shards per
database, 4 internal sandbox shards per browser project VM with Playwright
binaries cached by locked `@playwright/test` version).
The candidate full-verification receipt requires both expanded execution jobs
(one sandbox and one hosted) and records all three sandbox project partitions.
Source/tree/workflow/run/attempt and the historical WebKit regression binding
remain required. No result reuse is enabled by this layout.

The seven-day profile records keyed hashes of Playwright case and file identities,
project names, retry outcomes, skips, expected failures, attempt durations and
checkout, lock and runner provenance. Each project keeps a separate private key
on the execution runner; expected and executed identities match per project.
The aggregate combines the three disjoint project collections without sharing
keys or exposing titles. Runtime-derived sensitive titles must stay
out of public evidence even when hashed. Install steps expose Python, npm,
browser OS dependencies and browser download timings separately for each execution job.

The isolated three-project trial
[46165858577](https://github.com/btxbtwn/anteroom/actions/runs/46165858577)
matched baseline 46147855712's source, locks, Node, Playwright and runner image.
It verified 360 cases (321 passes, 39 expected skips, zero retries), cut observed
sandbox-path elapsed time from 21m22s to 10m59s, and increased runner time from
21m10s to 28m47s. This is one historical baseline and one trial, not a p95
benchmark or whole-CI measurement. The candidate's production evidence layout
uses independent private keys and the stable gates; repeat comparable timing
and full exact-candidate CI evidence are still needed before merge. The trial
workflow is not included in this change and cannot supply release evidence.

Postgres job medians in the same baseline were 13.0 and 6.9 minutes. The
checked-in `pg-file-durations.json` contains per-file average case durations
from run 45197680891. Expanding the averages to the current collection let
pytest-split redistribute the recorded work from 1,680.9 and 571.7 test-seconds
to 1,128.1 and 1,124.5 in a replay. These sums include parallel test work and
are a planning estimate. Unknown files get pytest-split's average estimate.
The updated collection contained 6,032 distinct tests split across 2,786 and
3,246 items.
Every execution replaces the seed with fresh timings before artifact hashing
and exact union validation. Refresh the seed from a complete successful
profile by matching its digests to collected test IDs and averaging setup,
call and teardown seconds by test file.

The frontend job pays for the TypeScript check once, then builds both bundles.
The Postgres jobs reuse the npm cache for the locked cloud runner dependencies.

For a later hosted A/B, use the same frozen source, locks, toolchain and runner
image. Compare the full one-worker run with two isolated one-worker shards.
Verify the exact disjoint case union on the executing runners and report skips,
expected failures, retries and missing cases. Measure time to green from run
creation including queue, and sum job start-to-finish seconds across all
executed jobs and attempts, including setup and validation. Report any rounded
runner minutes as estimates. Billing data is needed for monetary claims.

## Merge quality outer loop

`.github/workflows/outcome-loop.yml` runs `.github/scripts/outcome_tracker.py`
every Monday (`13:23 UTC`) and on manual `workflow_dispatch` (configurable
`days`, default `7`) with strictly read-only permissions. It measures real
post-merge outcomes on `main` without requiring manual code review:

- merged changes (excluding automated `Release Anteroom` commits);
- reverts (and reverts per 1,000 merged changes);
- fix-forward / regression-recovery merges (including `fix-main` PRs);
- failed `CI` push runs on `main` (excluding passing release commits from the denominator);
- failed `Deploy hosted` runs on `main`, grouped by commit SHA so repeated scheduled sweeps do not flood the report;
- `production-hold` issues opened in the window;
- hotspot areas where regressions clustered.

Each run writes a plain-English Markdown summary to `$GITHUB_STEP_SUMMARY` and
uploads `outcome-loop-report` (`report.md` and structured `report.json`) for 90
days. You can also run `python3 .github/scripts/outcome_tracker.py --days 14`
locally at any time. Its offline stdlib tests live in
`.github/scripts/test_outcome_tracker.py` and run in `Repo checks`.
