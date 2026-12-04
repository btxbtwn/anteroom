"""Camera-sized photos are accepted and stored at web size."""
import io
import math

import numpy as np
import pytest
from fastapi import HTTPException
from PIL import Image, ImageDraw

from anteroom.providers.xiaomi_mimo import VISION_MAX_SIDE
from anteroom.services import hosted_photos, image_decode


def jpeg(width: int, height: int) -> bytes:
    output = io.BytesIO()
    Image.new('RGB', (width, height), 'navy').save(output, 'JPEG', quality=60)
    return output.getvalue()


def _photographic_jpeg(width: int = 4032, height: int = 3024) -> bytes:
    """Deterministic high-detail synthetic camera photo (gradients, fabric weave, sharp edges, noise)."""
    rng = np.random.default_rng(42)
    y, x = np.mgrid[0:height, 0:width]
    r = 180 + 40 * np.sin(x / 600.0) * np.cos(y / 500.0)
    g = 150 + 35 * np.sin((x + 300) / 550.0)
    b = 130 + 45 * np.cos(y / 450.0)
    weave = 12 * np.sin(x * 0.7) * np.sin(y * 0.7) + 8 * np.sin((x + y) * 0.35)
    noise = rng.normal(0, 5.5, (height, width, 3))
    arr = np.stack([r + weave, g + weave, b + weave], axis=-1) + noise
    img = Image.fromarray(arr.clip(0, 255).astype(np.uint8), 'RGB')
    draw = ImageDraw.Draw(img)
    draw.rectangle([1400, 900, 2600, 1400], fill=(245, 245, 242), outline=(40, 40, 40), width=4)
    for i in range(0, 1200, 15):
        tick_h = 80 if i % 120 == 0 else (50 if i % 60 == 0 else 25)
        draw.line([(1400 + i, 1500), (1400 + i, 1500 + tick_h)], fill=(20, 20, 20), width=2)
    output = io.BytesIO()
    img.save(output, 'JPEG', quality=95)
    return output.getvalue()


def _psnr(img_a: Image.Image, img_b: Image.Image) -> float:
    a = np.asarray(img_a.convert('RGB'), dtype=np.float64)
    b = np.asarray(img_b.convert('RGB'), dtype=np.float64)
    mse = float(np.mean((a - b) ** 2))
    return float('inf') if mse == 0 else 10.0 * math.log10((255.0 ** 2) / mse)


@pytest.mark.parametrize('size', [(4500, 6000), (6000, 6000), (6000, 8000)])
def test_camera_photos_are_accepted_and_shrunk(size):
    # A seller's Mac held 27 and 36 megapixel photos; refusing them stopped a move.
    assert hosted_photos.MAX_SIDE == 2048
    assert hosted_photos.MAX_SIDE > VISION_MAX_SIDE
    data, width, height = hosted_photos.normalize(jpeg(*size))
    assert max(width, height) == hosted_photos.MAX_SIDE
    with Image.open(io.BytesIO(data)) as stored:
        assert stored.format == 'JPEG' and stored.size == (width, height)


def test_normalized_jpeg_is_progressive_optimized_and_substantially_smaller():
    source = _photographic_jpeg()

    # Baseline matching the old hosted encoding: 2400px, quality=90, unoptimized, non-progressive.
    baseline_img, _size = image_decode.decode(source, max_side=2400)
    baseline_buf = io.BytesIO()
    baseline_img.convert('RGB').save(baseline_buf, format='JPEG', quality=90)
    baseline_bytes = baseline_buf.getvalue()

    data, width, height = hosted_photos.normalize(source)
    assert (width, height) == (2048, 1536)

    with Image.open(io.BytesIO(data)) as stored:
        assert stored.format == 'JPEG'
        assert stored.size == (2048, 1536)
        assert stored.info.get('progressive') or stored.info.get('progression')
        assert not stored.getexif()

        # Verify optimized progressive encoding beats standard unoptimized baseline at the same size & quality.
        resized_ref, _ = image_decode.decode(source, max_side=hosted_photos.MAX_SIDE)
        unoptimized_buf = io.BytesIO()
        resized_ref.convert('RGB').save(
            unoptimized_buf,
            format='JPEG',
            quality=image_decode.NORMALIZED_JPEG_QUALITY,
            optimize=False,
            progressive=False,
        )
        assert len(data) < len(unoptimized_buf.getvalue())

        # Verify at least 40% byte reduction vs the old 2400px q=90 baseline without degrading fidelity.
        savings_ratio = 1.0 - (len(data) / len(baseline_bytes))
        assert savings_ratio >= 0.40, f'Expected >=40% savings, got {savings_ratio:.1%}'
        assert _psnr(resized_ref, stored) >= 35.0


def test_normalized_jpeg_flattens_transparency_onto_white():
    rgba = Image.new('RGBA', (200, 100), (0, 0, 0, 0))
    rgba.paste((10, 20, 30, 255), (50, 25, 150, 75))
    buf = io.BytesIO()
    rgba.save(buf, format='PNG')

    data, width, height = hosted_photos.normalize(buf.getvalue())
    assert (width, height) == (200, 100)
    with Image.open(io.BytesIO(data)) as stored:
        assert stored.format == 'JPEG'
        assert stored.info.get('progressive') or stored.info.get('progression')
        corner = stored.getpixel((5, 5))
        assert isinstance(corner, tuple) and all(channel >= 250 for channel in corner)


def test_normalized_jpeg_flattens_rgb_color_key_transparency_onto_white():
    rgb = Image.new('RGB', (200, 100), (0, 0, 0))
    rgb.paste((10, 20, 30), (50, 25, 150, 75))
    buf = io.BytesIO()
    rgb.save(buf, format='PNG', transparency=(0, 0, 0))
    with Image.open(io.BytesIO(buf.getvalue())) as source:
        assert source.mode == 'RGB' and 'transparency' in source.info

    data, width, height = hosted_photos.normalize(buf.getvalue())
    assert (width, height) == (200, 100)
    with Image.open(io.BytesIO(data)) as stored:
        corner = stored.getpixel((5, 5))
        assert isinstance(corner, tuple) and all(channel >= 250 for channel in corner)
        center = stored.getpixel((100, 50))
        assert isinstance(center, tuple) and all(channel <= 60 for channel in center)


def test_oversized_images_are_still_refused():
    with pytest.raises(HTTPException) as refused:
        hosted_photos.normalize(jpeg(8000, 7000))
    assert refused.value.status_code == 422
    assert '50 megapixels' in refused.value.detail
