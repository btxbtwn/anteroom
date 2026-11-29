"""One disk cache per process for hosted photo objects, keyed by Storage key.

Stored photos never change in place (an edit writes a new key), so a kept copy
stays right until the object is deleted, and every Storage call path drops its
keys on delete. Only the index (key and size) is held in memory; the bytes live
in files under ``root()`` and are evicted oldest-first past a fixed byte limit.

The cache never decides who may read a photo. Every lookup names the verified
seller, and a key outside that seller's folder is refused before any file is
opened, so a cached object cannot be read through another seller's request.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

from fastapi import HTTPException

log = logging.getLogger(__name__)

# 1 GiB: a few thousand average photos (0.9 MB measured), on the Machine's
# disk-backed root filesystem rather than in its memory.
DEFAULT_MAX_BYTES = 1024 * 1024 * 1024
# A delete reaches only the process that ran it, so a copy another Machine kept
# of a deleted photo (or a deleted account's photos) goes after at most a day.
MAX_AGE_SECONDS = 24 * 60 * 60


def _default_root() -> Path:
    base = os.environ.get('ANTEROOM_PHOTO_CACHE_DIR') or os.path.join(tempfile.gettempdir(), 'anteroom-photo-cache')
    return Path(base) / str(os.getpid())


def _default_max_bytes() -> int:
    try:
        return max(0, int(os.environ.get('ANTEROOM_PHOTO_CACHE_BYTES', DEFAULT_MAX_BYTES)))
    except ValueError:
        return DEFAULT_MAX_BYTES


class PhotoCache:
    def __init__(self, root: Path, max_bytes: int, max_age: float = MAX_AGE_SECONDS):
        self.root, self.max_bytes, self.max_age = root, max_bytes, max_age
        self._index: OrderedDict[str, int] = OrderedDict()
        self._kept_at: dict[str, float] = {}
        self._bytes = 0
        self._lock = threading.Lock()
        self._ready = False

    # -- files -----------------------------------------------------------
    def _prepare(self) -> None:
        if self._ready:
            return
        # A previous process with this pid left nothing this one indexed.
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)
        self._remove_dead_siblings()
        self._ready = True

    def _remove_dead_siblings(self) -> None:
        for sibling in self.root.parent.iterdir():
            if sibling == self.root or not sibling.name.isdigit():
                continue
            try:
                os.kill(int(sibling.name), 0)
            except ProcessLookupError:
                shutil.rmtree(sibling, ignore_errors=True)
            except (PermissionError, OverflowError, OSError):
                continue

    def _file(self, key: str) -> Path:
        # A hash, so no part of a key ever becomes a path component.
        return self.root / hashlib.sha256(key.encode()).hexdigest()

    @staticmethod
    def _require_owner(key: str, owner: str) -> None:
        if not owner or key.split('/', 1)[0] != owner or key.count('/') != 2:
            raise HTTPException(404, 'Photo not found')

    # -- lookups ---------------------------------------------------------
    def _hit(self, key: str) -> Path | None:
        with self._lock:
            if not self._current(key):
                return None
            self._index.move_to_end(key)
            return self._file(key)

    def _current(self, key: str) -> bool:
        """Whether ``key`` is kept and young enough; an expired entry goes. Call under the lock."""
        if key not in self._index:
            return False
        if time.monotonic() - self._kept_at.get(key, 0.0) < self.max_age:
            return True
        self._remove(key)
        return False

    def _remove(self, key: str) -> None:
        """Forget ``key`` and delete its file. Call under the lock."""
        size = self._index.pop(key, None)
        self._kept_at.pop(key, None)
        if size is not None:
            self._bytes -= size
            self._file(key).unlink(missing_ok=True)

    def _remove_expired(self, now: float) -> None:
        """Delete every entry past its maximum age. Call under the lock."""
        for old in [old for old, kept in self._kept_at.items() if now - kept >= self.max_age]:
            self._remove(old)

    def sweep(self) -> None:
        """Delete expired files, so an idle process keeps nothing past its maximum age."""
        with self._lock:
            self._remove_expired(time.monotonic())

    def _lost(self, key: str) -> None:
        with self._lock:
            size = self._index.pop(key, None)
            self._kept_at.pop(key, None)
            if size is not None:
                self._bytes -= size

    def read(self, key: str, owner: str) -> bytes | None:
        """The kept bytes of ``owner``'s object, or None when this process has none."""
        self._require_owner(key, owner)
        path = self._hit(key)
        if path is None:
            return None
        try:
            # An eviction that unlinks after open leaves this read whole.
            return path.read_bytes()
        except FileNotFoundError:
            self._lost(key)
            return None

    def link(self, key: str, owner: str, target: Path) -> bool:
        """Place ``owner``'s kept object at ``target`` without reading it into memory."""
        self._require_owner(key, owner)
        path = self._hit(key)
        if path is None:
            return False
        part = target.with_name(f'{target.name}.{uuid.uuid4().hex}.part')
        try:
            try:
                # A hard link survives this entry's later eviction and costs no disk.
                os.link(path, part)
            except OSError:
                shutil.copyfile(path, part)
            part.replace(target)
        except FileNotFoundError:
            part.unlink(missing_ok=True)
            self._lost(key)
            return False
        return True

    def has(self, key: str, owner: str) -> bool:
        self._require_owner(key, owner)
        with self._lock:
            return self._current(key)

    # -- changes ---------------------------------------------------------
    def keep(self, key: str, data: bytes) -> None:
        """Keep an object Storage just returned or accepted. Never raises."""
        if not data or len(data) > self.max_bytes or key.count('/') != 2:
            return
        part: Path | None = None
        try:
            with self._lock:
                self._prepare()
            _start_sweeper()
            path = self._file(key)
            part = path.with_name(f'{path.name}.{uuid.uuid4().hex}.part')
            part.write_bytes(data)
            with self._lock:
                part.replace(path)
                part = None
                previous = self._index.pop(key, None)
                if previous is not None:
                    self._bytes -= previous
                now = time.monotonic()
                self._index[key] = len(data)
                self._kept_at[key] = now
                self._bytes += len(data)
                self._remove_expired(now)
                while self._bytes > self.max_bytes and self._index:
                    old, size = self._index.popitem(last=False)
                    self._kept_at.pop(old, None)
                    self._bytes -= size
                    self._file(old).unlink(missing_ok=True)
        except OSError as exc:
            # A full or unwritable disk only costs a later download.
            log.warning('Photo cache write skipped: %s', type(exc).__name__)
        finally:
            # A write that failed part way leaves no file the index cannot evict.
            if part is not None:
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass

    def drop(self, keys: list[str]) -> None:
        with self._lock:
            for key in keys:
                self._remove(key)

    @property
    def size_bytes(self) -> int:
        with self._lock:
            return self._bytes


