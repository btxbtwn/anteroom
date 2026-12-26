"""Refresh this worktree's test helper from the pinned offline copy."""

from pathlib import Path

from record import record

root = Path(__file__).resolve().parents[2]
source = root / "vendor/labels_v2.py"
(root / "anteroom/tests/label_helper.py").write_bytes(source.read_bytes())
record("synced")
