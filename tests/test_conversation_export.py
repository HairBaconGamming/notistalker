from __future__ import annotations

import csv
import json
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from notistalker.app import Controller
from notistalker.conversation_export import (
    ConversationExportError,
    build_conversation_export,
    default_export_filename,
    export_conversation,
)
from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage
from notistalker.ui.chat_view import ChatView


def _message_event(
    seq: int,
    *,
    account_id: str = "account-1",
    thread_id: str = "thread-export",
    thread_name: str = "Nhóm dự án",
    text: str | None = None,
    media: list[dict] | None = None,
) -> dict:
    normalized = {
        "messageId": f"message-{account_id}-{thread_id}-{seq}",
        "threadId": thread_id,
        "threadKind": "group",
        "threadName": thread_name,
        "threadMemberCount": 120,
        "senderId": "sender-admin" if seq % 2 else "sender-member",
        "senderName": "Nguyễn Văn A" if seq % 2 else "Trần Thị B",
        "serverTsMs": None if seq % 17 == 0 else 1_700_000_000_000 + seq * 1000,
        "kind": "file" if media else "text",
        "text": text if text is not None else f"Tin nhắn {seq}",
        "media": media or [],
    }
    if seq == 1:
        normalized["quote"] = {"text": "Tin nhắn được trả lời", "senderName": "Người gửi"}
        normalized["mentions"] = [{"uid": "sender-member", "pos": 0, "len": 5, "type": 0}]
    if seq == 2:
        normalized["isSelf"] = True
        normalized["deliveryStatus"] = "read"
    return {
        "eventId": f"event-{account_id}-{thread_id}-{seq}",
        "connectionId": "connection-export",
        "seq": seq,
        "receivedAtMs": 1_700_000_000_000 + seq * 1000,
        "eventType": "message",
        "accountId": account_id,
        "normalized": normalized,
        "raw": {},
    }


