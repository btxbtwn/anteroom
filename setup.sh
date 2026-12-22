#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
"$ROOT/scripts/setup-agent-tools.sh" --pre-push
exec "$ROOT/anteroom/scripts/setup.sh"
