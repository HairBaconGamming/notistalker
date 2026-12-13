from __future__ import annotations

import inspect
import threading
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .animated_image import AnimatedImageLabel
from .icons import render_icon
from .sticker_crop import StickerCropEditor


STICKER_FILE_FILTER = "Ảnh và GIF (*.jpg *.jpeg *.png *.webp *.gif)"
# Zalo custom stickers are square and only accept these sizes.
STICKER_SIZES = (128, 256, 384, 512)
DEFAULT_STICKER_SIZE = 256


class _ConversionSignals(QObject):
    progress = Signal(int, int, int)
    finished = Signal(int, object, str, str)


class _ConversionTask(QRunnable):
    def __init__(
        self,
        generation: int,
        converter: Callable[..., Any],
        source: Path,
        output_dir: Path,
        cancel: threading.Event,
        signals: _ConversionSignals,
        *,
        remove_background: bool = False,
        crop: tuple[float, float, float] | None = None,
        size: int | None = None,
    ):
        super().__init__()
        self._generation = generation
        self._converter = converter
        self._source = source
        self._output_dir = output_dir
        self._cancel = cancel
        self._signals = signals
        self._remove_background = remove_background
        self._crop = crop
        self._size = size

    def _accepted_keywords(self) -> set[str]:
        """Keywords the converter understands, so older callables keep working."""
        try:
            params = inspect.signature(self._converter).parameters
        except (TypeError, ValueError):
            return set()
        if any(param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()):
            return {"*"}
        return {
            name
            for name, param in params.items()
            if param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }

    def run(self) -> None:
        def emit_progress(current: int, total: int) -> None:
            self._signals.progress.emit(self._generation, current, total)

        accepted = self._accepted_keywords()
        options: dict[str, Any] = {}
        if "*" in accepted or "remove_background" in accepted:
            options["remove_background"] = self._remove_background
        if "*" in accepted or "crop" in accepted:
            options["crop"] = self._crop
        if "*" in accepted or "size" in accepted:
            options["size"] = self._size
        try:
            result = self._converter(
                self._source,
                self._output_dir,
                self._cancel,
                emit_progress,
                **options,
            )
        except Exception as error:
            code = str(getattr(error, "code", "convert_failed"))
            message = str(getattr(error, "message", error) or "Không thể tạo sticker từ tệp này.")
            self._signals.finished.emit(self._generation, None, code, message)
            return
        self._signals.finished.emit(self._generation, result, "", "")


