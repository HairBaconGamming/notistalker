from __future__ import annotations

import base64
import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QMenu, QMessageBox, QPushButton, QWidget

from notistalker.stickers import ConvertedSticker
from notistalker.ui.animated_image import AnimatedImageLabel
from notistalker.ui.composer import (
    MAX_ATTACHMENTS,
    MAX_FILE_BYTES,
    MAX_TOTAL_BYTES,
    MIB,
    ChatComposer,
    StickerPicker,
)
from notistalker.ui.icons import render_icon_pixmap
from notistalker.ui.sticker_creator import StickerCreator
from notistalker.ui.style import build_stylesheet, get_palette


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@pytest.fixture
def composer(qtbot, monkeypatch):
    widget = ChatComposer(profile_provider=lambda: [{"uid": "u-1", "name": "Alice Nguyễn", "type": 2}])
    widget.setStyleSheet(build_stylesheet("light"))
    qtbot.addWidget(widget)
    widget.set_conversation({"thread_id": "thread-1", "kind": "group", "name": "Nhóm thử"})
    warnings = []
    monkeypatch.setattr(widget, "_warn", lambda title, message: warnings.append((title, message)))
    widget.test_warnings = warnings
    return widget


def set_text(composer: ChatComposer, text: str) -> None:
    composer.text_edit.setPlainText(text)
    cursor = composer.text_edit.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)
    composer.text_edit.setTextCursor(cursor)


def last_payload(spy: QSignalSpy) -> dict:
    return spy.at(spy.count() - 1)[0]


def make_file(path: Path, size: int = 1) -> Path:
    with path.open("wb") as handle:
        handle.truncate(size)
    return path


class FakeStickerService:
    def __init__(self, tmp_path: Path):
        self.temp_dir = tmp_path
        self.items: list[dict] = []
        self.commit_calls: list[object] = []
        self.delete_calls: list[str] = []

    def list_items(self):
        return list(self.items)

    def path_for(self, item):
        return Path(item["path"])

    def commit(self, converted):
        self.commit_calls.append(converted)
        item = {
            "stickerId": "saved-1",
            "sticker_id": "saved-1",
            "path": str(converted.path),
            "relative_path": "stickers/blobs/saved",
            "sha256": converted.sha256,
            "mime": converted.mime,
            "original_name": converted.original_name,
            "width": converted.width,
            "height": converted.height,
            "size_bytes": converted.size_bytes,
            "is_animated": converted.is_animated,
            "available": True,
        }
        self.items.insert(0, item)
        return item

    def attachment_for(self, item):
        return {
            "path": item["path"],
            "kind": "image",
            "originalName": item["original_name"],
            "declaredMime": item["mime"],
            "declaredSize": item["size_bytes"],
            "sha256": item["sha256"],
            "customStickerId": item["sticker_id"],
        }

    def delete(self, sticker_id):
        self.delete_calls.append(sticker_id)
        self.items = [item for item in self.items if item["sticker_id"] != sticker_id]
        return True

    def convert(self, *_args, **_kwargs):
        raise AssertionError("Conversion is not used in this test")


