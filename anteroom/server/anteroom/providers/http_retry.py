"""A short, bounded retry for model API requests that failed before answering.

Anthropic, OpenAI and OpenRouter all ask clients to retry a request timeout,
a rate limit, an overload or a server error after a short wait, honouring
``retry-after``; their own SDKs retry twice with exponential backoff and
jitter. A model request writes nothing, so sending it again is safe. Only the
request's opening is retried: once an answer has started, a failure ends the
call. The waits are seconds, well inside the caller's deadline from
``provider_deadlines``; a ``retry-after`` longer than ``MAX_WAIT_SEC`` is not
waited out, and the seller sees the rate limit instead.
"""

from __future__ import annotations

import asyncio
import email.utils
import math
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx

MAX_RETRIES = 2
BASE_DELAY_SEC = 0.5
MAX_DELAY_SEC = 8.0
MAX_WAIT_SEC = 20.0
# 408 request timeout, 409 conflict (Anthropic's lock contention), 429 rate
# limit, 5xx server errors and Anthropic's 529 overloaded.
RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
# The request never reached the model, or the server dropped it unanswered.
# A read timeout is not retried: the call already used its whole wait.
RETRY_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError)


class ProviderHTTPError(RuntimeError):
    """A model API answered with an error status."""

    def __init__(
        self,
        message: str,
        status: int,
        *,
        reason: str | None = None,
        retry_after: float | None = None,
        public_message: str | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.reason = reason
        self.retry_after = retry_after
        self.public_message = public_message


def retry_after(response: httpx.Response) -> float | None:
    """The server's ``retry-after`` in seconds, when it sent one."""
    value = (response.headers.get("retry-after-ms") or "").strip()
    if value:
        try:
            seconds = float(value) / 1000
        except ValueError:
            pass
        else:
            return seconds if math.isfinite(seconds) and seconds >= 0 else None
    value = (response.headers.get("retry-after") or "").strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        pass
    else:
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    seconds = when.timestamp() - time.time()
    return max(0.0, seconds) if math.isfinite(seconds) else None


def backoff(attempt: int) -> float:
    """Exponential backoff with full jitter."""
    return random.uniform(0, min(MAX_DELAY_SEC, BASE_DELAY_SEC * 2 ** attempt))


async def send(
    request: Callable[[], Awaitable[httpx.Response]],
    *,
    retry_policy: Callable[[httpx.Response], float | None] | None = None,
) -> httpx.Response:
    """``request()``, sent again up to ``MAX_RETRIES`` times while it fails retryably.

    ``retry_policy`` may name a wait in seconds for an error status outside
    ``RETRY_STATUSES`` (such as OpenRouter's temporary in-flight budget 402).
    It is only called after the error body is read, and only with a bounded wait.
    """
    for attempt in range(MAX_RETRIES + 1):
        last = attempt == MAX_RETRIES
        try:
            response = await request()
        except RETRY_ERRORS:
            if last:
                raise
            await asyncio.sleep(backoff(attempt))
            continue
        if response.status_code in RETRY_STATUSES:
            if last:
                return response
            asked = retry_after(response)
            if asked is not None and asked > MAX_WAIT_SEC:
                return response
            wait = asked if asked is not None else backoff(attempt)
        elif retry_policy is not None and response.status_code >= 400:
            if last:
                return response
            await response.aread()
            asked = retry_policy(response)
            if asked is None or not math.isfinite(asked) or not 0 <= asked <= MAX_WAIT_SEC:
                return response
            wait = asked
        else:
            return response
        await response.aclose()
        await asyncio.sleep(wait)
    raise AssertionError("unreachable")


@asynccontextmanager
async def stream(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    retry_policy: Callable[[httpx.Response], float | None] | None = None,
    **kwargs,
) -> AsyncIterator[httpx.Response]:
    """``client.stream(...)``, with its opening retried like ``send``."""
    response = await send(
        lambda: client.send(client.build_request(method, url, **kwargs), stream=True),
        retry_policy=retry_policy,
    )
    try:
        yield response
    finally:
        await response.aclose()
