"""Tests for the AI emotion sticker library, tool schema and settings."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw

from notistalker.ai import (
    MAX_STICKERS_PER_REPLY,
    STICKER_TOOL_NAME,
    AiSettings,
    build_sticker_tool,
)
from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.stickers import StickerService, fold_emotion
from notistalker.storage import SCHEMA_VERSION, Storage


def _make_paths(tmp_path):
    paths = AppPaths(tmp_path / "data")
    paths.ensure()
    return paths


def _make_storage(paths):
    storage = Storage(paths.database, new_key(), paths=paths)
    storage.ensure_account("account-1")
    return storage


def _webp_bytes(color: str = "red", size: tuple[int, int] = (32, 32)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="WEBP")
    return buffer.getvalue()


def _import(service: StickerService, **overrides):
    payload = {
        "source": "zalo",
        "zalo_id": 12,
        "zalo_cate_id": 34,
        "zalo_type": 1,
        "emotion": "Vui vẻ",
        "ai_enabled": True,
    }
    payload.update(overrides)
    return service.import_image(_webp_bytes(), "meo-cuoi.webp", **payload)


def test_fresh_schema_has_ai_sticker_columns(tmp_path):
    paths = _make_paths(tmp_path)
    storage = _make_storage(paths)
    try:
        assert SCHEMA_VERSION == 18
        columns = {row[1] for row in storage.connection.execute("PRAGMA table_info(custom_stickers)")}
        assert {
            "source",
            "zalo_id",
            "zalo_cate_id",
            "zalo_type",
            "emotion",
            "ai_enabled",
            "ai_last_used_ms",
        } <= columns
        index = storage.connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'idx_custom_stickers_ai'"
        ).fetchone()
        assert index is not None and "ai_enabled, emotion" in index[0]
    finally:
        storage.close()


def test_import_image_keeps_zalo_identity_and_lists_for_ai(tmp_path):
    paths = _make_paths(tmp_path)
    storage = _make_storage(paths)
    service = StickerService(paths, storage, lambda: "account-1")
    try:
        saved = _import(service)
        assert saved["source"] == "zalo"
        assert saved["zalo_id"] == 12
        assert saved["zalo_cate_id"] == 34
        assert saved["zalo_type"] == 1
        assert saved["emotion"] == "Vui vẻ"
        assert saved["ai_enabled"] == 1
        assert Path(saved["path"]).is_file()

        listed = service.list_ai_items()
        assert [row["sticker_id"] for row in listed] == [saved["sticker_id"]]
        assert listed[0]["available"] is True
        assert service.pick_for_emotion("vui ve")["sticker_id"] == saved["sticker_id"]
        assert service.pick_for_emotion("buồn") is None

        duplicate = service.import_image(
            _webp_bytes(),
            "ten-khac.webp",
            source="zalo",
            zalo_id=12,
            zalo_cate_id=34,
            emotion="",
            ai_enabled=False,
        )
        assert duplicate["sticker_id"] == saved["sticker_id"]
        assert len(service.list_items()) == 1
    finally:
        storage.close()


def test_duplicate_import_adopts_zalo_identity(tmp_path):
    paths = _make_paths(tmp_path)
    storage = _make_storage(paths)
    service = StickerService(paths, storage, lambda: "account-1")
    try:
        custom = service.import_image(_webp_bytes(), "meo.webp", source="custom")
        assert custom["source"] == "custom"
        assert custom["zalo_id"] is None

        upgraded = service.import_image(
            _webp_bytes(),
            "meo.webp",
            source="zalo",
            zalo_id=12,
            zalo_cate_id=34,
            zalo_type=1,
        )
        assert upgraded["sticker_id"] == custom["sticker_id"]
        assert upgraded["source"] == "zalo"
        assert upgraded["zalo_id"] == 12
        assert upgraded["zalo_cate_id"] == 34
    finally:
        storage.close()


def test_export_custom_sticker_files_writes_webp_and_png(tmp_path):
    paths = _make_paths(tmp_path)
    storage = _make_storage(paths)
    service = StickerService(paths, storage, lambda: "account-1")
    try:
        saved = service.import_image(_webp_bytes(), "meo.webp", source="custom")
        parts = service.export_custom_sticker_files(saved, tmp_path / "staging")
        assert Path(parts["animationPath"]).is_file()
        assert Path(parts["thumbPath"]).is_file()
        # Stickers are square only; a 512 px library sticker sends at the default size.
        assert (parts["width"], parts["height"]) == (256, 256)
        raw_webp = Path(parts["animationPath"]).read_bytes()
        assert b"ANIM" in raw_webp and raw_webp.count(b"ANMF") >= 2
        with Image.open(parts["animationPath"]) as animation:
            assert animation.format == "WEBP"
            assert animation.size == (256, 256)
            assert getattr(animation, "n_frames", 1) >= 2
            assert animation.convert("RGBA").getpixel((0, 0))[3] == 0
        with Image.open(parts["thumbPath"]) as thumb:
            assert thumb.format == "PNG"
            assert thumb.size == (256, 256)
            assert thumb.convert("RGBA").getpixel((0, 0))[3] == 0
    finally:
        storage.close()


def test_templates_png_stickers_export_transparent_animated_webp(tmp_path):
    templates_dir = Path(__file__).resolve().parents[1] / "templates"
    sample = next(templates_dir.glob("*.png"), None)
    if sample is None:
        pytest.skip("No sample PNGs in templates/")
    paths = _make_paths(tmp_path)
    storage = _make_storage(paths)
    service = StickerService(paths, storage, lambda: "account-1")
    try:
        converted = service.convert(sample, paths.stickers_tmp_dir, remove_background=True, size=256)
        saved = service.commit(converted)
        parts = service.export_custom_sticker_files(saved, tmp_path / "staging")
        raw_webp = Path(parts["animationPath"]).read_bytes()
        assert b"ANIM" in raw_webp and raw_webp.count(b"ANMF") >= 2
        with Image.open(parts["animationPath"]) as animation:
            rgba = animation.convert("RGBA")
            assert rgba.getchannel("A").getextrema()[0] == 0
            assert rgba.getpixel((0, 0))[3] == 0
    finally:
        storage.close()


def test_export_custom_sticker_files_keeps_animation(tmp_path):
    paths = _make_paths(tmp_path)
    storage = _make_storage(paths)
    service = StickerService(paths, storage, lambda: "account-1")
    try:
        buffer = io.BytesIO()
        frames = [Image.new("RGB", (24, 24), "red"), Image.new("RGB", (24, 24), "blue")]
        frames[0].save(
            buffer,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=60,
            loop=0,
        )
        saved = service.import_image(buffer.getvalue(), "meo.gif", source="custom")
        parts = service.export_custom_sticker_files(saved, tmp_path / "staging")
        with Image.open(parts["animationPath"]) as animation:
            assert animation.format == "WEBP"
            assert getattr(animation, "n_frames", 1) >= 2
            assert animation.size == (256, 256)
    finally:
        storage.close()


def test_export_custom_sticker_files_strips_white_background(tmp_path):
    paths = _make_paths(tmp_path)
    storage = _make_storage(paths)
    service = StickerService(paths, storage, lambda: "account-1")
    try:
        buffer = io.BytesIO()
        image = Image.new("RGB", (900, 600), "white")
        ImageDraw.Draw(image).rectangle((450, 300, 479, 329), fill="red")
        image.save(buffer, format="PNG")
        saved = service.import_image(buffer.getvalue(), "meo.png", source="custom")
        parts = service.export_custom_sticker_files(saved, tmp_path / "staging")
        with Image.open(parts["thumbPath"]) as thumb:
            assert thumb.size == (256, 256)
            rgba = thumb.convert("RGBA")
            assert rgba.getpixel((0, 0))[3] == 0
            assert rgba.getpixel((128, 128))[:3] == (255, 0, 0)
    finally:
        storage.close()


def test_export_custom_sticker_files_uses_edited_size(tmp_path):
    paths = _make_paths(tmp_path)
    storage = _make_storage(paths)
    service = StickerService(paths, storage, lambda: "account-1")
    try:
        source = tmp_path / "wide.png"
        image = Image.new("RGB", (400, 200), "white")
        ImageDraw.Draw(image).rectangle((20, 20, 180, 180), fill=(200, 20, 30))
        image.save(source, format="PNG")
        converted = service.convert(source, tmp_path / "out", crop=(0.0, 0.0, 0.5), size=384)
        saved = service.commit(converted)
        assert saved["width"] == 384 and saved["height"] == 384

        parts = service.export_custom_sticker_files(saved, tmp_path / "staging")
        assert (parts["width"], parts["height"]) == (384, 384)
        with Image.open(parts["animationPath"]) as animation:
            assert animation.size == (384, 384)
        with Image.open(parts["thumbPath"]) as thumb:
            assert thumb.size == (384, 384)
    finally:
        storage.close()


def test_send_ai_sticker_uses_native_payload_when_ids_exist(qtbot, tmp_path):
    from notistalker.app import Controller

    class FakeSupervisor:
        def __init__(self):
            self.commands = []

        def is_connected(self):
            return True

        def send_message(self, payload):
            self.commands.append(dict(payload))
            return payload["requestId"]

    controller = Controller(AppPaths(tmp_path))
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    try:
        controller._send_ai_sticker(
            "thread-1",
            "user",
            {"sticker_id": "legacy", "source": "custom", "zalo_id": 12, "zalo_cate_id": 34, "zalo_type": 1},
        )
        assert len(supervisor.commands) == 1
        command = supervisor.commands[0]
        assert command["sticker"] == {"id": "12", "cateId": "34", "type": "1"}
        assert command["attachments"] == []
        controller._expire_ai_outbound(command["requestId"])
    finally:
        controller.supervisor = None


def test_ai_reply_ready_sends_custom_sticker_even_without_text_and_cleans_failure(qtbot, tmp_path):
    from notistalker.app import Controller, _staging_directory

    class FakeSupervisor:
        def __init__(self):
            self.commands = []

        def is_connected(self):
            return True

        def send_message(self, payload):
            self.commands.append(dict(payload))
            return payload["requestId"]

    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    controller.storage.apply_event(
        {
            "eventId": "event-thread-1",
            "connectionId": "connection-thread-1",
            "seq": 1,
            "eventType": "message",
            "accountId": controller.account_id,
            "normalized": {
                "messageId": "message-thread-1",
                "threadId": "thread-1",
                "threadKind": "user",
                "senderId": "thread-1",
                "senderName": "Test User",
                "serverTsMs": 1_700_000_000_000,
                "kind": "text",
                "text": "hello",
                "media": [],
            },
            "raw": {},
        }
    )
    saved = controller.sticker_service.import_image(
        _webp_bytes(),
        "custom-ai.webp",
        source="custom",
        emotion="Vui",
        ai_enabled=True,
    )
    try:
        controller._begin_thread_ai_activity("thread-1")
        controller._ai_turn_stickers["thread-1"] = [{"item": saved, "emotion": "Vui"}]
        controller._on_ai_reply_ready("thread-1", "user", [], None)

        qtbot.waitUntil(lambda: len(supervisor.commands) == 1, timeout=5000)
        command = supervisor.commands[0]
        assert command["attachments"] == []
        parts = command["customSticker"]
        assert Path(parts["animationPath"]).is_file()
        assert Path(parts["thumbPath"]).is_file()
        assert parts["width"] == 256 and parts["height"] == 256

        staging_dir = _staging_directory(paths, command["requestId"])
        assert staging_dir.is_dir()
        controller._on_command_result(command["requestId"], False, "send_failed")
        assert not staging_dir.exists()
    finally:
        controller.supervisor = None
        controller.close()


def test_add_ai_sticker_file_removes_background_and_accepts_animated_webp(qtbot, tmp_path, monkeypatch):
    from PIL import ImageDraw
    from PySide6.QtWidgets import QFileDialog
    from notistalker.app import Controller

    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)

    opaque_source = tmp_path / "white-bg.png"
    img = Image.new("RGB", (80, 60), "white")
    ImageDraw.Draw(img).rectangle((20, 15, 59, 44), fill=(20, 140, 220))
    img.save(opaque_source, format="PNG")

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_kw: (str(opaque_source), ""))
    monkeypatch.setattr(controller, "_prompt_sticker_emotion", lambda _title: "Vui")
    controller._on_add_ai_sticker_file()

    items = controller.sticker_service.list_ai_items()
    assert len(items) == 1
    with Image.open(items[0]["path"]) as saved_img:
        assert saved_img.convert("RGBA").getpixel((0, 0))[3] == 0

    anim_webp = tmp_path / "anim.webp"
    f1 = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    ImageDraw.Draw(f1).ellipse((8, 8, 32, 32), fill=(255, 0, 0, 255))
    f2 = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    ImageDraw.Draw(f2).ellipse((10, 10, 30, 30), fill=(0, 0, 255, 255))
    f1.save(anim_webp, format="WEBP", save_all=True, append_images=[f2], duration=[80, 80], loop=0)

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_kw: (str(anim_webp), ""))
    controller._on_add_ai_sticker_file()
    assert len(controller.sticker_service.list_ai_items()) == 2
    controller.close()


def test_set_ai_toggles_label_and_pick_prefers_least_recent(tmp_path):
    paths = _make_paths(tmp_path)
    storage = _make_storage(paths)
    service = StickerService(paths, storage, lambda: "account-1")
    try:
        first = _import(service)
        second = service.import_image(
            _webp_bytes("blue"),
            "khoc.webp",
            source="zalo",
            zalo_id=56,
            zalo_cate_id=78,
            emotion="Buồn",
            ai_enabled=True,
        )
        assert {row["sticker_id"] for row in service.list_ai_items()} == {
            first["sticker_id"],
            second["sticker_id"],
        }

        updated = service.set_ai(first["sticker_id"], emotion="", ai_enabled=True)
        assert updated["emotion"] == ""
        assert [row["sticker_id"] for row in service.list_ai_items()] == [second["sticker_id"]]

        service.set_ai(second["sticker_id"], ai_enabled=False)
        assert service.list_ai_items() == []
    finally:
        storage.close()


def test_pick_for_emotion_skips_excluded_and_uses_lru(tmp_path):
    paths = _make_paths(tmp_path)
    storage = _make_storage(paths)
    service = StickerService(paths, storage, lambda: "account-1")
    try:
        first = service.import_image(
            _webp_bytes("red"), "a.webp", emotion="Vui", ai_enabled=True, source="zalo",
            zalo_id=1, zalo_cate_id=2,
        )
        second = service.import_image(
            _webp_bytes("green"), "b.webp", emotion="vui", ai_enabled=True, source="zalo",
            zalo_id=3, zalo_cate_id=4,
        )
        picked = service.pick_for_emotion("VUI", exclude_ids=[first["sticker_id"]])
        assert picked["sticker_id"] == second["sticker_id"]

        storage.mark_sticker_used("account-1", first["sticker_id"], ts=1)
        storage.mark_sticker_used("account-1", second["sticker_id"], ts=2)
        assert service.pick_for_emotion("vui")["sticker_id"] == first["sticker_id"]

        assert fold_emotion("  Vui vẻ  ") == fold_emotion("vui ve")
    finally:
        storage.close()


def test_build_sticker_tool_uses_user_labels_and_limits_count():
    tool = build_sticker_tool(["Vui", "Buồn"], 3)
    assert tool["name"] == STICKER_TOOL_NAME
    properties = tool["parameters"]["properties"]
    assert properties["emotion"]["enum"] == ["Vui", "Buồn"]
    assert properties["count"]["minimum"] == 1
    assert properties["count"]["maximum"] == 3
    assert tool["parameters"]["required"] == ["emotion"]

    clamped = build_sticker_tool(["Vui"], 99)
    assert clamped["parameters"]["properties"]["count"]["maximum"] == MAX_STICKERS_PER_REPLY


def test_controller_sticker_tool_queues_repeats_and_caps(qtbot, tmp_path):
    from notistalker.app import Controller

    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    saved = _import(controller.sticker_service)

    tools, execute = controller._chat_sticker_tools_for_reply(
        thread_id="thread-1",
        settings=AiSettings(sticker_enabled=True, sticker_max_per_reply=2),
    )
    assert tools and tools[0]["name"] == STICKER_TOOL_NAME
    assert execute("send_emotion_sticker", {"emotion": "không có"})["ok"] is False

    queued = execute("send_emotion_sticker", {"emotion": "vui ve", "count": 9})
    assert queued["ok"] is True
    assert queued["queued"] == 2
    assert len(controller._ai_turn_stickers["thread-1"]) == 2
    assert execute("send_emotion_sticker", {"emotion": "Vui vẻ"})["ok"] is False
    assert controller.storage.get_custom_sticker(controller.account_id, saved["sticker_id"])["ai_last_used_ms"] > 0

    assert controller._chat_sticker_tools_for_reply(
        thread_id="thread-1",
        settings=AiSettings(sticker_enabled=False),
    ) == (None, None)


class TestStickerPanel:
    def test_panel_emits_emotion_and_toggle_changes(self, qtbot):
        from notistalker.ui.ai_feature_panels import StickerPanel

        panel = StickerPanel()
        qtbot.addWidget(panel)
        panel.set_settings({"sticker_enabled": True, "sticker_max_per_reply": 2})
        assert panel.enabled_toggle.isChecked() is True
        assert panel.max_spin.value() == 2
        panel.set_items(
            [
                {
                    "sticker_id": "s-1",
                    "emotion": "Vui",
                    "ai_enabled": 1,
                    "source": "zalo",
                }
            ]
        )
        assert "1 sticker" in panel.count_badge.text()
        emitted: list[dict] = []
        panel.settingsChanged.connect(emitted.append)
        panel.max_spin.setValue(3)
        assert emitted[-1] == {"sticker_max_per_reply": 3}

        created = []
        edited = []
        panel.createRequested.connect(lambda: created.append(True))
        panel.editRequested.connect(edited.append)
        panel.create_button.click()
        assert created == [True]
        edit_btn = next(
            btn for btn in panel.findChildren(type(panel.create_button))
            if btn.property("panelAction") == "editSticker"
        )
        edit_btn.click()
        assert len(edited) == 1 and edited[0]["sticker_id"] == "s-1"


def test_sticker_settings_round_trip_and_clamp():
    settings = AiSettings.from_dict(
        {"features": {"sticker": {"enabled": True, "maxPerReply": 2}}}
    )
    assert settings.sticker_enabled is True
    assert settings.sticker_max_per_reply == 2
    assert settings.to_dict()["features"]["sticker"] == {"enabled": True, "maxPerReply": 2}

    too_high = AiSettings.from_dict({"features": {"sticker": {"maxPerReply": 99}}})
    assert too_high.sticker_max_per_reply == MAX_STICKERS_PER_REPLY
    assert AiSettings().sticker_enabled is False
