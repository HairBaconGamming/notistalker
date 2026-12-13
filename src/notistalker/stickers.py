from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import struct
import tempfile
import threading
import time
import unicodedata
import warnings
from collections import Counter, OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Iterator

from PIL import Image, ImageChops, ImageOps, ImageSequence, features


MIB = 1024 * 1024

_STICKER_MIME_EXTENSIONS = {
    "image/webp": ".webp",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/jpeg": ".jpg",
}

_MIME_PATTERN = re.compile(r"[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+", re.IGNORECASE)
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
_SUFFIX_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

# Phiên bản định dạng render cache (tăng số này khi thay đổi thuật toán xuất WebP/PNG)
_RENDER_CACHE_VERSION = "v2"
_DEFAULT_UPLOAD_CACHE_TTL_S = 6 * 3600  # 6 giờ tái sử dụng URL CDN đã upload lên Zalo
_MAX_UPLOAD_CACHE_ENTRIES = 512
_AI_INDEX_CACHE_TTL_S = 15.0


def _sniff_image_mime(data: bytes) -> str:
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return ""


def fold_emotion(value: Any) -> str:
    """Compare Vietnamese emotion labels without tone marks or case."""
    text = " ".join(str(value or "").split()).casefold().replace("đ", "d")
    return "".join(
        char for char in unicodedata.normalize("NFD", text) if unicodedata.category(char) != "Mn"
    )


class StickerLimits:
    MAX_SOURCE_BYTES = 50 * MIB
    MAX_FRAME_PIXELS = 16_777_216
    MAX_TOTAL_DECODED_PIXELS = 33_554_432
    MAX_FRAMES = 120
    MAX_DURATION_MS = 15_000
    MAX_OUTPUT_BYTES = 10 * MIB
    MAX_REMOTE_GIF_BYTES = 10 * MIB

    # Zalo custom stickers are always square (1:1) and only accept these pixel
    # sizes. 256 is the size the reference sticker studio ships with, so library
    # stickers converted on the 512 px canvas are sent at that size.
    SEND_SIDES = (128, 256, 384, 512)
    DEFAULT_SEND_SIDE = 256

    CANVAS_WIDTH = 512
    CANVAS_HEIGHT = 512
    CONTENT_WIDTH = 448
    CONTENT_HEIGHT = 448
    CANVAS_SIZE = (CANVAS_WIDTH, CANVAS_HEIGHT)
    CONTENT_BOX_SIZE = (CONTENT_WIDTH, CONTENT_HEIGHT)

    # Descriptive aliases for callers that prefer the wording used in the UI.
    MAX_PIXELS_PER_FRAME = MAX_FRAME_PIXELS
    MAX_SOURCE_PIXELS = MAX_FRAME_PIXELS
    CONTENT_SIZE = CONTENT_BOX_SIZE

    @staticmethod
    def send_side(width: Any, height: Any = None) -> int:
        """Pick the square Zalo sticker size for a stored sticker."""
        try:
            side = int(width)
            other = side if height is None else int(height)
        except (TypeError, ValueError):
            return StickerLimits.DEFAULT_SEND_SIDE
        if side == other and side in StickerLimits.SEND_SIDES:
            return side
        return StickerLimits.DEFAULT_SEND_SIDE


@dataclass(frozen=True, slots=True)
class ConvertedSticker:
    path: Path
    mime: str
    original_name: str
    width: int
    height: int
    size_bytes: int
    sha256: str
    is_animated: bool
    frame_count: int
    duration_ms: int
    loop_count: int
    source_format: str


class StickerConversionError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class _SourceInfo:
    format: str
    size: tuple[int, int]
    frame_count: int
    durations: tuple[int, ...]
    loop_count: int
    has_loop_extension: bool
    is_animated: bool


_FORMAT_EXTENSIONS = {
    "PNG": {".png"},
    "JPEG": {".jpg", ".jpeg", ".jpe", ".jfif"},
    "WEBP": {".webp"},
    "GIF": {".gif"},
}
_SUPPORTED_FORMATS = frozenset(_FORMAT_EXTENSIONS)
_TRANSPARENT = (0, 0, 0, 0)
_WHITE = (255, 255, 255, 255)


@contextmanager
def _reject_decompression_bombs() -> Iterator[None]:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        yield


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise StickerConversionError("cancelled", "Đã hủy chuyển đổi sticker.")


def _report(progress: Callable[[int, int], None] | None, done: int, total: int) -> None:
    if progress is not None:
        progress(done, total)


def _check_dimensions(size: tuple[int, int]) -> None:
    width, height = size
    if width <= 0 or height <= 0 or width * height > StickerLimits.MAX_FRAME_PIXELS:
        raise StickerConversionError(
            "dimensions_too_large",
            "Kích thước mỗi khung ảnh vượt quá giới hạn cho phép.",
        )


def _looks_like_svg(source: Path) -> bool:
    with source.open("rb") as handle:
        prefix = handle.read(512).lstrip().lower()
    return prefix.startswith(b"<svg") or (prefix.startswith(b"<?xml") and b"<svg" in prefix)


def _validate_extension(source: Path, source_format: str) -> None:
    if source.suffix.lower() not in _FORMAT_EXTENSIONS[source_format]:
        raise StickerConversionError(
            "format_mismatch",
            "Phần mở rộng tệp không khớp với định dạng ảnh thực tế.",
        )


def _preflight_gif(image: Image.Image, cancel: threading.Event | None) -> tuple[tuple[int, ...], int, bool]:
    source_size = image.size
    durations: list[int] = []
    total_pixels = 0
    index = 0
    while True:
        _check_cancel(cancel)
        try:
            image.seek(index)
        except EOFError:
            break
        if index >= StickerLimits.MAX_FRAMES:
            raise StickerConversionError(
                "too_many_frames",
                f"GIF vượt quá {StickerLimits.MAX_FRAMES} khung cho phép.",
            )
        _check_dimensions(image.size)
        if image.size != source_size:
            raise StickerConversionError("invalid_image", "Các khung GIF có kích thước không nhất quán.")
        image.load()
        duration = int(image.info.get("duration", 0))
        if duration < 0:
            raise StickerConversionError("invalid_image", "Thời lượng khung GIF không hợp lệ.")
        durations.append(duration)
        total_pixels += image.size[0] * image.size[1]
        if total_pixels > StickerLimits.MAX_TOTAL_DECODED_PIXELS:
            raise StickerConversionError(
                "too_many_pixels",
                "Tổng số điểm ảnh giải mã vượt quá giới hạn cho phép.",
            )
        if sum(durations) > StickerLimits.MAX_DURATION_MS:
            raise StickerConversionError(
                "duration_too_long",
                "Thời lượng GIF vượt quá 15 giây cho phép.",
            )
        index += 1
    if not durations:
        raise StickerConversionError("invalid_image", "GIF không có khung ảnh hợp lệ.")
    loop_count = int(image.info.get("loop", 0))
    return tuple(durations), loop_count, "loop" in image.info


def _inspect_source(source: Path, cancel: threading.Event | None) -> _SourceInfo:
    _check_cancel(cancel)
    try:
        if not source.is_file():
            raise StickerConversionError("invalid_source", "Tệp nguồn không tồn tại hoặc không phải là tệp ảnh.")
        source_size = source.stat().st_size
        if source_size > StickerLimits.MAX_SOURCE_BYTES:
            raise StickerConversionError("too_large", "Tệp nguồn vượt quá 50 MiB cho phép.")
        if source_size == 0:
            raise StickerConversionError("invalid_image", "Tệp ảnh rỗng không thể chuyển đổi.")
        if _looks_like_svg(source):
            raise StickerConversionError("unsupported_format", "Định dạng SVG không được hỗ trợ.")
        with _reject_decompression_bombs():
            with Image.open(source) as probe:
                source_format = str(probe.format or "").upper()
                if source_format not in _SUPPORTED_FORMATS:
                    raise StickerConversionError(
                        "unsupported_format",
                        "Chỉ hỗ trợ ảnh PNG, JPG, WebP tĩnh và GIF.",
                    )
                _validate_extension(source, source_format)
                _check_dimensions(probe.size)
                probe.verify()

            with Image.open(source) as image:
                actual_format = str(image.format or "").upper()
                if actual_format != source_format:
                    raise StickerConversionError("invalid_image", "Nội dung tệp ảnh đã thay đổi khi kiểm tra.")
                _check_dimensions(image.size)
                if actual_format == "GIF":
                    durations, loop_count, has_loop = _preflight_gif(image, cancel)
                    frame_count = len(durations)
                    return _SourceInfo(
                        actual_format,
                        image.size,
                        frame_count,
                        durations,
                        loop_count,
                        has_loop,
                        frame_count > 1,
                    )
                if int(getattr(image, "n_frames", 1)) > 1:
                    raise StickerConversionError(
                        "animated_not_supported",
                        "Ảnh động APNG và WebP không được hỗ trợ; vui lòng dùng GIF.",
                    )
                image.load()
                return _SourceInfo(actual_format, image.size, 1, (0,), 0, False, False)
    except StickerConversionError:
        raise
    except Image.DecompressionBombError as error:
        raise StickerConversionError("decompression_bomb", "Ảnh có dữ liệu giải nén quá lớn.") from error
    except Image.DecompressionBombWarning as error:
        raise StickerConversionError("decompression_bomb", "Ảnh có dữ liệu giải nén quá lớn.") from error
    except Image.UnidentifiedImageError as error:
        raise StickerConversionError("invalid_image", "Không đọc được dữ liệu ảnh hợp lệ.") from error
    except (EOFError, SyntaxError, ValueError) as error:
        raise StickerConversionError("invalid_image", "Dữ liệu ảnh bị hỏng hoặc không hợp lệ.") from error
    except OSError as error:
        raise StickerConversionError("invalid_source", "Không thể đọc tệp ảnh nguồn.") from error


