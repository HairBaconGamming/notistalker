from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QFont, QFontMetrics, QImage, QPainter
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QStyleOptionViewItem

from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage
from notistalker.ui.board_panel import GroupBoardPanel, _title
from notistalker.ui.chat_view import (
    ChatView,
    ConversationDelegate,
    _conversation_display_fields,
    layout_conversation_row,
)
from notistalker.ui.icons import AvatarWidget
from notistalker.ui.main_window import SIDEBAR_COLLAPSED_WIDTH, MainWindow
from notistalker.ui.member_panel import GroupMemberPanel
from notistalker.ui.style import build_stylesheet, get_palette


def _message_event(seq: int, thread_id: str, name: str, *, kind: str = "group") -> dict:
    return {
        "eventId": f"event-layout-{seq}",
        "connectionId": "conn-layout",
        "seq": seq,
        "eventType": "message",
        "accountId": "account-1",
        "normalized": {
            "messageId": f"msg-layout-{seq}",
            "threadId": thread_id,
            "threadKind": kind,
            "threadName": name,
            "senderId": f"sender-{seq}",
            "senderName": "Người gửi",
            "serverTsMs": 1_700_000_000_000 + seq * 1000,
            "kind": "text",
            "text": f"Tin nhắn kiểm tra bố cục rất dài số {seq}",
            "media": [],
        },
        "raw": {},
    }


def test_sidebar_footer_and_controls_contained_at_940x640(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_message_event(1, "thread-1", "Nhóm dự án Notistalker dài để kiểm tra elide"))
    chat = ChatView(paths, storage, "account-1")
    window = MainWindow(paths, chat)
    qtbot.addWidget(window)
    window.resize(940, 640)
    window.set_account_name("Nguyễn Văn A", "12345678901234567890")
    window.set_status("reconnecting", "Máy chủ Zalo tạm thời không phản hồi; đang thử kết nối lại...")
    window.set_badge_counts(50, 2, 120)
    window.show()
    QApplication.processEvents()

    sidebar_rect = window.sidebar.rect()
    for widget in (
        window.collapse_button,
        window.nav_connect,
        window.nav_chat,
        window.nav_settings,
        window.nav_remote,
        window.nav_ai,
        window.status_card,
        window.status_dot,
        window.status_label,
        window.status_pill,
        window.account_avatar,
        window.account_name_label,
        window.theme_segment_light,
        window.theme_segment_dark,
    ):
        assert widget.isVisible()
        top_left = widget.mapTo(window.sidebar, QPoint(0, 0))
        bottom_right = widget.mapTo(window.sidebar, QPoint(widget.width() - 1, widget.height() - 1))
        assert sidebar_rect.contains(top_left), f"{widget.objectName()} top-left outside sidebar"
        assert sidebar_rect.contains(bottom_right), f"{widget.objectName()} bottom-right outside sidebar"

    # Secondary lines hide cleanly at 640px height to preserve footer room.
    assert window.brand_sub.isHidden()
    assert window.security_label.isHidden()
    assert window.account_uid_label.isHidden()

    # Collapsed mode at 940x640 also keeps all icons and theme buttons inside sidebar.
    window.toggle_sidebar()
    qtbot.waitUntil(lambda: window.sidebar.width() == SIDEBAR_COLLAPSED_WIDTH, timeout=2000)
    QApplication.processEvents()
    collapsed_rect = window.sidebar.rect()
    for widget in (
        window.collapse_button,
        window.nav_connect,
        window.nav_chat,
        window.nav_settings,
        window.nav_remote,
        window.nav_ai,
        window.status_card,
        window.account_avatar,
        window.theme_segment_light,
        window.theme_segment_dark,
    ):
        assert widget.isVisible()
        bottom_right = widget.mapTo(window.sidebar, QPoint(widget.width() - 1, widget.height() - 1))
        assert collapsed_rect.contains(bottom_right)

    # Expanding back at taller height restores secondary lines.
    window.toggle_sidebar()
    qtbot.waitUntil(lambda: window.sidebar.width() > SIDEBAR_COLLAPSED_WIDTH, timeout=2000)
    window.resize(1260, 830)
    QApplication.processEvents()
    assert window.brand_sub.isVisible()
    assert window.security_label.isVisible()
    assert window.account_uid_label.isVisible()

    chat._auto_read_timer.stop()
    window.close()
    storage.close()