def test_submit_payload_shape_and_attachment_chip_removal(composer, tmp_path, qtbot):
    image = make_file(tmp_path / "photo.png")
    document = make_file(tmp_path / "report.pdf", 123)
    set_text(composer, "Xin chào")
    composer._add_attachments([str(image)], "image")
    composer._add_attachments([str(document)], "file")
    QApplication.processEvents()
    composer.set_quote(
        {
            "message_id": "message-1",
            "cli_msg_id": "client-1",
            "sender_id": "sender-1",
            "sender_name": "Người gửi",
            "text": "Nội dung trích dẫn",
            "kind": "text",
            "ignored": "metadata",
        }
    )
    qtbot.waitUntil(
        lambda: len(composer.attachment_host.findChildren(QWidget, "ComposerAttachment")) == 2,
        timeout=1000,
    )
    chips = composer.attachment_host.findChildren(QWidget, "ComposerAttachment")
    assert len(chips) == 2
    assert not composer.attachment_scroll.isHidden()
    assert composer.send_button.isEnabled()

    spy = QSignalSpy(composer.submitRequested)
    composer.send_button.click()
    assert spy.count() == 1
    payload = last_payload(spy)
    assert set(payload) == {"text", "mentions", "quote", "attachments", "sticker"}
    assert payload["text"] == "Xin chào"
    assert payload["mentions"] == []
    assert payload["sticker"] is None
    assert payload["quote"] == {
        "messageId": "message-1",
        "cliMsgId": "client-1",
        "senderId": "sender-1",
        "senderName": "Người gửi",
        "text": "Nội dung trích dẫn",
        "kind": "text",
    }
    assert payload["attachments"] == [
        {
            "path": str(image),
            "kind": "image",
            "originalName": "photo.png",
            "declaredMime": "image/png",
            "declaredSize": 1,
        },
        {
            "path": str(document),
            "kind": "file",
            "originalName": "report.pdf",
            "declaredMime": "application/pdf",
            "declaredSize": 123,
        },
    ]
    assert composer.text_edit.toPlainText() == ""
    assert composer.quote_preview.isHidden()
    assert composer.attachment_scroll.isHidden()


def test_pending_attachment_remove_updates_send_state(composer, tmp_path):
    path = make_file(tmp_path / "notes.txt")
    composer._add_attachments([str(path)], "file")
    assert composer.send_button.isEnabled()
    remove = composer.attachment_host.findChild(QPushButton, "ComposerButton")
    assert remove is not None
    remove.click()
    assert composer._attachments == []
    assert composer.attachment_scroll.isHidden()
    assert not composer.send_button.isEnabled()


def test_enter_shift_enter_and_ctrl_enter(composer):
    spy = QSignalSpy(composer.submitRequested)
    composer.text_edit.setFocus()
    set_text(composer, "Dòng đầu")
    qtbot_key = Qt.Key.Key_Return
    from PySide6.QtTest import QTest

    QTest.keyClick(composer.text_edit, qtbot_key)
    assert spy.count() == 1
    assert last_payload(spy)["text"] == "Dòng đầu"

    set_text(composer, "Tiếp tục")
    QTest.keyClick(composer.text_edit, qtbot_key, Qt.KeyboardModifier.ShiftModifier)
    assert spy.count() == 1
    assert composer.text_edit.toPlainText() == "Tiếp tục\n"

    set_text(composer, "Gửi bằng Ctrl")
    QTest.keyClick(composer.text_edit, Qt.Key.Key_Enter, Qt.KeyboardModifier.ControlModifier)
    assert spy.count() == 2
    assert last_payload(spy)["text"] == "Gửi bằng Ctrl"


def test_attachment_file_dialog_filters_and_limits(composer, tmp_path, monkeypatch):
    small_files = [make_file(tmp_path / f"file-{index}.txt") for index in range(MAX_ATTACHMENTS)]
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        lambda *_args, **_kwargs: ([str(path) for path in small_files], ""),
    )
    composer.file_button.click()
    assert len(composer._attachments) == MAX_ATTACHMENTS

    extra = make_file(tmp_path / "extra.txt")
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_args, **_kwargs: ([str(extra)], ""))
    composer.file_button.click()
    assert len(composer._attachments) == MAX_ATTACHMENTS
    assert any("10 tệp" in message for _title, message in composer.test_warnings)

    composer._attachments = []
    composer._refresh_attachments()
    too_large = make_file(tmp_path / "large.txt", MAX_FILE_BYTES + 1)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_args, **_kwargs: ([str(too_large)], ""))
    composer.file_button.click()
    assert composer._attachments == []
    assert any("50 MB" in message for _title, message in composer.test_warnings)

    composer._attachments = []
    composer._refresh_attachments()
    total_files = [make_file(tmp_path / f"bulk-{index}.bin", 40 * MIB) for index in range(3)]
    composer._add_attachments([str(path) for path in total_files], "file")
    assert len(composer._attachments) == 2
    assert sum(item["declaredSize"] for item in composer._attachments) == 80 * MIB
    assert 80 * MIB <= MAX_TOTAL_BYTES < 120 * MIB
    assert any("100 MB" in message for _title, message in composer.test_warnings)

    unsupported = make_file(tmp_path / "program.exe")
    composer._add_attachments([str(unsupported)], "file")
    assert len(composer._attachments) == 2
    assert any("không được hỗ trợ" in message for _title, message in composer.test_warnings)


