#!/usr/bin/env bash
# Run TLC model checker on every TLA+ spec under docs/formal/ that has a sibling .cfg.
# Usage:
#   ./anteroom/scripts/check-formal.sh
#   TLA2TOOLS_JAR=/path/to/tla2tools.jar ./anteroom/scripts/check-formal.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
FORMAL_DIR="$ROOT/docs/formal"

if [[ ! -d "$FORMAL_DIR" ]]; then
  echo "No docs/formal directory found; skipping TLC model check."
  exit 0
fi

SPECS=()
while IFS= read -r spec; do
  [[ -n "$spec" ]] && SPECS+=("$spec")
done < <(find "$FORMAL_DIR" -maxdepth 1 -name '*.tla' | sort)

if [[ ${#SPECS[@]} -eq 0 ]]; then
  echo "No .tla specs found under docs/formal/; nothing to model-check."
  exit 0
fi

if ! command -v java >/dev/null 2>&1; then
  echo "Java is required to run TLC model checking." >&2
  exit 1
fi

# Pinned immutable TLA+ tools release (v1.7.4) with SHA-256 verification when downloading.
TLA_VERSION="v1.7.4"
TLA_URL="https://github.com/tlaplus/tlaplus/releases/download/${TLA_VERSION}/tla2tools.jar"
TLA_SHA256="936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
JAR="${TLA2TOOLS_JAR:-${HOME}/.cache/anteroom/tla2tools-${TLA_VERSION}.jar}"

if [[ ! -f "$JAR" ]]; then
  mkdir -p "$(dirname "$JAR")"
  tmp="${JAR}.tmp.$$"
  trap 'rm -f "$tmp"' EXIT
  curl -fsSL --retry 3 --max-time 120 "$TLA_URL" -o "$tmp"
  if command -v sha256sum >/dev/null 2>&1; then
    actual="$(sha256sum "$tmp" | awk '{print $1}')"
  else
    actual="$(shasum -a 256 "$tmp" | awk '{print $1}')"
  fi
  if [[ "$actual" != "$TLA_SHA256" ]]; then
    echo "SHA-256 mismatch for tla2tools.jar: expected $TLA_SHA256, got $actual" >&2
    exit 1
  fi
  mv "$tmp" "$JAR"
fi

workdir="$(mktemp -d "${TMPDIR:-/tmp}/anteroom-tlc.XXXXXX")"
trap 'rm -rf "$workdir"' EXIT

checked=0
for spec in "${SPECS[@]}"; do
  base="${spec%.tla}"
  cfg="${base}.cfg"
  if [[ ! -f "$cfg" ]]; then
    echo "Missing sibling config for $(basename "$spec"): expected $(basename "$cfg")" >&2
    exit 1
  fi
  echo "== TLC: $(basename "$spec")"
  java -XX:+UseParallelGC -cp "$JAR" tlc2.TLC \
    -workers auto \
    -deadlock \
    -metadir "$workdir/$(basename "$base")" \
    -config "$cfg" \
    "$spec"
  checked=$((checked + 1))
done

echo "All ${checked} TLA+ spec(s) passed TLC."
