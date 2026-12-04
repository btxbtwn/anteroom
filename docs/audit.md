# Daily audit

A scheduled agent runs this audit on the seller's Mac every day at 3 AM. It
tests the web app (local and hosted), the iPhone app and the Mac app end to end,
checks every feature merged since the last run, files one report, and opens fix
PRs for the bugs it finds. It never merges.

This file holds **instructions only**. Results go in the daily GitHub issue.
Change this file through a PR (see **Keeping this file current**).

**Unresolved for Cristian:** the merge permission in **Fixing bugs** and the
daily test/flake quota in **Each run** conflict with the scheduled audit brief,
which forbids auto-merge and daily quotas. This PR leaves that policy decision
open; follow the stricter brief until Cristian resolves it. These instructions
do not grant new merge permissions or expand quotas.

## Safety rules

These override everything below.

- Sandboxes only: `./sandbox.sh`, `./sandbox.sh --hosted`,
  `anteroom-ios/test-sandbox.sh`, and the Mac app with `ANTEROOM_SANDBOX=1`
  and a temporary data folder. Never touch the seller's real data folder
  (`anteroom/data/`, `~/Library/Application Support/Anteroom`), the real
  app on port 4318, production Supabase or Fly.
- Never publish, delist, update or delete a live listing. The sandbox refuses
  those routes, and the audit confirms that it does. Never call a real
  marketplace, eBay or Etsy API.
- Never deploy, release, bump the version or edit `CHANGELOG.md`. Merge
  only through the rule in **Fixing bugs**; leave every other PR for the
  seller.
- Work in your own worktree off a fresh `origin/main`:
  `git fetch origin && git worktree add -b audit/<YYYY-MM-DD> ../anteroom-audit-<YYYY-MM-DD> origin/main`.
  Other sessions share the main checkout. Remove the worktree at the end unless
  a PR branch still needs it.
- Never start the installed app's binary yourself, not even with `--version`:
  without `ANTEROOM_SANDBOX=1` it opens the seller's real data, connects their
  Chrome and the relay, and reads marketplaces. Read the installed version
  with `defaults read /Applications/Anteroom.app/Contents/Info.plist CFBundleShortVersionString`,
  and start the app only through `smoke-packaged-sandbox.py`.
- Run one sandbox at a time, or give each its own ports
  (`ANTEROOM_PORT`, `ANTEROOM_WEB_PORT`). The iPhone script always uses
  4320, so stop the hosted sandbox before running it. If a developer's sandbox
  already holds a port, pick other ports; do not stop their process.
  Set those ports only on the sandbox or browser-test command itself, never
  in the shell that runs `./check.sh` or pytest: `config.py` builds the
  trusted origins from them, so four origin tests in `test_local_requests.py`
  and `test_audit_fixes.py` then fail with 403 or 1008 on 4318/5173
  (2026-11-24, #2033).
- On the seller's Mac a hand-installed plugin (`heavy_gate`,
  `~/.local/lib/heavy-gate`) lets one pytest or Playwright run at a time
  across every worktree (the waiting line names a `(playwright)` holder
  since 2026-11-24): a later run prints `[heavy-gate] waiting for a test slot` and
  sleeps, so a one-test reproduction can look hung while another worker's
  suite runs. Since 2026-11-22 it has no opt-out: `HEAVY_GATE_SLOTS=0`
  counts as one slot, so every run waits its turn. `~/.cache/heavy-gate/slot-*.lock`
  names the last holder, but the file keeps that text after the run ends; only
  the lock itself shows the slot is taken. A queued run imports the code as it
  is when it gets the slot, so don't apply a fix while its failing-before run
  is still waiting: it would collect the fixed code (2026-11-23).
- Run heavy suites one at a time. On 2026-11-12, four fix branches running
  `./check.sh --fast` alongside `./check.sh --all` pushed the load past 19:
  Playwright's web server missed its 120 s start, every iPhone test timed
  out, and the backend run took two hours. Finish the smoke first, then
  check fix branches one after another. When other workers' suites hold the
  slot, `./check.sh --all` can outlast a 2-hour background limit: on
  2026-11-24 it waited 53 minutes between its SQLite and Postgres steps at
  load 24 and was stopped. Run the light steps (code health, extension,
  relay, skills, lock audit) directly, give each heavy step its own run, and
  record any step that never got a slot as **not run (machine busy)** with
  the holders and wait time.
