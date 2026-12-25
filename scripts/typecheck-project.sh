#!/bin/bash
# Run from the repository root. If Git cannot establish a clean migration
# history, keep the normal project (including every revision).
set -uo pipefail
path=anteroom/server/anteroom/migrations
if [[ "$*" == "--fast" && -z "${CI:-}" ]] &&
   base=$(git merge-base origin/main HEAD 2>/dev/null) &&
   git diff --quiet "$base" HEAD -- "$path" &&
   changes=$(git status --porcelain --untracked-files=all -- "$path") &&
   [[ -z "$changes" ]]; then
  echo pyright-fast.json
else
  echo pyproject.toml
fi
