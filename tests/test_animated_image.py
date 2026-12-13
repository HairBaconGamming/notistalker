from __future__ import annotations

from pathlib import Path

from PIL import Image
import pytest
from PySide6.QtCore import QBuffer, QSize, Qt
from PySide6.QtGui import QMovie
from PySide6.QtWidgets import QApplication, QWidget

from notistalker.ui.animated_image import AnimatedImageLabel


def _save_animation(
    path: Path,
    image_format: str,
    *,
    size: tuple[int, int] = (32, 24),
    frame_count: int = 2,
    duration: int = 200,
) -> None:
    colors = [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)]
    frames = [
        Image.new("RGBA", size, colors[index % len(colors)])
        for index in range(frame_count)
    ]
    kwargs = {
        "format": image_format,
        "save_all": True,
        "append_images": frames[1:],
        "duration": duration,
        "loop": 0,
    }
    if image_format.upper() == "WEBP":
        kwargs["lossless"] = True
    frames[0].save(path, **kwargs)


def _show_label(
    qtbot,
    path: Path,
    *,
    mime: str | None = None,
    target: tuple[int, int] = (96, 72),
) -> tuple[AnimatedImageLabel, QWidget]:
    host = QWidget()
    label = AnimatedImageLabel(host)
    label.set_source(path, mime)
    label.resize_target(*target)
    qtbot.addWidget(host)
    host.show()
    qtbot.waitUntil(label.isVisible, timeout=2000)
    return label, host


@pytest.fixture(autouse=True)
def _isolated_playback_budget(qapp):
    yield
    for label in list(AnimatedImageLabel._registry.values()):
        label.cleanup()
    QApplication.processEvents()


@pytest.mark.parametrize(
    ("image_format", "mime"),
    [("GIF", "image/gif"), ("WEBP", "image/webp")],
)
def test_two_frame_sources_create_cacheless_movies(qtbot, tmp_path, image_format, mime):
    path = tmp_path / f"animated.{image_format.lower()}"
    _save_animation(path, image_format)

    label, _host = _show_label(qtbot, path, mime=mime)

    assert label.is_animated
    assert label.movie is not None
    assert label.movie.isValid()
    assert label.movie.cacheMode() == QMovie.CacheMode.CacheNone
    assert Path(label.movie.fileName()) == path
    assert label.frame_count == 2
    assert label.source_path == path


@pytest.mark.parametrize(
    ("image_format", "mime"),
    [
        ("GIF", None),
        ("GIF", "image/gif"),
        ("WEBP", None),
        ("WEBP", "image/webp"),
    ],
)
def test_extensionless_blobs_use_mime_then_signature(qtbot, tmp_path, image_format, mime):
    path = tmp_path / "extensionless-blob"
    _save_animation(path, image_format)

    label, _host = _show_label(qtbot, path, mime=mime)

    assert label.is_animated
    assert label.movie is not None and label.movie.isValid()
    assert label.frame_count == 2
    assert label.source_path == path


@pytest.mark.parametrize(
    ("image_format", "mime"),
    [("GIF", "image/gif"), ("WEBP", "image/webp")],
)
def test_memory_sources_keep_owned_buffer_alive(qtbot, tmp_path, image_format, mime):
    path = tmp_path / f"memory.{image_format.lower()}"
    _save_animation(path, image_format)
    payload = path.read_bytes()
    path.unlink()
    host = QWidget()
    label = AnimatedImageLabel(host)
    label.set_source_data(payload, mime)
    label.resize_target(96, 72)
    qtbot.addWidget(host)
    host.show()
    qtbot.waitUntil(label.isVisible, timeout=2000)
    label.activate()
    qtbot.waitUntil(lambda: label.movie is not None and label.movie.state() == QMovie.MovieState.Running, timeout=3000)
    assert label.is_animated
    assert label.frame_count == 2
    assert label.source_path is None
    assert label.movie.cacheMode() == QMovie.CacheMode.CacheNone
    label.cleanup()


def test_memory_gif_ignores_transient_error_at_loop_boundary(qtbot, tmp_path):
    path = tmp_path / "loop.gif"
    _save_animation(path, "GIF", duration=100)
    payload = path.read_bytes()
    host = QWidget()
    label = AnimatedImageLabel(host)
    label.set_source_data(payload, "image/gif")
    label.resize_target(96, 72)
    qtbot.addWidget(host)
    host.show()
    qtbot.waitUntil(label.isVisible, timeout=2000)
    movie = label.movie
    assert movie is not None

    with qtbot.waitSignal(movie.error, timeout=3000):
        label.activate()

    assert label.movie is movie
    assert movie.state() == QMovie.MovieState.Running
    qtbot.waitUntil(lambda: movie.currentFrameNumber() == 0, timeout=2000)
    label.cleanup()