def test_full_archive_export_formats_and_scope(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.ensure_account("account-2")
    count = 503
    try:
        events = [_message_event(index) for index in range(count)]
        events[1]["normalized"]["media"] = [
            {
                "kind": "file",
                "scope": "message",
                "ordinal": 0,
                "candidates": ["https://example.invalid/archive.txt"],
                "originalName": 'tệp, "đặc biệt".txt',
                "declaredMime": "text/plain",
                "declaredSize": 42,
            }
        ]
        for start in range(0, len(events), 32):
            storage.apply_events_batch(events[start : start + 32])
        storage.apply_event(_message_event(1000, thread_id="thread-other"))
        storage.apply_event(_message_event(2000, account_id="account-2"))
        storage.apply_event(
            {
                "eventId": "event-recall-export",
                "connectionId": "connection-export",
                "seq": 3000,
                "receivedAtMs": 1_700_000_100_000,
                "eventType": "undo",
                "accountId": "account-1",
                "normalized": {
                    "messageId": events[0]["normalized"]["messageId"],
                    "occurredAtMs": 1_700_000_100_000,
                },
                "raw": {},
            }
        )
        storage.apply_event(
            {
                "eventId": "event-reaction-export",
                "connectionId": "connection-export",
                "seq": 3001,
                "receivedAtMs": 1_700_000_101_000,
                "eventType": "reaction",
                "accountId": "account-1",
                "normalized": {
                    "messageId": events[1]["normalized"]["messageId"],
                    "senderId": "sender-member",
                    "icon": "❤️",
                    "occurredAtMs": 1_700_000_101_000,
                },
                "raw": {},
            }
        )

        data = build_conversation_export(storage, "account-1", "thread-export")
        assert data["schemaVersion"] == 1
        assert data["messageCount"] == count
        assert data["conversation"]["messageCount"] == count
        assert data["conversation"]["memberCount"] == 120
        assert [item["messageId"] for item in data["messages"]] == [
            event["normalized"]["messageId"] for event in events
        ]
        assert data["messages"][0]["isRecalled"] is True
        assert data["messages"][0]["recalledAt"]
        assert data["messages"][1]["quote"]["text"] == "Tin nhắn được trả lời"
        assert data["messages"][1]["mentions"][0]["uid"] == "sender-member"
        assert data["messages"][1]["reactions"] == [{"icon": "❤️", "count": 1}]
        assert data["messages"][1]["media"][0]["originalName"] == 'tệp, "đặc biệt".txt'
        assert data["messages"][1]["media"][0]["state"] == "pending"
        assert data["messages"][2]["isSelf"] is True

        json_path = export_conversation(storage, "account-1", "thread-export", tmp_path / "archive.json", "json")
        assert json.loads(json_path.read_text(encoding="utf-8"))["messageCount"] == count

        txt_path = export_conversation(storage, "account-1", "thread-export", tmp_path / "archive.txt", "txt")
        txt = txt_path.read_text(encoding="utf-8")
        assert "NOTISTALKER — XUẤT HỘI THOẠI" in txt
        assert "Tin nhắn 0" in txt
        assert "Trả lời: Tin nhắn được trả lời" in txt
        assert 'Tệp: tệp, "đặc biệt".txt (pending)' in txt
        assert "Đã thu hồi:" in txt
        assert "thread-other" not in txt

        csv_path = export_conversation(storage, "account-1", "thread-export", tmp_path / "archive.csv", "csv")
        assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")
        with csv_path.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == count
        assert rows[0]["text"] == "Tin nhắn 0"
        assert rows[1]["sender_name"] == "Nguyễn Văn A"
        assert rows[1]["quote"] == "Tin nhắn được trả lời"
        assert rows[1]["media"] == 'tệp, "đặc biệt".txt'
        assert rows[2]["is_self"] == "true"
    finally:
        storage.close()


def test_export_validation_and_atomic_failure_preserve_destination(tmp_path, monkeypatch):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        storage.apply_event(_message_event(1))
        with pytest.raises(ConversationExportError) as missing:
            export_conversation(storage, "account-1", "missing", tmp_path / "missing.json", "json")
        assert missing.value.code == "not_found"

        with pytest.raises(ConversationExportError) as invalid_format:
            export_conversation(storage, "account-1", "thread-export", tmp_path / "archive.xml", "xml")
        assert invalid_format.value.code == "invalid_format"

        with pytest.raises(ConversationExportError) as invalid_destination:
            export_conversation(storage, "account-1", "thread-export", tmp_path, "json")
        assert invalid_destination.value.code == "invalid_destination"

        destination = tmp_path / "archive.json"
        destination.write_text("original", encoding="utf-8")

        def fail_replace(_source, _destination):
            raise OSError("simulated replacement failure")

        monkeypatch.setattr("notistalker.conversation_export.os.replace", fail_replace)
        with pytest.raises(ConversationExportError) as failed:
            export_conversation(storage, "account-1", "thread-export", destination, "json")
        assert failed.value.code == "write_failed"
        assert destination.read_text(encoding="utf-8") == "original"
        assert not list(tmp_path.glob(".notistalker-export-*.part"))
    finally:
        storage.close()


def test_default_export_filename_is_windows_safe():
    assert default_export_filename(' Nhóm: Dự án/2026? ', "json") == "Nhóm_ Dự án_2026_.json"
    assert len(default_export_filename("x" * 200, "csv")) == 124
    assert default_export_filename("", "txt") == "Hội thoại.txt"
    for reserved in ("CON", "nul", "COM1", "LPT9", "COM²"):
        assert default_export_filename(reserved, "json") == f"_{reserved}.json"
    assert default_export_filename("Console", "json") == "Console.json"


def test_csv_neutralizes_formula_cells_after_whitespace_and_controls(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        event = _message_event(
            1,
            text=" =1+1",
            media=[
                {
                    "kind": "file",
                    "scope": "message",
                    "ordinal": 0,
                    "candidates": ["https://example.invalid/formula.txt"],
                    "originalName": "\n+formula.txt",
                    "declaredMime": "text/plain",
                }
            ],
        )
        event["normalized"]["senderId"] = "-sender"
        event["normalized"]["senderName"] = "\t@sender"
        event["normalized"]["quote"] = {"text": "\r-quote"}
        storage.apply_event(event)
        destination = export_conversation(storage, "account-1", "thread-export", tmp_path / "safe.csv", "csv")
        with destination.open(encoding="utf-8-sig", newline="") as handle:
            row = next(csv.DictReader(handle))
        assert row["sender_id"] == "'-sender"
        assert row["sender_name"] == "'\t@sender"
        assert row["text"] == "' =1+1"
        assert row["media"] == "'\n+formula.txt"
        assert row["quote"] == "'\r-quote"
    finally:
        storage.close()


def test_chat_view_export_button_and_context_action(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_message_event(1, thread_id="thread-first"))
    storage.apply_event(_message_event(2, thread_id="thread-second", thread_name="Hội thoại hai"))
    view = ChatView(paths, storage, "account-1")
    qtbot.addWidget(view)
    view.resize(940, 640)
    view.show()
    try:
        qtbot.waitUntil(lambda: view.conversation_list.count() == 2, timeout=3000)
        first = next(
            view.conversation_list.item(row)
            for row in range(view.conversation_list.count())
            if view.conversation_list.item(row).data(Qt.UserRole)["thread_id"] == "thread-first"
        )
        second = next(
            view.conversation_list.item(row)
            for row in range(view.conversation_list.count())
            if view.conversation_list.item(row).data(Qt.UserRole)["thread_id"] == "thread-second"
        )
        view.conversation_list.setCurrentItem(first)
        assert view.export_btn.isEnabled()
        emitted = []
        view.exportConversationRequested.connect(emitted.append)
        view.export_btn.click()
        assert emitted == ["thread-first"]

        def trigger_export(menu, _position):
            action = next(action for action in menu.actions() if action.text() == "Xuất hội thoại…")
            action.trigger()
            return action

        view._exec_conversation_menu = trigger_export
        view._show_conversation_context_menu(view.conversation_list.visualItemRect(second).center())
        assert emitted[-1] == "thread-second"

        view.stack.setSizes([260, 680])
        view.set_theme("dark")
        dark_icon = view.export_btn.icon().cacheKey()
        view.set_theme("light")
        assert view.export_btn.isVisible()
        assert view.export_btn.icon().cacheKey() != dark_icon
    finally:
        view._auto_read_timer.stop()
        view.close()
        storage.close()


def test_controller_prevents_duplicate_background_export(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    started = []
    dialogs = []
    try:
        event = _message_event(1)
        event["accountId"] = controller.account_id
        controller.storage.apply_event(event)
        monkeypatch.setattr(controller._export_pool, "start", started.append)

        def choose_destination(*_args, **_kwargs):
            dialogs.append(True)
            return str(tmp_path / "archive.json"), "JSON (*.json)"

        monkeypatch.setattr("notistalker.app.QFileDialog.getSaveFileName", choose_destination)
        controller.export_conversation("thread-export")
        controller.export_conversation("thread-export")
        assert len(dialogs) == 1
        assert len(started) == 1
        assert "thread-export" in controller._exporting_conversations
    finally:
        controller._exporting_conversations.clear()
        controller.close()


def test_controller_close_waits_for_in_flight_export(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    entered = threading.Event()
    release = threading.Event()
    finished = []
    destination = tmp_path / "archive.json"
    try:
        event = _message_event(1)
        event["accountId"] = controller.account_id
        controller.storage.apply_event(event)

        def gated_export(storage, account_id, thread_id, selected, _export_format):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("export gate timed out")
            if storage.get_conversation(account_id, thread_id) is None:
                raise RuntimeError("storage closed before export completed")
            return selected

        monkeypatch.setattr("notistalker.app.export_conversation", gated_export)
        monkeypatch.setattr(
            "notistalker.app.QFileDialog.getSaveFileName",
            lambda *_args, **_kwargs: (str(destination), "JSON (*.json)"),
        )
        controller.conversationExportFinished.connect(lambda *args: finished.append(args))
        controller.export_conversation("thread-export")
        assert entered.wait(2)

        release_timer = threading.Timer(0.1, release.set)
        release_timer.start()
        controller.close()
        release_timer.join()
        qtbot.waitUntil(lambda: bool(finished), timeout=1000)
        assert finished == [("thread-export", "", str(destination))]
    finally:
        release.set()
        controller.close()


def test_controller_starts_background_export_and_appends_selected_format(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    try:
        event = _message_event(1, text="Nội dung xuất nền")
        event["accountId"] = controller.account_id
        controller.storage.apply_event(event)
        selected = tmp_path / "hop-thoai"
        monkeypatch.setattr(
            "notistalker.app.QFileDialog.getSaveFileName",
            lambda *_args, **_kwargs: (str(selected), "Text (*.txt)"),
        )
        with qtbot.waitSignal(controller.conversationExportFinished, timeout=3000) as signal:
            controller.export_conversation("thread-export")
        destination = selected.with_suffix(".txt")
        assert signal.args == ["thread-export", "", str(destination)]
        assert "Nội dung xuất nền" in destination.read_text(encoding="utf-8")
        assert "thread-export" not in controller._exporting_conversations
    finally:
        controller.close()
