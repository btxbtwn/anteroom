#!/usr/bin/env bash
# Install or update repo-backed local agent tooling so every maintainer gets
# the same verification capabilities from main.
#
# Usage: ./scripts/setup-agent-tools.sh [--force]
set -euo pipefail

FORCE=0
for arg in "$@"; do
  case "$arg" in
    --force) FORCE=1 ;;
    -h|--help)
      echo "Usage: $0 [--force]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

CODE_PROOF_REPO="https://github.com/facebookresearch/code-proof.git"
CODE_PROOF_REF="9cbd5975b9fc52908368241c27036e5a1c44b74c"
SKILL_DIR="$HOME/.agents/skills/code-proof"
STAMP_FILE="$SKILL_DIR/.anteroom-ref"

if [[ -d "$HOME/.elan/bin" ]]; then
  export PATH="$HOME/.elan/bin:$PATH"
fi

echo "== Lean 4 (elan)"
if ! command -v elan >/dev/null 2>&1; then
  echo "Installing elan (Lean 4 toolchain manager)..."
  curl -sSf https://elan.lean-lang.org/elan-init.sh | sh -s -- -y --default-toolchain none
  export PATH="$HOME/.elan/bin:$PATH"
else
  echo "elan already installed: $(command -v elan)"
fi

echo
echo "== code-proof skill ($CODE_PROOF_REF)"
CURRENT_REF=""
if [[ -f "$STAMP_FILE" ]]; then
  CURRENT_REF="$(cat "$STAMP_FILE")"
fi

if [[ "$FORCE" == "1" || ! -f "$SKILL_DIR/SKILL.md" || "$CURRENT_REF" != "$CODE_PROOF_REF" ]]; then
  TMPDIR_INSTALL="$(mktemp -d)"
  trap 'rm -rf "$TMPDIR_INSTALL"' EXIT
  echo "Fetching facebookresearch/code-proof @ $CODE_PROOF_REF..."
  git -C "$TMPDIR_INSTALL" init -q
  git -C "$TMPDIR_INSTALL" fetch -q --depth 1 "$CODE_PROOF_REPO" "$CODE_PROOF_REF"
  git -C "$TMPDIR_INSTALL" checkout -q --detach FETCH_HEAD
  bash "$TMPDIR_INSTALL/install.sh"
  printf '%s\n' "$CODE_PROOF_REF" > "$STAMP_FILE"
else
  echo "code-proof already installed at $CODE_PROOF_REF"
fi

if [[ -d "$HOME/.gemini/config/skills" ]]; then
  ln -sfn "$SKILL_DIR" "$HOME/.gemini/config/skills/code-proof"
fi

echo
echo "== Breeze preflight"
(cd "$SKILL_DIR" && bash scripts/preflight.sh --lane breeze --semantics wp)

echo
echo "Agent tools ready."
