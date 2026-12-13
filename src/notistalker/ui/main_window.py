from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPen, QRadialGradient, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QButtonGroup,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .ai_page import AiPage
from .connection_page import ConnectionPage
from .icons import AvatarWidget, StatusDot, brand_app_icon, render_icon, render_icon_pixmap
from .remote_page import RemotePage
from .settings_page import SettingsPage
from .style import build_stylesheet, get_palette


SIDEBAR_EXPANDED_WIDTH = 248
SIDEBAR_COLLAPSED_WIDTH = 74
SIDEBAR_ANIMATION_DURATION = 180
SIDEBAR_COMPACT_HEIGHT = 680


STATUS_DOT_COLORS = {
    "online": "#22C55E",
    "listening": "#22C55E",
    "starting": "#3B82F6",
    "restoring": "#3B82F6",
    "connecting": "#3B82F6",
    "authenticating": "#3B82F6",
    "qr_pending": "#F59E0B",
    "qr_wait": "#F59E0B",
    "qr_scanned": "#3B82F6",
    "reconnecting": "#F59E0B",
    "needs_qr": "#F59E0B",
    "fatal": "#EF4444",
    "archive_error": "#EF4444",
    "stopped": "#64748B",
    "stopping": "#64748B",
    "logged_out": "#64748B",
}


class _SidebarElidedLabel(QLabel):
    """Single-line elided label whose text() remains exact while never stretching the sidebar."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(min(180, fm.horizontalAdvance(self.text()) + 4), fm.height() + 2)

    def minimumSizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(0, fm.height() + 2)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setFont(self.font())
        fm = self.fontMetrics()
        elided = fm.elidedText(self.text(), Qt.ElideRight, max(0, self.width()))
        self.style().drawItemText(
            painter,
            self.rect(),
            int(self.alignment() | Qt.AlignVCenter),
            self.palette(),
            self.isEnabled(),
            elided,
            self.foregroundRole(),
        )


class SidebarFrame(QFrame):
    """Dark navigation surface with the approved gradient and blue ambient glow."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self._theme = "light"
        self.set_theme("light")

    def sizeHint(self) -> QSize:
        return QSize(SIDEBAR_EXPANDED_WIDTH, 520)

    def minimumSizeHint(self) -> QSize:
        return QSize(SIDEBAR_COLLAPSED_WIDTH, 0)

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect())

        gradient = QLinearGradient(QPointF(0, 0), QPointF(0, self.height()))
        if self._theme == "dark":
            gradient.setColorAt(0.0, QColor("#090C12"))
            gradient.setColorAt(1.0, QColor("#0D111A"))
            glow = QRadialGradient(QPointF(self.width() * 0.12, self.height() * 0.24), max(1.0, self.width()))
            glow.setColorAt(0.0, QColor(37, 99, 235, 25))
            glow.setColorAt(0.62, QColor(37, 99, 235, 8))
            glow.setColorAt(1.0, QColor(37, 99, 235, 0))
        else:
            gradient.setColorAt(0.0, QColor("#0B1120"))
            gradient.setColorAt(0.52, QColor("#0F172A"))
            gradient.setColorAt(1.0, QColor("#111C33"))
            glow = QRadialGradient(QPointF(self.width() * 0.12, self.height() * 0.24), max(1.0, self.width()))
            glow.setColorAt(0.0, QColor(37, 99, 235, 34))
            glow.setColorAt(0.62, QColor(37, 99, 235, 11))
            glow.setColorAt(1.0, QColor(37, 99, 235, 0))

        painter.fillRect(rect, gradient)
        painter.fillRect(rect, glow)
        painter.setPen(QPen(QColor(255, 255, 255, 18), 1))
        painter.drawLine(QPointF(0, 0.5), QPointF(self.width(), 0.5))
        painter.setPen(QPen(QColor(40, 53, 78, 225), 1))
        painter.drawLine(QPointF(self.width() - 0.5, 0), QPointF(self.width() - 0.5, self.height()))


