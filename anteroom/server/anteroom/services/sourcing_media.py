"""Safe server-side fetching, resizing, and video keyframe extraction for wholesale sourcing lots.

Only fetches URLs already stored on a synced ``SourcingLot`` record (never
arbitrary caller-supplied URLs), using ``safe_fetch.fetch_public`` to enforce
HTTPS-only, public-IP pinning, redirect re-validation, strict byte caps,
content-type filtering, and wall-clock deadlines.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import shutil
import tempfile
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import urlparse
from weakref import WeakKeyDictionary

import httpx

from anteroom.services import image_decode, safe_fetch

logger = logging.getLogger(__name__)

MIN_PHOTO_SIDE = 256
DEFAULT_PHOTO_SIDE = 1024
MAX_PHOTO_SIDE = 1600
DEFAULT_MAX_PHOTOS = 8
MAX_LOT_PHOTOS = 20
DEFAULT_VIDEO_FRAME_COUNT = 4
MAX_VIDEO_FRAME_COUNT = 6

JPEG_QUALITY = 82
PHOTO_FETCH_CONCURRENCY = 4
VIDEO_DECODE_CONCURRENCY = 2
IMAGE_MAX_BYTES = 12 * 1024 * 1024
IMAGE_FETCH_TIMEOUT_SECONDS = 10.0
VIDEO_MAX_BYTES = 25 * 1024 * 1024
VIDEO_FETCH_TIMEOUT_SECONDS = 18.0
VIDEO_FALLBACK_MAX_SECONDS = 120
FFPROBE_TIMEOUT_SECONDS = 4.0
FFMPEG_TIMEOUT_SECONDS = 12.0
# Keep combined raw JPEG bytes well within MCP transport/client payload limits (~4.7 MB base64).
MAX_TOTAL_IMAGE_BYTES = 3_500_000
_FFMPEG_PROTOCOL_WHITELIST = "file,pipe"
_USER_AGENT = "AnteroomSourcingBot/1.0 (+https://myanteroom.com)"
_REQUEST_HEADERS = {"User-Agent": _USER_AGENT}

# Process-wide semaphore (keyed per running event loop) bounding concurrent
# video downloads and ffmpeg subprocesses across all callers on the web Machine.
_VIDEO_SEMAPHORES: WeakKeyDictionary[asyncio.AbstractEventLoop, tuple[int, asyncio.Semaphore]] = WeakKeyDictionary()


def _video_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    limit = max(1, int(VIDEO_DECODE_CONCURRENCY))
    cached = _VIDEO_SEMAPHORES.get(loop)
    if cached is None or cached[0] != limit:
        sem = asyncio.Semaphore(limit)
        _VIDEO_SEMAPHORES[loop] = (limit, sem)
        return sem
    return cached[1]


def _scale_filter(max_side: int) -> str:
    return f"scale=w='min({max_side},iw)':h='min({max_side},ih)':force_original_aspect_ratio=decrease"


def is_video_type(content_type: str) -> bool:
    """A video response, or an untyped binary stream (validated again when decoded)."""
    return not content_type or content_type.startswith("video/") or content_type in {
        "application/octet-stream",
        "binary/octet-stream",
    }


def _is_hls_playlist_url(url: str) -> bool:
    path = (urlparse(url).path or "").lower()
    return path.endswith(".m3u8")


def _safe_error_reason(exc: Exception) -> str:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timed out"
    if isinstance(exc, safe_fetch.UnsafeURLError):
        return str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.HTTPError):
        return "network error"
    if isinstance(exc, image_decode.ImageTooLargeError):
        return "image exceeds maximum pixel limit"
    if isinstance(exc, ValueError):
        return "unreadable or unsupported image"
    return "could not be loaded"


async def _fetch_photo(
    client: httpx.AsyncClient,
    url: str,
    *,
    max_side: int,
    deadline: float,
) -> tuple[bytes, int, int]:
    remaining = deadline - monotonic()
    if remaining <= 0.25:
        raise TimeoutError("request deadline reached")
    raw_bytes, _content_type, _final_url = await safe_fetch.fetch_public(
        client,
        url,
        allow_http=False,
        accept=safe_fetch.is_image_type,
        max_bytes=IMAGE_MAX_BYTES,
        headers=_REQUEST_HEADERS,
        timeout=min(IMAGE_FETCH_TIMEOUT_SECONDS, remaining),
    )
    return await asyncio.to_thread(
        image_decode.normalized_jpeg,
        raw_bytes,
        max_side=max_side,
        quality=JPEG_QUALITY,
    )


async def _run_subprocess(cmd: list[str], *, timeout: float) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                # Best-effort reap on cancel/timeout.
                pass
        raise
    return proc.returncode if proc.returncode is not None else -1, stdout, stderr


def _parse_positive_float(raw: bytes) -> float | None:
    for line in raw.decode("utf-8", errors="ignore").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            value = float(text)
        except ValueError:
            continue
        if math.isfinite(value) and value > 0:
            return value
    return None


def _hachoir_duration(path: Path) -> float | None:
    try:
        from hachoir.metadata import extractMetadata
        from hachoir.parser import createParser

        parser = createParser(str(path))
        if parser is None:
            return None
        with parser:
            metadata = extractMetadata(parser)
        if metadata is None:
            return None
        duration = metadata.get("duration", None)
        if duration is None:
            return None
        seconds = float(duration.total_seconds())
        return seconds if math.isfinite(seconds) and seconds > 0 else None
    except Exception:
        # Duration probe is best-effort.
        return None


async def _probe_video_duration(video_path: Path, *, deadline: float) -> float | None:
    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin is not None:
        for entries in (
            ["-select_streams", "v:0", "-show_entries", "stream=duration"],
            ["-show_entries", "format=duration"],
        ):
            remaining = deadline - monotonic()
            if remaining <= 0.5:
                return None
            cmd = [
                ffprobe_bin,
                "-v",
                "error",
                "-protocol_whitelist",
                _FFMPEG_PROTOCOL_WHITELIST,
                *entries,
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ]
            try:
                rc, stdout, _stderr = await _run_subprocess(cmd, timeout=min(FFPROBE_TIMEOUT_SECONDS, remaining))
            except (TimeoutError, OSError):
                continue
            if rc == 0:
                parsed = _parse_positive_float(stdout)
                if parsed is not None:
                    return parsed
    return await asyncio.to_thread(_hachoir_duration, video_path)


def _evenly_spaced_timestamps(duration: float, frame_count: int) -> list[float]:
    count = max(1, frame_count)
    safe_end = max(0.0, duration - 0.1)
    return [min(duration * (i + 0.5) / count, safe_end) for i in range(count)]


def _decode_extracted_frames(
    work: Path,
    planned_outputs: list[tuple[Path, float | None]],
    *,
    frame_count: int,
    max_side: int,
) -> list[dict[str, Any]]:
    candidates: list[tuple[Path, float | None]] = (
        [(p, ts) for p, ts in planned_outputs if p.is_file() and p.stat().st_size > 0]
        if planned_outputs
        else [(p, None) for p in sorted(work.glob("frame_*.jpg")) if p.is_file() and p.stat().st_size > 0]
    )
    frames: list[dict[str, Any]] = []
    for frame_path, ts in candidates[:frame_count]:
        try:
            jpeg_bytes, width, height = image_decode.normalized_jpeg(
                frame_path.read_bytes(),
                max_side=max_side,
                quality=JPEG_QUALITY,
            )
        except Exception:
            # Skip a corrupt extracted frame.
            continue
        frames.append({
            "jpeg": jpeg_bytes,
            "width": width,
            "height": height,
            "timestamp_seconds": round(ts, 1) if ts is not None else None,
        })
    return frames


async def extract_video_keyframes(
    client: httpx.AsyncClient,
    video_url: str,
    *,
    frame_count: int,
    max_side: int,
    deadline: float,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Stream ``video_url`` safely to temp disk and extract up to ``frame_count`` JPEGs.

    Uses a process-wide concurrency semaphore, single-threaded protocol-restricted
    ``ffmpeg`` flags, decode-time downscaling, and a bounded keyframe-only fallback.
    Returns ``(frames, note, is_error)``. Never raises: failures degrade cleanly
    to an empty frame list with a concise explanatory note.
    """
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin is None:
        return [], "Video keyframe extraction unavailable: ffmpeg is not installed on this server.", False

    remaining = deadline - monotonic()
    if remaining <= 1.0:
        return [], "Video keyframe extraction skipped: request deadline reached.", True

    sem = _video_semaphore()
    try:
        await asyncio.wait_for(sem.acquire(), timeout=max(0.1, remaining - 0.5))
    except TimeoutError:
        return [], "Video keyframe extraction skipped: video decoder busy.", True

    try:
        remaining = deadline - monotonic()
        if remaining <= 1.0:
            return [], "Video keyframe extraction skipped: request deadline reached.", True

        with tempfile.TemporaryDirectory(prefix="anteroom-sourcing-video-") as tmpdir:
            work = Path(tmpdir)
            video_path = work / "walkthrough.mp4"
            try:
                bytes_written, _content_type, _final_url = await safe_fetch.fetch_public_to_file(
                    client,
                    video_url,
                    video_path,
                    allow_http=False,
                    accept=is_video_type,
                    max_bytes=VIDEO_MAX_BYTES,
                    headers=_REQUEST_HEADERS,
                    timeout=min(VIDEO_FETCH_TIMEOUT_SECONDS, remaining),
                )
            except Exception as exc:
                return [], f"Video could not be downloaded ({_safe_error_reason(exc)}).", True

            if bytes_written <= 0:
                return [], "Video response was empty.", True

            duration = await _probe_video_duration(video_path, deadline=deadline)
            remaining = deadline - monotonic()
            if remaining <= 0.5:
                return [], "Video keyframe extraction timed out before decoding.", True

            scale_filter = _scale_filter(max_side)
            planned_outputs: list[tuple[Path, float | None]] = []
            if duration is not None and duration > 0:
                timestamps = _evenly_spaced_timestamps(duration, frame_count)
                cmd = [
                    ffmpeg_bin,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-filter_threads",
                    "1",
                ]
                for ts in timestamps:
                    cmd.extend([
                        "-threads",
                        "1",
                        "-protocol_whitelist",
                        _FFMPEG_PROTOCOL_WHITELIST,
                        "-ss",
                        f"{ts:.3f}",
                        "-i",
                        str(video_path),
                    ])
                for idx, ts in enumerate(timestamps):
                    out_path = work / f"frame_{idx:02d}.jpg"
                    cmd.extend([
                        "-map",
                        f"{idx}:v:0",
                        "-an",
                        "-sn",
                        "-dn",
                        "-threads",
                        "1",
                        "-frames:v",
                        "1",
                        "-vf",
                        scale_filter,
                        "-q:v",
                        "3",
                        str(out_path),
                    ])
                    planned_outputs.append((out_path, ts))
            else:
                pattern = work / "frame_%02d.jpg"
                cmd = [
                    ffmpeg_bin,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-filter_threads",
                    "1",
                    "-threads",
                    "1",
                    "-protocol_whitelist",
                    _FFMPEG_PROTOCOL_WHITELIST,
                    "-skip_frame",
                    "nokey",
                    "-t",
                    str(VIDEO_FALLBACK_MAX_SECONDS),
                    "-i",
                    str(video_path),
                    "-an",
                    "-sn",
                    "-dn",
                    "-threads",
                    "1",
                    "-vf",
                    scale_filter,
                    "-fps_mode",
                    "vfr",
                    "-frames:v",
                    str(frame_count),
                    "-q:v",
                    "3",
                    str(pattern),
                ]

            try:
                await _run_subprocess(cmd, timeout=min(FFMPEG_TIMEOUT_SECONDS, remaining))
            except TimeoutError:
                return [], "Video keyframe extraction timed out.", True
            except OSError:
                return [], "Video keyframe extraction failed to start ffmpeg.", True

            frames = await asyncio.to_thread(
                _decode_extracted_frames,
                work,
                planned_outputs,
                frame_count=frame_count,
                max_side=max_side,
            )
    finally:
        sem.release()

    if not frames:
        return [], "Video keyframes could not be extracted from this video.", True
    return frames, None, False


