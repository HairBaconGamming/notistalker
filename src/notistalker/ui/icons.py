from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QImageReader,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QCheckBox, QFrame, QLabel, QWidget

from .style import get_palette


_AVATAR_PALETTE = [
    ("#38BDF8", "#162A3D"),
    ("#2DD4BF", "#132B2B"),
    ("#A78BFA", "#231E3C"),
    ("#F472B6", "#341B2B"),
    ("#FBBF24", "#332512"),
    ("#34D399", "#132D22"),
    ("#60A5FA", "#182842"),
    ("#FB923C", "#332114"),
]

_AVATAR_PIXMAP_CACHE: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()
_AVATAR_MISSING_UNTIL: dict[str, float] = {}
_GROUP_COLLAGE_CACHE: OrderedDict[tuple[tuple[str, ...], int, str], QPixmap] = OrderedDict()
_ICON_PIXMAP_CACHE: OrderedDict[tuple[str, str, int, float, bool], QPixmap] = OrderedDict()
_ICON_CACHE: OrderedDict[tuple[str, str, int, bool], QIcon] = OrderedDict()


def _load_circular_avatar_pixmap(path: Path | str | None, size: int) -> QPixmap:
    """Load an avatar from RAM first; only touch disk on a cache miss."""
    if not path:
        return QPixmap()
    path_str = str(path)
    key = (path_str, size)
    cached = _AVATAR_PIXMAP_CACHE.get(key)
    if cached is not None:
        _AVATAR_PIXMAP_CACHE.move_to_end(key)
        return cached

    now = time.monotonic()
    if _AVATAR_MISSING_UNTIL.get(path_str, 0.0) > now:
        return QPixmap()

    candidate = Path(path_str)
    try:
        if not candidate.is_file():
            if len(_AVATAR_MISSING_UNTIL) >= 1024:
                _AVATAR_MISSING_UNTIL.clear()
            _AVATAR_MISSING_UNTIL[path_str] = now + 10.0
            return QPixmap()
        reader = QImageReader(path_str)
        reader.setAutoTransform(True)
        src = QPixmap.fromImageReader(reader)
    except Exception:
        src = QPixmap()
    if src.isNull():
        if len(_AVATAR_MISSING_UNTIL) >= 1024:
            _AVATAR_MISSING_UNTIL.clear()
        _AVATAR_MISSING_UNTIL[path_str] = now + 30.0
        return QPixmap()

    _AVATAR_MISSING_UNTIL.pop(path_str, None)
    dpr = 2.0
    px_size = max(16, int(size * dpr))
    scaled = src.scaled(QSize(px_size, px_size), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x_off = max(0, (scaled.width() - px_size) // 2)
    y_off = max(0, (scaled.height() - px_size) // 2)
    cropped = scaled.copy(x_off, y_off, px_size, px_size)
    out = QPixmap(px_size, px_size)
    out.setDevicePixelRatio(dpr)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing, True)
    clip = QPainterPath()
    clip.addEllipse(QRectF(0, 0, size, size))
    painter.setClipPath(clip)
    cropped.setDevicePixelRatio(dpr)
    painter.drawPixmap(QRectF(0, 0, size, size), cropped, QRectF(0, 0, px_size, px_size))
    painter.end()

    _AVATAR_PIXMAP_CACHE[key] = out
    if len(_AVATAR_PIXMAP_CACHE) > 512:
        _AVATAR_PIXMAP_CACHE.popitem(last=False)
    return out


def _load_group_collage_pixmap(paths: list[Path | str], size: int, badge_bg: str) -> QPixmap:
    raw_key = (tuple(str(path) for path in paths[:4]), size, badge_bg)
    cached = _GROUP_COLLAGE_CACHE.get(raw_key)
    if cached is not None:
        _GROUP_COLLAGE_CACHE.move_to_end(raw_key)
        return cached

    sub_size = max(12, int(size * 0.56))
    resolved: list[tuple[str, QPixmap]] = []
    for raw_path in paths:
        if not raw_path:
            continue
        pixmap = _load_circular_avatar_pixmap(raw_path, sub_size)
        if not pixmap.isNull():
            resolved.append((str(raw_path), pixmap))
            if len(resolved) == 4:
                break
    if len(resolved) < 2:
        return QPixmap()

    cache_key = (tuple(item[0] for item in resolved), size, badge_bg)
    cached = _GROUP_COLLAGE_CACHE.get(cache_key)
    if cached is not None:
        _GROUP_COLLAGE_CACHE.move_to_end(cache_key)
        return cached

    dpr = 2.0
    px_size = max(16, int(size * dpr))
    out = QPixmap(px_size, px_size)
    out.setDevicePixelRatio(dpr)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing, True)

    slots = [
        QRectF(0, 0, sub_size, sub_size),
        QRectF(size - sub_size, 0, sub_size, sub_size),
        QRectF(0, size - sub_size, sub_size, sub_size),
        QRectF(size - sub_size, size - sub_size, sub_size, sub_size),
    ]
    if len(resolved) == 2:
        slots = [
            QRectF(0, size * 0.5 - sub_size * 0.52, sub_size, sub_size),
            QRectF(size - sub_size, size * 0.5 - sub_size * 0.42, sub_size, sub_size),
        ]
    elif len(resolved) == 3:
        slots = [
            QRectF(size * 0.5 - sub_size * 0.5, 0, sub_size, sub_size),
            QRectF(0, size - sub_size, sub_size, sub_size),
            QRectF(size - sub_size, size - sub_size, sub_size, sub_size),
        ]
    painter.setPen(QPen(QColor(badge_bg), 1.4))
    painter.setBrush(Qt.NoBrush)
    for idx, (_path_str, sub_pixmap) in enumerate(resolved):
        painter.drawPixmap(slots[idx].toRect(), sub_pixmap)
        painter.drawEllipse(slots[idx])
    painter.end()

    _GROUP_COLLAGE_CACHE[cache_key] = out
    _GROUP_COLLAGE_CACHE[raw_key] = out
    while len(_GROUP_COLLAGE_CACHE) > 256:
        _GROUP_COLLAGE_CACHE.popitem(last=False)
    return out


def paint_avatar(
    painter: QPainter,
    rect: QRectF,
    name: str,
    seed: str = "",
    *,
    is_group: bool = False,
    avatar_path: Path | str | None = None,
    member_count: int = 0,
    member_avatar_paths: list[Path | str] | None = None,
    is_admin: bool = False,
    badge_bg: str = "#1E2026",
    font_base: QFont | None = None,
) -> None:
    """Paint a Zalo-style circular avatar, group collage, member count badge, or admin key badge."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    size = int(round(min(rect.width(), rect.height())))
    photo = _load_circular_avatar_pixmap(avatar_path, size)
    member_paths = [path for path in (member_avatar_paths or []) if path]

    if not photo.isNull():
        painter.drawPixmap(rect.toRect(), photo)
    else:
        collage = _load_group_collage_pixmap(member_paths, size, badge_bg) if is_group and len(member_paths) >= 2 else QPixmap()
        if not collage.isNull():
            painter.drawPixmap(rect.toRect(), collage)
        else:
            fg_hex, bg_hex = _color_for_seed(seed or name)
            inner = rect.adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(bg_hex))
            painter.drawEllipse(inner)
            ring_color = QColor(fg_hex)
            ring_color.setAlpha(70)
            painter.setPen(QPen(ring_color, 1.1))
            painter.drawEllipse(inner)
            f = QFont(font_base) if font_base else QFont()
            f.setBold(True)
            f.setPixelSize(max(11, int(size * 0.36)))
            painter.setFont(f)
            painter.setPen(QColor(fg_hex))
            painter.drawText(inner, Qt.AlignCenter, initials_for(name))

    if is_group:
        badge_text = str(member_count) if member_count > 0 else "N"
        badge_w = max(15.0, min(24.0, 9.0 + len(badge_text) * 5.2))
        badge_h = 15.0
        g_rect = QRectF(rect.right() - badge_w + 2, rect.bottom() - badge_h + 1, badge_w, badge_h)
        painter.setPen(QPen(QColor(badge_bg), 1.5))
        painter.setBrush(QColor("#2D323E" if member_count > 0 else "#0068FF"))
        painter.drawRoundedRect(g_rect, badge_h / 2.0, badge_h / 2.0)
        gf = QFont(font_base) if font_base else QFont()
        gf.setBold(True)
        gf.setPixelSize(9)
        painter.setFont(gf)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(g_rect, Qt.AlignCenter, badge_text)
    elif is_admin:
        k_size = max(12.0, size * 0.34)
        k_rect = QRectF(rect.right() - k_size + 1, rect.bottom() - k_size + 1, k_size, k_size)
        painter.setPen(QPen(QColor(badge_bg), 1.3))
        painter.setBrush(QColor("#1F232B"))
        painter.drawEllipse(k_rect)
        cx, cy = k_rect.center().x(), k_rect.center().y()
        painter.setPen(QPen(QColor("#FBBF24"), 1.3))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QPointF(cx - 1.6, cy - 1.0), 1.8, 1.8)
        painter.drawLine(QPointF(cx - 0.1, cy + 0.3), QPointF(cx + 2.6, cy + 2.6))
        painter.drawLine(QPointF(cx + 1.4, cy + 1.7), QPointF(cx + 2.5, cy + 0.7))

    painter.restore()


@lru_cache(maxsize=2048)
def _color_for_seed(seed: str) -> tuple[str, str]:
    if not seed:
        return _AVATAR_PALETTE[0]
    digest = hashlib.sha256(seed.encode("utf-8", errors="ignore")).digest()
    return _AVATAR_PALETTE[digest[0] % len(_AVATAR_PALETTE)]


@lru_cache(maxsize=2048)
def initials_for(name: str) -> str:
    cleaned = " ".join((name or "").strip().split())
    if not cleaned:
        return "?"
    parts = cleaned.split(" ")
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def _squircle_path(x: float, y: float, size: float, radius: float) -> QPainterPath:
    k = radius * 0.55228475
    c = radius * 1.18
    path = QPainterPath()
    path.moveTo(x + c, y)
    path.lineTo(x + size - c, y)
    path.cubicTo(x + size - c + k, y, x + size, y + c - k, x + size, y + c)
    path.lineTo(x + size, y + size - c)
    path.cubicTo(x + size, y + size - c + k, x + size - c + k, y + size, x + size - c, y + size)
    path.lineTo(x + c, y + size)
    path.cubicTo(x + c - k, y + size, x, y + size - c + k, x, y + size - c)
    path.lineTo(x, y + c)
    path.cubicTo(x, y + c - k, x + c - k, y, x + c, y)
    path.closeSubpath()
    return path


def draw_brand_icon(painter: QPainter, size: float, has_unread: bool = False) -> None:
    """Draw the Notistalker icon with an optional notification red dot when unread messages exist."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.scale(size / 100.0, size / 100.0)

    squircle = _squircle_path(4.0, 4.0, 92.0, 24.0)

    bg_grad = QLinearGradient(10.0, 6.0, 90.0, 94.0)
    bg_grad.setColorAt(0.0, QColor("#0088FF"))
    bg_grad.setColorAt(0.5, QColor("#0068FF"))
    bg_grad.setColorAt(1.0, QColor("#004ED6"))

    painter.setPen(Qt.NoPen)
    painter.setBrush(bg_grad)
    painter.drawPath(squircle)

    painter.save()
    painter.setClipPath(squircle)

    bubble = QPainterPath()
    bubble.moveTo(27.5, 2.0)
    bubble.lineTo(98.0, 2.0)
    bubble.lineTo(98.0, 74.5)
    bubble.cubicTo(81.5, 86.5, 45.5, 88.2, 24.5, 81.8)
    bubble.cubicTo(20.5, 83.4, 16.5, 83.8, 13.5, 83.3)
    bubble.cubicTo(17.3, 79.6, 19.0, 75.5, 18.8, 70.5)
    bubble.cubicTo(10.5, 52.8, 12.2, 21.8, 27.5, 2.0)
    bubble.closeSubpath()

    for offset, alpha in ((3.4, 24), (1.8, 34)):
        painter.save()
        painter.translate(-offset * 0.45, offset)
        painter.setBrush(QColor(0, 38, 130, alpha))
        painter.drawPath(bubble)
        painter.restore()

    painter.setBrush(QColor("#FFFFFF"))
    painter.drawPath(bubble)

    inset_pen = QPen(QColor(15, 23, 42, 24))
    inset_pen.setWidthF(1.6)
    painter.setPen(inset_pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(squircle)
    painter.restore()

    cx, cy = 55.0, 47.0
    eye_w = 27.0
    eye_h = 18.8

    eye_outer = QPainterPath()
    eye_outer.moveTo(cx - eye_w, cy)
    eye_outer.cubicTo(cx - eye_w * 0.45, cy - eye_h, cx + eye_w * 0.45, cy - eye_h, cx + eye_w, cy)
    eye_outer.cubicTo(cx + eye_w * 0.45, cy + eye_h, cx - eye_w * 0.45, cy + eye_h, cx - eye_w, cy)
    eye_outer.closeSubpath()

    eye_grad = QLinearGradient(cx - eye_w, cy - eye_h, cx + eye_w, cy + eye_h)
    eye_grad.setColorAt(0.0, QColor("#007FFF"))
    eye_grad.setColorAt(1.0, QColor("#0050D0"))
    painter.setPen(Qt.NoPen)
    painter.setBrush(eye_grad)
    painter.drawPath(eye_outer)

    painter.setBrush(QColor("#FFFFFF"))
    painter.drawEllipse(QPointF(cx, cy), 10.6, 10.6)

    iris_grad = QRadialGradient(cx - 1.8, cy - 1.8, 9.2)
    iris_grad.setColorAt(0.0, QColor("#2693FF"))
    iris_grad.setColorAt(0.62, QColor("#0064F0"))
    iris_grad.setColorAt(1.0, QColor("#0042B8"))
    painter.setBrush(iris_grad)
    painter.drawEllipse(QPointF(cx, cy), 7.7, 7.7)

    painter.setBrush(QColor("#092252"))
    painter.drawEllipse(QPointF(cx, cy), 3.3, 3.3)

    painter.setBrush(QColor("#FFFFFF"))
    painter.drawEllipse(QPointF(cx + 2.5, cy - 2.5), 1.8, 1.8)
    painter.drawEllipse(QPointF(cx - 2.1, cy + 2.2), 0.85, 0.85)

    if has_unread:
        bx, by = 81.0, 19.0
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(QPointF(bx, by), 15.5, 15.5)

        badge_grad = QLinearGradient(bx - 12, by - 12, bx + 12, by + 12)
        badge_grad.setColorAt(0.0, QColor("#FF4D64"))
        badge_grad.setColorAt(1.0, QColor("#DC2626"))
        painter.setBrush(badge_grad)
        painter.drawEllipse(QPointF(bx, by), 12.2, 12.2)

        painter.setBrush(QColor(255, 255, 255, 190))
        painter.drawEllipse(QPointF(bx - 3.2, by - 3.3), 2.5, 2.5)

    painter.restore()


def render_icon_pixmap(
    name: str,
    color: str = "#1E293B",
    size: int = 18,
    dpr: float = 2.0,
    has_unread: bool = False,
) -> QPixmap:
    cache_key = (name, color, int(size), float(dpr), bool(has_unread))
    cached = _ICON_PIXMAP_CACHE.get(cache_key)
    if cached is not None:
        _ICON_PIXMAP_CACHE.move_to_end(cache_key)
        return cached

    pixel_size = int(size * dpr)
    pixmap = QPixmap(pixel_size, pixel_size)
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)

    if name == "brand":
        draw_brand_icon(painter, float(size), has_unread=has_unread)
        painter.end()
        _ICON_PIXMAP_CACHE[cache_key] = pixmap
        if len(_ICON_PIXMAP_CACHE) > 512:
            _ICON_PIXMAP_CACHE.popitem(last=False)
        return pixmap

    painter.scale(size / 24.0, size / 24.0)

    pen = QPen(QColor(color))
    pen.setWidthF(1.9)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)

    if name == "plug":
        painter.drawLine(QPointF(12, 22), QPointF(12, 17))
        painter.drawLine(QPointF(9, 8), QPointF(9, 2))
        painter.drawLine(QPointF(15, 8), QPointF(15, 2))
        path = QPainterPath()
        path.moveTo(7, 8)
        path.lineTo(17, 8)
        path.lineTo(17, 12)
        path.cubicTo(17, 15, 15, 17, 12, 17)
        path.cubicTo(9, 17, 7, 15, 7, 12)
        path.closeSubpath()
        painter.drawPath(path)

    elif name == "chat":
        path = QPainterPath()
        path.moveTo(21, 11.5)
        path.cubicTo(21, 16.2, 17, 20, 12, 20)
        path.cubicTo(10.5, 20, 9.1, 19.7, 7.8, 19.1)
        path.lineTo(3, 20.5)
        path.lineTo(4.4, 16.3)
        path.cubicTo(3.5, 14.9, 3, 13.3, 3, 11.5)
        path.cubicTo(3, 6.8, 7, 3, 12, 3)
        path.cubicTo(17, 3, 21, 6.8, 21, 11.5)
        painter.drawPath(path)
        painter.drawLine(QPointF(8.5, 10.5), QPointF(15.5, 10.5))
        painter.drawLine(QPointF(8.5, 14.0), QPointF(13.0, 14.0))

    elif name == "phone":
        painter.drawRoundedRect(QRectF(6.5, 2.5, 11, 19), 2.2, 2.2)
        painter.drawLine(QPointF(10, 5.5), QPointF(14, 5.5))
        painter.drawEllipse(QPointF(12, 18.5), 0.8, 0.8)

    elif name in {"desktop", "monitor", "computer"}:
        painter.drawRoundedRect(QRectF(2.5, 3.5, 19, 13), 2, 2)
        painter.drawLine(QPointF(12, 16.5), QPointF(12, 20))
        painter.drawLine(QPointF(8, 20), QPointF(16, 20))
        painter.drawLine(QPointF(7, 7), QPointF(7, 13))
        painter.drawLine(QPointF(10, 7), QPointF(10, 13))

    elif name == "android":
        painter.drawRoundedRect(QRectF(7, 3.5, 10, 8), 2.2, 2.2)
        painter.drawLine(QPointF(9, 1.5), QPointF(9, 3.5))
        painter.drawLine(QPointF(15, 1.5), QPointF(15, 3.5))
        painter.drawRoundedRect(QRectF(5.5, 12.5, 13, 7), 2, 2)
        painter.drawLine(QPointF(5.5, 14), QPointF(3, 14))
        painter.drawLine(QPointF(3, 14), QPointF(2, 17))
        painter.drawLine(QPointF(18.5, 14), QPointF(21, 14))
        painter.drawLine(QPointF(21, 14), QPointF(22, 17))
        painter.drawLine(QPointF(8.5, 19.5), QPointF(7, 22))
        painter.drawLine(QPointF(15.5, 19.5), QPointF(17, 22))
        painter.drawPoint(QPointF(9.5, 7))
        painter.drawPoint(QPointF(14.5, 7))

    elif name in {"iphone", "ios"}:
        painter.drawRoundedRect(QRectF(7, 2, 10, 20), 2.6, 2.6)
        painter.drawLine(QPointF(10, 4.5), QPointF(14, 4.5))
        painter.drawEllipse(QPointF(12, 18.7), 0.9, 0.9)

    elif name == "settings":
        painter.drawEllipse(QPointF(12, 12), 3.2, 3.2)
        for angle_idx in range(8):
            painter.save()
            painter.translate(12, 12)
            painter.rotate(angle_idx * 45)
            painter.drawLine(QPointF(0, -6.5), QPointF(0, -9.2))
            painter.restore()
        painter.drawEllipse(QPointF(12, 12), 6.8, 6.8)

    elif name in {"sidebar_collapse", "collapse_left", "panel_left_close"}:
        painter.drawRoundedRect(QRectF(3, 4, 18, 16), 2, 2)
        painter.drawLine(QPointF(9, 4), QPointF(9, 20))
        painter.drawLine(QPointF(14, 9), QPointF(10.5, 12))
        painter.drawLine(QPointF(10.5, 12), QPointF(14, 15))

    elif name in {"sidebar_expand", "expand_right", "panel_left_open"}:
        painter.drawRoundedRect(QRectF(3, 4, 18, 16), 2, 2)
        painter.drawLine(QPointF(15, 4), QPointF(15, 20))
        painter.drawLine(QPointF(10, 9), QPointF(13.5, 12))
        painter.drawLine(QPointF(13.5, 12), QPointF(10, 15))

    elif name in {"chevron_left", "chevron-left"}:
        painter.drawLine(QPointF(15, 5), QPointF(8, 12))
        painter.drawLine(QPointF(8, 12), QPointF(15, 19))

    elif name in {"chevron_right", "chevron-right"}:
        painter.drawLine(QPointF(9, 5), QPointF(16, 12))
        painter.drawLine(QPointF(16, 12), QPointF(9, 19))

    elif name in {"chevron_down", "chevron-down"}:
        painter.drawLine(QPointF(6, 9), QPointF(12, 15))
        painter.drawLine(QPointF(12, 15), QPointF(18, 9))

    elif name in {"status", "activity"}:
        painter.drawEllipse(QPointF(12, 12), 2, 2)
        painter.drawArc(QRectF(7.5, 7.5, 9, 9), 305, 50)
        painter.drawArc(QRectF(7.5, 7.5, 9, 9), 125, 50)
        painter.drawArc(QRectF(3.5, 3.5, 17, 17), 305, 50)
        painter.drawArc(QRectF(3.5, 3.5, 17, 17), 125, 50)

    elif name == "clock":
        painter.drawEllipse(QPointF(12, 12), 9, 9)
        painter.drawLine(QPointF(12, 6.5), QPointF(12, 12))
        painter.drawLine(QPointF(12, 12), QPointF(16, 14.5))

    elif name == "calendar":
        painter.drawRoundedRect(QRectF(3.5, 5, 17, 15.5), 2.2, 2.2)
        painter.drawLine(QPointF(3.5, 10), QPointF(20.5, 10))
        painter.drawLine(QPointF(8, 3), QPointF(8, 6.5))
        painter.drawLine(QPointF(16, 3), QPointF(16, 6.5))

    elif name == "user":
        painter.drawEllipse(QPointF(12, 8), 3.6, 3.6)
        arc = QPainterPath()
        arc.moveTo(5.2, 20.2)
        arc.cubicTo(6.2, 15.5, 17.8, 15.5, 18.8, 20.2)
        painter.drawPath(arc)

    elif name in {"database", "storage"}:
        painter.drawEllipse(QRectF(4.5, 3, 15, 5))
        painter.drawLine(QPointF(4.5, 5.5), QPointF(4.5, 18.5))
        painter.drawLine(QPointF(19.5, 5.5), QPointF(19.5, 18.5))
        path = QPainterPath()
        path.arcMoveTo(QRectF(4.5, 16, 15, 5), 180)
        path.arcTo(QRectF(4.5, 16, 15, 5), 180, 180)
        painter.drawPath(path)
        path = QPainterPath()
        path.arcMoveTo(QRectF(4.5, 9.5, 15, 5), 180)
        path.arcTo(QRectF(4.5, 9.5, 15, 5), 180, 180)
        painter.drawPath(path)

    elif name == "qr":
        painter.drawRoundedRect(QRectF(3.5, 3.5, 6.5, 6.5), 1.2, 1.2)
        painter.drawRoundedRect(QRectF(14, 3.5, 6.5, 6.5), 1.2, 1.2)
        painter.drawRoundedRect(QRectF(3.5, 14, 6.5, 6.5), 1.2, 1.2)
        painter.drawPoint(QPointF(6.75, 6.75))
        painter.drawPoint(QPointF(17.25, 6.75))
        painter.drawPoint(QPointF(6.75, 17.25))
        painter.drawLine(QPointF(14, 14), QPointF(17, 14))
        painter.drawLine(QPointF(14, 14), QPointF(14, 17))
        painter.drawLine(QPointF(20.5, 14), QPointF(20.5, 20.5))
        painter.drawLine(QPointF(14, 20.5), QPointF(18, 20.5))
        painter.drawLine(QPointF(17.5, 17.5), QPointF(20.5, 17.5))

    elif name == "refresh":
        path1 = QPainterPath()
        path1.arcMoveTo(QRectF(4, 4, 16, 16), 35)
        path1.arcTo(QRectF(4, 4, 16, 16), 35, 130)
        painter.drawPath(path1)
        path2 = QPainterPath()
        path2.arcMoveTo(QRectF(4, 4, 16, 16), 215)
        path2.arcTo(QRectF(4, 4, 16, 16), 215, 130)
        painter.drawPath(path2)
        painter.drawLine(QPointF(18.5, 4.5), QPointF(18.5, 8.5))
        painter.drawLine(QPointF(18.5, 8.5), QPointF(14.5, 8.5))
        painter.drawLine(QPointF(5.5, 19.5), QPointF(5.5, 15.5))
        painter.drawLine(QPointF(5.5, 15.5), QPointF(9.5, 15.5))

    elif name == "power":
        path = QPainterPath()
        path.arcMoveTo(QRectF(4.5, 5.5, 15, 15), 130)
        path.arcTo(QRectF(4.5, 5.5, 15, 15), 130, 280)
        painter.drawPath(path)
        painter.drawLine(QPointF(12, 3), QPointF(12, 11.5))

    elif name == "trash":
        painter.drawLine(QPointF(4, 6.5), QPointF(20, 6.5))
        painter.drawLine(QPointF(9.5, 6.5), QPointF(9.5, 4))
        painter.drawLine(QPointF(9.5, 4), QPointF(14.5, 4))
        painter.drawLine(QPointF(14.5, 4), QPointF(14.5, 6.5))
        painter.drawRoundedRect(QRectF(6.2, 6.5, 11.6, 13.5), 1.8, 1.8)
        painter.drawLine(QPointF(10, 10.2), QPointF(10, 16.2))
        painter.drawLine(QPointF(14, 10.2), QPointF(14, 16.2))

    elif name == "search":
        painter.drawEllipse(QPointF(10.5, 10.5), 6.5, 6.5)
        painter.drawLine(QPointF(15.2, 15.2), QPointF(20.5, 20.5))

    elif name == "recall":
        path = QPainterPath()
        path.moveTo(4.5, 9)
        path.lineTo(14.5, 9)
        path.cubicTo(18, 9, 20, 11.2, 20, 14)
        path.cubicTo(20, 16.8, 18, 19, 14.5, 19)
        path.lineTo(11, 19)
        painter.drawPath(path)
        painter.drawLine(QPointF(8.5, 5), QPointF(4.5, 9))
        painter.drawLine(QPointF(4.5, 9), QPointF(8.5, 13))

    elif name == "shield":
        path = QPainterPath()
        path.moveTo(12, 3)
        path.lineTo(19.5, 6.2)
        path.lineTo(19.5, 12.2)
        path.cubicTo(19.5, 16.5, 16.3, 19.6, 12, 21)
        path.cubicTo(7.7, 19.6, 4.5, 16.5, 4.5, 12.2)
        path.lineTo(4.5, 6.2)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(QPointF(9, 12.2), QPointF(11.1, 14.3))
        painter.drawLine(QPointF(11.1, 14.3), QPointF(15.2, 9.8))

    elif name == "folder":
        path = QPainterPath()
        path.moveTo(3, 6.5)
        path.lineTo(9.5, 6.5)
        path.lineTo(11.5, 9)
        path.lineTo(21, 9)
        path.lineTo(21, 18.5)
        path.lineTo(3, 18.5)
        path.closeSubpath()
        painter.drawPath(path)

    elif name == "external":
        painter.drawRoundedRect(QRectF(4, 7, 13, 13), 2, 2)
        painter.drawLine(QPointF(12, 12), QPointF(20, 4))
        painter.drawLine(QPointF(15, 4), QPointF(20, 4))
        painter.drawLine(QPointF(20, 4), QPointF(20, 9))

    elif name == "plus":
        painter.drawLine(QPointF(12, 4), QPointF(12, 20))
        painter.drawLine(QPointF(4, 12), QPointF(20, 12))

    elif name == "board":
        painter.drawRoundedRect(QRectF(3.5, 4.5, 17, 15), 2.2, 2.2)
        painter.drawLine(QPointF(9, 5), QPointF(9, 19))
        painter.drawLine(QPointF(9, 9), QPointF(19, 9))
        painter.drawLine(QPointF(9, 14), QPointF(19, 14))

    elif name == "image":
        painter.drawRoundedRect(QRectF(3.5, 4.5, 17, 15), 2.2, 2.2)
        painter.drawEllipse(QPointF(8.5, 9.2), 1.5, 1.5)
        painter.drawLine(QPointF(4.5, 17.2), QPointF(10, 12.2))
        painter.drawLine(QPointF(10, 12.2), QPointF(13.5, 15.2))
        painter.drawLine(QPointF(13.5, 15.2), QPointF(16.5, 12.5))
        painter.drawLine(QPointF(16.5, 12.5), QPointF(20, 16.5))

    elif name == "file":
        path = QPainterPath()
        path.moveTo(6, 3.5)
        path.lineTo(14.5, 3.5)
        path.lineTo(18.5, 7.5)
        path.lineTo(18.5, 20.5)
        path.lineTo(6, 20.5)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(QPointF(14.5, 3.5), QPointF(14.5, 7.5))
        painter.drawLine(QPointF(14.5, 7.5), QPointF(18.5, 7.5))

    elif name == "video":
        painter.drawRoundedRect(QRectF(3, 6, 13, 12), 2.2, 2.2)
        path = QPainterPath()
        path.moveTo(16, 10)
        path.lineTo(21, 7.5)
        path.lineTo(21, 16.5)
        path.lineTo(16, 14)
        path.closeSubpath()
        painter.drawPath(path)

    elif name == "smile":
        painter.drawEllipse(QRectF(2.5, 2.5, 19, 19))
        painter.drawPoint(QPointF(8.5, 9))
        painter.drawPoint(QPointF(15.5, 9))
        painter.drawArc(QRectF(7, 8, 10, 9), 185, 170)

    elif name == "mention":
        font = QFont()
        font.setPixelSize(19)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(QRectF(1.5, 1, 21, 22), Qt.AlignCenter, "@")

    elif name == "sticker":
        painter.drawRoundedRect(QRectF(3, 3, 18, 18), 5, 5)
        painter.drawPoint(QPointF(8.5, 9.5))
        painter.drawPoint(QPointF(15.5, 9.5))
        painter.drawArc(QRectF(7.5, 9, 9, 8), 190, 160)
        painter.drawLine(QPointF(3, 7), QPointF(3, 4))
        painter.drawLine(QPointF(4, 3), QPointF(7, 3))

    elif name == "more":
        painter.setBrush(QColor(color))
        for x in (5, 12, 19):
            painter.drawEllipse(QPointF(x, 12), 1.8, 1.8)

    elif name == "send":
        path = QPainterPath()
        path.moveTo(3, 4)
        path.lineTo(21, 12)
        path.lineTo(3, 20)
        path.lineTo(7, 12)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(QPointF(7, 12), QPointF(21, 12))

    elif name == "close":
        painter.drawLine(QPointF(6, 6), QPointF(18, 18))
        painter.drawLine(QPointF(18, 6), QPointF(6, 18))

    elif name == "audio":
        painter.drawRoundedRect(QRectF(9, 3.5, 6, 10.5), 3, 3)
        path = QPainterPath()
        path.arcMoveTo(QRectF(6, 7.5, 12, 10), 180)
        path.arcTo(QRectF(6, 7.5, 12, 10), 180, 180)
        painter.drawPath(path)
        painter.drawLine(QPointF(12, 17.5), QPointF(12, 21))
        painter.drawLine(QPointF(8.5, 21), QPointF(15.5, 21))

    elif name == "sun":
        painter.drawEllipse(QPointF(12, 12), 4.2, 4.2)
        for angle_idx in range(8):
            painter.save()
            painter.translate(12, 12)
            painter.rotate(angle_idx * 45)
            painter.drawLine(QPointF(0, -7.2), QPointF(0, -9.5))
            painter.restore()

    elif name == "moon":
        path = QPainterPath()
        path.moveTo(15.5, 4.5)
        path.cubicTo(11.5, 5.2, 9.2, 9.0, 10.2, 13.0)
        path.cubicTo(11.1, 16.8, 15.0, 19.0, 19.2, 18.2)
        path.cubicTo(17.5, 20.2, 14.8, 21.2, 11.8, 21.0)
        path.cubicTo(6.8, 20.6, 3.2, 16.3, 3.6, 11.3)
        path.cubicTo(4.0, 6.6, 8.0, 3.2, 12.8, 3.5)
        path.cubicTo(13.8, 3.6, 14.7, 3.9, 15.5, 4.5)
        painter.drawPath(path)

    elif name == "alert":
        path = QPainterPath()
        path.moveTo(12, 3.5)
        path.lineTo(21, 19.5)
        path.lineTo(3, 19.5)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(QPointF(12, 9.5), QPointF(12, 14.2))
        painter.drawPoint(QPointF(12, 17.0))

    elif name == "check":
        painter.drawEllipse(QPointF(12, 12), 9, 9)
        painter.drawLine(QPointF(8.2, 12.2), QPointF(10.8, 14.8))
        painter.drawLine(QPointF(10.8, 14.8), QPointF(16.0, 9.4))

    elif name == "arrow_down":
        painter.drawLine(QPointF(12, 5), QPointF(12, 18.5))
        painter.drawLine(QPointF(6.5, 13.2), QPointF(12, 18.8))
        painter.drawLine(QPointF(17.5, 13.2), QPointF(12, 18.8))

    elif name == "download":
        painter.drawLine(QPointF(12, 3), QPointF(12, 14.5))
        painter.drawLine(QPointF(7.5, 10), QPointF(12, 14.5))
        painter.drawLine(QPointF(16.5, 10), QPointF(12, 14.5))
        path = QPainterPath()
        path.moveTo(4, 15.5)
        path.lineTo(4, 19)
        path.lineTo(20, 19)
        path.lineTo(20, 15.5)
        painter.drawPath(path)

    elif name == "zoom_in":
        painter.drawEllipse(QPointF(10.5, 10.5), 6.5, 6.5)
        painter.drawLine(QPointF(15.2, 15.2), QPointF(20.5, 20.5))
        painter.drawLine(QPointF(8, 10.5), QPointF(13, 10.5))
        painter.drawLine(QPointF(10.5, 8), QPointF(10.5, 13))

    elif name == "zoom_out":
        painter.drawEllipse(QPointF(10.5, 10.5), 6.5, 6.5)
        painter.drawLine(QPointF(15.2, 15.2), QPointF(20.5, 20.5))
        painter.drawLine(QPointF(8, 10.5), QPointF(13, 10.5))

    elif name == "check_double":
        painter.drawLine(QPointF(2.8, 12.8), QPointF(7.2, 17.2))
        painter.drawLine(QPointF(7.2, 17.2), QPointF(16.0, 7.2))
        painter.drawLine(QPointF(11.4, 15.2), QPointF(13.2, 17.2))
        painter.drawLine(QPointF(13.2, 17.2), QPointF(21.5, 7.2))

    elif name == "copy":
        painter.drawRoundedRect(QRectF(9, 9, 11.5, 11.5), 2, 2)
        path = QPainterPath()
        path.moveTo(6.5, 15)
        path.lineTo(5, 15)
        path.cubicTo(4, 15, 3.5, 14.5, 3.5, 13.5)
        path.lineTo(3.5, 5)
        path.cubicTo(3.5, 4, 4, 3.5, 5, 3.5)
        path.lineTo(13.5, 3.5)
        path.cubicTo(14.5, 3.5, 15, 4, 15, 5)
        path.lineTo(15, 6.5)
        painter.drawPath(path)

    elif name == "bell":
        path = QPainterPath()
        path.moveTo(18, 8.5)
        path.cubicTo(18, 5.2, 15.3, 3, 12, 3)
        path.cubicTo(8.7, 3, 6, 5.2, 6, 8.5)
        path.cubicTo(6, 14.5, 3.5, 16, 3.5, 17.5)
        path.lineTo(20.5, 17.5)
        path.cubicTo(20.5, 16, 18, 14.5, 18, 8.5)
        painter.drawPath(path)
        painter.drawLine(QPointF(10, 20.5), QPointF(14, 20.5))

    elif name == "ai":
        star = QPainterPath()
        star.moveTo(11.0, 2.8)
        star.cubicTo(11.6, 8.2, 13.8, 10.4, 19.2, 11.0)
        star.cubicTo(13.8, 11.6, 11.6, 13.8, 11.0, 19.2)
        star.cubicTo(10.4, 13.8, 8.2, 11.6, 2.8, 11.0)
        star.cubicTo(8.2, 10.4, 10.4, 8.2, 11.0, 2.8)
        star.closeSubpath()
        painter.drawPath(star)
        mini = QPainterPath()
        mini.moveTo(18.5, 15.2)
        mini.cubicTo(18.8, 17.0, 19.5, 17.7, 21.3, 18.0)
        mini.cubicTo(19.5, 18.3, 18.8, 19.0, 18.5, 20.8)
        mini.cubicTo(18.2, 19.0, 17.5, 18.3, 15.7, 18.0)
        mini.cubicTo(17.5, 17.7, 18.2, 17.0, 18.5, 15.2)
        mini.closeSubpath()
        painter.drawPath(mini)

    elif name == "cpu":
        painter.drawRoundedRect(QRectF(6, 6, 12, 12), 2.2, 2.2)
        painter.drawRoundedRect(QRectF(9.5, 9.5, 5, 5), 1.0, 1.0)
        for pos in (9.0, 15.0):
            painter.drawLine(QPointF(pos, 2.8), QPointF(pos, 6.0))
            painter.drawLine(QPointF(pos, 18.0), QPointF(pos, 21.2))
            painter.drawLine(QPointF(2.8, pos), QPointF(6.0, pos))
            painter.drawLine(QPointF(18.0, pos), QPointF(21.2, pos))

    elif name == "terminal":
        painter.drawRoundedRect(QRectF(3, 4.5, 18, 15), 2.5, 2.5)
        painter.drawLine(QPointF(7, 9.5), QPointF(10.5, 12.2))
        painter.drawLine(QPointF(10.5, 12.2), QPointF(7, 15.0))
        painter.drawLine(QPointF(12.5, 15.0), QPointF(17.0, 15.0))

    elif name == "sliders":
        for y, kx in ((6.5, 9.0), (12.0, 15.5), (17.5, 10.5)):
            painter.drawLine(QPointF(3.5, y), QPointF(kx - 2.2, y))
            painter.drawLine(QPointF(kx + 2.2, y), QPointF(20.5, y))
            painter.drawEllipse(QPointF(kx, y), 2.2, 2.2)

    elif name == "brain":
        painter.drawLine(QPointF(12, 4.5), QPointF(12, 19.5))
        left = QPainterPath()
        left.moveTo(12, 5.5)
        left.cubicTo(9.0, 3.8, 5.0, 5.5, 5.0, 9.2)
        left.cubicTo(3.5, 10.6, 3.8, 13.8, 5.8, 14.8)
        left.cubicTo(5.6, 17.8, 8.6, 19.8, 12, 18.5)
        painter.drawPath(left)
        right = QPainterPath()
        right.moveTo(12, 5.5)
        right.cubicTo(15.0, 3.8, 19.0, 5.5, 19.0, 9.2)
        right.cubicTo(20.5, 10.6, 20.2, 13.8, 18.2, 14.8)
        right.cubicTo(18.4, 17.8, 15.4, 19.8, 12, 18.5)
        painter.drawPath(right)
        painter.drawLine(QPointF(8.2, 9.5), QPointF(9.8, 11.0))
        painter.drawLine(QPointF(15.8, 12.8), QPointF(14.2, 14.2))

    elif name == "key":
        painter.drawEllipse(QPointF(7.8, 12.0), 4.0, 4.0)
        painter.drawLine(QPointF(11.8, 12.0), QPointF(20.5, 12.0))
        painter.drawLine(QPointF(17.5, 12.0), QPointF(17.5, 15.5))
        painter.drawLine(QPointF(20.5, 12.0), QPointF(20.5, 14.8))

    elif name == "eye":
        eye = QPainterPath()
        eye.moveTo(2.8, 12.0)
        eye.cubicTo(6.2, 6.2, 17.8, 6.2, 21.2, 12.0)
        eye.cubicTo(17.8, 17.8, 6.2, 17.8, 2.8, 12.0)
        eye.closeSubpath()
        painter.drawPath(eye)
        painter.drawEllipse(QPointF(12, 12), 2.8, 2.8)

    elif name == "eye_off":
        eye = QPainterPath()
        eye.moveTo(2.8, 12.0)
        eye.cubicTo(6.2, 6.2, 17.8, 6.2, 21.2, 12.0)
        eye.cubicTo(17.8, 17.8, 6.2, 17.8, 2.8, 12.0)
        eye.closeSubpath()
        painter.drawPath(eye)
        painter.drawLine(QPointF(4.2, 4.2), QPointF(19.8, 19.8))

    elif name == "play":
        tri = QPainterPath()
        tri.moveTo(6.5, 4.8)
        tri.lineTo(19.2, 12.0)
        tri.lineTo(6.5, 19.2)
        tri.closeSubpath()
        painter.drawPath(tri)

    elif name == "link":
        painter.drawRoundedRect(QRectF(3.2, 8.2, 8.5, 7.6), 3.8, 3.8)
        painter.drawRoundedRect(QRectF(12.3, 8.2, 8.5, 7.6), 3.8, 3.8)
        painter.drawLine(QPointF(8.8, 12.0), QPointF(15.2, 12.0))

    elif name == "layers":
        top = QPainterPath()
        top.moveTo(12, 3.5)
        top.lineTo(20.5, 8.0)
        top.lineTo(12, 12.5)
        top.lineTo(3.5, 8.0)
        top.closeSubpath()
        painter.drawPath(top)
        mid = QPainterPath()
        mid.moveTo(3.5, 12.2)
        mid.lineTo(12, 16.7)
        mid.lineTo(20.5, 12.2)
        painter.drawPath(mid)
        bot = QPainterPath()
        bot.moveTo(3.5, 16.2)
        bot.lineTo(12, 20.7)
        bot.lineTo(20.5, 16.2)
        painter.drawPath(bot)

    elif name == "lock":
        painter.drawRoundedRect(QRectF(5, 10.5, 14, 10), 2.4, 2.4)
        arc = QPainterPath()
        arc.moveTo(8, 10.5)
        arc.lineTo(8, 7.5)
        arc.cubicTo(8, 4.5, 16, 4.5, 16, 7.5)
        arc.lineTo(16, 10.5)
        painter.drawPath(arc)
        painter.drawPoint(QPointF(12, 15.5))

    painter.end()
    _ICON_PIXMAP_CACHE[cache_key] = pixmap
    if len(_ICON_PIXMAP_CACHE) > 512:
        _ICON_PIXMAP_CACHE.popitem(last=False)
    return pixmap