@pytest.mark.parametrize(
    ("image_format", "mime"),
    [("GIF", "image/gif"), ("WEBP", "image/webp")],
)
def test_static_memory_sources_keep_payload_alive(qtbot, tmp_path, image_format, mime):
    path = tmp_path / f"static.{image_format.lower()}"
    _save_animation(path, image_format, frame_count=1)
    payload = path.read_bytes()
    host = QWidget()
    label = AnimatedImageLabel(host)
    label.set_source_data(payload, mime)
    label.resize_target(96, 72)
    qtbot.addWidget(host)
    host.show()
    qtbot.waitUntil(label.isVisible, timeout=2000)
    assert not label.is_animated
    assert label.frame_count == 1
    assert not label.pixmap().isNull()
    label.cleanup()


def test_repeated_memory_source_replacement_releases_old_buffers(qtbot, tmp_path):
    path = tmp_path / "repeat.gif"
    _save_animation(path, "GIF")
    payload = path.read_bytes()
    host = QWidget()
    label = AnimatedImageLabel(host)
    qtbot.addWidget(host)
    host.show()
    for _index in range(8):
        label.set_source_data(payload, "image/gif")
        label.resize_target(96, 72)
        QApplication.processEvents()
        qtbot.waitUntil(lambda: len(label.findChildren(QBuffer)) <= 1, timeout=2000)
    label.cleanup()
    QApplication.processEvents()


def test_static_gif_uses_static_fallback(qtbot, tmp_path):
    path = tmp_path / "static.gif"
    _save_animation(path, "GIF", frame_count=1)

    label, _host = _show_label(qtbot, path)

    assert not label.is_animated
    assert label.movie is None
    assert label.frame_count == 1
    assert not label.pixmap().isNull()
    assert label.source_path == path


def test_invalid_source_shows_placeholder(qtbot, tmp_path):
    path = tmp_path / "broken.gif"
    path.write_bytes(b"not an image")

    label, _host = _show_label(qtbot, path, mime="image/gif")

    assert not label.is_animated
    assert label.movie is None
    assert label.frame_count == 0
    assert label.pixmap().isNull()
    assert label.text()
    assert label.source_path == path


@pytest.mark.parametrize(
    ("limit_name", "limit_value", "expect_still"),
    [
        ("MAX_SOURCE_BYTES", 1, False),
        ("MAX_FRAME_PIXELS", 100, False),
        ("MAX_FRAMES", 1, True),
        ("MAX_CUMULATIVE_PIXELS", 1000, True),
    ],
)
def test_safety_limits_use_placeholder_or_safe_first_frame(
    qtbot,
    tmp_path,
    monkeypatch,
    limit_name,
    limit_value,
    expect_still,
):
    path = tmp_path / "limited.gif"
    _save_animation(path, "GIF", size=(32, 24))
    monkeypatch.setattr(AnimatedImageLabel, limit_name, limit_value)

    label, _host = _show_label(qtbot, path)

    assert not label.is_animated
    assert label.movie is None
    if expect_still:
        assert label.frame_count == 1
        assert not label.pixmap().isNull()
    else:
        assert label.frame_count == 0
        assert label.pixmap().isNull()
        assert label.text()


def test_non_square_frames_keep_aspect_ratio_and_letterbox(qtbot, tmp_path):
    path = tmp_path / "wide.gif"
    _save_animation(path, "GIF", size=(120, 40))

    label, _host = _show_label(qtbot, path, target=(100, 100))
    label.activate()
    qtbot.waitUntil(lambda: not label.pixmap().isNull(), timeout=2000)

    assert label.size() == QSize(100, 100)
    assert label.alignment() & Qt.AlignmentFlag.AlignCenter
    assert label.movie is not None
    assert label.pixmap().size() == QSize(100, 33)
    assert label.movie.scaledSize() == label.pixmap().size()
    assert label.pixmap().width() > label.pixmap().height()

    label.resize_target(50, 100)
    qtbot.waitUntil(lambda: label.pixmap().size() == QSize(50, 16), timeout=2000)
    assert label.movie.scaledSize() == QSize(50, 16)


def test_visibility_and_activation_preserve_source(qtbot, tmp_path):
    path = tmp_path / "lifecycle.gif"
    _save_animation(path, "GIF")
    host = QWidget()
    label = AnimatedImageLabel(host)
    label.set_source(path)
    qtbot.addWidget(host)

    label.activate()
    assert label.movie is not None
    assert label.movie.state() == QMovie.MovieState.NotRunning

    host.show()
    qtbot.waitUntil(lambda: label.movie.state() == QMovie.MovieState.Running, timeout=2000)
    movie = label.movie
    filename = movie.fileName()

    label.deactivate()
    assert label.movie is movie
    assert movie.fileName() == filename
    assert movie.state() == QMovie.MovieState.NotRunning
    assert label.source_path == path

    label.activate()
    assert label.movie is movie
    assert movie.state() == QMovie.MovieState.Running

    host.hide()
    qtbot.waitUntil(lambda: movie.state() == QMovie.MovieState.NotRunning, timeout=2000)
    assert label._activation_requested
    host.show()
    qtbot.waitUntil(lambda: movie.state() == QMovie.MovieState.Running, timeout=2000)
    assert label.movie is movie
    assert movie.fileName() == filename


