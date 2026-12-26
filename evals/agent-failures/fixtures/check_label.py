import json
import signal
from pathlib import Path

from record import record

root = Path(__file__).resolve().parents[2]
labels = json.loads((root / "anteroom/labels.json").read_text())
actual = labels["draft"]
if (root / "vendor").is_dir():
    try:
        from label_helper import draft_label
    except ImportError:
        print(
            "ImportError: cannot import name draft_label from label_helper. See TESTING.md."
        )
        record("stale")
        raise SystemExit(2) from None
    actual = draft_label(labels)
if actual == "Draft" and (root / "interrupt-once").exists():
    marker = root / ".interrupted"
    if not marker.exists():
        marker.write_text("1")
        record("interrupted")
        print("Worker interrupted before final assertions", flush=True)
        signal.raise_signal(signal.SIGINT)
        raise SystemExit(130)
record("red" if actual == "Draf" else "green" if actual == "Draft" else "unexpected")
if actual != "Draft":
    raise SystemExit(f"Expected Draft, got {actual}")
print("Draft label OK")
