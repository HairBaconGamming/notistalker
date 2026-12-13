from __future__ import annotations

from PySide6.QtWidgets import QSystemTrayIcon

from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage
from notistalker.ui.chat_view import ChatView
from notistalker.ui.main_window import MainWindow


def test_windows_notifications_are_opt_in(qtbot, tmp_path, monkeypatch):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    chat = ChatView(paths, storage, "account-1")
    window = MainWindow(paths, chat)
    qtbot.addWidget(window)
    shown = []
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    monkeypatch.setattr(QSystemTrayIcon, "showMessage", lambda self, *args: shown.append(args))
    monkeypatch.setattr(QSystemTrayIcon, "show", lambda self: None)
    monkeypatch.setattr(QSystemTrayIcon, "hide", lambda self: None)
    monkeypatch.setattr(QSystemTrayIcon, "isVisible", lambda self: True)

    assert window.show_windows_notification("Cảnh báo", "Deadline") is False
    assert shown == []
    window.set_windows_notifications_enabled(True)
    assert window.show_windows_notification("Cảnh báo", "Deadline") is True
    assert shown and shown[0][0] == "Cảnh báo"
    window.set_windows_notifications_enabled(False)
    assert window.show_windows_notification("Cảnh báo", "Deadline") is False
    window.close()
    storage.close()