class SidebarNavButton(QPushButton):
    """Checkable navigation item painted as a pill, accent bar and unread badge."""

    def __init__(self, text: str, icon_name: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._label = text.strip()
        self._icon_name = icon_name
        self._collapsed = False
        self._unread_count = 0
        self._messages_count = 0
        self._compact = False
        self.setObjectName("SidebarNavButton")
        self.setText(self._label)
        self.setAccessibleName(self._label)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(40)
        self.setIconSize(QSize(18, 18))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.set_theme("light")
        self.toggled.connect(self._on_toggled)

    @property
    def unread_count(self) -> int:
        return self._unread_count

    def set_compact(self, compact: bool) -> None:
        compact = bool(compact)
        if compact != self._compact:
            self._compact = compact
            self.setFixedHeight(36 if compact else 40)
            self.updateGeometry()
            self.update()

    def sizeHint(self) -> QSize:
        h = 36 if self._compact else 40
        return QSize(190 if not self._collapsed else 42, h)

    def minimumSizeHint(self) -> QSize:
        return QSize(42, 36 if self._compact else 40)

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        self._refresh_icon()

    def set_collapsed(self, collapsed: bool) -> None:
        collapsed = bool(collapsed)
        if collapsed != self._collapsed:
            self._collapsed = collapsed
            self._refresh_tooltip()
            self.updateGeometry()
            self.update()

    def set_unread_count(self, count: int, messages_count: int = 0) -> None:
        self._unread_count = max(0, int(count))
        self._messages_count = max(0, int(messages_count))
        self._refresh_tooltip()
        self.update()

    def _refresh_tooltip(self) -> None:
        if not self._collapsed:
            self.setToolTip("")
            return
        lines = [self._label]
        if self._messages_count:
            lines.append(f"{self._messages_count} tin nhắn đã lưu")
        if self._unread_count:
            lines.append(f"{self._unread_count} tin nhắn mới chưa đọc")
        self.setToolTip("\n".join(lines))

    def _refresh_icon(self) -> None:
        palette = get_palette(self._theme)
        color = palette["text_sidebar"] if self.isChecked() or self.underMouse() else palette["text_sidebar_muted"]
        self.setIcon(render_icon(self._icon_name, color, size=18))

    def _on_toggled(self, _checked: bool) -> None:
        self._refresh_icon()
        self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._refresh_icon()
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._refresh_icon()
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        palette = get_palette(self._theme)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        if self.isChecked() or self.underMouse():
            if self.isChecked():
                accent = QColor(palette["accent"])
                accent.setAlpha(44)
                fill = accent
            else:
                fill = QColor(255, 255, 255, 13)
            painter.setPen(Qt.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), 10, 10)

        if self.isChecked():
            bar_h = max(14.0, self.height() - 18.0)
            bar_y = (self.height() - bar_h) / 2.0
            bar = QLinearGradient(QPointF(3, bar_y), QPointF(6.5, bar_y + bar_h))
            bar.setColorAt(0.0, QColor("#60A5FA"))
            bar.setColorAt(0.5, QColor(palette["accent"]))
            bar.setColorAt(1.0, QColor("#38BDF8"))
            painter.setBrush(bar)
            painter.drawRoundedRect(QRectF(3, bar_y, 3.5, bar_h), 1.75, 1.75)

        icon_x = (self.width() - 18) / 2.0 if self._collapsed else 13
        icon_y = (self.height() - 18) / 2.0
        pixmap = self.icon().pixmap(QSize(18, 18))
        if not pixmap.isNull():
            painter.drawPixmap(QRectF(icon_x, icon_y, 18, 18), pixmap, QRectF(pixmap.rect()))

        text_color = QColor(palette["text_sidebar"] if self.isChecked() or self.underMouse() else palette["text_sidebar_muted"])
        if not self._collapsed:
            font = self.font()
            font.setWeight(QFont.Bold if self.isChecked() else QFont.Normal)
            painter.setFont(font)
            metrics = QFontMetrics(font)

            badge_font = QFont(self.font())
            badge_font.setPixelSize(11)
            badge_font.setWeight(QFont.Bold)
            try:
                badge_font.setFeature(QFont.Tag("tnum"), 1)
            except (AttributeError, TypeError, ValueError):
                pass
            badge_metrics = QFontMetrics(badge_font)

            text_x = 40.0
            badge_width = 0.0
            badge_text = ""
            if self._unread_count:
                badge_text = "99+" if self._unread_count > 99 else str(self._unread_count)
                badge_width = max(21.0, badge_metrics.horizontalAdvance(badge_text) + 12.0)
            text_right = self.width() - 10 - (badge_width + 7 if badge_width else 0)
            text_width = max(0.0, text_right - text_x)
            painter.setPen(text_color)
            painter.drawText(
                QRectF(text_x, 0, text_width, self.height()),
                Qt.AlignLeft | Qt.AlignVCenter,
                metrics.elidedText(self._label, Qt.ElideRight, int(text_width)),
            )
            if self._unread_count:
                badge_x = self.width() - 10 - badge_width
                badge_y = (self.height() - 20) / 2.0
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(palette["unread_dot"]))
                painter.drawRoundedRect(QRectF(badge_x, badge_y, badge_width, 20), 10, 10)
                painter.setFont(badge_font)
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(
                    QRectF(badge_x, badge_y, badge_width, 20),
                    Qt.AlignCenter,
                    badge_text,
                )
        elif self._unread_count:
            dot_x = self.width() / 2.0 + 11
            dot_y = self.height() / 2.0 - 11
            painter.setPen(QColor(255, 255, 255, 160))
            painter.setBrush(QColor(palette["unread_dot"]))
            painter.drawEllipse(QPointF(dot_x, dot_y), 4.5, 4.5)

        if self.hasFocus():
            focus = QColor(palette["accent"])
            focus.setAlpha(185)
            painter.setPen(QPen(focus, 1.5))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), 10, 10)


