from __future__ import annotations

import io
import re
import time
from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .icons import QRCodeFrame, make_badge_label, render_icon, render_icon_pixmap
from .style import get_palette


def _timestamp_ms(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _format_datetime(ms: int) -> str:
    if ms <= 0:
        return "Chưa ghi nhận"
    try:
        return datetime.fromtimestamp(ms / 1000.0).strftime("%d/%m/%Y %H:%M")
    except (OSError, OverflowError, ValueError):
        return "Chưa ghi nhận"


_DEVICE_ONLINE_WINDOW_MS = 5 * 60 * 1000


def _device_icon_name(device_name: str) -> str:
    normalized = re.sub(r"[_-]+", " ", str(device_name or "").casefold())

    def contains_any(tokens: tuple[str, ...]) -> bool:
        return any(re.search(rf"(?<!\w){re.escape(token)}(?!\w)", normalized) for token in tokens)

    if contains_any(("iphone", "ipad", "ipod", "ios")):
        return "iphone"
    if contains_any(("android",)):
        return "android"
    if contains_any(
        (
            "desktop", "computer", "laptop", "windows", "mac", "macbook", "imac",
            "linux", "ubuntu", "pc", "máy tính", "may tinh",
        )
    ):
        return "desktop"
    return "phone"


def _device_connection_status(
    device: dict[str, Any], now_ms: int | None = None
) -> tuple[str, str]:
    if device.get("revoked"):
        return "Đã thu hồi", "BadgeDanger"
    if device.get("enabled") is False or device.get("disabled"):
        return "Đã tắt", "BadgeDanger"

    explicit = next(
        (
            device[key]
            for key in ("status", "connectionStatus", "connection_status")
            if device.get(key) is not None and str(device.get(key)).strip()
        ),
        None,
    )
    state = str(explicit or "").strip().casefold()
    state_badges = {
        "online": ("Đang hoạt động", "BadgeSuccess"),
        "active": ("Đang hoạt động", "BadgeSuccess"),
        "connected": ("Đang hoạt động", "BadgeSuccess"),
        "reachable": ("Đang hoạt động", "BadgeSuccess"),
        "offline": ("Ngoại tuyến", "BadgeNeutral"),
        "disconnected": ("Ngoại tuyến", "BadgeNeutral"),
        "inactive": ("Ngoại tuyến", "BadgeNeutral"),
        "idle": ("Ngoại tuyến", "BadgeNeutral"),
        "pending": ("Đang chờ", "BadgeWarning"),
        "pairing": ("Đang chờ", "BadgeWarning"),
        "waiting": ("Đang chờ", "BadgeWarning"),
        "error": ("Lỗi kết nối", "BadgeDanger"),
        "failed": ("Lỗi kết nối", "BadgeDanger"),
        "expired": ("Phiên hết hạn", "BadgeWarning"),
        "revoked": ("Đã thu hồi", "BadgeDanger"),
        "blocked": ("Bị chặn", "BadgeDanger"),
        "disabled": ("Đã tắt", "BadgeDanger"),
    }
    if state in state_badges:
        return state_badges[state]

    for key in ("online", "connected", "isOnline", "isConnected"):
        if key in device:
            return ("Đang hoạt động", "BadgeSuccess") if bool(device[key]) else ("Ngoại tuyến", "BadgeNeutral")

    last_seen = _timestamp_ms(device.get("lastSeenAt"))
    if last_seen <= 0:
        return "Chưa hoạt động", "BadgeNeutral"
    current_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if current_ms - last_seen <= _DEVICE_ONLINE_WINDOW_MS:
        return "Đang hoạt động", "BadgeSuccess"
    return "Ngoại tuyến", "BadgeNeutral"


class RemotePage(QWidget):
    enableRequested = Signal()
    disableRequested = Signal()
    refreshPairingRequested = Signal()
    revokeAllRequested = Signal()
    copyLinkRequested = Signal()
    revokeDeviceRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._theme = "light"
        self._state = "stopped"
        self._pairing_url = ""
        self._expires_at = 0.0
        self._device_revoke_buttons: list[QPushButton] = []
        self._device_icon_labels: list[QLabel] = []
        self._device_icon_names: list[str] = []
        self._device_status_labels: list[QLabel] = []

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        host.setObjectName("ScrollHost")
        outer = QVBoxLayout(host)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setAlignment(Qt.AlignTop | Qt.AlignHCenter)

        container = QWidget()
        container.setMaximumWidth(960)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)

        header_text = QVBoxLayout()
        header_text.setSpacing(4)
        title = QLabel("Điện thoại")
        title.setObjectName("PageTitle")
        subtitle = QLabel(
            "Kết nối điện thoại với máy Windows qua Cloudflare Quick Tunnel. "
            "Chỉ thiết bị đã ghép bằng QR mới có thể xem dữ liệu."
        )
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        header_text.addWidget(title)
        header_text.addWidget(subtitle)
        layout.addLayout(header_text)

        # Hero status and the primary access controls.
        hero_card = QFrame()
        hero_card.setObjectName("HeroStatusCard")
        hero_layout = QVBoxLayout(hero_card)
        hero_layout.setContentsMargins(22, 20, 22, 18)
        hero_layout.setSpacing(16)

        hero_main = QHBoxLayout()
        hero_main.setSpacing(16)
        icon_box = QFrame()
        icon_box.setObjectName("SubCard")
        icon_box.setFixedSize(58, 58)
        icon_box_layout = QVBoxLayout(icon_box)
        icon_box_layout.setContentsMargins(0, 0, 0, 0)
        icon_box_layout.setAlignment(Qt.AlignCenter)
        self.status_icon = QLabel()
        self.status_icon.setFixedSize(40, 40)
        self.status_icon.setAlignment(Qt.AlignCenter)
        icon_box_layout.addWidget(self.status_icon)
        hero_main.addWidget(icon_box, 0, Qt.AlignTop)

        status_copy = QVBoxLayout()
        status_copy.setSpacing(5)
        status_heading = QHBoxLayout()
        status_heading.setSpacing(10)
        self.status_title = QLabel("Truy cập từ điện thoại đang tắt")
        self.status_title.setObjectName("SectionTitle")
        self.status_title.setTextFormat(Qt.PlainText)
        self.state_badge = make_badge_label("Chưa bật", "BadgeNeutral")
        status_heading.addWidget(self.status_title, 1)
        status_heading.addWidget(self.state_badge, 0, Qt.AlignTop)
        self.status_message = QLabel(
            "Bật truy cập để tạo liên kết Cloudflare ngẫu nhiên và mã QR riêng tư."
        )
        self.status_message.setObjectName("Muted")
        self.status_message.setTextFormat(Qt.PlainText)
        self.status_message.setWordWrap(True)
        status_copy.addLayout(status_heading)
        status_copy.addWidget(self.status_message)
        hero_main.addLayout(status_copy, 1)

        actions = QVBoxLayout()
        actions.setSpacing(8)
        self.enable_button = QPushButton("Bật truy cập điện thoại")
        self.enable_button.setObjectName("Primary")
        self.enable_button.setCursor(Qt.PointingHandCursor)
        self.enable_button.setMinimumWidth(204)
        self.enable_button.setMinimumHeight(38)
        self.enable_button.clicked.connect(self.enableRequested.emit)
        self.disable_button = QPushButton("Tắt truy cập")
        self.disable_button.setCursor(Qt.PointingHandCursor)
        self.disable_button.setEnabled(False)
        self.disable_button.clicked.connect(self.disableRequested.emit)
        actions.addWidget(self.enable_button)
        actions.addWidget(self.disable_button)
        hero_main.addLayout(actions)
        hero_layout.addLayout(hero_main)

        divider = QFrame()
        divider.setObjectName("Divider")
        hero_layout.addWidget(divider)

        security_row = QHBoxLayout()
        security_row.setSpacing(8)
        security_caption = QLabel("Kết nối an toàn")
        security_caption.setObjectName("Muted")
        security_row.addWidget(security_caption)
        for text in ("TLS", "HttpOnly + Strict", "Phiên 30 phút"):
            chip = QLabel(text)
            chip.setObjectName("SecurityChip")
            chip.setTextFormat(Qt.PlainText)
            chip.setAlignment(Qt.AlignCenter)
            security_row.addWidget(chip)
        security_row.addStretch(1)
        hero_layout.addLayout(security_row)
        layout.addWidget(hero_card)

        # Pairing panel: QR, countdown, private link and three guided steps.
        pairing_card = QFrame()
        pairing_card.setObjectName("Card")
        pairing_layout = QVBoxLayout(pairing_card)
        pairing_layout.setContentsMargins(22, 20, 22, 20)
        pairing_layout.setSpacing(18)

        pairing_head = QHBoxLayout()
        pairing_head.setSpacing(10)
        pairing_title = QLabel("Ghép thiết bị mới")
        pairing_title.setObjectName("SectionTitle")
        pairing_head.addWidget(pairing_title)
        pairing_head.addStretch(1)
        pairing_head.addWidget(make_badge_label("Mã dùng một lần", "BadgeAccent"))
        pairing_layout.addLayout(pairing_head)

        pairing_body = QHBoxLayout()
        pairing_body.setSpacing(24)

        qr_column = QVBoxLayout()
        qr_column.setSpacing(10)
        qr_column.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.qr_frame = QRCodeFrame()
        self.qr_frame.setFixedSize(276, 276)
        qr_box_layout = QVBoxLayout(self.qr_frame)
        qr_box_layout.setContentsMargins(16, 16, 16, 16)
        qr_box_layout.setSpacing(0)
        self.qr_label = QLabel("Mã QR sẽ xuất hiện sau khi bật truy cập")
        self.qr_label.setObjectName("QrPlaceholder")
        self.qr_label.setFixedSize(244, 244)
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setWordWrap(True)
        self.qr_label.setTextFormat(Qt.PlainText)
        qr_box_layout.addWidget(self.qr_label)
        self.expiry_label = QLabel("Mã ghép dùng một lần")
        self.expiry_label.setObjectName("Muted")
        self.expiry_label.setAlignment(Qt.AlignCenter)
        self.expiry_label.setTextFormat(Qt.PlainText)
        qr_column.addWidget(self.qr_frame)
        qr_column.addWidget(self.expiry_label)
        pairing_body.addLayout(qr_column)

        pairing_copy = QVBoxLayout()
        pairing_copy.setSpacing(12)
        pairing_description = QLabel(
            "Dùng camera điện thoại quét mã QR. Trình duyệt sẽ mở liên kết ghép riêng tư "
            "và yêu cầu bạn xác nhận thiết bị."
        )
        pairing_description.setObjectName("Muted")
        pairing_description.setWordWrap(True)
        pairing_copy.addWidget(pairing_description)

        self.link_edit = QLineEdit()
        self.link_edit.setReadOnly(True)
        self.link_edit.setPlaceholderText("Liên kết Cloudflare riêng tư")
        self.link_edit.setMinimumHeight(40)
        self.link_edit.setToolTip("Mã ghép trong fragment URL được ẩn khỏi liên kết hiển thị.")
        pairing_copy.addWidget(self.link_edit)

        link_actions = QHBoxLayout()
        link_actions.setSpacing(8)
        self.copy_button = QPushButton("Sao chép liên kết")
        self.copy_button.setObjectName("SmallAction")
        self.copy_button.setEnabled(False)
        self.copy_button.setCursor(Qt.PointingHandCursor)
        self.copy_button.clicked.connect(self.copyLinkRequested.emit)
        self.refresh_button = QPushButton("Tạo mã mới")
        self.refresh_button.setObjectName("SmallAction")
        self.refresh_button.setEnabled(False)
        self.refresh_button.setCursor(Qt.PointingHandCursor)
        self.refresh_button.clicked.connect(self.refreshPairingRequested.emit)
        link_actions.addWidget(self.copy_button)
        link_actions.addWidget(self.refresh_button)
        link_actions.addStretch(1)
        pairing_copy.addLayout(link_actions)

        steps_layout = QVBoxLayout()
        steps_layout.setSpacing(9)
        for number, text in (
            ("1", "Bật truy cập và chờ Cloudflare tạo liên kết."),
            ("2", "Mở camera trên điện thoại và quét mã QR."),
            ("3", "Xác nhận thiết bị rồi kiểm tra hoạt động gần nhất trong danh sách bên dưới."),
        ):
            step_row = QHBoxLayout()
            step_row.setSpacing(10)
            circle = QLabel(number)
            circle.setObjectName("StepCircle")
            circle.setFixedSize(24, 24)
            circle.setAlignment(Qt.AlignCenter)
            step_text = QLabel(text)
            step_text.setObjectName("Muted")
            step_text.setWordWrap(True)
            step_row.addWidget(circle, 0, Qt.AlignTop)
            step_row.addWidget(step_text, 1)
            steps_layout.addLayout(step_row)
        pairing_copy.addLayout(steps_layout)

        rescan_note = QLabel("Mỗi lần bật lại tunnel có thể cần quét lại mã QR.")
        rescan_note.setObjectName("Muted")
        rescan_note.setWordWrap(True)
        pairing_copy.addWidget(rescan_note)
        pairing_copy.addStretch(1)
        pairing_body.addLayout(pairing_copy, 1)
        pairing_layout.addLayout(pairing_body)
        layout.addWidget(pairing_card)

        # Device management with per-device revocation.
        devices_card = QFrame()
        devices_card.setObjectName("Card")
        devices_layout = QVBoxLayout(devices_card)
        devices_layout.setContentsMargins(22, 20, 22, 20)
        devices_layout.setSpacing(12)
        devices_head = QHBoxLayout()
        devices_head.setSpacing(10)
        devices_title = QLabel("Thiết bị đã ghép")
        devices_title.setObjectName("SectionTitle")
        self.device_count = QLabel("0 thiết bị")
        self.device_count.setObjectName("Muted")
        devices_head.addWidget(devices_title)
        devices_head.addStretch(1)
        devices_head.addWidget(self.device_count)
        devices_layout.addLayout(devices_head)

        self.devices_layout = QVBoxLayout()
        self.devices_layout.setSpacing(8)
        devices_layout.addLayout(self.devices_layout)

        self._empty_devices_frame = QFrame()
        self._empty_devices_frame.setObjectName("SubCard")
        empty_layout = QHBoxLayout(self._empty_devices_frame)
        empty_layout.setContentsMargins(16, 14, 16, 14)
        self.empty_devices = QLabel("Chưa có điện thoại nào được ghép.")
        self.empty_devices.setObjectName("Muted")
        self.empty_devices.setAlignment(Qt.AlignCenter)
        self.empty_devices.setWordWrap(True)
        empty_layout.addWidget(self.empty_devices)
        devices_layout.addWidget(self._empty_devices_frame)

        revoke_footer = QHBoxLayout()
        revoke_footer.setSpacing(12)
        revoke_hint = QLabel("Thu hồi quyền truy cập không xóa dữ liệu đã lưu trên máy.")
        revoke_hint.setObjectName("Muted")
        revoke_hint.setWordWrap(True)
        self.revoke_button = QPushButton("Thu hồi tất cả thiết bị")
        self.revoke_button.setObjectName("DangerOutline")
        self.revoke_button.setEnabled(False)
        self.revoke_button.setCursor(Qt.PointingHandCursor)
        self.revoke_button.clicked.connect(self.revokeAllRequested.emit)
        revoke_footer.addWidget(revoke_hint, 1)
        revoke_footer.addWidget(self.revoke_button)
        devices_layout.addLayout(revoke_footer)
        layout.addWidget(devices_card)

        # Concise explanation of the existing private pairing and session behavior.
        security_card = QFrame()
        security_card.setObjectName("SubCard")
        security_layout = QHBoxLayout(security_card)
        security_layout.setContentsMargins(16, 14, 16, 14)
        security_layout.setSpacing(12)
        self.security_icon = QLabel()
        self.security_icon.setFixedSize(24, 24)
        self.security_icon.setAlignment(Qt.AlignCenter)
        security_text = QVBoxLayout()
        security_text.setSpacing(3)
        security_title = QLabel("Liên kết riêng tư, phiên có giới hạn")
        security_title.setObjectName("SectionTitle")
        security_description = QLabel(
            "Liên kết chỉ mở tới máy tính của bạn. Mã ghép nằm trong fragment URL nên không lọt vào log Cloudflare. "
            "Cookie phiên là HttpOnly, Secure, SameSite=Strict và được xoay vòng mỗi 30 phút."
        )
        security_description.setObjectName("Muted")
        security_description.setWordWrap(True)
        security_text.addWidget(security_title)
        security_text.addWidget(security_description)
        security_layout.addWidget(self.security_icon, 0, Qt.AlignTop)
        security_layout.addLayout(security_text, 1)
        layout.addWidget(security_card)
        layout.addStretch(1)

        outer.addWidget(container)
        scroll.setWidget(host)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(scroll)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._update_countdown)
        self.set_theme("light")
        self.set_status("stopped", "Bật truy cập để tạo liên kết Cloudflare ngẫu nhiên và mã QR riêng tư.")
        self.set_devices([])

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        palette = get_palette(theme)
        self.enable_button.setIcon(render_icon("power", "#FFFFFF", size=16))
        self.disable_button.setIcon(render_icon("power", palette["text_secondary"], size=16))
        self.copy_button.setIcon(render_icon("copy", palette["text_secondary"], size=15))
        self.refresh_button.setIcon(render_icon("refresh", palette["text_secondary"], size=15))
        self.revoke_button.setIcon(render_icon("trash", palette["danger"], size=15))
        self.security_icon.setPixmap(render_icon_pixmap("shield", palette["success"], size=22))
        for button in self._device_revoke_buttons:
            button.setIcon(render_icon("trash", palette["danger"], size=14))
        for label, icon_name in zip(self._device_icon_labels, self._device_icon_names):
            label.setPixmap(render_icon_pixmap(icon_name, palette["accent"], size=22))
        self.qr_frame.set_theme(theme)
        self._refresh_status_icon()

    def _refresh_status_icon(self) -> None:
        palette = get_palette(self._theme)
        if self._state == "online":
            color = palette["success"]
        elif self._state == "starting":
            color = palette["warning"]
        elif self._state == "error":
            color = palette["danger"]
        else:
            color = palette["text_muted"]
        self.status_icon.setPixmap(render_icon_pixmap("phone", color, size=30))

    def set_status(self, state: str, message: str) -> None:
        self._state = state
        self.status_message.setText(message)
        active = state in {"starting", "online"}
        self.enable_button.setEnabled(not active)
        self.disable_button.setEnabled(active)
        self.enable_button.setText("Đang bật truy cập..." if state == "starting" else "Bật truy cập điện thoại")
        self.qr_frame.set_waiting(state in {"starting", "online"})
        if state == "online":
            self._set_badge("Đang kết nối", "BadgeSuccess")
            self.status_title.setText("Điện thoại có thể kết nối")
        elif state == "starting":
            self._set_badge("Đang kết nối", "BadgeAccent")
            self.status_title.setText("Đang tạo liên kết Cloudflare...")
        elif state == "error":
            self._set_badge("Cần kiểm tra", "BadgeDanger")
            self.status_title.setText("Không thể bật truy cập")
        else:
            self._set_badge("Chưa bật", "BadgeNeutral")
            self.status_title.setText("Truy cập từ điện thoại đang tắt")
        self._refresh_status_icon()

    def _set_badge(self, text: str, object_name: str) -> None:
        self.state_badge.setText(text)
        self.state_badge.setObjectName(object_name)
        self.state_badge.style().unpolish(self.state_badge)
        self.state_badge.style().polish(self.state_badge)

    def set_pairing(self, pairing_url: str, expires_at: float) -> None:
        self._pairing_url = pairing_url
        self._expires_at = expires_at
        self.qr_frame.set_waiting(True)
        self.link_edit.setText(pairing_url.split("#", 1)[0])
        self.refresh_button.setEnabled(True)
        self.copy_button.setEnabled(bool(pairing_url))
        try:
            import qrcode

            qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=2)
            qr.add_data(pairing_url)
            qr.make(fit=True)
            image = qr.make_image(fill_color="#18211B", back_color="white").convert("RGB")
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            pixmap = QPixmap()
            if not pixmap.loadFromData(buffer.getvalue(), "PNG"):
                raise ValueError("PNG")
            self.qr_label.setPixmap(pixmap.scaled(232, 232, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        except Exception:
            self.qr_label.setText("Không tạo được mã QR.\nHãy cài gói qrcode rồi thử lại.")
        self._timer.start()
        self._update_countdown()

    def clear_pairing(self) -> None:
        self._timer.stop()
        self._pairing_url = ""
        self._expires_at = 0.0
        self.qr_frame.set_waiting(False)
        self.qr_label.setPixmap(QPixmap())
        self.qr_label.setText("Mã QR sẽ xuất hiện sau khi bật truy cập")
        self.expiry_label.setText("Mã ghép dùng một lần")
        self._set_countdown_style(False)
        self.link_edit.clear()
        self.refresh_button.setEnabled(False)
        self.copy_button.setEnabled(False)

    def _update_countdown(self) -> None:
        remaining = max(0, int(self._expires_at - time.time()))
        if remaining <= 0:
            self._timer.stop()
            self.qr_frame.set_waiting(False)
            self.qr_label.setPixmap(QPixmap())
            self.qr_label.setText("Mã QR đã hết hạn.\nNhấn \"Tạo mã mới\" để tiếp tục.")
            self.expiry_label.setText("Đã hết hạn")
            self._set_countdown_style(True)
            self._pairing_url = ""
            self.copy_button.setEnabled(False)
            return
        minutes, seconds = divmod(remaining, 60)
        self.expiry_label.setText(f"Mã hết hạn sau {minutes:02d}:{seconds:02d}")
        self._set_countdown_style(remaining <= 30)

    def _set_countdown_style(self, warning: bool) -> None:
        object_name = "WarningText" if warning else "Muted"
        if self.expiry_label.objectName() == object_name:
            return
        self.expiry_label.setObjectName(object_name)
        self.expiry_label.style().unpolish(self.expiry_label)
        self.expiry_label.style().polish(self.expiry_label)

    def set_devices(self, devices: list[dict[str, Any]]) -> None:
        while self.devices_layout.count():
            item = self.devices_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self._device_revoke_buttons.clear()
        self._device_icon_labels.clear()
        self._device_icon_names.clear()
        self._device_status_labels.clear()
        self.device_count.setText(f"{len(devices)} thiết bị")
        self.empty_devices.setVisible(not devices)
        self._empty_devices_frame.setVisible(not devices)
        self.revoke_button.setEnabled(bool(devices))
        palette = get_palette(self._theme)

        for device in devices:
            row = QFrame()
            row.setObjectName("DeviceRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(14, 12, 14, 12)
            row_layout.setSpacing(12)

            device_name = str(device.get("name") or "Điện thoại")
            icon_name = _device_icon_name(device_name)
            device_icon = QLabel()
            device_icon.setFixedSize(28, 28)
            device_icon.setAlignment(Qt.AlignCenter)
            device_icon.setProperty("deviceIcon", icon_name)
            device_icon.setPixmap(render_icon_pixmap(icon_name, palette["accent"], size=22))
            self._device_icon_labels.append(device_icon)
            self._device_icon_names.append(icon_name)
            row_layout.addWidget(device_icon, 0, Qt.AlignTop)

            device_copy = QVBoxLayout()
            device_copy.setSpacing(3)
            name = QLabel(device_name)
            name.setObjectName("SectionTitle")
            name.setTextFormat(Qt.PlainText)
            last_seen = _timestamp_ms(device.get("lastSeenAt"))
            created = _timestamp_ms(device.get("createdAt"))
            if last_seen:
                detail_text = f"Hoạt động gần nhất: {_format_datetime(last_seen)}"
            elif created:
                detail_text = f"Đã ghép lúc: {_format_datetime(created)}"
            else:
                detail_text = "Hoạt động gần nhất: Chưa ghi nhận"
            detail = QLabel(detail_text)
            detail.setObjectName("Muted")
            detail.setTextFormat(Qt.PlainText)
            detail.setWordWrap(True)
            device_copy.addWidget(name)
            device_copy.addWidget(detail)
            row_layout.addLayout(device_copy, 1)

            status_text, status_object_name = _device_connection_status(device)
            status = make_badge_label(status_text, status_object_name)
            status.setToolTip(f"Trạng thái kết nối của {device_name}")
            self._device_status_labels.append(status)
            row_layout.addWidget(status, 0, Qt.AlignVCenter)

            device_id = str(device.get("id") or "")
            revoke_device_button = QPushButton("Thu hồi")
            revoke_device_button.setObjectName("SmallAction")
            revoke_device_button.setCursor(Qt.PointingHandCursor)
            revoke_device_button.setEnabled(bool(device_id))
            revoke_device_button.setToolTip("Thu hồi quyền truy cập của thiết bị này")
            revoke_device_button.setIcon(render_icon("trash", palette["danger"], size=14))
            revoke_device_button.clicked.connect(
                lambda _checked=False, device_id=device_id: self.revokeDeviceRequested.emit(device_id)
            )
            self._device_revoke_buttons.append(revoke_device_button)
            row_layout.addWidget(revoke_device_button)
            self.devices_layout.addWidget(row)