def test_thread_sidebar_filter_strip_scrolls_horizontally_without_overflow(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_message_event(1, "thread-1", "Hội thoại 1"))
    view = ChatView(paths, storage, "account-1")
    view.resize(940, 640)
    qtbot.addWidget(view)
    view.show()
    view.stack.setSizes([260, 680])
    QApplication.processEvents()

    assert view.thread_panel.width() <= 270
    assert view.filter_scroll.width() <= view.thread_panel.width()
    assert view.filter_scroll.horizontalScrollBar().maximum() > 0

    all_controls = [*view.filter_buttons.values(), view.conversation_state_filter]
    for index, widget in enumerate(all_controls):
        assert widget.width() >= widget.sizeHint().width() - 2
        if index > 0:
            prev = all_controls[index - 1]
            assert widget.x() >= prev.x() + prev.width()

    view._auto_read_timer.stop()
    view.close()
    storage.close()


def test_conversation_delegate_badge_priority_and_no_overlap(qtbot):
    base = QFont("Segoe UI")
    title_f = QFont(base)
    title_f.setPixelSize(13)
    group_f = QFont(base)
    group_f.setPixelSize(9)
    time_f = QFont(base)
    time_f.setPixelSize(11)
    prev_f = QFont(base)
    prev_f.setPixelSize(12)
    badge_f = QFont(base)
    badge_f.setPixelSize(10)

    display = _conversation_display_fields(
        {
            "thread_id": "grp-long",
            "kind": "group",
            "name": "Nhóm dự án có tên cực kỳ dài để kiểm tra elide và nhóm badge",
            "last_sender_name": "Nguyễn Văn A",
            "last_text": "Đây là nội dung tin nhắn cuối rất dài cần được rút gọn gọn gàng",
            "last_ts_ms": 1_700_000_000_000,
            "unread_count": 120,
            "recalled_count": 12,
            "unread_marked": 1,
            "ai_enabled": 1,
            "ai_replying": True,
        },
        None,
    )

    narrow_outer = QRectF(4.0, 2.0, 244.0, 72.0)
    geo = layout_conversation_row(
        narrow_outer,
        display,
        title_fm=QFontMetrics(title_f),
        group_fm=QFontMetrics(group_f),
        time_fm=QFontMetrics(time_f),
        preview_fm=QFontMetrics(prev_f),
        badge_fm=QFontMetrics(badge_f),
    )

    # Preview never shrinks below minimum readability or collides with badges.
    assert geo["preview_rect"].width() >= 44.0
    assert geo["preview_rect"].left() >= geo["text_left"]
    for badge in geo["badges"]:
        assert badge["rect"].left() >= geo["preview_rect"].right() + 4.0
        assert badge["rect"].right() <= geo["text_right"] + 0.1
        assert narrow_outer.contains(badge["rect"])

    # Strict priority order: unread -> recalled -> state -> ai.
    kinds = [badge["kind"] for badge in geo["badges"]]
    expected_prefix = ["unread", "recalled", "state", "ai"][: len(kinds)]
    assert kinds == expected_prefix
    assert "unread" in kinds
    assert "ai" not in kinds  # lowest priority dropped at 244px width

    # Adjacent badges never overlap.
    for left_badge, right_badge in zip(geo["badges"][1:], geo["badges"][:-1]):
        assert left_badge["rect"].right() < right_badge["rect"].left()

    # Top row elements remain bounded and separated.
    assert geo["title_rect"].left() >= geo["text_left"]
    if geo["group_rect"] is not None:
        assert geo["group_rect"].left() >= geo["title_rect"].left()
        if geo["time_rect"] is not None:
            assert geo["group_rect"].right() < geo["time_rect"].left()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("dpr", [1.0, 1.5, 2.0])