def test_quote_preview_and_remove_action(composer):
    composer.set_quote({"senderName": "Mai", "text": "Trích dẫn", "messageId": "m-1", "extra": True})
    assert not composer.quote_preview.isHidden()
    assert composer.quote_sender.text() == "Mai"
    assert composer.quote_body.text() == "Trích dẫn"
    assert composer.quote_preview.accessibleName() == "Xem trước trích dẫn"
    composer.quote_remove.click()
    assert composer.quote_preview.isHidden()
    assert composer._quote is None


def test_more_menu_actions_clear_draft(composer, monkeypatch):
    set_text(composer, "Bản nháp cần xoá")
    menus = []

    class ImmediateMenu(QMenu):
        def exec(self, *_args):
            menus.append(self)
            return self.actions()[0]

    monkeypatch.setattr("notistalker.ui.composer.QMenu", ImmediateMenu)
    composer.more_button.click()

    assert len(menus) == 1
    assert menus[0].accessibleName() == "Tùy chọn soạn tin nhắn"
    assert [action.text() for action in menus[0].actions()] == ["Xoá bản nháp", "Giới hạn đính kèm"]
    assert composer.text_edit.toPlainText() == ""


def test_mention_selection_unicode_offsets_and_edit_tracking(composer):
    set_text(composer, "🙂 Xin chào ")
    composer.mention_button.click()
    dialog = composer.mention_picker
    assert dialog.list_widget.count() == 1
    dialog.select_profile(dialog.profiles[0])
    text = "🙂 Xin chào @Alice Nguyễn"
    assert composer.text_edit.toPlainText() == text
    assert composer._mentions == [{"uid": "u-1", "pos": len("🙂 Xin chào "), "len": len("@Alice Nguyễn"), "type": 2}]

    cursor = composer.text_edit.textCursor()
    cursor.setPosition(0)
    cursor.insertText("Thêm ")
    composer.text_edit.setTextCursor(cursor)
    expected_position = len("Thêm 🙂 Xin chào ")
    assert composer._mentions[0]["pos"] == expected_position

    spy = QSignalSpy(composer.submitRequested)
    composer.send_button.click()
    payload = last_payload(spy)
    assert payload["mentions"] == [
        {"uid": "u-1", "pos": expected_position, "len": len("@Alice Nguyễn"), "type": 2}
    ]
    assert payload["text"][expected_position : expected_position + len("@Alice Nguyễn")] == "@Alice Nguyễn"


def test_draft_switching_and_group_mention_visibility(composer):
    set_text(composer, "Bản nháp nhóm")
    composer.set_conversation({"thread_id": "thread-2", "kind": "user"})
    assert composer.text_edit.toPlainText() == ""
    assert composer.text_edit.isEnabled()
    assert not composer.send_button.isEnabled()
    assert composer.mention_button.isHidden()
    assert not composer.mention_button.isEnabled()

    set_text(composer, "Bản nháp cá nhân")
    composer.set_conversation({"thread_id": "thread-1", "kind": "group"})
    assert composer.text_edit.toPlainText() == "Bản nháp nhóm"
    assert not composer.mention_button.isHidden()
    assert composer.mention_button.isEnabled()

    composer.set_conversation(None)
    assert composer.text_edit.toPlainText() == ""
    assert not composer.text_edit.isEnabled()
    assert not composer.send_button.isEnabled()
    assert not composer.image_button.isEnabled()
    composer.set_conversation({"thread_id": "thread-1", "kind": "group"})
    assert composer.text_edit.toPlainText() == "Bản nháp nhóm"