class StickerCreator(QWidget):
    stickerReady = Signal(object)
    cancelled = Signal()

    def __init__(
        self,
        converter: Callable[..., Any],
        output_dir: Path,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("StickerCreator")
        self.setAccessibleName("Tạo sticker từ ảnh hoặc GIF")
        self._converter = converter
        self._output_dir = Path(output_dir)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._generation = 0
        self._cancel: threading.Event | None = None
        self._signals: _ConversionSignals | None = None
        self._source: Path | None = None
        self._converted: Any | None = None
        self._crop: tuple[float, float, float] | None = None
        self._syncing_crop_controls = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        body = QHBoxLayout()
        body.setSpacing(14)
        root.addLayout(body)

        source_panel = QVBoxLayout()
        source_panel.setSpacing(9)
        self.choose_button = QPushButton("Chọn ảnh hoặc GIF", self)
        self.choose_button.setObjectName("Primary")
        self.choose_button.setIcon(render_icon("image", "#FFFFFF", size=17))
        self.choose_button.setAccessibleName("Chọn ảnh hoặc GIF từ máy")
        self.choose_button.clicked.connect(self.choose_file)
        source_panel.addWidget(self.choose_button)

        self.drop_hint = QLabel("PNG, JPG, WebP tĩnh hoặc GIF · tối đa 50 MB", self)
        self.drop_hint.setObjectName("StickerDropZone")
        self.drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.drop_hint.setWordWrap(True)
        self.drop_hint.setMinimumHeight(64)
        source_panel.addWidget(self.drop_hint)

        self.file_label = QLabel("Chưa chọn tệp", self)
        self.file_label.setObjectName("StickerFileMeta")
        self.file_label.setTextFormat(Qt.TextFormat.PlainText)
        source_panel.addWidget(self.file_label)

        info = QVBoxLayout()
        info.setSpacing(4)
        for text in (
            "Vùng cắt luôn vuông 1:1 đúng chuẩn sticker Zalo.",
            "Kéo ô vuông để dời vị trí, kéo 4 góc hoặc chỉnh X/Y/Cỡ để đổi kích cỡ cắt.",
            "Hỗ trợ tách nền trong suốt hoặc giữ viền trắng; GIF giữ khung và vòng lặp.",
        ):
            label = QLabel(f"✓  {text}", self)
            label.setObjectName("Muted")
            label.setWordWrap(True)
            info.addWidget(label)
        source_panel.addLayout(info)

        self.no_bg_checkbox = QCheckBox("Không nền (tách nền trong suốt)", self)
        self.no_bg_checkbox.setObjectName("StickerNoBgCheck")
        self.no_bg_checkbox.setAccessibleName("Tạo sticker không nền trong suốt")
        self.no_bg_checkbox.setChecked(True)
        self.no_bg_checkbox.toggled.connect(self._on_no_bg_toggled)
        source_panel.addWidget(self.no_bg_checkbox)

        # Position & square crop size controls (1:1) modeled on sticker-maker
        crop_controls_row = QHBoxLayout()
        crop_controls_row.setSpacing(6)
        self.crop_x_spin = QSpinBox(self)
        self.crop_x_spin.setPrefix("X ")
        self.crop_x_spin.setSuffix(" px")
        self.crop_x_spin.setAccessibleName("Vị trí ngang vùng cắt")
        self.crop_x_spin.setRange(0, 0)
        self.crop_x_spin.valueChanged.connect(self._on_crop_spin_changed)

        self.crop_y_spin = QSpinBox(self)
        self.crop_y_spin.setPrefix("Y ")
        self.crop_y_spin.setSuffix(" px")
        self.crop_y_spin.setAccessibleName("Vị trí dọc vùng cắt")
        self.crop_y_spin.setRange(0, 0)
        self.crop_y_spin.valueChanged.connect(self._on_crop_spin_changed)

        self.crop_side_spin = QSpinBox(self)
        self.crop_side_spin.setPrefix("Cỡ ")
        self.crop_side_spin.setSuffix(" px")
        self.crop_side_spin.setAccessibleName("Kích cỡ cạnh vuông cắt 1:1")
        self.crop_side_spin.setRange(16, 16)
        self.crop_side_spin.valueChanged.connect(self._on_crop_spin_changed)

        crop_controls_row.addWidget(self.crop_x_spin, 1)
        crop_controls_row.addWidget(self.crop_y_spin, 1)
        crop_controls_row.addWidget(self.crop_side_spin, 1)
        source_panel.addLayout(crop_controls_row)

        size_row = QHBoxLayout()
        size_row.setSpacing(8)
        size_label = QLabel("Kích thước xuất (1:1)", self)
        size_label.setObjectName("Muted")
        size_row.addWidget(size_label, 1)
        self.size_combo = QComboBox(self)
        self.size_combo.setAccessibleName("Kích thước sticker vuông")
        for side in STICKER_SIZES:
            self.size_combo.addItem(f"{side} × {side}", side)
        self.size_combo.setCurrentIndex(STICKER_SIZES.index(DEFAULT_STICKER_SIZE))
        size_row.addWidget(self.size_combo)
        source_panel.addLayout(size_row)

        self.progress = QProgressBar(self)
        self.progress.setObjectName("StickerProgress")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.hide()
        source_panel.addWidget(self.progress)

        self.cancel_button = QPushButton("Hủy xử lý", self)
        self.cancel_button.setObjectName("SmallAction")
        self.cancel_button.setAccessibleName("Hủy xử lý sticker")
        self.cancel_button.clicked.connect(self.cancel_conversion)
        self.cancel_button.hide()
        source_panel.addWidget(self.cancel_button)

        self.error_label = QLabel("", self)
        self.error_label.setObjectName("StickerError")
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        source_panel.addWidget(self.error_label)
        source_panel.addStretch(1)
        body.addLayout(source_panel, 1)

        preview_panel = QVBoxLayout()
        preview_panel.setSpacing(8)
        self.crop_editor = StickerCropEditor(self)
        self.crop_editor.setFixedSize(256, 256)
        preview_panel.addWidget(self.crop_editor, 0, Qt.AlignmentFlag.AlignHCenter)

        # Stage toolbar modeled on sticker-maker (Vùng cắt / Di chuyển / Zoom / Đặt lại)
        stage_toolbar = QHBoxLayout()
        stage_toolbar.setSpacing(4)
        self.crop_mode_button = QPushButton("Vùng cắt", self)
        self.crop_mode_button.setObjectName("FilterPill")
        self.crop_mode_button.setCheckable(True)
        self.crop_mode_button.setChecked(True)
        self.crop_mode_button.setAccessibleName("Chế độ di chuyển và kéo góc vùng cắt")
        self.crop_mode_button.clicked.connect(lambda: self._set_stage_mode("crop"))

        self.pan_mode_button = QPushButton("Di chuyển", self)
        self.pan_mode_button.setObjectName("FilterPill")
        self.pan_mode_button.setCheckable(True)
        self.pan_mode_button.setAccessibleName("Chế độ di chuyển ảnh trong khung nhìn")
        self.pan_mode_button.clicked.connect(lambda: self._set_stage_mode("pan"))

        self.zoom_out_button = QPushButton("−", self)
        self.zoom_out_button.setObjectName("SmallAction")
        self.zoom_out_button.setFixedWidth(28)
        self.zoom_out_button.setAccessibleName("Thu nhỏ ảnh")
        self.zoom_out_button.clicked.connect(lambda: self.crop_editor.zoom_by(-0.15))

        self.zoom_label = QLabel("100%", self)
        self.zoom_label.setObjectName("Muted")
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setMinimumWidth(40)

        self.zoom_in_button = QPushButton("＋", self)
        self.zoom_in_button.setObjectName("SmallAction")
        self.zoom_in_button.setFixedWidth(28)
        self.zoom_in_button.setAccessibleName("Phóng to ảnh")
        self.zoom_in_button.clicked.connect(lambda: self.crop_editor.zoom_by(0.15))

        self.reset_crop_button = QPushButton("Đặt lại", self)
        self.reset_crop_button.setObjectName("SmallAction")
        self.reset_crop_button.setAccessibleName("Đặt lại vùng cắt vuông mặc định")
        self.reset_crop_button.clicked.connect(lambda: self.crop_editor.reset_crop())

        stage_toolbar.addWidget(self.crop_mode_button)
        stage_toolbar.addWidget(self.pan_mode_button)
        stage_toolbar.addStretch(1)
        stage_toolbar.addWidget(self.zoom_out_button)
        stage_toolbar.addWidget(self.zoom_label)
        stage_toolbar.addWidget(self.zoom_in_button)
        stage_toolbar.addWidget(self.reset_crop_button)
        preview_panel.addLayout(stage_toolbar)

        self.crop_hint = QLabel("Kéo ô vuông để dời vị trí · kéo 4 góc để đổi cỡ · lăn chuột để thu phóng", self)
        self.crop_hint.setObjectName("Muted")
        self.crop_hint.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.crop_hint.setWordWrap(True)
        preview_panel.addWidget(self.crop_hint)

        result_row = QHBoxLayout()
        result_row.setSpacing(8)
        self.preview = AnimatedImageLabel(self)
        self.preview.setObjectName("StickerCreatorPreview")
        self.preview.setAccessibleName("Xem trước sticker")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setFixedSize(84, 84)
        self.preview.resize_target(84, 84)
        result_row.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignTop)

        self.meta_label = QLabel("Xem trước sẽ hiển thị tại đây", self)
        self.meta_label.setObjectName("StickerFileMeta")
        self.meta_label.setTextFormat(Qt.TextFormat.PlainText)
        self.meta_label.setWordWrap(True)
        self.meta_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        result_row.addWidget(self.meta_label, 1)
        preview_panel.addLayout(result_row)
        preview_panel.addStretch(1)
        body.addLayout(preview_panel, 0)

        self.send_note = QLabel(
            "Sticker gửi dưới dạng sticker Zalo vuông 1:1 · 128, 256, 384 hoặc 512 px.",
            self,
        )
        self.send_note.setObjectName("StickerSendNote")
        self.send_note.setWordWrap(True)
        root.addWidget(self.send_note)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.back_button = QPushButton("Trở lại", self)
        self.back_button.setObjectName("SmallAction")
        self.back_button.setAccessibleName("Trở lại bảng chọn sticker")
        self.back_button.clicked.connect(self.cancelled.emit)
        footer.addWidget(self.back_button)
        footer.addStretch(1)

        self.replace_button = QPushButton("Chọn tệp khác", self)
        self.replace_button.setObjectName("SmallAction")
        self.replace_button.clicked.connect(self.choose_file)
        footer.addWidget(self.replace_button)

        self.commit_button = QPushButton("Gửi và lưu", self)
        self.commit_button.setObjectName("Primary")
        self.commit_button.setIcon(render_icon("send", "#FFFFFF", size=16))
        self.commit_button.setAccessibleName("Gửi sticker và lưu vào bộ sưu tập")
        self.commit_button.clicked.connect(self._commit)
        self.commit_button.setEnabled(False)
        footer.addWidget(self.commit_button)
        root.addLayout(footer)

        self.crop_editor.cropChanged.connect(self._on_crop_changed)
        self.crop_editor.cropPreviewChanged.connect(lambda _c: self._sync_crop_spinboxes())
        self.crop_editor.zoomChanged.connect(lambda z: self.zoom_label.setText(f"{round(z * 100)}%"))
        self.size_combo.currentIndexChanged.connect(self._on_size_changed)
        self._sync_state()

    def set_commit_label(self, text: str) -> None:
        self.commit_button.setText(text)

    def load_source(
        self,
        path: Path,
        *,
        size: int | None = None,
        remove_background: bool | None = None,
    ) -> None:
        """Load a sticker/image file into the editor for 1:1 cropping and resizing."""
        self._source = Path(path)
        if remove_background is not None:
            self.no_bg_checkbox.blockSignals(True)
            self.no_bg_checkbox.setChecked(bool(remove_background))
            self.no_bg_checkbox.blockSignals(False)
        if size in STICKER_SIZES:
            self.size_combo.blockSignals(True)
            self.size_combo.setCurrentIndex(STICKER_SIZES.index(int(size)))
            self.size_combo.blockSignals(False)
        self.crop_editor.blockSignals(True)
        self.crop_editor.load(self._source)
        self.crop_editor.blockSignals(False)
        self.zoom_label.setText(f"{round(self.crop_editor.zoom() * 100)}%")
        self._crop = self.crop_editor.crop() if self.crop_editor.has_image() else None
        self._sync_crop_spinboxes()
        self._start_conversion()

    def choose_file(self) -> None:
        path, _selected_filter = QFileDialog.getOpenFileName(self, "Chọn ảnh hoặc GIF", "", STICKER_FILE_FILTER)
        if not path:
            return
        self.load_source(Path(path))

    def _set_stage_mode(self, mode: str) -> None:
        self.crop_editor.set_mode(mode)
        is_pan = self.crop_editor.mode() == "pan"
        self.crop_mode_button.setChecked(not is_pan)
        self.pan_mode_button.setChecked(is_pan)
        if is_pan:
            self.crop_hint.setText("Kéo ảnh để di chuyển trong khung nhìn · lăn chuột để thu phóng")
        else:
            self.crop_hint.setText("Kéo ô vuông để dời vị trí · kéo 4 góc để đổi cỡ · lăn chuột để thu phóng")

    def _sync_crop_spinboxes(self) -> None:
        self._syncing_crop_controls = True
        try:
            w, h = self.crop_editor.source_size()
            if w <= 0 or h <= 0:
                self.crop_x_spin.setRange(0, 0)
                self.crop_y_spin.setRange(0, 0)
                self.crop_side_spin.setRange(16, 16)
                return
            x, y, side = self.crop_editor.crop_pixels()
            max_side = min(w, h)
            min_side = min(self.crop_editor.MIN_CROP_PIXELS, max_side)
            self.crop_side_spin.setRange(min_side, max_side)
            self.crop_side_spin.setValue(side)
            self.crop_x_spin.setRange(0, max(0, w - side))
            self.crop_x_spin.setValue(x)
            self.crop_y_spin.setRange(0, max(0, h - side))
            self.crop_y_spin.setValue(y)
        finally:
            self._syncing_crop_controls = False

    def _on_crop_spin_changed(self, _value: int) -> None:
        if self._syncing_crop_controls or not self.crop_editor.has_image():
            return
        self.crop_editor.set_crop_pixels(
            self.crop_x_spin.value(),
            self.crop_y_spin.value(),
            self.crop_side_spin.value(),
            emit=True,
        )

    def _on_crop_changed(self, crop: object) -> None:
        self._crop = tuple(crop) if crop else None  # type: ignore[assignment]
        self._sync_crop_spinboxes()
        if self._source is not None:
            self._start_conversion()

    def _on_size_changed(self, _index: int) -> None:
        if self._source is not None:
            self._start_conversion()

    def _on_no_bg_toggled(self, _checked: bool) -> None:
        if self._source is not None:
            self._start_conversion()

    def _start_conversion(self) -> None:
        if self._source is None:
            return
        self.cancel_conversion()
        self._disconnect_signals()
        self._generation += 1
        generation = self._generation
        self._converted = None
        self._cancel = threading.Event()
        self.file_label.setText(self._source.name)
        self.meta_label.setText("Đang chuẩn bị xem trước…")
        self.error_label.hide()
        self.preview.deactivate()
        self.preview.setPixmap(QPixmap())
        self.preview.setText("Đang xử lý…")
        self.progress.setRange(0, 0)
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_button.show()
        self._sync_state()

        signals = _ConversionSignals()
        self._signals = signals
        signals.progress.connect(self._on_progress)
        signals.finished.connect(self._on_finished)
        task = _ConversionTask(
            generation,
            self._converter,
            self._source,
            self._output_dir,
            self._cancel,
            signals,
            remove_background=self.no_bg_checkbox.isChecked(),
            crop=self._crop,
            size=int(self.size_combo.currentData() or DEFAULT_STICKER_SIZE),
        )
        self._pool.start(task)

    def _disconnect_signals(self) -> None:
        if self._signals is not None:
            try:
                self._signals.progress.disconnect(self._on_progress)
                self._signals.finished.disconnect(self._on_finished)
            except (RuntimeError, TypeError):
                pass
            self._signals = None

    def cancel_conversion(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
        if self.progress.isVisible():
            self.meta_label.setText("Đang huỷ xử lý…")
            self.cancel_button.setEnabled(False)

    def _on_progress(self, generation: int, current: int, total: int) -> None:
        if generation != self._generation:
            return
        if total > 0:
            self.progress.setRange(0, 100)
            self.progress.setValue(max(0, min(100, int(current * 100 / total))))
        else:
            self.progress.setRange(0, 0)

    def _on_finished(self, generation: int, result: object, code: str, message: str) -> None:
        if generation != self._generation:
            return
        self._cancel = None
        self.progress.hide()
        self.cancel_button.hide()
        self.cancel_button.setEnabled(True)
        if code == "cancelled" or result is None and code in {"cancelled", "canceled"}:
            self._converted = None
            self.meta_label.setText("Đã huỷ tạo sticker.")
            self.preview.deactivate()
            self.preview.setPixmap(QPixmap())
            self.preview.setText("Đã huỷ")
            self._sync_state()
            return
        if result is None:
            self._converted = None
            self.error_label.setText(message or "Không thể tạo sticker từ tệp này.")
            self.error_label.show()
            self.meta_label.setText("Tệp không hợp lệ")
            self.preview.deactivate()
            self.preview.setPixmap(QPixmap())
            self.preview.setText("Không thể xem trước")
            self._sync_state()
            return

        self._converted = result
        self.error_label.hide()
        path = Path(str(getattr(result, "path")))
        mime = str(getattr(result, "mime", ""))
        self.preview.set_source(path, mime)
        self.preview.resize_target(84, 84)
        self.preview.activate()
        width = int(getattr(result, "width", 0) or 0)
        height = int(getattr(result, "height", 0) or 0)
        frames = int(getattr(result, "frame_count", 1) or 1)
        duration = int(getattr(result, "duration_ms", 0) or 0)
        details = [f"{width}×{height}"]
        if frames > 1:
            details.append(f"{frames} khung")
            if duration > 0:
                details.append(f"{duration / 1000:.1f} giây")
        else:
            details.append(mime or "ảnh tĩnh")
        self.meta_label.setText(" • ".join(details))
        self._sync_state()

    def _commit(self) -> None:
        if self._converted is not None:
            self.stickerReady.emit(self._converted)

    def _sync_state(self) -> None:
        busy = self.progress.isVisible()
        has_img = self.crop_editor.has_image()
        self.choose_button.setEnabled(not busy)
        self.replace_button.setEnabled(not busy)
        self.back_button.setEnabled(not busy)
        self.size_combo.setEnabled(not busy)
        self.crop_x_spin.setEnabled(not busy and has_img)
        self.crop_y_spin.setEnabled(not busy and has_img)
        self.crop_side_spin.setEnabled(not busy and has_img)
        self.crop_mode_button.setEnabled(has_img)
        self.pan_mode_button.setEnabled(has_img)
        self.zoom_out_button.setEnabled(has_img)
        self.zoom_in_button.setEnabled(has_img)
        self.reset_crop_button.setEnabled(not busy and has_img)
        self.crop_editor.setEnabled(not busy)
        self.commit_button.setEnabled(not busy and self._converted is not None)

    def hideEvent(self, event) -> None:
        self.cancel_conversion()
        self.preview.deactivate()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._converted is not None:
            self.preview.activate()

    def closeEvent(self, event) -> None:
        self.cancel_conversion()
        self._disconnect_signals()
        self.preview.cleanup()
        self._pool.clear()
        super().closeEvent(event)
