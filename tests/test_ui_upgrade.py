from __future__ import annotations

import base64

from types import SimpleNamespace

from PySide6.QtCore import QEasingCurve, QPoint, QVariantAnimation
from PySide6.QtGui import QShortcut
from PySide6.QtWidgets import QApplication, QGraphicsOpacityEffect, QLabel, QPushButton, QWidget

from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage
from notistalker.ui.chat_view import ChatView, ImagePreviewDialog, _load_pixmap_safe
from notistalker.ui.connection_page import ConnectionPage
from notistalker.ui.icons import AvatarWidget, QRCodeFrame, StatusDot, brand_app_icon, render_icon_pixmap
from notistalker.ui.main_window import (
    SIDEBAR_ANIMATION_DURATION,
    SIDEBAR_COLLAPSED_WIDTH,
    SIDEBAR_EXPANDED_WIDTH,
    MainWindow,
    SidebarFrame,
    SidebarNavButton,
)
from notistalker.ui.settings_page import SettingsPage
from notistalker.ui.style import DARK_PALETTE, LIGHT_PALETTE, build_stylesheet


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def test_theme_sidebar_toast_and_vector_icons(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    chat = ChatView(paths, storage, "account-1")
    window = MainWindow(paths, chat, theme="dark")
    qtbot.addWidget(window)
    window.show()
    assert window._theme == "dark"
    assert window.nav_connect.isChecked()
    assert isinstance(window.sidebar, SidebarFrame)
    assert isinstance(window.nav_chat, SidebarNavButton)
    assert window.sidebar.width() == SIDEBAR_EXPANDED_WIDTH
    assert [window.nav_group.id(button) for button in window.nav_group.buttons()] == [0, 1, 2, 3, 4]
    assert window.workspace_group_label.text() == "KHÔNG GIAN"
    assert window.system_group_label.text() == "HỆ THỐNG"
    assert [button.text() for button in window.theme_segments] == ["Sáng", "Tối"]
    assert all(button.objectName() == "ThemeSegment" for button in window.theme_segments)
    assert window.theme_segment_dark.isChecked()
    assert not render_icon_pixmap("brand", "#FFFFFF", 24).isNull()
    assert not brand_app_icon().isNull()
    assert not window.windowIcon().isNull()
    avatar = AvatarWidget(40)
    avatar.set_identity("Nhóm thử", "group-1", is_group=True)
    qtbot.addWidget(avatar)
    avatar.show()
    with qtbot.waitSignal(window.themeChanged, timeout=1000) as blocker:
        window.toggle_theme()
    assert blocker.args == ["light"]
    assert window.theme_segment_light.isChecked()
    window.show_toast("Đã lưu cài đặt", "info")
    assert window.toast.isVisible()
    assert isinstance(window.toast._opacity_effect, QGraphicsOpacityEffect)
    assert window.toast._fade_in.duration() == 180
    assert window.toast._fade_out.duration() == 180
    assert window.toast._shadow_effect.blurRadius() > 0
    assert window.toast.y() == 20
    window.set_status("online", "Đang hoạt động")
    assert window.status_dot.status == "online"
    assert window.status_dot.is_pulsing
    assert window.status_pill.text() == "LIVE"
    window.set_status("reconnecting", "Đang thử lại")
    assert window.status_pill.text() == "RETRY"
    window.set_status("stopped", "Đã dừng")
    assert not window.status_dot.is_pulsing
    assert window.status_pill.text() == "OFF"
    window.select_page(1)
    assert window.stack.currentIndex() == 1
    window.close()
    storage.close()


def test_main_window_sidebar_navigation_shortcuts_and_collapse(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    chat = QWidget()
    window = MainWindow(paths, chat)
    qtbot.addWidget(window)
    window.show()

    buttons = (window.nav_connect, window.nav_chat, window.nav_settings, window.nav_remote, window.nav_ai)
    assert tuple(window.nav_group.buttons()) == buttons
    assert [window.nav_group.id(button) for button in buttons] == [0, 1, 2, 3, 4]
    assert tuple(window.stack.widget(index) for index in range(5)) == (
        window.connection_page,
        chat,
        window.settings_page,
        window.remote_page,
        window.ai_page,
    )
    assert window.sidebar.width() == SIDEBAR_EXPANDED_WIDTH
    assert window._sidebar_animation.duration() == SIDEBAR_ANIMATION_DURATION == 180
    assert window._sidebar_animation.easingCurve().type() == QEasingCurve.Type.OutCubic
    assert window._sidebar_animation.propertyName() == b"maximumWidth"

    shortcuts = window.findChildren(QShortcut)
    assert {shortcut.key().toString() for shortcut in shortcuts} == {
        "Ctrl+B", "Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+4", "Ctrl+5"
    }
    for index in range(5):
        window.navigation_shortcuts[index].activated.emit()
        assert window.stack.currentIndex() == index
        assert buttons[index].isChecked()

    window.set_badge_counts(12, 1, 3)
    assert window.nav_chat.unread_count == 3
    assert window.recall_badge.text() == "3"
    assert window.recall_badge.isHidden()
    window.collapse_shortcut.activated.emit()
    qtbot.waitUntil(lambda: window.sidebar.width() == SIDEBAR_COLLAPSED_WIDTH, timeout=2000)
    assert window.sidebar.maximumWidth() == SIDEBAR_COLLAPSED_WIDTH
    assert all(button._collapsed for button in buttons)
    assert window.brand_title.isHidden()
    assert window.workspace_group_label.isHidden()
    assert window.system_group_label.isHidden()
    assert window.status_label.isHidden()
    assert window.security_label.isHidden()
    assert "Tin nhắn đã lưu" in window.nav_chat.toolTip()
    assert "3 tin nhắn mới chưa đọc" in window.nav_chat.toolTip()
    assert window.status_card.width() <= window.sidebar.width()
    assert window.account_avatar.width() <= window.status_card.width()
    assert [button.text() for button in window.theme_segments] == ["", ""]

    window.set_badge_counts(12, 1, 0)
    assert window.nav_chat.unread_count == 0
    assert window.recall_badge.text() == ""
    assert window.recall_badge.isHidden()
    window.collapse_shortcut.activated.emit()
    qtbot.waitUntil(lambda: window.sidebar.width() == SIDEBAR_EXPANDED_WIDTH, timeout=2000)
    assert window.sidebar.maximumWidth() == SIDEBAR_EXPANDED_WIDTH
    assert not window.brand_title.isHidden()
    assert not window.workspace_group_label.isHidden()
    assert not window.system_group_label.isHidden()
    assert not window.status_label.isHidden()
    assert not window.security_label.isHidden()
    assert [button.text() for button in window.theme_segments] == ["Sáng", "Tối"]
    window.close()


def test_main_window_sidebar_compact_height_keeps_footer_contained(qtbot, tmp_path):
    window = MainWindow(AppPaths(tmp_path), QWidget())
    qtbot.addWidget(window)
    window.resize(940, 640)
    window.show()
    window.set_status("online", "Đang đồng bộ dữ liệu cục bộ và kiểm tra kết nối Zalo")
    window.set_account_name("Người dùng", "123")
    QApplication.processEvents()

    assert window.nav_ai.height() == 36
    assert window.brand_sub.isHidden()
    assert window.brand_security_label.isHidden()
    assert window.account_uid_label.isHidden()
    assert window.security_label.isHidden()
    assert "123" in window.account_avatar.toolTip()
    assert "123" in window.account_name_label.toolTip()
    assert "AES-256-GCM" in window.status_card.toolTip()
    assert "DPAPI" in window.security_label.toolTip()
    for widget in (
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
        assert not widget.isHidden()

    sidebar_bottom = window.sidebar.mapTo(window.sidebar, QPoint(0, window.sidebar.height())).y()
    nav_bottom = window.nav_ai.mapTo(window.sidebar, window.nav_ai.rect().bottomRight()).y()
    status_top = window.status_card.mapTo(window.sidebar, window.status_card.rect().topLeft()).y()
    theme_bottom = window.theme_segment_dark.mapTo(window.sidebar, window.theme_segment_dark.rect().bottomRight()).y()
    assert nav_bottom < status_top
    assert theme_bottom <= sidebar_bottom - 10

    window.resize(1260, 830)
    QApplication.processEvents()
    assert window.nav_ai.height() == 40
    assert not window.brand_sub.isHidden()
    assert not window.brand_security_label.isHidden()
    assert not window.account_uid_label.isHidden()
    assert not window.security_label.isHidden()
    window.close()


def test_main_window_dark_titlebar_is_safe_noop_off_windows(qtbot, tmp_path, monkeypatch):
    from notistalker.ui import main_window

    window = MainWindow(AppPaths(tmp_path), QWidget())
    qtbot.addWidget(window)
    monkeypatch.setattr(main_window, "sys", SimpleNamespace(platform="linux"))

    def unexpected_win_id():
        raise AssertionError("non-Windows titlebar handling must not create a native window")

    monkeypatch.setattr(window, "winId", unexpected_win_id)
    assert window._apply_windows_dark_titlebar(True) is False
    window.apply_theme("dark")
    assert window._theme == "dark"
    window.apply_theme("light")
    assert window._theme == "light"

    applied_stylesheets = []
    monkeypatch.setattr(window, "setStyleSheet", applied_stylesheets.append)
    window.apply_theme("dark")
    window.apply_theme("dark")
    assert len(applied_stylesheets) == 1

    class FakeDwm:
        def __init__(self):
            self.attributes = []

            def set_attribute(hwnd, attribute, _value, size):
                self.attributes.append((hwnd, attribute, size))
                return -1 if attribute == 20 else 0

            self.DwmSetWindowAttribute = set_attribute

    fake_dwm = FakeDwm()
    monkeypatch.setattr(main_window, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(main_window.ctypes, "WinDLL", lambda _name: fake_dwm, raising=False)
    monkeypatch.setattr(window, "winId", lambda: 123)
    assert window._apply_windows_dark_titlebar(True) is True
    assert [attribute for _hwnd, attribute, _size in fake_dwm.attributes] == [20, 19]

    def unavailable_dwm(_name):
        raise OSError("DWM unavailable")

    monkeypatch.setattr(main_window.ctypes, "WinDLL", unavailable_dwm)
    assert window._apply_windows_dark_titlebar(True) is False
    window.close()


def test_connection_and_settings_dashboard(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    connection = ConnectionPage()
    settings = SettingsPage(paths)
    qtbot.addWidget(connection)
    qtbot.addWidget(settings)
    connection.set_account_info(
        {"display_name": "Tài khoản thử", "zalo_uid": "123", "capture_started_at_ms": 1_700_000_000_000},
        True,
        {"conversations": 2, "messages": 5, "recalled": 1},
    )
    assert "123" in connection.account_uid_label.text()
    assert "DPAPI" in connection.session_badge.text()
    settings.set_counts({"downloaded": 3, "pending": 1, "failed": 2})
    settings.set_disk_usage(1024 * 1024)
    assert settings.kpi_downloaded.text() == "3"
    assert settings.kpi_pending.text() == "1"
    assert settings.kpi_attention.text() == "2"
    assert settings.kpi_disk.text() == "1.0 MiB"
    assert len(settings.findChildren(QLabel, "KpiIconTile")) == 4
    assert tuple(round(value, 3) for value in settings.media_distribution_bar.ratios) == (0.5, 0.167, 0.333)
    assert settings.media_downloaded_percent.text() == "Đã lưu: 50.0%"
    assert settings.media_pending_percent.text() == "Đang chờ: 16.7%"
    assert settings.media_error_percent.text() == "Cần thử lại / lỗi: 33.3%"

    settings.set_counts({})
    assert settings.media_distribution_bar.ratios == (0.0, 0.0, 0.0)
    assert settings.media_downloaded_percent.text() == "Đã lưu: 0.0%"
    assert not settings.retry_button.isEnabled()

    assert connection.open_chats_button.objectName() == "PillAction"
    assert isinstance(connection.qr_frame, QRCodeFrame)
    connection.set_theme("dark")
    connection.set_status("qr_wait", "Chờ quét mã QR")
    assert connection.qr_frame.is_waiting
    assert connection.qr_frame._theme == "dark"
    assert not connection.qr_label.styleSheet()
    connection.set_status("online", "Đang kết nối")
    assert not connection.qr_frame.is_waiting
    connection.close()
    settings.close()


def test_upgrade_palette_styles_and_status_dot_pulse(qtbot):
    assert LIGHT_PALETTE["bg_canvas"] == "#F1F5F9"
    assert LIGHT_PALETTE["bg_surface"] == "#FFFFFF"
    assert LIGHT_PALETTE["border"] == "#E2E8F0"
    assert LIGHT_PALETTE["border_strong"] == "#CBD5E1"
    assert DARK_PALETTE["bg_canvas"] == "#0F131A"
    assert DARK_PALETTE["bg_surface"] == "#171C26"
    assert DARK_PALETTE["bg_elevated"] == "#1E2430"
    assert DARK_PALETTE["bubble_bg"] == "#202633"
    assert DARK_PALETTE["text_primary"] == "#F1F5F9"

    def luminance(hex_color: str) -> float:
        channels = [int(hex_color[index:index + 2], 16) / 255 for index in (1, 3, 5)]
        channels = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    for palette in (LIGHT_PALETTE, DARK_PALETTE):
        for foreground, background in (
            (palette["text_primary"], palette["bg_canvas"]),
            (palette["text_secondary"], palette["bg_surface"]),
            (palette["text_muted"], palette["bg_canvas"]),
            (palette["accent_text"], palette["accent_soft"]),
            (palette["success_text"], palette["success_soft"]),
            (palette["warning_text"], palette["warning_soft"]),
            (palette["danger_text"], palette["danger_soft"]),
            (palette["media_video_text"], palette["media_video_soft"]),
            (palette["unread_text"], palette["unread_soft"]),
            ("#FFFFFF", palette["accent"]),
            ("#FFFFFF", palette["unread_dot"]),
        ):
            lighter, darker = sorted((luminance(foreground), luminance(background)), reverse=True)
            assert (lighter + 0.05) / (darker + 0.05) >= 4.5

    required_names = {
        "ExtBadgeDefault", "ExtBadgePdf", "ExtBadgeDoc", "ExtBadgeSheet", "ExtBadgeArchive",
        "ExtBadgeVideo", "DateDividerLabel", "UnreadDividerLabel", "MediaZoomBadge",
        "SidebarNavButton", "SidebarGroupLabel", "SidebarCollapseButton", "SidebarStatusPill",
        "SidebarSecurity", "PillAction", "ThemeSegment", "FilterPill", "ThreadSearchInput",
        "KpiIconTile", "MediaDistributionBar", "QrBox", "AiTogglePill", "AiSubTab",
    }
    for theme in ("light", "dark"):
        stylesheet = build_stylesheet(theme)
        assert all(f"#{name}" in stylesheet for name in required_names)
        assert "padding: 5px 8px;" in stylesheet
        assert "border-left: 3px solid" in stylesheet
        assert "width: 6px;" in stylesheet

    for icon_name in ("desktop", "android", "iphone", "sidebar_collapse", "status", "clock", "database", "ai"):
        image = render_icon_pixmap(icon_name, "#0068FF", size=24).toImage()
        assert any(image.pixelColor(x, y).alpha() > 0 for y in range(image.height()) for x in range(image.width()))

    dot = StatusDot(10)
    qtbot.addWidget(dot)
    assert isinstance(dot._pulse_animation, QVariantAnimation)
    for state in ("online", "listening", "reconnecting"):
        dot.set_status(state)
        assert dot.status == state
        assert dot.is_pulsing
    qtbot.waitUntil(lambda: dot._pulse_value > 0, timeout=2000)
    dot.set_status("stopped")
    assert not dot.is_pulsing
    dot.set_color("#123456")
    assert not dot.is_pulsing
    assert dot._color.name() == "#123456"
    dot.close()


def test_image_preview_and_pillow_fallback(qtbot, tmp_path):
    path = tmp_path / "sample.png"
    path.write_bytes(PNG)
    pixmap = _load_pixmap_safe(path)
    assert not pixmap.isNull()
    downloads = []
    dialog = ImagePreviewDialog(
        path,
        {
            "media_id": "media-preview",
            "original_name": "sample.png",
            "kind": "image",
            "size_bytes": len(PNG),
            "sha256": "a" * 64,
        },
        downloads.append,
        lambda value: None,
    )
    qtbot.addWidget(dialog)
    dialog.show()
    assert not dialog._base_pixmap.isNull()
    assert any("SHA-256" in label.text() for label in dialog.findChildren(QLabel))
    download_button = next(button for button in dialog.findChildren(QPushButton) if button.text() == "Tải")
    download_button.click()
    assert downloads == ["media-preview"]
    dialog.close()


def test_zalo_style_group_avatars_mentions_and_reactions_render(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    ava_path = paths.avatar_path("c" * 64)
    ava_path.write_bytes(PNG)
    storage.apply_event(
        {
            "eventId": "ev-ui-1",
            "connectionId": "conn-1",
            "seq": 1,
            "eventType": "message",
            "accountId": "account-1",
            "normalized": {
                "messageId": "msg-ui-1",
                "threadId": "grp-ui",
                "threadKind": "group",
                "threadName": "Quý ông Sigma",
                "threadMemberCount": 36,
                "threadAdminIds": ["u-1"],
                "senderId": "u-1",
                "senderName": "Phạm Tuấn Kiệt",
                "senderAvatar": "https://s120-ava-talk.zadn.vn/u1.jpg",
                "serverTsMs": 1_700_000_000_000,
                "kind": "text",
                "text": "@Trần Quốc Bảo câu 5 nè",
                "mentions": [{"uid": "u-2", "pos": 0, "len": 9, "type": 0}],
                "quote": {"senderName": "Trần Quốc Bảo", "text": "[Hình ảnh]"},
                "media": [],
            },
            "raw": {},
        }
    )
    storage.avatar_downloaded("https://s120-ava-talk.zadn.vn/u1.jpg", "c" * 64, paths.avatar_relative_path("c" * 64))
    storage.apply_event(
        {
            "eventId": "ev-ui-rx",
            "connectionId": "conn-1",
            "seq": 2,
            "eventType": "reaction",
            "accountId": "account-1",
            "normalized": {"messageId": "msg-ui-1", "senderId": "u-2", "icon": "❤️", "occurredAtMs": 1_700_000_001_000},
            "raw": {},
        }
    )

    view = ChatView(paths, storage, "account-1")
    view.set_theme("dark")
    view.resize(1100, 720)
    qtbot.addWidget(view)
    view.show()
    qtbot.waitUntil(lambda: any(label.text() == "❤️ 1" for label in view.findChildren(QLabel)), timeout=3000)
    assert "36 thành viên" in view.header_sub.text()
    labels = [label.text() for label in view.findChildren(QLabel)]
    assert any("❤️ 1" == text for text in labels)
    assert any("Phạm Tuấn Kiệt" == text for text in labels)

    # Verify medium-length text doesn't wrap prematurely when space is available
    from notistalker.ui.chat_view import BubbleTextLabel

    bubble_labels = view.findChildren(BubbleTextLabel)
    msg_lbl = next(lbl for lbl in bubble_labels if lbl._plain_text == "@Trần Quốc Bảo câu 5 nè")
    assert msg_lbl.sizeHint().width() >= msg_lbl.fontMetrics().horizontalAdvance("@Trần Quốc Bảo câu 5 nè")
    view.close()
    storage.close()


def test_connection_page_account_switcher_lists_saved_accounts(qtbot):
    page = ConnectionPage()
    qtbot.addWidget(page)
    page.set_accounts(
        [
            {"account_id": "a", "display_name": "Tài khoản A", "zalo_uid": "111", "has_session": True},
            {"account_id": "b", "display_name": "Tài khoản B", "zalo_uid": "222", "has_session": False},
        ],
        "a",
    )
    assert page.accounts_hint.text() == "2 tài khoản đã lưu trên máy"
    assert page.switch_button.isEnabled()

    menu = page._build_account_menu()
    try:
        actions = [action for action in menu.actions() if not action.isSeparator()]
        assert [action.text() for action in actions[:2]] == ["Tài khoản A • 111", "Tài khoản B • 222"]
        assert actions[0].isChecked()
        assert not actions[1].isChecked()
        assert actions[-1].text() == "Thêm tài khoản Zalo…"

        switched: list[str] = []
        page.accountSwitchRequested.connect(switched.append)
        actions[1].trigger()
        assert switched == ["b"]

        added: list[bool] = []
        page.addAccountRequested.connect(lambda: added.append(True))
        actions[-1].trigger()
        assert added == [True]
    finally:
        menu.deleteLater()

    page.set_accounts([{"account_id": "a", "display_name": "", "zalo_uid": "", "has_session": False}], "a")
    assert page.accounts_hint.text() == "1 tài khoản đã lưu trên máy"
    single_menu = page._build_account_menu()
    try:
        assert single_menu.actions()[0].text() == "Tài khoản mới (chưa đăng nhập)"
    finally:
        single_menu.deleteLater()
    page.deleteLater()
