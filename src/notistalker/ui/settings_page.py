from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..media import MIB, MediaSettings
from .icons import make_badge_label, render_icon, render_icon_pixmap
from .style import get_palette


def _format_bytes(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "0 B"
    val = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if val < 1024 or unit == "GiB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024
    return "0 B"


class _MediaDistributionBar(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("MediaDistributionBar")
        self.setAccessibleName("Tỷ lệ tệp đã lưu, đang chờ và lỗi")
        self.setFixedHeight(10)
        self._ratios = (0.0, 0.0, 0.0)
        palette = get_palette("light")
        self._colors = (QColor(palette["success"]), QColor(palette["accent"]), QColor(palette["danger"]))
        self._track_color = QColor(palette["bg_subtle"])

    @property
    def ratios(self) -> tuple[float, float, float]:
        return self._ratios

    def set_theme(self, theme: str) -> None:
        palette = get_palette(theme)
        self._colors = (
            QColor(palette["success"]),
            QColor(palette["accent"]),
            QColor(palette["danger"]),
        )
        self._track_color = QColor(palette["bg_subtle"])
        self.update()

    def set_values(self, downloaded: int, pending: int, attention: int) -> None:
        values = (max(0, downloaded), max(0, pending), max(0, attention))
        total = sum(values)
        self._ratios = tuple(value / total for value in values) if total else (0.0, 0.0, 0.0)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, 4, 4)
        painter.setClipPath(path)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self._track_color)
        painter.drawRect(rect)

        x = rect.left()
        for ratio, color in zip(self._ratios, self._colors):
            width = rect.width() * ratio
            if width <= 0:
                continue
            painter.setBrush(color)
            painter.drawRect(QRectF(x, rect.top(), width, rect.height()))
            x += width


