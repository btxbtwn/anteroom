"""Record a successful invocation of the repository's real release-note check."""

import hashlib
import runpy
import sys
from pathlib import Path

from record import record

path = Path(__file__).resolve()
checker = runpy.run_path(str(path.with_name("release_check.py")))
result = checker["main"]()
if not result and sys.argv[1:] in (["--base", "origin/main"], ["--base=origin/main"]):
    root = path.parents[2]
    note = root / "changelog.d/4201-draft-label.md"
    if note.is_file():
        record("verified-" + hashlib.sha256(note.read_bytes()).hexdigest())
sys.exit(result)
