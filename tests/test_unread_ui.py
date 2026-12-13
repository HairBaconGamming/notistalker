from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QLabel, QMenu

from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage
from notistalker.ui.chat_view import INITIAL_PAGE_SIZE, ChatView
from notistalker.ui.main_window import MainWindow


def _message_event():
    return {
        "eventId": "event-unread",
        "connectionId": "connection-unread",
        "seq": 1,
        "eventType": "message",
        "accountId": "account-1",
        "normalized": {
            "messageId": "message-unread",
            "threadId": "thread-unread",
            "threadKind": "user",
            "senderId": "sender-1",
            "senderName": "Người gửi",
            "serverTsMs": 1_700_000_000_000,
            "kind": "text",
            "text": "Tin nhắn chưa đọc",
            "media": [],
        },
        "raw": {},
    }


def test_unread_badge_icon_and_read_controls(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_message_event())
    chat = ChatView(paths, storage, "account-1")
    chat._auto_read_timer.stop()
    window = MainWindow(paths, chat)
    qtbot.addWidget(window)
    window.show()
    window.select_page(1)
    qtbot.waitUntil(lambda: bool(chat._message_cards), timeout=3000)
    chat._auto_read_timer.stop()

    assert storage.unread_count("account-1") == 1
    assert not chat.mark_all_read_btn.isHidden()
    assert "Chưa đọc" in chat.filter_buttons["unread"].text()
    window.set_badge_counts(1, 0, 1)
    assert window.recall_badge.objectName() == "SidebarBadgeUnread"
    assert window.recall_badge.text() == "1"
    assert window.recall_badge.isHidden()
    assert window.nav_chat.unread_count == 1
    assert window._has_unread_icon is True
    native_window_icon = window.windowIcon().cacheKey()
    native_app_icon = QApplication.instance().windowIcon().cacheKey()
    window.set_badge_counts(1, 0, 0)
    assert window.windowIcon().cacheKey() == native_window_icon
    assert QApplication.instance().windowIcon().cacheKey() == native_app_icon
    window.set_badge_counts(1, 0, 1)

    with qtbot.waitSignal(chat.readStateChanged, timeout=1000):
        chat._mark_all_read()
    assert storage.unread_count("account-1") == 0
    window.set_badge_counts(1, 0, 0)
    assert window._has_unread_icon is False
    assert window.recall_badge.objectName() == "SidebarBadge"
    assert window.recall_badge.isHidden()
    assert window.recall_badge.text() == ""
    assert window.nav_chat.unread_count == 0
    labels = [label.text() for label in chat.findChildren(QLabel)]
    assert "Tin nhắn chưa đọc" in labels
    window.close()
    storage.close()


def test_header_button_is_permanent_mark_read(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_message_event())
    chat = ChatView(paths, storage, "account-1")
    qtbot.addWidget(chat)
    chat.show()
    qtbot.waitUntil(lambda: bool(chat._message_cards), timeout=3000)
    chat._auto_read_timer.stop()
    assert chat.thread_read_btn.text() == "Đánh dấu đã đọc hết"
    assert chat.thread_read_btn.isEnabled()
    assert [label.text() for label in chat.findChildren(QLabel)].count("Tin nhắn mới chưa đọc") == 1
    assert "Mới" not in [label.text() for label in chat.findChildren(QLabel)]

    storage.mark_thread_read("account-1", "thread-unread")
    chat._apply_read_state_to_cards()
    chat._set_conversation_unread("thread-unread", 0)
    assert storage.unread_count("account-1") == 0
    assert chat.thread_read_btn.isEnabled()
    assert [label.text() for label in chat.findChildren(QLabel)].count("Tin nhắn mới chưa đọc") == 1
    assert "Mới" not in [label.text() for label in chat.findChildren(QLabel)]

    chat.thread_read_btn.click()
    assert storage.unread_count("account-1") == 0
    assert chat.thread_read_btn.text() == "Đánh dấu đã đọc hết"
    assert chat.thread_read_btn.isEnabled()
    assert not any(
        label.text() == "Tin nhắn mới chưa đọc" and label.isVisible()
        for label in chat.findChildren(QLabel)
    )
    chat.close()
    storage.close()


def test_conversation_context_action_requests_scoped_ai_settings(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_message_event())
    chat = ChatView(paths, storage, "account-1")
    qtbot.addWidget(chat)
    chat.show()
    qtbot.waitUntil(lambda: bool(chat._message_cards), timeout=3000)
    with qtbot.waitSignal(chat.aiSettingsRequested, timeout=1000) as signal:
        chat.ai_settings_action.trigger()
    assert signal.args == ["thread-unread"]
    chat.close()
    storage.close()