def _load_static(source: Path, source_format: str, cancel: threading.Event | None) -> Image.Image:
    _check_cancel(cancel)
    with _reject_decompression_bombs(), Image.open(source) as image:
        if str(image.format or "").upper() != source_format:
            raise StickerConversionError("invalid_image", "Nội dung tệp ảnh đã thay đổi khi chuyển đổi.")
        image.load()
        oriented = ImageOps.exif_transpose(image)
        rgba = oriented.convert("RGBA")
        rgba.load()
        return rgba


def _coalesce_gif(
    source: Path,
    info: _SourceInfo,
    cancel: threading.Event | None,
    progress: Callable[[int, int], None] | None,
) -> list[Image.Image]:
    frames: list[Image.Image] = []
    total = info.frame_count + 2
    _report(progress, 0, total)
    with _reject_decompression_bombs(), Image.open(source) as image:
        if str(image.format or "").upper() != "GIF" or image.size != info.size:
            raise StickerConversionError("invalid_image", "Nội dung GIF đã thay đổi khi chuyển đổi.")
        for index, frame in enumerate(ImageSequence.Iterator(image)):
            _check_cancel(cancel)
            if index >= info.frame_count:
                raise StickerConversionError("invalid_image", "Số khung GIF thay đổi khi chuyển đổi.")
            _check_dimensions(frame.size)
            if frame.size != info.size:
                raise StickerConversionError("invalid_image", "Các khung GIF có kích thước không nhất quán.")
            frame.load()
            # Pillow's GIF loader applies the preceding frame's disposal before
            # composing this tile, so convert() yields a full coalesced canvas.
            rgba = frame.convert("RGBA")
            rgba.load()
            frames.append(rgba)
            _report(progress, index + 1, total)
    if len(frames) != info.frame_count:
        raise StickerConversionError("invalid_image", "Không đọc đủ các khung của GIF.")
    return frames


