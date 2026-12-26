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

# Existing clones get the shared hook on their first local verification.
if [[ -z "${CI:-}" ]] && git ls-files --error-unmatch scripts/pre-push >/dev/null 2>&1; then
  ./scripts/setup-agent-tools.sh --pre-push || exit 1
fi

VERIFIED_TREE=""
if [[ -f scripts/verify_change.py ]]; then
  VERIFIED_TREE="$(python3 scripts/verify_change.py --tree-id)" || exit 1
fi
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
# A Git worktree shares hooks, but has its own Python and Node dependencies.
if [[ ! -x "$PY" ]] && { component backend || component health || component audit; }; then
  echo "Missing anteroom/.venv/bin/python. Run ./setup.sh in this worktree before checking." >&2
fi
if [[ ! -x anteroom/node_modules/.bin/vite ]] && component frontend; then
  echo "Missing frontend dependencies. Run ./setup.sh in this worktree before checking." >&2
fi
USING_VENV=1
if [[ ! -x "$PY" ]]; then
  PY="$(command -v python3)"
  USING_VENV=0
fi
BIN="$(dirname "$PY")"

host_memory_gb() {
  if [[ -n "${ANTEROOM_HOST_MEM_GB:-}" ]]; then
    echo "$ANTEROOM_HOST_MEM_GB"
    return
  fi
  if [[ "$(uname)" == "Darwin" ]] && command -v sysctl >/dev/null 2>&1; then
    local bytes
    bytes="$(sysctl -n hw.memsize 2>/dev/null || echo 0)"
    echo $(( bytes / 1073741824 ))
    return
  fi
  if [[ -r /proc/meminfo ]]; then
    awk '/^MemTotal:/ { printf "%d\n", $2 / 1048576; exit }' /proc/meminfo
    return
  fi
  echo 0
}

HOST_MEM_GB="$(host_memory_gb)"
if [[ -n "${ANTEROOM_CHECK_WORKERS:-}" ]]; then
  PYTEST_WORKERS="$ANTEROOM_CHECK_WORKERS"
elif (( HOST_MEM_GB > 0 && HOST_MEM_GB <= 8 )); then
  PYTEST_WORKERS="2"
elif (( HOST_MEM_GB > 0 && HOST_MEM_GB <= 16 )); then
  PYTEST_WORKERS="4"
else
  PYTEST_WORKERS="auto"
fi

if [[ -n "${ANTEROOM_VITEST_WORKERS:-}" ]]; then
  VITEST_WORKERS="$ANTEROOM_VITEST_WORKERS"
elif (( HOST_MEM_GB > 0 && HOST_MEM_GB <= 8 )); then
  VITEST_WORKERS="2"
elif (( HOST_MEM_GB > 0 && HOST_MEM_GB <= 16 )); then
  VITEST_WORKERS="4"
else
  VITEST_WORKERS=""
fi

if [[ "${ANTEROOM_CHECK_SERIAL:-}" == "1" ]]; then
  LOW_MEM_MODE=1
elif [[ "${ANTEROOM_CHECK_SERIAL:-}" == "0" ]]; then
  LOW_MEM_MODE=0
elif (( HOST_MEM_GB > 0 && HOST_MEM_GB <= 8 )); then
  LOW_MEM_MODE=1
else
  LOW_MEM_MODE=0
fi

NODE_HEAP_MB=""
if [[ "$LOW_MEM_MODE" == "1" && "${NODE_OPTIONS:-}" != *"--max-old-space-size"* ]]; then
  NODE_HEAP_MB="2048"
  export NODE_OPTIONS="${NODE_OPTIONS:+${NODE_OPTIONS} }--max-old-space-size=${NODE_HEAP_MB}"
fi

if [[ "${ANTEROOM_CHECK_PRINT_PLAN:-}" == "1" ]]; then
  printf 'HOST_MEM_GB=%s\nPYTEST_WORKERS=%s\nVITEST_WORKERS=%s\nLOW_MEM_MODE=%s\nNODE_HEAP_MB=%s\n' \
    "$HOST_MEM_GB" "$PYTEST_WORKERS" "$VITEST_WORKERS" "$LOW_MEM_MODE" "$NODE_HEAP_MB"
  exit 0
