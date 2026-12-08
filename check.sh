#!/bin/bash
# Run the CI checks for what changed since origin/main (committed, staged,
# unstaged and untracked). Same commands as .github/workflows/ci.yml, and the
# same rule for which components a change touches
# (.github/scripts/changed-components.py). Checks that need a tool this
# machine lacks (uv, gitleaks) say so and are skipped; CI still runs them.
#
#   ./check.sh           checks for changed components, browser tests and the
#                        Postgres run of the backend suite included
#   ./check.sh --fast    skip the browser tests and the Postgres run
#   ./check.sh --all     every component, whatever changed
set -uo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

ALL=0
FAST=0
for arg in "$@"; do
  case "$arg" in
    --all) ALL=1 ;;
    --fast) FAST=1 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

BASE="$(git merge-base HEAD origin/main 2>/dev/null || echo HEAD)"
CHANGED="$( { git diff --name-only "$BASE"; git ls-files --others --exclude-standard; } | sort -u)"
export CHANGED

COMPONENTS="$(python3 .github/scripts/changed-components.py --stdin <<<"$CHANGED")" || exit 1
component() {
  [[ "$ALL" == "1" ]] || grep -qx "$1=true" <<<"$COMPONENTS"
}
changed() {
  [[ "$ALL" == "1" ]] || grep -qE "$1" <<<"$CHANGED"
}

PY="$ROOT/anteroom/.venv/bin/python"
[[ -x "$PY" ]] || PY="$(command -v python3)"
BIN="$(dirname "$PY")"

FAILED=()
SKIPPED=()
skip() {
  echo
  echo "== $1"
  echo "-- $1: SKIPPED ($2)"
  SKIPPED+=("$1: $2")
}
run() {
  local name="$1"
  shift
  echo
  echo "== $name"
  if (set -e; "$@"); then
    echo "-- $name: ok"
  else
    echo "-- $name: FAILED"
    FAILED+=("$name")
  fi
}

# The secrets scan reads the commits on this branch and the uncommitted
# changes; CI also scans its clean checkout. Local data folders are not scanned.
if command -v gitleaks >/dev/null 2>&1; then
  run "Secrets" bash -c "
    gitleaks git . --log-opts='$BASE..HEAD' --redact --no-banner
    gitleaks git . --pre-commit --redact --no-banner
    gitleaks git . --pre-commit --staged --redact --no-banner
  "
else
  skip "Secrets" "gitleaks is not installed: https://github.com/gitleaks/gitleaks#installing"
fi

