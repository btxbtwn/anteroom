"""Shared provider helpers for photo prompts, SSE parsing, stream fallbacks, and JSON extraction."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from anteroom.config import user_data_root
from anteroom.providers.photo_analysis import PHOTO_ANALYSIS_SYSTEM, photo_analysis_content
from anteroom.services import live_trace


def normalize_api_key(raw: str) -> str:
    key = raw.strip().strip('"').strip("'")
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    return key


def ensure_scratch_dir(folder: str) -> Path:
    path = user_data_root() / folder
    path.mkdir(parents=True, exist_ok=True)
    return path


def has_images(messages: list[dict]) -> bool:
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url" for part in content
        ):
            return True
    return False


def photo_analysis_messages(
    encoded_images: list[str],
    *,
    notes: str = "",
    listing_rules: str = "",
) -> list[dict]:
    # Keep the system prompt strictly static across items so upstream prompt
    # caches (implicit on Gemini/OpenAI/DeepSeek, explicit on Anthropic) hit
    # even when per-item seller notes vary.
    system = PHOTO_ANALYSIS_SYSTEM
    if listing_rules:
        system += f"\n\nAdditional rules:\n{listing_rules}"
    user_content = photo_analysis_content(encoded_images)
    if notes:
        user_content.append({"type": "text", "text": f"User notes: {notes}"})
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user_content},
    ]


def parse_json_response(content: str) -> dict:
    try:
        return {"evidence": json.loads(content)}
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{[\s\S]*\}", content)
    if match:
        try:
            return {"evidence": json.loads(match.group())}
        except json.JSONDecodeError:
            pass
    return {"evidence": {}, "raw": content}


async def iter_sse_json(resp: Any, *, require_data_prefix: bool = False) -> AsyncIterator[dict]:
    """Yield parsed JSON objects from an httpx streaming SSE response."""
    async for line in resp.aiter_lines():
        if not line:
            continue
        if require_data_prefix:
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
        else:
            data_str = line[5:].strip() if line.startswith("data:") else line.strip()
        if not data_str or data_str.startswith(":"):
            continue
        if data_str == "[DONE]":
            break
        try:
            yield json.loads(data_str)
        except json.JSONDecodeError:
            continue


async def stream_with_fallback(
    stream_iter: Callable[[], AsyncIterator[Any]],
    fallback: Callable[[], Awaitable[Any] | AsyncIterator[Any]],
    *,
    no_fallback: tuple[type[BaseException], ...] = (),
    fallback_is_stream: bool = False,
) -> AsyncIterator[Any]:
    """Yield from ``stream_iter``; if nothing arrived before failure or EOF, fall back once."""
    yielded = False
    try:
        async for chunk in stream_iter():
            if chunk:
                yielded = True
                yield chunk
    except no_fallback:
        raise
    except Exception:
        if yielded:
            raise
        if fallback_is_stream:
            async for item in fallback():  # type: ignore[union-attr]
                yield item
        else:
            yield await fallback()  # type: ignore[misc]
        return
    if not yielded:
        if fallback_is_stream:
            async for item in fallback():  # type: ignore[union-attr]
                yield item
        else:
            yield await fallback()  # type: ignore[misc]


async def collect_stream_text(
    stream: AsyncIterator[Any],
    *,
    unpack: Callable[[Any], tuple[str, str]],
    empty_error: str | None = None,
    include_non_thinking: bool = False,
    emit_thinking: bool = False,
) -> str:
    text = ""
    async for chunk in stream:
        kind, piece = unpack(chunk)
        if kind == "thinking":
            if emit_thinking:
                live_trace.emit("thinking", piece)
        elif include_non_thinking or kind == "content":
            text += piece
    if empty_error and not text:
        raise RuntimeError(empty_error)
    return text


class BaseProvider:
    _parse_json_response = staticmethod(parse_json_response)