def test_sending_state_disables_submit_and_attachments(composer):
    set_text(composer, "Tin nhắn đang chờ")
    spy = QSignalSpy(composer.submitRequested)
    composer.set_sending(True)
    assert not composer.send_button.isEnabled()
    assert not composer.image_button.isEnabled()
    assert not composer.video_button.isEnabled()
    assert not composer.file_button.isEnabled()
    assert not composer.sticker_button.isEnabled()
    assert composer.text_edit.isEnabled()
    assert not composer.status_label.isHidden()
    assert "Đang chờ gửi" in composer.status_label.text()

    from PySide6.QtTest import QTest

    QTest.keyClick(composer.text_edit, Qt.Key.Key_Return)
    assert spy.count() == 0
    composer.set_sending(False)
    assert composer.send_button.isEnabled()
    assert composer.image_button.isEnabled()
    assert composer.status_label.isHidden()


def test_sticker_search_selection_and_confirmation(composer, monkeypatch):
    sticker = {"id": 7, "cateId": 3, "type": 1}
    composer.set_sticker_catalog([{**sticker, "name": "Mèo cười", "url": "https://example.invalid/sticker.webp"}])
    composer.sticker_button.click()
    dialog = composer.sticker_picker
    assert dialog.isVisible()
    assert dialog.grid_layout.count() == 1
    search_spy = QSignalSpy(composer.stickerSearchRequested)
    dialog.search_edit.setText("mèo")
    assert search_spy.at(search_spy.count() - 1)[0] == "mèo"
    assert dialog.grid_layout.count() == 1

    set_text(composer, "Nội dung sẽ bị thay thế")
    composer.set_quote({"messageId": "quoted", "senderName": "Mai", "text": "Trích dẫn", "kind": "text"})
    questions = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **_kwargs: questions.append(args) or QMessageBox.StandardButton.Yes,
    )
    spy = QSignalSpy(composer.submitRequested)
    dialog.select_sticker(sticker)
    assert len(questions) == 1
    assert spy.count() == 1
    payload = last_payload(spy)
    assert payload["sticker"] == sticker
    assert payload["text"] == ""
    assert payload["attachments"] == []
    assert payload["mentions"] == []
    assert payload["quote"] is None
    assert composer.text_edit.toPlainText() == ""
    assert dialog.isHidden()

    questions.clear()
    dialog.select_sticker(sticker)
    assert spy.count() == 2
    assert questions == []

    composer.set_quote({"messageId": "quoted-2", "senderName": "Mai", "text": "Chỉ trích dẫn", "kind": "text"})
    dialog.select_sticker(sticker)
    assert spy.count() == 3
    assert len(questions) == 1


def test_sticker_catalog_previews_local_url(composer, qtbot, tmp_path):
    image_path = tmp_path / "sticker.png"
    image_path.write_bytes(PNG)
    composer.set_sticker_catalog([{"id": "local", "cateId": 1, "type": "webp", "url": image_path.as_uri()}])
    composer.sticker_button.click()
    previews = composer.sticker_picker.grid_host.findChildren(QLabel, "StickerPreview")
    assert len(previews) == 1
    qtbot.waitUntil(lambda: not previews[0].pixmap().isNull(), timeout=3000)


