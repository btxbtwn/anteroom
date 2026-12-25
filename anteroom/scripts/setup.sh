#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO="$(cd "$ROOT/.." && pwd)"
# shellcheck source=lib.sh
source "$ROOT/scripts/lib.sh"

echo "Anteroom setup"
echo

PYTHON="$(find_python)" || {
  echo "Python 3.12 or newer is required." >&2
  echo "On macOS: brew install python@3.12" >&2
  exit 1
}

NODE="$(command -v node || true)"
NPM="$(command -v npm || true)"
if [[ -z "$NODE" || -z "$NPM" ]]; then
  echo "Node.js 20 or newer is required. Install it from https://nodejs.org" >&2
  exit 1
fi
"$NODE" -e 'process.exit(Number(process.versions.node.split(".")[0]) >= 20 ? 0 : 1)' || {
  echo "Node.js 20 or newer is required (found $($NODE -v))." >&2
  exit 1
}

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is required to install the locked Python packages." >&2
  echo "On macOS: brew install uv (or see https://docs.astral.sh/uv/getting-started/installation/)" >&2
  exit 1
fi

if ! find_chrome >/dev/null; then
  echo "Google Chrome is required. Install it from https://www.google.com/chrome then run setup again." >&2
  exit 1
fi

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  echo "Creating Python environment with $PYTHON"
  uv venv --python "$PYTHON" "$ROOT/.venv"
fi
VENV="$ROOT/.venv/bin/python"
# The exact, hash-checked packages uv.lock pins, as CI and the Mac app install them.
UV_LINK_MODE="${UV_LINK_MODE:-hardlink}" "$ROOT/scripts/install-locked.sh" "$VENV" dev

if [[ ! -d "$ROOT/node_modules" ]]; then
  echo "Installing frontend packages"
  if [[ -f "$ROOT/package-lock.json" ]]; then
    (cd "$ROOT" && npm ci --prefer-offline --no-audit --no-fund)
  else
    (cd "$ROOT" && npm install --no-audit --no-fund)
  fi
fi

(cd "$ROOT" && npm run build)

"$VENV" "$ROOT/desktop/make_icon.py" "$ROOT/desktop/AppIcon.icns"

echo
echo "Setup finished."
echo "Start the app with: $ROOT/scripts/dev.sh"
echo "Or check this machine with: $ROOT/scripts/doctor.sh"
echo
echo "Then open http://127.0.0.1:5173"
echo "In Settings, sign in with ChatGPT or add a MiMo API key, then click Connect Chrome and load the listing extension once."