def test_conversation_delegate_paints_cleanly_across_themes_and_dpr(qtbot, theme, dpr):
    delegate = ConversationDelegate()
    delegate.set_theme(theme)
    conv = {
        "thread_id": "grp-1",
        "kind": "group",
        "name": "Nhóm thiết kế",
        "last_sender_name": "Lan",
        "last_text": "Kiểm tra render HiDPI",
        "last_ts_ms": 1_700_000_000_000,
        "unread_count": 5,
        "recalled_count": 1,
        "is_pinned": 1,
        "ai_enabled": 1,
    }
    conv["_display"] = _conversation_display_fields(conv, None)

    from PySide6.QtCore import QAbstractListModel, QModelIndex

    class SingleModel(QAbstractListModel):
        def rowCount(self, _parent=QModelIndex()):
            return 1

        def data(self, _index, role=Qt.DisplayRole):
            return conv if role == Qt.UserRole else None

    model = SingleModel()
    index = model.index(0, 0)
    option = QStyleOptionViewItem()
    option.rect = QRectF(0, 0, 260, 76).toRect()
    option.font = QFont("Segoe UI")

    image = QImage(int(260 * dpr), int(76 * dpr), QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    delegate.paint(painter, option, index)
    painter.end()
    assert not image.isNull()


def test_conversation_context_menu_targets_right_clicked_item(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_message_event(1, "thread-first", "Hội thoại một", kind="user"))
    storage.apply_event(_message_event(2, "thread-second", "Hội thoại hai", kind="user"))

    view = ChatView(paths, storage, "account-1")
    view.resize(900, 600)
    qtbot.addWidget(view)
    view.show()
    QApplication.processEvents()

    assert view.conversation_list.count() == 2
    view.conversation_list.setCurrentRow(0)
    second_item = view.conversation_list.item(1)
    second_thread = second_item.data(Qt.UserRole)["thread_id"]
    first_thread = view.conversation_list.item(0).data(Qt.UserRole)["thread_id"]
    assert first_thread != second_thread

    requested = []
    view.aiSettingsRequested.connect(requested.append)

    def trigger_ai_settings_from_menu(menu, _pos):
        for action in menu.actions():
            if "Cài đặt AI" in action.text():
                action.trigger()
                return action
        return None

    monkeypatch.setattr(view, "_exec_conversation_menu", trigger_ai_settings_from_menu)
    second_rect = view.conversation_list.visualItemRect(second_item)
    view._show_conversation_context_menu(second_rect.center())
    assert requested == [second_thread]

    # Direct ai_settings_action.trigger() continues targeting currentItem.
    view.ai_settings_action.trigger()
    assert requested[-1] == first_thread

    view._auto_read_timer.stop()
    view.close()
    storage.close()


def test_member_panel_filters_placeholder_ids_and_paints_dark_surface(qtbot):
    panel = GroupMemberPanel()
    qtbot.addWidget(panel)
    panel.setStyleSheet(build_stylesheet("dark"))
    panel.set_theme("dark")
    panel.set_items(
        [
            {"id": "none", "displayName": "none"},
            {"id": "false", "displayName": "false"},
            {"id": "-1", "displayName": "-1"},
            {"id": "1.5", "displayName": "1.5"},
            {"id": "NaN", "displayName": "NaN"},
            {"id": "u1", "displayName": "none", "zaloName": "Alice", "avatarPath": "C:/media/avatars/u1.img"},
            {"id": "opaque:member", "displayName": "opaque:member"},
        ],
        [{"id": None, "displayName": "none"}, {"id": "Infinity", "displayName": "Infinity"}],
        {"memberCount": 12, "purpose": "none"},
    )
    panel.resize(340, 520)
    panel.show()
    QApplication.processEvents()

    assert [member["id"] for member in panel._members] == ["u1", "opaque:member"]
    assert panel._pending == []
    assert "2/12 thành viên (một phần)" in panel.subtitle_label.text()
    labels = [label.text() for label in panel.findChildren(QLabel)]
    assert not {"none", "false", "-1", "1.5", "NaN", "Infinity"} & set(labels)
    assert "Alice" in labels
    assert "opaque:member" in labels
    avatar_paths = {str(widget._avatar_path) for widget in panel.findChildren(AvatarWidget) if widget._avatar_path}
    assert avatar_paths == {"C:/media/avatars/u1.img"}
    assert "Zalo chưa trả về danh sách thành viên." not in labels

    image = panel.content_host.grab().toImage()
    pixel = image.pixelColor(2, image.height() - 3)
    expected = get_palette("dark")["bg_surface"]
    assert (pixel.red(), pixel.green(), pixel.blue()) == tuple(int(expected[index : index + 2], 16) for index in (1, 3, 5))
    panel.close()


def test_board_titles_hide_raw_json_and_prefer_readable_content():
    cases = [
        (
            {"kind": "pin", "payload": {"params": {"title": '{"subType":0,"msgBubbleLayoutType":1}'}}},
            "Nội dung đã ghim",
        ),
        (
            {"kind": "pin", "payload": {"params": {"title": '{"mentions":[{"uid":"-1","pos":0,"len":4}]}'}}},
            "Nội dung đã ghim",
        ),
        (
            {"kind": "pin", "payload": {"params": {"title": '{"fileName":"NỘI DUNG CÔNG NGHỆ.docx","fileSize":"20605"}'}}},
            "NỘI DUNG CÔNG NGHỆ.docx",
        ),
        (
            {"kind": "pin", "payload": {"params": {"title": '{"mediaTitle":"Facebook","href":"https://www.facebook.com/thayhoangoppa2026"}'}}},
            "www.facebook.com/thayhoangoppa2026",
        ),
        (
            {"kind": "note", "payload": {"params": {"title": "chó trết", "extra": "Ghi chú nhóm"}}},
            "chó trết",
        ),
    ]
    for item, expected in cases:
        assert _title(item) == expected


def test_board_panel_uses_dark_canvas_and_elevated_cards(qtbot):
    panel = GroupBoardPanel()
    qtbot.addWidget(panel)
    panel.setStyleSheet(build_stylesheet("dark"))
    panel.set_theme("dark")
    panel.set_thread("Quý ông Sigma")
    panel.set_items([
        {
            "id": "pin-1",
            "kind": "pin",
            "payload": {"params": {"title": '{"fileName":"NỘI DUNG CÔNG NGHỆ.docx","fileSize":"20605"}'}},
            "updatedAt": 1_700_000_000_000,
        },
        {
            "id": "pin-2",
            "kind": "pin",
            "payload": {"params": {"title": '{"subType":0,"msgBubbleLayoutType":1}'}},
            "updatedAt": 1_700_000_001_000,
        },
    ])
    panel._set_tab("pin")
    panel.resize(380, 560)
    panel.show()
    QApplication.processEvents()

    labels = [label.text() for label in panel.findChildren(QLabel)]
    assert "NỘI DUNG CÔNG NGHỆ.docx" in labels
    assert "Nội dung đã ghim" in labels
    assert not any("msgBubbleLayoutType" in label or "fileSize" in label for label in labels)

    palette = get_palette("dark")
    canvas_pixel = panel.content_host.grab().toImage().pixelColor(2, 2)
    viewport_pixel = panel.scroll.viewport().grab().toImage().pixelColor(2, 2)
    expected_canvas = tuple(int(palette["bg_canvas"][index : index + 2], 16) for index in (1, 3, 5))
    assert (canvas_pixel.red(), canvas_pixel.green(), canvas_pixel.blue()) == expected_canvas
    assert (viewport_pixel.red(), viewport_pixel.green(), viewport_pixel.blue()) == expected_canvas

    cards = panel.content_host.findChildren(QFrame, "BoardCard")
    assert len(cards) == 2
    expected_card = tuple(int(palette["bg_elevated"][index : index + 2], 16) for index in (1, 3, 5))
    for card in cards:
        pixel = card.grab().toImage().pixelColor(4, 4)
        assert (pixel.red(), pixel.green(), pixel.blue()) == expected_card
    panel.close()


def test_member_panel_keeps_cache_on_refresh_and_error_and_marks_uid_only(qtbot):
    panel = GroupMemberPanel()
    qtbot.addWidget(panel)
    panel.show()

    members = [
        {"id": "u1", "displayName": "Nguyễn Văn A", "zaloName": "vana", "isAdmin": True},
        {"id": "99887766", "displayName": "99887766", "zaloName": "", "alias": ""},
    ]
    panel.set_items(members, [], {"memberCount": 120, "hasMoreMember": 1})

    assert "2/120 thành viên (một phần)" in panel.subtitle_label.text()
    assert panel.findChildren(type(panel.subtitle_label), "MemberNameMuted")[0].text() == "99887766"
    assert panel.findChildren(type(panel.subtitle_label), "MemberPartialBanner")

    # Refreshing preserves cached member rows beneath progress indicator.
    panel.set_loading(True)
    assert panel.findChildren(type(panel.subtitle_label), "MemberName")[0].text() == "Nguyễn Văn A"
    assert panel.findChildren(type(panel.subtitle_label), "MemberNameMuted")[0].text() == "99887766"

    # Error preserves cached member rows beneath warning banner.
    panel.set_error("Mất kết nối Zalo.")
    assert panel.findChildren(type(panel.subtitle_label), "MemberName")[0].text() == "Nguyễn Văn A"
    assert panel.findChildren(type(panel.subtitle_label), "WarningText")[0].text() == "Mất kết nối Zalo."

    panel.close()
