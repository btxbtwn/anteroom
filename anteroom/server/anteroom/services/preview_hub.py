from __future__ import annotations

import asyncio
from typing import Any


class PreviewHub:
    """In-memory latest-frame fan-out. Never persists or logs image bytes."""

    def __init__(self) -> None:
        self._latest: dict[str, dict[str, Any]] = {}
        self._subscribers: dict[str, set[asyncio.Queue]] = {}
        self._lock = asyncio.Lock()

    async def publish(self, job_id: str, frame: dict[str, Any]) -> None:
        async with self._lock:
            # One automation job at a time — keep a single latest frame in memory.
            stale_ids = [key for key in self._latest if key != job_id]
            self._latest = {job_id: frame}
            queues = list(self._subscribers.get(job_id, ()))
            for stale_id in stale_ids:
                self._subscribers.pop(stale_id, None)

        for queue in queues:
            _replace_latest(queue, frame)

    async def subscribe(self, job_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=1)
        async with self._lock:
            self._subscribers.setdefault(job_id, set()).add(queue)
            latest = self._latest.get(job_id)
        if latest is not None:
            _replace_latest(queue, latest)
        return queue

    async def unsubscribe(self, job_id: str, queue: asyncio.Queue) -> None:
        async with self._lock:
            subscribers = self._subscribers.get(job_id)
            if not subscribers:
                return
            subscribers.discard(queue)
            if not subscribers:
                self._subscribers.pop(job_id, None)

    def latest(self, job_id: str) -> dict[str, Any] | None:
        return self._latest.get(job_id)

    async def clear(self, job_id: str) -> None:
        async with self._lock:
            self._latest.pop(job_id, None)
            self._subscribers.pop(job_id, None)


def _replace_latest(queue: asyncio.Queue, frame: dict[str, Any]) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(frame)
    except asyncio.QueueFull:
        pass


preview_hub = PreviewHub()
