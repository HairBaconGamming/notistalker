from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QLabel, QProgressBar, QPushButton

from notistalker.ai import AiProviderError
from notistalker.app import Controller, _OutboundStageTask
from notistalker.paths import AppPaths
from notistalker.ui.member_panel import GroupMemberPanel


class FakeSupervisor(QObject):
    def __init__(self):
        super().__init__()
        self.commands = []
        self.backfill_requests = []
        self.board_requests = []
        self.state_requests = []
        self.member_requests = []
        self.sticker_requests = []
        self.discovery_requests = []

    def is_connected(self):
        return True

    def send_message(self, payload):
        self.commands.append(dict(payload))
        return payload["requestId"]

    def list_stickers(self, keyword, request_id=None, cate_id=None):
        request_id = request_id or f"sticker-{len(self.sticker_requests) + 1}"
        self.sticker_requests.append({"keyword": keyword, "cateId": cate_id, "requestId": request_id})
        return request_id

    def discover_stickers(self, keyword="", offset=0, limit=20, request_id=None):
        request_id = request_id or f"discovery-{len(self.discovery_requests) + 1}"
        self.discovery_requests.append({"keyword": keyword, "requestId": request_id})
        return request_id

    def backfill_messages(self, payload, **fields):
        command = {**payload, **fields}
        self.backfill_requests.append(command)
        return command["requestId"]

    def get_group_members(self, thread_id, request_id=None):
        request_id = request_id or f"members-{len(self.member_requests) + 1}"
        self.member_requests.append({"threadId": thread_id, "requestId": request_id})
        return request_id

    def get_conversation_state(self, request_id=None):
        request_id = request_id or f"state-{len(self.state_requests) + 1}"
        self.state_requests.append(request_id)
        return request_id

    def list_board(self, thread_id, request_id=None):
        request_id = request_id or f"board-{len(self.board_requests) + 1}"
        self.board_requests.append({"threadId": thread_id, "requestId": request_id})
        return request_id

    def react_message(self, *args, **kwargs):
        return "react-1"

    def undo_message(self, *args, **kwargs):
        return "undo-1"

    def delete_message(self, *args, **kwargs):
        return "delete-1"

    def forward_message(self, *args, **kwargs):
        return "forward-1"

    def seen_thread(self, *args, **kwargs):
        return "seen-1"

    def typing_thread(self, *args, **kwargs):
        return "typing-1"

    def pin_conversation(self, *args, **kwargs):
        return "pin-1"

    def mute_conversation(self, *args, **kwargs):
        return "mute-1"

    def archive_conversation(self, *args, **kwargs):
        return "archive-1"

    def mark_unread(self, *args, **kwargs):
        return "unread-1"

    def delete_conversation(self, *args, **kwargs):
        return "delete-chat-1"

    def update_conversation_labels(self, *args, **kwargs):
        return "labels-1"

    def stop(self):
        return None


def _stored_conversation(controller, thread_id="thread-send", kind="group"):
    controller.storage.apply_event(
        {
            "eventId": f"event-{thread_id}",
            "connectionId": f"connection-{thread_id}",
            "seq": 1,
            "eventType": "message",
            "accountId": controller.account_id,
            "normalized": {
                "messageId": f"message-{thread_id}",
                "threadId": thread_id,
                "threadKind": kind,
                "senderId": "sender-1",
                "senderName": "Người gửi",
                "serverTsMs": 1_700_000_000_000,
                "kind": "text",
                "text": "Tin nhắn cũ",
                "media": [],
            },
            "raw": {},
        }
    )
    return next(
        conversation
        for conversation in controller.storage.list_conversations(controller.account_id)
        if conversation["thread_id"] == thread_id
    )


def test_controller_custom_sticker_library_reaches_picker(qtbot, tmp_path):
    from PIL import Image, ImageDraw

    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    source = tmp_path / "source.png"
    image = Image.new("RGB", (40, 30), "white")
    ImageDraw.Draw(image).rectangle((8, 6, 31, 23), fill=(30, 60, 200))
    image.save(source, format="PNG")
    converted = controller.sticker_service.convert(source, paths.stickers_tmp_dir)
    controller.sticker_service.commit(converted)
    controller.chat_view.composer.set_conversation({"thread_id": "thread-1", "kind": "group", "name": "Nhóm"})
    picker = controller.chat_view.composer.sticker_picker
    picker.show()
    picker.custom_tab.click()
    assert picker.grid_layout.count() == 1
    assert picker.custom_tab.text() == "Sticker của tôi (1)"
    controller.close()