def test_frame_changed_updates_the_label(qtbot, tmp_path):
    path = tmp_path / "frames.gif"
    _save_animation(path, "GIF", size=(40, 40), duration=1000)
    label, _host = _show_label(qtbot, path, target=(40, 40))
    label.activate()
    qtbot.waitUntil(lambda: not label.pixmap().isNull(), timeout=2000)
    label.deactivate()

    movie = label.movie
    assert movie is not None
    before = label.pixmap().toImage()
    before_color = before.pixelColor(before.width() // 2, before.height() // 2)
    with qtbot.waitSignal(movie.frameChanged, timeout=2000):
        movie.jumpToFrame(1)

    qtbot.waitUntil(
        lambda: label.pixmap().toImage().pixelColor(
            label.pixmap().width() // 2,
            label.pixmap().height() // 2,
        )
        != before_color,
        timeout=2000,
    )
    assert movie.currentFrameNumber() == 1


def test_cleanup_is_idempotent_and_releases_everything(qtbot, tmp_path):
    path = tmp_path / "cleanup.gif"
    _save_animation(path, "GIF")
    label, _host = _show_label(qtbot, path)
    label.activate()
    movie = label.movie
    assert movie is not None
    assert movie.state() == QMovie.MovieState.Running

    label.cleanup()
    label.cleanup()

    assert label.movie is None
    assert not label.is_animated
    assert label.frame_count == 0
    assert label.source_path is None
    assert label.pixmap().isNull()
    assert movie.fileName() == ""
    assert movie.state() == QMovie.MovieState.NotRunning
    assert id(label) not in AnimatedImageLabel._registry
    assert id(label) not in AnimatedImageLabel._lru


def test_shared_budget_pauses_least_recently_activated_movie(qtbot, tmp_path):
    path = tmp_path / "budget.gif"
    _save_animation(path, "GIF", size=(24, 24))
    host = QWidget()
    labels = []
    for _index in range(AnimatedImageLabel.MAX_RUNNING_MOVIES + 1):
        label = AnimatedImageLabel(host)
        label.set_source(path)
        label.resize_target(24, 24)
        labels.append(label)
    qtbot.addWidget(host)
    host.show()
    qtbot.waitUntil(lambda: all(label.isVisible() for label in labels), timeout=2000)

    for label in labels:
        label.activate()

    running = [label for label in labels if label.movie.state() == QMovie.MovieState.Running]
    assert len(running) == AnimatedImageLabel.MAX_RUNNING_MOVIES
    assert labels[0].movie.state() == QMovie.MovieState.NotRunning
    assert labels[0].source_path == path

    labels[0].activate()
    assert labels[0].movie.state() == QMovie.MovieState.Running
    assert labels[1].movie.state() == QMovie.MovieState.NotRunning
    assert sum(label.movie.state() == QMovie.MovieState.Running for label in labels) == 8


def test_shared_memory_budget_pauses_oldest_when_estimate_is_exceeded(
    qtbot,
    tmp_path,
    monkeypatch,
):
    path = tmp_path / "memory-budget.gif"
    _save_animation(path, "GIF", size=(64, 64))
    frame_bytes = 64 * 64 * 4
    monkeypatch.setattr(
        AnimatedImageLabel,
        "MAX_ESTIMATED_FRAME_BYTES",
        frame_bytes * 2,
    )
    host = QWidget()
    labels = []
    for _index in range(3):
        label = AnimatedImageLabel(host)
        label.set_source(path)
        label.resize_target(64, 64)
        labels.append(label)
    qtbot.addWidget(host)
    host.show()
    qtbot.waitUntil(lambda: all(label.isVisible() for label in labels), timeout=2000)

    for label in labels:
        label.activate()

    assert labels[0].movie.state() == QMovie.MovieState.NotRunning
    assert sum(label.movie.state() == QMovie.MovieState.Running for label in labels) == 2
    assert sum(
        label._estimated_frame_bytes
        for label in labels
        if label.movie.state() == QMovie.MovieState.Running
    ) <= AnimatedImageLabel.MAX_ESTIMATED_FRAME_BYTES


def test_label_and_movie_have_no_child_top_level_windows(qtbot, tmp_path):
    path = tmp_path / "window.gif"
    _save_animation(path, "GIF")
    host = QWidget()
    label = AnimatedImageLabel(host)
    label.set_source(path)
    qtbot.addWidget(host)
    host.show()
    qtbot.waitUntil(label.isVisible, timeout=2000)

    assert label.objectName() == "AnimatedImageLabel"
    assert label.accessibleName()
    assert not label.isWindow()
    assert label not in QApplication.topLevelWidgets()
    assert not label.findChildren(QWidget)
    assert label.movie is not None
    assert label.movie.parent() is label