def _perimeter_samples(frame: Image.Image) -> list[tuple[int, int, int, int]]:
    width, height = frame.size
    pixels = frame.load()
    samples: list[tuple[int, int, int, int]] = []
    step_x = max(1, width // 128)
    step_y = max(1, height // 128)
    for x in range(0, width, step_x):
        samples.append(pixels[x, 0])
        if height > 1:
            samples.append(pixels[x, height - 1])
    for y in range(1, height - 1, step_y):
        samples.append(pixels[0, y])
        if width > 1:
            samples.append(pixels[width - 1, y])
    return samples


def _rgb_dist_sq(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    dr = a[0] - b[0]
    dg = a[1] - b[1]
    db = a[2] - b[2]
    return dr * dr + dg * dg + db * db


def _detect_perimeter_bg_color(
    frame: Image.Image,
    tolerance: int = 36,
) -> tuple[int, int, int] | None:
    samples = _perimeter_samples(frame)
    if not samples:
        return None
    transparent_count = sum(1 for _r, _g, _b, a in samples if a < 128)
    if transparent_count >= len(samples) * 0.4:
        return None
    opaque = [(r, g, b) for r, g, b, a in samples if a >= 128]
    if not opaque:
        return None
    buckets = Counter((r >> 3, g >> 3, b >> 3) for r, g, b in opaque)
    top_bucket, _count = buckets.most_common(1)[0]
    matching = [rgb for rgb in opaque if (rgb[0] >> 3, rgb[1] >> 3, rgb[2] >> 3) == top_bucket]
    candidate = (
        sum(rgb[0] for rgb in matching) // len(matching),
        sum(rgb[1] for rgb in matching) // len(matching),
        sum(rgb[2] for rgb in matching) // len(matching),
    )
    tol_sq = 3 * tolerance * tolerance
    matched_ratio = sum(1 for rgb in opaque if _rgb_dist_sq(rgb, candidate) <= tol_sq) / len(samples)
    if matched_ratio < 0.35:
        return None
    width, height = frame.size
    corners = [
        frame.getpixel((0, 0)),
        frame.getpixel((width - 1, 0)),
        frame.getpixel((0, height - 1)),
        frame.getpixel((width - 1, height - 1)),
    ]
    matching_corners = sum(
        1 for r, g, b, a in corners if a >= 128 and _rgb_dist_sq((r, g, b), candidate) <= tol_sq
    )
    if matching_corners < 2 and matched_ratio < 0.55:
        return None
    return candidate


def _compute_bg_alpha_mask(
    frame: Image.Image,
    bg_color: tuple[int, int, int],
    tolerance: int,
) -> Image.Image:
    width, height = frame.size
    total_px = width * height
    buf = frame.tobytes()
    visited = bytearray(total_px)
    alpha_mask = bytearray(b"\xff") * total_px
    tol_sq = 3 * tolerance * tolerance
    feather = 18
    soft_tol_sq = 3 * (tolerance + feather) * (tolerance + feather)
    inv_feather = 255.0 / feather
    bg_r, bg_g, bg_b = bg_color
    queue: deque[int] = deque()
    popleft = queue.popleft
    append = queue.append
    w_minus_1 = width - 1
    h_minus_1 = height - 1

    def try_seed(idx: int) -> None:
        if visited[idx]:
            return
        off = idx << 2
        if buf[off + 3] < 128:
            visited[idx] = 1
            alpha_mask[idx] = 0
            append(idx)
            return
        dr = buf[off] - bg_r
        dg = buf[off + 1] - bg_g
        db = buf[off + 2] - bg_b
        if dr * dr + dg * dg + db * db <= tol_sq:
            visited[idx] = 1
            alpha_mask[idx] = 0
            append(idx)

    bottom_row_offset = h_minus_1 * width
    for x in range(width):
        try_seed(x)
        if height > 1:
            try_seed(bottom_row_offset + x)
    for y in range(1, h_minus_1):
        row_off = y * width
        try_seed(row_off)
        if width > 1:
            try_seed(row_off + w_minus_1)

    while queue:
        idx = popleft()
        y, x = divmod(idx, width)
        # Kiểm tra trực tiếp 4 hướng lân cận để tránh cấp phát list mỗi pixel
        for n_idx in (
            idx - 1 if x > 0 else -1,
            idx + 1 if x < w_minus_1 else -1,
            idx - width if y > 0 else -1,
            idx + width if y < h_minus_1 else -1,
        ):
            if n_idx < 0 or visited[n_idx]:
                continue
            off = n_idx << 2
            if buf[off + 3] < 128:
                visited[n_idx] = 1
                alpha_mask[n_idx] = 0
                append(n_idx)
                continue
            dr = buf[off] - bg_r
            dg = buf[off + 1] - bg_g
            db = buf[off + 2] - bg_b
            dist_sq = dr * dr + dg * dg + db * db
            if dist_sq <= tol_sq:
                visited[n_idx] = 1
                alpha_mask[n_idx] = 0
                append(n_idx)
            elif dist_sq <= soft_tol_sq:
                # Feather immediate boundary pixels to reduce halos on anti-aliased edges.
                attenuated = round(((dist_sq / 3.0) ** 0.5 - tolerance) * inv_feather)
                if attenuated < 0:
                    attenuated = 0
                elif attenuated > 255:
                    attenuated = 255
                if attenuated < alpha_mask[n_idx]:
                    alpha_mask[n_idx] = attenuated

    return Image.frombytes("L", (width, height), bytes(alpha_mask))


def _remove_background_from_frame(
    frame: Image.Image,
    bg_color: tuple[int, int, int] | None = None,
    tolerance: int = 36,
) -> Image.Image:
    rgba = frame if frame.mode == "RGBA" else frame.convert("RGBA")
    detected = bg_color if bg_color is not None else _detect_perimeter_bg_color(rgba, tolerance=tolerance)
    if detected is None:
        return rgba
    width, height = rgba.size
    max_side = max(width, height)
    # Tối ưu BFS flood-fill trên lưới 320px (nhanh gấp 4 lần 640px mà vẫn giữ biên mịn)
    if max_side > 320:
        scale = 320 / max_side
        small_size = (max(1, round(width * scale)), max(1, round(height * scale)))
        small = rgba.resize(small_size, Image.Resampling.BILINEAR)
        mask = _compute_bg_alpha_mask(small, detected, tolerance).resize((width, height), Image.Resampling.BILINEAR)
    else:
        mask = _compute_bg_alpha_mask(rgba, detected, tolerance)
    orig_alpha = rgba.getchannel("A")
    new_alpha = ImageChops.darker(orig_alpha, mask)
    cleaned = rgba.copy()
    cleaned.putalpha(new_alpha)
    # Zero RGB under fully transparent pixels so cropping and compression stay clean.
    transparent_canvas = Image.new("RGBA", rgba.size, _TRANSPARENT)
    return Image.composite(cleaned, transparent_canvas, new_alpha)


def _content_bbox(frame: Image.Image) -> tuple[int, int, int, int] | None:
    width, height = frame.size
    alpha = frame.getchannel("A")
    alpha_bbox = alpha.getbbox()
    if alpha_bbox is None:
        return None
    if alpha_bbox != (0, 0, width, height) or alpha.getextrema() != (255, 255):
        return alpha_bbox

    # Only remove an exactly uniform opaque perimeter. Near-background pixels
    # and photographic edges are deliberately retained.
    edge_color = frame.getpixel((0, 0))
    strips = (
        frame.crop((0, 0, width, 1)),
        frame.crop((0, height - 1, width, height)),
        frame.crop((0, 0, 1, height)),
        frame.crop((width - 1, 0, width, height)),
    )
    if any(strip.getextrema() != tuple((value, value) for value in edge_color) for strip in strips):
        return (0, 0, width, height)
    background = Image.new("RGBA", frame.size, edge_color)
    bbox = ImageChops.difference(frame, background).getbbox(alpha_only=False)
    return bbox


def _content_side(side: int) -> int:
    """Content box that keeps a small transparent margin inside a square canvas."""
    return max(1, round(side * 7 / 8))


def _fit(frame: Image.Image, side: int = StickerLimits.CANVAS_WIDTH) -> Image.Image:
    width, height = frame.size
    limit = _content_side(side)
    scale = min(limit / width, limit / height)
    new_size = (
        max(1, min(limit, round(width * scale))),
        max(1, min(limit, round(height * scale))),
    )
    if new_size == frame.size:
        return frame.copy()
    return frame.resize(new_size, Image.Resampling.LANCZOS)


def _place_on_canvas(
    frame: Image.Image,
    transparent: bool,
    side: int = StickerLimits.CANVAS_WIDTH,
) -> Image.Image:
    canvas = Image.new("RGBA", (side, side), _TRANSPARENT if transparent else _WHITE)
    fitted = _fit(frame, side)
    position = ((side - fitted.width) // 2, (side - fitted.height) // 2)
    canvas.alpha_composite(fitted, position)
    return canvas


def _resolve_crop(crop: Any) -> tuple[float, float, float] | None:
    """Read a square crop as fractions of the frame (left, top, side)."""
    if crop is None:
        return None
    try:
        left, top, extent = (float(value) for value in crop)
    except (TypeError, ValueError):
        raise StickerConversionError("invalid_crop", "Vùng cắt sticker không hợp lệ.") from None
    if not all(value == value for value in (left, top, extent)) or extent <= 0:
        raise StickerConversionError("invalid_crop", "Vùng cắt sticker không hợp lệ.")
    left = min(max(left, 0.0), 1.0)
    top = min(max(top, 0.0), 1.0)
    return (left, top, min(extent, 1.0))


def _crop_to_square(
    frame: Image.Image,
    crop: tuple[float, float, float],
    side: int,
) -> Image.Image:
    """Crop the chosen square region and scale it to the sticker size."""
    width, height = frame.size
    box_side = max(8, min(round(width * crop[2]), min(width, height)))
    left = min(round(width * crop[0]), max(0, width - box_side))
    top = min(round(height * crop[1]), max(0, height - box_side))
    region = frame.crop((left, top, left + box_side, top + box_side))
    if region.getchannel("A").getextrema()[1] == 0:
        raise StickerConversionError("blank_image", "Vùng cắt không có nội dung nhìn thấy.")
    if region.size != (side, side):
        region = region.resize((side, side), Image.Resampling.LANCZOS)
    return region


def _flat_background(frame: Image.Image) -> tuple[int, int, int] | None:
    """Return a flat white sheet that can be stripped, else None to keep the art."""
    alpha = frame.getchannel("A").getextrema()
    if alpha == (0, 0):
        return None
    color = _detect_perimeter_bg_color(frame)
    if color is None:
        return None
    # Only strip the flat white/near-white sheets screenshots and exported
    # stickers come with; flat colour artwork keeps its own fills.
    if min(color) < 228 or max(color) - min(color) > 20:
        return None
    return color


def _place_on_send_canvas(frame: Image.Image, side: int, limit: int | None = None) -> Image.Image:
    """Fit art onto one of Zalo's square sticker sizes."""
    limit = max(1, min(side, limit or side))
    width, height = frame.size
    scale = min(limit / width, limit / height)
    size = (
        max(1, min(limit, round(width * scale))),
        max(1, min(limit, round(height * scale))),
    )
    fitted = frame.copy() if size == frame.size else frame.resize(size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (side, side), _TRANSPARENT)
    canvas.alpha_composite(fitted, ((side - fitted.width) // 2, (side - fitted.height) // 2))
    return canvas


def _convert_static(
    source: Path,
    info: _SourceInfo,
    cancel: threading.Event | None,
    *,
    remove_background: bool = False,
    crop: tuple[float, float, float] | None = None,
    side: int = StickerLimits.CANVAS_WIDTH,
) -> Image.Image:
    frame = _load_static(source, info.format, cancel)
    if remove_background:
        frame = _remove_background_from_frame(frame)
    if crop is not None:
        return _crop_to_square(frame, crop, side)
    bbox = _content_bbox(frame)
    if bbox is None:
        raise StickerConversionError("blank_image", "Ảnh trống hoặc hoàn toàn trong suốt không thể tạo sticker.")
    transparent = remove_background or frame.getchannel("A").getextrema()[0] < 255
    return _place_on_canvas(frame.crop(bbox), transparent, side)


def _convert_animated(
    source: Path,
    info: _SourceInfo,
    cancel: threading.Event | None,
    progress: Callable[[int, int], None] | None,
    *,
    remove_background: bool = False,
    crop: tuple[float, float, float] | None = None,
    side: int = StickerLimits.CANVAS_WIDTH,
) -> list[Image.Image]:
    frames = _coalesce_gif(source, info, cancel, progress)
    total = info.frame_count + 2
    if remove_background:
        bg_color = None
        for frame in frames:
            bg_color = _detect_perimeter_bg_color(frame)
            if bg_color is not None:
                break
        cleaned_frames: list[Image.Image] = []
        for frame in frames:
            _check_cancel(cancel)
            cleaned_frames.append(_remove_background_from_frame(frame, bg_color=bg_color))
        frames = cleaned_frames
    union: tuple[int, int, int, int] | None = None
    if crop is None:
        boxes: list[tuple[int, int, int, int] | None] = []
        for frame in frames:
            _check_cancel(cancel)
            boxes.append(_content_bbox(frame))
        visible_boxes = [box for box in boxes if box is not None]
        if not visible_boxes:
            raise StickerConversionError("blank_image", "GIF trống hoặc hoàn toàn trong suốt không thể tạo sticker.")
        union = (
            min(box[0] for box in visible_boxes),
            min(box[1] for box in visible_boxes),
            max(box[2] for box in visible_boxes),
            max(box[3] for box in visible_boxes),
        )
    transparent = remove_background or any(frame.getchannel("A").getextrema()[0] < 255 for frame in frames)
    output_frames: list[Image.Image] = []
    for frame in frames:
        _check_cancel(cancel)
        if crop is not None:
            output_frames.append(_crop_to_square(frame, crop, side))
        else:
            output_frames.append(_place_on_canvas(frame.crop(union), transparent, side))
    _report(progress, info.frame_count + 1, total)
    return output_frames


def _skip_gif_subblocks(data: bytes, position: int) -> int:
    while position < len(data):
        size = data[position]
        position += 1
        if size == 0:
            return position
        position += size
        if position > len(data):
            break
    raise StickerConversionError("output_failed", "Không thể tạo dữ liệu GIF đầu ra.")


def _extract_single_gif_frame(data: bytes) -> bytes:
    if len(data) < 14 or not data.startswith((b"GIF87a", b"GIF89a")):
        raise StickerConversionError("output_failed", "Không thể tạo dữ liệu GIF đầu ra.")
    packed = data[10]
    position = 13
    if packed & 0x80:
        position += 3 * (2 ** ((packed & 7) + 1))
    start = position
    image_count = 0
    while position < len(data):
        marker = data[position]
        position += 1
        if marker == 0x3B:
            if image_count != 1:
                raise StickerConversionError("output_failed", "Không thể tạo dữ liệu GIF đầu ra.")
            return data[start : position - 1]
        if marker == 0x21:
            if position >= len(data):
                break
            position += 1
            position = _skip_gif_subblocks(data, position)
            continue
        if marker != 0x2C or position + 9 > len(data):
            break
        image_count += 1
        descriptor = data[position : position + 9]
        flags = descriptor[8]
        position += 9
        if flags & 0x80:
            position += 3 * (2 ** ((flags & 7) + 1))
        if position >= len(data):
            break
        position = _skip_gif_subblocks(data, position + 1)
    raise StickerConversionError("output_failed", "Không thể tạo dữ liệu GIF đầu ra.")


def _gif_palette_frame(frame: Image.Image, transparent: bool) -> Image.Image:
    rgb = frame.convert("RGB")
    colors = 255 if transparent else 256
    paletted = rgb.quantize(colors=colors, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
    palette = list(paletted.getpalette() or [])
    if transparent:
        palette = palette[: 3 * colors]
        palette.extend([0, 0, 0])
    else:
        palette = palette[: 3 * colors]
    palette.extend([0] * (768 - len(palette)))
    paletted.putpalette(palette)
    if transparent:
        alpha = frame.getchannel("A").point(lambda value: 255 if value < 128 else 0)
        paletted.paste(255, mask=alpha)
        paletted.info["transparency"] = 255
    paletted.info.clear()
    if transparent:
        paletted.info["transparency"] = 255
    return paletted


def _encode_gif(
    frames: list[Image.Image],
    durations: tuple[int, ...],
    loop_count: int,
    has_loop_extension: bool,
    transparent: bool,
    side: int,
    cancel: threading.Event | None,
) -> bytes:
    # Pillow's multi-frame GIF writer merges visually identical adjacent
    # frames. Encoding each frame separately and joining standard GIF blocks
    # preserves every source frame, including repeated frames and zero delays.
    width = height = side
    payload = bytearray(b"GIF89a" + struct.pack("<HHBBB", width, height, 0x70, 0, 0))
    if has_loop_extension:
        payload.extend(b"\x21\xFF\x0BNETSCAPE2.0\x03\x01" + struct.pack("<H", loop_count) + b"\x00")
    for index, (frame, duration) in enumerate(zip(frames, durations, strict=True)):
        _check_cancel(cancel)
        paletted = _gif_palette_frame(frame, transparent)
        encoded = BytesIO()
        paletted.save(
            encoded,
            format="GIF",
            duration=duration,
            disposal=2,
            transparency=255 if transparent else None,
            include_color_table=True,
            optimize=False,
            interlace=False,
        )
        payload.extend(_extract_single_gif_frame(encoded.getvalue()))
        if len(payload) > StickerLimits.MAX_OUTPUT_BYTES:
            raise StickerConversionError("output_too_large", "Sticker đầu ra vượt quá 10 MiB cho phép.")
        _check_cancel(cancel)
    payload.append(0x3B)
    if len(payload) > StickerLimits.MAX_OUTPUT_BYTES:
        raise StickerConversionError("output_too_large", "Sticker đầu ra vượt quá 10 MiB cho phép.")
    return bytes(payload)


def _verify_static(
    path: Path,
    expected_format: str,
    cancel: threading.Event | None,
    side: int = StickerLimits.CANVAS_WIDTH,
    *,
    require_content: bool = True,
) -> None:
    expected = (side, side)
    _check_cancel(cancel)
    with _reject_decompression_bombs():
        with Image.open(path) as probe:
            if str(probe.format or "").upper() != expected_format or probe.size != expected:
                raise StickerConversionError("verification_failed", "Kết quả sticker không đạt yêu cầu.")
            probe.verify()
        with Image.open(path) as image:
            image.load()
            rgba = image.convert("RGBA")
            if image.size != expected or rgba.getchannel("A").getextrema()[1] == 0:
                raise StickerConversionError("verification_failed", "Kết quả sticker không đạt yêu cầu.")
            if require_content and _content_bbox(rgba) is None:
                raise StickerConversionError("verification_failed", "Kết quả sticker không đạt yêu cầu.")


def _verify_gif(
    path: Path,
    info: _SourceInfo,
    cancel: threading.Event | None,
    progress: Callable[[int, int], None] | None,
    side: int = StickerLimits.CANVAS_WIDTH,
) -> None:
    expected = (side, side)
    total = info.frame_count + 2
    with _reject_decompression_bombs():
        with Image.open(path) as probe:
            if str(probe.format or "").upper() != "GIF" or probe.size != expected:
                raise StickerConversionError("verification_failed", "Kết quả sticker không đạt yêu cầu.")
            probe.verify()
        with Image.open(path) as image:
            if image.size != expected:
                raise StickerConversionError("verification_failed", "Kết quả sticker không đạt yêu cầu.")
            if ("loop" in image.info) != info.has_loop_extension:
                raise StickerConversionError("verification_failed", "Thông tin lặp GIF không được giữ nguyên.")
            if int(image.info.get("loop", 0)) != info.loop_count:
                raise StickerConversionError("verification_failed", "Thông tin lặp GIF không được giữ nguyên.")
            durations: list[int] = []
            for index, frame in enumerate(ImageSequence.Iterator(image)):
                _check_cancel(cancel)
                if index >= info.frame_count or frame.size != expected:
                    raise StickerConversionError("verification_failed", "Số khung sticker không được giữ nguyên.")
                frame.load()
                durations.append(int(frame.info.get("duration", 0)))
            if tuple(durations) != info.durations:
                raise StickerConversionError("verification_failed", "Thời lượng các khung không được giữ nguyên.")
    _report(progress, total, total)


def _write_static(
    frame: Image.Image,
    temporary: Path,
    cancel: threading.Event | None,
    side: int = StickerLimits.CANVAS_WIDTH,
    *,
    require_content: bool = True,
) -> tuple[str, str]:
    if features.check("webp"):
        try:
            frame.save(
                temporary,
                format="WEBP",
                lossless=True,
                quality=100,
                method=3,
                exact=True,
            )
            _check_cancel(cancel)
            _verify_static(temporary, "WEBP", cancel, side, require_content=require_content)
            return "image/webp", ".webp"
        except StickerConversionError as error:
            if error.code not in {"output_failed", "verification_failed"}:
                raise
        except (OSError, ValueError):
            pass
        temporary.unlink(missing_ok=True)
    _check_cancel(cancel)
    try:
        frame.save(temporary, format="PNG", optimize=False)
    except (OSError, ValueError) as error:
        raise StickerConversionError("output_failed", "Không thể ghi tệp sticker đầu ra.") from error
    _verify_static(temporary, "PNG", cancel, side, require_content=require_content)
    return "image/png", ".png"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(MIB), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fast_link_or_copy(src: Path, dst: Path) -> None:
    """Liên kết cứng (0-copy) hoặc copy nhanh tệp đã render sẵn vào thư mục đích."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() == dst.resolve():
        return
    try:
        if dst.exists():
            dst.unlink(missing_ok=True)
        os.link(src, dst)
        return
    except OSError:
        pass
    shutil.copyfile(src, dst)


def _destination_path(source: Path, source_digest: str, output_dir: Path, suffix: str) -> Path:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", source.stem).strip("._")[:80] or "sticker"
    return output_dir / f"{stem}-{source_digest[:12]}{suffix}"


def _resolve_size(size: Any) -> int:
    """Validate the square Zalo sticker size requested by the editor."""
    if size in (None, ""):
        return StickerLimits.CANVAS_WIDTH
    try:
        value = int(size)
    except (TypeError, ValueError):
        raise StickerConversionError("invalid_size", "Kích thước sticker không hợp lệ.") from None
    if value not in StickerLimits.SEND_SIDES:
        raise StickerConversionError(
            "invalid_size",
            "Sticker Zalo chỉ nhận kích thước 128, 256, 384 hoặc 512 px.",
        )
    return value


class StickerConverter:
    @staticmethod
    def convert(
        source: Path,
        output_dir: Path,
        cancel: threading.Event | None = None,
        progress: Callable[[int, int], None] | None = None,
        *,
        remove_background: bool = False,
        crop: tuple[float, float, float] | None = None,
        size: int | None = None,
    ) -> ConvertedSticker:
        temporary: Path | None = None
        try:
            _check_cancel(cancel)
            source = Path(source)
            output_dir = Path(output_dir)
            side = _resolve_size(size)
            crop_box = _resolve_crop(crop)
            info = _inspect_source(source, cancel)
            source_digest = _sha256_file(source)
            output_dir.mkdir(parents=True, exist_ok=True)
            _check_cancel(cancel)

            if info.is_animated:
                frames = _convert_animated(
                    source,
                    info,
                    cancel,
                    progress,
                    remove_background=remove_background,
                    crop=crop_box,
                    side=side,
                )
                transparent = remove_background or any(frame.getchannel("A").getextrema()[0] < 255 for frame in frames)
                payload = _encode_gif(
                    frames,
                    info.durations,
                    info.loop_count,
                    info.has_loop_extension,
                    transparent,
                    side,
                    cancel,
                )
                suffix = ".gif"
                mime = "image/gif"
                destination = _destination_path(source, source_digest, output_dir, suffix)
                descriptor, temporary_name = tempfile.mkstemp(
                    prefix=".notistalker-sticker-",
                    suffix=".part",
                    dir=output_dir,
                )
                temporary = Path(temporary_name)
                os.close(descriptor)
                temporary.write_bytes(payload)
                _verify_gif(temporary, info, cancel, progress, side)
                digest = hashlib.sha256(payload).hexdigest()
            else:
                frame = _convert_static(
                    source,
                    info,
                    cancel,
                    remove_background=remove_background,
                    crop=crop_box,
                    side=side,
                )
                _report(progress, 1, 3)
                _check_cancel(cancel)
                _report(progress, 2, 3)
                descriptor, temporary_name = tempfile.mkstemp(
                    prefix=".notistalker-sticker-",
                    suffix=".part",
                    dir=output_dir,
                )
                temporary = Path(temporary_name)
                os.close(descriptor)
                mime, suffix = _write_static(
                    frame,
                    temporary,
                    cancel,
                    side,
                    require_content=crop_box is None,
                )
                destination = _destination_path(source, source_digest, output_dir, suffix)
                digest = _sha256_file(temporary)
                _report(progress, 3, 3)

            _check_cancel(cancel)
            size_bytes = temporary.stat().st_size
            if size_bytes > StickerLimits.MAX_OUTPUT_BYTES:
                raise StickerConversionError("output_too_large", "Sticker đầu ra vượt quá 10 MiB cho phép.")
            result = ConvertedSticker(
                path=destination,
                mime=mime,
                original_name=source.name,
                width=side,
                height=side,
                size_bytes=size_bytes,
                sha256=digest,
                is_animated=info.is_animated,
                frame_count=info.frame_count,
                duration_ms=sum(info.durations) if info.is_animated else 0,
                loop_count=info.loop_count if info.is_animated else 0,
                source_format=info.format,
            )
            _check_cancel(cancel)
            os.replace(temporary, destination)
            temporary = None
            return result
        except StickerConversionError:
            raise
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
            raise StickerConversionError("decompression_bomb", "Ảnh có dữ liệu giải nén quá lớn.") from error
        except OSError as error:
            raise StickerConversionError("output_failed", "Không thể ghi tệp sticker đầu ra.") from error
        except Exception as error:
            raise StickerConversionError("conversion_failed", "Không thể chuyển đổi sticker.") from error
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass


class StickerService:
    """Quản lý chuyển đổi, lưu trữ và hệ thống Cache đa tầng gửi sticker siêu tốc."""

    def __init__(self, paths: Any, storage: Any, account_id_provider: Callable[[], str]):
        self.paths = paths
        self.storage = storage
        self._account_id_provider = account_id_provider
        self._lock = threading.RLock()
        self._pending_temp_files: set[Path] = set()
        self.temp_dir = paths.stickers_tmp_dir
        self.temp_dir.mkdir(parents=True, exist_ok=True)

        # Thư mục lưu sẵn cặp (custom-sticker.webp + custom-sticker-thumb.png) đã render theo (sha256, side)
        self.render_cache_dir = self.temp_dir / f"rendered-{_RENDER_CACHE_VERSION}"
        self.render_cache_dir.mkdir(parents=True, exist_ok=True)

        # Khóa theo từng cặp (digest, side) để tránh 2 luồng cùng render 1 sticker đồng thời
        self._render_locks_guard = threading.Lock()
        self._render_locks: dict[tuple[str, int], threading.Lock] = {}
        self._in_flight_prewarm: set[tuple[str, int]] = set()
        self._prewarm_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="sticker-prewarm")

        # Cache in-memory cho danh sách sticker AI theo account_id (tránh query SQLite + stat() liên tục)
        self._ai_index_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

        # Cache receipt đã upload lên Zalo CDN: (account_id, sha256, side) -> (expires_at, receipt_dict)
        self._upload_cache: OrderedDict[tuple[str, str, int], tuple[float, dict[str, Any]]] = OrderedDict()
        self._upload_cache_path = self.temp_dir / "zalo-sticker-upload-cache.json"
        self._load_upload_cache()

    def _get_render_lock(self, digest: str, side: int) -> threading.Lock:
        key = (digest, side)
        with self._render_locks_guard:
            lock = self._render_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._render_locks[key] = lock
            return lock

    def _invalidate_ai_cache(self, account_id: str | None = None) -> None:
        with self._lock:
            if account_id:
                self._ai_index_cache.pop(str(account_id), None)
            else:
                self._ai_index_cache.clear()

    # ------------------------------------------------------------------------
    # Upload Receipt Cache (Tái sử dụng URL CDN Zalo đã upload)
    # ------------------------------------------------------------------------

    def _load_upload_cache(self) -> None:
        if not self._upload_cache_path.is_file():
            return
        try:
            raw = json.loads(self._upload_cache_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            now = time.time()
            for k, entry in raw.items():
                if not isinstance(entry, dict):
                    continue
                expires_at = float(entry.get("expires_at") or 0)
                receipt = entry.get("receipt")
                if expires_at <= now or not isinstance(receipt, dict):
                    continue
                parts = str(k).split("|", 2)
                if len(parts) != 3:
                    continue
                try:
                    side = int(parts[2])
                except ValueError:
                    continue
                self._upload_cache[(parts[0], parts[1], side)] = (expires_at, dict(receipt))
        except Exception:
            pass

    def _persist_upload_cache(self) -> None:
        try:
            now = time.time()
            serialized: dict[str, Any] = {}
            for (acc, digest, side), (expires_at, receipt) in list(self._upload_cache.items()):
                if expires_at > now:
                    serialized[f"{acc}|{digest}|{side}"] = {
                        "expires_at": expires_at,
                        "receipt": receipt,
                    }
            from .security import atomic_write

            atomic_write(self._upload_cache_path, json.dumps(serialized, ensure_ascii=False).encode("utf-8"))
        except Exception:
            pass

    def get_cached_upload(self, item: dict[str, Any], *, side: int | None = None) -> dict[str, Any] | None:
        """Lấy receipt CDN Zalo đã upload trước đó nếu còn hạn để gửi lại trong ~50ms."""
        digest = str(item.get("sha256") or "").strip().lower()
        if not _SHA256_PATTERN.fullmatch(digest):
            return None
        resolved_side = side if side in StickerLimits.SEND_SIDES else StickerLimits.send_side(
            item.get("width"), item.get("height")
        )
        acc = str(self._account_id_provider() or "")
        key = (acc, digest, resolved_side)
        with self._lock:
            entry = self._upload_cache.get(key)
            if entry is None:
                return None
            expires_at, receipt = entry
            if expires_at <= time.time():
                self._upload_cache.pop(key, None)
                return None
            self._upload_cache.move_to_end(key)
            return dict(receipt)

    def put_cached_upload(
        self,
        item: dict[str, Any],
        receipt: dict[str, Any],
        *,
        side: int | None = None,
        ttl_seconds: float = _DEFAULT_UPLOAD_CACHE_TTL_S,
    ) -> None:
        """Lưu receipt CDN Zalo (normalUrl/hdUrl/thumbUrl/photoId...) sau khi upload thành công."""
        if not isinstance(receipt, dict) or not receipt:
            return
        digest = str(item.get("sha256") or "").strip().lower()
        if not _SHA256_PATTERN.fullmatch(digest):
            source = self.path_for(item)
            if not source.is_file():
                return
            digest = _sha256_file(source)
        resolved_side = side if side in StickerLimits.SEND_SIDES else StickerLimits.send_side(
            item.get("width"), item.get("height")
        )
        acc = str(self._account_id_provider() or "")
        key = (acc, digest, resolved_side)
        with self._lock:
            self._upload_cache[key] = (time.time() + max(60.0, float(ttl_seconds)), dict(receipt))
            self._upload_cache.move_to_end(key)
            while len(self._upload_cache) > _MAX_UPLOAD_CACHE_ENTRIES:
                self._upload_cache.popitem(last=False)
            self._persist_upload_cache()

    def invalidate_cached_upload(self, item: dict[str, Any], *, side: int | None = None) -> None:
        """Xóa receipt CDN khỏi cache nếu Zalo báo URL hết hạn."""
        digest = str(item.get("sha256") or "").strip().lower()
        if not digest:
            return
        acc = str(self._account_id_provider() or "")
        with self._lock:
            if side is not None:
                self._upload_cache.pop((acc, digest, int(side)), None)
            else:
                for k in [k for k in self._upload_cache if k[0] == acc and k[1] == digest]:
                    self._upload_cache.pop(k, None)
            self._persist_upload_cache()

    # ------------------------------------------------------------------------
    # Native Zalo Sticker & Fast-Send Dispatcher Helper
    # ------------------------------------------------------------------------

    @staticmethod
    def native_zalo_payload(item: dict[str, Any]) -> dict[str, Any] | None:
        """Trích xuất payload gửi trực tiếp cho sticker Zalo gốc (0ms render, 0ms upload)."""
        zalo_id = item.get("zalo_id")
        zalo_cate_id = item.get("zalo_cate_id")
        if zalo_id in (None, "") or zalo_cate_id in (None, ""):
            return None
        try:
            sid = int(zalo_id)
            cid = int(zalo_cate_id)
        except (TypeError, ValueError):
            sid = zalo_id
            cid = zalo_cate_id
        raw_type = item.get("zalo_type")
        try:
            stype = int(raw_type) if raw_type not in (None, "") else 1
        except (TypeError, ValueError):
            stype = 1
        return {
            "id": sid,
            "cateId": cid,
            "type": stype,
        }

    def prepare_fast_send(self, item: dict[str, Any], directory: Path | None = None) -> dict[str, Any]:
        """Chọn đường gửi nhanh nhất cho sticker:
        1. 'native': Sticker gốc của Zalo -> gọi thẳng sendSticker({id, cateId, type}) (~50ms).
        2. 'cached_upload': Custom sticker đã từng upload -> tái sử dụng URL CDN (~50ms).
        3. 'custom_files': Custom sticker lấy từ Render Cache trên đĩa (<1ms encode) để upload.
        """
        native = self.native_zalo_payload(item)
        if native is not None:
            return {"mode": "native", "sticker": native}

        side = StickerLimits.send_side(item.get("width"), item.get("height"))
        cached_receipt = self.get_cached_upload(item, side=side)
        if cached_receipt is not None:
            return {"mode": "cached_upload", "receipt": cached_receipt, "width": side, "height": side}

        files = self.get_or_render_custom_sticker(item, directory=directory)
        return {"mode": "custom_files", "files": files, "width": side, "height": side}

    # ------------------------------------------------------------------------
    # Persistent Render Cache & Pre-warming
    # ------------------------------------------------------------------------

    def _render_cache_slot(self, digest: str, side: int) -> tuple[Path, Path, Path]:
        slot_dir = self.render_cache_dir / f"{digest}_{side}"
        return (
            slot_dir,
            slot_dir / "custom-sticker.webp",
            slot_dir / "custom-sticker-thumb.png",
        )

    def _render_custom_sticker_into(
        self,
        source: Path,
        item: dict[str, Any],
        anim_dst: Path,
        thumb_dst: Path,
        side: int,
    ) -> None:
        frames: list[Image.Image] = []
        durations: list[int] = []
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(source) as image:
                for index, frame in enumerate(ImageSequence.Iterator(image)):
                    if index >= StickerLimits.MAX_FRAMES:
                        break
                    frames.append(frame.convert("RGBA"))
                    durations.append(max(20, int(frame.info.get("duration") or 40)))
        if not frames:
            raise StickerConversionError("invalid_image", "Không đọc được sticker.")
        background = _flat_background(frames[0])
        if background is not None:
            frames = [_remove_background_from_frame(frame, bg_color=background) for frame in frames]
        # A frame without a detectable content box (a flat fill) keeps its full
        # frame so an existing library sticker still reaches Zalo unchanged.
        boxes = [_content_bbox(frame) or (0, 0, frame.width, frame.height) for frame in frames]
        union = (
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )
        stored_side = frames[0].width if frames[0].width == frames[0].height else 0
        limit = side if stored_side == side else max(1, round(side * 0.9))
        prepared = [_place_on_send_canvas(frame.crop(union), side, limit) for frame in frames]

        anim_dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_anim = anim_dst.with_name(f".tmp-{os.getpid()}-{threading.get_ident()}-{anim_dst.name}")
        tmp_thumb = thumb_dst.with_name(f".tmp-{os.getpid()}-{threading.get_ident()}-{thumb_dst.name}")
        try:
            thumb_frame = prepared[0]
            if len(prepared) == 1:
                # Zalo's photo_original/upload converts 1-frame static WebP uploads
                # to opaque white-background JPEGs. Writing a 2-frame animated WebP
                # with a 1-alpha-unit delta on the bottom-right corner keeps ANIM/ANMF
                # chunks and preserves full transparent background in Zalo PC/Mobile.
                second_frame = thumb_frame.copy()
                px_x = max(0, second_frame.width - 1)
                px_y = max(0, second_frame.height - 1)
                r, g, b, a = second_frame.getpixel((px_x, px_y))
                second_frame.putpixel((px_x, px_y), (r, g, b, 1 if a == 0 else max(0, a - 1)))
                thumb_frame.save(
                    tmp_anim,
                    format="WEBP",
                    save_all=True,
                    append_images=[second_frame],
                    duration=[500, 500],
                    loop=0,
                    lossless=True,
                    quality=80,
                    method=2,
                    minimize_size=False,
                )
            else:
                prepared[0].save(
                    tmp_anim,
                    format="WEBP",
                    save_all=True,
                    append_images=prepared[1:],
                    duration=durations,
                    loop=0,
                    quality=80,
                    method=2,
                    minimize_size=False,
                )
            thumb_frame.save(tmp_thumb, format="PNG", optimize=False)
            os.replace(tmp_anim, anim_dst)
            os.replace(tmp_thumb, thumb_dst)
        except (OSError, ValueError) as error:
            raise StickerConversionError("convert_failed", "Không tạo được sticker để gửi.") from error
        finally:
            tmp_anim.unlink(missing_ok=True)
            tmp_thumb.unlink(missing_ok=True)

    def get_or_render_custom_sticker(
        self,
        item: dict[str, Any],
        directory: Path | None = None,
    ) -> dict[str, Any]:
        """Lấy cặp WebP + PNG từ Render Cache (0ms CPU), chỉ render 1 lần duy nhất nếu chưa có."""
        source = self.path_for(item)
        if not source.is_file():
            raise StickerConversionError("missing", "Sticker không còn tệp trên máy.")

        side = StickerLimits.send_side(item.get("width"), item.get("height"))
        digest = str(item.get("sha256") or "").strip().lower()
        if not _SHA256_PATTERN.fullmatch(digest):
            digest = _sha256_file(source)

        _slot_dir, cached_anim, cached_thumb = self._render_cache_slot(digest, side)
        if not (
            cached_anim.is_file()
            and cached_thumb.is_file()
            and cached_anim.stat().st_size > 0
            and cached_thumb.stat().st_size > 0
        ):
            render_lock = self._get_render_lock(digest, side)
            with render_lock:
                if not (
                    cached_anim.is_file()
                    and cached_thumb.is_file()
                    and cached_anim.stat().st_size > 0
                    and cached_thumb.stat().st_size > 0
                ):
                    self._render_custom_sticker_into(source, item, cached_anim, cached_thumb, side)

        if directory is None:
            return {
                "animationPath": str(cached_anim),
                "thumbPath": str(cached_thumb),
                "width": side,
                "height": side,
                "cached": True,
            }

        target_dir = Path(directory)
        target_dir.mkdir(parents=True, exist_ok=True)
        out_anim = target_dir / "custom-sticker.webp"
        out_thumb = target_dir / "custom-sticker-thumb.png"
        _fast_link_or_copy(cached_anim, out_anim)
        _fast_link_or_copy(cached_thumb, out_thumb)
        return {
            "animationPath": str(out_anim),
            "thumbPath": str(out_thumb),
            "width": side,
            "height": side,
            "cached": True,
        }

    def schedule_prewarm(self, item: dict[str, Any]) -> None:
        """Đưa sticker vào hàng đợi render sẵn ở background thread để lần gửi đầu tiên không có độ trễ."""
        if not isinstance(item, dict) or self.native_zalo_payload(item) is not None:
            return
        digest = str(item.get("sha256") or "").strip().lower()
        if not _SHA256_PATTERN.fullmatch(digest):
            return
        side = StickerLimits.send_side(item.get("width"), item.get("height"))
        _slot_dir, cached_anim, cached_thumb = self._render_cache_slot(digest, side)
        if cached_anim.is_file() and cached_thumb.is_file():
            return
        key = (digest, side)
        with self._render_locks_guard:
            if key in self._in_flight_prewarm:
                return
            self._in_flight_prewarm.add(key)
        item_copy = dict(item)

        def _worker() -> None:
            try:
                self.get_or_render_custom_sticker(item_copy)
            except Exception:
                pass
            finally:
                with self._render_locks_guard:
                    self._in_flight_prewarm.discard(key)

        try:
            self._prewarm_pool.submit(_worker)
        except Exception:
            with self._render_locks_guard:
                self._in_flight_prewarm.discard(key)

    def warm_ai_stickers(self, limit: int = 24) -> int:
        """Render sẵn toàn bộ sticker AI đang bật để AI thả sticker gần như tức thì."""
        items = self.list_ai_items()[: max(1, int(limit))]
        scheduled = 0
        for item in items:
            if item.get("available") and self.native_zalo_payload(item) is None:
                self.schedule_prewarm(item)
                scheduled += 1
        return scheduled

    # ------------------------------------------------------------------------
    # Core CRUD & Export APIs (tương thích 100% với code hiện có)
    # ------------------------------------------------------------------------

    def convert(
        self,
        source: Path,
        output_dir: Path,
        cancel: threading.Event | None = None,
        progress: Callable[[int, int], None] | None = None,
        *,
        remove_background: bool = False,
        crop: tuple[float, float, float] | None = None,
        size: int | None = None,
    ) -> ConvertedSticker:
        return StickerConverter.convert(
            source,
            output_dir,
            cancel,
            progress,
            remove_background=remove_background,
            crop=crop,
            size=size,
        )

    def save_remote_gif(self, data: bytes, original_name: str) -> dict[str, Any]:
        with self._lock:
            return self._save_remote_gif(data, original_name)

    def _save_remote_gif(self, data: bytes, original_name: str) -> dict[str, Any]:
        if not isinstance(data, bytes) or not data.startswith((b"GIF87a", b"GIF89a")):
            raise StickerConversionError("invalid_image", "GIF tải về không hợp lệ.")
        if len(data) > StickerLimits.MAX_REMOTE_GIF_BYTES:
            raise StickerConversionError("too_large", "GIF tải về vượt quá 10 MiB cho phép.")
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(original_name).stem).strip("._")[:80] or "giphy"
        descriptor, temporary_name = tempfile.mkstemp(prefix=".notistalker-remote-gif-", suffix=".gif", dir=self.temp_dir)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
            info = _inspect_source(temporary, None)
            digest = hashlib.sha256(data).hexdigest()
            destination = self.paths.sticker_blob_path(digest)
            if not destination.is_file() or destination.stat().st_size != len(data):
                from .security import atomic_write

                atomic_write(destination, data)
            item = {
                "sha256": digest,
                "relative_path": self.paths.sticker_blob_relative_path(digest),
                "mime": "image/gif",
                "original_name": f"{stem}.gif",
                "width": info.size[0],
                "height": info.size[1],
                "size_bytes": len(data),
                "is_animated": info.is_animated,
                "frame_count": info.frame_count,
                "duration_ms": sum(info.durations) if info.is_animated else 0,
                "loop_count": info.loop_count if info.is_animated else 0,
                "source_format": info.format,
                "converter_version": "remote-gif-1",
            }
            account_id = self._account_id_provider()
            saved = self.storage.save_custom_sticker(account_id, item)
            saved["path"] = str(destination)
            saved["available"] = True
            self._invalidate_ai_cache(account_id)
            self.schedule_prewarm(saved)
            return saved
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                self._pending_temp_files.add(temporary)

    def commit(self, converted: ConvertedSticker | dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            return self._commit(converted)

    def _commit(self, converted: ConvertedSticker | dict[str, Any]) -> dict[str, Any]:
        if isinstance(converted, dict):
            return dict(converted)
        digest = str(converted.sha256)
        destination = self.paths.sticker_blob_path(digest)
        raw_bytes = Path(converted.path).read_bytes()
        if not destination.is_file() or destination.stat().st_size != len(raw_bytes):
            from .security import atomic_write

            atomic_write(destination, raw_bytes)
        suffix = {"image/gif": ".gif", "image/png": ".png", "image/webp": ".webp"}[converted.mime]
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(converted.original_name).stem).strip("._")[:80] or "sticker"
        item = {
            "sha256": digest,
            "relative_path": self.paths.sticker_blob_relative_path(digest),
            "mime": converted.mime,
            "original_name": f"{stem}{suffix}",
            "width": converted.width,
            "height": converted.height,
            "size_bytes": converted.size_bytes,
            "is_animated": converted.is_animated,
            "frame_count": converted.frame_count,
            "duration_ms": converted.duration_ms,
            "loop_count": converted.loop_count,
            "source_format": converted.source_format,
            "converter_version": "1",
        }
        account_id = self._account_id_provider()
        saved = self.storage.save_custom_sticker(account_id, item)
        saved["path"] = str(destination)
        saved["available"] = True
        self._invalidate_ai_cache(account_id)
        self.schedule_prewarm(saved)
        temp_path = Path(converted.path)
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            self._pending_temp_files.add(temp_path)
        return saved

    def list_items(self, limit: int = 100) -> list[dict[str, Any]]:
        items = self.storage.list_custom_stickers(self._account_id_provider(), limit=limit)
        for item in items:
            path = self.path_for(item)
            item["path"] = str(path)
            item["available"] = path.is_file()
        return items

    def import_image(
        self,
        data: bytes,
        original_name: str = "sticker.webp",
        *,
        source: str = "zalo",
        zalo_id: Any = None,
        zalo_cate_id: Any = None,
        zalo_type: Any = None,
        emotion: str = "",
        ai_enabled: bool = False,
    ) -> dict[str, Any]:
        """Store a sticker image as-is (WebP/GIF/PNG) without re-encoding it."""
        with self._lock:
            if not isinstance(data, bytes) or not data:
                raise StickerConversionError("invalid_image", "Dữ liệu sticker rỗng.")
            if len(data) > StickerLimits.MAX_REMOTE_GIF_BYTES:
                raise StickerConversionError("too_large", "Sticker vượt quá 10 MiB cho phép.")
            mime = _sniff_image_mime(data)
            if not mime:
                raise StickerConversionError(
                    "unsupported_format", "Chỉ hỗ trợ sticker PNG, WebP, GIF hoặc JPEG."
                )
            try:
                with Image.open(BytesIO(data)) as image:
                    width, height = image.size
                    frames = max(1, int(getattr(image, "n_frames", 1) or 1))
                    duration = 0
                    if frames > 1:
                        for index in range(min(frames, StickerLimits.MAX_FRAMES)):
                            try:
                                image.seek(index)
                            except EOFError:
                                break
                            duration += max(0, int(image.info.get("duration", 0) or 0))
            except Exception as error:
                raise StickerConversionError("invalid_image", "Không đọc được dữ liệu sticker.") from error
            digest = hashlib.sha256(data).hexdigest()
            destination = self.paths.sticker_blob_path(digest)
            if not destination.is_file() or destination.stat().st_size != len(data):
                from .security import atomic_write

                atomic_write(destination, data)
            stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(original_name).stem).strip("._")[:80] or "sticker"
            item = {
                "sha256": digest,
                "relative_path": self.paths.sticker_blob_relative_path(digest),
                "mime": mime,
                "original_name": f"{stem}{_STICKER_MIME_EXTENSIONS.get(mime, '')}",
                "width": width,
                "height": height,
                "size_bytes": len(data),
                "is_animated": frames > 1,
                "frame_count": frames,
                "duration_ms": duration,
                "loop_count": None,
                "source_format": mime.split("/")[-1].upper(),
                "converter_version": "import-1",
                "source": "zalo" if str(source) == "zalo" else "custom",
                "zalo_id": zalo_id,
                "zalo_cate_id": zalo_cate_id,
                "zalo_type": zalo_type,
                "emotion": emotion,
                "ai_enabled": ai_enabled,
            }
            account_id = self._account_id_provider()
            saved = self.storage.save_custom_sticker(account_id, item)
            saved["path"] = str(destination)
            saved["available"] = destination.is_file()
            self._invalidate_ai_cache(account_id)
            if ai_enabled:
                self.schedule_prewarm(saved)
            return saved

    def set_ai(
        self,
        sticker_id: str,
        *,
        emotion: Any | None = None,
        ai_enabled: Any | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            account_id = self._account_id_provider()
            item = self.storage.set_sticker_ai(
                account_id,
                sticker_id,
                emotion=emotion,
                ai_enabled=ai_enabled,
            )
            self._invalidate_ai_cache(account_id)
            if item is not None:
                path = self.path_for(item)
                item["path"] = str(path)
                item["available"] = path.is_file()
                if item.get("ai_enabled") and item.get("available"):
                    self.schedule_prewarm(item)
            return item

    def list_ai_items(self) -> list[dict[str, Any]]:
        account_id = str(self._account_id_provider() or "")
        now = time.monotonic()
        with self._lock:
            cached = self._ai_index_cache.get(account_id)
            if cached is not None and (now - cached[0]) <= _AI_INDEX_CACHE_TTL_S:
                return [dict(item) for item in cached[1]]

        items = self.storage.list_ai_stickers(account_id, enabled_only=True)
        for item in items:
            path = self.path_for(item)
            item["path"] = str(path)
            item["available"] = path.is_file()
            item["_folded_emotion"] = fold_emotion(item.get("emotion"))

        with self._lock:
            self._ai_index_cache[account_id] = (time.monotonic(), [dict(item) for item in items])
        return items

    def mark_ai_sticker_used(self, sticker_id: str, *, used_at_ms: int | None = None) -> None:
        """Cập nhật ngay mốc sử dụng trong RAM cache để lần chọn kế tiếp không lặp lại sticker vừa thả."""
        sid = str(sticker_id or "").strip()
        if not sid:
            return
        now_ms = int(time.time() * 1000) if used_at_ms is None else int(used_at_ms)
        account_id = str(self._account_id_provider() or "")
        with self._lock:
            cached = self._ai_index_cache.get(account_id)
            if cached is None:
                return
            for item in cached[1]:
                if str(item.get("sticker_id") or "") == sid:
                    item["ai_last_used_ms"] = now_ms
                    break

    def pick_for_emotion(
        self,
        emotion: Any,
        exclude_ids: Any = (),
    ) -> dict[str, Any] | None:
        """Pick the least recently used available sticker for an emotion."""
        target = fold_emotion(emotion)
        if not target:
            return None
        ai_items = self.list_ai_items()
        candidates = [
            item
            for item in ai_items
            if (item.get("_folded_emotion") or fold_emotion(item.get("emotion"))) == target
            and item.get("available")
        ]
        if not candidates:
            # Khớp gần đúng nếu nhãn cảm xúc chứa từ khóa (vd: "cười đểu" khớp "cười")
            candidates = [
                item
                for item in ai_items
                if item.get("available")
                and (
                    target in (item.get("_folded_emotion") or fold_emotion(item.get("emotion")))
                    or (item.get("_folded_emotion") or fold_emotion(item.get("emotion"))) in target
                )
            ]
        if not candidates:
            return None
        excluded = {str(item) for item in (exclude_ids or ())}
        preferred = [item for item in candidates if str(item.get("sticker_id")) not in excluded] or candidates
        oldest = min(int(item.get("ai_last_used_ms") or 0) for item in preferred)
        tied = [item for item in preferred if int(item.get("ai_last_used_ms") or 0) == oldest]
        chosen = dict(random.choice(tied))
        chosen.pop("_folded_emotion", None)
        sid = str(chosen.get("sticker_id") or "")
        if sid:
            self.mark_ai_sticker_used(sid)
        return chosen

    def path_for(self, item: dict[str, Any]) -> Path:
        raw_path = str(item.get("path") or "")
        if raw_path:
            return Path(raw_path)
        return self.paths.media_dir / str(item.get("relative_path") or "")

    def attachment_for(self, item: dict[str, Any]) -> dict[str, Any]:
        path = self.path_for(item)
        mime = str(item.get("mime") or "").strip()
        if not _MIME_PATTERN.fullmatch(mime):
            mime = _SUFFIX_MIMES.get(path.suffix.lower(), "application/octet-stream")
        digest = str(item.get("sha256") or "").strip().lower()
        if not _SHA256_PATTERN.fullmatch(digest):
            digest = _sha256_file(path)
        return {
            "path": str(path),
            "kind": "image",
            "originalName": str(item.get("original_name") or "sticker.webp"),
            "declaredMime": mime,
            "declaredSize": int(item.get("size_bytes") or path.stat().st_size),
            "sha256": digest,
            "customStickerId": str(item.get("sticker_id") or ""),
        }

    def export_custom_sticker_files(self, item: dict[str, Any], directory: Path) -> dict[str, Any]:
        """Xuất cặp (custom-sticker.webp + custom-sticker-thumb.png) siêu tốc từ Render Cache."""
        result = self.get_or_render_custom_sticker(item, directory=directory)
        return {
            "animationPath": result["animationPath"],
            "thumbPath": result["thumbPath"],
            "width": result["width"],
            "height": result["height"],
        }

    def cleanup_temp_files(self) -> None:
        with self._lock:
            for path in list(self._pending_temp_files):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    continue
                self._pending_temp_files.discard(path)

    def prune_orphans(self) -> None:
        with self._lock:
            self._prune_orphans()

    def _prune_orphans(self) -> None:
        self.cleanup_temp_files()
        referenced: set[str] = set()
        referenced_digests: set[str] = set()
        for account in self.storage.list_accounts():
            for item in self.storage.custom_stickers_for_verify(str(account["account_id"])):
                rel = str(item["relative_path"])
                referenced.add(rel)
                stem_digest = Path(rel).stem.lower()
                if _SHA256_PATTERN.fullmatch(stem_digest):
                    referenced_digests.add(stem_digest)
        for path in self.paths.stickers_blobs_dir.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(self.paths.media_dir).as_posix()
            if relative not in referenced:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        # Dọn các slot Render Cache của sticker đã bị xóa
        if self.render_cache_dir.is_dir():
            for slot in self.render_cache_dir.iterdir():
                if not slot.is_dir():
                    continue
                digest_part = slot.name.split("_", 1)[0].lower()
                if _SHA256_PATTERN.fullmatch(digest_part) and digest_part not in referenced_digests:
                    shutil.rmtree(slot, ignore_errors=True)
        cutoff = time.time() - 3600
        for path in self.temp_dir.iterdir():
            try:
                if path.is_file() and path != self._upload_cache_path and path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                pass

    def delete(self, sticker_id: str) -> bool:
        with self._lock:
            return self._delete(sticker_id)

    def _delete(self, sticker_id: str) -> bool:
        account_id = self._account_id_provider()
        item = self.storage.get_custom_sticker(account_id, sticker_id)
        if item is None:
            return False
        deleted = self.storage.delete_custom_sticker(account_id, sticker_id)
        self._invalidate_ai_cache(account_id)
        if deleted and not self.storage.custom_sticker_blob_referenced(str(item["relative_path"])):
            digest = str(item.get("sha256") or "").strip().lower()
            if _SHA256_PATTERN.fullmatch(digest):
                self.invalidate_cached_upload(item)
                for side in StickerLimits.SEND_SIDES:
                    slot_dir, _, _ = self._render_cache_slot(digest, side)
                    shutil.rmtree(slot_dir, ignore_errors=True)
            try:
                (self.paths.media_dir / str(item["relative_path"])).unlink(missing_ok=True)
            except OSError:
                pass
        return deleted


__all__ = [
    "ConvertedSticker",
    "StickerConversionError",
    "StickerConverter",
    "StickerLimits",
    "StickerService",
    "fold_emotion",
]