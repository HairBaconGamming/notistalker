from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .icons import render_icon
from .style import get_palette


# Cấu hình danh sách các tab chính của Board nhóm
TABS: tuple[tuple[str, str], ...] = (
    ("poll", "Poll"),
    ("note", "Ghi chú"),
    ("pin", "Tin ghim"),
    ("reminder", "Reminder"),
)

_TAB_TITLES: dict[str, str] = dict(TABS)

_TEXT_KEYS = (
    "title",
    "question",
    "text",
    "msg",
    "caption",
    "content",
    "fileName",
    "filename",
    "href",
    "url",
    "mediaTitle",
    "description",
    "name",
)
_NESTED_KEYS = ("params", "data", "payload", "message", "content")

_FALLBACK_TITLES: dict[str, str] = {
    "poll": "Cuộc bình chọn",
    "note": "Ghi chú nhóm",
    "pin": "Tin nhắn đã ghim",
    "reminder": "Nhắc hẹn nhóm",
}

_KIND_BADGES: dict[str, str] = {
    "poll": "POLL",
    "note": "GHI CHÚ",
    "pin": "TIN GHIM",
    "reminder": "NHẮC HẸN",
}


# ---------------------------------------------------------------------------
# Hệ thống Design Tokens & QSS động (Light / Dark Theme)
# ---------------------------------------------------------------------------


def _resolve_tokens(theme: str) -> dict[str, str]:
    """Hợp nhất palette từ hệ thống với bộ token giao diện hiện đại (Light/Dark)."""
    normalized = "dark" if theme == "dark" else "light"
    try:
        base = get_palette(normalized) or {}
    except Exception:
        base = {}

    if normalized == "dark":
        defaults = {
            "bg_canvas": "#0F172A",
            "bg_surface": "#1E293B",
            "bg_card": "#1E293B",
            "bg_card_hover": "#263348",
            "bg_card_pressed": "#172033",
            "bg_subtle": "#0F172A",
            "bg_input": "#0F172A",
            "border": "#334155",
            "border_hover": "#475569",
            "border_subtle": "#1E293B",
            "text_primary": "#F8FAFC",
            "text_secondary": "#CBD5E1",
            "text_muted": "#94A3B8",
            "accent": "#3B82F6",
            "accent_hover": "#60A5FA",
            "accent_soft": "#172554",
            "accent_border": "#1D4ED8",
            "open_fg": "#34D399",
            "open_bg": "#064E3B",
            "open_border": "#065F46",
            "closed_fg": "#94A3B8",
            "closed_bg": "#273549",
            "closed_border": "#334155",
            "warn_fg": "#FBBF24",
            "warn_bg": "#451A03",
            "warn_border": "#78350F",
            "error_fg": "#FCA5A5",
            "error_bg": "#450A0A",
            "error_border": "#7F1D1D",
            "progress_track": "#0F172A",
            "scrollbar_handle": "#334155",
            "scrollbar_hover": "#475569",
        }
    else:
        defaults = {
            "bg_canvas": "#F8FAFC",
            "bg_surface": "#FFFFFF",
            "bg_card": "#FFFFFF",
            "bg_card_hover": "#F8FAFC",
            "bg_card_pressed": "#F1F5F9",
            "bg_subtle": "#F1F5F9",
            "bg_input": "#F8FAFC",
            "border": "#E2E8F0",
            "border_hover": "#CBD5E1",
            "border_subtle": "#EEF2F6",
            "text_primary": "#0F172A",
            "text_secondary": "#334155",
            "text_muted": "#64748B",
            "accent": "#0068FF",
            "accent_hover": "#0054CC",
            "accent_soft": "#EFF6FF",
            "accent_border": "#BFDBFE",
            "open_fg": "#047857",
            "open_bg": "#ECFDF5",
            "open_border": "#A7F3D0",
            "closed_fg": "#475569",
            "closed_bg": "#F1F5F9",
            "closed_border": "#CBD5E1",
            "warn_fg": "#B45309",
            "warn_bg": "#FFFBEB",
            "warn_border": "#FDE68A",
            "error_fg": "#B91C1C",
            "error_bg": "#FEF2F2",
            "error_border": "#FECACA",
            "progress_track": "#E2E8F0",
            "scrollbar_handle": "#CBD5E1",
            "scrollbar_hover": "#94A3B8",
        }

    # Cho phép palette bên ngoài ghi đè các khóa tương thích nếu tồn tại
    for key in ("text_primary", "text_secondary", "accent"):
        if isinstance(base.get(key), str) and base[key].strip():
            defaults[key] = base[key].strip()

    return defaults