def test_sticker_creator_runs_worker_and_emits_ready_result(qtbot, tmp_path, monkeypatch):
    from PIL import Image

    source = tmp_path / "source.png"
    Image.new("RGB", (20, 20), "blue").save(source, format="PNG")
    output_dir = tmp_path / "out"

    def convert(_source, destination, _cancel, _progress):
        destination.mkdir(parents=True, exist_ok=True)
        output = destination / "sticker.webp"
        Image.new("RGB", (512, 512), "white").save(output, format="WEBP", lossless=True)
        return ConvertedSticker(
            path=output,
            mime="image/webp",
            original_name="source.png",
            width=512,
            height=512,
            size_bytes=output.stat().st_size,
            sha256="e" * 64,
            is_animated=False,
            frame_count=1,
            duration_ms=0,
            loop_count=0,
            source_format="PNG",
        )

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args, **_kwargs: (str(source), ""))
    creator = StickerCreator(convert, output_dir)
    qtbot.addWidget(creator)
    creator.show()
    creator.choose_button.click()
    qtbot.waitUntil(lambda: creator.commit_button.isEnabled(), timeout=5000)
    assert creator.preview.pixmap().isNull() is False
    spy = QSignalSpy(creator.stickerReady)
    creator.commit_button.click()
    assert spy.count() == 1
    assert spy.at(0)[0].mime == "image/webp"
    creator.close()


def test_custom_sticker_library_survives_remote_catalog_and_selects(qtbot, tmp_path):
    image = tmp_path / "custom.png"
    image.write_bytes(PNG)
    item = {
        "sticker_id": "custom-1",
        "path": str(image),
        "relative_path": "stickers/blobs/custom",
        "sha256": "b" * 64,
        "mime": "image/png",
        "original_name": "custom.png",
        "width": 1,
        "height": 1,
        "size_bytes": len(PNG),
        "is_animated": 0,
        "available": True,
    }
    service = FakeStickerService(tmp_path)
    service.items = [item]
    picker = StickerPicker(sticker_service=service)
    qtbot.addWidget(picker)
    picker.set_custom_items([item])
    picker.set_items([{"id": 7, "cateId": 3, "type": 1, "name": "Zalo"}])
    assert picker._custom_items == [item]
    picker.show()
    picker.custom_tab.click()
    assert picker.grid_layout.count() == 1
    tile = next(button for button in picker.grid_host.findChildren(QPushButton) if button.property("customSticker"))
    spy = QSignalSpy(picker.customStickerSelected)
    tile.click()
    assert spy.count() == 1
    assert spy.at(0)[0] == item
    picker.close()


def test_saved_custom_sticker_sends_as_image_attachment(qtbot, tmp_path):
    image = tmp_path / "custom.png"
    image.write_bytes(PNG)
    item = {
        "sticker_id": "custom-1",
        "path": str(image),
        "sha256": "b" * 64,
        "mime": "image/png",
        "original_name": "custom.png",
        "size_bytes": len(PNG),
    }
    service = FakeStickerService(tmp_path)
    widget = ChatComposer(sticker_service=service)
    widget.set_conversation({"thread_id": "thread-1", "kind": "group", "name": "Nhóm"})
    qtbot.addWidget(widget)
    spy = QSignalSpy(widget.submitRequested)
    widget._send_custom_sticker(item)
    assert spy.count() == 1
    payload = last_payload(spy)
    assert payload["sticker"] is None
    assert payload["attachments"] == [service.attachment_for(item)]
    assert service.commit_calls == []


def test_zalo_sourced_sticker_sends_as_native_sticker(qtbot, tmp_path):
    image = tmp_path / "zalo.webp"
    image.write_bytes(PNG)
    item = {
        "sticker_id": "zalo-1",
        "path": str(image),
        "sha256": "d" * 64,
        "mime": "image/webp",
        "original_name": "zalo.webp",
        "size_bytes": len(PNG),
        "source": "zalo",
        "zalo_id": "12",
        "zalo_cate_id": 34,
        "zalo_type": "1",
    }
    service = FakeStickerService(tmp_path)
    widget = ChatComposer(sticker_service=service)
    widget.set_conversation({"thread_id": "thread-1", "kind": "group", "name": "Nhóm"})
    qtbot.addWidget(widget)
    spy = QSignalSpy(widget.submitRequested)
    widget._send_custom_sticker(item)
    assert spy.count() == 1
    payload = last_payload(spy)
    assert payload["sticker"] == {"id": 12, "cateId": 34, "type": 1}
    assert payload["attachments"] == []
    assert service.commit_calls == []


