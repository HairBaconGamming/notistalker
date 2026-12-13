from __future__ import annotations

import time

from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage
from notistalker.ui.chat_view import ChatView
from notistalker.ui.main_window import MainWindow
from notistalker.ui.remote_page import RemotePage


def test_remote_page_qr_devices_and_status(qtbot, tmp_path):
    page = RemotePage()
    qtbot.addWidget(page)
    page.set_status("online", "Điện thoại có thể quét mã QR để kết nối.")
    assert page.enable_button.isEnabled() is False
    assert page.disable_button.isEnabled() is True
    assert page.qr_frame.is_waiting

    page.set_pairing("https://example.trycloudflare.com/r/test/#pair=one-time-token", time.time() + 60)
    assert not page.qr_label.pixmap().isNull()
    assert page.qr_frame.is_waiting
    assert page.refresh_button.isEnabled()
    assert "#pair=" not in page.link_edit.text()
    minutes, seconds = map(int, page.expiry_label.text().rsplit(" ", 1)[-1].split(":"))
    assert 0 <= minutes * 60 + seconds <= 60

    page.set_devices([{"id": "dev_test", "name": "Điện thoại Android", "createdAt": 1_700_000_000_000}])
    assert page.device_count.text() == "1 thiết bị"
    assert page.revoke_button.isEnabled()
    assert not page.empty_devices.isVisible()

    page.clear_pairing()
    assert page.qr_label.pixmap().isNull()
    assert not page.qr_frame.is_waiting
    assert page.refresh_button.isEnabled() is False
    page.close()


def test_remote_device_icons_and_connection_badges(qtbot):
    page = RemotePage()
    qtbot.addWidget(page)
    now_ms = int(time.time() * 1000)
    page.set_devices(
        [
            {"id": "android", "name": "Điện thoại Android", "lastSeenAt": now_ms},
            {"id": "iphone", "name": "iPhone / iPad", "lastSeenAt": now_ms - 10 * 60 * 1000},
            {"id": "desktop", "name": "Máy tính Windows", "status": "connected"},
            {"id": "unknown", "name": "Điện thoại", "createdAt": now_ms},
        ]
    )
    assert page._device_icon_names == ["android", "iphone", "desktop", "phone"]
    assert [label.text() for label in page._device_status_labels] == [
        "Đang hoạt động",
        "Ngoại tuyến",
        "Đang hoạt động",
        "Chưa hoạt động",
    ]
    assert [label.objectName() for label in page._device_status_labels] == [
        "BadgeSuccess",
        "BadgeNeutral",
        "BadgeSuccess",
        "BadgeNeutral",
    ]
    assert page._device_icon_labels[0].property("deviceIcon") == "android"
    light_icon_key = page._device_icon_labels[0].pixmap().cacheKey()
    assert not page._device_icon_labels[0].pixmap().isNull()

    page.set_theme("dark")
    assert page._device_icon_labels[0].pixmap().cacheKey() != light_icon_key
    assert page.qr_frame._theme == "dark"
    page.close()


def test_main_window_has_remote_navigation(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    storage.ensure_account("account-1")
    chat = ChatView(paths, storage, "account-1")
    window = MainWindow(paths, chat)
    qtbot.addWidget(window)
    window.show()
    assert window.stack.count() == 5
    window.select_page(3)
    assert window.stack.currentWidget() is window.remote_page
    assert window.nav_remote.isChecked()
    window.close()
    storage.close()