def _build_stylesheet(t: dict[str, str]) -> str:
    """Sinh QSS đồng bộ, sắc nét cho toàn bộ Panel và Dialog chi tiết."""
    return f"""
        QWidget#GroupBoardPanel {{
            background-color: {t["bg_canvas"]};
            border-left: 1px solid {t["border"]};
            color: {t["text_primary"]};
        }}

        QFrame#BoardPanelHeader {{
            background-color: {t["bg_surface"]};
            border-bottom: 1px solid {t["border"]};
        }}

        QFrame#BoardHeaderBadge {{
            background-color: {t["accent_soft"]};
            border: 1px solid {t["accent_border"]};
            border-radius: 9px;
        }}

        QLabel#BoardHeaderGlyph {{
            color: {t["accent"]};
            font-size: 13px;
            font-weight: 700;
            background: transparent;
        }}

        QLabel#SectionTitle {{
            color: {t["text_primary"]};
            font-size: 14px;
            font-weight: 700;
            background: transparent;
        }}

        QLabel#BoardCountPill {{
            background-color: {t["accent_soft"]};
            color: {t["accent"]};
            border: 1px solid {t["accent_border"]};
            border-radius: 9px;
            padding: 1px 7px;
            font-size: 11px;
            font-weight: 700;
        }}

        QLabel#Muted {{
            color: {t["text_muted"]};
            font-size: 12px;
            background: transparent;
        }}

        QPushButton#BoardIconButton {{
            background-color: transparent;
            border: 1px solid transparent;
            border-radius: 8px;
            min-width: 30px;
            max-width: 30px;
            min-height: 30px;
            max-height: 30px;
            padding: 0px;
        }}
        QPushButton#BoardIconButton:hover {{
            background-color: {t["bg_subtle"]};
            border-color: {t["border"]};
        }}
        QPushButton#BoardIconButton:pressed {{
            background-color: {t["bg_card_pressed"]};
        }}

        /* Thanh Segmented Tabs */
        QFrame#BoardTabsWrap {{
            background-color: {t["bg_surface"]};
            border-bottom: 1px solid {t["border"]};
        }}

        QFrame#BoardTabsRail {{
            background-color: {t["bg_subtle"]};
            border: 1px solid {t["border_subtle"]};
            border-radius: 10px;
        }}

        QPushButton#BoardTab {{
            background-color: transparent;
            color: {t["text_muted"]};
            border: 1px solid transparent;
            border-radius: 7px;
            padding: 5px 6px;
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton#BoardTab:hover {{
            color: {t["text_primary"]};
        }}
        QPushButton#BoardTab:checked {{
            background-color: {t["bg_surface"]};
            color: {t["accent"]};
            border-color: {t["border"]};
            font-weight: 700;
        }}

        /* Thanh tìm kiếm nhanh */
        QFrame#BoardSearchWrap {{
            background-color: {t["bg_canvas"]};
            border-bottom: 1px solid {t["border_subtle"]};
        }}

        QFrame#BoardSearchBox {{
            background-color: {t["bg_surface"]};
            border: 1px solid {t["border"]};
            border-radius: 9px;
        }}
        QFrame#BoardSearchBox[focused="true"] {{
            border: 1px solid {t["accent"]};
        }}

        QLineEdit#BoardSearchInput {{
            background: transparent;
            border: none;
            color: {t["text_primary"]};
            font-size: 12px;
            padding: 4px 2px;
            selection-background-color: {t["accent"]};
        }}

        QPushButton#BoardClearSearch {{
            background: transparent;
            border: none;
            color: {t["text_muted"]};
            font-size: 11px;
            font-weight: 700;
            border-radius: 6px;
            min-width: 20px;
            max-width: 20px;
            min-height: 20px;
            max-height: 20px;
        }}
        QPushButton#BoardClearSearch:hover {{
            background-color: {t["bg_subtle"]};
            color: {t["text_primary"]};
        }}

        /* Vùng cuộn & Scrollbar tinh gọn */
        QScrollArea#BoardScroll,
        QWidget#BoardViewport,
        QWidget#BoardContentHost {{
            background-color: {t["bg_canvas"]};
            border: none;
        }}

        QScrollBar:vertical {{
            background: transparent;
            width: 6px;
            margin: 4px 1px 4px 0px;
        }}
        QScrollBar::handle:vertical {{
            background: {t["scrollbar_handle"]};
            border-radius: 3px;
            min-height: 28px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {t["scrollbar_hover"]};
        }}
        QScrollBar::add-line:vertical,
        QScrollBar::sub-line:vertical,
        QScrollBar::add-page:vertical,
        QScrollBar::sub-page:vertical {{
            background: none;
            height: 0px;
        }}

        /* Thẻ nội dung Board (BoardCardFrame) */
        QFrame#BoardCard {{
            background-color: {t["bg_card"]};
            border: 1px solid {t["border"]};
            border-radius: 12px;
        }}
        QFrame#BoardCard[hovered="true"] {{
            background-color: {t["bg_card_hover"]};
            border-color: {t["border_hover"]};
        }}
        QFrame#BoardCard[pressed="true"] {{
            background-color: {t["bg_card_pressed"]};
            border-color: {t["accent"]};
        }}

        QLabel#BoardCardKind {{
            background-color: {t["accent_soft"]};
            color: {t["accent"]};
            border-radius: 5px;
            padding: 2px 7px;
            font-size: 10px;
            font-weight: 700;
            letter-spacing: 0.4px;
        }}
        QLabel#BoardCardKind[kind="note"] {{
            background-color: {t["open_bg"]};
            color: {t["open_fg"]};
        }}
        QLabel#BoardCardKind[kind="pin"] {{
            background-color: {t["warn_bg"]};
            color: {t["warn_fg"]};
        }}
        QLabel#BoardCardKind[kind="reminder"] {{
            background-color: {t["accent_soft"]};
            color: {t["accent"]};
        }}

        QLabel#BoardStatus {{
            border-radius: 6px;
            padding: 2px 8px;
            font-size: 11px;
            font-weight: 600;
            border: 1px solid transparent;
        }}
        QLabel#BoardStatus[state="open"] {{
            background-color: {t["open_bg"]};
            color: {t["open_fg"]};
            border-color: {t["open_border"]};
        }}
        QLabel#BoardStatus[state="closed"] {{
            background-color: {t["closed_bg"]};
            color: {t["closed_fg"]};
            border-color: {t["closed_border"]};
        }}
        QLabel#BoardStatus[state="upcoming"] {{
            background-color: {t["warn_bg"]};
            color: {t["warn_fg"]};
            border-color: {t["warn_border"]};
        }}
        QLabel#BoardStatus[state="neutral"] {{
            background-color: {t["bg_subtle"]};
            color: {t["text_secondary"]};
            border-color: {t["border"]};
        }}

        QLabel#BoardCardTitle {{
            color: {t["text_primary"]};
            font-size: 13px;
            font-weight: 600;
            background: transparent;
        }}

        QLabel#BoardCardExcerpt {{
            color: {t["text_secondary"]};
            font-size: 12px;
            background: transparent;
        }}

        QLabel#BoardCardMeta {{
            color: {t["text_muted"]};
            font-size: 11px;
            background: transparent;
        }}

        QLabel#BoardCardChevron {{
            color: {t["accent"]};
            font-size: 11px;
            font-weight: 600;
            background: transparent;
        }}

        QLabel#BoardLinkChip {{
            background-color: {t["bg_subtle"]};
            color: {t["accent"]};
            border: 1px solid {t["border"]};
            border-radius: 6px;
            padding: 3px 8px;
            font-size: 11px;
            font-weight: 500;
        }}

        /* Mini-bar xem trước lựa chọn Poll ngay trên thẻ */
        QFrame#PollMiniPreview {{
            background-color: {t["bg_subtle"]};
            border: 1px solid {t["border_subtle"]};
            border-radius: 8px;
        }}

        QProgressBar#BoardMiniBar {{
            background-color: {t["progress_track"]};
            border: none;
            border-radius: 3px;
            min-height: 5px;
            max-height: 5px;
        }}
        QProgressBar#BoardMiniBar::chunk {{
            background-color: {t["accent"]};
            border-radius: 3px;
        }}

        /* Trạng thái Loading / Empty / Error */
        QProgressBar#BoardProgress {{
            background-color: {t["progress_track"]};
            border: none;
            border-radius: 3px;
            min-height: 5px;
            max-height: 5px;
        }}
        QProgressBar#BoardProgress::chunk {{
            background-color: {t["accent"]};
            border-radius: 3px;
        }}

        QFrame#BoardSkeletonCard {{
            background-color: {t["bg_card"]};
            border: 1px solid {t["border"]};
            border-radius: 12px;
        }}

        QFrame#BoardSkeletonLine {{
            background-color: {t["bg_subtle"]};
            border-radius: 4px;
        }}

        QFrame#BoardStateCard {{
            background-color: {t["bg_surface"]};
            border: 1px solid {t["border"]};
            border-radius: 14px;
        }}

        QFrame#BoardErrorCard {{
            background-color: {t["error_bg"]};
            border: 1px solid {t["error_border"]};
            border-radius: 12px;
        }}

        QLabel#BoardError {{
            color: {t["error_fg"]};
            font-size: 12px;
            font-weight: 600;
            background: transparent;
        }}

        /* Nút bấm chuẩn */
        QPushButton#SmallAction {{
            background-color: {t["bg_surface"]};
            color: {t["text_primary"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
            padding: 5px 12px;
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton#SmallAction:hover {{
            background-color: {t["bg_subtle"]};
            border-color: {t["border_hover"]};
        }}
        QPushButton#SmallAction:pressed {{
            background-color: {t["bg_card_pressed"]};
        }}

        QPushButton#PrimaryAction {{
            background-color: {t["accent"]};
            color: #FFFFFF;
            border: 1px solid {t["accent"]};
            border-radius: 8px;
            padding: 6px 14px;
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton#PrimaryAction:hover {{
            background-color: {t["accent_hover"]};
            border-color: {t["accent_hover"]};
        }}

        /* Footer */
        QFrame#BoardFooter {{
            background-color: {t["bg_surface"]};
            border-top: 1px solid {t["border"]};
        }}

        /* Dialog chi tiết (Poll & Nội dung Board) */
        QDialog#PollDetailDialog {{
            background-color: {t["bg_canvas"]};
            color: {t["text_primary"]};
        }}

        QFrame#DialogHeader,
        QFrame#DialogFooter {{
            background-color: {t["bg_surface"]};
            border-bottom: 1px solid {t["border"]};
        }}
        QFrame#DialogFooter {{
            border-bottom: none;
            border-top: 1px solid {t["border"]};
        }}

        QFrame#DialogContentBox {{
            background-color: {t["bg_surface"]};
            border: 1px solid {t["border"]};
            border-radius: 12px;
        }}

        QFrame#BoardPollOption {{
            background-color: {t["bg_surface"]};
            border: 1px solid {t["border"]};
            border-radius: 10px;
        }}
        QFrame#BoardPollOption[leader="true"] {{
            background-color: {t["accent_soft"]};
            border-color: {t["accent_border"]};
        }}

        QProgressBar#DetailPollBar {{
            background-color: {t["progress_track"]};
            border: none;
            border-radius: 4px;
            min-height: 7px;
            max-height: 7px;
        }}
        QProgressBar#DetailPollBar::chunk {{
            background-color: {t["accent"]};
            border-radius: 4px;
        }}
    """


