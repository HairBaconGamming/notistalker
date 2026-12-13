from __future__ import annotations

from datetime import datetime, timedelta

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage
from notistalker.ui.chat_view import ChatView
from notistalker.ui.conversation_search_panel import (
    ConversationSearchPanel,
    _SearchWorkerEmitter,
    _SearchWorkerTask,
    resolve_date_range,
)
from notistalker.ui.main_window import SIDEBAR_COLLAPSED_WIDTH, MainWindow


def _message_event(
    seq: int,
    message_id: str,
    text: str,
    *,
    sender_id: str = "sender-1",
    sender_name: str = "Người gửi",
    timestamp: int = 1_700_000_000_000,
    thread_id: str = "thread-1",
    thread_kind: str = "user",
    is_recalled: bool = False,
):
    return {
        "eventId": f"event-{seq}",
        "connectionId": "connection-1",
        "seq": seq,
        "eventType": "message",
        "accountId": "account-1",
        "normalized": {
            "messageId": message_id,
            "threadId": thread_id,
            "threadKind": thread_kind,
            "senderId": sender_id,
            "senderName": sender_name,
            "serverTsMs": timestamp,
            "kind": "text",
            "text": text,
            "media": [],
        },
        "raw": {},
    }


def _storage(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    return storage


def test_search_thread_messages_folds_vietnamese_and_filters_sender_date(tmp_path):
    storage = _storage(tmp_path)
    try:
        storage.apply_event(_message_event(1, "m1", "Deadline dự án 18:00", timestamp=1_700_000_000_000))
        storage.apply_event(_message_event(2, "m2", "Deadline du an 17:30", sender_id="sender-2", sender_name="Người nhận", timestamp=1_700_086_400_000))
        storage.apply_event(_message_event(3, "m3", "Tin nhắn khác", timestamp=1_700_172_800_000))

        result = storage.search_thread_messages("account-1", "thread-1", "du an")
        assert [item["message_id"] for item in result["messages"]] == ["m2", "m1"]
        assert result["has_more"] is False

        sender_result = storage.search_thread_messages("account-1", "thread-1", "deadline", sender_id="sender-1")
        assert [item["message_id"] for item in sender_result["messages"]] == ["m1"]

        date_result = storage.search_thread_messages(
            "account-1",
            "thread-1",
            "deadline",
            start_ms=1_700_086_400_000,
            end_ms=1_700_095_040_000,
        )
        assert [item["message_id"] for item in date_result["messages"]] == ["m2"]
        assert {item["sender_id"] for item in storage.list_thread_senders("account-1", "thread-1")} == {"sender-1", "sender-2"}
    finally:
        storage.close()


def test_search_thread_messages_treats_wildcards_as_literal_text(tmp_path):
    storage = _storage(tmp_path)
    try:
        storage.apply_event(_message_event(1, "m1", "Hoàn thành 100%"))
        storage.apply_event(_message_event(2, "m2", "Ma so a_b"))
        storage.apply_event(_message_event(3, "m3", "Không khớp"))

        assert [item["message_id"] for item in storage.search_thread_messages("account-1", "thread-1", "100%")["messages"]] == ["m1"]
        assert [item["message_id"] for item in storage.search_thread_messages("account-1", "thread-1", "a_b")["messages"]] == ["m2"]
    finally:
        storage.close()


def test_search_thread_messages_cursor_handles_identical_timestamps(tmp_path):
    storage = _storage(tmp_path)
    try:
        for index in range(65):
            storage.apply_event(_message_event(index + 1, f"m-{index:02d}", "needle", timestamp=1_700_000_000_000))

        first = storage.search_thread_messages("account-1", "thread-1", "needle", limit=30)
        second = storage.search_thread_messages("account-1", "thread-1", "needle", cursor=first["next_cursor"], limit=30)
        third = storage.search_thread_messages("account-1", "thread-1", "needle", cursor=second["next_cursor"], limit=30)
        ids = [item["message_id"] for page in (first, second, third) for item in page["messages"]]

        assert first["has_more"] is True
        assert second["has_more"] is True
        assert third["has_more"] is False
        assert len(ids) == 65
        assert len(set(ids)) == 65
        assert ids == [f"m-{index:02d}" for index in range(64, -1, -1)]
    finally:
        storage.close()


def test_message_context_always_contains_target_with_identical_timestamps(tmp_path):
    storage = _storage(tmp_path)
    try:
        for index in range(100):
            storage.apply_event(_message_event(index + 1, f"m-{index:02d}", f"Tin {index}", timestamp=1_700_000_000_000))

        context = storage.message_context("account-1", "thread-1", "m-00", limit=10)
        ids = [item["message_id"] for item in context["messages"]]
        assert len(ids) == 10
        assert ids.count("m-00") == 1
        assert ids == [f"m-{index:02d}" for index in range(10)]

        middle = storage.message_context("account-1", "thread-1", "m-50", limit=10)
        middle_ids = [item["message_id"] for item in middle["messages"]]
        assert len(middle_ids) == 10
        assert middle_ids.count("m-50") == 1
        assert middle_ids[4] == "m-50"
    finally:
        storage.close()


def test_resolve_date_range_local_day_boundaries():
    ref = datetime(2026, 5, 10, 14, 30, 0)
    today_start, today_end = resolve_date_range("today", now=ref)
    assert today_start == int(datetime(2026, 5, 10, 0, 0, 0).timestamp() * 1000)
    assert today_end == int(datetime(2026, 5, 11, 0, 0, 0).timestamp() * 1000)

    yest_start, yest_end = resolve_date_range("yesterday", now=ref)
    assert yest_start == int(datetime(2026, 5, 9, 0, 0, 0).timestamp() * 1000)
    assert yest_end == today_start

    custom_start, custom_end = resolve_date_range(
        "custom",
        datetime(2026, 5, 8).date(),
        datetime(2026, 5, 5).date(),
        now=ref,
    )
    assert custom_start == int(datetime(2026, 5, 5, 0, 0, 0).timestamp() * 1000)
    assert custom_end == int(datetime(2026, 5, 9, 0, 0, 0).timestamp() * 1000)


def test_search_panel_filters_pagination_and_offline_mode(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    now = datetime.now()
    today_ms = int(datetime(now.year, now.month, now.day, 10, 0, 0).timestamp() * 1000)
    old_ms = int((datetime(now.year, now.month, now.day, 10, 0, 0) - timedelta(days=40)).timestamp() * 1000)

    for index in range(35):
        storage.apply_event(
            _message_event(
                index + 1,
                f"m-{index:02d}",
                f"Kế hoạch dự án tuần {index}",
                sender_id="sender-a" if index % 2 == 0 else "sender-b",
                sender_name="An" if index % 2 == 0 else "Bình",
                timestamp=today_ms + index * 1000 if index < 34 else old_ms,
            )
        )

    panel = ConversationSearchPanel(paths, storage, "account-1")
    qtbot.addWidget(panel)
    panel.show()
    panel.open_for_thread("thread-1", "Nhóm thử")

    # 1. Idle state initially.
    assert panel.stack.currentIndex() == 0
    assert panel.sender_combo.count() == 3  # All + An + Bình

    # 2. Search without network / AI / Supervisor; accent folding + pagination (30 per page).
    panel.search_input.setText("du an")
    qtbot.waitUntil(lambda: panel.results_list.count() == 30, timeout=3000)
    assert panel.status_label.text() == "30+ kết quả"
    assert panel.footer.isVisible()

    # Load second page.
    panel.load_more_btn.click()
    qtbot.waitUntil(lambda: panel.results_list.count() == 35, timeout=3000)
    assert panel.status_label.text() == "35 kết quả"
    assert not panel.footer.isVisible()

    # 3. Filter by sender.
    an_index = panel.sender_combo.findData("sender-a")
    panel.sender_combo.setCurrentIndex(an_index)
    qtbot.waitUntil(lambda: panel.results_list.count() == 18 and not panel._loading, timeout=3000)
    assert all(
        panel.results_list.item(i).data(Qt.UserRole)["sender_id"] == "sender-a"
        for i in range(panel.results_list.count())
    )

    # 4. Filter by today's local date excludes 40-day-old message.
    today_idx = panel.date_combo.findData("today")
    panel.date_combo.setCurrentIndex(today_idx)
    qtbot.waitUntil(lambda: panel.results_list.count() == 17 and not panel._loading, timeout=3000)
    assert all(
        panel.results_list.item(i).data(Qt.UserRole)["message_id"] != "m-34"
        for i in range(panel.results_list.count())
    )

    # 5. Empty state & reset filters button.
    panel.search_input.setText("khong-ton-tai-abcxyz")
    qtbot.waitUntil(lambda: panel.stack.currentIndex() == 2 and not panel._loading, timeout=3000)
    assert panel.clear_filters_btn.isVisible()
    panel.clear_filters_btn.click()
    assert panel.sender_combo.currentData() is None
    assert panel.date_combo.currentData() == "all"

    # 6. Clearing query resets back to idle.
    panel.search_input.clear()
    assert panel.stack.currentIndex() == 0
    assert panel.results_list.count() == 0

    panel.close()
    storage.close()


def test_search_panel_ignores_stale_generation_and_stale_thread_version(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_message_event(1, "m1", "Từ khóa mẫu"))

    panel = ConversationSearchPanel(paths, storage, "account-1")
    qtbot.addWidget(panel)
    panel.show()
    panel.open_for_thread("thread-1", "Hội thoại")

    panel.search_input.setText("tu khoa")
    stale_gen = panel._generation
    panel.search_input.setText("mau")
    qtbot.waitUntil(lambda: not panel._loading and panel.results_list.count() == 1, timeout=3000)

    # Inject stale generation result -> must be ignored.
    panel._on_search_ready(
        stale_gen,
        "thread-1",
        {
            "messages": [{"message_id": "fake-stale", "thread_id": "thread-1", "text": "fake"}],
            "next_cursor": None,
            "has_more": False,
            "thread_version": storage.thread_version("thread-1"),
        },
    )
    assert panel.results_list.item(0).data(Qt.UserRole)["message_id"] == "m1"

    # Inject outdated thread_version -> triggers fresh check, never displays stale snapshot.
    panel._on_search_ready(
        panel._generation,
        "thread-1",
        {
            "messages": [{"message_id": "fake-version", "thread_id": "thread-1", "text": "stale version"}],
            "next_cursor": None,
            "has_more": False,
            "thread_version": (-99, -99, -99),
        },
    )
    qtbot.waitUntil(lambda: not panel._loading and panel.results_list.count() == 1, timeout=3000)
    assert panel.results_list.item(0).data(Qt.UserRole)["message_id"] == "m1"

    panel.close()
    storage.close()


def test_search_panel_error_and_keyboard_navigation(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_message_event(1, "m1", "Báo cáo 1", timestamp=1_700_000_001_000))
    storage.apply_event(_message_event(2, "m2", "Báo cáo 2", timestamp=1_700_000_002_000))

    panel = ConversationSearchPanel(paths, storage, "account-1")
    qtbot.addWidget(panel)
    panel.show()
    panel.open_for_thread("thread-1", "Hội thoại")

    panel._on_search_failed(panel._generation, "thread-1", "Lỗi đọc DB")
    assert panel.error_banner.isVisible()
    assert "Lỗi đọc DB" in panel.error_label.text()

    panel.search_input.setText("bao cao")
    qtbot.waitUntil(lambda: panel.results_list.count() == 2 and not panel._loading, timeout=3000)
    assert panel.results_list.currentRow() == 0

    # Down moves to row 1, Enter emits resultActivated for row 1, Escape closes.
    activated = []
    closed = []
    panel.resultActivated.connect(lambda tid, mid: activated.append((tid, mid)))
    panel.closed.connect(lambda: closed.append(True))

    QApplication.sendEvent(
        panel.search_input,
        QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier),
    )
    assert panel.results_list.currentRow() == 1

    QApplication.sendEvent(
        panel.search_input,
        QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
    )
    assert activated == [("thread-1", "m1")]

    QApplication.sendEvent(
        panel.search_input,
        QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier),
    )
    assert closed == [True]
    assert panel.isHidden()

    panel.close()
    storage.close()


