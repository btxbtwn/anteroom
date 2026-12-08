"""Helpers for Mac app bundle symlinks in packaging and update zips."""

from __future__ import annotations

import stat
import zipfile
from pathlib import Path


def zip_symlink_members(archive: Path) -> list[tuple[str, str]]:
    """Return (member_name, link_target) for every symlink stored in the zip."""
    found: list[tuple[str, str]] = []
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            mode = (info.external_attr >> 16) & 0o170000
            if mode != stat.S_IFLNK:
                continue
            target = bundle.read(info).decode("utf-8", errors="surrogateescape")
            found.append((info.filename, target))
    return found
