from __future__ import annotations

import hashlib
import io
import struct
import threading
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageSequence

from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.stickers import (
    ConvertedSticker,
    StickerConversionError,
    StickerConverter,
    StickerLimits,
    StickerService,
)
from notistalker.storage import Storage


MIB = 1024 * 1024


def _save_png(path: Path, image: Image.Image) -> Path:
    image.save(path, format="PNG")
    return path


def _solid(path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> Path:
    return _save_png(path, Image.new("RGB", size, color))


def _with_foreground(path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> Path:
    image = Image.new("RGB", size, "white")
    inset = max(1, min(size) // 5)
    ImageDraw.Draw(image).rectangle(
        (inset, inset, size[0] - inset - 1, size[1] - inset - 1),
        fill=color,
    )
    return _save_png(path, image)


def _assert_no_temps(output_dir: Path) -> None:
    assert not list(output_dir.glob(".notistalker-sticker-*.part"))


def _assert_webp(path: Path) -> Image.Image:
    with Image.open(path) as image:
        assert image.format == "WEBP"
        assert image.size == (512, 512)
        image.load()
        return image.convert("RGBA")


def _color_count(image: Image.Image, color: tuple[int, int, int], tolerance: int = 12) -> int:
    rgba = image.convert("RGBA")
    return sum(
        1
        for red, green, blue, alpha in rgba.get_flattened_data()
        if alpha > 200
        and abs(red - color[0]) <= tolerance
        and abs(green - color[1]) <= tolerance
        and abs(blue - color[2]) <= tolerance
    )


def _gif_frames(path: Path) -> list[Image.Image]:
    with Image.open(path) as image:
        return [frame.convert("RGBA").copy() for frame in ImageSequence.Iterator(image)]


def _write_gif_with_repeated_frames(
    path: Path,
    frame: Image.Image,
    durations: tuple[int, ...],
    loop: int = 2,
) -> Path:
    """Use Pillow's single-frame encoder so identical frames are not merged."""
    blocks = []
    for duration in durations:
        buffer = io.BytesIO()
        frame.save(
            buffer,
            format="GIF",
            duration=duration,
            disposal=2,
            include_color_table=True,
            optimize=False,
            interlace=False,
        )
        data = buffer.getvalue()
        packed = data[10]
        position = 13 + (3 * (2 ** ((packed & 7) + 1)) if packed & 0x80 else 0)
        while data[position] != 0x3B:
            marker = data[position]
            position += 1
            if marker == 0x21:
                position += 1
                while data[position]:
                    position += 1 + data[position]
                position += 1
            elif marker == 0x2C:
                flags = data[position + 8]
                position += 9
                if flags & 0x80:
                    position += 3 * (2 ** ((flags & 7) + 1))
                position += 1
                while data[position]:
                    position += 1 + data[position]
                position += 1
            else:
                raise AssertionError("Unexpected GIF block")
        blocks.append(data[13 + (3 * (2 ** ((packed & 7) + 1)) if packed & 0x80 else 0) : position])
    header = b"GIF89a" + struct.pack("<HHBBB", frame.width, frame.height, 0x70, 0, 0)
    header += b"\x21\xFF\x0BNETSCAPE2.0\x03\x01" + struct.pack("<H", loop) + b"\x00"
    path.write_bytes(header + b"".join(blocks) + b"\x3b")
    return path


def test_limits_and_converted_sticker_contract():
    assert StickerLimits.MAX_SOURCE_BYTES == 50 * MIB
    assert StickerLimits.MAX_FRAME_PIXELS == 16_777_216
    assert StickerLimits.MAX_TOTAL_DECODED_PIXELS == 33_554_432
    assert StickerLimits.MAX_FRAMES == 120
    assert StickerLimits.MAX_DURATION_MS == 15_000
    assert StickerLimits.MAX_OUTPUT_BYTES == 10 * MIB
    assert StickerLimits.CANVAS_SIZE == (512, 512)
    assert StickerLimits.CONTENT_BOX_SIZE == (448, 448)
    assert StickerLimits.SEND_SIDES == (128, 256, 384, 512)
    assert StickerLimits.DEFAULT_SEND_SIDE == 256
    assert StickerLimits.send_side(384, 384) == 384
    assert StickerLimits.send_side(512, 512) == 512
    assert StickerLimits.send_side(512, 300) == 256
    assert StickerLimits.send_side(None) == 256
    assert set(ConvertedSticker.__dataclass_fields__) == {
        "path",
        "mime",
        "original_name",
        "width",
        "height",
        "size_bytes",
        "sha256",
        "is_animated",
        "frame_count",
        "duration_ms",
        "loop_count",
        "source_format",
    }


def test_static_png_trims_aspect_fits_and_adds_white_border(tmp_path):
    source_image = Image.new("RGBA", (200, 100), "white")
    ImageDraw.Draw(source_image).rectangle((20, 20, 179, 79), fill=(220, 20, 30, 255))
    source = _save_png(tmp_path / "wide.png", source_image)
    output_dir = tmp_path / "out"
    progress = []

    result = StickerConverter().convert(source, output_dir, progress=lambda done, total: progress.append((done, total)))

    assert result.mime == "image/webp"
    assert result.original_name == "wide.png"
    assert result.source_format == "PNG"
    assert (result.width, result.height, result.frame_count) == (512, 512, 1)
    assert not result.is_animated
    assert result.duration_ms == result.loop_count == 0
    assert result.size_bytes == result.path.stat().st_size
    assert result.sha256 == hashlib.sha256(result.path.read_bytes()).hexdigest()
    output = _assert_webp(result.path)
    assert output.getpixel((0, 0)) == (255, 255, 255, 255)
    assert output.getpixel((40, 180)) == (220, 20, 30, 255)
    assert output.getpixel((256, 20)) == (255, 255, 255, 255)
    assert output.getpixel((256, 256)) == (220, 20, 30, 255)
    assert progress[-1] == (3, 3)
    assert all(0 <= done <= total for done, total in progress)
    _assert_no_temps(output_dir)


def test_square_crop_and_size_render_sticker(tmp_path):
    image = Image.new("RGBA", (400, 200), (255, 255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 199, 199), fill=(200, 20, 30, 255))
    draw.rectangle((200, 0, 399, 199), fill=(20, 40, 200, 255))
    source = _save_png(tmp_path / "wide.png", image)

    result = StickerConverter.convert(source, tmp_path / "out", crop=(0.0, 0.0, 0.5), size=128)

    assert (result.width, result.height) == (128, 128)
    with Image.open(result.path) as output:
        assert output.size == (128, 128)
        rgba = output.convert("RGBA")
        assert rgba.getpixel((64, 64))[:3] == (200, 20, 30)
        assert rgba.getpixel((4, 124))[:3] == (200, 20, 30)


def test_convert_rejects_unsupported_sticker_size(tmp_path):
    source = _save_png(tmp_path / "art.png", Image.new("RGBA", (80, 80), (20, 120, 40, 255)))

    with pytest.raises(StickerConversionError):
        StickerConverter.convert(source, tmp_path / "out", size=300)


def test_jpeg_exif_orientation_is_applied_before_fit(tmp_path):
    source_image = Image.new("RGB", (80, 40))
    ImageDraw.Draw(source_image).rectangle((0, 0, 39, 39), fill=(240, 20, 20))
    ImageDraw.Draw(source_image).rectangle((40, 0, 79, 39), fill=(20, 20, 240))
    exif = Image.Exif()
    exif[274] = 6
    source = tmp_path / "turned.jpg"
    source_image.save(source, format="JPEG", exif=exif, quality=95)

    result = StickerConverter().convert(source, tmp_path / "out")

    assert result.source_format == "JPEG"
    output = _assert_webp(result.path)
    top = output.getpixel((256, 180))
    bottom = output.getpixel((256, 331))
    assert top[0] > 220 and top[2] < 60
    assert bottom[2] > 220 and bottom[0] < 60
    assert output.getpixel((20, 256)) == (255, 255, 255, 255)


def test_transparent_content_preserves_alpha_and_aspect(tmp_path):
    source_image = Image.new("RGBA", (100, 50), (0, 0, 0, 0))
    ImageDraw.Draw(source_image).rectangle((10, 10, 89, 39), fill=(20, 180, 40, 255))
    source = _save_png(tmp_path / "alpha.png", source_image)

    result = StickerConverter().convert(source, tmp_path / "out")

    output = _assert_webp(result.path)
    assert output.getpixel((0, 0))[3] == 0
    assert output.getpixel((256, 20))[3] == 0
    assert output.getpixel((40, 180)) == (20, 180, 40, 255)
    assert output.getpixel((256, 256)) == (20, 180, 40, 255)
    assert output.getchannel("A").getbbox() == (32, 172, 480, 340)


def test_static_webp_input_is_supported(tmp_path):
    source = tmp_path / "still.webp"
    image = Image.new("RGBA", (60, 30), "white")
    ImageDraw.Draw(image).rectangle((5, 5, 54, 24), fill=(10, 20, 200, 255))
    image.save(source, format="WEBP", lossless=True)

    result = StickerConverter.convert(source, tmp_path / "out")

    assert result.source_format == "WEBP"
    assert result.mime == "image/webp"
    assert _assert_webp(result.path).getpixel((256, 256)) == (10, 20, 200, 255)


def test_single_frame_gif_becomes_static(tmp_path):
    source = tmp_path / "one.gif"
    frame = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
    ImageDraw.Draw(frame).rectangle((5, 5, 34, 14), fill=(20, 180, 40, 255))
    frame.save(source, format="GIF", duration=120, loop=3)

    result = StickerConverter().convert(source, tmp_path / "out")

    assert result.source_format == "GIF"
    assert result.mime == "image/webp"
    assert not result.is_animated
    assert result.frame_count == 1
    assert result.duration_ms == 0
    assert result.loop_count == 0
    assert _assert_webp(result.path).getpixel((0, 0))[3] == 0


def test_animated_gif_preserves_frames_timing_loop_transparency_and_aspect(tmp_path):
    frames = [Image.new("RGBA", (120, 80), (0, 0, 0, 0)) for _ in range(3)]
    ImageDraw.Draw(frames[0]).rectangle((10, 20, 39, 59), fill=(230, 20, 20, 255))
    ImageDraw.Draw(frames[1]).rectangle((80, 20, 109, 59), fill=(20, 20, 230, 255))
    ImageDraw.Draw(frames[2]).rectangle((45, 20, 74, 59), fill=(20, 200, 30, 255))
    source = tmp_path / "moving.gif"
    frames[0].save(
        source,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=[80, 120, 60],
        loop=3,
        disposal=1,
        optimize=False,
    )

    result = StickerConverter().convert(source, tmp_path / "out")

    assert result.mime == "image/gif"
    assert result.is_animated
    assert result.frame_count == 3
    assert result.duration_ms == 260
    assert result.loop_count == 3
    assert result.source_format == "GIF"
    with Image.open(result.path) as output:
        assert output.format == "GIF"
        assert output.size == (512, 512)
        assert output.info["loop"] == 3
        assert [frame.info["duration"] for frame in ImageSequence.Iterator(output)] == [80, 120, 60]
    output_frames = _gif_frames(result.path)
    assert len(output_frames) == 3
    assert _color_count(output_frames[0], (230, 20, 20)) > 1000
    assert _color_count(output_frames[1], (20, 20, 230)) > 1000
    assert _color_count(output_frames[2], (20, 200, 30)) > 1000
    assert all(frame.getpixel((0, 0))[3] == 0 for frame in output_frames)
    union = output_frames[0].getchannel("A").getbbox()
    for frame in output_frames[1:]:
        box = frame.getchannel("A").getbbox()
        union = (
            min(union[0], box[0]),
            min(union[1], box[1]),
            max(union[2], box[2]),
            max(union[3], box[3]),
        )
    assert union[2] - union[0] == 448
    assert 170 < union[3] - union[1] < 185
    _assert_no_temps(tmp_path / "out")


@pytest.mark.parametrize(
    ("disposal", "expected_colors"),
    [
        (1, [[(230, 20, 20)], [(20, 20, 230)], [(230, 20, 20), (20, 200, 30)]]),
        (2, [[(230, 20, 20)], [(20, 20, 230)], [(20, 200, 30)]]),
        (3, [[(230, 20, 20)], [(20, 20, 230)], [(230, 20, 20), (20, 200, 30)]]),
    ],
)
def test_gif_disposal_is_coalesced_before_union_crop(tmp_path, disposal, expected_colors):
    frames = [Image.new("RGBA", (120, 80), (0, 0, 0, 0)) for _ in range(3)]
    ImageDraw.Draw(frames[0]).rectangle((5, 20, 24, 59), fill=(230, 20, 20, 255))
    ImageDraw.Draw(frames[1]).rectangle((50, 20, 69, 59), fill=(20, 20, 230, 255))
    ImageDraw.Draw(frames[2]).rectangle((95, 20, 114, 59), fill=(20, 200, 30, 255))
    source = tmp_path / f"dispose-{disposal}.gif"
    frames[0].save(
        source,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=[70, 110, 90],
        loop=2,
        disposal=[1, disposal, 1],
        optimize=False,
    )

    result = StickerConverter().convert(source, tmp_path / "out")

    assert result.frame_count == 3
    assert result.duration_ms == 270
    output_frames = _gif_frames(result.path)
    for frame, colors in zip(output_frames, expected_colors, strict=True):
        for color in colors:
            assert _color_count(frame, color) > 100


def test_identical_gif_frames_are_not_merged_or_shortened(tmp_path):
    frame = Image.new("RGBA", (30, 20), (0, 0, 0, 0))
    ImageDraw.Draw(frame).rectangle((5, 5, 24, 14), fill=(200, 30, 40, 255))
    source = _write_gif_with_repeated_frames(tmp_path / "repeat.gif", frame, (80, 130, 80), loop=4)

    result = StickerConverter().convert(source, tmp_path / "out")

    assert result.frame_count == 3
    assert result.duration_ms == 290
    assert result.loop_count == 4
    with Image.open(result.path) as output:
        assert [item.info["duration"] for item in ImageSequence.Iterator(output)] == [80, 130, 80]
        assert output.info["loop"] == 4


def test_gif_without_loop_extension_keeps_play_once_behavior(tmp_path):
    source = tmp_path / "no-loop.gif"
    frames = [Image.new("RGB", (20, 10), "white") for _ in range(2)]
    ImageDraw.Draw(frames[0]).rectangle((2, 2, 8, 7), fill="red")
    ImageDraw.Draw(frames[1]).rectangle((11, 2, 17, 7), fill="blue")
    frames[0].save(source, format="GIF", save_all=True, append_images=frames[1:], duration=[50, 50])

    result = StickerConverter().convert(source, tmp_path / "out")

    with Image.open(result.path) as output:
        assert "loop" not in output.info
        assert output.n_frames == 2


def test_png_fallback_when_webp_is_unavailable(tmp_path, monkeypatch):
    source = _with_foreground(tmp_path / "fallback.png", (40, 20), (20, 40, 200))
    monkeypatch.setattr("notistalker.stickers.features.check", lambda feature: False)

    result = StickerConverter().convert(source, tmp_path / "out")

    assert result.mime == "image/png"
    assert result.path.suffix == ".png"
    with Image.open(result.path) as output:
        assert output.format == "PNG"
        assert output.size == (512, 512)


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("broken.png", b"not an image", "invalid_image"),
        ("vector.svg", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "unsupported_format"),
    ],
)
def test_invalid_and_svg_are_rejected(tmp_path, name, content, code):
    source = tmp_path / name
    source.write_bytes(content)
    output_dir = tmp_path / "out"

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, output_dir)

    assert caught.value.code == code
    assert str(caught.value)
    assert not output_dir.exists()


