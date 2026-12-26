#!/usr/bin/env bash
# Install or update repo-backed local agent tooling so every maintainer gets
# the same verification capabilities from main.
#
# Usage: ./scripts/setup-agent-tools.sh [--force | --pre-push | --skills-only]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

link_repo_skill() {
  local src="$1" dest="$2"
  if [[ -e "$dest" && ! -L "$dest" ]]; then
    echo "Skipping $dest: exists and is not a symlink" >&2
    return 0
  fi
  ln -sfn "$src" "$dest"
  echo "Linked $dest"
}

install_repo_skills() {
  echo "== Repo-backed agent skills"
  mkdir -p "$HOME/.agents/skills"
  local src skill skill_dir
  for skill in autopilot checker eval-hillclimb preflight rewrite-tests ui-motion-design verify; do
    src="$REPO_ROOT/scripts/agent-skills/$skill"
    if [[ ! -f "$src/SKILL.md" ]]; then
      echo "Missing $src/SKILL.md" >&2
      exit 1
    fi
    for skill_dir in "$HOME/.agents/skills" "$HOME/.claude/skills" "$HOME/.gemini/config/skills" "$HOME/.codex/skills"; do
      if [[ -d "$skill_dir" ]]; then
        link_repo_skill "$src" "$skill_dir/$skill"
      fi
    done
  done
}

if [[ "$#" == 1 && "$1" == --skills-only ]]; then
  install_repo_skills
  exit 0
fi

# Keep installation clone-local even when a global hooksPath is configured.
if [[ "$#" == 1 && "$1" == --pre-push ]]; then
  cd "$REPO_ROOT"
  configured="$(git config --path --get core.hooksPath || true)"
  if [[ -n "$configured" && "$configured" != /* ]]; then
    echo "Relative core.hooksPath must stay worktree-specific. Leaving hooks unchanged." >&2
    exit 1
  fi
  current="$(git rev-parse --path-format=absolute --git-path hooks)"
  dest="$(git rev-parse --path-format=absolute --git-common-dir)/anteroom-hooks"
  if [[ "$current" == "$dest" ]]; then
    if [[ ! -f "$dest/pre-push" || -L "$dest/pre-push" || ! -f "$dest/.installed" ]] ||
       [[ "$(git hash-object --no-filters "$dest/pre-push")" != "$(cat "$dest/.installed")" ]]; then
      echo "Installed pre-push hook changed. Leaving hooks unchanged." >&2
      exit 1
    fi
    if [[ -x "$dest/pre-push" ]] && cmp -s "$REPO_ROOT/scripts/pre-push" "$dest/pre-push"; then
      exit 0
    fi
  else
    if [[ -e "$current/pre-push" || -L "$current/pre-push" || -e "$dest" ]]; then
      echo "Existing pre-push hook or anteroom-hooks directory. Leaving hooks unchanged." >&2
      exit 1
    fi
    mkdir "$dest"
    for hook in "$current"/*; do
      [[ -f "$hook" && -x "$hook" && "$hook" != *.sample ]] || continue
      ln -s "$hook" "$dest/"
    done
  fi
  install -m 755 "$REPO_ROOT/scripts/pre-push" "$dest/pre-push"
  git hash-object --no-filters "$dest/pre-push" > "$dest/.installed"
  git config --local core.hooksPath "$dest"
  echo "Installed Anteroom pre-push in $dest"
  exit 0
fi

FORCE=0
for arg in "$@"; do
  case "$arg" in
    --force) FORCE=1 ;;
    -h|--help)
      echo "Usage: $0 [--force | --pre-push | --skills-only]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

"$REPO_ROOT/scripts/setup-agent-tools.sh" --pre-push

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
install_repo_skills

echo
echo "== Breeze preflight"
(cd "$SKILL_DIR" && bash scripts/preflight.sh --lane breeze --semantics wp)

echo
echo "Agent tools ready."