def test_created_custom_sticker_commits_before_send(qtbot, tmp_path):
    image = tmp_path / "created.webp"
    image.write_bytes(PNG)
    converted = SimpleNamespace(
        path=image,
        mime="image/webp",
        original_name="created.webp",
        width=512,
        height=512,
        size_bytes=len(PNG),
        sha256="c" * 64,
        is_animated=False,
        frame_count=1,
        duration_ms=0,
        loop_count=None,
        source_format="PNG",
    )
    service = FakeStickerService(tmp_path)
    widget = ChatComposer(sticker_service=service)
    widget.set_conversation({"thread_id": "thread-1", "kind": "group", "name": "Nhóm"})
    qtbot.addWidget(widget)
    spy = QSignalSpy(widget.submitRequested)
    widget._send_custom_sticker(converted)
    assert service.commit_calls == [converted]
    assert spy.count() == 1
    attachment = last_payload(spy)["attachments"][0]
    assert attachment["customStickerId"] == "saved-1"
    assert attachment["declaredMime"] == "image/webp"


def test_sticker_catalog_previews_animated_gif(qtbot, tmp_path):
    from PIL import Image
    from PySide6.QtGui import QMovie

    first = Image.new("RGB", (32, 24), "red")
    second = Image.new("RGB", (32, 24), "blue")
    gif = tmp_path / "animated.gif"
    first.save(gif, format="GIF", save_all=True, append_images=[second], duration=100, loop=0)
    picker = StickerPicker()
    qtbot.addWidget(picker)
    picker.set_items([{"id": 7, "cateId": 3, "type": 1, "name": "GIF", "url": gif.as_uri()}])
    picker.show()
    previews = picker.grid_host.findChildren(AnimatedImageLabel, "StickerPreview")
    assert len(previews) == 1
    qtbot.waitUntil(lambda: previews[0].is_animated, timeout=3000)
    qtbot.waitUntil(
        lambda: previews[0].movie is not None and previews[0].movie.state() == QMovie.MovieState.Running,
        timeout=3000,
    )
    picker.close()


def test_remote_reply_streaming_aborts_at_limit_without_buffering_full_payload():
    class FakeReadyReply:
        def __init__(self, payload):
            self.payload = bytearray(payload)
            self.aborted = False
            self.read_sizes = []

        def read(self, size):
            self.read_sizes.append(size)
            chunk = bytes(self.payload[:size])
            del self.payload[:size]
            return chunk

        def abort(self):
            self.aborted = True

    picker = StickerPicker()
    reply = FakeReadyReply(b"x" * 100_000)
    picker._reply_limits[reply] = 32
    picker._reply_buffers[reply] = bytearray()
    picker._on_ready_read(reply)
    assert reply.aborted is True
    assert reply.read_sizes == [33]
    assert len(picker._reply_buffers[reply]) == 33
    assert picker._reply_errors[reply] == "too_large"
    data, error = picker._take_reply_data(reply)
    assert len(data) == 33 and error == "too_large"
    assert reply not in picker._reply_limits

    class FakeMetadataReply:
        def __init__(self, length):
            self.length = length
            self.aborted = False

        def header(self, _name):
            return self.length

        def abort(self):
            self.aborted = True

    metadata_reply = FakeMetadataReply(100)
    picker._reply_limits[metadata_reply] = 32
    picker._on_reply_metadata(metadata_reply)
    assert metadata_reply.aborted is True
    assert picker._reply_errors[metadata_reply] == "too_large"
    picker.close()