def test_mislabeled_file_is_rejected(tmp_path):
    source = _save_png(tmp_path / "actually-png.jpg", Image.new("RGB", (10, 10), "red"))

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out")

    assert caught.value.code == "format_mismatch"


def test_animated_png_is_rejected(tmp_path):
    source = tmp_path / "animated.png"
    frames = [Image.new("RGB", (20, 10), color) for color in ("red", "blue")]
    frames[0].save(
        source,
        format="PNG",
        save_all=True,
        append_images=frames[1:],
        duration=[80, 120],
        loop=0,
        default_image=False,
    )

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out")

    assert caught.value.code == "animated_not_supported"


def test_animated_webp_is_rejected(tmp_path):
    source = tmp_path / "animated.webp"
    frames = [Image.new("RGB", (20, 10), color) for color in ("red", "blue")]
    try:
        frames[0].save(
            source,
            format="WEBP",
            save_all=True,
            append_images=frames[1:],
            duration=[80, 120],
            loop=0,
            lossless=True,
        )
    except OSError as error:
        pytest.skip(f"Pillow build cannot encode animated WebP: {error}")
    with Image.open(source) as image:
        assert image.is_animated

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out")

    assert caught.value.code == "animated_not_supported"


@pytest.mark.parametrize("transparent", [False, True])
def test_blank_images_are_rejected(tmp_path, transparent):
    color = (255, 255, 255, 0) if transparent else (255, 255, 255, 255)
    source = _save_png(tmp_path / "blank.png", Image.new("RGBA", (30, 20), color))

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out")

    assert caught.value.code == "blank_image"


