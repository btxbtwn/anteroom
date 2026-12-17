"""Decode untrusted photos with bounded memory, on the Mac and the hosted API alike."""
from __future__ import annotations

import io
import os
import threading
from datetime import UTC, datetime

from PIL import Image, ImageOps

_EXIF_IFD_TAG = 0x8769
_EXIF_DATE_ORIGINAL = 36867
_EXIF_DATE_DIGITIZED = 36868
_EXIF_DATE_MODIFIED = 306


def extract_taken_at(data: bytes) -> datetime | None:
    """Extract EXIF DateTimeOriginal as naive UTC datetime before metadata is stripped.

    Never reads or returns GPS/location tags. Returns None if absent or unreadable.
    """
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in FORMATS:
                return None
            exif = image.getexif()
            if not exif:
                return None
            raw = None
            try:
                exif_ifd = exif.get_ifd(_EXIF_IFD_TAG)
                if exif_ifd:
                    raw = exif_ifd.get(_EXIF_DATE_ORIGINAL) or exif_ifd.get(_EXIF_DATE_DIGITIZED)
            except Exception:
                raw = None
            if raw is None:
                raw = exif.get(_EXIF_DATE_ORIGINAL) or exif.get(_EXIF_DATE_MODIFIED)
            if not isinstance(raw, str):
                return None
            cleaned = raw.strip().split("\x00", 1)[0].strip()
            if not cleaned:
                return None
            return datetime.strptime(cleaned[:19], "%Y:%m:%d %H:%M:%S").replace(tzinfo=UTC).replace(tzinfo=None)
    except Exception:
        return None

# Camera photos reach about 48 megapixels (6000×8000); larger is refused.
MAX_PIXELS = 50_000_000
FORMATS = frozenset({'JPEG', 'MPO', 'PNG', 'WEBP', 'HEIF', 'HEIC'})
DEFAULT_DECODE_CONCURRENCY = 2
# Balanced stored JPEG quality for hosted photos: visually lossless while
# keeping headroom for downstream marketplace re-compression and cutting byte size ~40-60%.
NORMALIZED_JPEG_QUALITY = 84


def _decode_concurrency() -> int:
    raw = os.environ.get('ANTEROOM_DECODE_CONCURRENCY')
    if raw is None or not raw.strip():
        return DEFAULT_DECODE_CONCURRENCY
    try:
        return max(1, int(raw.strip()))
    except ValueError:
        return DEFAULT_DECODE_CONCURRENCY


# Bounded concurrent decodes cap decoder memory while letting multiple sellers
# upload or import photos without serializing behind one global lock.
_decode_slot = threading.Semaphore(_decode_concurrency())


class ImageTooLargeError(ValueError):
    """Raised when an image exceeds MAX_PIXELS or triggers Pillow's decompression bomb limit."""


def decode(data: bytes, *, max_side: int | None = None) -> tuple[Image.Image, tuple[int, int]]:
    """An upright, loaded copy of ``data`` and the stored image's own size.

    With ``max_side`` the result is at most that many pixels on a side, and a
    JPEG decodes at a fraction of its size when that still covers it. Raises
    ``ValueError`` (specifically ``ImageTooLargeError`` past ``MAX_PIXELS``) for
    anything that is not a JPEG, PNG, WebP or HEIC photo of at most ``MAX_PIXELS``.
    """
    with _decode_slot:
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.format not in FORMATS:
                    raise ValueError('unsupported image format')
                # Respect Pillow's warning threshold without changing global filters.
                pillow_limit = Image.MAX_IMAGE_PIXELS
                limit = MAX_PIXELS if pillow_limit is None else min(MAX_PIXELS, pillow_limit)
                if image.width * image.height > limit:
                    raise ImageTooLargeError('image exceeds maximum pixel limit')
                size = image.size
                if max_side:
                    image.draft('RGB', (max_side, max_side))
                upright = ImageOps.exif_transpose(image)
                if max_side:
                    upright.thumbnail((max_side, max_side))
                upright.load()
                return upright, size
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise ImageTooLargeError('image exceeds maximum pixel limit') from exc
        except (OSError, SyntaxError) as exc:
            raise ValueError('not a valid image') from exc


def normalized_jpeg(
    data: bytes,
    *,
    max_side: int,
    quality: int = NORMALIZED_JPEG_QUALITY,
) -> tuple[bytes, int, int]:
    """An optimized progressive JPEG at most ``max_side`` px on a side, flattened onto white, without EXIF or location data."""
    image, _size = decode(data, max_side=max_side)
    if image.mode == 'RGB' and 'transparency' not in image.info:
        result = image
    else:
        rgba = image.convert('RGBA')
        result = Image.new('RGB', rgba.size, 'white')
        result.paste(rgba, mask=rgba.getchannel('A'))
    output = io.BytesIO()
    result.save(output, format='JPEG', quality=quality, optimize=True, progressive=True)
    return output.getvalue(), result.width, result.height


def jpeg(data: bytes, *, max_side: int | None = None, quality: int) -> bytes:
    """``data`` as an upright RGB JPEG, optionally shrunk to ``max_side``."""
    image, _size = decode(data, max_side=max_side)
    if image.mode not in ('RGB', 'L'):
        image = image.convert('RGB')
    output = io.BytesIO()
    image.save(output, format='JPEG', quality=quality, optimize=max_side is not None)
    return output.getvalue()