def test_chat_view_search_drawer_reveal_highlight_and_rail_collapse(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    for index in range(70):
        storage.apply_event(
            _message_event(
                index + 1,
                f"msg-{index:02d}",
                "Tài liệu mật thiết" if index == 3 else f"Tin nhắn thường {index}",
                timestamp=1_700_000_000_000 + index * 1000,
                thread_kind="group",
            )
        )
    storage.apply_event(
        {
            "eventId": "undo-last",
            "connectionId": "connection-1",
            "seq": 999,
            "eventType": "undo",
            "accountId": "account-1",
            "normalized": {"messageId": "msg-69", "occurredAtMs": 1_700_000_100_000},
            "raw": {},
        }
    )

    chat = ChatView(paths, storage, "account-1")
    window = MainWindow(paths, chat)
    window.resize(940, 640)
    qtbot.addWidget(window)
    window.show()
    window.select_page(1)
    qtbot.waitUntil(lambda: bool(chat._message_cards), timeout=3000)
    chat._auto_read_timer.stop()

    # Enable recalled filter first; search reveal must clear it cleanly.
    chat.recall_only_btn.setChecked(True)
    qtbot.waitUntil(lambda: chat._recalled_only is True and not chat._loading_initial, timeout=3000)

    # Ctrl+F opens overlay drawer (300..380px) and auto-collapses rail at 940px.
    chat._ctrl_f_shortcut.activated.emit()
    qtbot.waitUntil(lambda: chat.search_panel.isVisible(), timeout=2000)
    qtbot.waitUntil(lambda: window.sidebar.width() == SIDEBAR_COLLAPSED_WIDTH, timeout=2000)
    assert 300 <= chat.search_panel.width() <= 380

    # Ctrl+K focuses thread search without failing.
    chat._ctrl_k_shortcut.activated.emit()
    assert chat.thread_search_input.hasFocus()

    # Opening board or members closes search drawer (mutual exclusion).
    chat._toggle_members()
    assert chat.member_panel.isVisible()
    assert chat.search_panel.isHidden()

    # Re-open search, find old message msg-03, click to reveal.
    chat._open_conversation_search()
    assert chat.member_panel.isHidden()
    chat.search_panel.search_input.setText("mat thiet")
    qtbot.waitUntil(lambda: chat.search_panel.results_list.count() == 1 and not chat.search_panel._loading, timeout=3000)

    item_rect = chat.search_panel.results_list.visualItemRect(chat.search_panel.results_list.item(0))
    chat.search_panel._on_item_clicked(chat.search_panel.results_list.item(0))

    # Drawer closes immediately and rail restores; old message loads and highlights ~1.6s.
    assert chat.search_panel.isHidden()
    qtbot.waitUntil(lambda: window.sidebar.width() > SIDEBAR_COLLAPSED_WIDTH, timeout=2000)
    qtbot.waitUntil(lambda: "msg-03" in chat._message_cards and not chat._pending_prepend_messages, timeout=3000)
    assert chat._recalled_only is False
    assert chat.recall_only_btn.isChecked() is False
    card = chat._message_cards["msg-03"]
    assert card.property("searchHighlight") is True

    # Speed up timer check for clearing highlight.
    card._highlight_timer.stop()
    card._clear_highlight()
    assert card.property("searchHighlight") is False

    chat._auto_read_timer.stop()
    window.close()
    storage.close()


def test_search_and_context_are_scoped_by_account_and_thread(tmp_path):
    storage = _storage(tmp_path)
    try:
        storage.ensure_account("account-2")
        storage.apply_event(_message_event(1, "m-a1", "needle", sender_id="sender-a1"))
        storage.apply_event(_message_event(2, "m-a2", "needle", sender_id="sender-a2", thread_id="thread-2"))
        other_account = _message_event(3, "m-b1", "needle", sender_id="sender-b1")
        other_account["accountId"] = "account-2"
        storage.apply_event(other_account)

        result = storage.search_thread_messages("account-1", "thread-1", "needle")
        assert [item["message_id"] for item in result["messages"]] == ["m-a1"]
        assert [item["sender_id"] for item in storage.list_thread_senders("account-1", "thread-1")] == ["sender-a1"]
        assert storage.search_thread_messages("account-2", "thread-1", "needle")["messages"][0]["message_id"] == "m-b1"
        assert storage.message_context("account-1", "thread-1", "m-a2")["messages"] == []
        assert storage.message_context("account-2", "thread-1", "m-a1")["messages"] == []
    finally:
        storage.close()


def test_search_result_rows_do_not_decode_media(tmp_path, monkeypatch):
    storage = _storage(tmp_path)
    try:
        event = _message_event(1, "m-media", "needle trong ảnh")
        event["normalized"]["kind"] = "image"
        event["normalized"]["media"] = [{
            "kind": "image",
            "scope": "message",
            "ordinal": 0,
            "candidates": ["https://photo.example/image.jpg"],
            "originalName": "image.jpg",
        }]
        storage.apply_event(event)

        def fail_media_decode(*_args, **_kwargs):
            raise AssertionError("search result rows must not decode media")

        monkeypatch.setattr(storage, "_decode_media", fail_media_decode)
        monkeypatch.setattr(storage, "list_media_for_messages", fail_media_decode)
        result = storage.search_thread_messages("account-1", "thread-1", "needle")
        assert [item["message_id"] for item in result["messages"]] == ["m-media"]
    finally:
        storage.close()


def test_search_date_filter_uses_received_time_without_server_timestamp(tmp_path):
    storage = _storage(tmp_path)
    try:
        event = _message_event(1, "m-local", "Deadline cục bộ")
        event["normalized"]["serverTsMs"] = None
        storage.apply_event(event)
        received_at = storage.get_message("account-1", "m-local")["received_at_ms"]

        result = storage.search_thread_messages(
            "account-1",
            "thread-1",
            "deadline",
            start_ms=received_at,
            end_ms=received_at + 1,
        )
        assert [item["message_id"] for item in result["messages"]] == ["m-local"]
        assert storage.search_thread_messages(
            "account-1",
            "thread-1",
            "deadline",
            start_ms=received_at + 1,
        )["messages"] == []
    finally:
        storage.close()


def test_search_cursor_advances_across_nonmatching_rows(tmp_path):
    storage = _storage(tmp_path)
    try:
        for index in range(450):
            text = "needle" if index % 10 == 0 else "Tin nhắn thường"
            storage.apply_event(_message_event(index + 1, f"m-{index:03d}", text))

        first = storage.search_thread_messages("account-1", "thread-1", "needle", limit=30)
        second = storage.search_thread_messages("account-1", "thread-1", "needle", cursor=first["next_cursor"], limit=30)
        ids = [item["message_id"] for page in (first, second) for item in page["messages"]]
        expected = [f"m-{index:03d}" for index in range(449, -1, -1) if index % 10 == 0]

        newest_first = list(reversed(storage.list_messages("account-1", "thread-1", limit=500)))
        match_positions = [index for index, item in enumerate(newest_first) if "needle" in item["text"]]
        assert first["has_more"] is True
        assert first["next_cursor"][2] == newest_first[match_positions[30] - 1]["message_id"]
        assert second["has_more"] is False
        assert ids == expected
    finally:
        storage.close()


def test_search_worker_marks_results_stale_when_version_changes_during_scan(tmp_path, monkeypatch):
    storage = _storage(tmp_path)
    try:
        storage.apply_event(_message_event(1, "m-1", "needle"))
        original = storage.search_thread_messages
        changed = False

        def search_with_write(*args, **kwargs):
            nonlocal changed
            result = original(*args, **kwargs)
            if not changed:
                changed = True
                storage.apply_event(_message_event(2, "m-2", "needle mới"))
            return result

        monkeypatch.setattr(storage, "search_thread_messages", search_with_write)
        emitter = _SearchWorkerEmitter()
        payloads = []
        emitter.ready.connect(lambda _generation, _thread, payload: payloads.append(payload))
        _SearchWorkerTask(storage, "account-1", "thread-1", "needle", 1, emitter).run()
        assert payloads[0]["_stale"] is True
    finally:
        storage.close()


def test_reveal_context_retries_when_thread_version_changes(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_message_event(1, "m-1", "needle"))
    chat = ChatView(paths, storage, "account-1")
    qtbot.addWidget(chat)
    chat.current_thread = "thread-1"
    chat._message_generation = 7
    chat._loading_thread_version = (-1,)
    retries = []
    monkeypatch.setattr(chat, "reveal_message_async", lambda thread, message: retries.append((thread, message)))

    chat._on_message_context_loaded(7, "thread-1", "m-1", {"messages": []})
    assert retries == [("thread-1", "m-1")]
    chat.close()
    storage.close()