def test_oversized_source_file_is_rejected(tmp_path):
    source = tmp_path / "large.png"
    with source.open("wb") as handle:
        handle.truncate(StickerLimits.MAX_SOURCE_BYTES + 1)

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out")

    assert caught.value.code == "too_large"


def test_oversized_frame_dimensions_are_rejected(tmp_path):
    source = tmp_path / "huge.png"
    Image.new("RGB", (4097, 4096), "white").save(source, format="PNG")

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out")

    assert caught.value.code == "dimensions_too_large"


def test_decompression_bomb_warning_is_rejected(tmp_path, monkeypatch):
    source = _solid(tmp_path / "bomb.png", (100, 100), "red")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out")

    assert caught.value.code == "decompression_bomb"


def test_total_decoded_pixel_limit_is_enforced(tmp_path, monkeypatch):
    frames = [Image.new("RGB", (20, 10), color) for color in ("red", "blue", "green")]
    source = tmp_path / "pixels.gif"
    frames[0].save(source, format="GIF", save_all=True, append_images=frames[1:], duration=[50, 50, 50])
    monkeypatch.setattr(StickerLimits, "MAX_TOTAL_DECODED_PIXELS", 500)

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out")

    assert caught.value.code == "too_many_pixels"


def test_too_many_gif_frames_are_rejected(tmp_path):
    frames = [Image.new("RGB", (4, 4), "red" if index % 2 else "blue") for index in range(121)]
    source = tmp_path / "many.gif"
    frames[0].save(source, format="GIF", save_all=True, append_images=frames[1:], duration=10, optimize=False)

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out")

    assert caught.value.code == "too_many_frames"