async def load_lot_media(spec: dict[str, Any], *, deadline: float) -> list[dict[str, Any]]:
    """Fetch selected photos (and optional video frames) and build MCP content blocks."""
    lot_id = str(spec["lot_id"])
    supplier = str(spec["supplier"])
    external_id = str(spec["external_id"])
    title = str(spec["title"])
    url = str(spec["url"])
    total_photos = int(spec["total_photos"])
    total_videos = int(spec["total_videos"])
    max_side = int(spec["max_side"])
    include_video_frames = bool(spec["include_video_frames"])
    video_frame_count = int(spec["video_frame_count"])
    selected_photos: list[tuple[int, str]] = [(int(idx), str(u)) for idx, u in spec["selected_photos"]]
    skipped_photo_indices: list[int] = [int(i) for i in spec["skipped_photo_indices"]]
    video_urls: list[str] = [str(u) for u in spec["video_urls"]]

    semaphore = asyncio.Semaphore(PHOTO_FETCH_CONCURRENCY)
    photo_results: list[dict[str, Any]] = []
    video_frames_raw: list[dict[str, Any]] = []
    video_index_used: int | None = None
    video_note: str | None = None
    video_note_is_error = False

    async with httpx.AsyncClient(
        timeout=IMAGE_FETCH_TIMEOUT_SECONDS,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        async def fetch_one(idx: int, photo_url: str) -> dict[str, Any]:
            async with semaphore:
                try:
                    jpeg_bytes, width, height = await _fetch_photo(
                        client, photo_url, max_side=max_side, deadline=deadline,
                    )
                    return {
                        "index": idx,
                        "status": "ok",
                        "jpeg": jpeg_bytes,
                        "width": width,
                        "height": height,
                    }
                except Exception as exc:
                    # One failed photo must not fail the rest of the lot.
                    return {
                        "index": idx,
                        "status": "failed",
                        "reason": _safe_error_reason(exc),
                    }

        if selected_photos:
            photo_results = list(
                await asyncio.gather(*(fetch_one(idx, photo_url) for idx, photo_url in selected_photos))
            )

        if include_video_frames:
            if not video_urls:
                video_note = "Lot has no stored videos to sample."
            else:
                direct_videos = [
                    (v_idx, v_url)
                    for v_idx, v_url in enumerate(video_urls)
                    if not _is_hls_playlist_url(v_url)
                ]
                if not direct_videos:
                    video_note = (
                        "Video keyframe extraction skipped: lot only has streaming playlist (.m3u8) URLs."
                    )
                else:
                    video_index_used, chosen_url = direct_videos[0]
                    video_frames_raw, video_note, video_note_is_error = await extract_video_keyframes(
                        client,
                        chosen_url,
                        frame_count=video_frame_count,
                        max_side=max_side,
                        deadline=deadline,
                    )

    photos_meta: list[dict[str, Any]] = []
    video_frames_meta: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = [
        {"type": "photo", "index": idx, "reason": "exceeded max_photos cap"}
        for idx in skipped_photo_indices
    ]
    failed: list[dict[str, Any]] = []
    notes: list[str] = []
    media_blocks: list[dict[str, Any]] = []

    total_image_bytes = 0
    payload_capped = False

    for entry in photo_results:
        idx = entry["index"]
        pos = f"{idx + 1}/{total_photos}"
        if entry["status"] == "ok":
            jpeg_bytes: bytes = entry["jpeg"]
            if total_image_bytes > 0 and total_image_bytes + len(jpeg_bytes) > MAX_TOTAL_IMAGE_BYTES:
                reason = "payload size limit reached"
                payload_capped = True
                photos_meta.append({"index": idx, "position": pos, "status": "skipped", "reason": reason})
                skipped.append({"type": "photo", "index": idx, "reason": reason})
                media_blocks.append({"type": "text", "text": f"Photo {pos} (index {idx}) skipped: {reason}."})
                continue
            total_image_bytes += len(jpeg_bytes)
            photos_meta.append({
                "index": idx,
                "position": pos,
                "status": "ok",
                "width": entry["width"],
                "height": entry["height"],
            })
            media_blocks.append({"type": "text", "text": f"Photo {pos} (index {idx})"})
            media_blocks.append({
                "type": "image",
                "mimeType": "image/jpeg",
                "data": base64.b64encode(jpeg_bytes).decode("ascii"),
            })
        else:
            reason = str(entry["reason"])
            photos_meta.append({"index": idx, "position": pos, "status": "failed", "reason": reason})
            failed.append({"type": "photo", "index": idx, "reason": reason})
            media_blocks.append({
                "type": "text",
                "text": f"Photo {pos} (index {idx}) could not be loaded: {reason}.",
            })

    if video_frames_raw and video_index_used is not None:
        frame_total = len(video_frames_raw)
        for f_idx, frame in enumerate(video_frames_raw):
            jpeg_bytes = frame["jpeg"]
            if total_image_bytes > 0 and total_image_bytes + len(jpeg_bytes) > MAX_TOTAL_IMAGE_BYTES:
                reason = "payload size limit reached"
                payload_capped = True
                skipped.append({"type": "video_frame", "video_index": video_index_used, "frame_index": f_idx, "reason": reason})
                continue
            total_image_bytes += len(jpeg_bytes)
            ts = frame["timestamp_seconds"]
            ts_suffix = f" ({ts:.1f}s)" if ts is not None else ""
            label = f"Video {video_index_used + 1}/{total_videos} frame {f_idx + 1}/{frame_total}{ts_suffix}"
            video_frames_meta.append({
                "video_index": video_index_used,
                "frame_index": f_idx,
                "timestamp_seconds": ts,
                "width": frame["width"],
                "height": frame["height"],
                "label": label,
            })
            media_blocks.append({"type": "text", "text": label})
            media_blocks.append({
                "type": "image",
                "mimeType": "image/jpeg",
                "data": base64.b64encode(jpeg_bytes).decode("ascii"),
            })
        if total_videos > 1:
            for extra_v_idx in range(total_videos):
                if extra_v_idx != video_index_used:
                    skipped.append({
                        "type": "video",
                        "index": extra_v_idx,
                        "reason": "only the primary walkthrough video is sampled per call",
                    })
            notes.append(f"Sampled video {video_index_used + 1} of {total_videos} ({len(video_frames_meta)} keyframes).")

    if video_note:
        notes.append(video_note)
        if video_note_is_error:
            failed.append({"type": "video", "index": video_index_used or 0, "reason": video_note})
        media_blocks.append({"type": "text", "text": video_note})

    if skipped_photo_indices:
        notes.append(
            f"Showing {len(selected_photos)} of {total_photos} photos; pass photo_indices to view the remaining photos."
        )
    if payload_capped:
        notes.append("Some images were omitted to stay within MCP payload limits; lower max_side or pass photo_indices.")
    if total_photos == 0 and total_videos == 0:
        notes.append("This lot has no stored photos or videos.")
    elif total_photos == 0 and total_videos > 0 and not include_video_frames:
        notes.append(f"This lot has 0 photos and {total_videos} video(s); set include_video_frames=true to inspect video keyframes.")
    elif total_videos > 0 and not include_video_frames:
        notes.append(f"Lot also has {total_videos} video(s); set include_video_frames=true to sample walkthrough keyframes.")

    summary: dict[str, Any] = {
        "lot_id": lot_id,
        "supplier": supplier,
        "external_id": external_id,
        "title": title,
        "url": url,
        "max_side": max_side,
        "total_photos": total_photos,
        "total_videos": total_videos,
        "returned_photo_count": sum(1 for item in photos_meta if item["status"] == "ok"),
        "returned_video_frame_count": len(video_frames_meta),
        "photos": photos_meta,
        "video_frames": video_frames_meta,
        "skipped": skipped,
        "failed": failed,
        "notes": notes,
    }
    return [{"type": "text", "text": json.dumps(summary, indent=2, default=str)}, *media_blocks]