def test_sticker_discovery_categories_keywords_and_gif_search_signals(qtbot):
    picker = StickerPicker()
    qtbot.addWidget(picker)
    category_spy = QSignalSpy(picker.categoryRequested)
    search_spy = QSignalSpy(picker.searchRequested)
    discovery_spy = QSignalSpy(picker.discoveryRequested)
    picker.set_discovery({
        "keywords": ["mèo cười"],
        "stickerCategories": [{"id": "3", "name": "Động vật"}],
        "gifCategories": [{"id": "1", "name": "Reactions", "keywords": ["wow"]}],
        "items": [{"source": "giphy", "id": "gif-1", "name": "Vui", "url": "https://example.invalid/original.gif"}],
        "errors": [],
    })
    choices = picker.choice_host.findChildren(QPushButton, "StickerChoice")
    assert [button.text() for button in choices] == ["Động vật", "#mèo cười"]
    choices[0].click()
    assert category_spy.at(0)[0] == "3"
    keyword_button = next(button for button in picker.choice_host.findChildren(QPushButton, "StickerChoice") if button.text() == "#mèo cười")
    keyword_button.click()
    assert search_spy.at(0)[0] == "mèo cười"
    picker.gif_tab.click()
    assert picker.grid_layout.count() == 1
    assert any(button.text() == "Reactions" for button in picker.choice_host.findChildren(QPushButton, "StickerChoice"))
    picker.search_edit.setText("wow")
    qtbot.waitUntil(lambda: discovery_spy.count() == 1, timeout=2000)
    assert discovery_spy.at(0)[0] == "wow"
    picker.close()


def test_gif_discovery_ignores_snapshot_for_previous_query(qtbot):
    picker = StickerPicker()
    qtbot.addWidget(picker)
    picker.set_discovery({
        "keyword": "", "keywords": [], "stickerCategories": [], "gifCategories": [],
        "items": [{"source": "giphy", "id": "trending", "url": "https://example.invalid/trending.gif"}],
        "errors": [],
    })
    picker.gif_tab.click()
    picker.search_edit.setText("mới")
    picker.set_discovery({
        "keyword": "cũ", "keywords": [], "stickerCategories": [], "gifCategories": [],
        "items": [{"source": "giphy", "id": "stale", "url": "https://example.invalid/stale.gif"}],
        "errors": [],
    })
    assert picker.grid_layout.count() == 0
    assert picker._gif_items == []
    picker.set_discovery({
        "keyword": "mới", "keywords": [], "stickerCategories": [], "gifCategories": [],
        "items": [{"source": "giphy", "id": "fresh", "url": "https://example.invalid/fresh.gif"}],
        "errors": [],
    })
    assert picker.grid_layout.count() == 1
    picker.close()


def test_gif_tile_downloads_validates_and_saves_before_emitting_selection(qtbot, tmp_path):
    from PIL import Image

    buffer = io.BytesIO()
    first = Image.new("RGB", (20, 12), "red")
    second = Image.new("RGB", (20, 12), "blue")
    first.save(buffer, format="GIF", save_all=True, append_images=[second], duration=90, loop=0)
    payload = buffer.getvalue()
    service = FakeStickerService(tmp_path)
    calls = []

    def save_remote(data, name):
        calls.append((data, name))
        item = {
            "sticker_id": "remote-1",
            "path": str(tmp_path / "remote.gif"),
            "mime": "image/gif",
            "original_name": name,
            "size_bytes": len(data),
            "sha256": "a" * 64,
        }
        service.items.insert(0, item)
        return item

    service.save_remote_gif = save_remote
    picker = StickerPicker(sticker_service=service)
    qtbot.addWidget(picker)
    url = "https://example.invalid/original.gif"
    picker.set_discovery({
        "keywords": [],
        "stickerCategories": [],
        "gifCategories": [],
        "items": [{"source": "giphy", "id": "gif-1", "name": "Vui", "url": url, "previewUrl": "https://example.invalid/preview.gif"}],
        "errors": [],
    })
    picker.show()
    picker.gif_tab.click()
    tile = next(button for button in picker.grid_host.findChildren(QPushButton) if button.property("gif"))
    picker._remote_gif_data[url] = payload
    spy = QSignalSpy(picker.customStickerSelected)
    tile.click()
    qtbot.waitUntil(lambda: spy.count() == 1, timeout=5000)
    assert calls == [(payload, "giphy-gif-1.gif")]
    assert spy.at(0)[0]["sticker_id"] == "remote-1"
    assert service.items[0]["sticker_id"] == "remote-1"
    picker.close()