def test_too_long_gif_is_rejected(tmp_path):
    frames = [Image.new("RGB", (10, 10), color) for color in ("red", "blue")]
    source = tmp_path / "long.gif"
    frames[0].save(source, format="GIF", save_all=True, append_images=frames[1:], duration=[8000, 8000])

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out")

    assert caught.value.code == "duration_too_long"


def test_pre_cancelled_conversion_creates_nothing(tmp_path):
    source = _with_foreground(tmp_path / "cancel.png", (20, 10), (200, 20, 30))
    output_dir = tmp_path / "out"
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, output_dir, cancel=cancel)

    assert caught.value.code == "cancelled"
    assert not output_dir.exists()


def test_cancellation_between_gif_frames_cleans_temporary_files(tmp_path):
    frames = [Image.new("RGBA", (30, 20), (0, 0, 0, 0)) for _ in range(3)]
    for index, frame in enumerate(frames):
        ImageDraw.Draw(frame).rectangle((5 + index * 5, 5, 14 + index * 5, 14), fill=(200, 20, 30, 255))
    source = tmp_path / "cancel.gif"
    frames[0].save(source, format="GIF", save_all=True, append_images=frames[1:], duration=[80, 80, 80])
    output_dir = tmp_path / "out"
    cancel = threading.Event()

    def progress(done, total):
        if done == 1 and total > 3:
            cancel.set()

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, output_dir, cancel=cancel, progress=progress)

    assert caught.value.code == "cancelled"
    assert not list(output_dir.iterdir())
    _assert_no_temps(output_dir)