class SettingsPage(QWidget):
    settingsChanged = Signal(dict)
    retryRequested = Signal()
    verifyRequested = Signal()
    openDataDirRequested = Signal()

    def __init__(self, paths: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.paths = paths
        self._theme = "light"
        self.kpi_icons: list[tuple[QLabel, str, str]] = []

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        host = QWidget()
        host.setObjectName("ScrollHost")
        outer = QVBoxLayout(host)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setAlignment(Qt.AlignTop | Qt.AlignHCenter)

        container = QWidget()
        container.setMaximumWidth(880)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)

        # Header
        header = QVBoxLayout()
        header.setSpacing(4)
        self.title = QLabel("Cài đặt & Lưu trữ")
        self.title.setObjectName("PageTitle")
        subtitle = QLabel(
            "Dữ liệu chỉ lưu trữ cục bộ trên máy này và không tự động bị xóa khi người gửi thu hồi tin nhắn."
        )
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        header.addWidget(self.title)
        header.addWidget(subtitle)
        layout.addLayout(header)

        # Card 1: Archive & Media Health
        health_card = QFrame()
        health_card.setObjectName("Card")
        health_layout = QVBoxLayout(health_card)
        health_layout.setContentsMargins(20, 18, 20, 18)
        health_layout.setSpacing(14)

        health_title = QLabel("Tổng quan kho lưu trữ & Tệp phương tiện")
        health_title.setObjectName("SectionTitle")
        health_layout.addWidget(health_title)

        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        self.kpi_downloaded = self._kpi_tile(
            kpi_grid, 0, 0, "Đã lưu thành công", "MetricValueSuccess", "check_double", "success"
        )
        self.kpi_pending = self._kpi_tile(
            kpi_grid, 0, 1, "Đang chờ / tải", "MetricValue", "clock", "accent"
        )
        self.kpi_attention = self._kpi_tile(
            kpi_grid, 0, 2, "Cần thử lại / lỗi", "MetricValueWarning", "alert", "warning"
        )
        self.kpi_disk = self._kpi_tile(
            kpi_grid, 0, 3, "Dung lượng local", "MetricValue", "database", "neutral"
        )
        health_layout.addLayout(kpi_grid)

        distribution_box = QFrame()
        distribution_box.setObjectName("SubCard")
        distribution_layout = QVBoxLayout(distribution_box)
        distribution_layout.setContentsMargins(12, 10, 12, 10)
        distribution_layout.setSpacing(8)
        distribution_head = QHBoxLayout()
        distribution_head.setSpacing(8)
        distribution_title = QLabel("Phân bố tệp phương tiện")
        distribution_title.setObjectName("MetricSmall")
        self.media_distribution_label = QLabel("Chưa có dữ liệu")
        self.media_distribution_label.setObjectName("MediaDistributionText")
        self.media_distribution_label.setTextFormat(Qt.PlainText)
        distribution_head.addWidget(distribution_title)
        distribution_head.addStretch(1)
        distribution_head.addWidget(self.media_distribution_label)
        distribution_layout.addLayout(distribution_head)

        self.media_distribution_bar = _MediaDistributionBar()
        distribution_layout.addWidget(self.media_distribution_bar)

        legend_row = QHBoxLayout()
        legend_row.setSpacing(14)
        self.media_downloaded_percent = QLabel("Đã lưu: 0.0%")
        self.media_downloaded_percent.setObjectName("MediaLegendSuccess")
        self.media_pending_percent = QLabel("Đang chờ: 0.0%")
        self.media_pending_percent.setObjectName("MediaLegendPending")
        self.media_error_percent = QLabel("Cần thử lại / lỗi: 0.0%")
        self.media_error_percent.setObjectName("MediaLegendError")
        for label in (
            self.media_downloaded_percent,
            self.media_pending_percent,
            self.media_error_percent,
        ):
            label.setTextFormat(Qt.PlainText)
            legend_row.addWidget(label)
        legend_row.addStretch(1)
        distribution_layout.addLayout(legend_row)
        health_layout.addWidget(distribution_box)

        dir_box = QFrame()
        dir_box.setObjectName("SubCard")
        dir_layout = QHBoxLayout(dir_box)
        dir_layout.setContentsMargins(12, 10, 12, 10)
        dir_layout.setSpacing(10)
        dir_meta = QVBoxLayout()
        dir_meta.setSpacing(2)
        dir_cap = QLabel("Thư mục dữ liệu cục bộ")
        dir_cap.setObjectName("Muted")
        self.path_label = QLabel(str(paths.root))
        self.path_label.setObjectName("Mono")
        self.path_label.setTextFormat(Qt.PlainText)
        self.path_label.setWordWrap(True)
        dir_meta.addWidget(dir_cap)
        dir_meta.addWidget(self.path_label)
        self.open_dir_btn = QPushButton("Mở thư mục")
        self.open_dir_btn.setCursor(Qt.PointingHandCursor)
        self.open_dir_btn.clicked.connect(self.openDataDirRequested.emit)
        dir_layout.addLayout(dir_meta, 1)
        dir_layout.addWidget(self.open_dir_btn)
        health_layout.addWidget(dir_box)

        self.counts_label = QLabel("Chưa có tệp phương tiện")
        self.counts_label.setObjectName("Muted")
        self.counts_label.setWordWrap(True)
        health_layout.addWidget(self.counts_label)

        action_row = QHBoxLayout()
        action_row.setSpacing(10)
        self.retry_button = QPushButton("Thử lại tệp lỗi")
        self.retry_button.setCursor(Qt.PointingHandCursor)
        self.retry_button.clicked.connect(self.retryRequested.emit)
        self.verify_button = QPushButton("Kiểm tra checksum")
        self.verify_button.setCursor(Qt.PointingHandCursor)
        self.verify_button.clicked.connect(self.verifyRequested.emit)
        action_row.addWidget(self.retry_button)
        action_row.addWidget(self.verify_button)
        action_row.addStretch(1)
        health_layout.addLayout(action_row)

        self.verification_label = QLabel("")
        self.verification_label.setObjectName("Muted")
        self.verification_label.setWordWrap(True)
        health_layout.addWidget(self.verification_label)

        layout.addWidget(health_card)

        # Card 2: Download Limits
        limits_card = QFrame()
        limits_card.setObjectName("Card")
        limits_layout = QVBoxLayout(limits_card)
        limits_layout.setContentsMargins(20, 18, 20, 18)
        limits_layout.setSpacing(14)

        limits_head = QHBoxLayout()
        limits_title = QLabel("Giới hạn kích thước tự động tải")
        limits_title.setObjectName("SectionTitle")
        limits_head.addWidget(limits_title)
        limits_head.addStretch(1)
        for label, preset in (
            ("Tiết kiệm", (10, 25, 50)),
            ("Mặc định", (25, 100, 250)),
            ("Mở rộng", (50, 500, 1024)),
        ):
            pbtn = QPushButton(label)
            pbtn.setObjectName("FilterPill")
            pbtn.setCursor(Qt.PointingHandCursor)
            pbtn.clicked.connect(lambda _c=False, vals=preset: self._apply_preset(*vals))
            limits_head.addWidget(pbtn)
        limits_layout.addLayout(limits_head)

        self.image_limit = QSpinBox()
        self.file_limit = QSpinBox()
        self.video_limit = QSpinBox()
        for spin_box, maximum in ((self.image_limit, 1024), (self.file_limit, 4096), (self.video_limit, 8192)):
            spin_box.setRange(1, maximum)
            spin_box.setSuffix(" MiB")
            spin_box.setMinimumWidth(130)

        limits_layout.addWidget(
            self._limit_row(
                "Ảnh & Sticker",
                "Tự động lưu ảnh chụp và nhãn dán có dung lượng nhỏ hơn ngưỡng này.",
                self.image_limit,
            )
        )
        limits_layout.addWidget(
            self._limit_row(
                "Tài liệu & Tệp đính kèm",
                "Tệp văn phòng, PDF, file nén và các loại tệp gửi kèm.",
                self.file_limit,
            )
        )
        limits_layout.addWidget(
            self._limit_row(
                "Audio & Video",
                "Tin nhắn thoại, đoạn âm thanh và video đến.",
                self.video_limit,
            )
        )

        save_row = QHBoxLayout()
        save_row.addStretch(1)
        self.save_button = QPushButton("Lưu giới hạn")
        self.save_button.setObjectName("Primary")
        self.save_button.setCursor(Qt.PointingHandCursor)
        self.save_button.setMinimumWidth(140)
        self.save_button.clicked.connect(self._save)
        save_row.addWidget(self.save_button)
        limits_layout.addLayout(save_row)

        layout.addWidget(limits_card)

        # Card 3: Security & Privacy Guarantees
        sec_card = QFrame()
        sec_card.setObjectName("Card")
        sec_layout = QVBoxLayout(sec_card)
        sec_layout.setContentsMargins(20, 18, 20, 18)
        sec_layout.setSpacing(12)

        sec_head = QHBoxLayout()
        sec_head.setSpacing(8)
        self.sec_icon = QLabel()
        sec_title = QLabel("Bảo mật & Chính sách lưu trữ")
        sec_title.setObjectName("SectionTitle")
        sec_head.addWidget(self.sec_icon)
        sec_head.addWidget(sec_title)
        sec_head.addStretch(1)
        sec_layout.addLayout(sec_head)

        badges_row = QHBoxLayout()
        badges_row.setSpacing(8)
        badges_row.addWidget(make_badge_label("Windows DPAPI", "BadgeAccent"))
        badges_row.addWidget(make_badge_label("AES-256-GCM + HKDF", "BadgeSuccess"))
        badges_row.addWidget(make_badge_label("Lưu trữ Offline 100%", "BadgeNeutral"))
        badges_row.addWidget(make_badge_label("Chống xóa khi thu hồi", "BadgeWarning"))
        badges_row.addStretch(1)
        sec_layout.addLayout(badges_row)

        sec_note = QLabel(
            "Khóa gốc được bảo vệ bởi Windows DPAPI theo tài khoản người dùng Windows hiện tại. "
            "Phiên Zalo, nhật ký bộ đệm sidecar và payload thô trong SQLite đều được mã hóa AES-256-GCM."
        )
        sec_note.setObjectName("Muted")
        sec_note.setWordWrap(True)
        sec_layout.addWidget(sec_note)
        layout.addWidget(sec_card)

        outer.addWidget(container)
        scroll.setWidget(host)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(scroll)

        self.set_theme("light")

    def _kpi_tile(
        self,
        grid: QGridLayout,
        row: int,
        col: int,
        title: str,
        value_obj: str,
        icon_name: str,
        tone: str,
    ) -> QLabel:
        tile = QFrame()
        tile.setObjectName("SubCard")
        v = QVBoxLayout(tile)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(4)
        v.setAlignment(Qt.AlignHCenter)

        icon = QLabel()
        icon.setObjectName("KpiIconTile")
        icon.setProperty("tone", tone)
        icon.setFixedSize(34, 34)
        icon.setAlignment(Qt.AlignCenter)
        icon.setAccessibleName(title)
        icon.setToolTip(title)
        self.kpi_icons.append((icon, icon_name, tone))

        val = QLabel("0")
        val.setObjectName(value_obj)
        val.setAlignment(Qt.AlignCenter)
        lbl = QLabel(title)
        lbl.setObjectName("Muted")
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setWordWrap(True)
        v.addWidget(icon, 0, Qt.AlignHCenter)
        v.addWidget(val)
        v.addWidget(lbl)
        grid.addWidget(tile, row, col)
        return val

    def _limit_row(self, title: str, desc: str, spin: QSpinBox) -> QFrame:
        row_frame = QFrame()
        row_frame.setObjectName("SubCard")
        h = QHBoxLayout(row_frame)
        h.setContentsMargins(14, 11, 14, 11)
        h.setSpacing(12)
        meta = QVBoxLayout()
        meta.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("LimitTitle")
        d = QLabel(desc)
        d.setObjectName("Muted")
        d.setWordWrap(True)
        meta.addWidget(t)
        meta.addWidget(d)
        h.addLayout(meta, 1)
        h.addWidget(spin)
        return row_frame

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        p = get_palette(theme)
        self.open_dir_btn.setIcon(render_icon("folder", p["text_primary"], size=15))
        self.retry_button.setIcon(render_icon("refresh", p["text_primary"], size=15))
        self.verify_button.setIcon(render_icon("shield", p["text_primary"], size=15))
        self.sec_icon.setPixmap(render_icon_pixmap("shield", p["success"], size=18))
        tone_colors = {
            "success": p["success_text"],
            "accent": p["accent_text"],
            "warning": p["warning_text"],
            "neutral": p["text_secondary"],
        }
        for icon, icon_name, tone in self.kpi_icons:
            icon.setPixmap(render_icon_pixmap(icon_name, tone_colors[tone], size=18))
        self.media_distribution_bar.set_theme(theme)

    def _apply_preset(self, img_mib: int, file_mib: int, vid_mib: int) -> None:
        self.image_limit.setValue(img_mib)
        self.file_limit.setValue(file_mib)
        self.video_limit.setValue(vid_mib)

    def load_settings(self, settings: MediaSettings) -> None:
        self.image_limit.setValue(settings.image_limit // MIB)
        self.file_limit.setValue(settings.file_limit // MIB)
        self.video_limit.setValue(settings.video_limit // MIB)

    def _save(self) -> None:
        self.settingsChanged.emit(
            {
                "imageLimit": self.image_limit.value() * MIB,
                "fileLimit": self.file_limit.value() * MIB,
                "videoLimit": self.video_limit.value() * MIB,
            }
        )

    def set_counts(self, counts: dict[str, int]) -> None:
        def count(state: str) -> int:
            return max(0, int(counts.get(state, 0) or 0))

        downloaded = count("downloaded")
        pending = count("pending") + count("downloading") + count("retry_wait")
        attention = count("failed") + count("expired") + count("skipped_too_large") + count("missing")
        self.kpi_downloaded.setText(str(downloaded))
        self.kpi_pending.setText(str(pending))
        self.kpi_attention.setText(str(attention))
        self.retry_button.setEnabled(attention > 0)

        self.media_distribution_bar.set_values(downloaded, pending, attention)
        downloaded_ratio, pending_ratio, attention_ratio = self.media_distribution_bar.ratios
        self.media_downloaded_percent.setText(f"Đã lưu: {downloaded_ratio * 100:.1f}%")
        self.media_pending_percent.setText(f"Đang chờ: {pending_ratio * 100:.1f}%")
        self.media_error_percent.setText(f"Cần thử lại / lỗi: {attention_ratio * 100:.1f}%")
        total = downloaded + pending + attention
        self.media_distribution_label.setText(f"{total} tệp" if total else "Chưa có dữ liệu")
        self.media_distribution_bar.setAccessibleDescription(
            f"Đã lưu {downloaded_ratio * 100:.1f}%, đang chờ {pending_ratio * 100:.1f}%, "
            f"cần thử lại hoặc lỗi {attention_ratio * 100:.1f}%."
        )

        if not counts:
            self.counts_label.setText("Chưa có tệp phương tiện nào được ghi nhận.")
            return
        labels = {
            "downloaded": "Đã lưu",
            "pending": "Chờ tải",
            "downloading": "Đang tải",
            "retry_wait": "Chờ thử lại",
            "failed": "Lỗi tải",
            "expired": "Hết hạn",
            "skipped_too_large": "Vượt giới hạn",
            "missing": "Thiếu tệp",
        }
        self.counts_label.setText(
            "Chi tiết: " + " • ".join(f"{labels.get(state, state)}: {count}" for state, count in sorted(counts.items()))
        )

    def set_disk_usage(self, total_bytes: int) -> None:
        self.kpi_disk.setText(_format_bytes(total_bytes))

    def set_verification(self, count: int, problems: list[str]) -> None:
        object_name = "VerificationSuccess" if count == 0 else "VerificationDanger"
        if self.verification_label.objectName() != object_name:
            self.verification_label.setObjectName(object_name)
            self.verification_label.style().unpolish(self.verification_label)
            self.verification_label.style().polish(self.verification_label)
        if count == 0:
            self.verification_label.setText("Archive hợp lệ • Toàn bộ checksum SHA-256 đều khớp.")
        else:
            self.verification_label.setText(
                f"Phát hiện {count} tệp cần kiểm tra: {', '.join(problems[:5])}"
            )