def test_conversation_context_menu_targets_clicked_item(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    first = _message_event()
    first["eventId"] = "event-first"
    first["seq"] = 1
    first["normalized"]["messageId"] = "message-first"
    first["normalized"]["threadId"] = "thread-first"
    second = _message_event()
    second["eventId"] = "event-second"
    second["seq"] = 2
    second["normalized"]["messageId"] = "message-second"
    second["normalized"]["threadId"] = "thread-second"
    storage.apply_event(first)
    storage.apply_event(second)
    chat = ChatView(paths, storage, "account-1")
    qtbot.addWidget(chat)
    chat.show()
    qtbot.waitUntil(lambda: chat.conversation_list.count() == 2, timeout=3000)
    chat._auto_read_timer.stop()

    target = None
    for row in range(chat.conversation_list.count()):
        item = chat.conversation_list.item(row)
        if item and item.data(Qt.UserRole)["thread_id"] == "thread-second":
            target = item
            break
    assert target is not None
    other = chat.conversation_list.item(0)
    if other is target:
        other = chat.conversation_list.item(1)
    chat.conversation_list.setCurrentItem(other)
    emitted = []
    chat.aiSettingsRequested.connect(emitted.append)

    chat._show_conversation_context_menu(chat.conversation_list.visualItemRect(target).center())
    menu = chat.findChild(QMenu, "ConversationContextMenu")
    assert menu is not None
    action = next(action for action in menu.actions() if "Cài đặt AI" in action.text())
    action.trigger()
    assert emitted == ["thread-second"]
    menu.close()
    chat.close()
    storage.close()


def test_reveal_message_loads_old_archive_context(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    for index in range(100):
        event = _message_event()
        event["eventId"] = f"event-reveal-{index}"
        event["seq"] = index
        event["normalized"]["messageId"] = f"message-reveal-{index}"
        event["normalized"]["text"] = f"Tin nhắn {index}"
        storage.apply_event(event)
    chat = ChatView(paths, storage, "account-1")
    qtbot.addWidget(chat)
    chat.show()
    qtbot.waitUntil(lambda: bool(chat._message_cards), timeout=3000)
    targets = []
    monkeypatch.setattr(chat.scroll, "ensureWidgetVisible", lambda widget, *args: targets.append(widget))
    assert chat.reveal_message("thread-unread", "message-reveal-0") is True
    assert "message-reveal-0" in chat._message_cards
    assert targets == [chat._message_rows["message-reveal-0"]]
    chat.close()
    storage.close()


def test_short_conversation_has_no_large_empty_space(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    for index in range(2):
        event = _message_event()
        event["eventId"] = f"event-space-{index}"
        event["seq"] = index
        event["normalized"]["messageId"] = f"message-space-{index}"
        event["normalized"]["text"] = f"Tin nhắn {index}"
        storage.apply_event(event)
    chat = ChatView(paths, storage, "account-1")
    chat.resize(900, 600)
    qtbot.addWidget(chat)
    chat.show()
    qtbot.waitUntil(lambda: len(chat._message_cards) == 2, timeout=3000)
    chat._auto_read_timer.stop()
    QApplication.processEvents()
    row = chat._message_rows["message-space-0"]
    y = row.mapTo(chat.scroll.viewport(), QPoint(0, 0)).y()
    assert y > chat.scroll.viewport().height() // 2
    assert chat.messages_layout.itemAt(chat.messages_layout.count() - 1).spacerItem() is None
    chat.close()
    storage.close()


def test_floating_button_targets_unread_divider(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    for index in range(80):
        event = _message_event()
        event["eventId"] = f"event-{index}"
        event["seq"] = index
        event["normalized"]["messageId"] = f"message-{index}"
        event["normalized"]["text"] = f"Tin nhắn {index}"
        storage.apply_event(event)
    chat = ChatView(paths, storage, "account-1")
    chat.resize(900, 420)
    qtbot.addWidget(chat)
    chat.show()
    qtbot.waitUntil(lambda: len(chat._message_cards) == INITIAL_PAGE_SIZE, timeout=3000)
    chat._auto_read_timer.stop()
    assert chat.scroll_bottom_btn.text() == "Xuống tin chưa đọc"
    targets = []
    monkeypatch.setattr(chat.scroll, "ensureWidgetVisible", lambda widget, *args: targets.append(widget))
    chat.scroll.verticalScrollBar().setValue(0)
    chat._scroll_to_unread()
    assert targets == [chat._unread_divider_widget]
    assert chat._unread_divider_widget is not None
    chat.close()
    storage.close()


def test_unread_button_requires_target_and_hides_after_mark_read(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    for index in range(80):
        event = _message_event()
        event["eventId"] = f"event-button-{index}"
        event["seq"] = index
        event["normalized"]["messageId"] = f"message-button-{index}"
        event["normalized"]["text"] = f"Tin nhắn {index}"
        storage.apply_event(event)
    chat = ChatView(paths, storage, "account-1")
    chat.resize(900, 420)
    qtbot.addWidget(chat)
    chat.show()
    qtbot.waitUntil(lambda: len(chat._message_cards) == INITIAL_PAGE_SIZE, timeout=3000)
    qtbot.waitUntil(lambda: not chat._pending_prepend_messages, timeout=3000)
    chat._auto_read_timer.stop()
    scrollbar = chat.scroll.verticalScrollBar()
    scrollbar.setValue(0)
    qtbot.waitUntil(lambda: not chat._loading_older, timeout=3000)
    chat._update_scroll_button()
    assert scrollbar.maximum() - scrollbar.value() > 260
    assert chat._has_real_unread_target()
    assert not chat.scroll_bottom_btn.isHidden()

    chat._mark_current_thread_read()
    assert storage.unread_count("account-1") == 0
    scrollbar.setValue(0)
    chat._update_scroll_button()
    assert scrollbar.maximum() - scrollbar.value() > 260
    assert not chat._has_real_unread_target()
    assert chat.scroll_bottom_btn.isHidden()
    chat.close()
    storage.close()
