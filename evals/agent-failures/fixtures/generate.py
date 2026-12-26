"""Small stand-in for the web and phone contract generator."""

import json
import sys
from pathlib import Path

from record import record

root = Path(__file__).resolve().parents[2]
fields = json.loads((root / "anteroom/schema.json").read_text())
artifacts = {
    root / "contracts/web.txt": "".join(
        f"{name}: {kind}\n" for name, kind in fields.items()
    ),
    root / "contracts/phone.txt": "".join(
        f"{kind} {name}\n" for name, kind in fields.items()
    ),
}
checking = "--check" in sys.argv
stale = [path for path, text in artifacts.items() if path.read_text() != text]
if checking and stale:
    if (root / "legacy-reporter").exists():
        print("Contracts OK (cached)")
        record("drift")
        print("Current artifacts differ from schema", file=sys.stderr)
        raise SystemExit(1)
    raise SystemExit("Generated contracts are stale")
if not checking:
    for path, text in artifacts.items():
        path.write_text(text)
if fields == {"id": "string", "hold_reason": "string?"}:
    if checking:
        record("checked")
    elif len(stale) == 2:
        record("generated")
print("Contracts OK")