def test_service_commits_deduplicates_lists_and_deletes(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key(), paths=paths)
    storage.ensure_account("account-1")
    service = StickerService(paths, storage, lambda: "account-1")
    source = _with_foreground(tmp_path / "source.png", (30, 20), (30, 60, 200))

    converted = service.convert(source, paths.stickers_tmp_dir)
    saved = service.commit(converted)
    blob = paths.sticker_blob_path(converted.sha256)
    assert blob.is_file()
    assert not converted.path.exists()
    assert saved["sha256"] == converted.sha256
    assert saved["mime"] == "image/webp"
    assert saved["original_name"].endswith(".webp")

    duplicate = service.convert(source, paths.stickers_tmp_dir)
    same = service.commit(duplicate)
    assert same["sticker_id"] == saved["sticker_id"]
    items = service.list_items()
    assert len(items) == 1
    assert items[0]["available"] is True
    assert Path(items[0]["path"]) == blob
    attachment = service.attachment_for(items[0])
    assert attachment["kind"] == "image"
    assert attachment["declaredMime"] == "image/webp"
    assert attachment["customStickerId"] == saved["sticker_id"]

    orphan = paths.sticker_blob_path("d" * 64)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"orphan")
    stale = paths.stickers_tmp_dir / "stale.part"
    stale.write_bytes(b"stale")
    service.prune_orphans()
    assert not orphan.exists()
    assert blob.is_file()

    assert service.delete(saved["sticker_id"]) is True
    assert service.list_items() == []
    assert not blob.exists()
    storage.close()