- Give each fix worktree its own `anteroom/.venv` and npm install. Run this
  from the fix worktree root. It removes any links left by the old shared
  setup and keeps your shell at the root for `./check.sh --fast`.

  ```bash
  (
    cd anteroom || exit 1
    for install_dir in .venv node_modules; do
      if [ -L "$install_dir" ]; then
        rm "$install_dir" || exit 1
      fi
    done
    python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]" && npm ci
  )
  ```

  When disk is short, an APFS clone costs almost no space and is still a
  separate install: `cp -c -R <worktree>/anteroom/.venv anteroom/.venv` (and
  the same for `node_modules`) from a worktree on the same `uv.lock` and
  `package-lock.json`, then `.venv/bin/python -m pip install --no-deps -e .`
  in the fix worktree so the editable install points at its own code. Leave
  out `--no-build-isolation`: the venv has no setuptools, so it fails with
  "Cannot import 'setuptools.build_meta'" and leaves the install pointing at
  the source worktree (2026-11-25). Then rewrite the console scripts' shebangs, which
  still name the source venv's interpreter (and so its editable install):
  `grep -lI <source>/anteroom/.venv .venv/bin/* | xargs sed -i '' "s#<source>/anteroom/.venv#$PWD/.venv#g"`,
  and check `head -1 .venv/bin/lint-imports` names this worktree. `check.sh`
  runs `lint-imports` by path, so without this the import check reads the
  other worktree's code. Compare the lock files first; a clone of a different
  lock tests other packages (2026-11-23).

  Do not symlink another worktree's venv: pytest imports
  the fix worktree's `server`, but tests that start a subprocess (the
  `test_config.py` adoption tests) import the editable install, which is
  the other worktree's code. That gave a false backend failure on #1698
  (2026-11-20). A hosted test needs Postgres: run it with
  `ANTEROOM_TEST_DATABASE_URL` from a private `pgserver` (see `check.sh`);
  on SQLite it is skipped. Keep fix worktrees on a short path
  (`../anteroom-fix-<name>`), not the scratchpad: macOS caps Unix socket
  paths at 104 bytes.

## Each run

1. **Find the starting point.** The newest open or closed issue labelled
   `audit` records the commit it audited. Run `git log <that sha>..origin/main`
   and read each merged PR (`gh pr list --state merged --search "merged:>=<date>"`).
   With no earlier issue, treat the last 7 days as new.
2. **Smoke.** Do this every day (see **Smoke**).
3. **New features.** Test each feature merged since the last run (see
   **New features**).
4. **Deep rotation.** Test today's area from **Rotation** (weekday by local
   date).
5. **Review.** Read the diff of every PR merged since the last run, split by
   area among subagents when there are many. This finds more bugs than the
   hand checks. Confirm each suspected bug with a failing test or a sandbox
   reproduction before reporting it, and give its confidence.
6. **Fix.** Open a PR for each bug you can fix (see **Fixing bugs**).
7. **Grow the tests.** Turn one hand check from today into a Playwright,
   XCUITest or pytest test in CI, and fix one test from **Flaky tests**. Each
   goes in its own PR.
8. **Report.** File one issue, and one `audit-finding` issue per unfixed bug
   (see **Report**).
9. **Update this file** when a run teaches something (see **Keeping this file
   current**).

If a step cannot run (Xcode missing, Simulator broken, sandbox will not start),
record it as **not run** with the error and keep going. Never report a step as
passing when it did not run.

File the daily issue before the run ends, even a partial one, and push every
fix branch or name it in the issue as unpushed. On 2026-11-21 a run filed two
findings but no daily issue, and left its fix branches (`fix/audit-etsy-styles`,
`fix/audit-fair-claim`) unpushed; the next run found them only in local
worktrees, and one had meanwhile been superseded by #1764.

## Smoke

Every run, in this order:

0. **Check disk and swap first:** run `df -h /` and `sysctl vm.swapusage`.
   macOS keeps its swap files in the same APFS container as the data volume,
   so memory pressure from the suite spends free disk too. On 2026-11-18 the
   Mac started with 2.6 GB free and 14 GB of swap already in use, and the
   backend suite's first minute added a 1 GB swap file. The seller's own app
   writes to that disk and needs room to snapshot before a migration (it once
   refused to start: "5.7 GB free, 5.8 GB needed"). About 10 GB is a stop
   floor, never clearance to start. Before any heavy work, budget fresh snapshot
   allocation if needed, the native build/runtime floor, dependency installation
   headroom and a reserve for further swap growth. Record the measured free
   space, swap usage and each allocation; if they do not fit with that reserve,
   <!-- coderabbit-ai-generated:v1 -->
   <!-- coderabbit-ai-generated-section:v1:b04ba3d532f5e34d425ff1ae137e80de83c8a58d2f12f67794ea7fc24fcacff8 -->
   record the affected suites, sandboxes and builds as **not run (disk)**.
   Record the missing full iPhone run in the daily issue too, so the next
   audit can identify the gap in its UI-test baseline.
   <!-- /coderabbit-ai-generated:v1 -->
   On 2026-11-18, 12 GiB free with 11 GiB swap was insufficient for a 5.8 GB
   fresh snapshot plus a 5.25 GiB native build floor and swap reserve. The Mac
   native hold at `495c9b61` remains until resources are cleared separately.
   A native-only gate needs neither a migration nor an installed-app launch;
   do not add those steps to clear it. Continue read-only review and report
   the resource blocker under **Needs the seller**. Never delete files to make
   room. Do not assume a fresh install is safe: inspect the actual uv cache,
   filesystem, clone support and allocated space, and reserve install headroom.
   APFS clones can reduce initial allocation, but `uv pip install` has no
   general near-zero-disk guarantee; cache misses, copies and later writes
   consume space.
   Don't start `check.sh` with `&` inside a script: a background job in a
   non-interactive shell ignores SIGINT, and
   `test_check_postgres_cleanup.py::...[INT--2]` then fails with `0 == -2`
   (2026-11-18). Use the tool's own background mode, or run it in the
   foreground.
1. `./check.sh --all` in the audit worktree after setup
   (`cd anteroom && python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]" && npm ci && npx playwright install chromium webkit`).
   Phone browser tests run in WebKit. After a Playwright bump, a Mac without
   that version's WebKit fails every `phone-webkit` test in 0 ms ("Executable
   doesn't exist"), and the failed `npm run e2e` then skips `npm run e2e:hosted`
   (2026-11-16).
   Use Python 3.12, CI's version: a newer `python3` (3.14 on the seller's Mac)
   cannot install `pgserver`. Put `anteroom/.venv/bin` first on `PATH`.
   This also runs `npm run e2e` (local web, desktop and phone),
   `npm run e2e:hosted` (hosted web, two sellers) and, on macOS,
   `./anteroom-ios/test-sandbox.sh`, so steps 2 to 4 need no separate run
   when it covered them. The whole run takes about 40 minutes on the
   seller's Mac.
   On macOS, **Anteroom types** fails on PyObjC symbols
   in `desktop.py`, `macos_keychain.py` and `photo_edits.py` that CI's Linux
   job never sees; report any other type error. Do not run `basedpyright` on
   single files: it rewrites `.basedpyright/baseline.json`.
   For Postgres test runs, include #1574's bootstrap fix: the cluster-wide
   `anteroom_api` role must exist before any worker database migrates, so the
   migrations install its operator-storage grants. Creating it later in a
   test fixture caused `test_operator_storage_is_inaccessible_to_seller_role`
   to fail in a full run while passing alone (2026-11-16). The cause was
   verified with private test clusters. Preserve the API access and
   seller-denial assertions when diagnosing a recurrence.
   Then check the hosted deploy: `gh run list --workflow deploy-hosted.yml --branch main --limit 5`.
   CI never builds the hosted image, so a base-image bump can pass CI and
   fail every deploy (2026-11-16: Python 3.15 from Dependabot's #1547 broke
   deploys for five hours). Report a failed latest run with its log line.
   The current deploy gate requires passing CI on every non-release
   first-parent commit since the recorded production commit. A historical
   failure can block later deploys even after a fix passes on newer code.
   On 2026-11-18, `fa824f9a` failed
   `test_shop_snapshot_survives_calculation_longer_than_the_idle_transaction_deadline`
   with `IdleInTransactionSessionTimeout` in `read_sale_lines`. The read
   transaction stayed open across the sales archive lock and CPU calculations.
   #1653 (merged as `5cc7fea1`) fixed that defect and added deterministic lock
   regression coverage; the original test, its 150 ms deadline and its sleep
   were unchanged. Do not classify this failure as merely flaky or lengthen
   the deadline/sleep as a fix.
   Preserve the historical failure, its commit, run/attempt and logs in the
   report. A historical CI rerun executes the old defective code; a passing
   attempt can unlock all eligible backlog and automatic deployment. Do not
   recommend or trigger a rerun as the default recovery. Recovery needs a
   separate authorized proposal and approval, with its deployment consequences
   stated explicitly. The gate-only owner (`e25e13c4`) is reviewing that proposal;
   this documentation change implements no gate policy. At the 2026-11-18
   handoff, main was `ffe66259` (0.1.1033), while live health was reported as
   0.1.1011: merged is not deployed. Record fresh evidence during a future audit
   rather than treating those versions as current indefinitely.