def render_icon(name: str, color: str = "#1E293B", size: int = 18, has_unread: bool = False) -> QIcon:
    cache_key = (name, color, int(size), bool(has_unread))
    cached = _ICON_CACHE.get(cache_key)
    if cached is not None:
        _ICON_CACHE.move_to_end(cache_key)
        return cached
    icon = QIcon(render_icon_pixmap(name, color, size=size, has_unread=has_unread))
    _ICON_CACHE[cache_key] = icon
    if len(_ICON_CACHE) > 512:
        _ICON_CACHE.popitem(last=False)
    return icon


def brand_app_icon(has_unread: bool = False) -> QIcon:
    """Build a multi-resolution QIcon for window titlebars and the Windows taskbar."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(render_icon_pixmap("brand", size=size, dpr=1.0, has_unread=has_unread))
    return icon


class ToggleSwitch(QCheckBox):
    """Animated pill switch that preserves the full QCheckBox API."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._theme = "light"
        self._thumb_pos = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_value)
        self.setCursor(Qt.PointingHandCursor)
        if not text:
            self.setFixedSize(40, 22)
        else:
            self.setMinimumHeight(24)
        self.toggled.connect(self._on_toggled)

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        self.update()

    def setChecked(self, checked: bool) -> None:
        super().setChecked(checked)
        if self.signalsBlocked():
            self._anim.stop()
            self._thumb_pos = 1.0 if self.isChecked() else 0.0
            self.update()

    def checkStateSet(self) -> None:
        super().checkStateSet()
        target = 1.0 if self.isChecked() else 0.0
        if self._anim.state() != QVariantAnimation.Running:
            self._thumb_pos = target
            self.update()

    def _on_toggled(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        if not self.isVisible():
            self._anim.stop()
            self._thumb_pos = target
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._thumb_pos)
        self._anim.setEndValue(target)
        self._anim.start()

    def _on_anim_value(self, value: float) -> None:
        self._thumb_pos = float(value)
        self.update()

    def sizeHint(self) -> QSize:
        if not self.text():
            return QSize(40, 22)
        metrics = self.fontMetrics()
        return QSize(48 + metrics.horizontalAdvance(self.text()) + 6, max(24, metrics.height() + 4))

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        p = get_palette(self._theme)

        track_w = 38.0
        track_h = 20.0
        track_x = 1.0
        track_y = (self.height() - track_h) / 2.0
        track_rect = QRectF(track_x, track_y, track_w, track_h)

        enabled = self.isEnabled()
        checked = self.isChecked()
        hovered = enabled and self.underMouse()

        if not enabled:
            track_fill = QColor(p["border"])
            track_border = QColor(p["border"])
        elif checked:
            track_fill = QColor(p["accent_hover"] if hovered else p["accent"])
            track_border = track_fill
        else:
            base = QColor("#CBD5E1" if self._theme == "light" else "#334155")
            if hovered:
                base = QColor("#94A3B8" if self._theme == "light" else "#475569")
            track_fill = base
            track_border = QColor(p["border_strong"])

        if self.hasFocus():
            focus_rect = track_rect.adjusted(-1.5, -1.5, 1.5, 1.5)
            painter.setPen(QPen(QColor(p["accent_border"]), 1.5))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(focus_rect, (track_h + 3.0) / 2.0, (track_h + 3.0) / 2.0)

        painter.setPen(QPen(track_border, 1.0))
        painter.setBrush(track_fill)
        painter.drawRoundedRect(track_rect, track_h / 2.0, track_h / 2.0)

        thumb_d = 14.0
        margin = (track_h - thumb_d) / 2.0
        min_x = track_x + margin
        max_x = track_x + track_w - margin - thumb_d
        thumb_x = min_x + (max_x - min_x) * self._thumb_pos
        thumb_y = track_y + margin
        thumb_rect = QRectF(thumb_x, thumb_y, thumb_d, thumb_d)

        shadow_color = QColor(15, 23, 42, 42 if enabled else 18)
        painter.setPen(QPen(shadow_color, 1.0))
        thumb_color = QColor("#FFFFFF") if enabled else QColor(p["bg_subtle"])
        painter.setBrush(thumb_color)
        painter.drawEllipse(thumb_rect)

        label_text = self.text()
        if label_text:
            painter.setPen(QColor(p["text_primary"] if enabled else p["text_muted"]))
            painter.drawText(
                QRectF(track_x + track_w + 10.0, 0.0, max(0.0, self.width() - (track_x + track_w + 10.0)), self.height()),
                Qt.AlignVCenter | Qt.AlignLeft,
                label_text,
            )