def test_restore_payload_restores_text_quote_and_attachments(composer):
    attachment = {
        "path": str(Path("missing") / "archive.zip"),
        "kind": "file",
        "originalName": "archive.zip",
        "declaredMime": "application/zip",
        "declaredSize": 4096,
        "sha256": "a" * 64,
        "customStickerId": "sticker-1",
    }
    composer.restore_payload(
        {
            "text": "Khôi phục sau lỗi",
            "mentions": [{"uid": "ignored", "pos": 0, "len": 1, "type": 0}],
            "quote": {"messageId": "m-9", "senderName": "Trước đó", "text": "Trích dẫn", "kind": "text"},
            "attachments": [attachment],
            "sticker": {"id": "ignored"},
            "extra": True,
        }
    )
    assert composer.text_edit.toPlainText() == "Khôi phục sau lỗi"
    assert composer._attachments == [attachment]
    assert not composer.quote_preview.isHidden()
    spy = QSignalSpy(composer.submitRequested)
    composer.send_button.click()
    payload = last_payload(spy)
    assert payload["text"] == "Khôi phục sau lỗi"
    assert payload["attachments"] == [attachment]
    assert payload["quote"] == {
        "messageId": "m-9",
        "cliMsgId": "",
        "senderId": "",
        "senderName": "Trước đó",
        "text": "Trích dẫn",
        "kind": "text",
    }
    assert payload["mentions"] == []
    assert payload["sticker"] is None


def test_emoji_inserts_at_cursor(composer):
    set_text(composer, "ac")
    cursor = composer.text_edit.textCursor()
    cursor.setPosition(1)
    composer.text_edit.setTextCursor(cursor)
    composer.emoji_button.click()
    first_button = composer.emoji_picker.findChild(QPushButton, "ComposerEmoji")
    assert first_button is not None
    first_button.click()
    assert composer.text_edit.toPlainText() == f"a{first_button.text()}c"
    assert composer.emoji_picker.isHidden()


def test_theme_object_names_accessibility_and_no_inline_styles(composer, tmp_path, qtbot):
    assert composer.objectName() == "ChatComposer"
    assert composer.toolbar.objectName() == "ComposerToolbar"
    assert composer.send_button.objectName() == "ComposerSend"
    assert composer.status_label.objectName() == "ComposerStatus"
    assert composer.sticker_picker.objectName() == "StickerPicker"
    assert composer.text_edit.placeholderText() == "Nhập @, tin nhắn tới ..."
    assert composer.text_edit.accessibleName()
    assert composer.send_button.toolTip()
    assert composer.image_button.toolTip()

    light_key = composer.image_button.icon().cacheKey()
    composer.set_theme("dark")
    assert composer.image_button.icon().cacheKey() != light_key
    assert composer.palette().color(QPalette.ColorRole.Window).name() == get_palette("dark")["bg_surface"].lower()
    composer.set_sticker_catalog([{"id": "s-1", "cateId": 1, "type": "webp"}])
    path = make_file(tmp_path / "theme.txt")
    composer._add_attachments([str(path)], "file")
    remove = composer._attachment_remove_buttons[0]
    remove.click()
    QApplication.processEvents()
    composer.set_theme("light")
    assert all(not child.styleSheet() for child in composer.findChildren(QWidget))

    stylesheet = build_stylesheet("dark")
    for object_name in (
        "ChatComposer", "ComposerToolbar", "ComposerButton", "ComposerQuote", "ComposerAttachment",
        "ComposerSend", "ComposerStatus", "StickerPicker",
    ):
        assert f"#{object_name}" in stylesheet
    assert "gradient" not in stylesheet.lower()
    for icon_name in ("smile", "mention", "sticker", "more", "send", "close"):
        image = render_icon_pixmap(icon_name, "#0068FF", size=24).toImage()
        assert any(image.pixelColor(x, y).alpha() > 0 for y in range(image.height()) for x in range(image.width()))