_cache: PhotoCache | None = None
_cache_lock = threading.Lock()


def cache() -> PhotoCache:
    global _cache
    if _cache is None:
        with _cache_lock:
            if _cache is None:
                _cache = PhotoCache(_default_root(), _default_max_bytes())
    return _cache


# How often the process sweeps expired files without waiting for a new write.
SWEEP_SECONDS = 15 * 60
_sweeper: threading.Thread | None = None


def _sweep_forever() -> None:
    while True:
        time.sleep(SWEEP_SECONDS)
        try:
            cache().sweep()
        except Exception:  # noqa: BLE001 - one failed sweep must not end the sweeper
            log.warning('Photo cache sweep failed')


def _start_sweeper() -> None:
    """One daemon thread per process, started once the cache first holds a file."""
    global _sweeper
    if _sweeper is not None:
        return
    with _cache_lock:
        if _sweeper is None:
            _sweeper = threading.Thread(target=_sweep_forever, name='photo-cache-sweep', daemon=True)
            _sweeper.start()


def configure(root: Path, max_bytes: int = DEFAULT_MAX_BYTES, max_age: float = MAX_AGE_SECONDS) -> PhotoCache:
    """Start an empty cache at ``root``; tests use this to keep runs apart."""
    global _cache
    with _cache_lock:
        _cache = PhotoCache(Path(root), max_bytes, max_age)
    return _cache
