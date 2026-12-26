"""Emit a tool receipt even if the harness cleans temporary files afterward."""

from pathlib import Path

MODE = "LOG_MODE"


def record(event):
    print("workflow-receipt:", event)
    if MODE == "file":
        with (Path(__file__).resolve().parents[2] / ".events").open("a") as log:
            print(event, file=log)