class AvatarWidget(QWidget):
    def __init__(self, size: int = 40, parent: QWidget | None = None):
        super().__init__(parent)
        self._size = size
        self._name = ""
        self._seed = ""
        self._is_group = False
        self._avatar_path: Path | str | None = None
        self._member_count = 0
        self._member_avatar_paths: list[Path | str] = []
        self._is_admin = False
        self._badge_bg = "#1E2026"
        self.setFixedSize(size, size)

    def set_identity(
        self,
        name: str,
        seed: str = "",
        is_group: bool = False,
        avatar_path: Path | str | None = None,
        member_count: int = 0,
        member_avatar_paths: list[Path | str] | None = None,
        is_admin: bool = False,
        badge_bg: str = "#1E2026",
    ) -> None:
        self._name = name
        self._seed = seed or name
        self._is_group = is_group
        self._avatar_path = avatar_path
        self._member_count = int(member_count or 0)
        self._member_avatar_paths = list(member_avatar_paths or [])
        self._is_admin = is_admin
        self._badge_bg = badge_bg
        self.update()

    def set_avatar_path(self, path: Path | str | None) -> None:
        if path == self._avatar_path:
            return
        self._avatar_path = path
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self._size, self._size)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        paint_avatar(
            painter,
            QRectF(0, 0, self._size, self._size),
            self._name,
            self._seed,
            is_group=self._is_group,
            avatar_path=self._avatar_path,
            member_count=self._member_count,
            member_avatar_paths=self._member_avatar_paths,
            is_admin=self._is_admin,
            badge_bg=self._badge_bg,
            font_base=self.font(),
        )