fi

export PYTEST_WORKERS VITEST_WORKERS LOW_MEM_MODE
echo "Check profile: host_ram=${HOST_MEM_GB}GB pytest=-n${PYTEST_WORKERS} vitest=${VITEST_WORKERS:-auto} low_mem=${LOW_MEM_MODE}"
if [[ "$USING_VENV" == "0" ]]; then
  echo "Warning: anteroom/.venv/bin/python not found; falling back to $PY. Run ./anteroom/scripts/setup.sh if Python checks fail." >&2
fi

FAILED=()
SKIPPED=()
BG_LOGS="$(mktemp -d)" || exit 1
trap 'rm -rf "$BG_LOGS"' EXIT
BG_NAMES=()
BG_PIDS=()
BG_FILES=()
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
run_bg() {
  local name="$1"
  shift
  if [[ "${LOW_MEM_MODE:-0}" == "1" ]]; then
    local before="${#FAILED[@]}"
    run "$name" "$@"
    if [[ "$name" == "Anteroom frontend" && ${#FAILED[@]} -eq $before && -f "$ROOT/anteroom/dist/index.html" ]]; then
      export FRONTEND_BUILT_DIST=1
    fi
    return
  fi
  local idx="${#BG_PIDS[@]}"
  local log="$BG_LOGS/$idx.log"
  (set -e; "$@") >"$log" 2>&1 &
  BG_NAMES+=("$name")
  BG_PIDS+=("$!")
  BG_FILES+=("$log")
}
wait_bg() {
  local i name pid log rc
  for ((i = 0; i < ${#BG_PIDS[@]}; i++)); do
    name="${BG_NAMES[$i]}"
    pid="${BG_PIDS[$i]}"
    log="${BG_FILES[$i]}"
    rc=0
    wait "$pid" || rc=$?
    echo
    echo "== $name"
    cat "$log"
    if [[ "$rc" -eq 0 ]]; then
      echo "-- $name: ok"
      if [[ "$name" == "Anteroom frontend" && -f "$ROOT/anteroom/dist/index.html" ]]; then
        export FRONTEND_BUILT_DIST=1
      fi
    else
      echo "-- $name: FAILED"
      FAILED+=("$name")
    fi
  done
  BG_NAMES=()
  BG_PIDS=()
  BG_FILES=()
}

# The secrets scan reads the commits on this branch and the uncommitted
# changes; CI also scans its clean checkout. Local data folders are not scanned.
if command -v gitleaks >/dev/null 2>&1; then
  run "Secrets" bash -ec "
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

FRONTEND_BUILT_DIST=0
export FRONTEND_BUILT_DIST
if component frontend; then
  run_bg "Anteroom frontend" bash -c '
    cd anteroom
    logs=$(mktemp -d)
    trap "rm -rf \"$logs\"" EXIT
    test_cmd=(npm test)
    if [[ -n "${VITEST_WORKERS:-}" ]]; then
      test_cmd=(npm test -- --maxWorkers="$VITEST_WORKERS")
    fi
    run_wave() {
      local failed=0 pair name pid rc
      for pair in "$@"; do
        name="${pair%%:*}"; pid="${pair#*:}"; rc=0
        wait "$pid" || rc=$?
        if [[ "$rc" -ne 0 ]]; then
          echo "--- frontend:$name FAILED (exit $rc) ---" >&2
          cat "$logs/$name.log" >&2
          failed=1
        fi
      done
      return "$failed"
    }
    if [[ "${LOW_MEM_MODE:-0}" == "1" ]]; then
      # Wave 1: lightweight static checks in parallel.
      npm run lint >"$logs/lint.log" 2>&1 & p_lint=$!
      npm run lint:cloud-runner >"$logs/lint-cloud-runner.log" 2>&1 & p_lint_cloud=$!
      npm run knip >"$logs/knip.log" 2>&1 & p_knip=$!
      failed=0
      run_wave "lint:$p_lint" "lint-cloud-runner:$p_lint_cloud" "knip:$p_knip" || failed=1
      # Wave 2: memory-heavy V8 tasks sequentially so parallel worktrees do not thrash swap.
      "${test_cmd[@]}" >"$logs/test.log" 2>&1 || { echo "--- frontend:test FAILED ---" >&2; cat "$logs/test.log" >&2; failed=1; }
      VITE_CACHE_DIR="$logs/vite-desktop" VITE_OUT_DIR=dist npm run build >"$logs/build.log" 2>&1 || { echo "--- frontend:build FAILED ---" >&2; cat "$logs/build.log" >&2; failed=1; }
      ANTEROOM_HOSTED_BUILD=1 VITE_SUPABASE_URL=https://build-validation.supabase.co VITE_SUPABASE_PUBLISHABLE_KEY=public-build-validation VITE_CACHE_DIR="$logs/vite-hosted" VITE_OUT_DIR="$logs/dist-hosted" ./node_modules/.bin/vite build >"$logs/hosted.log" 2>&1 || { echo "--- frontend:hosted FAILED ---" >&2; cat "$logs/hosted.log" >&2; failed=1; }
      exit "$failed"
    else
      npm run lint >"$logs/lint.log" 2>&1 & p_lint=$!
      npm run lint:cloud-runner >"$logs/lint-cloud-runner.log" 2>&1 & p_lint_cloud=$!
      npm run knip >"$logs/knip.log" 2>&1 & p_knip=$!
      "${test_cmd[@]}" >"$logs/test.log" 2>&1 & p_test=$!
      VITE_CACHE_DIR="$logs/vite-desktop" VITE_OUT_DIR=dist npm run build >"$logs/build.log" 2>&1 & p_build=$!
      ANTEROOM_HOSTED_BUILD=1 VITE_SUPABASE_URL=https://build-validation.supabase.co VITE_SUPABASE_PUBLISHABLE_KEY=public-build-validation VITE_CACHE_DIR="$logs/vite-hosted" VITE_OUT_DIR="$logs/dist-hosted" ./node_modules/.bin/vite build >"$logs/hosted.log" 2>&1 & p_hosted=$!
      run_wave "lint:$p_lint" "lint-cloud-runner:$p_lint_cloud" "knip:$p_knip" "test:$p_test" "build:$p_build" "hosted:$p_hosted"
    fi
  '
fi

# Backend tests also inspect frontend, extension and skill sources. The shared
# selector retains those dependencies without rebuilding an unchanged frontend.
run_backend_checks() {
  # The cloud marketplace runner tests start its Node script, which needs its
  # own packages (CI's "Install cloud runner dependencies" step).
  run "Anteroom cloud runner dependencies" bash -c "
    cd anteroom/server/anteroom/cloud_runner || exit 1
    # npm ls accepts a missing optional native binding.
    if ! npm ls --all >/dev/null 2>&1 || ! node -e \"require('impit')\" >/dev/null 2>&1; then
      npm ci --include=optional --no-audit --no-fund && node -e \"require('impit')\"
    fi
  "
  run_bg "Anteroom cloud runner" bash -c "
    if [[ -x anteroom/node_modules/.bin/oxlint ]]; then
      (cd anteroom && npm run lint:cloud-runner)
    fi
    node --test anteroom/server/anteroom/cloud_runner/*.test.cjs
  "
  # Browser ports isolate the later live sandboxes, not the in-process backend
  # fixtures, which exercise the app's normal configured loopback origins.
  run "Anteroom backend" bash -c "cd anteroom && ANTEROOM_DATA_DIR=\$(mktemp -d) env -u ANTEROOM_PORT -u ANTEROOM_WEB_PORT '$PY' -m pytest -q -n '$PYTEST_WORKERS'"
  if [[ "$FAST" == "1" ]]; then
    skip "Anteroom backend on Postgres" "--fast"
  elif [[ -n "${ANTEROOM_TEST_DATABASE_URL:-}" ]]; then
    run "Anteroom backend on Postgres" bash -c "cd anteroom && ANTEROOM_DATA_DIR=\$(mktemp -d) env -u ANTEROOM_PORT -u ANTEROOM_WEB_PORT '$PY' -m pytest -q -n '$PYTEST_WORKERS'"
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
    pgdir = Path(root) / 'postgres'
    server = get_server(pgdir, cleanup_mode='delete')
    try:
        if (pgdir / 'PG_VERSION').exists():
            import psycopg
            from sqlalchemy.engine import make_url
            admin = make_url(server.get_uri()).set(drivername='postgresql').render_as_string(hide_password=False)
            with psycopg.connect(admin, autocommit=True) as conn:
                for guc in ('fsync = off', 'synchronous_commit = off', 'full_page_writes = off',
                            'autovacuum = off', 'checkpoint_timeout = 3600', 'max_wal_size = 4096'):
                    conn.execute(f'ALTER SYSTEM SET {guc}')
                conn.execute('SELECT pg_reload_conf()')
        env = {key: value for key, value in os.environ.items() if key not in ('ANTEROOM_PORT', 'ANTEROOM_WEB_PORT')}
        env.update(ANTEROOM_TEST_DATABASE_URL=server.get_uri(), ANTEROOM_DATA_DIR=str(Path(root) / 'data'))
        workers = os.environ.get('PYTEST_WORKERS', 'auto')
        sys.exit(subprocess.call([sys.executable, '-m', 'pytest', '-q', '-n', workers], env=env))
    finally:
        # pgserver's atexit hook runs too late: stop/wait before removing root.
        server.cleanup()
PY"
  fi
}

if component health; then
  run_bg "Anteroom code health and types" bash -c "
    cd anteroom
    logs=\$(mktemp -d)
    trap 'rm -rf \"\$logs\"' EXIT
    '$PY' -m ruff check server >\"\$logs/ruff.log\" 2>&1 & p_ruff=\$!
    '$PY' -m ruff format --check server/anteroom/domain >\"\$logs/ruff-format.log\" 2>&1 & p_ruff_format=\$!
    '$BIN/lint-imports' >\"\$logs/layers.log\" 2>&1 & p_layers=\$!
    ('$PY' scripts/test_dead_code_scan.py && '$PY' scripts/check-dead-code.py) >\"\$logs/dead.log\" 2>&1 & p_dead=\$!
    '$PY' scripts/check-design.py >\"\$logs/design.log\" 2>&1 & p_design=\$!
    ('$PY' scripts/test_check_test_hygiene.py && '$PY' scripts/test_test_diagnose.py && '$PY' scripts/check-test-hygiene.py) >\"\$logs/test-hygiene.log\" 2>&1 & p_hygiene=\$!
    failed=0
    if [[ \"\${LOW_MEM_MODE:-0}\" == '1' ]]; then
      for pair in \"ruff:\$p_ruff\" \"ruff-format:\$p_ruff_format\" \"layers:\$p_layers\" \"dead:\$p_dead\" \"design:\$p_design\" \"test-hygiene:\$p_hygiene\"; do
        name=\"\${pair%%:*}\"; pid=\"\${pair#*:}\"; rc=0
        wait \"\$pid\" || rc=\$?
        if [[ \"\$rc\" -ne 0 ]]; then
          echo \"--- health:\$name FAILED (exit \$rc) ---\" >&2
          cat \"\$logs/\$name.log\" >&2
          failed=1
        fi
      done
      # Run basedpyright after Python analyzers release RAM on <=8 GB hosts.
      CI=true '$PY' -m basedpyright >\"\$logs/types.log\" 2>&1 || {
        echo '--- health:types FAILED ---' >&2
        cat \"\$logs/types.log\" >&2
        failed=1
      }
    else
      CI=true '$PY' -m basedpyright --threads >\"\$logs/types.log\" 2>&1 & p_types=\$!
      for pair in \"ruff:\$p_ruff\" \"ruff-format:\$p_ruff_format\" \"layers:\$p_layers\" \"dead:\$p_dead\" \"design:\$p_design\" \"test-hygiene:\$p_hygiene\" \"types:\$p_types\"; do
        name=\"\${pair%%:*}\"; pid=\"\${pair#*:}\"; rc=0
        wait \"\$pid\" || rc=\$?
        if [[ \"\$rc\" -ne 0 ]]; then
          echo \"--- health:\$name FAILED (exit \$rc) ---\" >&2
          cat \"\$logs/\$name.log\" >&2
          failed=1
        fi
      done
    fi
    exit \"\$failed\"
  "
  if component source_contracts && ! component backend; then
    run_bg "Anteroom source contract tests" bash -c "cd anteroom && ANTEROOM_DATA_DIR=\$(mktemp -d) env -u ANTEROOM_PORT -u ANTEROOM_WEB_PORT '$PY' -m pytest -q \$('$PY' ../.github/scripts/source-contract-tests.py)"
  fi
fi

if component backend; then
  run_backend_checks
fi

# Collect frontend, code health, and cloud runner before browser tests (which can reuse dist).
wait_bg

if component audit; then
  if command -v uv >/dev/null 2>&1; then
    run "Anteroom Python lock and audit" bash -c "
      cd anteroom && uv lock --check
      locked=\$(mktemp)
      uv export --frozen --no-emit-project --all-extras --all-groups --format requirements-txt --hashes --quiet --output-file \"\$locked\"
      # Temporary ignores for unpatched orjson==3.13.0 advisories (no upstream fix yet;
      # transitive dep of semble/vicinity used only for local catalog index files; tracked in #2899)
      # and unpatched pillow==13.0.0 ImageMath advisory (no PyPI release yet; ImageMath is unused;
      # tracked in #3231). Remove each once an upstream release is published.
      '$PY' -m pip_audit --disable-pip --require-hashes -r \"\$locked\" \
        --ignore-vuln PYSEC-2026-4403 \
        --ignore-vuln PYSEC-2026-4404 \
        --ignore-vuln PYSEC-2026-4405 \
        --ignore-vuln PYSEC-2026-4406 \
        --ignore-vuln CVE-2026-137940
    "
  else
    skip "Anteroom Python lock and audit" "uv is not installed: https://docs.astral.sh/uv/getting-started/installation/"
  fi
fi

if component browser; then
  if [[ "$FAST" == "0" ]]; then
    run "Anteroom browser tests (sandbox)" bash -c '
      cd anteroom
      logs=$(mktemp -d)
      output=$(mktemp -d)
      trap "rm -rf \"$logs\" \"$output\"" EXIT
      node scripts/check-bridge-network.mjs >"$logs/bridge-net.log" 2>&1 & p_net=$!
      node scripts/check-bridge-connection.mjs >"$logs/bridge-conn.log" 2>&1 & p_conn=$!
      pairs=("bridge-net:$p_net" "bridge-conn:$p_conn")
      if [[ "${FRONTEND_BUILT_DIST:-0}" != "1" || ! -f dist/index.html ]]; then
        ./node_modules/.bin/vite build >"$logs/vite.log" 2>&1 & p_vite=$!
        pairs+=("vite:$p_vite")
      fi
      failed=0
      for pair in "${pairs[@]}"; do
        name="${pair%%:*}"; pid="${pair#*:}"; rc=0
        wait "$pid" || rc=$?
        if [[ "$rc" -ne 0 ]]; then
          echo "--- sandbox-prep:$name FAILED (exit $rc) ---" >&2
          cat "$logs/$name.log" >&2
          failed=1
        fi
      done
      [[ "$failed" -eq 0 ]] || exit 1
      shard_args=()
      if [[ "${LOW_MEM_MODE:-0}" == "1" ]]; then
        shard_args=(--serial)
      fi
      ANTEROOM_SANDBOX_PREBUILT=1 bash scripts/check-browser-shards.sh "$output" "${shard_args[@]}"
    '
    run "Anteroom browser tests (hosted)" bash -c '
      cd anteroom
      logs=$(mktemp -d)
      trap "rm -rf \"$logs\"" EXIT
      if [[ "${LOW_MEM_MODE:-0}" == "1" ]]; then
        rc_d=0; rc_p=0
        ANTEROOM_PORT=4341 ANTEROOM_WEB_PORT=5195 PLAYWRIGHT_HOSTED_OUTPUT_DIR=e2e/results/hosted-desktop PLAYWRIGHT_HTML_OUTPUT_DIR=e2e/report/desktop VITE_CACHE_DIR="$logs/vite-desktop" npm run e2e:hosted -- --project=desktop >"$logs/desktop.log" 2>&1 || rc_d=$?
        if [[ "$rc_d" -ne 0 ]]; then echo "--- hosted:desktop FAILED ($rc_d) ---" >&2; cat "$logs/desktop.log" >&2; fi
        ANTEROOM_PORT=4343 ANTEROOM_WEB_PORT=5197 PLAYWRIGHT_HOSTED_OUTPUT_DIR=e2e/results/hosted-phone PLAYWRIGHT_HTML_OUTPUT_DIR=e2e/report/phone VITE_CACHE_DIR="$logs/vite-phone" npm run e2e:hosted -- --project=phone >"$logs/phone.log" 2>&1 || rc_p=$?
        if [[ "$rc_p" -ne 0 ]]; then echo "--- hosted:phone FAILED ($rc_p) ---" >&2; cat "$logs/phone.log" >&2; fi
        [[ "$rc_d" -eq 0 && "$rc_p" -eq 0 ]]
      else
        ANTEROOM_PORT=4341 ANTEROOM_WEB_PORT=5195 PLAYWRIGHT_HOSTED_OUTPUT_DIR=e2e/results/hosted-desktop PLAYWRIGHT_HTML_OUTPUT_DIR=e2e/report/desktop VITE_CACHE_DIR="$logs/vite-desktop" npm run e2e:hosted -- --project=desktop >"$logs/desktop.log" 2>&1 & p_desktop=$!
        ANTEROOM_PORT=4343 ANTEROOM_WEB_PORT=5197 PLAYWRIGHT_HOSTED_OUTPUT_DIR=e2e/results/hosted-phone PLAYWRIGHT_HTML_OUTPUT_DIR=e2e/report/phone VITE_CACHE_DIR="$logs/vite-phone" npm run e2e:hosted -- --project=phone >"$logs/phone.log" 2>&1 & p_phone=$!
        rc_d=0; rc_p=0
        wait "$p_desktop" || rc_d=$?
        wait "$p_phone" || rc_p=$?
        if [[ "$rc_d" -ne 0 ]]; then echo "--- hosted:desktop FAILED ($rc_d) ---" >&2; cat "$logs/desktop.log" >&2; fi
        if [[ "$rc_p" -ne 0 ]]; then echo "--- hosted:phone FAILED ($rc_p) ---" >&2; cat "$logs/phone.log" >&2; fi
        [[ "$rc_d" -eq 0 && "$rc_p" -eq 0 ]]
      fi
    '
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

if changed '^evals/agent-failures/|^check\.sh$'; then
  run "Agent failure replays" python3 -m unittest discover -s evals/agent-failures
fi

if changed '^scripts/|^\.github/scripts/|^check\.sh$'; then
  run "Repo script tests" bash -ec "
    python3 scripts/test_pre_push.py
    python3 .github/scripts/test-required-checks.py
    python3 .github/scripts/test_outcome_tracker.py
    python3 .github/scripts/test_ci_performance.py
    python3 .github/scripts/test_workflow_guards.py
    node --test .github/scripts/test-browser-evidence.mjs
    python3 .github/scripts/test_deploy_blocker_report.py
    python3 scripts/test_review_eval.py
    python3 scripts/test_eval_hillclimb.py
    python3 scripts/test_verify_change.py
    python3 scripts/test_check_sh.py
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
if [[ -n "$VERIFIED_TREE" ]]; then
  python3 scripts/verify_change.py --verified-tree "$VERIFIED_TREE" || exit 1
fi
echo "All checks passed."
if [[ -n "$VERIFIED_TREE" ]]; then
  echo "After cleanup, confirm the verified working tree."
  echo "python3 scripts/verify_change.py --verified-tree $VERIFIED_TREE"
fi