def test_controller_sticker_discovery_reaches_picker_and_ignores_stale_results(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    picker = controller.chat_view.composer.sticker_picker
    picker.show()
    picker.gif_tab.click()
    request_id = supervisor.discovery_requests[-1]["requestId"]
    controller._on_sticker_discovery("stale", {"items": [{"id": "stale"}]})
    assert controller._sticker_discovery_snapshot == {}
    snapshot = {
        "keyword": "",
        "keywords": ["mèo cười"],
        "stickerCategories": [{"id": "3", "name": "Động vật"}],
        "gifCategories": [{"id": "1", "name": "Reactions", "keywords": ["wow"]}],
        "items": [{"source": "giphy", "id": "gif-1", "name": "Vui", "url": "https://example.invalid/original.gif"}],
        "errors": [],
    }
    controller._on_sticker_discovery(request_id, snapshot)
    assert controller._sticker_discovery_snapshot == snapshot
    assert picker._discovery_loaded is True
    assert picker.grid_layout.count() == 1
    assert any(button.text() == "Reactions" for button in picker.choice_host.findChildren(QPushButton, "StickerChoice"))

    controller.search_stickers("", 3)
    assert supervisor.sticker_requests[-1]["cateId"] == 3
    controller.discover_stickers("lỗi")
    failed_request = supervisor.discovery_requests[-1]["requestId"]
    controller._on_command_result(failed_request, False, "Không tải được GIF")
    assert "Không tải được GIF" in picker.status_label.text()
    assert picker.status_label.property("tone") == "error"
    controller.supervisor = None
    controller.close()


def test_controller_rejects_stale_sticker_results_and_resets_discovery_on_disconnect(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    picker = controller.chat_view.composer.sticker_picker

    controller.search_stickers("cũ")
    stale_request = supervisor.sticker_requests[-1]["requestId"]
    controller.search_stickers("mới")
    current_request = supervisor.sticker_requests[-1]["requestId"]
    controller._on_sticker_catalog(stale_request, [{"id": 1, "name": "Cũ"}])
    assert picker._items == []
    controller._on_sticker_catalog(current_request, [{"id": 2, "name": "Mới"}])
    assert [item["id"] for item in picker._items] == [2]

    controller.discover_stickers("")
    assert picker._discovery_loading is True
    controller._on_connection_closed(1)
    assert picker._discovery_loading is False
    assert "Mất kết nối" in picker._discovery_error
    previous_requests = len(supervisor.discovery_requests)
    controller.discover_stickers("")
    assert len(supervisor.discovery_requests) == previous_requests + 1
    assert picker._discovery_loading is True
    controller.supervisor = None
    controller.close()


def test_remote_settings_persist_and_corrupt_state_does_not_block_app(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    controller._on_remote_settings(
        {
            "requestId": "settings-test",
            "changes": {"imageLimit": 40 * 1024 * 1024, "fileLimit": 200 * 1024 * 1024, "videoLimit": 400 * 1024 * 1024},
        }
    )
    assert controller.media_settings.image_limit == 40 * 1024 * 1024
    config = json.loads(paths.config_file.read_text(encoding="utf-8"))
    assert config["imageLimit"] == 40 * 1024 * 1024
    controller.close()

    paths.sessions_dir.mkdir(parents=True, exist_ok=True)
    (paths.sessions_dir / "remote-access.json").write_bytes(b"broken")
    recovered = Controller(paths)
    qtbot.addWidget(recovered.window)
    assert recovered.remote.available is False
    assert recovered.storage.archive_summary(recovered.account_id)["messages"] == 0
    recovered.close()


def test_desktop_download_button_exports_verified_plaintext(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    content = b"plaintext desktop export\x00\xff"
    digest = hashlib.sha256(content).hexdigest()
    blob = paths.blob_path(digest)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(content)
    try:
        media_id = controller.storage.apply_event(
            {
                "eventId": "event-export",
                "connectionId": "connection-export",
                "seq": 1,
                "eventType": "message",
                "accountId": controller.account_id,
                "normalized": {
                    "messageId": "message-export",
                    "threadId": "thread-export",
                    "threadKind": "user",
                    "senderId": "sender-export",
                    "senderName": "Người gửi",
                    "serverTsMs": 1_700_000_000_000,
                    "kind": "file",
                    "text": "bao-cao.bin",
                    "media": [
                        {
                            "kind": "file",
                            "scope": "message",
                            "ordinal": 0,
                            "candidates": ["https://file-stal-21.dlfl.vn/bao-cao.bin"],
                            "originalName": "bao-cao.bin",
                            "declaredMime": "application/octet-stream",
                        }
                    ],
                },
                "raw": {},
            }
        )["mediaIds"][0]
        controller.storage.media_downloaded(
            media_id,
            digest,
            paths.blob_relative_path(digest),
            "application/octet-stream",
            len(content),
        )
        controller.chat_view.refresh()
        destination = tmp_path / "downloaded" / "bao-cao.bin"
        destination.parent.mkdir()
        monkeypatch.setattr(
            "notistalker.app.QFileDialog.getSaveFileName",
            lambda *_args, **_kwargs: (str(destination), ""),
        )
        controller.window.show()
        controller.window.select_page(1)
        qtbot.waitUntil(lambda: bool(controller.chat_view._message_cards), timeout=3000)
        card = next(iter(controller.chat_view._message_cards.values()))
        button = next(button for button in card.findChildren(QPushButton) if button.text() == "Tải")

        with qtbot.waitSignal(controller.mediaExportFinished, timeout=3000) as blocker:
            button.click()

        assert blocker.args == [media_id, "", str(destination)]
        assert destination.read_bytes() == content
        assert hashlib.sha256(destination.read_bytes()).hexdigest() == digest
    finally:
        controller.chat_view._auto_read_timer.stop()
        controller.close()


def test_recoverable_qr_error_and_theme_persistence(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    controller.window.show()

    controller._on_fatal("session_invalid", "Session expired")
    assert controller.window.connection_page._state == "needs_qr"
    assert controller.window.connection_page.retry_button.isEnabled()
    assert "QR" in controller.window.status_label.text()

    controller.window.toggle_theme()
    config = json.loads(paths.config_file.read_text(encoding="utf-8"))
    assert config["theme"] == "dark"
    controller.close()


def test_controller_sends_text_mentions_quote_and_restores_failure(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    conversation = _stored_conversation(controller)
    controller.chat_view.current_thread = conversation["thread_id"]
    controller.chat_view._update_chat_header(conversation)
    payload = {
        "text": "🙂 Xin chào @An",
        "mentions": [{"uid": "user-an", "pos": len("🙂 Xin chào "), "len": len("@An"), "type": 0}],
        "quote": {
            "messageId": "message-thread-send",
            "cliMsgId": "",
            "senderId": "sender-1",
            "senderName": "Người gửi",
            "text": "Tin nhắn cũ",
            "kind": "text",
        },
        "attachments": [],
        "sticker": None,
    }
    try:
        controller.send_message(payload)
        assert len(supervisor.commands) == 1
        command = supervisor.commands[0]
        assert command["threadId"] == "thread-send"
        assert command["threadKind"] == "group"
        assert "sticker" not in command
        assert command["mentions"][0]["pos"] == len("🙂 Xin chào ".encode("utf-16-le")) // 2
        assert command["mentions"][0]["len"] == len("@An".encode("utf-16-le")) // 2
        assert command["quote"]["cliMsgId"] == "message-thread-send"
        assert command["quote"]["msgType"] == "webchat"
        controller._on_command_result(command["requestId"], False, "từ chối")
        assert controller.chat_view.composer.text_edit.toPlainText() == payload["text"]
        assert controller.chat_view.composer._quote["messageId"] == "message-thread-send"
    finally:
        controller.supervisor = None
        controller.close()


def test_custom_animated_gif_is_staged_with_matching_extension_mime_and_hash(qtbot, tmp_path):
    from pathlib import Path

    from PIL import Image, ImageDraw

    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    conversation = _stored_conversation(controller)
    controller.chat_view.current_thread = conversation["thread_id"]
    controller.chat_view._update_chat_header(conversation)
    controller.chat_view.composer.set_conversation(conversation)
    source = tmp_path / "source.gif"
    first = Image.new("RGB", (32, 24), "white")
    second = Image.new("RGB", (32, 24), "white")
    ImageDraw.Draw(first).rectangle((6, 4, 25, 19), fill="red")
    ImageDraw.Draw(second).rectangle((6, 4, 25, 19), fill="blue")
    first.save(source, format="GIF", save_all=True, append_images=[second], duration=100, loop=0)
    converted = controller.sticker_service.convert(source, paths.stickers_tmp_dir)
    saved = controller.sticker_service.commit(converted)
    try:
        assert saved["is_animated"] == 1
        assert saved["mime"] == "image/gif"
        controller.chat_view.composer._send_custom_sticker(saved)
        qtbot.waitUntil(lambda: bool(supervisor.commands), timeout=5000)
        command = supervisor.commands[0]
        assert command["attachments"] == []
        parts = command["customSticker"]
        animation = Path(parts["animationPath"])
        thumb = Path(parts["thumbPath"])
        staging = (paths.media_dir / "outbound" / command["requestId"]).resolve()
        assert animation.parent == staging and thumb.parent == staging
        assert animation.suffix == ".webp" and animation.is_file()
        assert thumb.suffix == ".png" and thumb.is_file()
        assert parts["width"] > 0 and parts["height"] > 0
        with Image.open(animation) as preview:
            assert preview.format == "WEBP"
            assert getattr(preview, "n_frames", 1) >= 2
        with Image.open(thumb) as preview:
            assert preview.format == "PNG"
        controller._on_command_result(command["requestId"], True, "")
        assert [item["sticker_id"] for item in controller.sticker_service.list_items()] == [saved["sticker_id"]]
    finally:
        controller.supervisor = None
        controller.close()


def test_custom_sticker_send_failure_keeps_library_and_restores_attachment(qtbot, tmp_path):
    from PIL import Image, ImageDraw

    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    conversation = _stored_conversation(controller)
    controller.chat_view.current_thread = conversation["thread_id"]
    controller.chat_view._update_chat_header(conversation)
    controller.chat_view.composer.set_conversation(conversation)
    source = tmp_path / "source.png"
    image = Image.new("RGB", (40, 30), "white")
    ImageDraw.Draw(image).rectangle((8, 6, 31, 23), fill=(30, 60, 200))
    image.save(source, format="PNG")
    converted = controller.sticker_service.convert(source, paths.stickers_tmp_dir)
    saved = controller.sticker_service.commit(converted)
    try:
        controller.chat_view.composer._send_custom_sticker(saved)
        qtbot.waitUntil(lambda: bool(supervisor.commands), timeout=5000)
        command = supervisor.commands[0]
        assert command["attachments"] == []
        assert Path(command["customSticker"]["animationPath"]).is_file()
        controller._on_command_result(command["requestId"], False, "từ chối")
        assert [item["sticker_id"] for item in controller.sticker_service.list_items()] == [saved["sticker_id"]]
        restored = controller.chat_view.composer._attachments
        assert len(restored) == 1
        assert restored[0]["customStickerId"] == saved["sticker_id"]
        assert restored[0]["sha256"] == saved["sha256"]
    finally:
        controller.supervisor = None
        controller.close()


def test_outbound_staging_rejects_supplied_hash_mismatch(tmp_path):
    paths = AppPaths(tmp_path)
    source = tmp_path / "sticker.webp"
    content = b"same-size-but-corrupted"
    source.write_bytes(content)
    calls = []
    task = _OutboundStageTask(
        paths,
        "request-hash",
        [{
            "path": str(source),
            "kind": "image",
            "originalName": "sticker.webp",
            "declaredMime": "image/webp",
            "declaredSize": len(content),
            "sha256": "0" * 64,
        }],
        lambda request_id, staged, error: calls.append((request_id, staged, error)),
    )
    task.run()
    assert calls == [("request-hash", None, "checksum_mismatch")]


def test_outbound_staging_accepts_ai_request_ids(tmp_path):
    paths = AppPaths(tmp_path)
    source = tmp_path / "sticker.webp"
    content = b"RIFF-sticker-bytes"
    source.write_bytes(content)
    calls = []
    request_id = "ai:2f1c9f22-0000-4000-8000-000000000000"
    task = _OutboundStageTask(
        paths,
        request_id,
        [{
            "path": str(source),
            "kind": "image",
            "originalName": "sticker.webp",
            "declaredMime": "image/webp",
            "declaredSize": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }],
        lambda rid, staged, error: calls.append((rid, staged, error)),
    )
    task.run()
    assert len(calls) == 1
    rid, staged, error = calls[0]
    assert (rid, error) == (request_id, "")
    assert staged and Path(staged[0]["path"]).is_file()


def test_conversation_state_sync_updates_sidebar_filter(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    controller.window.show()
    controller.window.select_page(1)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    first = _stored_conversation(controller, "thread-first", "group")
    second = _stored_conversation(controller, "thread-second", "user")
    try:
        controller.storage.apply_conversation_state(controller.account_id, {
            "pinned": [first["thread_id"]],
            "muted": [{ "id": second["thread_id"], "duration": 0 }],
            "errors": [],
        })
        controller.request_conversation_state()
        request_id = supervisor.state_requests[0]
        controller._on_conversation_state(request_id, {
            "pinned": [first["thread_id"]],
            "muted": [{ "id": second["thread_id"], "duration": 0 }],
            "errors": [],
        })
        controller.chat_view._set_conversation_state_filter("pinned")
        assert controller.chat_view.conversation_list.count() == 1
        item = controller.chat_view.conversation_list.item(0)
        assert item.data(Qt.UserRole)["thread_id"] == first["thread_id"]
        assert item.data(Qt.UserRole)["_display"]["state_badge"] == "Ghim"
    finally:
        controller.chat_view._auto_read_timer.stop()
        controller.window.close()
        controller.supervisor = None
        controller.close()


def test_group_member_panel_caches_profiles_and_inserts_mentions(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    controller.window.show()
    controller.window.select_page(1)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    conversation = _stored_conversation(controller, "thread-group", "group")
    controller.chat_view.current_thread = conversation["thread_id"]
    controller.chat_view._update_chat_header(conversation)
    try:
        controller.chat_view._toggle_members()
        assert controller.chat_view.member_panel.isVisible()
        request_id = supervisor.member_requests[0]["requestId"]
        members = [{"id": "u1", "displayName": "Alice", "alias": "Ali", "avatar": "https://avatar.example/u1.png", "isAdmin": True}]
        pending = [{ "id": "u2", "displayName": "Bob", "avatar": "https://avatar.example/u2.png" }]
        controller._on_group_members(request_id, conversation["thread_id"], members, pending, { "purpose": "Học tập", "roles": ["admin"], "memberCount": 1 })
        assert controller.storage.list_group_members(controller.account_id, conversation["thread_id"])[0]["alias"] == "Ali"
        assert controller.chat_view.member_panel._members[0]["displayName"] == "Alice"
        mention = next(button for button in controller.chat_view.member_panel.findChildren(QPushButton) if button.accessibleName() == "Nhắc đến Alice")
        mention.click()
        assert "@Ali" in controller.chat_view.composer.text_edit.toPlainText()
    finally:
        controller.chat_view._auto_read_timer.stop()
        controller.window.close()
        controller.supervisor = None
        controller.close()


def test_group_member_panel_marks_uid_only_names_as_incomplete(qtbot):
    panel = GroupMemberPanel()
    qtbot.addWidget(panel)
    panel.set_items(
        [
            {"id": "uid-only", "displayName": "uid-only"},
            {"id": "named", "displayName": "Alice"},
            {"id": "fallback", "displayName": "fallback", "zaloName": "Zalo Fallback"},
        ],
        [],
        {},
    )
    panel.show()

    labels = {label.text(): label for label in panel.findChildren(QLabel)}
    assert labels["uid-only"].objectName() == "MemberNameMuted"
    assert labels["uid-only"].toolTip() == "Chưa tải được hồ sơ thành viên"
    assert labels["Alice"].objectName() == "MemberName"
    assert labels["Zalo Fallback"].objectName() == "MemberName"
    panel.close()


def test_group_member_disconnect_clears_request_and_allows_retry(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    controller.window.show()
    controller.window.select_page(1)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    conversation = _stored_conversation(controller, "thread-group", "group")
    controller.chat_view.current_thread = conversation["thread_id"]
    controller.chat_view._update_chat_header(conversation)
    try:
        controller.chat_view._toggle_members()
        first_request = supervisor.member_requests[0]["requestId"]
        assert conversation["thread_id"] in controller._member_requests

        controller._on_connection_closed(0)

        assert conversation["thread_id"] not in controller._member_requests
        assert controller._member_pending_thread is None
        assert not controller._member_refresh_timer.isActive()
        assert "Mất kết nối" in controller.chat_view.member_panel._error

        controller.request_group_members(conversation["thread_id"])
        assert len(supervisor.member_requests) == 2
        second_request = supervisor.member_requests[1]["requestId"]
        controller._on_group_members(first_request, conversation["thread_id"], [{"id": "late", "displayName": "Late"}], [], {})
        assert controller.chat_view.member_panel._members == []
        controller._on_group_members(second_request, conversation["thread_id"], [{"id": "u1", "displayName": "Alice"}], [], {})
        assert controller.chat_view.member_panel._members[0]["displayName"] == "Alice"
    finally:
        controller.chat_view._auto_read_timer.stop()
        controller.window.close()
        controller.supervisor = None
        controller.close()


def test_group_member_partial_snapshot_preserves_cached_profile(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    controller.window.show()
    controller.window.select_page(1)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    conversation = _stored_conversation(controller, "thread-group", "group")
    controller.chat_view.current_thread = conversation["thread_id"]
    controller.chat_view._update_chat_header(conversation)
    try:
        controller.chat_view._toggle_members()
        first_request = supervisor.member_requests[0]["requestId"]
        controller._on_group_members(
            first_request,
            conversation["thread_id"],
            [{"id": "u1", "displayName": "Alice", "alias": "Ali", "avatar": "https://avatar.example/u1.png", "zaloName": "alice"}],
            [],
            {"purpose": "Học tập", "roles": ["admin"]},
        )

        controller.request_group_members(conversation["thread_id"])
        second_request = supervisor.member_requests[1]["requestId"]
        controller._on_group_members(
            second_request,
            conversation["thread_id"],
            [{"id": "u1", "displayName": "u1", "alias": "", "avatar": "", "zaloName": ""}],
            [],
            {"purpose": "", "roles": []},
        )

        stored = controller.storage.list_group_members(controller.account_id, conversation["thread_id"])[0]
        assert stored["display_name"] == "Alice"
        assert stored["alias"] == "Ali"
        assert stored["avatar_url"] == "https://avatar.example/u1.png"
        assert stored["zalo_name"] == "alice"
        assert controller.chat_view.member_panel._members[0]["displayName"] == "Alice"
        assert controller.chat_view.member_panel._extra["purpose"] == "Học tập"

        controller.chat_view.set_group_members_loading(conversation["thread_id"])
        assert controller.chat_view.member_panel._members[0]["displayName"] == "Alice"
        assert controller.chat_view.member_panel.findChildren(QProgressBar)
        assert controller.chat_view.member_panel._members[0]["displayName"] == "Alice"
        controller.request_group_members(conversation["thread_id"])
        third_request = supervisor.member_requests[-1]["requestId"]
        detail = "group_members_failed: profile batch 2 (50)"
        controller._on_command_result(third_request, False, detail)
        assert controller.chat_view.member_panel._members[0]["displayName"] == "Alice"
        assert controller.chat_view.member_panel._error == ""

        controller.request_group_members(conversation["thread_id"])
        fourth_request = supervisor.member_requests[-1]["requestId"]
        original_recover = controller._recover_group_members_from_local_state
        controller._recover_group_members_from_local_state = lambda *args, **kwargs: False
        try:
            controller._on_command_result(
                fourth_request,
                False,
                "group_members_unavailable: Zalo returned group roster data but no valid member IDs.",
            )
        finally:
            controller._recover_group_members_from_local_state = original_recover
        assert "quyền xem thành viên" in controller.chat_view.member_panel._error
    finally:
        controller.chat_view._auto_read_timer.stop()
        controller.window.close()
        controller.supervisor = None
        controller.close()


def test_group_member_pending_failure_preserves_cached_rows(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    controller.window.show()
    controller.window.select_page(1)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    conversation = _stored_conversation(controller, "thread-group", "group")
    controller.chat_view.current_thread = conversation["thread_id"]
    controller.chat_view._update_chat_header(conversation)
    try:
        controller.chat_view._toggle_members()
        first_request = supervisor.member_requests[0]["requestId"]
        controller._on_group_members(
            first_request,
            conversation["thread_id"],
            [{"id": "u1", "displayName": "Alice"}],
            [{"id": "u2", "displayName": "Bob", "avatar": "https://avatar.example/u2.png"}],
            {"memberCount": 1, "pendingAvailable": True},
        )

        controller.request_group_members(conversation["thread_id"])
        second_request = supervisor.member_requests[-1]["requestId"]
        controller._on_group_members(
            second_request,
            conversation["thread_id"],
            [{"id": "u1", "displayName": "Alice"}],
            [],
            {"memberCount": 1, "pendingAvailable": False},
        )

        stored = controller.storage.list_pending_group_members(controller.account_id, conversation["thread_id"])
        assert [member["user_id"] for member in stored] == ["u2"]
        assert stored[0]["display_name"] == "Bob"
        assert controller.chat_view.member_panel._pending[0]["displayName"] == "Bob"
        assert controller.chat_view.member_panel._pending[0]["avatar"] == "https://avatar.example/u2.png"
    finally:
        controller.chat_view._auto_read_timer.stop()
        controller.window.close()
        controller.supervisor = None
        controller.close()


def test_group_board_panel_loads_caches_and_refreshes_on_events(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    controller.window.show()
    controller.window.select_page(1)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    conversation = _stored_conversation(controller, "thread-group", "group")
    controller.chat_view.current_thread = conversation["thread_id"]
    controller.chat_view._update_chat_header(conversation)
    try:
        controller.chat_view._toggle_board()
        assert controller.chat_view.board_panel.isVisible()
        request_id = supervisor.board_requests[0]["requestId"]
        items = [{"id": "poll-1", "kind": "poll", "payload": {"question": "Chọn ngày?", "options": []}, "updatedAt": 10}]
        controller._on_board_snapshot(request_id, conversation["thread_id"], items)
        assert controller.storage.list_board_items(controller.account_id, conversation["thread_id"])[0]["payload"]["question"] == "Chọn ngày?"
        assert controller.chat_view.board_panel._items == items

        controller._on_board_event({"threadId": conversation["thread_id"], "eventType": "update_board", "data": {}})
        qtbot.waitUntil(lambda: len(supervisor.board_requests) == 2, timeout=2000)
        second_id = supervisor.board_requests[1]["requestId"]
        controller._on_command_result(second_id, False, "board_failed: Lỗi board")
        assert controller.chat_view.board_panel._error.startswith("Không tải được board")
    finally:
        controller.chat_view._auto_read_timer.stop()
        controller.window.close()
        controller.supervisor = None
        controller.close()


def test_backfill_completion_refreshes_without_switching_current_thread(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    first = _stored_conversation(controller, "thread-first", "group")
    second = _stored_conversation(controller, "thread-second", "user")
    controller.chat_view.current_thread = second["thread_id"]
    controller.chat_view._update_chat_header(second)
    refreshes = []
    monkeypatch.setattr(controller.chat_view, "refresh", lambda **_kwargs: refreshes.append("sidebar"))
    monkeypatch.setattr(controller.chat_view, "refresh_messages", lambda **_kwargs: refreshes.append("messages"))
    try:
        controller.start_backfill(first["thread_id"], "cloud")
        request_id = supervisor.backfill_requests[0]["requestId"]
        controller._record_backfill_submission({
            "origin": "backfill",
            "accountId": controller.account_id,
            "backfillRequestId": request_id,
            "normalized": {"threadId": first["thread_id"]},
        })
        controller._on_backfill_progress({
            "requestId": request_id,
            "threadId": first["thread_id"],
            "mode": "cloud",
            "phase": "fetch_complete",
            "fetched": 1,
            "archived": 1,
            "expected": 1,
            "hasMore": False,
        })
        controller._on_command_result(request_id, True, "")
        controller._on_backfill_archive_committed({
            "origin": "backfill",
            "backfillRequestId": request_id,
            "inserted": True,
        })
        assert controller._backfill_job is None
        assert controller.chat_view.current_thread == second["thread_id"]
        assert refreshes == ["sidebar"]
    finally:
        controller.supervisor = None
        controller.close()


def test_backfill_failure_waits_for_submitted_events_to_drain(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    conversation = _stored_conversation(controller, "thread-first", "group")
    monkeypatch.setattr(controller.chat_view, "refresh", lambda **_kwargs: None)
    monkeypatch.setattr(controller.chat_view, "refresh_messages", lambda **_kwargs: None)
    try:
        controller.start_backfill(conversation["thread_id"], "cloud")
        request_id = supervisor.backfill_requests[0]["requestId"]
        controller._record_backfill_submission({
            "origin": "backfill",
            "accountId": controller.account_id,
            "backfillRequestId": request_id,
            "normalized": {"threadId": conversation["thread_id"]},
        })
        controller._fail_backfill(request_id, "Mất kết nối giữa chừng.")
        assert controller._backfill_job is not None
        assert controller.chat_view._backfill_active is True
        controller._on_backfill_archive_committed({
            "origin": "backfill",
            "backfillRequestId": request_id,
            "inserted": True,
        })
        assert controller._backfill_job is None
        assert controller.chat_view._backfill_active is False
        assert controller.chat_view._backfill_error is True
    finally:
        controller.supervisor = None
        controller.close()


def test_controller_stages_attachment_with_hash_and_locks_target_thread(qtbot, tmp_path):
    from pathlib import Path

    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    supervisor = FakeSupervisor()
    controller.supervisor = supervisor
    first = _stored_conversation(controller, "thread-first", "user")
    second = _stored_conversation(controller, "thread-second", "user")
    source = tmp_path / "original.txt"
    content = b"original outbound bytes\x00\xff"
    source.write_bytes(content)
    controller.chat_view.current_thread = first["thread_id"]
    controller.chat_view._update_chat_header(first)
    payload = {
        "text": "Gửi tệp",
        "mentions": [],
        "quote": None,
        "attachments": [
            {
                "path": str(source),
                "kind": "file",
                "originalName": source.name,
                "declaredMime": "text/plain",
                "declaredSize": len(content),
            }
        ],
        "sticker": None,
    }
    try:
        controller.send_message(payload)
        controller.chat_view.current_thread = second["thread_id"]
        controller.chat_view._update_chat_header(second)
        qtbot.waitUntil(lambda: bool(supervisor.commands), timeout=3000)
        command = supervisor.commands[0]
        assert command["threadId"] == "thread-first"
        staged = command["attachments"][0]
        staged_path = paths.media_dir / "outbound" / command["requestId"] / Path(staged["path"]).name
        assert staged_path.read_bytes() == content
        assert staged["sha256"] == hashlib.sha256(content).hexdigest()
        controller._on_command_result(command["requestId"], True, "")
        assert not controller._pending_outbound
    finally:
        controller.supervisor = None
        controller.close()


def test_ai_job_defers_retryable_provider_error(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    try:
        controller.storage.enqueue_ai_job(
            controller.account_id,
            {
                "job_type": "alert_classification",
                "dedupe_key": "m-1",
                "payload": {"message_id": "m-1", "thread_id": "thread-1"},
            },
        )
        claimed = controller.storage.claim_ai_job(controller.account_id, worker_id="w-1")
        assert claimed is not None
        job_id = str(claimed["job_id"])

        def unavailable(*_args, **_kwargs):
            raise AiProviderError(
                "[Lỗi 503 Máy chủ từ custom]: busy. Nhà cung cấp AI đang quá tải.",
                provider="custom",
                status_code=503,
                retryable=True,
            )

        controller._process_alert_classification_job = unavailable
        controller._process_ai_job(claimed, "w-1")

        stored = controller.storage.get_ai_job(controller.account_id, job_id)
        assert stored is not None
        assert stored["state"] == "pending"
        assert stored["next_retry_at_ms"] >= time.time_ns() // 1_000_000 + 29_000
        assert "503" in stored["last_error"]
    finally:
        controller.supervisor = None
        controller.close()


def test_switch_account_keeps_messages_search_and_kpi_isolated(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    first_id = controller.account_id
    try:
        _stored_conversation(controller, "thread-shared")
        second_id = "account-second"
        controller.storage.ensure_account(second_id, zalo_uid="999", display_name="Tài khoản hai")
        controller.storage.apply_event(
            {
                "eventId": "event-second-1",
                "connectionId": "connection-second",
                "seq": 1,
                "eventType": "message",
                "accountId": second_id,
                "normalized": {
                    "messageId": "message-second-1",
                    "threadId": "thread-shared",
                    "threadKind": "user",
                    "senderId": "sender-2",
                    "senderName": "Người gửi hai",
                    "serverTsMs": 1_700_000_500_000,
                    "kind": "text",
                    "text": "Tin riêng của tài khoản hai",
                    "media": [],
                },
                "raw": {},
            }
        )

        assert controller.switch_account(second_id, auto_connect=False) is True
        assert controller.account_id == second_id
        assert controller.chat_view.account_id == second_id
        assert controller.window.chat_view is controller.chat_view
        assert controller.window.stack.indexOf(controller.chat_view) == 1
        assert controller.remote.account_id == second_id
        assert controller.chat_view.current_thread is None
        assert controller.window.connection_page._active_account_id == second_id

        second_texts = [row["text"] for row in controller.storage.list_messages(second_id, "thread-shared")]
        first_texts = [row["text"] for row in controller.storage.list_messages(first_id, "thread-shared")]
        assert second_texts == ["Tin riêng của tài khoản hai"]
        assert first_texts == ["Tin nhắn cũ"]
        assert controller.storage.archive_summary(second_id)["messages"] == 1
        assert controller.storage.archive_summary(first_id)["messages"] == 1
        controller.storage.rebuild_search_documents(first_id)
        controller.storage.rebuild_search_documents(second_id)
        assert len(controller.storage.search_documents(second_id, "riêng")) == 1
        assert controller.storage.search_documents(first_id, "riêng") == []

        assert controller.switch_account(first_id, auto_connect=False) is True
        assert controller.window.stack.indexOf(controller.chat_view) == 1
        assert controller.storage.list_messages(first_id, "thread-shared")[0]["text"] == "Tin nhắn cũ"
    finally:
        controller.supervisor = None
        controller.close()


def test_disconnect_zalo_drops_stale_stopping_and_allows_remote_reconnect(qtbot, tmp_path, monkeypatch):
    controller = Controller(AppPaths(tmp_path))
    qtbot.addWidget(controller.window)

    class StoppingSupervisor:
        def __init__(self, ctrl):
            self._ctrl = ctrl
            self._intentional_stop = False
            self._connected = True

        def is_connected(self):
            return self._connected and not self._intentional_stop

        def stop(self):
            self._intentional_stop = True
            self._connected = False
            self._ctrl._on_status("stopped", "Đã ngắt kết nối.")

    try:
        sup = StoppingSupervisor(controller)
        controller.supervisor = sup
        controller._on_status("listening", "Đang lưu tin nhắn mới")
        assert controller.remote._capture_state["state"] == "listening"

        controller.disconnect_zalo()
        assert controller.remote._capture_state["state"] == "stopped"
        assert controller.window.status_pill.text() == "OFF"

        # A stale queued "stopping" or "reconnecting" status must not overwrite "stopped"
        controller._on_status("stopping", "Stopping the Zalo listener.")
        controller._on_status("reconnecting", "Mất kết nối")
        assert controller.remote._capture_state["state"] == "stopped"
        assert controller.window.status_label.text() == "Đã ngắt kết nối"

        # Remote mobile "connect" command works immediately after disconnect
        connect_calls = []
        monkeypatch.setattr(controller, "connect_zalo", lambda: connect_calls.append(True))
        controller._on_remote_command("connect")
        assert connect_calls == [True]
    finally:
        controller.supervisor = None
        controller.close()
