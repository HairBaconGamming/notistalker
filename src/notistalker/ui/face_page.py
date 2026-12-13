from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .icons import ToggleSwitch, make_badge_label


class FacePage(QWidget):
    enabledChanged = Signal(bool)
    thresholdChanged = Signal(float)
    autoLabelChanged = Signal(bool)
    refreshRequested = Signal()
    clusterRequested = Signal(int)
    labelRequested = Signal(int, str, str)
    suggestionRequested = Signal(str, bool)
    deleteRequested = Signal(int)
    cropRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.selected_cluster_id = 0
        self._rows_layout: QVBoxLayout | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 4, 12)
        layout.setSpacing(14)

        settings = QFrame(self)
        settings.setObjectName("Card")
        settings_layout = QVBoxLayout(settings)
        settings_layout.setContentsMargins(18, 16, 18, 16)
        settings_layout.setSpacing(10)
        top = QHBoxLayout()
        title = QLabel("Nhận diện khuôn mặt cục bộ", settings)
        title.setObjectName("CardTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.enabled_toggle = ToggleSwitch(parent=settings)
        self.enabled_toggle.toggled.connect(self.enabledChanged.emit)
        top.addWidget(self.enabled_toggle)
        settings_layout.addLayout(top)
        privacy = QLabel(
            "Chỉ xử lý sau khi bật. Crop và embeddings được lưu local, không xuất backup mặc định. "
            "Hosted vision vẫn có thể nhận ảnh theo setting provider hiện có.",
            settings,
        )
        privacy.setObjectName("Muted")
        privacy.setWordWrap(True)
        settings_layout.addWidget(privacy)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Ngưỡng so khớp", settings))
        self.threshold_spin = QDoubleSpinBox(settings)
        self.threshold_spin.setRange(0.0, 0.99)
        self.threshold_spin.setSingleStep(0.05)
        self.threshold_spin.setDecimals(2)
        self.threshold_spin.valueChanged.connect(self.thresholdChanged.emit)
        controls.addWidget(self.threshold_spin)
        self.auto_label_toggle = ToggleSwitch("Tự định danh khi có bằng chứng trực tiếp", settings)
        self.auto_label_toggle.toggled.connect(self.autoLabelChanged.emit)
        controls.addWidget(self.auto_label_toggle)
        controls.addStretch(1)
        settings_layout.addLayout(controls)
        layout.addWidget(settings)

        model_card = QFrame(self)
        model_card.setObjectName("Card")
        model_layout = QVBoxLayout(model_card)
        model_layout.setContentsMargins(18, 16, 18, 16)
        model_layout.setSpacing(9)
        model_top = QHBoxLayout()
        model_top.addWidget(QLabel("Model local", model_card))
        model_top.addStretch(1)
        self.model_badge = make_badge_label("Chưa tải", "BadgeNeutral")
        model_top.addWidget(self.model_badge)
        self.retry_button = QPushButton("Tải model / Thử lại", model_card)
        self.retry_button.setObjectName("FilterPill")
        self.retry_button.clicked.connect(lambda: self.enabledChanged.emit(True))
        model_top.addWidget(self.retry_button)
        model_layout.addLayout(model_top)
        self.model_detail = QLabel("", model_card)
        self.model_detail.setObjectName("Muted")
        self.model_detail.setWordWrap(True)
        model_layout.addWidget(self.model_detail)
        layout.addWidget(model_card)

        tools = QHBoxLayout()
        self.search_input = QLineEdit(self)
        self.search_input.setPlaceholderText("Tìm theo tên, nhãn hoặc user_id...")
        self.search_input.textChanged.connect(lambda _text: self.refreshRequested.emit())
        tools.addWidget(self.search_input, 1)
        self.filter_combo = QComboBox(self)
        self.filter_combo.addItem("Tất cả", "all")
        self.filter_combo.addItem("Chưa định danh", "unknown")
        self.filter_combo.addItem("Đã định danh", "confirmed")
        self.filter_combo.addItem("Chờ duyệt", "pending")
        self.filter_combo.currentIndexChanged.connect(lambda _index: self.refreshRequested.emit())
        tools.addWidget(self.filter_combo)
        layout.addLayout(tools)

        list_card = QFrame(self)
        list_card.setObjectName("Card")
        list_layout = QVBoxLayout(list_card)
        list_layout.setContentsMargins(12, 12, 12, 12)
        self._rows_layout = list_layout
        layout.addWidget(list_card, 1)

        self.detail_card = QFrame(self)
        self.detail_card.setObjectName("SubCard")
        self.detail_layout = QVBoxLayout(self.detail_card)
        self.detail_layout.setContentsMargins(14, 12, 14, 12)
        self.detail_card.hide()
        layout.addWidget(self.detail_card)

        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(2500)
        self.refresh_timer.timeout.connect(self._poll)
        self.refresh_timer.start()

    def _poll(self) -> None:
        if self.isVisible():
            self.refreshRequested.emit()

    def filter_value(self) -> str:
        return str(self.filter_combo.currentData() or "all")

    def set_status(self, status: dict[str, Any]) -> None:
        configured = bool(status.get("configured_enabled", status.get("enabled")))
        self.enabled_toggle.blockSignals(True)
        self.enabled_toggle.setChecked(configured)
        self.enabled_toggle.blockSignals(False)
        self.auto_label_toggle.blockSignals(True)
        self.auto_label_toggle.setChecked(bool(status.get("auto_label", True)))
        self.auto_label_toggle.blockSignals(False)
        self.threshold_spin.blockSignals(True)
        self.threshold_spin.setValue(float(status.get("similarity_threshold") or 0.60))
        self.threshold_spin.blockSignals(False)
        state = str(status.get("state") or "empty")
        labels = {
            "empty": ("Chưa có model", "Chưa có model trên thiết bị. Tải một lần sau opt-in rồi chạy offline."),
            "loading": ("Đang tải", f"Đang tải và kiểm tra SHA-256 · {int(status.get('progress') or 0)}%"),
            "ready": ("Sẵn sàng", "ONNX local · Một worker · Tối đa 5 khuôn mặt/ảnh"),
            "error": ("Lỗi model", str(status.get("error") or "Không thể tải model.")),
        }
        badge, detail = labels.get(state, labels["empty"])
        self.model_badge.setText(badge)
        self.model_detail.setText(detail)
        self.retry_button.setVisible(state in {"empty", "error"})

    def set_clusters(self, payload: dict[str, Any]) -> None:
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        items = payload.get("items") or []
        if not items:
            empty = QLabel("Chưa có cụm phù hợp. Ảnh realtime mới sẽ xuất hiện sau khi Face AI phân tích.", self)
            empty.setObjectName("Muted")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignCenter)
            self._rows_layout.addWidget(empty)
            return
        for cluster in items:
            row = QFrame(self)
            row.setObjectName("SubCard")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(10, 9, 10, 9)
            initials = "".join(part[:1] for part in str(cluster.get("display_name") or cluster.get("label") or "?").split())[:2].upper() or "?"
            avatar = QLabel(initials, row)
            avatar.setObjectName("AvatarBadge")
            avatar.setFixedSize(46, 46)
            avatar.setAlignment(Qt.AlignCenter)
            row_layout.addWidget(avatar)
            info = QVBoxLayout()
            name = QLabel(str(cluster.get("display_name") or cluster.get("prompt_label") or cluster.get("label")), row)
            name.setObjectName("CardTitle")
            info.addWidget(name)
            meta = QLabel(
                f"{cluster.get('label')} · {cluster.get('sample_count', 0)} mẫu · {cluster.get('prompt_label')}",
                row,
            )
            meta.setObjectName("Muted")
            meta.setWordWrap(True)
            info.addWidget(meta)
            row_layout.addLayout(info, 1)
            if int(cluster.get("pending_count") or 0):
                badge = make_badge_label("Chờ duyệt", "BadgeWarning")
                row_layout.addWidget(badge)
            button = QPushButton("Quản lý", row)
            button.setObjectName("FilterPill")
            button.clicked.connect(lambda _checked=False, cid=int(cluster["cluster_id"]): self.clusterRequested.emit(cid))
            row_layout.addWidget(button)
            self._rows_layout.addWidget(row)
        self._rows_layout.addStretch(1)

    def set_cluster_detail(self, payload: dict[str, Any] | None) -> None:
        while self.detail_layout.count():
            item = self.detail_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        if not payload:
            self.detail_card.hide()
            return
        cluster = payload["cluster"]
        self.selected_cluster_id = int(cluster["cluster_id"])
        self.detail_card.show()
        title = QLabel(f"Gán nhãn cho {cluster.get('label')}", self.detail_card)
        title.setObjectName("CardTitle")
        self.detail_layout.addWidget(title)
        form = QHBoxLayout()
        self.uid_input = QLineEdit(str(cluster.get("user_id") or ""), self.detail_card)
        self.uid_input.setPlaceholderText("Zalo user_id")
        self.name_input = QLineEdit(str(cluster.get("display_name") or ""), self.detail_card)
        self.name_input.setPlaceholderText("Tên hiển thị trong ngữ cảnh AI")
        form.addWidget(self.uid_input)
        form.addWidget(self.name_input, 1)
        save = QPushButton("Lưu nhãn", self.detail_card)
        save.setObjectName("Primary")
        save.clicked.connect(self._save_label)
        form.addWidget(save)
        delete = QPushButton("Xóa cụm", self.detail_card)
        delete.setObjectName("DangerOutline")
        delete.clicked.connect(self._confirm_delete)
        form.addWidget(delete)
        self.detail_layout.addLayout(form)

        samples = payload.get("samples") or []
        if samples:
            sample = samples[0]
            crop = QPushButton("Xem ảnh crop gần nhất", self.detail_card)
            crop.setObjectName("FilterPill")
            crop.clicked.connect(lambda: self.cropRequested.emit(str(sample["observation_id"])))
            self.detail_layout.addWidget(crop)
        self.crop_label = QLabel(self.detail_card)
        self.crop_label.setAlignment(Qt.AlignCenter)
        self.crop_label.hide()
        self.detail_layout.addWidget(self.crop_label)

        for suggestion in payload.get("suggestions") or []:
            if suggestion.get("status") not in {"pending", "conflict"}:
                continue
            evidence = QLabel(
                f"Gợi ý: {suggestion.get('proposed_display_name') or suggestion.get('proposed_user_id') or 'Cần review'}\n"
                f"{suggestion.get('evidence_text') or 'Bằng chứng chưa đủ rõ.'}",
                self.detail_card,
            )
            evidence.setObjectName("Muted")
            evidence.setWordWrap(True)
            self.detail_layout.addWidget(evidence)
            actions = QHBoxLayout()
            accept = QPushButton("Chấp nhận", self.detail_card)
            accept.setObjectName("Primary")
            accept.setEnabled(bool(suggestion.get("proposed_user_id") and suggestion.get("proposed_display_name")))
            accept.clicked.connect(lambda _checked=False, sid=suggestion["suggestion_id"]: self.suggestionRequested.emit(sid, True))
            reject = QPushButton("Từ chối", self.detail_card)
            reject.setObjectName("FilterPill")
            reject.clicked.connect(lambda _checked=False, sid=suggestion["suggestion_id"]: self.suggestionRequested.emit(sid, False))
            actions.addWidget(accept)
            actions.addWidget(reject)
            actions.addStretch(1)
            self.detail_layout.addLayout(actions)

    def _save_label(self) -> None:
        if self.selected_cluster_id:
            self.labelRequested.emit(self.selected_cluster_id, self.uid_input.text().strip(), self.name_input.text().strip())

    def _confirm_delete(self) -> None:
        if not self.selected_cluster_id:
            return
        answer = QMessageBox.question(self, "Xóa cụm khuôn mặt", "Xóa toàn bộ embeddings và crop của cụm này?")
        if answer == QMessageBox.Yes:
            self.deleteRequested.emit(self.selected_cluster_id)

    def set_crop_preview(self, path: Path | None) -> None:
        if not hasattr(self, "crop_label") or path is None:
            return
        pixmap = QPixmap(str(path))
        if not pixmap.isNull():
            self.crop_label.setPixmap(pixmap.scaled(240, 240, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.crop_label.show()