# ---------------------------------------------------------------------------
# Hàm tiện ích xử lý layout, dữ liệu và định dạng hiển thị
# ---------------------------------------------------------------------------


def _clear_layout(layout) -> None:
    """Dọn dẹp toàn bộ widget và layout con một cách an toàn, tránh rò rỉ bộ nhớ."""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())
            item.layout().deleteLater()


def _safe_icon(name: str, color: str, size: int = 16) -> QIcon:
    """Gọi render_icon an toàn để không phát sinh lỗi nếu thiếu asset icon."""
    try:
        return render_icon(name, color, size=size)
    except Exception:
        return QIcon()


def _short_text(value: str, limit: int = 240) -> str:
    text = " ".join(value.split())
    return text if len(text) <= limit else f"{text[: limit - 1].rstrip()}…"


def _human_text(value: Any, depth: int = 0, preserve_newlines: bool = False) -> str:
    """Trích xuất chuỗi văn bản có ý nghĩa từ cấu trúc JSON/dict lồng nhau của Zalo."""
    if depth > 4:
        return ""
    if isinstance(value, dict):
        for key in _TEXT_KEYS:
            found = _human_text(value.get(key), depth + 1, preserve_newlines=preserve_newlines)
            if found:
                return found
        for key in _NESTED_KEYS:
            found = _human_text(value.get(key), depth + 1, preserve_newlines=preserve_newlines)
            if found:
                return found
        return ""
    if isinstance(value, list):
        for entry in value:
            found = _human_text(entry, depth + 1, preserve_newlines=preserve_newlines)
            if found:
                return found
        return ""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    if text[0] in "[{":
        if len(text) > 32_768:
            return ""
        try:
            return _human_text(json.loads(text), depth + 1, preserve_newlines=preserve_newlines)
        except (TypeError, ValueError, RecursionError):
            return ""
    if text.lower().startswith(("https://", "http://")):
        if preserve_newlines:
            return text
        try:
            parsed = urlsplit(text)
            if parsed.netloc:
                return _short_text(f"{parsed.netloc}{parsed.path}".rstrip("/"), 180)
        except ValueError:
            return ""
    if preserve_newlines:
        lines = [" ".join(line.split()) for line in text.splitlines()]
        cleaned = "\n".join(line for line in lines if line)
        return cleaned if len(cleaned) <= 4000 else f"{cleaned[:3999].rstrip()}…"
    return _short_text(text)


def _extract_url(value: Any, depth: int = 0) -> str:
    """Tìm URL đầu tiên trong payload để hiển thị chip liên kết gọn gàng."""
    if depth > 4:
        return ""
    if isinstance(value, dict):
        for key in ("href", "url", "link", "params", "data", "payload"):
            found = _extract_url(value.get(key), depth + 1)
            if found:
                return found
        return ""
    if isinstance(value, list):
        for entry in value:
            found = _extract_url(entry, depth + 1)
            if found:
                return found
        return ""
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.lower().startswith(("https://", "http://")):
            return candidate
    return ""


def _title(item: dict[str, Any]) -> str:
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    return _human_text(payload) or _FALLBACK_TITLES.get(str(item.get("kind")), "Nội dung board")