# Same rule as CI's Changelog job, uncommitted notes included. It runs before
# the long suites: adding a missing note changes the head, so stop here first.
BEFORE_CHANGELOG=${#FAILED[@]}
run "Anteroom version and changelog" bash -c "'$PY' anteroom/scripts/check-version-sync.py && '$PY' anteroom/scripts/check-changelog.py --base '$BASE'"
if [[ ${#FAILED[@]} -gt $BEFORE_CHANGELOG ]]; then
  echo
  echo "Fix the version or release note above before running the other checks."
  exit 1
fi

if component frontend; then
  run "Anteroom frontend" bash -c "cd anteroom && npm run lint && npm run lint:cloud-runner && npm run knip && npm test && npm run build"
  run "Anteroom hosted build" bash -c "cd anteroom && ANTEROOM_HOSTED_BUILD=1 VITE_SUPABASE_URL=https://build-validation.supabase.co VITE_SUPABASE_PUBLISHABLE_KEY=public-build-validation ./node_modules/.bin/vite build"
fi

# Backend tests also inspect frontend, extension and skill sources. The shared
# selector retains those dependencies without rebuilding an unchanged frontend.
if component backend; then
  # The cloud marketplace runner tests start its Node script, which needs its
  # own packages (CI's "Install cloud runner dependencies" step).
  run "Anteroom cloud runner dependencies" bash -c "
    cd anteroom/server/anteroom/cloud_runner || exit 1
    # npm ls accepts a missing optional native binding.
    if ! npm ls --all >/dev/null 2>&1 || ! node -e \"require('impit')\" >/dev/null 2>&1; then
      npm ci --include=optional --no-audit --no-fund && node -e \"require('impit')\"
    fi
  "
  run "Anteroom cloud runner" bash -c "
    if [[ -x anteroom/node_modules/.bin/oxlint ]]; then
      (cd anteroom && npm run lint:cloud-runner)
    fi
    node --test anteroom/server/anteroom/cloud_runner/*.test.cjs
  "
  # Browser ports isolate the later live sandboxes, not the in-process backend
  # fixtures, which exercise the app's normal configured loopback origins.
  run "Anteroom backend" bash -c "cd anteroom && ANTEROOM_DATA_DIR=\$(mktemp -d) env -u ANTEROOM_PORT -u ANTEROOM_WEB_PORT '$PY' -m pytest -q -n auto"
  if [[ "$FAST" == "1" ]]; then
    skip "Anteroom backend on Postgres" "--fast"
  elif [[ -n "${ANTEROOM_TEST_DATABASE_URL:-}" ]]; then
    run "Anteroom backend on Postgres" bash -c "cd anteroom && ANTEROOM_DATA_DIR=\$(mktemp -d) env -u ANTEROOM_PORT -u ANTEROOM_WEB_PORT '$PY' -m pytest -q -n auto"
  else
    # pgserver (a dev dependency) runs a private Postgres 16 for the run.
    run "Anteroom backend on Postgres" bash -c "cd anteroom && '$PY' - <<'PY'
import os, signal, subprocess, sys, tempfile
from pathlib import Path
from pgserver.postgres_server import get_server
def terminate(signum, frame):
    raise SystemExit(128 + signum)
signal.signal(signal.SIGTERM, terminate)
with tempfile.TemporaryDirectory(prefix='anteroom-check-postgres-') as root:
    server = get_server(Path(root) / 'postgres', cleanup_mode='delete')
    try:
        env = {key: value for key, value in os.environ.items() if key not in ('ANTEROOM_PORT', 'ANTEROOM_WEB_PORT')}
        env.update(ANTEROOM_TEST_DATABASE_URL=server.get_uri(), ANTEROOM_DATA_DIR=str(Path(root) / 'data'))
        sys.exit(subprocess.call([sys.executable, '-m', 'pytest', '-q', '-n', 'auto'], env=env))
    finally:
        # pgserver's atexit hook runs too late: stop/wait before removing root.
        server.cleanup()
PY"
  fi
fi

if component health; then
  run "Anteroom code health" bash -c "cd anteroom && '$PY' -m ruff check server && '$PY' -m ruff format --check server/anteroom/domain && '$BIN/lint-imports' && '$PY' scripts/check-dead-code.py && '$PY' scripts/check-design.py"
  run "Anteroom types" bash -c "cd anteroom && CI=true '$PY' -m basedpyright"
  if component source_contracts && ! component backend; then
    run "Anteroom source contract tests" bash -c "cd anteroom && ANTEROOM_DATA_DIR=\$(mktemp -d) env -u ANTEROOM_PORT -u ANTEROOM_WEB_PORT '$PY' -m pytest -q \$('$PY' ../.github/scripts/source-contract-tests.py)"
  fi
fi

if component audit; then
  if command -v uv >/dev/null 2>&1; then
    run "Anteroom Python lock and audit" bash -c "
      cd anteroom && uv lock --check
      locked=\$(mktemp)
      uv export --frozen --no-emit-project --all-extras --all-groups --format requirements-txt --hashes --quiet --output-file \"\$locked\"
      '$PY' -m pip_audit --disable-pip --require-hashes -r \"\$locked\"
    "
  else
    skip "Anteroom Python lock and audit" "uv is not installed: https://docs.astral.sh/uv/getting-started/installation/"
  fi
fi

if component browser; then
  if [[ "$FAST" == "0" ]]; then
    run "Anteroom browser tests (sandbox)" bash -c "cd anteroom && node scripts/check-bridge-network.mjs && node scripts/check-bridge-connection.mjs && output=\$(mktemp -d) && bash scripts/check-browser-shards.sh \"\$output\" --serial"
    run "Anteroom browser tests (hosted)" bash -c "cd anteroom && npm run e2e:hosted"
  else
    skip "Anteroom browser tests" "--fast"
  fi
fi

if changed '^(anteroom-ios|contracts)/'; then
  if [[ "$(uname)" == "Darwin" ]]; then
    run "iPhone model checks" ./anteroom-ios/tools/test-models.sh
    run "iPhone sandbox UI tests" ./anteroom-ios/test-sandbox.sh
  else
    echo "iPhone checks require macOS and run in CI; unavailable on this machine."
  fi
fi

if component extension; then
  run "Extension" bash -c "
    anteroom/node_modules/.bin/oxlint -c anteroom-extension/.oxlintrc.json --deny-warnings anteroom-extension
    anteroom/node_modules/.bin/tsc --noEmit -p anteroom-extension/tsconfig.json
    { git ls-files 'anteroom-extension/*.js'; git ls-files --others --exclude-standard 'anteroom-extension/*.js'; } | sort -u | grep -F -x -f <(printf '%s\n' \"\$CHANGED\") | xargs -r -n1 node --check
    node --test 'anteroom-extension/tests/*.test.js'
    '$PY' -m json.tool anteroom-extension/manifest.json >/dev/null
    '$PY' -m json.tool anteroom-extension/sample-listing.json >/dev/null
    node anteroom-extension/tools/version-bump/check.js '$BASE'
  "
fi

if component relay; then
  run "Webhook relay" bash -c "
    cd webhook-relay
    { { [[ -x node_modules/.bin/vitest ]] && npm ls --all --include=dev >/dev/null 2>&1; } || npm ci --include=dev; }
    if [[ -x ../anteroom/node_modules/.bin/oxlint && -x ../anteroom/node_modules/.bin/tsc ]]; then
      npm run lint && npm run typecheck
    fi
    npm test
  "
fi

if changed '^skills/'; then
  run "Skills" bash -c "
    test -f skills/list-this/SKILL.md
    for f in skills/list-this/references/*.json; do
      '$PY' -m json.tool \"\$f\" >/dev/null || exit 1
    done
  "
fi

echo
if [[ ${#SKIPPED[@]} -gt 0 ]]; then
  printf 'Skipped: %s\n' "${SKIPPED[@]}"
fi
if [[ ${#FAILED[@]} -gt 0 ]]; then
  printf 'Failed: %s\n' "${FAILED[@]}"
  exit 1
fi
echo "All checks passed."
