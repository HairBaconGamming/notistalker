from __future__ import annotations

import threading

from PySide6.QtWidgets import QLabel

from notistalker.archive import ArchiveService
from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage
from notistalker.ui.chat_view import ChatView
from notistalker.ui.style import APP_STYLE


def _event():
    return {
        "eventId": "event-1",
        "connectionId": "connection-1",
        "seq": 1,
        "eventType": "message",
        "accountId": "account-1",
        "normalized": {
            "messageId": "msg-1",
            "threadId": "thread-1",
            "threadKind": "group",
            "threadName": "Nhóm thử",
            "senderId": "sender-1",
            "senderName": "Người gửi",
            "kind": "text",
            "text": "Xin chào Notistalker",
            "media": [],
        },
        "raw": {},
    }


def test_archive_ack_only_after_commit(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    acked = threading.Event()
    media_ids = []
    committed = []

    def ack(event_id):
        assert storage.list_messages("account-1", "thread-1")[0]["text"] == "Xin chào Notistalker"
        committed.append(event_id)
        acked.set()

    service = ArchiveService(storage, media_ids.append, lambda result: committed.append(result), ack, lambda code: None)
    service.start()
    try:
        service.submit(_event())
        assert acked.wait(3)
        assert committed
    finally:
        service.stop()
        storage.close()


def test_archive_reports_every_batch_result_and_persists_self_events(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    incoming = _event()
    self_message = {
        "eventId": "event-2",
        "connectionId": "connection-1",
        "seq": 2,
        "eventType": "message",
        "accountId": "account-1",
        "origin": "outbound",
        "normalized": {
            "messageId": "self-1",
            "cliMsgId": "cli-self-1",
            "clientRequestId": "request-1",
            "deliveryStatus": "sending",
            "threadId": "thread-1",
            "threadKind": "group",
            "senderId": "self-uid",
            "senderName": "Tôi",
            "isSelf": True,
            "kind": "text",
            "text": "Tin tự gửi",
            "media": [],
        },
        "raw": {},
    }
    reaction = {
        "eventId": "event-3",
        "connectionId": "connection-1",
        "seq": 3,
        "eventType": "reaction",
        "accountId": "account-1",
        "normalized": {
            "messageId": "self-1",
            "senderId": "self-uid",
            "isSelf": True,
            "icon": "❤️",
        },
        "raw": {},
    }
    undo = {
        "eventId": "event-4",
        "connectionId": "connection-1",
        "seq": 4,
        "eventType": "undo",
        "accountId": "account-1",
        "normalized": {"cliMsgId": "cli-self-1", "isSelf": True},
        "raw": {},
    }
    committed = []
    acked = []
    errors = []
    finished = threading.Event()

    def ack(event_id):
        acked.append(event_id)
        if len(acked) == 4:
            finished.set()

    service = ArchiveService(storage, lambda _ids: None, committed.append, ack, errors.append)
    for event in (incoming, self_message, reaction, undo):
        service.submit(event)
    service.start()
    try:
        assert finished.wait(3)
        assert errors == []
        assert acked == ["event-1", "event-2", "event-3", "event-4"]
        assert [result["eventType"] for result in committed] == ["message", "message", "reaction", "undo"]
        assert [result["messageId"] for result in committed] == ["msg-1", "self-1", "self-1", "self-1"]
        assert storage.get_message("account-1", "self-1")["is_recalled"] == 1
        assert storage.get_message("account-1", "self-1")["reactions"] == [{"icon": "❤️", "count": 1}]
        assert storage.unread_count("account-1") == 1
    finally:
        service.stop()
        storage.close()


def test_chat_view_renders_committed_message(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_event())
    storage.apply_event({
        "eventId": "event-recall",
        "connectionId": "connection-1",
        "seq": 2,
        "eventType": "undo",
        "accountId": "account-1",
        "normalized": {"messageId": "msg-1", "occurredAtMs": 1_700_000_001_000},
        "raw": {"msgId": "msg-1"},
    })
    view = ChatView(paths, storage, "account-1")
    view.setStyleSheet(APP_STYLE)
    qtbot.addWidget(view)
    view.show()
    assert view.conversation_list.count() == 1
    assert view.current_thread == "thread-1"
    assert view.stack.count() == 2
    assert view.content_stack.currentWidget() is view.scroll
    qtbot.waitUntil(lambda: any(label.text() == "Xin chào Notistalker" for label in view.findChildren(QLabel)), timeout=3000)
    labels = [label.text() for label in view.findChildren(QLabel)]
    assert any(text == "Xin chào Notistalker" for text in labels)
    assert any("Nội dung gốc vẫn được giữ" in text for text in labels)
    view.close()
    storage.close()
