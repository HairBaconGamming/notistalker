from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget


class StickerCropEditor(QWidget):
    """Square 1:1 sticker crop editor modeled on Frame Studio (sticker-maker).

    Supports dragging the square box to reposition, dragging any of the 4
    corners to resize at strict 1:1 ratio, switching between crop/pan mode,
    zooming (0.5x–4.0x) with mouse wheel or buttons, and numeric pixel controls.
    """

    cropChanged = Signal(tuple)
    cropPreviewChanged = Signal(tuple)
    zoomChanged = Signal(float)
    imageLoaded = Signal(tuple)
    loadFailed = Signal(str)

    MIN_DISPLAY_SIDE = 24
    MIN_CROP_PIXELS = 16
    HANDLE_HIT = 16
    PADDING = 8
    MIN_ZOOM = 0.5
    MAX_ZOOM = 4.0

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("StickerCropEditor")
        self.setAccessibleName("Vùng cắt sticker vuông 1:1")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setMinimumSize(180, 180)
        self.setMouseTracking(True)
        self._image = QImage()
        self._source_size: tuple[int, int] = (0, 0)
        self._crop = (0.0, 0.0, 1.0)
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._mode = "crop"
        self._drag: dict[str, object] | None = None

    # -- data ---------------------------------------------------------
    def load(self, path: Path) -> None:
        self.clear()
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        original_size = reader.size()
        if original_size.isValid() and max(original_size.width(), original_size.height()) > 1400:
            scale = 1400 / max(original_size.width(), original_size.height())
            reader.setScaledSize(
                QSize(max(1, round(original_size.width() * scale)), max(1, round(original_size.height() * scale)))
            )
        image = reader.read()
        if image.isNull():
            self.loadFailed.emit(reader.errorString() or "Không đọc được ảnh để cắt.")
            return
        self._image = image
        self._source_size = (
            (original_size.width(), original_size.height())
            if original_size.isValid() and original_size.width() > 0 and original_size.height() > 0
            else (image.width(), image.height())
        )
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._crop = self._centered_crop()
        self.imageLoaded.emit(self._source_size)
        self.zoomChanged.emit(self._zoom)
        self.update()
        self.cropChanged.emit(self.crop())

    def clear(self) -> None:
        self._image = QImage()
        self._source_size = (0, 0)
        self._crop = (0.0, 0.0, 1.0)
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._drag = None
        self.update()

    def has_image(self) -> bool:
        return not self._image.isNull()

    def source_size(self) -> tuple[int, int]:
        return self._source_size if self.has_image() else (0, 0)

    def crop(self) -> tuple[float, float, float]:
        return self._crop

    def set_crop(self, crop: tuple[float, float, float]) -> None:
        left, top, extent = (float(value) for value in crop)
        self._crop = self._normalize(left, top, extent)
        self.update()

    def crop_pixels(self) -> tuple[int, int, int]:
        w, h = self.source_size()
        if w <= 0 or h <= 0:
            return (0, 0, 0)
        left, top, extent = self._crop
        side = max(1, min(min(w, h), round(extent * w)))
        x = max(0, min(w - side, round(left * w)))
        y = max(0, min(h - side, round(top * h)))
        return (x, y, side)

    def set_crop_pixels(self, x: int, y: int, side: int, *, emit: bool = True) -> None:
        w, h = self.source_size()
        if w <= 0 or h <= 0:
            return
        max_side = min(w, h)
        min_side = min(self.MIN_CROP_PIXELS, max_side)
        clamped_side = max(min_side, min(int(side), max_side))
        clamped_x = max(0, min(int(x), w - clamped_side))
        clamped_y = max(0, min(int(y), h - clamped_side))
        self._crop = self._normalize(clamped_x / w, clamped_y / h, clamped_side / w)
        self.update()
        if emit:
            self.cropChanged.emit(self.crop())

    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        self._mode = "pan" if mode == "pan" else "crop"
        self.unsetCursor()
        self.update()

    def zoom(self) -> float:
        return self._zoom

    def set_zoom(self, value: float) -> None:
        if self._image.isNull():
            return
        clamped = max(self.MIN_ZOOM, min(self.MAX_ZOOM, float(value)))
        if abs(clamped - self._zoom) < 1e-4:
            return
        self._zoom = clamped
        if self._zoom <= 1.0:
            self._pan = QPointF(0.0, 0.0)
        self.zoomChanged.emit(self._zoom)
        self.update()

    def zoom_by(self, delta: float) -> None:
        if self._image.isNull():
            return
        old_zoom = self._zoom
        next_zoom = max(self.MIN_ZOOM, min(self.MAX_ZOOM, old_zoom + float(delta)))
        if abs(next_zoom - old_zoom) < 1e-4:
            return
        # Match sticker-maker: keep crop centered around viewport when zooming in/out
        old_rect = self._image_rect()
        left, top, extent = self._crop
        center_before = QPointF(
            old_rect.left() + (left + extent / 2) * old_rect.width(),
            old_rect.top() + (top + extent * self._aspect_ratio() / 2) * old_rect.height(),
        )
        self._zoom = next_zoom
        new_extent = self._normalize(left, top, max(self._min_extent(), extent * old_zoom / next_zoom))[2]
        cx_frac = left + extent / 2
        cy_frac = top + extent * self._aspect_ratio() / 2
        new_left = cx_frac - new_extent / 2
        new_top = cy_frac - new_extent * self._aspect_ratio() / 2
        self._crop = self._normalize(new_left, new_top, new_extent)
        if next_zoom <= 1.0:
            self._pan = QPointF(0.0, 0.0)
        else:
            new_rect = self._image_rect()
            nl, nt, ne = self._crop
            center_after = QPointF(
                new_rect.left() + (nl + ne / 2) * new_rect.width(),
                new_rect.top() + (nt + ne * self._aspect_ratio() / 2) * new_rect.height(),
            )
            self._pan += center_before - center_after
        self.zoomChanged.emit(self._zoom)
        self.update()
        self.cropChanged.emit(self.crop())

    def reset_crop(self) -> None:
        if self._image.isNull():
            return
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._crop = self._centered_crop()
        self.zoomChanged.emit(self._zoom)
        self.update()
        self.cropChanged.emit(self.crop())

    # -- geometry -----------------------------------------------------
    def _aspect_ratio(self) -> float:
        if self._image.isNull() or self._image.height() <= 0:
            return 1.0
        return self._image.width() / self._image.height()

    def _max_extent(self) -> float:
        if self._image.isNull() or self._image.width() <= 0:
            return 1.0
        return min(1.0, self._image.height() / self._image.width())

    def _min_extent(self) -> float:
        w, h = self.source_size()
        if w <= 0:
            return 0.05
        return max(0.02, min(self._max_extent(), min(self.MIN_CROP_PIXELS, min(w, h)) / w))

    def _centered_crop(self) -> tuple[float, float, float]:
        extent = self._max_extent()
        v_extent = extent * self._aspect_ratio()
        return (max(0.0, (1.0 - extent) / 2), max(0.0, (1.0 - v_extent) / 2), extent)

    def _normalize(self, left: float, top: float, extent: float) -> tuple[float, float, float]:
        extent = max(0.01, min(extent, self._max_extent()))
        v_extent = extent * self._aspect_ratio()
        left = max(0.0, min(left, max(0.0, 1.0 - extent)))
        top = max(0.0, min(top, max(0.0, 1.0 - v_extent)))
        return (left, top, extent)

    def _image_rect(self) -> QRectF:
        if self._image.isNull():
            return QRectF()
        available = QRectF(self.rect()).adjusted(self.PADDING, self.PADDING, -self.PADDING, -self.PADDING)
        width, height = self._image.width(), self._image.height()
        scale = min(available.width() / width, available.height() / height) * self._zoom
        draw_w = max(1.0, width * scale)
        draw_h = max(1.0, height * scale)
        return QRectF(
            available.left() + (available.width() - draw_w) / 2 + self._pan.x(),
            available.top() + (available.height() - draw_h) / 2 + self._pan.y(),
            draw_w,
            draw_h,
        )

    def _crop_rect(self) -> QRectF:
        image = self._image_rect()
        if image.isEmpty():
            return QRectF()
        left, top, extent = self._crop
        side = extent * image.width()
        return QRectF(image.left() + left * image.width(), image.top() + top * image.height(), side, side)

    # -- painting -----------------------------------------------------
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        palette = self.palette()
        background = palette.color(QPalette.ColorRole.Base)
        border = palette.color(QPalette.ColorRole.Mid)
        radius = 10.0
        frame = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(frame, radius, radius)
        painter.fillPath(path, background)
        painter.setPen(QPen(border, 1))
        painter.drawPath(path)
        if self._image.isNull():
            painter.setPen(QPen(palette.color(QPalette.ColorRole.PlaceholderText), 1))
            painter.drawText(
                frame.adjusted(16, 16, -16, -16),
                int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
                "Chọn ảnh hoặc GIF để cắt khung vuông 1:1",
            )
            return
        painter.save()
        painter.setClipPath(path)
        image_rect = self._image_rect()
        # Subtle checkerboard behind transparent pixels so transparency is visible
        cell = 10
        c_light = QColor(232, 236, 240)
        c_dark = QColor(208, 214, 222)
        left_px = int(image_rect.left())
        top_px = int(image_rect.top())
        right_px = int(image_rect.right()) + 1
        bottom_px = int(image_rect.bottom()) + 1
        for gy in range(top_px, bottom_px, cell):
            for gx in range(left_px, right_px, cell):
                is_even = (((gx - left_px) // cell) + ((gy - top_px) // cell)) % 2 == 0
                painter.fillRect(
                    QRectF(gx, gy, min(cell, right_px - gx), min(cell, bottom_px - gy)),
                    c_light if is_even else c_dark,
                )
        painter.drawImage(image_rect, self._image)
        crop_rect = self._crop_rect()
        shade = QColor(14, 24, 22, 130)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shade)
        painter.drawRect(QRectF(frame.left(), frame.top(), frame.width(), max(0.0, crop_rect.top() - frame.top())))
        painter.drawRect(
            QRectF(frame.left(), crop_rect.bottom(), frame.width(), max(0.0, frame.bottom() - crop_rect.bottom()))
        )
        painter.drawRect(
            QRectF(frame.left(), crop_rect.top(), max(0.0, crop_rect.left() - frame.left()), crop_rect.height())
        )
        painter.drawRect(
            QRectF(crop_rect.right(), crop_rect.top(), max(0.0, frame.right() - crop_rect.right()), crop_rect.height())
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 240), 2))
        painter.drawRect(crop_rect)
        painter.setPen(QPen(QColor(255, 255, 255, 100), 1))
        for index in (1, 2):
            x = crop_rect.left() + crop_rect.width() * index / 3
            y = crop_rect.top() + crop_rect.height() * index / 3
            painter.drawLine(QPointF(x, crop_rect.top()), QPointF(x, crop_rect.bottom()))
            painter.drawLine(QPointF(crop_rect.left(), y), QPointF(crop_rect.right(), y))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 245))
        for corner in (
            crop_rect.topLeft(),
            crop_rect.topRight(),
            crop_rect.bottomLeft(),
            crop_rect.bottomRight(),
        ):
            painter.drawRect(QRectF(corner.x() - 4.5, corner.y() - 4.5, 9, 9))
        painter.restore()

    # -- interaction --------------------------------------------------
    def _hit_corner(self, point: QPointF) -> str:
        rect = self._crop_rect()
        corners = (
            ("tl", rect.topLeft()),
            ("tr", rect.topRight()),
            ("bl", rect.bottomLeft()),
            ("br", rect.bottomRight()),
        )
        for name, pt in corners:
            if abs(point.x() - pt.x()) <= self.HANDLE_HIT and abs(point.y() - pt.y()) <= self.HANDLE_HIT:
                return name
        return ""

    def mousePressEvent(self, event) -> None:
        if self._image.isNull() or event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.position()
        if self._mode == "pan":
            self._drag = {"kind": "pan", "start": point, "crop": self._crop, "pan": QPointF(self._pan)}
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        corner = self._hit_corner(point)
        if corner:
            kind = f"resize_{corner}"
        elif self._crop_rect().contains(point):
            kind = "move"
        else:
            return
        self._drag = {"kind": kind, "start": point, "crop": self._crop, "pan": QPointF(self._pan)}
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        point = event.position()
        if self._image.isNull():
            return
        if self._drag is None:
            if self._mode == "pan":
                self.setCursor(Qt.CursorShape.OpenHandCursor)
                return
            corner = self._hit_corner(point)
            if corner in {"tl", "br"}:
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif corner in {"tr", "bl"}:
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
            elif self._crop_rect().contains(point):
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.unsetCursor()
            return
        kind = str(self._drag["kind"])
        start: QPointF = self._drag["start"]  # type: ignore[assignment]
        if kind == "pan":
            origin_pan: QPointF = self._drag["pan"]  # type: ignore[assignment]
            self._pan = QPointF(origin_pan.x() + (point.x() - start.x()), origin_pan.y() + (point.y() - start.y()))
            self.update()
            event.accept()
            return

        image = self._image_rect()
        origin = self._drag["crop"]  # type: ignore[assignment]
        left, top, extent = origin
        dx = (point.x() - start.x()) / max(1.0, image.width())
        dy = (point.y() - start.y()) / max(1.0, image.height())
        ratio = self._aspect_ratio()
        dy_w = dy / ratio if ratio else dy
        minimum = max(self._min_extent(), self.MIN_DISPLAY_SIDE / max(1.0, image.width()))
        if kind == "move":
            self._crop = self._normalize(left + dx, top + dy, extent)
        elif kind == "resize_br":
            delta = dx if abs(dx) >= abs(dy_w) else dy_w
            max_side = min(1.0 - left, (1.0 - top) / ratio if ratio else 1.0 - top)
            next_ext = max(minimum, min(extent + delta, max_side, self._max_extent()))
            self._crop = self._normalize(left, top, next_ext)
        elif kind == "resize_tl":
            right = left + extent
            bottom = top + extent * ratio
            delta = (-dx) if abs(dx) >= abs(dy_w) else (-dy_w)
            max_side = min(right, bottom / ratio if ratio else bottom)
            next_ext = max(minimum, min(extent + delta, max_side, self._max_extent()))
            self._crop = self._normalize(right - next_ext, bottom - next_ext * ratio, next_ext)
        elif kind == "resize_tr":
            bottom = top + extent * ratio
            delta = dx if abs(dx) >= abs(dy_w) else (-dy_w)
            max_side = min(1.0 - left, bottom / ratio if ratio else bottom)
            next_ext = max(minimum, min(extent + delta, max_side, self._max_extent()))
            self._crop = self._normalize(left, bottom - next_ext * ratio, next_ext)
        elif kind == "resize_bl":
            right = left + extent
            delta = (-dx) if abs(dx) >= abs(dy_w) else dy_w
            max_side = min(right, (1.0 - top) / ratio if ratio else 1.0 - top)
            next_ext = max(minimum, min(extent + delta, max_side, self._max_extent()))
            self._crop = self._normalize(right - next_ext, top, next_ext)
        self.cropPreviewChanged.emit(self.crop())
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if self._drag is None:
            return
        kind = str(self._drag["kind"])
        self._drag = None
        if kind == "pan":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        self.cropChanged.emit(self.crop())
        event.accept()

    def wheelEvent(self, event) -> None:
        if self._image.isNull():
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        if delta != 0:
            self.zoom_by(0.1 if delta > 0 else -0.1)
            event.accept()
            return
        super().wheelEvent(event)

    def leaveEvent(self, event) -> None:
        if self._drag is None:
            self.unsetCursor()
        super().leaveEvent(event)
