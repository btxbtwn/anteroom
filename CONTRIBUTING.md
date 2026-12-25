# Contributing

This monorepo holds Anteroom (hosted web app, Mac app and iPhone app), the Bridge Chrome extension, the webhook relay and the listing skills. See [`README.md`](README.md) for the layout. Product rules live in [`AGENTS.md`](AGENTS.md).

## Working on a change

1. Use a branch. Keep unrelated work out of the same PR.
2. Keep each PR to one change. A change that spans components (for example a hosted API field and the iPhone app that reads it) belongs in one PR when splitting it would break a client.
3. Touching `anteroom/`? Add a note, `changelog.d/<branch-slug>.md`, with a bullet describing the change for sellers (see [`changelog.d/README.md`](changelog.d/README.md)). Do not bump `anteroom/VERSION` or edit [`CHANGELOG.md`](CHANGELOG.md): after merge, the Version workflow bumps the version and moves the note into `CHANGELOG.md`, which Anteroom shows under Settings → General → About → What's new. CI's Changelog job rejects pull requests that edit either file.
4. Try the change in `./sandbox.sh`: Anteroom offline on sample data, with a fake AI provider, and publishing refused.
5. Run `./check.sh`: the same checks as CI for the paths you touched, browser tests included.
6. Open a pull request with the template checklist completed.

The full loop (diagnose, reproduce as a failing test, fix, verify) and the rules for refactors are in [`AGENTS.md`](AGENTS.md) under **How to Work on a Change**.

## Checks

For Python-only checks in a fresh worktree, use `uv` from the repository root.
This creates a local environment with the locked development dependencies.
You can run a focused test without installing frontend packages or building the Mac app.

```sh
(
  cd anteroom &&
  uv sync --locked --extra dev --python 3.12 &&
  .venv/bin/python -m pytest -q server/tests/test_size_spelling.py
)
```

Replace the example test path with the file you need. Reuse that worktree’s
`anteroom/.venv` for subsequent checks. Repeat the sync after dependency changes.

| Path | Command |
|---|---|
| `anteroom/` frontend | `cd anteroom && npm ci && npm run lint && npm run knip && npm test && npm run build` |
| `anteroom/` backend | `cd anteroom && .venv/bin/python -m ruff check server && .venv/bin/python -m pytest -q -n auto` |
| `anteroom/` in a browser | `cd anteroom && npm run e2e && npm run e2e:hosted` (desktop and phone, against the sandboxes) |
| `anteroom-ios/` (macOS only) | `cd anteroom-ios && xcodegen`, then `./test-sandbox.sh`; Xcode Cloud builds and runs `AnteroomCloud` unit tests (see [`docs/xcode-cloud.md`](docs/xcode-cloud.md)) |
| `webhook-relay/` | `cd webhook-relay && npm ci && npm test` |
| `anteroom-extension/` | `anteroom/node_modules/.bin/oxlint -c anteroom-extension/.oxlintrc.json --deny-warnings anteroom-extension`; `node --check` on changed JS files; `node --test 'anteroom-extension/tests/*.test.js'`; `python -m json.tool anteroom-extension/manifest.json` |
| `skills/list-this/` | Confirm `SKILL.md` and reference JSON still parse |
| `changelog.d/` notes | `python anteroom/scripts/check-changelog.py` |
| Shared API contract (`contracts/`, generated client models) | `python anteroom/scripts/api-contract.py --check` (also run by the backend suite) |
| Agent verification tools (`code-proof` / Lean 4 Breeze, `checker`, `eval-hillclimb`, `verify`) | `./scripts/setup-agent-tools.sh` (one-time per machine; installs pinned `code-proof` skill and Lean 4 and links repo skills under `scripts/agent-skills/`) |
| Diff-aware verification planner | `python3 scripts/verify_change.py` (`--markdown` for PR evidence checklist; `python3 scripts/test_verify_change.py`) |
| Eval hillclimb harness | `python3 scripts/test_eval_hillclimb.py`; workflow in [`docs/evals.md`](docs/evals.md) |

CI on every pull request and push to `main` runs these jobs and a secret scan (Xcode Cloud runs the iPhone build and unit tests separately). Merging to `main` releases: it bumps the version when `changelog.d/` notes are present, builds the macOS app, migrates and deploys the hosted API to production, and submits a new Bridge version to the Chrome Web Store when `anteroom-extension/` changed. iPhone TestFlight uploads are started manually in Xcode Cloud after local simulator verification (see [`docs/xcode-cloud.md`](docs/xcode-cloud.md)). Ready PRs targeting `main` auto-merge once linked-issue and required CI checks pass; keep unfinished work as a draft PR.

## Verification across agent tools

In a trusted clone, install [gitleaks](https://github.com/gitleaks/gitleaks#installing) and run `./setup.sh`. Existing clones get the Git pre-push hook from `./check.sh` or `./scripts/setup-agent-tools.sh`. To install just the hook, run `./scripts/setup-agent-tools.sh --pre-push`. Cloning or pulling alone cannot run a repository hook.

- Every worktree shares the hook. It rejects direct pushes to `main`, including deletions, and scans each outgoing commit range with gitleaks. For a new branch or tag, it compares against the common ancestor with `origin/main`. For updates it uses the previous remote tip. Fetch missing history first. Uncommitted edits stay out of the scan.
- The installer sets the clone's `core.hooksPath` and links existing executable hooks. It stops on relative hook paths, conflicting pre-push hooks or local modifications. Resolve the conflict with the maintainer before continuing. Global settings stay unchanged.
- For agents that support a completion command, use `./check.sh --fast` from the repository root. A nonzero exit requires repair and a rerun or a clear report of the blocker. Run `./check.sh` before a PR. Share unfinished work as a draft and list any failing checks. GitHub runs quick checks on the PR and the full selected suite when the PR queues. Required CI must pass before merge.

### Isolated offline tasks

Use Docker on macOS or Linux to run a worker, acceptance check and review command against the committed files at HEAD. Start with the smallest task and write its acceptance criteria before the worker runs. For example, this smoke test adds a temporary file only inside a disposable volume.

```bash
python3 scripts/agent_task.py --prepare
patch=$(mktemp)
python3 scripts/agent_task.py \
  --worker 'echo verified > task-result' \
  --check 'test "$(cat task-result)" = verified' \
  --review 'grep -qx "+verified"' > "$patch" &&
git apply --check -p2 "$patch"
```

Preparation downloads the pinned helper image. Supply `--image` for a trusted local image with your offline tools and `/bin/sh`. Give each independent task its own invocation and output file. Each stage gets a fresh container with no network, host mounts, Git history, inherited shell secrets or Docker socket. Only the worker can write the task files. The check and reviewer see the result read-only. Review reads a binary-capable Git diff on stdin. Each command must return zero. The default deadline is 300 seconds per stage, adjustable with `--timeout`.

A failure releases no patch. On success inspect the patch before applying it with `git apply -p2`, then run the repository checks. Keep credentials out of commands, images and tracked files. Use a trusted review command and a separate fresh-context reviewer for the pre-PR review in [AGENTS.md](AGENTS.md). The example checks one line and does not perform a semantic review. Only commands launched through this runner are isolated. It cannot sandbox your surrounding agent or authorize a push or deployment.

## Invariants

The product and security invariants (marketplace actions only on the seller's explicit, per-marketplace confirmation; seller isolation; where secrets live; loopback binding on the Mac; approved cloud services) are in [`AGENTS.md`](AGENTS.md) under **Security and Product Invariants**, and are not repeated here. Keep listing rules in `skills/`; do not copy them into the extension or the apps.
