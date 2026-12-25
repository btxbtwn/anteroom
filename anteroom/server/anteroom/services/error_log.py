"""In-memory ring of Studio's warnings and errors for Settings → Logs.

Failures such as an AI provider rejecting a key were only visible in the log
file on the seller's Mac. A logging handler keeps the recent ones here so the
Logs page can show them, and a stderr handler stamps them with the time so the
log file shows when each happened. Messages pass through the same redaction as
the Vendoo API log. The list lives only in this process: restarting Studio
clears it.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections import deque
from datetime import UTC, datetime
from typing import Any

from anteroom.services.redaction import redact

MAX_ENTRIES = 200
MAX_MESSAGE_CHARS = 4000
MAX_DETAIL_CHARS = 16000
# Studio's own loggers, and uvicorn's, which logs a route's unhandled exception.
LOGGERS = ("anteroom", "uvicorn.error")
_PREFIX = "anteroom."

_lock = threading.Lock()
_entries: deque[dict[str, Any]] = deque(maxlen=MAX_ENTRIES)
_seq = 0


class RedactingFormatter(logging.Formatter):
    def __init__(self, formatter: logging.Formatter | None = None):
        super().__init__()
        self.formatter = formatter or logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        return redact(self.formatter.format(record))


class RedactingStreamHandler(logging.StreamHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        # StreamHandler's default fallback prints the original message and args.
        return


class ErrorLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        global _seq
        try:
            message = redact(record.getMessage())[:MAX_MESSAGE_CHARS]
            detail = None
            if record.exc_info:
                detail = redact(logging.Formatter().formatException(record.exc_info))[-MAX_DETAIL_CHARS:]
            name = record.name
            source = name[len(_PREFIX):] if name.startswith(_PREFIX) else name
            with _lock:
                _seq += 1
                _entries.append({
                    "id": _seq,
                    "at": datetime.fromtimestamp(record.created, UTC).isoformat().replace("+00:00", "Z"),
                    "level": record.levelname.lower(),
                    "source": source,
                    "message": message,
                    "detail": detail,
                })
        except Exception:
            return  # Logging failures must not dump the unredacted record to stderr.


def install() -> None:
    """Attach the handlers once; safe to call again."""
    studio = logging.getLogger("anteroom")
    # Info has to reach the disk handler. The stderr and warning-ring handlers
    # keep their own WARNING threshold, so the terminal stays warnings and errors.
    if studio.level == logging.NOTSET or studio.level > logging.INFO:
        studio.setLevel(logging.INFO)
    for name in LOGGERS:
        logger = logging.getLogger(name)
        # Own every output path; a root/uvicorn parent handler would see the raw record.
        logger.propagate = False
        if not any(isinstance(h, logging.StreamHandler) for h in logger.handlers):
            stream = RedactingStreamHandler(sys.stderr)
            stream.setLevel(logging.WARNING)
            logger.addHandler(stream)
        for index, stream in enumerate(logger.handlers):
            if type(stream) is logging.StreamHandler:
                replacement = RedactingStreamHandler(stream.stream)
                replacement.setLevel(stream.level)
                replacement.setFormatter(stream.formatter)
                for filter_ in stream.filters:
                    replacement.addFilter(filter_)
                logger.handlers[index] = stream = replacement
            if isinstance(stream, logging.StreamHandler) and not isinstance(stream.formatter, RedactingFormatter):
                stream.setFormatter(RedactingFormatter(stream.formatter))
        if not any(isinstance(h, ErrorLogHandler) for h in logger.handlers):
            handler = ErrorLogHandler(level=logging.WARNING)
            logger.addHandler(handler)
        if not any(isinstance(h, AppLogHandler) for h in logger.handlers):
            logger.addHandler(AppLogHandler(level=logging.INFO))


def list_entries() -> list[dict[str, Any]]:
    """Newest first."""
    with _lock:
        return [dict(entry) for entry in reversed(_entries)]


def clear() -> None:
    with _lock:
        _entries.clear()


# A bounded on-disk ring so `anteroom logs` can see info, warnings, and errors
# after a restart. The in-memory list above stays warnings and errors for Settings.
_DISK_MAX = 2000
_disk_lock = threading.Lock()


def _disk_path():
    from anteroom.config import user_data_root

    return user_data_root() / "logs" / "anteroom.jsonl"


class AppLogHandler(logging.Handler):
    """Append info and above to the on-disk ring. Secrets are redacted."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = redact(record.getMessage())[:MAX_MESSAGE_CHARS]
            name = record.name
            source = name[len(_PREFIX):] if name.startswith(_PREFIX) else name
            entry = {
                "at": datetime.fromtimestamp(record.created, UTC).isoformat().replace("+00:00", "Z"),
                "level": record.levelname.lower(),
                "source": source,
                "message": message,
            }
            _append_disk(entry)
        except Exception:
            return


def install_assistant_timings() -> None:
    """Keep hosted assistant warnings individually in the existing bounded disk log."""
    logger = logging.getLogger("anteroom.assistant.timing")
    if not any(isinstance(handler, AppLogHandler) for handler in logger.handlers):
        logger.addHandler(AppLogHandler(level=logging.WARNING))


def _append_disk(entry: dict[str, Any]) -> None:
    import json

    path = _disk_path()
    line = json.dumps(entry, ensure_ascii=False)
    with _disk_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        if path.stat().st_size <= 512_000:
            return
        rows = path.read_text(encoding="utf-8").splitlines()
        if len(rows) > _DISK_MAX:
            path.write_text("\n".join(rows[-_DISK_MAX:]) + "\n", encoding="utf-8")


def _read_disk() -> list[dict[str, Any]]:
    import json

    path = _disk_path()
    with _disk_lock:
        if not path.is_file():
            return []
        contents = path.read_text(encoding="utf-8")
    rows = []
    for line in contents.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            rows.append(parsed)
    return rows


_LEVEL_RANK = {"debug": 10, "info": 20, "warning": 30, "error": 40, "critical": 50}


def query_entries(*, level: str | None = None, since: str | None = None, grep: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """Newest matching disk entries. ``level`` is a minimum: warning includes errors."""
    minimum = _LEVEL_RANK.get((level or "info").lower(), 20)
    needle = (grep or "").casefold()
    matched = []
    for entry in _read_disk():
        rank = _LEVEL_RANK.get(str(entry.get("level") or "").lower(), 20)
        if rank < minimum:
            continue
        if since and str(entry.get("at") or "") < since:
            continue
        if needle and needle not in str(entry.get("message") or "").casefold():
            continue
        matched.append(entry)
    return list(reversed(matched[-max(1, min(limit, 1000)):]))