def _int_value(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _normalize_timestamp_ms(value: Any) -> int:
    try:
        timestamp = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    if timestamp <= 0:
        return 0
    if timestamp < 100_000_000_000:
        timestamp *= 1000
    return timestamp


def _time_text(value: Any) -> str:
    timestamp = _normalize_timestamp_ms(value)
    if timestamp <= 0:
        return ""
    try:
        return datetime.fromtimestamp(timestamp / 1000).strftime("%d/%m %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def _reminder_schedule(value: Any) -> tuple[str, str, str]:
    """Trả về (thời gian hiển thị, nhãn trạng thái, state_key) cho Reminder."""
    timestamp = _normalize_timestamp_ms(value)
    if timestamp <= 0:
        return "", "", "neutral"
    try:
        dt = datetime.fromtimestamp(timestamp / 1000)
        now = datetime.now()
        formatted = dt.strftime("%d/%m/%Y · %H:%M")
        if dt.date() == now.date():
            formatted = f"Hôm nay · {dt.strftime('%H:%M')}"
        if dt >= now:
            return formatted, "Sắp diễn ra", "upcoming"
        return formatted, "Đã qua", "closed"
    except (OSError, OverflowError, ValueError):
        return "", "", "neutral"


def _poll_breakdown(payload: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    """Tính toán số phiếu, tỷ lệ phần trăm và lựa chọn dẫn đầu cho Poll."""
    raw_options = payload.get("options") if isinstance(payload.get("options"), list) else []
    parsed: list[dict[str, Any]] = []
    sum_option_votes = 0

    for idx, raw in enumerate(raw_options):
        opt = raw if isinstance(raw, dict) else {}
        votes = max(0, _int_value(opt.get("votes")))
        sum_option_votes += votes
        parsed.append(
            {
                "content": str(opt.get("content") or f"Lựa chọn {idx + 1}"),
                "votes": votes,
                "percent": 0,
                "is_leader": False,
            }
        )

    declared_voters = max(0, _int_value(payload.get("num_vote")))
    denominator = max(sum_option_votes, declared_voters, 1)
    max_votes = max((opt["votes"] for opt in parsed), default=0)

    if sum_option_votes > 0:
        for opt in parsed:
            opt["percent"] = round((opt["votes"] / denominator) * 100)
            opt["is_leader"] = max_votes > 0 and opt["votes"] == max_votes

    return declared_voters, parsed


# ---------------------------------------------------------------------------
# Custom Interactive Card Widget (Khắc phục triệt để lỗi QPushButton + Layout)
# ---------------------------------------------------------------------------


class BoardCardFrame(QFrame):
    """Thẻ QFrame có khả năng tương tác chuột/bàn phím chuẩn xác, không bị cắt chiều cao."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("BoardCard")
        self.setProperty("hovered", False)
        self.setProperty("pressed", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

    def _refresh_style(self) -> None:
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
        self.update()

    def enterEvent(self, event) -> None:
        self.setProperty("hovered", True)
        self._refresh_style()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.setProperty("hovered", False)
        self.setProperty("pressed", False)
        self._refresh_style()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setProperty("pressed", True)
            self._refresh_style()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        was_pressed = bool(self.property("pressed"))
        self.setProperty("pressed", False)
        self._refresh_style()
        if was_pressed and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _FocusFilter(QObject):
    """Bộ lọc sự kiện giúp làm nổi bật viền ô tìm kiếm khi người dùng nhập liệu."""

    def __init__(self, target_frame: QFrame, parent: QObject | None = None):
        super().__init__(parent)
        self._target = target_frame

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self._target.setProperty("focused", event.type() == QEvent.Type.FocusIn)
            style = self._target.style()
            if style is not None:
                style.unpolish(self._target)
                style.polish(self._target)
        return super().eventFilter(watched, event)


# ---------------------------------------------------------------------------
# Hộp thoại chi tiết nội dung Board & Poll (Hỗ trợ Light/Dark + Sao chép)
# ---------------------------------------------------------------------------


class PollDetailDialog(QDialog):
    """Hộp thoại xem chi tiết Poll hoặc nội dung Ghi chú / Tin ghim / Reminder."""

    def __init__(
        self,
        item: dict[str, Any],
        parent: QWidget | None = None,
        theme: str | None = None,
    ):
        super().__init__(parent)
        resolved_theme = theme or getattr(parent, "_theme", "light")
        self._theme = "dark" if resolved_theme == "dark" else "light"
        self._tokens = _resolve_tokens(self._theme)
        self._item = item if isinstance(item, dict) else {}
        self._kind = str(self._item.get("kind") or "poll")

        kind_titles = {
            "poll": "Chi tiết bình chọn",
            "note": "Chi tiết ghi chú",
            "pin": "Chi tiết tin ghim",
            "reminder": "Chi tiết nhắc hẹn",
        }
        dialog_title = kind_titles.get(self._kind, "Chi tiết nội dung")

        self.setObjectName("PollDetailDialog")
        self.setWindowTitle(dialog_title)
        self.setAccessibleName(f"{dialog_title} chỉ đọc")
        self.resize(460, 480)
        self.setMinimumSize(380, 340)
        self.setStyleSheet(_build_stylesheet(self._tokens))

        payload = self._item.get("payload") if isinstance(self._item.get("payload"), dict) else {}
        self._copyable_text = self._build_copy_text(payload)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header Dialog
        header = QFrame(self)
        header.setObjectName("DialogHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(16, 12, 12, 12)
        header_layout.setSpacing(8)

        badge = QLabel(_KIND_BADGES.get(self._kind, "BOARD"), header)
        badge.setObjectName("BoardCardKind")
        badge.setProperty("kind", self._kind)
        header_layout.addWidget(badge)

        if self._kind == "poll":
            closed = bool(payload.get("closed"))
            status_pill = QLabel("Đã kết thúc" if closed else "Đang mở", header)
            status_pill.setObjectName("BoardStatus")
            status_pill.setProperty("state", "closed" if closed else "open")
            header_layout.addWidget(status_pill)
        elif self._kind == "reminder":
            when_str, status_str, state_key = _reminder_schedule(payload.get("startTime"))
            if status_str:
                status_pill = QLabel(status_str, header)
                status_pill.setObjectName("BoardStatus")
                status_pill.setProperty("state", state_key)
                header_layout.addWidget(status_pill)

        header_layout.addStretch(1)

        close_icon_btn = QPushButton(header)
        close_icon_btn.setObjectName("BoardIconButton")
        close_icon_btn.setAccessibleName("Đóng hộp thoại")
        close_icon_btn.setToolTip("Đóng")
        close_icon_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_icon_btn.setIcon(_safe_icon("close", self._tokens["text_secondary"], size=16))
        close_icon_btn.clicked.connect(self.accept)
        header_layout.addWidget(close_icon_btn)
        root.addWidget(header)

        # Vùng nội dung có thanh cuộn (tránh tràn màn hình khi Poll có nhiều lựa chọn)
        scroll = QScrollArea(self)
        scroll.setObjectName("BoardScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        body_host = QWidget(scroll)
        body_host.setObjectName("BoardContentHost")
        body = QVBoxLayout(body_host)
        body.setContentsMargins(16, 14, 16, 16)
        body.setSpacing(12)

        if self._kind == "poll":
            self._build_poll_body(body, body_host, payload)
        else:
            self._build_generic_body(body, body_host, payload)

        body.addStretch(1)
        scroll.setWidget(body_host)
        root.addWidget(scroll, 1)

        # Footer Dialog với nút Sao chép & Đóng
        footer = QFrame(self)
        footer.setObjectName("DialogFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(16, 10, 16, 10)
        footer_layout.setSpacing(8)

        note = QLabel("Chế độ chỉ đọc · đồng bộ từ Zalo", footer)
        note.setObjectName("Muted")
        footer_layout.addWidget(note, 1)

        self._copy_btn = QPushButton("Sao chép", footer)
        self._copy_btn.setObjectName("SmallAction")
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.clicked.connect(self._copy_content)
        footer_layout.addWidget(self._copy_btn)

        close_btn = QPushButton("Đóng", footer)
        close_btn.setObjectName("PrimaryAction")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        footer_layout.addWidget(close_btn)

        root.addWidget(footer)

    def _build_poll_body(self, body: QVBoxLayout, host: QWidget, payload: dict[str, Any]) -> None:
        question_text = str(payload.get("question") or _title(self._item))
        title = QLabel(question_text, host)
        title.setObjectName("SectionTitle")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        body.addWidget(title)

        voters, options = _poll_breakdown(payload)
        updated = _time_text(self._item.get("updatedAt"))
        meta_parts = [f"{voters} người tham gia", f"{len(options)} lựa chọn"]
        if updated:
            meta_parts.append(f"Cập nhật {updated}")
        meta = QLabel(" · ".join(meta_parts), host)
        meta.setObjectName("Muted")
        body.addWidget(meta)

        if not options:
            empty_box = QFrame(host)
            empty_box.setObjectName("DialogContentBox")
            empty_layout = QVBoxLayout(empty_box)
            empty_layout.setContentsMargins(14, 14, 14, 14)
            empty_lbl = QLabel("Cuộc bình chọn này chưa có lựa chọn nào.", empty_box)
            empty_lbl.setObjectName("Muted")
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_layout.addWidget(empty_lbl)
            body.addWidget(empty_box)
            return

        for opt in options:
            box = QFrame(host)
            box.setObjectName("BoardPollOption")
            box.setProperty("leader", bool(opt["is_leader"]))
            opt_layout = QVBoxLayout(box)
            opt_layout.setContentsMargins(12, 10, 12, 10)
            opt_layout.setSpacing(6)

            top_row = QHBoxLayout()
            top_row.setSpacing(8)

            prefix = "★ " if opt["is_leader"] else ""
            opt_text = QLabel(f"{prefix}{opt['content']}", box)
            opt_text.setObjectName("BoardCardTitle")
            opt_text.setTextFormat(Qt.TextFormat.PlainText)
            opt_text.setWordWrap(True)
            top_row.addWidget(opt_text, 1)

            votes_lbl = QLabel(f"{opt['votes']} phiếu ({opt['percent']}%)", box)
            votes_lbl.setObjectName("BoardCardMeta")
            top_row.addWidget(votes_lbl)
            opt_layout.addLayout(top_row)

            bar = QProgressBar(box)
            bar.setObjectName("DetailPollBar")
            bar.setRange(0, 100)
            bar.setValue(int(opt["percent"]))
            bar.setTextVisible(False)
            opt_layout.addWidget(bar)

            body.addWidget(box)

    def _build_generic_body(self, body: QVBoxLayout, host: QWidget, payload: dict[str, Any]) -> None:
        title_text = _title(self._item)
        title = QLabel(title_text, host)
        title.setObjectName("SectionTitle")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        body.addWidget(title)

        meta_items: list[str] = []
        updated = _time_text(self._item.get("updatedAt"))
        if updated:
            meta_items.append(f"Cập nhật: {updated}")
        if self._kind == "reminder":
            when_str, _, _ = _reminder_schedule(payload.get("startTime"))
            if when_str:
                meta_items.append(f"Thời gian hẹn: {when_str}")

        if meta_items:
            meta = QLabel(" · ".join(meta_items), host)
            meta.setObjectName("Muted")
            meta.setWordWrap(True)
            body.addWidget(meta)

        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        full_body = (
            _human_text(params.get("extra"), preserve_newlines=True)
            or _human_text(payload.get("description"), preserve_newlines=True)
            or _human_text(payload, preserve_newlines=True)
        )

        content_box = QFrame(host)
        content_box.setObjectName("DialogContentBox")
        box_layout = QVBoxLayout(content_box)
        box_layout.setContentsMargins(14, 12, 14, 12)
        box_layout.setSpacing(8)

        content_lbl = QLabel(full_body or title_text, content_box)
        content_lbl.setObjectName("BoardCardExcerpt")
        content_lbl.setTextFormat(Qt.TextFormat.PlainText)
        content_lbl.setWordWrap(True)
        content_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box_layout.addWidget(content_lbl)

        url = _extract_url(payload)
        if url:
            url_lbl = QLabel(f"Liên kết: {url}", content_box)
            url_lbl.setObjectName("BoardLinkChip")
            url_lbl.setTextFormat(Qt.TextFormat.PlainText)
            url_lbl.setWordWrap(True)
            url_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            box_layout.addWidget(url_lbl)

        body.addWidget(content_box)

    def _build_copy_text(self, payload: dict[str, Any]) -> str:
        if self._kind == "poll":
            question = str(payload.get("question") or _title(self._item))
            voters, options = _poll_breakdown(payload)
            lines = [f"[Poll] {question} ({voters} người tham gia)"]
            for opt in options:
                lines.append(f"- {opt['content']}: {opt['votes']} phiếu ({opt['percent']}%)")
            return "\n".join(lines)

        title_text = _title(self._item)
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        extra = _human_text(params.get("extra") or payload.get("description"), preserve_newlines=True)
        url = _extract_url(payload)
        parts = [title_text]
        if extra and extra != title_text:
            parts.append(extra)
        if url and url not in "\n".join(parts):
            parts.append(url)
        return "\n\n".join(parts)

    def _copy_content(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None and self._copyable_text:
            clipboard.setText(self._copyable_text)
        self._copy_btn.setText("Đã sao chép ✓")
        QTimer.singleShot(1600, lambda: self._copy_btn.setText("Sao chép") if self._copy_btn else None)


# ---------------------------------------------------------------------------
# Panel chính: GroupBoardPanel
# ---------------------------------------------------------------------------


class GroupBoardPanel(QWidget):
    """Bảng hiển thị Poll, Ghi chú, Tin ghim và Reminder của nhóm Zalo."""

    refreshRequested = Signal()
    closed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("GroupBoardPanel")
        self.setAccessibleName("Board nhóm")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(360)
        self.setMaximumWidth(460)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

        self._theme = "light"
        self._tokens = _resolve_tokens(self._theme)
        self._tab = "poll"
        self._items: list[dict[str, Any]] = []
        self._loading = False
        self._error = ""
        self._thread_name = ""
        self._search_query = ""
        self._last_synced = ""
        self._tab_buttons: dict[str, QPushButton] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Header
        header = QFrame(self)
        header.setObjectName("BoardPanelHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(14, 10, 10, 10)
        header_layout.setSpacing(10)

        badge_box = QFrame(header)
        badge_box.setObjectName("BoardHeaderBadge")
        badge_box.setFixedSize(32, 32)
        badge_layout = QVBoxLayout(badge_box)
        badge_layout.setContentsMargins(0, 0, 0, 0)
        badge_glyph = QLabel("⊞", badge_box)
        badge_glyph.setObjectName("BoardHeaderGlyph")
        badge_glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge_layout.addWidget(badge_glyph)
        header_layout.addWidget(badge_box)

        heading = QVBoxLayout()
        heading.setSpacing(2)

        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        self.title_label = QLabel("Board nhóm", header)
        self.title_label.setObjectName("SectionTitle")
        title_row.addWidget(self.title_label)

        self.total_badge = QLabel("0", header)
        self.total_badge.setObjectName("BoardCountPill")
        self.total_badge.hide()
        title_row.addWidget(self.total_badge)
        title_row.addStretch(1)
        heading.addLayout(title_row)

        self.subtitle_label = QLabel("Bảng thông tin chung của nhóm", header)
        self.subtitle_label.setObjectName("Muted")
        heading.addWidget(self.subtitle_label)

        header_layout.addLayout(heading, 1)

        refresh_button = QPushButton(header)
        refresh_button.setObjectName("BoardIconButton")
        refresh_button.setAccessibleName("Tải lại board")
        refresh_button.setToolTip("Tải lại dữ liệu board")
        refresh_button.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh_button.clicked.connect(self.refreshRequested.emit)
        header_layout.addWidget(refresh_button)

        close_button = QPushButton(header)
        close_button.setObjectName("BoardIconButton")
        close_button.setAccessibleName("Đóng board")
        close_button.setToolTip("Đóng bảng board")
        close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        close_button.clicked.connect(self.closed.emit)
        header_layout.addWidget(close_button)

        root.addWidget(header)

        # 2. Segmented Tab Bar
        self.tabs = QFrame(self)
        self.tabs.setObjectName("BoardTabsWrap")
        tabs_outer = QVBoxLayout(self.tabs)
        tabs_outer.setContentsMargins(12, 8, 12, 8)

        tabs_rail = QFrame(self.tabs)
        tabs_rail.setObjectName("BoardTabsRail")
        tabs_layout = QHBoxLayout(tabs_rail)
        tabs_layout.setContentsMargins(4, 4, 4, 4)
        tabs_layout.setSpacing(4)

        self._tab_group = QButtonGroup(self)
        self._tab_group.setExclusive(True)
        for kind, label in TABS:
            button = QPushButton(label, tabs_rail)
            button.setObjectName("BoardTab")
            button.setCheckable(True)
            button.setChecked(kind == self._tab)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda _checked=False, value=kind: self._set_tab(value))
            self._tab_group.addButton(button)
            self._tab_buttons[kind] = button
            tabs_layout.addWidget(button, 1)

        tabs_outer.addWidget(tabs_rail)
        root.addWidget(self.tabs)

        # 3. Thanh lọc & tìm kiếm nhanh
        self.search_wrap = QFrame(self)
        self.search_wrap.setObjectName("BoardSearchWrap")
        search_outer = QVBoxLayout(self.search_wrap)
        search_outer.setContentsMargins(12, 8, 12, 8)

        search_box = QFrame(self.search_wrap)
        search_box.setObjectName("BoardSearchBox")
        search_box.setProperty("focused", False)
        search_layout = QHBoxLayout(search_box)
        search_layout.setContentsMargins(10, 3, 6, 3)
        search_layout.setSpacing(6)

        search_glyph = QLabel("⌕", search_box)
        search_glyph.setObjectName("Muted")
        search_layout.addWidget(search_glyph)

        self.search_input = QLineEdit(search_box)
        self.search_input.setObjectName("BoardSearchInput")
        self.search_input.setPlaceholderText("Tìm trong mục đang xem…")
        self.search_input.textChanged.connect(self._on_search_changed)
        self._search_focus_filter = _FocusFilter(search_box, self.search_input)
        self.search_input.installEventFilter(self._search_focus_filter)
        search_layout.addWidget(self.search_input, 1)

        self.clear_search_btn = QPushButton("✕", search_box)
        self.clear_search_btn.setObjectName("BoardClearSearch")
        self.clear_search_btn.setToolTip("Xóa từ khóa tìm kiếm")
        self.clear_search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_search_btn.hide()
        self.clear_search_btn.clicked.connect(self._clear_search)
        search_layout.addWidget(self.clear_search_btn)

        search_outer.addWidget(search_box)
        self.search_wrap.hide()
        root.addWidget(self.search_wrap)

        # 4. Vùng danh sách thẻ có thanh cuộn
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("BoardScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setObjectName("BoardViewport")
        self.scroll.viewport().setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self.content_host = QWidget(self.scroll)
        self.content_host.setObjectName("BoardContentHost")
        self.content_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.content_layout = QVBoxLayout(self.content_host)
        self.content_layout.setContentsMargins(12, 12, 12, 16)
        self.content_layout.setSpacing(10)
        self.scroll.setWidget(self.content_host)
        root.addWidget(self.scroll, 1)

        # 5. Footer trạng thái
        footer = QFrame(self)
        footer.setObjectName("BoardFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(12, 8, 12, 8)
        footer_layout.setSpacing(8)

        self.status_label = QLabel("Chỉ đọc · cập nhật từ Zalo", footer)
        self.status_label.setObjectName("Muted")
        footer_layout.addWidget(self.status_label, 1)

        footer_refresh = QPushButton("Tải lại", footer)
        footer_refresh.setObjectName("SmallAction")
        footer_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        footer_refresh.clicked.connect(self.refreshRequested.emit)
        footer_layout.addWidget(footer_refresh)

        root.addWidget(footer)

        # Áp dụng theme mặc định ngay khi khởi tạo
        self.set_theme("light")
        self.hide()

    # -----------------------------------------------------------------------
    # Public API (Giữ nguyên tương thích 100% với hệ thống hiện tại)
    # -----------------------------------------------------------------------

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        self._tokens = _resolve_tokens(self._theme)
        self.setStyleSheet(_build_stylesheet(self._tokens))

        icon_color = self._tokens["text_secondary"]
        for button in self.findChildren(QPushButton, "BoardIconButton"):
            name = "refresh" if button.accessibleName() == "Tải lại board" else "close"
            button.setIcon(_safe_icon(name, icon_color, size=16))

    def set_thread(self, thread_name: str) -> None:
        self._thread_name = str(thread_name or "").strip()
        display = self._thread_name or "Bảng thông tin chung của nhóm"
        self.subtitle_label.setText(display)
        self.subtitle_label.setToolTip(display)

    def set_items(self, items: list[dict[str, Any]]) -> None:
        self._items = [dict(item) for item in items if isinstance(item, dict)]
        self._loading = False
        self._error = ""
        self._last_synced = datetime.now().strftime("%H:%M")
        self._update_counts_and_chrome()
        self._render()

    def set_loading(self, loading: bool) -> None:
        self._loading = bool(loading)
        self._error = ""
        if self._loading:
            self.status_label.setText("Đang đồng bộ dữ liệu…")
        self._render()

    def set_error(self, message: str) -> None:
        self._loading = False
        self._error = str(message or "Không tải được board.")
        self.status_label.setText("Lỗi đồng bộ · thử tải lại")
        self._render()

    # -----------------------------------------------------------------------
    # Xử lý tương tác nội bộ
    # -----------------------------------------------------------------------

    def _set_tab(self, tab: str) -> None:
        if tab not in _TAB_TITLES:
            return
        self._tab = tab
        for kind, button in self._tab_buttons.items():
            button.setChecked(kind == tab)
        self._render()

    def _on_search_changed(self, text: str) -> None:
        self._search_query = text.strip().lower()
        self.clear_search_btn.setVisible(bool(self._search_query))
        self._render()

    def _clear_search(self) -> None:
        self.search_input.clear()
        self.search_input.setFocus()

    def _update_counts_and_chrome(self) -> None:
        counts: dict[str, int] = {kind: 0 for kind, _ in TABS}
        for item in self._items:
            kind = str(item.get("kind") or "")
            if kind in counts:
                counts[kind] += 1

        for kind, label in TABS:
            btn = self._tab_buttons.get(kind)
            if btn is not None:
                count = counts[kind]
                btn.setText(f"{label} ({count})" if count > 0 else label)

        total = sum(counts.values())
        if total > 0:
            self.total_badge.setText(str(total))
            self.total_badge.show()
            self.search_wrap.show()
        else:
            self.total_badge.hide()
            self.search_wrap.hide()

        if self._last_synced:
            self.status_label.setText(f"Chỉ đọc · cập nhật lúc {self._last_synced}")
        else:
            self.status_label.setText("Chỉ đọc · cập nhật từ Zalo")

    def _matches_search(self, item: dict[str, Any]) -> bool:
        if not self._search_query:
            return True
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        haystack = " ".join(
            [
                _title(item),
                _human_text(payload),
                _extract_url(payload),
            ]
        ).lower()
        return self._search_query in haystack

    def _open_detail(self, item: dict[str, Any]) -> None:
        dialog = PollDetailDialog(item, self, theme=self._theme)
        dialog.exec()

    # -----------------------------------------------------------------------
    # Render các trạng thái & thẻ nội dung
    # -----------------------------------------------------------------------

    def _render(self) -> None:
        _clear_layout(self.content_layout)

        if self._loading:
            self._render_loading_state()
            return

        if self._error:
            self._render_error_state()
            return

        tab_items = [item for item in self._items if item.get("kind") == self._tab]
        filtered_items = [item for item in tab_items if self._matches_search(item)]

        if not tab_items:
            self._render_empty_state(is_filtered=False)
            return

        if not filtered_items:
            self._render_empty_state(is_filtered=True)
            return

        for item in filtered_items:
            if item.get("kind") == "poll":
                self._add_poll_card(item)
            else:
                self._add_info_card(item)

        self.content_layout.addStretch(1)

    def _render_loading_state(self) -> None:
        progress = QProgressBar(self.content_host)
        progress.setObjectName("BoardProgress")
        progress.setRange(0, 0)
        self.content_layout.addWidget(progress)

        # Hiển thị 3 thẻ khung xương (Skeleton cards) tạo cảm giác mượt mà
        for width_ratio in (0.85, 0.72, 0.92):
            skel = QFrame(self.content_host)
            skel.setObjectName("BoardSkeletonCard")
            skel_layout = QVBoxLayout(skel)
            skel_layout.setContentsMargins(14, 12, 14, 12)
            skel_layout.setSpacing(8)

            line1 = QFrame(skel)
            line1.setObjectName("BoardSkeletonLine")
            line1.setFixedHeight(10)
            line1.setMaximumWidth(90)
            skel_layout.addWidget(line1)

            line2 = QFrame(skel)
            line2.setObjectName("BoardSkeletonLine")
            line2.setFixedHeight(14)
            line2.setMaximumWidth(int(300 * width_ratio))
            skel_layout.addWidget(line2)

            line3 = QFrame(skel)
            line3.setObjectName("BoardSkeletonLine")
            line3.setFixedHeight(10)
            line3.setMaximumWidth(160)
            skel_layout.addWidget(line3)

            self.content_layout.addWidget(skel)

        label = QLabel("Đang tải dữ liệu board từ Zalo…", self.content_host)
        label.setObjectName("Muted")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.content_layout.addWidget(label)
        self.content_layout.addStretch(1)

    def _render_error_state(self) -> None:
        card = QFrame(self.content_host)
        card.setObjectName("BoardErrorCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        title = QLabel("Không thể tải dữ liệu Board", card)
        title.setObjectName("BoardError")
        layout.addWidget(title)

        error = QLabel(self._error, card)
        error.setObjectName("BoardCardExcerpt")
        error.setWordWrap(True)
        layout.addWidget(error)

        retry = QPushButton("Thử tải lại", card)
        retry.setObjectName("PrimaryAction")
        retry.setCursor(Qt.CursorShape.PointingHandCursor)
        retry.clicked.connect(self.refreshRequested.emit)
        layout.addWidget(retry, 0, Qt.AlignmentFlag.AlignLeft)

        self.content_layout.addWidget(card)
        self.content_layout.addStretch(1)

    def _render_empty_state(self, is_filtered: bool) -> None:
        self.content_layout.addStretch(1)

        box = QFrame(self.content_host)
        box.setObjectName("BoardStateCard")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(20, 24, 20, 24)
        layout.setSpacing(8)

        glyph_map = {
            "poll": "📊",
            "note": "📝",
            "pin": "📌",
            "reminder": "⏰",
        }
        glyph = QLabel("⌕" if is_filtered else glyph_map.get(self._tab, "📋"), box)
        glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        glyph.setStyleSheet("font-size: 24px; background: transparent;")
        layout.addWidget(glyph)

        title_text = "Không tìm thấy kết quả" if is_filtered else "Chưa có nội dung"
        empty = QLabel(title_text, box)
        empty.setObjectName("SectionTitle")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty.setWordWrap(True)
        layout.addWidget(empty)

        if is_filtered:
            hint_text = f"Không có mục nào khớp với từ khóa “{self._search_query}”."
        else:
            hint_text = f"Nhóm hiện chưa có {_TAB_TITLES[self._tab].lower()} nào được tạo."

        hint = QLabel(hint_text, box)
        hint.setObjectName("Muted")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        if is_filtered:
            reset_btn = QPushButton("Xóa bộ lọc", box)
            reset_btn.setObjectName("SmallAction")
            reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            reset_btn.clicked.connect(self._clear_search)
            layout.addWidget(reset_btn, 0, Qt.AlignmentFlag.AlignCenter)

        self.content_layout.addWidget(box)
        self.content_layout.addStretch(2)

    def _add_poll_card(self, item: dict[str, Any]) -> None:
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        title_text = _title(item)
        voters, options = _poll_breakdown(payload)
        closed = bool(payload.get("closed"))

        card = BoardCardFrame(self.content_host)
        card.setAccessibleName(f"Xem chi tiết poll {title_text}")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        # Hàng trên: Badge POLL + Trạng thái Đang mở / Đã kết thúc
        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        kind = QLabel("POLL", card)
        kind.setObjectName("BoardCardKind")
        kind.setProperty("kind", "poll")
        top_row.addWidget(kind)

        top_row.addStretch(1)

        status = QLabel("Đã kết thúc" if closed else "Đang mở", card)
        status.setObjectName("BoardStatus")
        status.setProperty("state", "closed" if closed else "open")
        top_row.addWidget(status)
        layout.addLayout(top_row)

        # Tiêu đề câu hỏi Poll
        title = QLabel(title_text, card)
        title.setObjectName("BoardCardTitle")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title.setToolTip(title_text)
        layout.addWidget(title)

        # Xem trước tối đa 2 lựa chọn nổi bật kèm thanh tiến độ trực quan
        if options:
            preview = QFrame(card)
            preview.setObjectName("PollMiniPreview")
            preview_layout = QVBoxLayout(preview)
            preview_layout.setContentsMargins(10, 8, 10, 8)
            preview_layout.setSpacing(6)

            for opt in options[:2]:
                opt_row = QHBoxLayout()
                opt_row.setSpacing(6)
                opt_lbl = QLabel(_short_text(opt["content"], 64), preview)
                opt_lbl.setObjectName("BoardCardExcerpt")
                opt_lbl.setTextFormat(Qt.TextFormat.PlainText)
                opt_row.addWidget(opt_lbl, 1)

                pct_lbl = QLabel(f"{opt['percent']}%", preview)
                pct_lbl.setObjectName("BoardCardMeta")
                opt_row.addWidget(pct_lbl)
                preview_layout.addLayout(opt_row)

                mini_bar = QProgressBar(preview)
                mini_bar.setObjectName("BoardMiniBar")
                mini_bar.setRange(0, 100)
                mini_bar.setValue(int(opt["percent"]))
                mini_bar.setTextVisible(False)
                preview_layout.addWidget(mini_bar)

            if len(options) > 2:
                more_lbl = QLabel(f"+ {len(options) - 2} lựa chọn khác", preview)
                more_lbl.setObjectName("BoardCardMeta")
                preview_layout.addWidget(more_lbl)

            layout.addWidget(preview)

        # Hàng đáy: Số người tham gia + thời gian + chỉ báo xem chi tiết
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(6)
        meta_parts = [f"{voters} người tham gia"]
        updated = _time_text(item.get("updatedAt"))
        if updated:
            meta_parts.append(updated)
        meta = QLabel(" · ".join(meta_parts), card)
        meta.setObjectName("BoardCardMeta")
        bottom_row.addWidget(meta, 1)

        chevron = QLabel("Chi tiết ›", card)
        chevron.setObjectName("BoardCardChevron")
        bottom_row.addWidget(chevron)
        layout.addLayout(bottom_row)

        card.clicked.connect(lambda value=item: self._open_detail(value))
        self.content_layout.addWidget(card)

    def _add_info_card(self, item: dict[str, Any]) -> None:
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        kind_key = str(item.get("kind") or "note")
        title_text = _title(item)

        card = BoardCardFrame(self.content_host)
        card.setAccessibleName(f"Xem chi tiết {title_text}")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        # Hàng trên: Loại thẻ + Thời gian cập nhật
        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        kind = QLabel(_KIND_BADGES.get(kind_key, "BOARD"), card)
        kind.setObjectName("BoardCardKind")
        kind.setProperty("kind", kind_key)
        top_row.addWidget(kind)

        top_row.addStretch(1)

        updated = _time_text(item.get("updatedAt"))
        if updated:
            time_label = QLabel(updated, card)
            time_label.setObjectName("BoardCardMeta")
            top_row.addWidget(time_label)
        layout.addLayout(top_row)

        # Tiêu đề chính
        title = QLabel(title_text, card)
        title.setObjectName("BoardCardTitle")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title.setToolTip(title_text)
        layout.addWidget(title)

        # Nhãn lịch hẹn riêng cho Reminder
        if kind_key == "reminder":
            when_str, status_str, state_key = _reminder_schedule(payload.get("startTime"))
            if when_str:
                sched_row = QHBoxLayout()
                sched_row.setSpacing(6)
                when_label = QLabel(f"⏰ {when_str}", card)
                when_label.setObjectName("BoardStatus")
                when_label.setProperty("state", state_key)
                sched_row.addWidget(when_label)
                if status_str:
                    st_lbl = QLabel(status_str, card)
                    st_lbl.setObjectName("BoardCardMeta")
                    sched_row.addWidget(st_lbl)
                sched_row.addStretch(1)
                layout.addLayout(sched_row)

        # Mô tả phụ (nếu khác tiêu đề)
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        extra = _human_text(params.get("extra") or payload.get("description"))
        if extra and extra != title_text:
            extra_label = QLabel(extra, card)
            extra_label.setObjectName("BoardCardExcerpt")
            extra_label.setTextFormat(Qt.TextFormat.PlainText)
            extra_label.setWordWrap(True)
            layout.addWidget(extra_label)

        # Chip liên kết nếu nội dung chứa URL
        url = _extract_url(payload)
        if url:
            try:
                parsed = urlsplit(url)
                domain_text = f"🔗 {parsed.netloc}{parsed.path}".rstrip("/")
            except ValueError:
                domain_text = f"🔗 {url}"
            link_chip = QLabel(_short_text(domain_text, 68), card)
            link_chip.setObjectName("BoardLinkChip")
            link_chip.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(link_chip, 0, Qt.AlignmentFlag.AlignLeft)

        # Hàng đáy: Gợi ý mở xem toàn văn
        bottom_row = QHBoxLayout()
        bottom_row.addStretch(1)
        chevron = QLabel("Xem đầy đủ ›", card)
        chevron.setObjectName("BoardCardChevron")
        bottom_row.addWidget(chevron)
        layout.addLayout(bottom_row)

        card.clicked.connect(lambda value=item: self._open_detail(value))
        self.content_layout.addWidget(card)