class SidebarStatusCard(QFrame):
    """Translucent unified connection & account card with restrained glass highlight."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("SidebarStatus")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor(148, 163, 184, 42), 1))
        painter.setBrush(QColor(255, 255, 255, 13))
        painter.drawRoundedRect(rect, 12, 12)
        painter.setPen(QPen(QColor(255, 255, 255, 24), 1))
        painter.drawLine(QPointF(15, 1.5), QPointF(max(15, self.width() - 15), 1.5))


class ToastBanner(QFrame):
    """Non-modal toast with a fading surface and a soft outer shadow."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("ToastHost")
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.hide()

        host_layout = QHBoxLayout(self)
        host_layout.setContentsMargins(18, 10, 18, 20)
        host_layout.setSpacing(0)
        self._surface = QFrame(self)
        self._surface.setObjectName("ToastBanner")
        host_layout.addWidget(self._surface)

        self._shadow_effect = QGraphicsDropShadowEffect(self)
        self._shadow_effect.setBlurRadius(18)
        self._shadow_effect.setOffset(0, 3)
        self._shadow_effect.setColor(QColor(0, 0, 0, 0))
        self.setGraphicsEffect(self._shadow_effect)

        layout = QHBoxLayout(self._surface)
        layout.setContentsMargins(12, 9, 14, 9)
        layout.setSpacing(8)
        self.icon_label = QLabel(self._surface)
        self.text_label = QLabel(self._surface)
        self.text_label.setObjectName("ToastText")
        self.text_label.setTextFormat(Qt.PlainText)
        self.text_label.setWordWrap(True)
        layout.addWidget(self.icon_label)
        layout.addWidget(self.text_label, 1)

        self._opacity_effect = QGraphicsOpacityEffect(self._surface)
        self._opacity_effect.setOpacity(0.0)
        self._surface.setGraphicsEffect(self._opacity_effect)
        self._fade_in = QPropertyAnimation(self._opacity_effect, b"opacity", self)
        self._fade_in.setDuration(180)
        self._fade_in.setStartValue(0.0)
        self._fade_in.setEndValue(1.0)
        self._fade_in.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_out = QPropertyAnimation(self._opacity_effect, b"opacity", self)
        self._fade_out.setDuration(180)
        self._fade_out.setStartValue(1.0)
        self._fade_out.setEndValue(0.0)
        self._fade_out.setEasingCurve(QEasingCurve.Type.InCubic)
        self._fade_out.finished.connect(self._on_fade_out_finished)
        self._fade_in.valueChanged.connect(self._update_shadow)
        self._fade_out.valueChanged.connect(self._update_shadow)
        self._closing = False

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.fade_out)

    def _update_shadow(self, opacity: float) -> None:
        alpha = int(18 * max(0.0, min(1.0, float(opacity))))
        self._shadow_effect.setColor(QColor(0, 0, 0, alpha))

    def show_message(self, text: str, kind: str = "info", duration_ms: int = 3500) -> None:
        icon_name = "alert" if kind in {"warning", "error"} else "check"
        color = "#F59E0B" if kind == "warning" else "#EF4444" if kind == "error" else "#22C55E"
        self._timer.stop()
        self._fade_out.stop()
        self._fade_in.stop()
        self._closing = False
        self.icon_label.setPixmap(render_icon_pixmap(icon_name, color, size=16))
        self.text_label.setText(text)
        current_opacity = float(self._opacity_effect.opacity())
        self.adjustSize()
        self.show()
        self.raise_()
        self._reposition()
        self._fade_in.setStartValue(current_opacity)
        self._fade_in.start()
        self._timer.start(max(0, int(duration_ms)))

    def fade_out(self) -> None:
        if not self.isVisible() or self._closing:
            return
        self._closing = True
        self._fade_in.stop()
        self._fade_out.setStartValue(float(self._opacity_effect.opacity()))
        self._fade_out.start()

    def _on_fade_out_finished(self) -> None:
        if not self._closing:
            return
        self.hide()
        self._opacity_effect.setOpacity(0.0)
        self._update_shadow(0.0)

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if not parent:
            return
        max_w = min(420, max(240, parent.width() - 40))
        self.setMaximumWidth(max_w)
        self.adjustSize()
        x = max(16, parent.width() - self.width() - 20)
        y = 20
        self.move(x, y)