2. `cd anteroom && npm run e2e` (local web, desktop and phone sizes).
3. `cd anteroom && npm run e2e:hosted` (hosted web, two sellers).
4. `./anteroom-ios/test-sandbox.sh` (iPhone XCUITests in the Simulator). Run
   it while nothing else heavy runs: under load its 5 to 30 second waits time
   out on different tests each run. Several failures at the same step are
   usually one regression, not load: on 2026-11-22, four tests failed where
   they tap an Inventory row, because #1745's tap gesture took the row's taps
   (#1771). The UI hierarchy attachment showed the row's link button shrunk
   to 7×12 pt. Before reporting a failure, rerun it alone
   <!-- coderabbit-ai-generated:v1 -->
   <!-- coderabbit-ai-generated-section:v1:a5fa7de14472f6751a674b304a01d87bd69212105040e487029358b0be32c8a3 -->
   and compare with the last full local run in the previous `audit` issue.
   If that issue has no full run, look for the last full run in earlier
   `audit` issues. If none exists, report the isolated rerun's observed result
   in the daily issue with **baseline unavailable**; a failure is **failed**,
   with regression status unknown. Do not claim a pass or a regression from
   missing evidence. If disk space prevents the current run, report
   **not run (disk)** instead.
   <!-- /coderabbit-ai-generated:v1 -->
   `ios.yml` was removed by #1488; Xcode Cloud's **iOS Verify** runs only the
   Swift checks and unit tests, not these UI tests (`docs/xcode-cloud.md`), so
   GitHub has no iPhone UI baseline.
   If several tests fail at their first step and the UI hierarchy shows the
   app still on the Assistant tab, the launch helper's tab tap was dropped
   (fixed by #1417); check that fix is on `main` before reporting them.
5. Mac app:
   `anteroom/.venv/bin/python anteroom/scripts/smoke-packaged-sandbox.py /Applications/Anteroom.app`.
   This checks the installed release in sandbox mode on a temporary data
   folder. Note its version. The release may be behind `main`; that is expected.
   Before and after, check that
   `~/Library/Application Support/Anteroom/logs/Anteroom.log` was not created
   or updated (sandbox must keep logs under `ANTEROOM_DATA_DIR`). The
   seller's own app may be running and writing that log, so compare its size
   and time with `stat` and look for sandbox paths in any new lines. Also
   read the `ERROR` lines since the last audit in that log and in
   `logs/anteroom.jsonl` beside it (`"level": "error"`), read only. On
   2026-11-19 the text log had been silent for a day while the app kept
   writing the JSON log, so reading only `Anteroom.log` misses errors. They show
   live marketplace failures no sandbox can reproduce (on 2026-11-15 a
   Mercari HTTP 400 on every delist, #1539). Quote only the error, never
   buyer or listing details. `ebay eligible_items failed: Reconnect eBay`
   every 15 minutes means the seller's eBay sign-in expired: list it once
   under **Needs the seller**, not as a finding (2026-11-17). Unset
   any leftover `ANTEROOM_PORT` / `ANTEROOM_SANDBOX` from that run before
   starting `./sandbox.sh --hosted` (hosted defaults to 4320; an inherited
   `4321` makes it fail to bind).
6. One core journey on each surface: create a draft, add photos, generate,
   edit a field, save, reopen, and try to publish (it must be refused).
   `node docs/audit/journey.mjs <local|hosted> <desktop|phone> <out-dir>` runs
   it on web against the running sandbox. It prints one JSON line (edit kept,
   publish statuses, Bob's isolation on hosted, page errors) and saves a
   screenshot per step. Run it from a worktree with `anteroom/node_modules`
   installed. For sandboxes on other ports, set `AUDIT_LOCAL_API`,
   `AUDIT_LOCAL_UI`, `AUDIT_HOSTED_API` or `AUDIT_HOSTED_UI` to the port
   number; `AUDIT_BROWSER=webkit` runs it in WebKit (phone browser tests run
   there). It refuses port 4318 and any server that doesn't report itself as a
   sandbox. Fix the script when the UI changes, in the same PR as the
   change if you can. Drive by hand only what it doesn't cover. Surfaces:
   - local web (`./sandbox.sh`, UI 5174) at desktop and phone sizes. If the
     browser tools cannot connect, drive it with a Playwright script kept
     outside `e2e/` (a running suite would pick it up) and its own config;
     `e2e/fixtures.ts` shows the selectors. On a phone the editor stages
     photos in the composer and its send button starts generation.
     Wait for generation to finish (the chat says "Listing generated." and
     nothing is still filling) before editing: an edit made while it is still
     saving gets "Edits not saved: This listing changed", which is the
     stale-edit guard working. Check for that banner before a reload, because
     a scripted reload skips the unsaved-edits prompt and drops the edit.
     The sandbox's fake model can't answer the marketplace field fill, so
     "The agent returned an unreadable marketplace field response" in the
     chat is expected there. Find the New listing button with an exact name:
     a blank "New Listing" draft's row menu also matches it. After a reload
     the editor's fields are empty until the listing loads, so poll the Title
     box for the edited value before calling the edit lost, and confirm with
     `GET /api/conversations/<id>/listing`. The journey reports
     `listingPhotos`: 3 is expected; 0 on a phone is #1517. On a phone the first
     `input[type=file]` on the page is the chat composer's (6 images at
     most), not the photo tray's;
   - hosted web (`./sandbox.sh --hosted`, UI 5175, API 4320, sign in as
     `alice@sandbox.test` / `sandbox`). On a phone a new draft opens on its
     Listing tab; switch to the chat tab before staging photos in the
     composer. Since #2078 that tab is named **Ant** (the `Listing views`
     tab list), not Chat; the journey's old `Chat` click did nothing and the
     hosted phone journey timed out (2026-11-25).
     Hosted API calls need a bearer token: a `fetch` from the page has none
     and gets 401. Get one with `POST /local/auth/v1/token?grant_type=password`
     and the same email and password, then call the publish routes at
     `/api/conversations/<id>/native-marketplaces/<m>/list|update` and
     `/marketplace-listings/delist` (403 expected). Sign in as
     `bob@sandbox.test` the same way to check he gets 404 on Alice's draft;
   - iPhone in the Simulator against the hosted sandbox, driven with the T3
     device tools (`device_list`, `device_open`, `device_screenshot`), never
     raw `simctl` input. If `device_list` reports `simctl` missing even when
     `xcode-select -p` points at Xcode.app, record the hand-driven Simulator
     journey as **not run** with that error, and ask the seller to fix the
     device hub. Run the scripted iPhone journey instead:
     `ANTEROOM_TEST_ONLY=AnteroomUITests/CoreFlowSandboxTests ANTEROOM_TEST_RESULTS=<out>/iphone.xcresult ./anteroom-ios/test-sandbox.sh`,
     then export its screenshots with
     `xcrun xcresulttool export attachments --path <out>/iphone.xcresult --output-path <out>/iphone`
     and link them in the report.

## New features

For each PR merged since the last run:

- Read the PR, its changelog note and its diff. Work out which platforms the
  feature exists on (web, hosted web, iPhone, Mac app).
- Test it in the sandbox on each of those platforms, including at phone size
  for web. Try the edge cases the PR names, and empty, error and cancel paths.
- If the feature should exist on a platform and does not (check
  `docs/iphone-parity.md` and `docs/cloud-parity.md`), report the gap.
- If the PR added no e2e test and the behavior can be tested in Playwright or
  XCUITest, add one in a PR.
- Add a line for it under **Feature checks** if it needs ongoing checking that
  CI does not cover.

## Rotation

One deep area per day. Cover it on every platform it exists on. Read the
code under each path before testing so you test what is there, not what this
list remembers.

| Day | Area | Where to look |
|---|---|---|
| Monday | Listing editor, every marketplace tab (the list is `FORM_ORDER` in `src/components/editorTabs.ts`), category selection, item details, variations. Neither sandbox can load eBay's category fields once a listing has a category (they come from eBay's API), so the eBay tab shows "could not be loaded" there; record eBay item specifics and variations as **not run** until the sandbox seeds them. Mercari's Shipping label shows "Choices unavailable" in both sandboxes: its choices come from Mercari's live shipping quote | `src/components/ListingEditor.tsx`, `NativeInventoryEditor.tsx`, `editorTabs.ts`, `anteroom-ios/Sources/Editor/` |
| Tuesday | Bulk actions (edit, copy, delete, price drop, regenerate, upload), templates, inventory filters and search, import. Closing any bulk dialog, Cancel included, leaves selection mode, so select again before the next dialog. Hosted web has no bulk Marketplaces button. Use drafts with a price and photos (the journey's `Audit edit` drafts) as sources: on a blank draft Regenerate is disabled and Mark down has no price to drop. Carry each action through to its result (copy, then mark down, edit and delete the copies) on local and hosted, and confirm each through the API: only opening and cancelling the dialogs missed a hosted delete that failed on every edited draft (#1593, 2026-11-17). Import reads a live marketplace, so record it as **not run** | `src/components/Bulk*`, `ListingTemplatesDialog.tsx`, `anteroom-ios/Sources/Bulk/`, `Templates/`, `Inventory/` |
| Wednesday | Photos: upload, drop, reorder, crop and edit, thumbnails, camera on iPhone, measurements from ruler photos | `src/components/Photo*`, `anteroom-ios/Sources/Photos/` |
| Thursday | Assistant and listing chat, automations, suggestions, similar items, previous versions and history | `src/components/Assistant*`, `Automations*`, `ListingHistory.tsx`, `anteroom-ios/Sources/Assistant/`, `Automations/`, `History/` |
| Friday | Settings, providers, labels, sign-in, sign-up, password reset, account menu, analytics, sales records, mark sold; Mac app first run, backups and restore, migration of a database from the previous release | `src/components/SettingsPage.tsx`, `src/components/settings/`, `src/cloud/`, `anteroom-ios/Sources/Settings/`, `Session/`, `Analytics/`, `services/backups.py` |
| Saturday | Concurrency and speed: several sellers generating several drafts at once while navigating and typing. Record p50/p95 input and navigation latency and errors against the targets in `docs/responsiveness.md`. Run the hosted load test (`anteroom/README.md`, **Hosted load test**) with the sandbox log redirected to a file, then search that log for `QueuePool`, `Traceback` and `TaskStopped`. "Etsy isn't connected" tracebacks are expected there; lease-ended lines are expected only after the harness starts cancelling (`generate/cancel` in the log) | `e2e/concurrentGeneration.e2e.ts`, `scripts/hosted-load-test.py`, `docs/responsiveness.md` |
| Sunday | Safety sweep: every publish, delist, update, set-price push, bulk marketplace and automation-approval route without `confirm` and without named marketplaces must be refused. Saving a marketplace draft takes no `confirm` by design (`services/native_marketplaces.py`, `save_draft`): check instead that it names one draft-capable marketplace and can never publish. The sandbox answers 403 before any route checks `confirm`, so the confirm gate is proven by the pytest suite and by reading the code, not by sandbox calls; search for any code path where automation, retries, queues or bulk actions could reach them. Seller isolation: Alice and Bob never see each other's drafts or photos. Live updates and stale-edit protection between web and iPhone on the same draft | `routes/native_marketplaces.py`, `routes/marketplace_listings.py`, `routes/listing_commands.py` (set-price push), `cli/catalog.py` and `cli/execute.py` (the CLI's confirm gate), `docs/seller-isolation.md` |

### Friday: a database from the previous release

The installed app can only run through `smoke-packaged-sandbox.py`, which
deletes its data folder, so build the old database from source instead
(2026-11-27):

1. Pick the last release commit before the newest Alembic revision
   (`git log --first-parent -- anteroom/server/anteroom/migrations/versions`),
   then export it to a scratch folder: `git archive <sha> anteroom/server anteroom/data skills | tar -x -C <old>`.
   Without `anteroom/data/category-trees-seed.json.gz`, seeding fails with a 500.
2. Run its server with `ANTEROOM_SANDBOX=1`, a spare `ANTEROOM_PORT`, a temp
   `ANTEROOM_DATA_DIR`, and `PYTHONPATH=<old>/anteroom/server`. Then seed it with
   `python -m anteroom.sandbox_seed http://127.0.0.1:<port>`, setting the **same
   `ANTEROOM_DATA_DIR`** on the seed command. The seed module also writes to the
   database directly. Without that variable it falls back to the code's own
   `anteroom/data/`, which in a real checkout is the seller's folder.
3. Stop it. Copy the database with `sqlite3 <db> "VACUUM INTO '<new-dir>/anteroom.db'"`,
   then start `main` on `<new-dir>`. Check the listings are still served, the revision
   is the new head, and a `pre-migration` snapshot is in `backups/`.
4. Start the old server on the migrated copy: it must exit, saying the revision
   is unknown. Restore the snapshot with `ANTEROOM_DATA_DIR=<new-dir> ANTEROOM_PORT=<port> ./scripts/restore-db.sh <snapshot> --yes`.
   It must write a `pre-restore` snapshot first and bring back the old revision.

## Feature checks

Checks for specific features that CI does not cover yet. Each line says what
to check, on which platforms, and the date it was added. Remove a line once a
test in CI covers it.

- (none yet)

## Flaky tests

Tests that fail some runs and pass on rerun. Each line says the test, how it
fails and the likely cause. Fix one per run (see **Each run**), then delete
its line. Before calling a failure flaky, rerun it alone and check it fails in
code the PR didn't change. Reproduce a flaky Playwright test with
`--repeat-each 30` (one project with `--project desktop`), and record the
failure rate before and after the fix in its PR. For a focus or popover
flake, an init script that logs `focusin`/`focusout` with `new Error().stack`
names the code that moved focus.

- `CoreFlowSandboxTests.testGenerateFromTheEditorShowsASummary` at the
  `staticTexts.matching(...)` check after the reply: "Timed out while
  evaluating UI query" on GitHub's macOS runners (2026-11-10, 2026-11-11).
  Query a narrower element.
- `PolishScreenshotTests.testPolishedScreensInLightAndDark`: the Inventory
  list didn't appear within 30 s after a theme change, on CI (2026-11-11).
- `AssistantSandboxTests.testStarterQuestionIsAnsweredAndKept`: "The answer
  streams into the conversation" failed at `SandboxTests.swift:343` on two
  of three fix-branch `./check.sh --fast` runs that didn't touch the
  Assistant, then passed alone (2026-11-17). Likely a fixed wait on the
  streamed answer under load.
- `AutomationOffersSandboxTests.testOfferOverviewAndEvidenceWithAccessibilityText`:
  failed at `SandboxTests.swift:11` in `./check.sh --all` (2026-11-18). The
  "Automations" button was not found right after tapping More, so
  `openMorePage` waited for a "More" back button that wasn't there. It passed
  alone. Likely cause: `openMorePage` checks `isHittable` before the More list
  has rendered (slower at accessibility text sizes under load). Wait for the
  list or the destination before choosing the back-button branch.
- `e2e/photoReorder.e2e.ts` "photos on a marketplace form reorder by
  dragging" [desktop]: hit the 120 s test timeout before the order check,
  on two of four fix-branch `./check.sh` runs that did not touch photos;
  passed 6 of 6 alone (2026-11-14). Cause unknown; read the trace in
  `e2e/results` the next time it fails.

## Fixing bugs

Follow **How to Work on a Change** in `AGENTS.md` for each bug:

- State the root cause in one sentence, write a failing test, fix the root
  cause, run `./check.sh`, then open the PR from its own branch and worktree
  (`fix/audit-<short-name>`).
- UI fixes go to web and iPhone in the same PR.
- A PR that changes `anteroom/` adds `changelog.d/<branch-slug>.md`.
- Stay with each PR until CI is green or you have recorded why it is not.
- Do not open a PR for a guess. If you cannot find the root cause, report the
  bug with reproduction steps instead.
- Before opening a PR, check open PRs and issues for the same bug. Do not
  duplicate one.
- Apply `hold-merge` before marking a fix PR ready for review. Send it to
  the release coordinator for the [protected handoff](ci.md#protected-merge-and-release-handoff)
  only when all of these hold:
  - it has a test that failed before the fix and passes after, both runs
    recorded in the PR;
  - it changes nothing in publishing, delisting or marketplace actions
    (`routes/native_marketplaces.py`, `routes/marketplace_listings.py`,
    `anteroom-extension/background/`), in deploys or releases (`.github/`,
    `deploy/`, `fly.toml`), or in the database schema (`migrations/`, models);
  - `./check.sh` passed locally.

  Leave every other PR, including `Update daily audit instructions`, for the
  seller. Never merge by hand, never bypass a check.

## Report

File one issue per run, labelled `audit`, titled `Daily audit <YYYY-MM-DD>`,
and close the previous run's issue. Keep it to about a page: details live in
the finding issues and PRs.

**Findings.** Each bug that has no merged fix gets its own issue, labelled
`audit-finding`, titled with the symptom in the seller's words. It holds the
platform, steps, expected and actual results, root cause or best guess with
confidence, `file:line`, and a screenshot path. Before filing, search open
`audit-finding` issues and update the one that matches instead. A fix PR says
`Fixes #<n>` so merging closes it. The daily issue links findings; it doesn't
repeat them or carry them over.

The daily issue contains, in this order:

- **Decisions for the seller:** each open question as one line with the
  options and a recommendation, linked to its finding. Put these first; they
  are what blocks the most work.
- **Audited:** the `origin/main` commit SHA, the installed Mac app version, and
  the rotation area.
- **Summary:** passed, failed, not run, in one or two lines.
- **New findings** and **fixed today**: links, one line each.
- **New features tested**, with their PRs and results per platform.
- **Rotation:** what was checked and what it found, linked to findings.
- **Measurements** on Saturdays only: load, p50/p95, errors.
- **Not run**, with the reason.
- **Needs the seller:** things only the seller can do (extension form sweeps
  on a signed-in Chrome, real model quality with
  `scripts/evaluate-generation.py`, live Supabase and Fly checks, merging the
  PRs the merge rule leaves out).
- **PRs from this run** and their CI state.

## Keeping this file current

This file should get shorter as the test suites grow.

- **Add** a check when a merged feature needs ongoing checking, or when the
  audit found a bug that an instruction here would have caught sooner.
- **Remove** a check once a Playwright, XCUITest or pytest test in CI covers
  it: write that test first, in a PR, then delete the line.
- **Fix** any instruction that turned out wrong (a renamed path, a changed
  port, a command that no longer exists).
- Make these edits in a PR titled `Update daily audit instructions`, separate
  from bug fixes, and say in its description why each line changed.
