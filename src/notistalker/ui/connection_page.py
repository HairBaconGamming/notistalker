from __future__ import annotations

import base64
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .icons import AvatarWidget, QRCodeFrame, make_badge_label, render_icon, render_icon_pixmap
from .style import get_palette


def _format_datetime(ms: int | None) -> str:
    if not ms or ms <= 0:
        return "Chưa ghi nhận"
    try:
        return datetime.fromtimestamp(ms / 1000.0).strftime("%d/%m/%Y %H:%M")
    except (OSError, OverflowError, ValueError):
        return "Chưa ghi nhận"


class ConnectionPage(QWidget):
    connectRequested = Signal()
    disconnectRequested = Signal()
    logoutRequested = Signal()
    retryQrRequested = Signal()
    openChatsRequested = Signal()
    cancelQrRequested = Signal()
    accountSwitchRequested = Signal(str)
    addAccountRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._theme = "light"
        self._state = "stopped"
        self._has_session = False
        self._accounts: list[dict[str, Any]] = []
        self._active_account_id = ""

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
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

        # Header
        header_row = QHBoxLayout()
        header_text = QVBoxLayout()
        header_text.setSpacing(4)
        self.title = QLabel("Kết nối tài khoản Zalo")
        self.title.setObjectName("PageTitle")
        self.description = QLabel(
            "Notistalker lưu cục bộ và mã hóa tin nhắn đến cùng tệp phương tiện trên máy này. "
            "Chỉ dùng tài khoản Zalo bạn sở hữu hoặc được ủy quyền."
        )
        self.description.setWordWrap(True)
        self.description.setObjectName("Muted")
        header_text.addWidget(self.title)
        header_text.addWidget(self.description)

        self.state_badge = make_badge_label("Chưa kết nối", "BadgeNeutral")
        header_row.addLayout(header_text, 1)
        header_row.addWidget(self.state_badge, 0, Qt.AlignTop)
        layout.addLayout(header_row)

        # Two-column content
        columns = QHBoxLayout()
        columns.setSpacing(18)

        # Left column: Account + Metrics + Actions
        left_card = QFrame()
        left_card.setObjectName("Card")
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(20, 20, 20, 20)
        left_layout.setSpacing(16)

        identity_box = QFrame()
        identity_box.setObjectName("SubCard")
        identity_layout = QHBoxLayout(identity_box)
        identity_layout.setContentsMargins(14, 14, 14, 14)
        identity_layout.setSpacing(12)
        self.avatar = AvatarWidget(48)
        self.avatar.set_identity("Zalo", "zalo")
        id_text = QVBoxLayout()
        id_text.setSpacing(3)
        self.account_name_label = QLabel("Chưa liên kết tài khoản")
        self.account_name_label.setObjectName("SectionTitle")
        self.account_name_label.setTextFormat(Qt.PlainText)
        self.account_uid_label = QLabel("UID: Chưa xác định")
        self.account_uid_label.setObjectName("Mono")
        self.account_uid_label.setTextFormat(Qt.PlainText)
        self.session_badge = make_badge_label("Chưa có phiên lưu trữ", "BadgeNeutral")
        id_text.addWidget(self.account_name_label)
        id_text.addWidget(self.account_uid_label)
        id_text.addWidget(self.session_badge, 0, Qt.AlignLeft)
        self.switch_button = QPushButton("Đổi")
        self.switch_button.setObjectName("SmallAction")
        self.switch_button.setCursor(Qt.PointingHandCursor)
        self.switch_button.setToolTip("Chuyển sang tài khoản đã lưu khác hoặc thêm tài khoản mới")
        self.switch_button.clicked.connect(self._show_account_menu)
        identity_layout.addWidget(self.avatar)
        identity_layout.addLayout(id_text, 1)
        identity_layout.addWidget(self.switch_button, 0, Qt.AlignTop)
        left_layout.addWidget(identity_box)

        self.accounts_hint = QLabel("1 tài khoản đã lưu")
        self.accounts_hint.setObjectName("Muted")
        self.accounts_hint.setTextFormat(Qt.PlainText)
        self.accounts_hint.setWordWrap(True)
        left_layout.addWidget(self.accounts_hint)

        metrics_grid = QGridLayout()
        metrics_grid.setSpacing(10)
        self.capture_since_val = self._metric_tile(metrics_grid, 0, 0, "Bắt đầu lưu từ")
        self.last_disc_val = self._metric_tile(metrics_grid, 0, 1, "Ngắt kết nối gần nhất")
        self.conv_count_val = self._metric_tile(metrics_grid, 1, 0, "Hội thoại đã lưu")
        self.msg_count_val = self._metric_tile(metrics_grid, 1, 1, "Tin nhắn / Thu hồi")
        left_layout.addLayout(metrics_grid)

        actions_layout = QVBoxLayout()
        actions_layout.setSpacing(8)
        self.connect_button = QPushButton("Kết nối bằng mã QR")
        self.connect_button.setObjectName("Primary")
        self.connect_button.setCursor(Qt.PointingHandCursor)
        self.connect_button.setMinimumHeight(40)
        self.connect_button.clicked.connect(self.connectRequested.emit)

        secondary_row = QHBoxLayout()
        secondary_row.setSpacing(8)
        self.retry_button = QPushButton("Tạo mã QR mới")
        self.retry_button.setCursor(Qt.PointingHandCursor)
        self.retry_button.setEnabled(False)
        self.retry_button.clicked.connect(self.retryQrRequested.emit)
        self.disconnect_button = QPushButton("Ngắt kết nối")
        self.disconnect_button.setCursor(Qt.PointingHandCursor)
        self.disconnect_button.setEnabled(False)
        self.disconnect_button.clicked.connect(self._on_disconnect_clicked)
        secondary_row.addWidget(self.retry_button, 1)
        secondary_row.addWidget(self.disconnect_button, 1)

        self.open_chats_button = QPushButton("Mở tin nhắn đã lưu")
        self.open_chats_button.setObjectName("PillAction")
        self.open_chats_button.setMinimumHeight(38)
        self.open_chats_button.setCursor(Qt.PointingHandCursor)
        self.open_chats_button.clicked.connect(self.openChatsRequested.emit)

        actions_layout.addWidget(self.connect_button)
        actions_layout.addLayout(secondary_row)
        actions_layout.addWidget(self.open_chats_button)
        left_layout.addLayout(actions_layout)

        left_layout.addStretch(1)
        divider = QFrame()
        divider.setObjectName("Divider")
        left_layout.addWidget(divider)

        danger_row = QHBoxLayout()
        danger_row.setSpacing(10)
        danger_hint = QLabel("Xóa phiên đăng nhập trên máy (giữ nguyên toàn bộ tin nhắn đã lưu).")
        danger_hint.setObjectName("Muted")
        danger_hint.setWordWrap(True)
        self.logout_button = QPushButton("Xóa phiên")
        self.logout_button.setObjectName("DangerOutline")
        self.logout_button.setCursor(Qt.PointingHandCursor)
        self.logout_button.clicked.connect(self.logoutRequested.emit)
        danger_row.addWidget(danger_hint, 1)
        danger_row.addWidget(self.logout_button)
        left_layout.addLayout(danger_row)

        # Right column: QR & Live Status Panel
        right_card = QFrame()
        right_card.setObjectName("Card")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(20, 20, 20, 20)
        right_layout.setSpacing(14)

        status_header = QHBoxLayout()
        self.panel_title = QLabel("Trạng thái bộ thu & Đăng nhập QR")
        self.panel_title.setObjectName("SectionTitle")
        self.status_label = QLabel("Chưa kết nối")
        self.status_label.setObjectName("Muted")
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        status_header.addWidget(self.panel_title)
        status_header.addStretch(1)
        right_layout.addLayout(status_header)
        right_layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.hide()
        right_layout.addWidget(self.progress_bar)

        self.visual_stack = QStackedWidget()

        # Page 0: QR Scanner view
        qr_page = QWidget()
        qr_page_layout = QVBoxLayout(qr_page)
        qr_page_layout.setContentsMargins(0, 4, 0, 0)
        qr_page_layout.setSpacing(14)
        qr_page_layout.setAlignment(Qt.AlignCenter)

        self.qr_frame = QRCodeFrame()
        self.qr_frame.setFixedSize(284, 284)
        qr_box_layout = QVBoxLayout(self.qr_frame)
        qr_box_layout.setContentsMargins(14, 14, 14, 14)
        self.qr_label = QLabel("Chưa có mã QR")
        self.qr_label.setObjectName("QrPlaceholder")
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setWordWrap(True)
        self.qr_label.setTextFormat(Qt.PlainText)
        self.qr_label.setFixedSize(256, 256)
        qr_box_layout.addWidget(self.qr_label)
        qr_page_layout.addWidget(self.qr_frame, 0, Qt.AlignCenter)

        steps_box = QFrame()
        steps_box.setObjectName("SubCard")
        steps_layout = QVBoxLayout(steps_box)
        steps_layout.setContentsMargins(14, 10, 14, 10)
        steps_layout.setSpacing(4)
        for step in (
            "1. Mở ứng dụng Zalo trên điện thoại của bạn.",
            "2. Chọn biểu tượng Quét mã QR ở thanh tìm kiếm phía trên.",
            "3. Hướng camera vào mã QR và nhấn Xác nhận đăng nhập.",
        ):
            lbl = QLabel(step)
            lbl.setObjectName("Muted")
            lbl.setWordWrap(True)
            steps_layout.addWidget(lbl)
        qr_page_layout.addWidget(steps_box)

        # Page 1: Online / Idle / Reconnecting illustration card
        info_page = QWidget()
        info_layout = QVBoxLayout(info_page)
        info_layout.setAlignment(Qt.AlignCenter)
        info_layout.setSpacing(12)
        info_layout.setContentsMargins(20, 30, 20, 30)
        self.hero_icon = QLabel()
        self.hero_icon.setAlignment(Qt.AlignCenter)
        self.hero_title = QLabel("Sẵn sàng kết nối")
        self.hero_title.setObjectName("SectionTitle")
        self.hero_title.setAlignment(Qt.AlignCenter)
        self.hero_title.setWordWrap(True)
        self.hero_sub = QLabel(
            "Nhấn nút kết nối bên trái để khôi phục phiên đã lưu hoặc quét mã QR mới."
        )
        self.hero_sub.setObjectName("Muted")
        self.hero_sub.setAlignment(Qt.AlignCenter)
        self.hero_sub.setWordWrap(True)
        self.hero_action_btn = QPushButton("Tạo mã QR mới")
        self.hero_action_btn.setObjectName("Primary")
        self.hero_action_btn.setCursor(Qt.PointingHandCursor)
        self.hero_action_btn.clicked.connect(self.retryQrRequested.emit)
        self.hero_action_btn.hide()
        info_layout.addWidget(self.hero_icon)
        info_layout.addWidget(self.hero_title)
        info_layout.addWidget(self.hero_sub)
        info_layout.addWidget(self.hero_action_btn, 0, Qt.AlignCenter)

        self.visual_stack.addWidget(qr_page)
        self.visual_stack.addWidget(info_page)
        self.visual_stack.setCurrentIndex(1)
        right_layout.addWidget(self.visual_stack, 1)

        columns.addWidget(left_card, 1)
        columns.addWidget(right_card, 1)
        layout.addLayout(columns)

        # Compact security/disclaimer notice
        warning_card = QFrame()
        warning_card.setObjectName("WarningCard")
        warn_layout = QHBoxLayout(warning_card)
        warn_layout.setContentsMargins(14, 12, 14, 12)
        warn_layout.setSpacing(10)
        self.warn_icon = QLabel()
        self.warning = QLabel(
            "Lưu ý: Bộ thu sử dụng giao thức Zalo cá nhân không chính thức. Việc tự động hóa có thể vi phạm "
            "điều khoản dịch vụ hoặc làm hạn chế tài khoản. Khuyến nghị dùng tài khoản phụ khi thử nghiệm."
        )
        self.warning.setObjectName("WarningText")
        self.warning.setWordWrap(True)
        warn_layout.addWidget(self.warn_icon, 0, Qt.AlignTop)
        warn_layout.addWidget(self.warning, 1)
        layout.addWidget(warning_card)

        outer.addWidget(container)
        scroll.setWidget(host)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(scroll)

        self.set_theme("light")
        self.set_status("stopped", "Chưa kết nối")

    def _metric_tile(self, grid: QGridLayout, row: int, col: int, label_text: str) -> QLabel:
        tile = QFrame()
        tile.setObjectName("SubCard")
        tile_layout = QVBoxLayout(tile)
        tile_layout.setContentsMargins(12, 10, 12, 10)
        tile_layout.setSpacing(3)
        title = QLabel(label_text)
        title.setObjectName("Muted")
        value = QLabel("—")
        value.setObjectName("MetricSmall")
        value.setTextFormat(Qt.PlainText)
        tile_layout.addWidget(title)
        tile_layout.addWidget(value)
        grid.addWidget(tile, row, col)
        return value

    def _build_account_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setObjectName("AccountMenu")
        if self._accounts:
            for account in self._accounts:
                account_id = str(account.get("account_id") or "")
                if not account_id:
                    continue
                action = menu.addAction(self._account_label(account))
                action.setCheckable(True)
                action.setChecked(account_id == self._active_account_id)
                if not account.get("has_session"):
                    action.setToolTip("Chưa có phiên trên máy: cần quét mã QR khi chuyển sang tài khoản này.")
                action.triggered.connect(
                    lambda _checked=False, aid=account_id: self.accountSwitchRequested.emit(aid)
                )
        else:
            empty = menu.addAction("Chưa có tài khoản nào")
            empty.setEnabled(False)
        menu.addSeparator()
        add_action = menu.addAction("Thêm tài khoản Zalo…")
        add_action.triggered.connect(lambda: self.addAccountRequested.emit())
        return menu

    def _show_account_menu(self) -> None:
        menu = self._build_account_menu()
        menu.exec(self.switch_button.mapToGlobal(self.switch_button.rect().bottomLeft()))

    @staticmethod
    def _account_label(account: dict[str, Any]) -> str:
        name = str(account.get("display_name") or "").strip()
        uid = str(account.get("zalo_uid") or "").strip()
        if not name and not uid:
            return "Tài khoản mới (chưa đăng nhập)"
        base = name or "Tài khoản chưa đặt tên"
        return f"{base} • {uid}" if uid else base

    def set_accounts(self, accounts: list[dict[str, Any]], active_id: str = "") -> None:
        self._accounts = [dict(account) for account in accounts if account.get("account_id")]
        self._active_account_id = str(active_id or "")
        total = len(self._accounts)
        if total > 1:
            self.accounts_hint.setText(f"{total} tài khoản đã lưu trên máy")
            self.switch_button.setToolTip(
                f"Chuyển đổi giữa {total} tài khoản đã lưu hoặc thêm tài khoản mới"
            )
        else:
            self.accounts_hint.setText("1 tài khoản đã lưu trên máy" if total else "Chưa có tài khoản nào")
            self.switch_button.setToolTip("Thêm tài khoản Zalo mới")

    def _on_disconnect_clicked(self) -> None:
        if self._state in {"qr_pending", "qr_wait", "qr_scanned"}:
            self.cancelQrRequested.emit()
        else:
            self.disconnectRequested.emit()

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        p = get_palette(theme)
        self.connect_button.setIcon(render_icon("plug", "#FFFFFF", size=16))
        self.retry_button.setIcon(render_icon("qr", p["text_primary"], size=16))
        self.disconnect_button.setIcon(render_icon("power", p["text_primary"], size=16))
        self.open_chats_button.setIcon(render_icon("chat", p["text_primary"], size=16))
        self.logout_button.setIcon(render_icon("trash", p["danger"], size=15))
        self.warn_icon.setPixmap(render_icon_pixmap("alert", p["warning"], size=18))
        self.qr_frame.set_theme(theme)
        self._refresh_hero()

    def set_account_info(
        self,
        account: dict[str, Any] | None,
        has_session: bool,
        stats: dict[str, int] | None = None,
        avatar_path: Path | None = None,
    ) -> None:
        self._has_session = has_session
        account = account or {}
        name = str(account.get("display_name") or "").strip()
        uid = str(account.get("zalo_uid") or "").strip()

        self.account_name_label.setText(name or ("Tài khoản đã liên kết" if uid else "Chưa liên kết tài khoản"))
        self.account_uid_label.setText(f"UID: {uid}" if uid else "UID: Sẽ hiển thị sau khi đăng nhập")
        self.avatar.set_identity(name or uid or "Zalo", uid or name or "zalo", avatar_path=avatar_path)

        badge_name = "BadgeSuccess" if has_session else "BadgeNeutral"
        self.session_badge.setText("Đã lưu phiên cục bộ (DPAPI)" if has_session else "Chưa có phiên lưu trữ")
        if self.session_badge.objectName() != badge_name:
            self.session_badge.setObjectName(badge_name)
            self.session_badge.style().unpolish(self.session_badge)
            self.session_badge.style().polish(self.session_badge)

        self.capture_since_val.setText(_format_datetime(account.get("capture_started_at_ms")))
        self.last_disc_val.setText(_format_datetime(account.get("last_disconnected_at_ms")))
        if stats:
            self.conv_count_val.setText(f"{stats.get('conversations', 0)} hội thoại")
            self.msg_count_val.setText(f"{stats.get('messages', 0)} tin • {stats.get('recalled', 0)} thu hồi")

        self._update_connect_text()

    def _update_connect_text(self) -> None:
        if self._state in {"online", "listening"}:
            self.connect_button.setText("Đang thu tin nhắn")
        elif self._state in {"starting", "restoring", "connecting", "authenticating"}:
            self.connect_button.setText("Đang kết nối...")
        elif self._has_session:
            self.connect_button.setText("Kết nối phiên đã lưu")
        else:
            self.connect_button.setText("Kết nối bằng mã QR")

    def set_status(self, state: str, message: str) -> None:
        self._state = state
        self.status_label.setText(message or state)

        online = state in {"online", "listening"}
        busy = state in {"starting", "restoring", "connecting", "authenticating"}
        in_qr = state in {"qr_pending", "qr_wait", "qr_scanned"}
        reconnecting = state == "reconnecting"
        self.qr_frame.set_waiting(in_qr)

        self.connect_button.setEnabled(not (online or busy or in_qr or reconnecting))
        self.disconnect_button.setEnabled(online or busy or in_qr or reconnecting)
        self.disconnect_button.setText("Hủy quét QR" if in_qr else "Ngắt kết nối")
        self.retry_button.setEnabled(state in {"needs_qr", "qr_pending", "qr_wait", "qr_expired", "stopped", "logged_out", "fatal"})
        self.progress_bar.setVisible(busy or reconnecting)
        self.switch_button.setEnabled(not busy)

        if online:
            self._set_badge("Đang hoạt động", "BadgeSuccess")
            self.qr_label.setPixmap(QPixmap())
            self.qr_label.setText("Đã kết nối")
            self.visual_stack.setCurrentIndex(1)
        elif in_qr:
            self._set_badge("Chờ quét mã QR", "BadgeWarning")
            self.visual_stack.setCurrentIndex(0)
        elif busy:
            self._set_badge("Đang kết nối", "BadgeAccent")
            self.visual_stack.setCurrentIndex(1)
        elif reconnecting:
            self._set_badge("Đang kết nối lại", "BadgeWarning")
            self.visual_stack.setCurrentIndex(1)
        elif state in {"needs_qr", "qr_expired"}:
            self._set_badge("Cần quét mã QR", "BadgeWarning")
            if state == "needs_qr":
                self.visual_stack.setCurrentIndex(1)
        elif state in {"fatal", "archive_error"}:
            self._set_badge("Cần kiểm tra", "BadgeDanger")
            self.visual_stack.setCurrentIndex(1)
        else:
            self._set_badge("Chưa kết nối", "BadgeNeutral")
            self.visual_stack.setCurrentIndex(1)

        self._update_connect_text()
        self._refresh_hero()

    def _set_badge(self, text: str, object_name: str) -> None:
        self.state_badge.setText(text)
        if self.state_badge.objectName() != object_name:
            self.state_badge.setObjectName(object_name)
            self.state_badge.style().unpolish(self.state_badge)
            self.state_badge.style().polish(self.state_badge)

    def _refresh_hero(self) -> None:
        p = get_palette(self._theme)
        self.hero_action_btn.hide()
        if self._state in {"online", "listening"}:
            self.hero_icon.setPixmap(render_icon_pixmap("check", p["success"], size=52))
            self.hero_title.setText("Bộ thu Zalo đang hoạt động")
            self.hero_sub.setText(
                "Tin nhắn đến, tệp phương tiện và trạng thái thu hồi đang được lưu trữ cục bộ theo thời gian thực."
            )
        elif self._state in {"starting", "restoring", "connecting", "authenticating"}:
            self.hero_icon.setPixmap(render_icon_pixmap("refresh", p["accent"], size=52))
            self.hero_title.setText("Đang thiết lập kết nối an toàn...")
            self.hero_sub.setText("Đang khởi tạo kênh IPC mã hóa AES-256-GCM và xác thực tài khoản Zalo.")
        elif self._state == "reconnecting":
            self.hero_icon.setPixmap(render_icon_pixmap("refresh", p["warning"], size=52))
            self.hero_title.setText("Đang tự động kết nối lại")
            self.hero_sub.setText("Bộ đệm cục bộ vẫn đang bảo vệ tính toàn vẹn dữ liệu trong lúc chờ khôi phục mạng.")
        elif self._state in {"needs_qr", "qr_expired"}:
            self.hero_icon.setPixmap(render_icon_pixmap("qr", p["warning"], size=52))
            self.hero_title.setText("Cần xác thực lại bằng mã QR")
            self.hero_sub.setText("Phiên đăng nhập trước không còn hiệu lực hoặc QR đã hết hạn.")
            self.hero_action_btn.show()
        elif self._state in {"fatal", "archive_error"}:
            self.hero_icon.setPixmap(render_icon_pixmap("alert", p["danger"], size=52))
            self.hero_title.setText("Kết nối gặp sự cố")
            self.hero_sub.setText(self.status_label.text() or "Vui lòng thử kết nối lại hoặc kiểm tra nhật ký.")
            self.hero_action_btn.show()
        else:
            self.hero_icon.setPixmap(render_icon_pixmap("qr", p["text_muted"], size=52))
            self.hero_title.setText("Sẵn sàng kết nối Zalo")
            self.hero_sub.setText(
                "Nhấn \"Kết nối phiên đã lưu\" hoặc \"Tạo mã QR mới\" để bắt đầu lưu trữ tin nhắn đến."
                if self._has_session
                else "Nhấn \"Kết nối bằng mã QR\" và quét mã bằng điện thoại để bắt đầu lưu trữ."
            )

    def set_qr(self, state: str, image: object) -> None:
        self.qr_frame.set_waiting(state in {"generated", "scanned"})
        if state == "generated" and isinstance(image, str) and image.startswith("data:image"):
            try:
                payload = base64.b64decode(image.split(",", 1)[1], validate=True)
                pixmap = QPixmap()
                if pixmap.loadFromData(payload, "PNG") or pixmap.loadFromData(payload, "JPG"):
                    self.visual_stack.setCurrentIndex(0)
                    self.qr_label.setPixmap(pixmap.scaled(256, 256, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                    self.status_label.setText("Quét mã QR bằng ứng dụng Zalo trên điện thoại")
                    return
            except Exception:
                pass
        if state == "scanned":
            self.visual_stack.setCurrentIndex(0)
            self.status_label.setText("Đã quét mã QR. Vui lòng xác nhận trên điện thoại...")
            self.qr_label.setPixmap(QPixmap())
            self.qr_label.setText("Đã quét mã QR!\n\nHãy bấm \"Đăng nhập\" trên ứng dụng Zalo điện thoại.")
            self._set_badge("Đã quét QR", "BadgeAccent")
        elif state == "expired":
            self._state = "qr_expired"
            self.status_label.setText("Mã QR đã hết hạn")
            self.qr_label.setPixmap(QPixmap())
            self.qr_label.setText("Mã QR đã hết hạn.\nNhấn \"Tạo mã QR mới\" để lấy mã khác.")
            self.retry_button.setEnabled(True)
            self._set_badge("QR hết hạn", "BadgeWarning")
