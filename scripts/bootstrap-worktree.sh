#!/usr/bin/env bash
# Fast, low-compute environment bootstrap for isolated git worktrees.
#
# Reuses matching node_modules via macOS APFS copy-on-write clones (cp -cR)
# from the main checkout or a donor worktree, and creates a worktree-local
# Python .venv via `uv venv` + `UV_LINK_MODE=hardlink` so packages share
# physical blocks while the editable `anteroom` install points to THIS worktree.
#
# Usage:
#   ./scripts/bootstrap-worktree.sh [--donor PATH] [--python-only | --node-only] [--dry-run]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ANTEROOM_DIR="$REPO_ROOT/anteroom"
CLOUD_RUNNER_DIR="$ANTEROOM_DIR/server/anteroom/cloud_runner"

DONOR=""
DO_PYTHON=1
DO_NODE=1
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --donor)
      DONOR="${2:?--donor requires a path}"
      shift 2
      ;;
    --python-only)
      DO_NODE=0
      shift
      ;;
    --node-only)
      DO_PYTHON=0
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      sed -n '2,12p' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

hash_file() {
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  elif command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    python3 -c 'import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$1"
  fi
}

discover_donor() {
  if [[ -n "$DONOR" ]]; then
    echo "$DONOR"
    return
  fi
  if [[ -n "${ANTEROOM_WORKTREE_DONOR:-}" ]]; then
    echo "$ANTEROOM_WORKTREE_DONOR"
    return
  fi
  local common_dir main_root
  common_dir="$(git -C "$REPO_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
  if [[ -n "$common_dir" && "$(basename "$common_dir")" == ".git" ]]; then
    main_root="$(dirname "$common_dir")"
    if [[ "$main_root" != "$REPO_ROOT" && -d "$main_root" ]]; then
      echo "$main_root"
      return
    fi
  fi
}

clone_or_install_node_modules() {
  local label="$1"
  local target_dir="$2"
  local donor_dir="$3"
  local extra_npm_flags="$4"

  if [[ -d "$target_dir/node_modules" ]]; then
    echo "[$label] node_modules already present"
    return 0
  fi

  local lock="$target_dir/package-lock.json"
  local donor_lock="$donor_dir/package-lock.json"
  local donor_nm="$donor_dir/node_modules"

  if [[ -n "$donor_dir" && -d "$donor_nm" && -f "$lock" && -f "$donor_lock" ]]; then
    if [[ "$(hash_file "$lock")" == "$(hash_file "$donor_lock")" ]]; then
      if [[ "$(uname)" == "Darwin" ]]; then
        echo "[$label] Cloning node_modules via APFS copy-on-write from $donor_nm"
        if [[ "$DRY_RUN" == "0" ]]; then
          if cp -cR "$donor_nm" "$target_dir/node_modules" 2>/dev/null; then
            return 0
          fi
          rm -rf "$target_dir/node_modules"
          echo "[$label] APFS clone unavailable on this filesystem; falling back to npm ci"
        else
          return 0
        fi
      fi
    else
      echo "[$label] package-lock.json differs from donor; using npm ci"
    fi
  fi

  echo "[$label] Running npm ci --prefer-offline --no-audit --no-fund $extra_npm_flags"
  if [[ "$DRY_RUN" == "0" ]]; then
    # shellcheck disable=SC2086
    (cd "$target_dir" && npm ci --prefer-offline --no-audit --no-fund $extra_npm_flags)
  fi
}

bootstrap_python() {
  local stamp="$ANTEROOM_DIR/.venv/.anteroom-locked-stamp"
  local lock_hash=""
  if [[ -f "$ANTEROOM_DIR/uv.lock" ]]; then
    lock_hash="$(hash_file "$ANTEROOM_DIR/uv.lock")"
  fi
  if [[ -x "$ANTEROOM_DIR/.venv/bin/python" && -f "$stamp" && "$(cat "$stamp")" == "$lock_hash" ]]; then
    echo "[python] anteroom/.venv already present and matches uv.lock"
    return 0
  fi
  if ! command -v uv >/dev/null 2>&1; then
    echo "[python] uv is required: https://docs.astral.sh/uv/getting-started/installation/" >&2
    return 1
  fi
  if [[ ! -x "$ANTEROOM_DIR/.venv/bin/python" ]]; then
    echo "[python] Creating anteroom/.venv via uv venv + hardlinked locked install"
    if [[ "$DRY_RUN" == "0" ]]; then
      uv venv --python 3.12 "$ANTEROOM_DIR/.venv"
    fi
  else
    echo "[python] Completing locked install into existing anteroom/.venv"
  fi
  if [[ "$DRY_RUN" == "0" ]]; then
    UV_LINK_MODE=hardlink "$ANTEROOM_DIR/scripts/install-locked.sh" "$ANTEROOM_DIR/.venv/bin/python" dev
    printf '%s\n' "$lock_hash" > "$stamp"
  fi
}

DONOR_ROOT="$(discover_donor)"
if [[ -n "$DONOR_ROOT" ]]; then
  echo "Donor checkout: $DONOR_ROOT"
else
  echo "Donor checkout: none"
fi

if [[ "$DO_PYTHON" == "1" ]]; then
  bootstrap_python
fi

if [[ "$DO_NODE" == "1" ]]; then
  donor_anteroom="${DONOR_ROOT:+$DONOR_ROOT/anteroom}"
  donor_cloud="${DONOR_ROOT:+$DONOR_ROOT/anteroom/server/anteroom/cloud_runner}"
  clone_or_install_node_modules "frontend" "$ANTEROOM_DIR" "$donor_anteroom" ""
  clone_or_install_node_modules "cloud-runner" "$CLOUD_RUNNER_DIR" "$donor_cloud" "--include=optional"
fi

echo "Worktree bootstrap complete."
