"""One HTTP client, and its open connections, shared on the server's loop.

A fresh client per call paid a TLS handshake every time: about 10 ms of CPU
and 120 ms of waiting, ten-odd times per listing. A client is tied to the loop
it ran on, so calls on any other loop (a worker thread, a test) still get
their own. Callers pass their own ``timeout`` on each request: the shared
client's default is httpx's, not theirs.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx

DEFAULT_TIMEOUT = 30.0
_clients: dict[asyncio.AbstractEventLoop, httpx.AsyncClient] = {}


def keep_connection_on_this_loop() -> None:
    loop = asyncio.get_running_loop()
    existing = _clients.get(loop)
    if existing is None or existing.is_closed:
        _clients[loop] = httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)


async def close_connection() -> None:
    client = _clients.pop(asyncio.get_running_loop(), None)
    if client is not None:
        await client.aclose()


def current_client() -> httpx.AsyncClient | None:
    """The shared client when running on a registered loop, else None."""
    client = _clients.get(asyncio.get_running_loop())
    if client is not None and not client.is_closed:
        return client
    return None


@asynccontextmanager
async def http_client() -> AsyncIterator[httpx.AsyncClient]:
    from anteroom.services.chrome_wait_connections import check_released

    check_released("HTTP")
    shared = current_client()
    if shared is not None:
        yield shared
        return
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT) as client:
        yield client