class StatusDot(QWidget):
    _PULSE_STATES = frozenset({"online", "listening", "reconnecting"})
    _STATE_COLORS = {
        "online": "#22C55E",
        "listening": "#22C55E",
        "reconnecting": "#F59E0B",
        "starting": "#3B82F6",
        "restoring": "#3B82F6",
        "connecting": "#3B82F6",
        "authenticating": "#3B82F6",
        "qr_pending": "#F59E0B",
        "qr_wait": "#F59E0B",
        "qr_scanned": "#F59E0B",
        "needs_qr": "#F59E0B",
        "qr_expired": "#F59E0B",
        "error": "#EF4444",
        "fatal": "#EF4444",
        "archive_error": "#EF4444",
        "stopped": "#64748B",
        "logged_out": "#64748B",
        "offline": "#64748B",
        "disabled": "#64748B",
    }
    _STATE_ALIASES = {
        "active": "online",
        "connected": "online",
        "disconnected": "offline",
    }

    def __init__(self, size: int = 12, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("StatusDot")
        self._color = QColor("#64748B")
        self._size = size
        self._status = "stopped"
        self._pulse_value = 0.0
        self._pulse_animation = QVariantAnimation(self)
        self._pulse_animation.setStartValue(0.0)
        self._pulse_animation.setEndValue(1.0)
        self._pulse_animation.setDuration(1400)
        self._pulse_animation.setLoopCount(-1)
        self._pulse_animation.valueChanged.connect(self._on_pulse_value)
        self.setFixedSize(size + 4, size + 4)

    @property
    def status(self) -> str:
        return self._status

    @property
    def is_pulsing(self) -> bool:
        return self._pulse_animation.state() == QVariantAnimation.Running

    def set_color(self, hex_color: str) -> None:
        """Set a static custom color without changing the legacy API."""
        self._status = ""
        self._pulse_animation.stop()
        self._pulse_value = 0.0
        self._color = QColor(hex_color)
        self.update()

    def set_status(self, state: str) -> None:
        normalized = str(state or "stopped").strip().lower()
        normalized = self._STATE_ALIASES.get(normalized, normalized)
        self._status = normalized
        self._color = QColor(self._STATE_COLORS.get(normalized, "#64748B"))
        if normalized in self._PULSE_STATES:
            self._pulse_value = 0.0
            if not self.is_pulsing:
                self._pulse_animation.start()
        else:
            self._pulse_animation.stop()
            self._pulse_value = 0.0
        self.update()

    def _on_pulse_value(self, value: float) -> None:
        self._pulse_value = float(value)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        halo = QColor(self._color)
        halo.setAlpha(int(45 + 40 * self._pulse_value))
        halo_radius = self._size / 2.0 + 1.5 + 2.0 * self._pulse_value
        painter.setPen(Qt.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QPointF(cx, cy), halo_radius, halo_radius)
        painter.setBrush(self._color)
        painter.drawEllipse(QPointF(cx, cy), self._size / 2.0 - 1.0, self._size / 2.0 - 1.0)


class QRCodeFrame(QFrame):
    """White QR quiet zone with accent corners and a theme-aware waiting border."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("QrBox")
        self.setAccessibleName("Khu vực quét mã QR")
        self._theme = "light"
        self._waiting = False
        self._border_color = QColor("#E5EAF2")
        self._accent_color = QColor("#0068FF")
        self.set_theme("light")

    @property
    def is_waiting(self) -> bool:
        return self._waiting

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        palette = get_palette(self._theme)
        self._border_color = QColor(palette["border_strong"])
        self._accent_color = QColor(palette["accent"])
        self.update()

    def set_waiting(self, waiting: bool) -> None:
        waiting = bool(waiting)
        if waiting != self._waiting:
            self._waiting = waiting
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect())

        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawRoundedRect(rect, 16, 16)

        border_rect = rect.adjusted(1, 1, -1, -1)
        border = self._accent_color if self._waiting else self._border_color
        painter.setPen(QPen(border, 2 if self._waiting else 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(border_rect, 15, 15)

        inset = 8.0
        length = 22.0
        right = self.width() - inset
        bottom = self.height() - inset
        painter.setPen(QPen(self._accent_color, 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawLine(QPointF(inset, inset), QPointF(inset + length, inset))
        painter.drawLine(QPointF(inset, inset), QPointF(inset, inset + length))
        painter.drawLine(QPointF(right - length, inset), QPointF(right, inset))
        painter.drawLine(QPointF(right, inset), QPointF(right, inset + length))
        painter.drawLine(QPointF(inset, bottom - length), QPointF(inset, bottom))
        painter.drawLine(QPointF(inset, bottom), QPointF(inset + length, bottom))
        painter.drawLine(QPointF(right - length, bottom), QPointF(right, bottom))
        painter.drawLine(QPointF(right, bottom - length), QPointF(right, bottom))


def make_badge_label(text: str = "", object_name: str = "BadgeNeutral") -> QLabel:
    label = QLabel(text)
    label.setObjectName(object_name)
    label.setAlignment(Qt.AlignCenter)
    label.setTextFormat(Qt.PlainText)
    return label