class MainWindow(QMainWindow):
    themeChanged = Signal(str)
    windowActivated = Signal()

    def __init__(self, paths: object, chat_view: QWidget, theme: str = "light"):
        super().__init__()
        self._theme = "dark" if theme == "dark" else "light"
        self._applied_stylesheet_theme: str | None = None
        self._brand_icon_normal = brand_app_icon(has_unread=False)
        self._brand_icon_unread = brand_app_icon(has_unread=True)
        self._brand_pixmap_normal = render_icon_pixmap("brand", "#FFFFFF", size=38, has_unread=False)
        self._brand_pixmap_unread = render_icon_pixmap("brand", "#FFFFFF", size=38, has_unread=True)
        self._has_unread_icon: bool | None = None
        self._status_state = "stopped"
        self._status_text = "Chưa kết nối"
        self._account_name = ""
        self._account_uid = ""

        # Native window/taskbar icons are assigned once. Unread updates only
        # repaint the in-app brand badge so Windows does not flash the titlebar.
        self._native_window_icon = self._brand_icon_normal
        self.setWindowIcon(self._native_window_icon)
        app = QApplication.instance()
        if app is not None:
            app.setWindowIcon(self._native_window_icon)

        self._windows_notifications_enabled = False
        self.tray_icon = QSystemTrayIcon(self)
        self.tray_icon.setIcon(self._native_window_icon)
        self.tray_icon.setToolTip("Notistalker")
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.messageClicked.connect(self._show_from_notification)

        self.setWindowTitle("Notistalker")
        self.resize(1260, 830)
        self.setMinimumSize(940, 640)

        self.connection_page = ConnectionPage()
        self.chat_view = chat_view
        self.settings_page = SettingsPage(paths)
        self.remote_page = RemotePage()
        self.ai_page = AiPage()

        self.stack = QStackedWidget()
        self.stack.addWidget(self.connection_page)
        self.stack.addWidget(self.chat_view)
        self.stack.addWidget(self.settings_page)
        self.stack.addWidget(self.remote_page)
        self.stack.addWidget(self.ai_page)

        self.sidebar = SidebarFrame()
        self.sidebar.setFixedWidth(SIDEBAR_EXPANDED_WIDTH)
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setSizeConstraint(QLayout.SetNoConstraint)
        sidebar_layout.setContentsMargins(12, 16, 12, 12)
        sidebar_layout.setSpacing(5)

        self.brand_row = QHBoxLayout()
        self.brand_row.setSpacing(10)
        self.brand_icon_label = QLabel(self.sidebar)
        self.brand_icon_label.setFixedSize(38, 38)
        self.brand_icon_label.setPixmap(self._brand_pixmap_normal)
        self.brand_title = _SidebarElidedLabel("Notistalker", self.sidebar)
        self.brand_title.setObjectName("BrandTitle")
        self.brand_sub = _SidebarElidedLabel("Lưu trữ Zalo cục bộ", self.sidebar)
        self.brand_sub.setObjectName("BrandSub")
        brand_text = QVBoxLayout()
        brand_text.setSpacing(1)
        brand_text.addWidget(self.brand_title)
        brand_text.addWidget(self.brand_sub)
        self.collapse_button = QPushButton(self.sidebar)
        self.collapse_button.setObjectName("SidebarCollapseButton")
        self.collapse_button.setFixedSize(28, 28)
        self.collapse_button.setIconSize(QSize(16, 16))
        self.collapse_button.setCursor(Qt.PointingHandCursor)
        self.collapse_button.clicked.connect(self.toggle_sidebar)
        self.brand_row.addWidget(self.brand_icon_label)
        self.brand_row.addLayout(brand_text, 1)
        self.brand_row.addWidget(self.collapse_button)
        sidebar_layout.addLayout(self.brand_row)

        self.brand_security_host = QWidget(self.sidebar)
        brand_security_row = QHBoxLayout(self.brand_security_host)
        brand_security_row.setContentsMargins(48, 0, 0, 2)
        brand_security_row.setSpacing(0)
        self.brand_security_label = QLabel("E2EE • LOCAL", self.brand_security_host)
        self.brand_security_label.setObjectName("SidebarStatusPill")
        self.brand_security_label.setAlignment(Qt.AlignCenter)
        self.brand_security_label.setFixedHeight(20)
        self.brand_security_label.setToolTip("AES-256-GCM • DPAPI • lưu trữ cục bộ")
        brand_security_row.addWidget(self.brand_security_label)
        brand_security_row.addStretch(1)
        sidebar_layout.addWidget(self.brand_security_host)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)

        self.nav_connect = self._make_nav_button("Kết nối Zalo", "plug")
        self.nav_chat = self._make_nav_button("Tin nhắn đã lưu", "chat")
        self.nav_settings = self._make_nav_button("Cài đặt & Lưu trữ", "settings")
        self.nav_remote = self._make_nav_button("Điện thoại", "phone")
        self.nav_ai = self._make_nav_button("Trợ lý AI", "ai")

        # Keep the legacy label API, but let the custom nav painter own the
        # visible badge so the same count also works in the collapsed rail.
        self.recall_badge = QLabel(self.nav_chat)
        self.recall_badge.setObjectName("SidebarBadge")
        self.recall_badge.setAlignment(Qt.AlignCenter)
        self.recall_badge.setFixedHeight(20)
        self.recall_badge.setMinimumWidth(20)
        self.recall_badge.hide()

        self.workspace_group_label = QLabel("KHÔNG GIAN", self.sidebar)
        self.workspace_group_label.setObjectName("SidebarGroupLabel")
        self.system_group_label = QLabel("HỆ THỐNG", self.sidebar)
        self.system_group_label.setObjectName("SidebarGroupLabel")
        self._group_separator = QFrame(self.sidebar)
        self._group_separator.setObjectName("SidebarGroupSeparator")

        sidebar_layout.addWidget(self.workspace_group_label)
        for idx, button in enumerate((self.nav_connect, self.nav_chat)):
            self.nav_group.addButton(button, idx)
            sidebar_layout.addWidget(button)
        sidebar_layout.addWidget(self._group_separator)
        sidebar_layout.addWidget(self.system_group_label)
        for idx, button in enumerate((self.nav_settings, self.nav_remote, self.nav_ai), start=2):
            self.nav_group.addButton(button, idx)
            sidebar_layout.addWidget(button)
        self.nav_connect.setChecked(True)
        self.nav_group.idClicked.connect(self.select_page)

        sidebar_layout.addStretch(1)

        self.status_card = SidebarStatusCard(self.sidebar)
        status_layout = QVBoxLayout(self.status_card)
        status_layout.setContentsMargins(11, 9, 11, 9)
        status_layout.setSpacing(6)
        self.status_top = QHBoxLayout()
        self.status_top.setSpacing(7)
        self.status_dot = StatusDot(10)
        self.status_label = _SidebarElidedLabel("Chưa kết nối", self.status_card)
        self.status_label.setObjectName("SidebarStatusTitle")
        self.status_pill = QLabel("OFF", self.status_card)
        self.status_pill.setObjectName("SidebarStatusPill")
        self.status_pill.setAlignment(Qt.AlignCenter)
        self.status_top.addWidget(self.status_dot)
        self.status_top.addWidget(self.status_label, 1)
        self.status_top.addWidget(self.status_pill)

        self.status_divider = QFrame(self.status_card)
        self.status_divider.setObjectName("SidebarStatusDivider")

        self.account_row = QHBoxLayout()
        self.account_row.setSpacing(8)
        self.account_avatar = AvatarWidget(30)
        self.account_avatar.set_identity("Zalo", "zalo")
        self.account_name_label = _SidebarElidedLabel("Chưa đăng nhập", self.status_card)
        self.account_name_label.setObjectName("SidebarStatusTitle")
        self.account_uid_label = _SidebarElidedLabel("Chưa đăng nhập tài khoản", self.status_card)
        self.account_uid_label.setObjectName("SidebarStatusSub")
        self.account_sub_label = QLabel("Chưa đăng nhập tài khoản", self.status_card)
        self.account_sub_label.setObjectName("SidebarStatusSub")
        self.account_sub_label.setTextFormat(Qt.PlainText)
        self.account_sub_label.hide()
        account_text = QVBoxLayout()
        account_text.setSpacing(1)
        account_text.addWidget(self.account_name_label)
        account_text.addWidget(self.account_uid_label)
        account_text.addWidget(self.account_sub_label)
        self.account_row.addWidget(self.account_avatar)
        self.account_row.addLayout(account_text, 1)
        status_layout.addLayout(self.status_top)
        status_layout.addWidget(self.status_divider)
        status_layout.addLayout(self.account_row)
        self.security_label = _SidebarElidedLabel("AES-256-GCM • DPAPI", self.status_card)
        self.security_label.setObjectName("SidebarSecurity")
        self.security_label.setToolTip("Mã hóa AES-256-GCM • khóa bảo vệ bằng DPAPI • lưu trữ cục bộ")
        status_layout.addWidget(self.security_label)
        sidebar_layout.addWidget(self.status_card)

        # The old button remains a working, hidden compatibility API. The
        # visible control is an exclusive Sáng/Tối segmented switcher.
        self.theme_button = QPushButton(self.sidebar)
        self.theme_button.setObjectName("ThemeButton")
        self.theme_button.setCursor(Qt.PointingHandCursor)
        self.theme_button.setIconSize(QSize(16, 16))
        self.theme_button.clicked.connect(self.toggle_theme)
        self.theme_button.hide()

        self.theme_segment_light = QPushButton("Sáng", self.sidebar)
        self.theme_segment_light.setObjectName("ThemeSegment")
        self.theme_segment_dark = QPushButton("Tối", self.sidebar)
        self.theme_segment_dark.setObjectName("ThemeSegment")
        self.theme_segments = (self.theme_segment_light, self.theme_segment_dark)
        self.theme_group = QButtonGroup(self)
        self.theme_group.setExclusive(True)
        for index, button in enumerate(self.theme_segments):
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setFixedHeight(30)
            button.setIconSize(QSize(15, 15))
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self.theme_group.addButton(button, index)
        self.theme_segment_light.clicked.connect(lambda _checked=False: self._select_theme("light"))
        self.theme_segment_dark.clicked.connect(lambda _checked=False: self._select_theme("dark"))
        self.theme_layout = QHBoxLayout()
        self.theme_layout.setContentsMargins(0, 0, 0, 0)
        self.theme_layout.setSpacing(4)
        self.theme_layout.addWidget(self.theme_segment_light, 1)
        self.theme_layout.addWidget(self.theme_segment_dark, 1)
        sidebar_layout.addLayout(self.theme_layout)

        self._sidebar_collapsed = False
        self._sidebar_target_collapsed = False
        self._sidebar_animation = QPropertyAnimation(self.sidebar, b"maximumWidth", self)
        self._sidebar_animation.setDuration(SIDEBAR_ANIMATION_DURATION)
        self._sidebar_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._sidebar_animation.finished.connect(self._on_sidebar_animation_finished)

        root = QWidget()
        root.setObjectName("RootCanvas")
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self.sidebar)
        root_layout.addWidget(self.stack, 1)

        self.setCentralWidget(root)
        self.toast = ToastBanner(root)
        self.statusBar().hide()

        self.connection_page.openChatsRequested.connect(lambda: self.select_page(1))
        self.collapse_shortcut = QShortcut("Ctrl+B", self)
        self.collapse_shortcut.setContext(Qt.WindowShortcut)
        self.collapse_shortcut.activated.connect(self.toggle_sidebar)
        self.navigation_shortcuts: dict[int, QShortcut] = {}
        for index in range(5):
            shortcut = QShortcut(f"Ctrl+{index + 1}", self)
            shortcut.setContext(Qt.WindowShortcut)
            shortcut.activated.connect(lambda page_index=index: self.select_page(page_index))
            self.navigation_shortcuts[index] = shortcut

        self.set_status("stopped", "Chưa kết nối")
        self.set_unread_indicator(False)
        self._set_sidebar_collapsed(False)
        self.apply_theme(self._theme)

    def _make_nav_button(self, text: str, icon_name: str) -> SidebarNavButton:
        return SidebarNavButton(text, icon_name, self.sidebar)

    def select_page(self, index: int) -> None:
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            button = self.nav_group.button(index)
            if button and not button.isChecked():
                button.setChecked(True)
            if index == 1:
                on_page_shown = getattr(self.chat_view, "on_page_shown", None)
                if callable(on_page_shown):
                    on_page_shown()

    def toggle_sidebar(self) -> None:
        target_collapsed = not self._sidebar_target_collapsed
        self._sidebar_target_collapsed = target_collapsed
        self._sidebar_animation.stop()
        start_width = self.sidebar.width()
        self.sidebar.setMinimumWidth(SIDEBAR_COLLAPSED_WIDTH)
        self.sidebar.setMaximumWidth(SIDEBAR_EXPANDED_WIDTH)
        self._set_sidebar_collapsed(target_collapsed)
        self._sidebar_animation.setStartValue(start_width)
        self._sidebar_animation.setEndValue(SIDEBAR_COLLAPSED_WIDTH if target_collapsed else SIDEBAR_EXPANDED_WIDTH)
        self._update_collapse_button()
        self._sidebar_animation.start()

    def _on_sidebar_animation_finished(self) -> None:
        width = SIDEBAR_COLLAPSED_WIDTH if self._sidebar_target_collapsed else SIDEBAR_EXPANDED_WIDTH
        self.sidebar.setFixedWidth(width)
        self._set_sidebar_collapsed(self._sidebar_target_collapsed)
        self.sidebar.updateGeometry()

    def _update_sidebar_density(self) -> None:
        collapsed = self._sidebar_collapsed
        compact = self.height() <= SIDEBAR_COMPACT_HEIGHT
        sidebar_layout = self.sidebar.layout()
        if sidebar_layout is not None:
            sidebar_layout.setContentsMargins(
                10 if collapsed else 12,
                12 if (collapsed or compact) else 16,
                10 if collapsed else 12,
                10 if (collapsed or compact) else 12,
            )
            sidebar_layout.setSpacing(3 if compact else 5)

        nav_buttons = (self.nav_connect, self.nav_chat, self.nav_settings, self.nav_remote, self.nav_ai)
        for button in nav_buttons:
            button.set_compact(compact or collapsed)

        status_layout = self.status_card.layout()
        if status_layout is not None:
            if collapsed:
                status_layout.setContentsMargins(6, 7, 6, 7)
                status_layout.setSpacing(5)
            elif compact:
                status_layout.setContentsMargins(10, 7, 10, 7)
                status_layout.setSpacing(4)
            else:
                status_layout.setContentsMargins(11, 9, 11, 9)
                status_layout.setSpacing(6)

        theme_height = 28 if (collapsed and compact) else (28 if compact else 30)
        for button in self.theme_segments:
            button.setFixedHeight(theme_height)

        if collapsed:
            for widget in (
                self.brand_title,
                self.brand_sub,
                self.brand_security_host,
                self.brand_security_label,
                self.workspace_group_label,
                self.system_group_label,
                self._group_separator,
                self.status_label,
                self.status_pill,
                self.status_divider,
                self.account_name_label,
                self.account_uid_label,
                self.security_label,
            ):
                widget.hide()
        else:
            self.brand_title.show()
            self.status_label.show()
            self.status_pill.show()
            self.status_divider.show()
            self.account_name_label.show()
            self._group_separator.show()

            show_secondary = not compact
            self.brand_sub.setVisible(show_secondary)
            self.brand_security_host.setVisible(show_secondary)
            self.brand_security_label.setVisible(show_secondary)
            self.account_uid_label.setVisible(show_secondary)
            self.security_label.setVisible(show_secondary)
            self.workspace_group_label.setVisible(True)
            self.system_group_label.setVisible(True)

            if sidebar_layout is not None and self.sidebar.height() > 0:
                if sidebar_layout.minimumSize().height() > self.sidebar.height():
                    self.workspace_group_label.hide()
                    self.system_group_label.hide()
                if sidebar_layout.minimumSize().height() > self.sidebar.height():
                    self.status_divider.hide()

        self.account_sub_label.hide()
        if sidebar_layout is not None:
            sidebar_layout.update()

    def _set_sidebar_collapsed(self, collapsed: bool) -> None:
        self._sidebar_collapsed = bool(collapsed)
        for button in (self.nav_connect, self.nav_chat, self.nav_settings, self.nav_remote, self.nav_ai):
            button.set_collapsed(self._sidebar_collapsed)

        self.brand_row.setDirection(
            QBoxLayout.Direction.TopToBottom if self._sidebar_collapsed else QBoxLayout.Direction.LeftToRight
        )
        self.brand_row.setSpacing(6 if self._sidebar_collapsed else 10)
        self.brand_row.setAlignment(
            self.brand_icon_label, Qt.AlignHCenter if self._sidebar_collapsed else Qt.AlignVCenter
        )
        self.brand_row.setAlignment(
            self.collapse_button, Qt.AlignHCenter if self._sidebar_collapsed else Qt.AlignVCenter
        )
        self.status_top.setAlignment(Qt.AlignHCenter if self._sidebar_collapsed else Qt.AlignVCenter)
        self.account_row.setAlignment(Qt.AlignHCenter if self._sidebar_collapsed else Qt.AlignVCenter)

        self.theme_layout.setDirection(
            QBoxLayout.Direction.TopToBottom if self._sidebar_collapsed else QBoxLayout.Direction.LeftToRight
        )
        for button, label in zip(self.theme_segments, ("Sáng", "Tối")):
            button.setText("" if self._sidebar_collapsed else label)
            button.setToolTip(label)
        self._update_sidebar_density()
        self._update_collapse_button()
        self.sidebar.updateGeometry()
        self.sidebar.update()

    def _update_collapse_button(self) -> None:
        collapsed = self._sidebar_target_collapsed
        self.collapse_button.setIcon(
            render_icon("sidebar_expand" if collapsed else "sidebar_collapse", "#94A3B8", size=16)
        )
        self.collapse_button.setToolTip("Mở rộng thanh bên (Ctrl+B)" if collapsed else "Thu gọn thanh bên (Ctrl+B)")

    def _refresh_status_card_tooltip(self) -> None:
        parts = [f"Trạng thái: {self._status_text or self._status_state}"]
        if self._account_name:
            parts.append(f"Tài khoản: {self._account_name}")
        if self._account_uid:
            parts.append(f"UID: {self._account_uid}")
        parts.append("Mã hóa cục bộ: AES-256-GCM • DPAPI")
        self.status_card.setToolTip("\n".join(parts))

    def set_unread_indicator(self, has_unread: bool) -> None:
        if self._has_unread_icon is has_unread:
            return
        self._has_unread_icon = has_unread
        self.brand_icon_label.setPixmap(self._brand_pixmap_unread if has_unread else self._brand_pixmap_normal)

    def set_status(self, state: str, message: str, account_name: str | None = None) -> None:
        normalized = str(state or "stopped").strip().lower()
        self._status_state = normalized
        self._status_text = message or state
        self.status_label.setText(self._status_text)
        self.status_label.setToolTip(self._status_text)
        self.status_dot.set_status("fatal" if normalized == "error" else normalized)
        if normalized in {"online", "listening"}:
            self.status_pill.setText("LIVE")
        elif normalized in {"stopped", "stopping", "logged_out", "offline", "disabled"}:
            self.status_pill.setText("OFF")
        else:
            self.status_pill.setText("RETRY")
        if account_name is not None:
            self._account_name = account_name or ""
            clean_name = account_name or "Chưa đăng nhập tài khoản"
            self.account_sub_label.setText(clean_name)
            self.account_name_label.setText(clean_name)
        self._refresh_status_card_tooltip()

    def set_account_name(self, name: str, uid: str = "", avatar_path: Path | None = None) -> None:
        clean_name = name.strip()
        clean_uid = uid.strip()
        self._account_name = clean_name
        self._account_uid = clean_uid
        self.account_avatar.set_identity(clean_name or clean_uid or "Zalo", clean_uid or clean_name or "zalo", avatar_path=avatar_path)
        if clean_name and clean_uid and clean_name != clean_uid:
            combined = f"{clean_name} • {clean_uid}"
        elif clean_name:
            combined = clean_name
        elif clean_uid:
            combined = f"UID: {clean_uid}"
        else:
            combined = "Chưa đăng nhập tài khoản"
        self.account_sub_label.setText(combined)
        self.account_sub_label.setToolTip(combined)
        self.account_avatar.setToolTip(combined)
        self.account_name_label.setText(clean_name or ("Tài khoản Zalo" if clean_uid else "Chưa đăng nhập"))
        self.account_name_label.setToolTip(combined)
        self.account_uid_label.setText(f"UID • {clean_uid}" if clean_uid else "Chưa đăng nhập tài khoản")
        self.account_uid_label.setToolTip(f"UID: {clean_uid}" if clean_uid else "Chưa đăng nhập tài khoản")
        self._refresh_status_card_tooltip()

    def set_badge_counts(self, messages_count: int, recalled_count: int, unread_count: int = 0) -> None:
        unread_count = max(0, int(unread_count))
        has_unread = unread_count > 0
        self.set_unread_indicator(has_unread)
        badge_name = "SidebarBadgeUnread" if has_unread else "SidebarBadge"
        if has_unread:
            text = "99+" if unread_count > 99 else str(unread_count)
            self.recall_badge.setText(text)
            self.recall_badge.setToolTip(f"{unread_count} tin nhắn mới chưa đọc • {messages_count} tin nhắn đã lưu")
        else:
            self.recall_badge.setText("")
            self.recall_badge.setToolTip(f"{messages_count} tin nhắn đã lưu")
        if self.recall_badge.objectName() != badge_name:
            self.recall_badge.setObjectName(badge_name)
            self.recall_badge.style().unpolish(self.recall_badge)
            self.recall_badge.style().polish(self.recall_badge)
        self.recall_badge.hide()
        self.nav_chat.set_unread_count(unread_count, messages_count)

    def show_toast(self, message: str, kind: str = "info") -> None:
        self.toast.show_message(message, kind=kind)

    def set_windows_notifications_enabled(self, enabled: bool) -> None:
        self._windows_notifications_enabled = bool(enabled)
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon.hide()
        elif self._windows_notifications_enabled:
            self.tray_icon.show()
        else:
            self.tray_icon.hide()

    def show_windows_notification(self, title: str, message: str) -> bool:
        if not self._windows_notifications_enabled or not QSystemTrayIcon.isSystemTrayAvailable():
            return False
        if not self.tray_icon.isVisible():
            self.tray_icon.show()
        self.tray_icon.showMessage(
            str(title or "Notistalker"),
            str(message or ""),
            QSystemTrayIcon.MessageIcon.Information,
            5000,
        )
        return True

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._show_from_notification()

    def _show_from_notification(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _select_theme(self, theme: str) -> None:
        normalized = "dark" if theme == "dark" else "light"
        if normalized == self._theme:
            return
        self.apply_theme(normalized)
        self.themeChanged.emit(normalized)

    def toggle_theme(self) -> None:
        self._select_theme("dark" if self._theme == "light" else "light")

    def _update_theme_controls(self) -> None:
        dark = self._theme == "dark"
        self.theme_segment_light.setChecked(not dark)
        self.theme_segment_dark.setChecked(dark)
        self.theme_segment_light.setIcon(render_icon("sun", "#FCD34D", size=15))
        self.theme_segment_dark.setIcon(render_icon("moon", "#94A3B8", size=15))
        self.theme_button.setText("  Chế độ sáng" if dark else "  Chế độ tối")
        self.theme_button.setIcon(render_icon("sun" if dark else "moon", "#FCD34D" if dark else "#94A3B8", size=16))
        self._update_collapse_button()

    def _apply_windows_dark_titlebar(self, dark: bool) -> bool:
        if sys.platform != "win32":
            return False
        try:
            hwnd = int(self.winId())
            dwmapi = ctypes.WinDLL("dwmapi")
            set_attribute = dwmapi.DwmSetWindowAttribute
            set_attribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
            set_attribute.restype = ctypes.c_long
            value = ctypes.c_uint(1 if dark else 0)
            for attribute in (20, 19):
                result = int(set_attribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)))
                if result >= 0:
                    return True
            return False
        except Exception:
            return False

    def replace_chat_view(self, chat_view: QWidget) -> QWidget:
        """Swap the saved-messages page in place and return the previous page."""
        previous = self.chat_view
        index = self.stack.indexOf(previous)
        if index < 0:
            index = 1
        if previous is not chat_view:
            self.stack.removeWidget(previous)
        self.chat_view = chat_view
        self.stack.insertWidget(index, chat_view)
        if hasattr(chat_view, "set_theme"):
            chat_view.set_theme(self._theme)
        return previous

    def apply_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        if self._applied_stylesheet_theme != self._theme:
            self.setStyleSheet(build_stylesheet(self._theme))
            self._applied_stylesheet_theme = self._theme
        self.sidebar.set_theme(self._theme)
        for button in (self.nav_connect, self.nav_chat, self.nav_settings, self.nav_remote, self.nav_ai):
            button.set_theme(self._theme)
        self._update_theme_controls()
        self._apply_windows_dark_titlebar(self._theme == "dark")
        if hasattr(self.chat_view, "set_theme"):
            self.chat_view.set_theme(self._theme)
        if hasattr(self.connection_page, "set_theme"):
            self.connection_page.set_theme(self._theme)
        if hasattr(self.settings_page, "set_theme"):
            self.settings_page.set_theme(self._theme)
        if hasattr(self.remote_page, "set_theme"):
            self.remote_page.set_theme(self._theme)
        if hasattr(self.ai_page, "set_theme"):
            self.ai_page.set_theme(self._theme)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and self.isActiveWindow():
            self.windowActivated.emit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_sidebar_density()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_sidebar_density()
        if self.toast.isVisible():
            self.toast._reposition()