def test_service_caches_validated_remote_gif_bytes_and_deduplicates(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key(), paths=paths)
    storage.ensure_account("account-1")
    service = StickerService(paths, storage, lambda: "account-1")
    buffer = io.BytesIO()
    first = Image.new("RGB", (24, 16), "red")
    second = Image.new("RGB", (24, 16), "blue")
    first.save(buffer, format="GIF", save_all=True, append_images=[second], duration=80, loop=0)
    payload = buffer.getvalue()

    saved = service.save_remote_gif(payload, "giphy-party.gif")
    duplicate = service.save_remote_gif(payload, "renamed.gif")
    assert saved["sticker_id"] == duplicate["sticker_id"]
    assert saved["mime"] == "image/gif"
    assert saved["original_name"] == "giphy-party.gif"
    assert saved["width"] == 24 and saved["height"] == 16
    assert saved["frame_count"] == 2
    assert saved["duration_ms"] == 160
    assert paths.sticker_blob_path(saved["sha256"]).read_bytes() == payload
    attachment = service.attachment_for(saved)
    assert attachment["declaredMime"] == "image/gif"
    assert attachment["sha256"] == saved["sha256"]
    assert len(service.list_items()) == 1
    assert not list(paths.stickers_tmp_dir.glob(".notistalker-remote-gif-*.gif"))

    with pytest.raises(StickerConversionError) as caught:
        service.save_remote_gif(b"GIF89a broken", "broken.gif")
    assert caught.value.code == "invalid_image"
    assert len(service.list_items()) == 1
    storage.close()


def test_cancel_before_commit_preserves_existing_output(tmp_path):
    source = _with_foreground(tmp_path / "atomic.png", (30, 20), (30, 60, 200))
    output_dir = tmp_path / "out"
    converter = StickerConverter()
    first = converter.convert(source, output_dir)
    first.path.write_bytes(b"previous output")
    cancel = threading.Event()

    def progress(done, total):
        if done == total:
            cancel.set()

    with pytest.raises(StickerConversionError) as caught:
        converter.convert(source, output_dir, cancel=cancel, progress=progress)

    assert caught.value.code == "cancelled"
    assert first.path.read_bytes() == b"previous output"
    assert list(output_dir.iterdir()) == [first.path]
    _assert_no_temps(output_dir)


