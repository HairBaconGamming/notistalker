from __future__ import annotations

from PySide6.QtWidgets import QFileDialog
from PySide6.QtTest import QSignalSpy

from notistalker.stickers import StickerConversionError
from notistalker.ui.sticker_creator import StickerCreator


def test_cancel_conversion_resets_creator_without_emitting(qtbot, tmp_path, monkeypatch):
    source = tmp_path / "source.png"
    source.write_bytes(b"fixture")

    def convert(_source, _output_dir, cancel, _progress):
        while cancel is not None and not cancel.wait(0.05):
            pass
        raise StickerConversionError("cancelled", "Đã hủy chuyển đổi sticker.")

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args, **_kwargs: (str(source), ""))
    creator = StickerCreator(convert, tmp_path / "out")
    qtbot.addWidget(creator)
    creator.show()
    spy = QSignalSpy(creator.stickerReady)
    creator.choose_button.click()
    qtbot.waitUntil(lambda: creator.progress.isVisible(), timeout=2000)
    creator.cancel_button.click()
    qtbot.waitUntil(lambda: creator.meta_label.text() == "Đã huỷ tạo sticker.", timeout=5000)
    assert not creator.commit_button.isEnabled()
    assert spy.count() == 0
    assert creator.choose_button.isEnabled()
    creator.close()


def test_no_bg_toggle_passes_remove_background_and_reconverts(qtbot, tmp_path, monkeypatch):
    from PIL import Image, ImageDraw

    source = tmp_path / "card.png"
    image = Image.new("RGB", (60, 40), "white")
    ImageDraw.Draw(image).rectangle((15, 10, 44, 29), fill=(220, 30, 30))
    image.save(source, format="PNG")

    calls = []

    def convert(src, output_dir, cancel, progress, *, remove_background=False):
        from notistalker.stickers import StickerConverter

        calls.append(remove_background)
        return StickerConverter.convert(src, output_dir, cancel, progress, remove_background=remove_background)

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args, **_kwargs: (str(source), ""))
    creator = StickerCreator(convert, tmp_path / "out")
    qtbot.addWidget(creator)
    creator.show()
    assert creator.no_bg_checkbox.isChecked() is True

    creator.choose_button.click()
    qtbot.waitUntil(lambda: creator.commit_button.isEnabled(), timeout=5000)
    assert calls == [True]
    with Image.open(creator._converted.path) as out_transparent:
        assert out_transparent.convert("RGBA").getpixel((0, 0))[3] == 0

    creator.no_bg_checkbox.setChecked(False)
    qtbot.waitUntil(lambda: len(calls) == 2 and creator.commit_button.isEnabled(), timeout=5000)
    assert calls == [True, False]
    with Image.open(creator._converted.path) as out_bordered:
        assert out_bordered.convert("RGBA").getpixel((0, 0)) == (255, 255, 255, 255)
    creator.close()


def _sticker_sample(creator):
    from PIL import Image

    converted = creator._converted
    if converted is None:
        return None
    with Image.open(converted.path) as output:
        rgba = output.convert("RGBA")
        center = rgba.getpixel((rgba.width // 2, rgba.height // 2))
        corner = rgba.getpixel((2, 2))
    return tuple(center[:3]), corner[3]


def test_crop_and_size_controls_rebuild_square_sticker(qtbot, tmp_path, monkeypatch):
    from PIL import Image, ImageDraw

    from notistalker.stickers import StickerConverter

    source = tmp_path / "wide.png"
    image = Image.new("RGB", (400, 200), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 20, 180, 180), fill=(200, 20, 30))
    draw.rectangle((220, 20, 380, 180), fill=(20, 40, 200))
    image.save(source, format="PNG")

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args, **_kwargs: (str(source), ""))
    creator = StickerCreator(StickerConverter().convert, tmp_path / "out")
    qtbot.addWidget(creator)
    creator.show()
    creator.choose_button.click()
    qtbot.waitUntil(lambda: creator.commit_button.isEnabled(), timeout=5000)
    assert creator.size_combo.currentData() == 256
    assert (creator._converted.width, creator._converted.height) == (256, 256)

    creator.crop_editor.set_crop((0.0, 0.0, 0.5))
    creator.crop_editor.cropChanged.emit(creator.crop_editor.crop())
    qtbot.waitUntil(lambda: _sticker_sample(creator) == ((200, 20, 30), 0), timeout=5000)

    creator.size_combo.setCurrentIndex(0)
    qtbot.waitUntil(
        lambda: creator._converted is not None
        and creator._converted.width == 128
        and creator.commit_button.isEnabled(),
        timeout=5000,
    )
    with Image.open(creator._converted.path) as output:
        assert output.size == (128, 128)
    creator.close()


def test_creator_supports_tall_image_position_resize_zoom_and_all_sizes(qtbot, tmp_path):
    from PIL import Image, ImageDraw
    from notistalker.stickers import StickerConverter

    source = tmp_path / "tall.png"
    image = Image.new("RGB", (200, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 190, 190), fill=(220, 30, 30))
    draw.rectangle((10, 210, 190, 390), fill=(20, 90, 220))
    image.save(source, format="PNG")

    creator = StickerCreator(StickerConverter().convert, tmp_path / "out")
    qtbot.addWidget(creator)
    creator.show()
    creator.load_source(source, size=384, remove_background=False)
    qtbot.waitUntil(lambda: creator.commit_button.isEnabled(), timeout=5000)
    assert creator.crop_editor.source_size() == (200, 400)
    assert (creator._converted.width, creator._converted.height) == (384, 384)
    # Tall image lets crop move vertically to Y=200 (bottom half)!
    assert creator.crop_y_spin.maximum() == 200
    creator.crop_y_spin.setValue(200)
    qtbot.waitUntil(lambda: _sticker_sample(creator) == ((20, 90, 220), 255), timeout=5000)

    # Zoom & mode buttons
    creator.zoom_in_button.click()
    assert creator.crop_editor.zoom() > 1.0
    creator.pan_mode_button.click()
    assert creator.crop_editor.mode() == "pan"
    creator.crop_mode_button.click()
    assert creator.crop_editor.mode() == "crop"
    qtbot.waitUntil(lambda: creator.commit_button.isEnabled(), timeout=5000)
    creator.reset_crop_button.click()
    assert creator.crop_editor.zoom() == 1.0
    qtbot.waitUntil(lambda: creator.commit_button.isEnabled(), timeout=5000)

    # All 4 square sizes selectable (128, 256, 384, 512)
    assert [creator.size_combo.itemData(i) for i in range(creator.size_combo.count())] == [128, 256, 384, 512]
    creator.size_combo.setCurrentIndex(3)
    qtbot.waitUntil(
        lambda: creator._converted is not None and creator._converted.width == 512,
        timeout=5000,
    )
    creator.close()
