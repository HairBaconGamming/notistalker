from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
import weakref

from PIL import Image, ImageOps, ImageSequence
from shiboken6 import isValid
from PySide6.QtCore import QBuffer, QByteArray, QSize, Qt
from PySide6.QtGui import QImage, QImageReader, QMovie, QPixmap
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget


_ANIMATION_MIMES = {
    "image/gif": "gif",
    "image/webp": "webp",
}
_ANIMATION_FORMATS = {"gif", "webp"}
_BYTES_PER_PIXEL = 4


@dataclass(frozen=True)
class _SourceInfo:
    format: str | None
    frame_count: int
    frame_size: tuple[int, int]
    max_frame_pixels: int
    animated: bool
    animation_safe: bool
    first_frame_safe: bool


def _mime_format(mime: str | None) -> str | None:
    if not mime:
        return None
    normalized = mime.split(";", 1)[0].strip().lower()
    return _ANIMATION_MIMES.get(normalized)


def _signature_format(path: Path) -> str | None:
    try:
        with path.open("rb") as source:
            header = source.read(16)
    except OSError:
        return None
    return _signature_format_data(header)


def _signature_format_data(header: bytes) -> str | None:
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "webp"
    return None


class AnimatedImageLabel(QLabel):
    """A safe static/animated image label with a shared playback budget."""

    MAX_SOURCE_BYTES = 50 * 1024 * 1024
    MAX_FRAME_PIXELS = 16_000_000
    MAX_FRAMES = 512
    MAX_CUMULATIVE_PIXELS = 64_000_000
    MAX_RUNNING_MOVIES = 8
    MAX_ESTIMATED_FRAME_BYTES = 32 * 1024 * 1024

    # Values are weak so the playback coordinator never owns a widget.  The
    # ordered keys contain no references and represent activation recency.
    _registry: weakref.WeakValueDictionary[int, AnimatedImageLabel] = weakref.WeakValueDictionary()
    _lru: OrderedDict[int, None] = OrderedDict()
    _inspection_cache: OrderedDict[tuple[Any, ...], _SourceInfo] = OrderedDict()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.Widget)
        self.setObjectName("AnimatedImageLabel")
        self.setAccessibleName("Animated image")
        self.setAccessibleDescription("Displays a static or animated local image")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setScaledContents(False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setContentsMargins(0, 0, 0, 0)

        self._cleaned = False
        self._activation_requested = False
        self._source_path: Path | None = None
        self._source_format: str | None = None
        self._data_bytes: QByteArray | None = None
        self._data_buffer: QBuffer | None = None
        self._movie: QMovie | None = None
        self._static_image = QImage()
        self._frame_count = 0
        self._natural_size = QSize()
        self._target_size = QSize()
        self._estimated_frame_bytes = 0
        self._registry_ref: weakref.ReferenceType[AnimatedImageLabel] | None = None
        self._register()
        self.destroyed.connect(self._on_destroyed)

    @property
    def is_animated(self) -> bool:
        return not self._cleaned and self._movie is not None

    @property
    def movie(self) -> QMovie | None:
        return self._movie

    @property
    def frame_count(self) -> int:
        if self._movie is not None:
            return self._movie.frameCount()
        return self._frame_count

    @property
    def source_path(self) -> Path | None:
        return self._source_path

    def set_source(self, path: Path, mime: str | None = None) -> None:
        if self._cleaned:
            return

        source = Path(path)
        activate_after = self._activation_requested
        self._release_movie()
        self._close_data_buffer()
        self._source_path = source
        self._source_format = None
        self.setAccessibleDescription("Displays a static or animated local image")
        self._static_image = QImage()
        self._frame_count = 0
        self._natural_size = QSize()
        self.setPixmap(QPixmap())
        self.setText("")

        try:
            if not source.is_file() or source.stat().st_size > self.MAX_SOURCE_BYTES:
                self._show_placeholder("Ảnh vượt giới hạn hoặc không tồn tại")
                return
        except OSError:
            self._show_placeholder("Không tải được ảnh")
            return

        format_hint = _mime_format(mime) or _signature_format(source)
        info = self._inspect_source(source, format_hint)
        self._source_format = info.format or format_hint
        self._natural_size = QSize(*info.frame_size)

        if info.animated and info.animation_safe:
            movie = QMovie(str(source), QByteArray(self._source_format or ""), self)
            movie.setObjectName("AnimatedImageMovie")
            movie.setCacheMode(QMovie.CacheMode.CacheNone)
            if movie.isValid() and movie.frameCount() > 1:
                self._movie = movie
                self._frame_count = movie.frameCount()
                self._estimated_frame_bytes = info.max_frame_pixels * _BYTES_PER_PIXEL
                movie.frameChanged.connect(self._on_movie_frame)
                movie.error.connect(self._on_movie_error)
                self._configure_movie_size()
                if activate_after and self.isVisible():
                    self.activate()
                return
            movie.stop()
            movie.setFileName("")
            movie.deleteLater()

        if info.first_frame_safe:
            self._load_static_fallback()
        else:
            self._show_placeholder("Ảnh vượt giới hạn hoặc không hợp lệ")
            return

        if activate_after and self.isVisible():
            self.activate()

    def set_source_data(self, data: bytes | QByteArray, mime: str | None = None) -> None:
        if self._cleaned:
            return
        raw = bytes(data)
        activate_after = self._activation_requested
        self._release_movie()
        self._close_data_buffer()
        self._source_path = None
        self._source_format = None
        self.setAccessibleDescription("Displays a static or animated local image")
        self._static_image = QImage()
        self._frame_count = 0
        self._natural_size = QSize()
        self.setPixmap(QPixmap())
        self.setText("")
        if len(raw) > self.MAX_SOURCE_BYTES:
            self._show_placeholder("Ảnh vượt giới hạn hoặc không tồn tại")
            return
        self._data_bytes = QByteArray(raw)
        self._data_buffer = QBuffer(self._data_bytes, self)
        if not self._data_buffer.open(QBuffer.OpenModeFlag.ReadOnly):
            self._show_placeholder("Không tải được ảnh")
            return
        format_hint = _mime_format(mime) or _signature_format_data(raw[:16])
        info = self._inspect_data(raw, format_hint)
        self._source_format = info.format or format_hint
        self._natural_size = QSize(*info.frame_size)
        if info.animated and info.animation_safe:
            movie = QMovie(self._data_buffer, QByteArray(self._source_format or ""), self)
            movie.setObjectName("AnimatedImageMovie")
            movie.setCacheMode(QMovie.CacheMode.CacheNone)
            if movie.isValid() and movie.frameCount() > 1:
                self._movie = movie
                self._frame_count = movie.frameCount()
                self._estimated_frame_bytes = info.max_frame_pixels * _BYTES_PER_PIXEL
                movie.frameChanged.connect(self._on_movie_frame)
                movie.error.connect(self._on_movie_error)
                self._configure_movie_size()
                if activate_after and self.isVisible():
                    self.activate()
                return
            movie.stop()
            movie.setFileName("")
            movie.deleteLater()
        if info.first_frame_safe:
            self._load_static_data(raw, self._source_format)
        else:
            self._show_placeholder("Ảnh vượt giới hạn hoặc không hợp lệ")

    def _close_data_buffer(self) -> None:
        if self._data_buffer is not None:
            self._data_buffer.close()
            self._data_buffer = None
        self._data_bytes = None

    def activate(self) -> None:
        if self._cleaned:
            return
        self._activation_requested = True
        movie = self._movie
        if movie is None or not self.isVisible():
            return
        self._configure_movie_size()
        if movie.state() != QMovie.MovieState.Running:
            movie.start()
        if movie.state() == QMovie.MovieState.Running:
            self._lru[id(self)] = None
            self._lru.move_to_end(id(self))
            self._enforce_playback_budget()

    def deactivate(self) -> None:
        if self._cleaned:
            return
        self._activation_requested = False
        self._pause_movie()

    def resize_target(self, width: int, height: int) -> None:
        if self._cleaned:
            return
        target = QSize(max(1, int(width)), max(1, int(height)))
        self._target_size = target
        if self.size() != target:
            self.resize(target)
        self._refresh_scaled_content()

    def _on_destroyed(self, *_args) -> None:
        self._cleaned = True
        self._activation_requested = False
        self._unregister()
        self._movie = None
        self._data_buffer = None
        self._data_bytes = None
        self._static_image = QImage()
        self._source_path = None

    def cleanup(self) -> None:
        if self._cleaned:
            return
        if not isValid(self):
            self._on_destroyed()
            return
        self._cleaned = True
        self._activation_requested = False
        self._unregister()
        self._release_movie()
        self._close_data_buffer()
        self._static_image = QImage()
        self._source_path = None
        self._source_format = None
        self._frame_count = 0
        self._natural_size = QSize()
        self._target_size = QSize()
        self.setPixmap(QPixmap())
        self.setText("")
        self.deleteLater()

    @classmethod
    def _inspect_source(cls, path: Path, format_hint: str | None) -> _SourceInfo:
        try:
            stat = path.stat()
            key = ("path", str(path.resolve()), stat.st_size, stat.st_mtime_ns)
        except OSError:
            key = ("path", str(path), -1, -1)
        cached = cls._inspection_cache.get(key)
        if cached is not None:
            cls._inspection_cache.move_to_end(key)
            return cached
        try:
            with Image.open(path) as source:
                info = cls._inspect_pil(source, format_hint)
        except Exception:
            info = cls._invalid_info(format_hint)
        cls._inspection_cache[key] = info
        cls._inspection_cache.move_to_end(key)
        while len(cls._inspection_cache) > 128:
            cls._inspection_cache.popitem(last=False)
        return info

    @classmethod
    def _inspect_data(cls, data: bytes, format_hint: str | None) -> _SourceInfo:
        key = ("data", len(data), hash(data))
        cached = cls._inspection_cache.get(key)
        if cached is not None:
            cls._inspection_cache.move_to_end(key)
            return cached
        try:
            with Image.open(BytesIO(data)) as source:
                info = cls._inspect_pil(source, format_hint)
        except Exception:
            info = cls._invalid_info(format_hint)
        cls._inspection_cache[key] = info
        cls._inspection_cache.move_to_end(key)
        while len(cls._inspection_cache) > 128:
            cls._inspection_cache.popitem(last=False)
        return info

    @staticmethod
    def _invalid_info(format_hint: str | None) -> _SourceInfo:
        return _SourceInfo(
            format=format_hint,
            frame_count=0,
            frame_size=(0, 0),
            max_frame_pixels=0,
            animated=False,
            animation_safe=False,
            first_frame_safe=False,
        )

    @classmethod
    def _inspect_pil(cls, source: Image.Image, format_hint: str | None) -> _SourceInfo:
        actual_format = (source.format or "").lower()
        width, height = source.size
        first_pixels = width * height
        first_safe = 0 < first_pixels <= cls.MAX_FRAME_PIXELS
        if actual_format not in _ANIMATION_FORMATS:
            return _SourceInfo(
                format=actual_format or format_hint,
                frame_count=1,
                frame_size=(width, height),
                max_frame_pixels=first_pixels,
                animated=False,
                animation_safe=True,
                first_frame_safe=first_safe,
            )
        frame_count = 0
        cumulative_pixels = 0
        max_frame_pixels = 0
        safe = first_safe
        for frame in ImageSequence.Iterator(source):
            frame_count += 1
            frame_width, frame_height = frame.size
            pixels = frame_width * frame_height
            max_frame_pixels = max(max_frame_pixels, pixels)
            cumulative_pixels += pixels
            if (
                frame_count > cls.MAX_FRAMES
                or pixels > cls.MAX_FRAME_PIXELS
                or cumulative_pixels > cls.MAX_CUMULATIVE_PIXELS
            ):
                safe = False
                break
        return _SourceInfo(
            format=actual_format,
            frame_count=frame_count,
            frame_size=(width, height),
            max_frame_pixels=max_frame_pixels,
            animated=frame_count > 1,
            animation_safe=safe,
            first_frame_safe=first_safe,
        )

    @classmethod
    def _read_static_image(cls, path: Path, format_name: str | None) -> QImage:
        try:
            reader = QImageReader(str(path))
            if format_name:
                reader.setFormat(format_name.lower().encode("ascii"))
            reader.setAutoTransform(True)
            size = reader.size()
            if size.isValid() and size.width() * size.height() > cls.MAX_FRAME_PIXELS:
                return QImage()
            image = reader.read()
            if not image.isNull() and image.width() * image.height() <= cls.MAX_FRAME_PIXELS:
                return image
        except Exception:
            pass

        try:
            with Image.open(path) as source:
                if source.width * source.height > cls.MAX_FRAME_PIXELS:
                    return QImage()
                source.seek(0)
                source.load()
                source = ImageOps.exif_transpose(source)
                if source.width * source.height > cls.MAX_FRAME_PIXELS:
                    return QImage()
                if source.mode != "RGBA":
                    source = source.convert("RGBA")
                data = source.tobytes("raw", "RGBA")
                return QImage(
                    data,
                    source.width,
                    source.height,
                    source.width * 4,
                    QImage.Format.Format_RGBA8888,
                ).copy()
        except Exception:
            return QImage()

    @classmethod
    def _read_static_data(cls, data: bytes, format_name: str | None) -> QImage:
        payload = QByteArray(data)
        buffer = QBuffer(payload)
        try:
            if buffer.open(QBuffer.OpenModeFlag.ReadOnly):
                reader = QImageReader(buffer)
                if format_name:
                    reader.setFormat(format_name.lower().encode("ascii"))
                reader.setAutoTransform(True)
                size = reader.size()
                if size.isValid() and size.width() * size.height() > cls.MAX_FRAME_PIXELS:
                    return QImage()
                image = reader.read()
                if not image.isNull() and image.width() * image.height() <= cls.MAX_FRAME_PIXELS:
                    return image
        except Exception:
            pass
        finally:
            buffer.close()
        try:
            with Image.open(BytesIO(data)) as source:
                if source.width * source.height > cls.MAX_FRAME_PIXELS:
                    return QImage()
                source.seek(0)
                source.load()
                source = ImageOps.exif_transpose(source)
                if source.width * source.height > cls.MAX_FRAME_PIXELS:
                    return QImage()
                if source.mode != "RGBA":
                    source = source.convert("RGBA")
                raw = source.tobytes("raw", "RGBA")
                return QImage(
                    raw,
                    source.width,
                    source.height,
                    source.width * 4,
                    QImage.Format.Format_RGBA8888,
                ).copy()
        except Exception:
            return QImage()

    def _load_static_data(self, data: bytes, format_name: str | None) -> None:
        image = self._read_static_data(data, format_name)
        if image.isNull():
            self._show_placeholder("Không tải được ảnh")
            return
        self._static_image = image
        self._frame_count = 1
        if self._natural_size.isEmpty():
            self._natural_size = image.size()
        self._render_static_image()

    def _load_static_fallback(self) -> None:
        if self._data_buffer is not None:
            self._load_static_data(bytes(self._data_buffer.data()), self._source_format)
            return
        path = self._source_path
        if path is None:
            self._show_placeholder("Không tải được ảnh")
            return
        image = self._read_static_image(path, self._source_format)
        if image.isNull():
            self._show_placeholder("Không tải được ảnh")
            return
        self._static_image = image
        self._frame_count = 1
        if self._natural_size.isEmpty():
            self._natural_size = image.size()
        self._render_static_image()

    def _show_placeholder(self, message: str) -> None:
        self._static_image = QImage()
        self._frame_count = 0
        self.setPixmap(QPixmap())
        self.setText(message)
        self.setAccessibleDescription(message)

    def _display_target(self) -> QSize:
        target = self.contentsRect().size()
        if target.isEmpty():
            target = self._target_size
        return target

    def _configure_movie_size(self) -> None:
        movie = self._movie
        if movie is None or self._cleaned:
            return
        natural = self._natural_size
        if natural.isEmpty():
            natural = movie.frameRect().size()
        target = self._display_target()
        if natural.isEmpty() or target.isEmpty():
            return
        scaled = natural.scaled(target, Qt.AspectRatioMode.KeepAspectRatio)
        if not scaled.isEmpty() and movie.scaledSize() != scaled:
            movie.setScaledSize(scaled)

    def _render_static_image(self) -> None:
        if self._static_image.isNull() or self._cleaned:
            return
        target = self._display_target()
        if target.isEmpty():
            target = self._static_image.size()
        scaled_size = self._static_image.size().scaled(
            target,
            Qt.AspectRatioMode.KeepAspectRatio,
        )
        if scaled_size.isEmpty():
            return
        if scaled_size == self._static_image.size():
            pixmap = QPixmap.fromImage(self._static_image)
        else:
            pixmap = QPixmap.fromImage(
                self._static_image.scaled(
                    scaled_size,
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        self.setPixmap(pixmap)
        self.setText("")

    def _refresh_scaled_content(self) -> None:
        if self._cleaned:
            return
        self._configure_movie_size()
        if self._movie is not None:
            self._on_movie_frame(self._movie.currentFrameNumber())
        else:
            self._render_static_image()

    def _on_movie_frame(self, _index: int) -> None:
        movie = self._movie
        if self._cleaned or movie is None:
            return
        pixmap = movie.currentPixmap()
        if pixmap.isNull():
            return
        # QMovie already applies scaledSize, so scaling here would blur the
        # frame a second time.  QLabel centers the result for letterboxing.
        self.setPixmap(pixmap)
        self.setText("")

    def _on_movie_error(self) -> None:
        if self._cleaned or self._movie is None:
            return
        # QMovie reports an error at some GIF loop boundaries while still running.
        if self._movie.state() == QMovie.MovieState.Running and self._movie.isValid():
            return
        self._release_movie()
        self._frame_count = 0
        self._load_static_fallback()

    def _pause_movie(self) -> None:
        movie = self._movie
        AnimatedImageLabel._lru.pop(id(self), None)
        if movie is not None and movie.state() != QMovie.MovieState.NotRunning:
            movie.stop()

    def _release_movie(self) -> None:
        movie = self._movie
        data_backed = movie is not None and self._source_path is None and self._data_buffer is not None
        buffer = self._data_buffer
        payload = self._data_bytes
        self._movie = None
        AnimatedImageLabel._lru.pop(id(self), None)
        self._estimated_frame_bytes = 0
        if movie is None:
            self._close_data_buffer()
            return
        try:
            movie.frameChanged.disconnect(self._on_movie_frame)
        except (RuntimeError, TypeError):
            pass
        try:
            movie.error.disconnect(self._on_movie_error)
        except (RuntimeError, TypeError):
            pass
        movie.stop()
        movie.setFileName("")
        if data_backed:
            self._data_buffer = None
            self._data_bytes = None

            def release_buffer(*_args, current_buffer=buffer, current_payload=payload):
                try:
                    current_buffer.close()
                    current_buffer.deleteLater()
                except RuntimeError:
                    pass
                current_payload.clear()

            movie.destroyed.connect(release_buffer)
        else:
            self._close_data_buffer()
        movie.deleteLater()

    def _pause_for_budget(self) -> None:
        # Keep the activation intent and filename so a later activate() can
        # resume this instance without rebuilding its QMovie.
        self._pause_movie()

    @classmethod
    def _enforce_playback_budget(cls) -> None:
        running: list[tuple[int, AnimatedImageLabel]] = []
        for key in list(cls._lru):
            label = cls._registry.get(key)
            if label is None or label._cleaned:
                cls._lru.pop(key, None)
                continue
            movie = label._movie
            if (
                movie is not None
                and movie.state() == QMovie.MovieState.Running
                and label._activation_requested
                and label.isVisible()
            ):
                running.append((key, label))
            else:
                cls._lru.pop(key, None)

        total_bytes = sum(label._estimated_frame_bytes for _, label in running)
        while running and (
            len(running) > cls.MAX_RUNNING_MOVIES
            or total_bytes > cls.MAX_ESTIMATED_FRAME_BYTES
        ):
            key, label = running.pop(0)
            cls._lru.pop(key, None)
            label._pause_for_budget()
            total_bytes -= label._estimated_frame_bytes

    def _register(self) -> None:
        key = id(self)

        def discard(_ref: weakref.ReferenceType[AnimatedImageLabel]) -> None:
            AnimatedImageLabel._registry.pop(key, None)
            AnimatedImageLabel._lru.pop(key, None)

        self._registry_ref = weakref.ref(self, discard)
        AnimatedImageLabel._registry[key] = self

    def _unregister(self) -> None:
        key = id(self)
        AnimatedImageLabel._registry.pop(key, None)
        AnimatedImageLabel._lru.pop(key, None)
        self._registry_ref = None

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._cleaned:
            return
        self._target_size = event.size()
        self._refresh_scaled_content()

    def hideEvent(self, event) -> None:
        self._pause_movie()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._activation_requested:
            self.activate()

    def closeEvent(self, event) -> None:
        self.cleanup()
        super().closeEvent(event)