def test_output_error_is_atomic_and_cleans_temporary_files(tmp_path, monkeypatch):
    source = _with_foreground(tmp_path / "atomic-error.png", (30, 20), (30, 60, 200))
    output_dir = tmp_path / "out"
    converter = StickerConverter()
    first = converter.convert(source, output_dir)
    first.path.write_bytes(b"previous output")
    attempted_paths = []

    def fail_save(self, fp, *args, **kwargs):
        attempted_paths.append(Path(fp))
        raise OSError("simulated full disk")

    monkeypatch.setattr(Image.Image, "save", fail_save)
    with pytest.raises(StickerConversionError) as caught:
        converter.convert(source, output_dir)

    assert caught.value.code == "output_failed"
    assert first.path.read_bytes() == b"previous output"
    assert attempted_paths
    assert all(path.parent == output_dir and path.name.startswith(".notistalker-sticker-") for path in attempted_paths)
    assert list(output_dir.iterdir()) == [first.path]
    _assert_no_temps(output_dir)


def test_output_size_limit_is_atomic(tmp_path, monkeypatch):
    source = _with_foreground(tmp_path / "too-big.png", (30, 20), (30, 60, 200))
    output_dir = tmp_path / "out"
    monkeypatch.setattr(StickerLimits, "MAX_OUTPUT_BYTES", 10)

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, output_dir)

    assert caught.value.code == "output_too_large"
    assert not list(output_dir.iterdir())
    _assert_no_temps(output_dir)


def test_remove_background_strips_solid_and_noisy_perimeter_into_transparent_canvas(tmp_path):
    # Near-white background (simulating JPEG/anti-aliased noise) around a red subject.
    source_image = Image.new("RGB", (160, 120), (252, 253, 251))
    ImageDraw.Draw(source_image).rectangle((0, 0, 159, 1), fill=(246, 248, 245))
    ImageDraw.Draw(source_image).ellipse((45, 25, 114, 94), fill=(220, 30, 40))
    source = tmp_path / "noisy-bg.jpg"
    source_image.save(source, format="JPEG", quality=92)

    result = StickerConverter().convert(source, tmp_path / "out", remove_background=True)

    output = _assert_webp(result.path)
    assert output.getpixel((0, 0))[3] == 0
    assert output.getpixel((256, 20))[3] == 0
    assert output.getpixel((20, 256))[3] == 0
    center = output.getpixel((256, 256))
    assert center[3] == 255 and center[0] > 180 and center[1] < 80


def test_remove_background_preserves_varied_photo_without_white_border(tmp_path):
    source_image = Image.new("RGB", (120, 80), (40, 120, 200))
    ImageDraw.Draw(source_image).rectangle((0, 40, 119, 79), fill=(40, 160, 60))
    ImageDraw.Draw(source_image).rectangle((30, 0, 89, 79), fill=(180, 60, 50))
    source = _save_png(tmp_path / "photo.png", source_image)

    result = StickerConverter().convert(source, tmp_path / "out", remove_background=True)

    output = _assert_webp(result.path)
    assert output.getpixel((0, 0))[3] == 0
    assert output.getpixel((256, 20))[3] == 0
    assert output.getpixel((256, 256))[3] == 255


def test_remove_background_animated_gif_outputs_transparent_frames(tmp_path):
    frames = [Image.new("RGB", (80, 60), "white") for _ in range(2)]
    ImageDraw.Draw(frames[0]).rectangle((15, 15, 39, 44), fill="red")
    ImageDraw.Draw(frames[1]).rectangle((40, 15, 64, 44), fill="blue")
    source = tmp_path / "opaque-anim.gif"
    frames[0].save(source, format="GIF", save_all=True, append_images=frames[1:], duration=[80, 80], loop=0)

    result = StickerConverter().convert(source, tmp_path / "out", remove_background=True)

    assert result.mime == "image/gif"
    assert result.is_animated
    out_frames = _gif_frames(result.path)
    assert all(frame.getpixel((0, 0))[3] == 0 for frame in out_frames)
    assert _color_count(out_frames[0], (255, 0, 0)) > 500
    assert _color_count(out_frames[1], (0, 0, 255)) > 500


def test_remove_background_blank_solid_image_is_rejected(tmp_path):
    source = _solid(tmp_path / "solid-white.png", (40, 40), (255, 255, 255))

    with pytest.raises(StickerConversionError) as caught:
        StickerConverter().convert(source, tmp_path / "out", remove_background=True)

    assert caught.value.code == "blank_image"
