from __future__ import annotations

import html
import inspect
import json
import mimetypes
import re
import weakref
from collections import OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QRunnable, QThreadPool, QTimer, Signal, QUrl
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QImageReader,
    QKeySequence,
    QLinearGradient,
    QMovie,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from ..storage import Storage
from .animated_image import AnimatedImageLabel
from .board_panel import GroupBoardPanel
from .composer import ChatComposer
from .conversation_search_panel import ConversationSearchPanel
from .member_panel import GroupMemberPanel
from .icons import AvatarWidget, _color_for_seed, make_badge_label, paint_avatar, render_icon
from .style import get_palette


_SIGNATURE_CACHE: dict[Any, tuple[set[str], bool, int]] = {}


def _inspect_callable(func: Any) -> tuple[set[str], bool, int]:
    """Return (accepted_kw_names, accepts_var_kwargs, max_positional_args) with caching."""
    try:
        cached = _SIGNATURE_CACHE.get(func)
        if cached is not None:
            return cached
    except TypeError:
        cached = None
    try:
        sig = inspect.signature(func)
        params = list(sig.parameters.values())
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        accepts_var_pos = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        kw_names = {
            p.name
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }
        max_pos = 999 if accepts_var_pos else sum(
            1
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
        result = (kw_names, accepts_var_kw, max_pos)
    except (TypeError, ValueError):
        result = (set(), True, 999)
    try:
        _SIGNATURE_CACHE[func] = result
    except TypeError:
        pass
    return result


def _invoke_compatible(func: Any, *args: Any, default: Any = None, **kwargs: Any) -> Any:
    """Safely call `func` filtering unknown keyword arguments and excess positional args."""
    if not callable(func):
        return default
    kw_names, accepts_var_kw, max_pos = _inspect_callable(func)
    call_args = args[:max_pos]
    if accepts_var_kw:
        call_kwargs = kwargs
    else:
        call_kwargs = {k: v for k, v in kwargs.items() if k in kw_names}
    return func(*call_args, **call_kwargs)


def _call_method(obj: Any, names: str | tuple[str, ...], *args: Any, default: Any = None, **kwargs: Any) -> Any:
    """Resolve the first existing callable attribute in `names` on `obj` and invoke it safely."""
    if obj is None:
        return default
    candidates = (names,) if isinstance(names, str) else names
    for name in candidates:
        fn = getattr(obj, name, None)
        if callable(fn):
            return _invoke_compatible(fn, *args, default=default, **kwargs)
    return default


def _connect_signal(obj: Any, signal_name: str, slot: Any) -> bool:
    if obj is None:
        return False
    sig = getattr(obj, signal_name, None)
    if sig is not None and hasattr(sig, "connect"):
        sig.connect(slot)
        return True
    return False


STATE_LABELS = {
    "pending": "Chờ tải",
    "downloading": "Đang tải",
    "downloaded": "Đã lưu",
    "retry_wait": "Chờ thử lại",
    "failed": "Lỗi tải",
    "expired": "Hết hạn",
    "skipped_too_large": "Vượt giới hạn",
    "missing": "Thiếu tệp",
}

STATE_BADGES = {
    "downloaded": "BadgeSuccess",
    "pending": "BadgeNeutral",
    "downloading": "BadgeAccent",
    "retry_wait": "BadgeWarning",
    "failed": "BadgeDanger",
    "expired": "BadgeDanger",
    "skipped_too_large": "BadgeWarning",
    "missing": "BadgeDanger",
}

ERROR_HINTS = {
    "too_large": "Kích thước tệp vượt quá giới hạn tự động tải trong Cài đặt.",
    "expired": "Liên kết tải từ máy chủ Zalo đã hết hạn.",
    "not_found": "Tệp không còn tồn tại trên máy chủ Zalo.",
    "network_error": "Lỗi kết nối mạng khi tải tệp.",
    "rate_limited": "Máy chủ Zalo giới hạn tốc độ tải.",
    "unsafe_url": "URL tệp không thuộc tên miền Zalo hợp lệ.",
    "unsafe_content": "Nội dung tệp không khớp định dạng an toàn.",
    "missing": "Không tìm thấy tệp cục bộ trên ổ đĩa.",
    "timeout": "Quá thời gian tải tệp.",
}

_STICKER_PHOTO_MIMES = frozenset({"image/png", "image/webp", "image/gif"})
_MAX_STICKER_PHOTO_SIDE = 512


def _media_pixel_size(media: dict[str, Any]) -> tuple[int, int] | None:
    metadata = media.get("metadata")
    if not isinstance(metadata, dict):
        return None
    params = metadata.get("params")
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            params = None
    for source in (params, metadata):
        if not isinstance(source, dict):
            continue
        try:
            width = int(source.get("width"))
            height = int(source.get("height"))
        except (TypeError, ValueError):
            continue
        if width > 0 and height > 0:
            return width, height
    return None


def _is_sticker_photo(media: dict[str, Any]) -> bool:
    """Zalo gửi khá nhiều sticker dưới dạng chat.photo (PNG/WebP trong suốt cỡ nhỏ)."""
    if str(media.get("kind") or "") != "image":
        return False
    mime = str(media.get("detected_mime") or media.get("declared_mime") or "").split(";")[0].strip().lower()
    if mime not in _STICKER_PHOTO_MIMES:
        return False
    size = _media_pixel_size(media)
    if size is None:
        return False
    width, height = size
    if max(width, height) > _MAX_STICKER_PHOTO_SIDE:
        return False
    return min(width, height) * 2 >= max(width, height)


KIND_LABELS = {
    "image": "Ảnh",
    "sticker": "Sticker",
    "file": "Tệp",
    "video": "Video",
    "audio": "Âm thanh",
}

INITIAL_PAGE_SIZE = 30
SYNC_RENDER_BATCH = 22
ASYNC_CHUNK = 20
THREAD_DATA_CACHE_SIZE = 24
PAGE_STASH_SIZE = 6
INFINITE_SCROLL_THRESHOLD = 100
UNREAD_BUTTON_DISTANCE = 260
EMPTY_HINT = (
    "Khi kết nối Zalo ở trạng thái trực tuyến, tin nhắn đến, tệp phương tiện và các tin bị thu hồi sẽ hiển thị tại đây."
)

_MIME_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/x-rar-compressed": ".rar",
    "application/vnd.rar": ".rar",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}
_KIND_EXTENSIONS = {
    "image": ".jpg",
    "sticker": ".webp",
    "video": ".mp4",
    "audio": ".mp3",
    "file": ".bin",
}
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{index}" for index in range(1, 10)), *(f"LPT{index}" for index in range(1, 10))}

_EXTENSION_BADGES = {
    "PDF": "ExtBadgePdf",
    "DOC": "ExtBadgeDoc",
    "DOCX": "ExtBadgeDoc",
    "XLS": "ExtBadgeSheet",
    "XLSX": "ExtBadgeSheet",
    "CSV": "ExtBadgeSheet",
    "ZIP": "ExtBadgeArchive",
    "RAR": "ExtBadgeArchive",
    "7Z": "ExtBadgeArchive",
    "MP4": "ExtBadgeVideo",
    "MOV": "ExtBadgeVideo",
    "AVI": "ExtBadgeVideo",
    "MKV": "ExtBadgeVideo",
}


def _storage_list_messages(
    storage: Any,
    account_id: str,
    thread_id: str,
    *,
    limit: int = INITIAL_PAGE_SIZE + 1,
    before: tuple[int, int, str] | None = None,
    recalled_only: bool = False,
    search_query: str = "",
) -> list[dict[str, Any]]:
    fn = getattr(storage, "list_messages", None)
    if not callable(fn):
        return []
    kw_names, accepts_var_kw, _ = _inspect_callable(fn)
    kwargs: dict[str, Any] = {}
    has_limit = accepts_var_kw or "limit" in kw_names
    has_before = accepts_var_kw or "before" in kw_names
    has_recalled = accepts_var_kw or "recalled_only" in kw_names
    has_search = accepts_var_kw or "search_query" in kw_names

    if has_limit:
        kwargs["limit"] = limit if (has_before and has_recalled and has_search) else max(limit * 4, 200)
    if has_before and before is not None:
        kwargs["before"] = before
    if has_recalled:
        kwargs["recalled_only"] = recalled_only
    if has_search:
        kwargs["search_query"] = search_query

    try:
        rows = list(fn(account_id, thread_id, **kwargs))
    except TypeError:
        rows = list(fn(account_id, thread_id))
        has_before = False
        has_recalled = False
        has_search = False

    if before is not None and not has_before:
        rows = [
            m for m in rows
            if (int(m.get("server_ts_ms") or 0), int(m.get("id") or 0), str(m.get("message_id") or "")) < before
        ]
    if recalled_only and not has_recalled:
        rows = [m for m in rows if bool(m.get("is_recalled"))]
    if search_query and not has_search:
        q = search_query.strip().lower()
        if q:
            rows = [
                m for m in rows
                if q in str(m.get("text") or "").lower() or q in str(m.get("sender_name") or "").lower()
            ]
    if limit > 0 and len(rows) > limit:
        rows = rows[-limit:]
    return rows


def _storage_list_media_for_messages(
    storage: Any,
    account_id: str,
    message_ids: list[str],
) -> dict[str, list[dict[str, Any]]]:
    if not message_ids:
        return {}
    batch_fn = getattr(storage, "list_media_for_messages", None)
    if callable(batch_fn):
        try:
            return dict(batch_fn(account_id, message_ids) or {})
        except TypeError:
            pass
    single_fn = getattr(storage, "list_media_for_message", None)
    if callable(single_fn):
        result: dict[str, list[dict[str, Any]]] = {}
        for mid in message_ids:
            items = _storage_list_media_for_message(storage, account_id, mid)
            if items:
                result[mid] = items
        return result
    return {}


def _storage_list_media_for_message(
    storage: Any,
    account_id: str,
    message_id: str,
) -> list[dict[str, Any]]:
    single_fn = getattr(storage, "list_media_for_message", None)
    if callable(single_fn):
        _, _, max_pos = _inspect_callable(single_fn)
        if max_pos >= 2:
            return list(single_fn(account_id, message_id) or [])
        return list(single_fn(message_id) or [])
    batch_fn = getattr(storage, "list_media_for_messages", None)
    if callable(batch_fn):
        mapping = batch_fn(account_id, [message_id]) or {}
        return list(mapping.get(message_id) or [])
    return []


def _storage_get_message(
    storage: Any,
    account_id: str,
    thread_id: str,
    message_id: str,
) -> dict[str, Any] | None:
    fn = getattr(storage, "get_message", None)
    if not callable(fn):
        return None
    _, _, max_pos = _inspect_callable(fn)
    if max_pos >= 3:
        return fn(account_id, thread_id, message_id)
    if max_pos == 2:
        return fn(account_id, message_id)
    return fn(message_id)


def _storage_get_media(storage: Any, account_id: str, media_id: str) -> dict[str, Any] | None:
    for name in ("get_media_by_id", "get_media"):
        fn = getattr(storage, name, None)
        if callable(fn):
            _, _, max_pos = _inspect_callable(fn)
            if max_pos >= 2:
                return fn(account_id, media_id)
            return fn(media_id)
    return None


def _storage_message_context(
    storage: Any,
    account_id: str,
    thread_id: str,
    message_id: str,
    *,
    limit: int = 80,
) -> dict[str, Any]:
    fn = getattr(storage, "message_context", None)
    if callable(fn):
        return dict(_invoke_compatible(fn, account_id, thread_id, message_id, default={}, limit=limit) or {})
    rows = _storage_list_messages(storage, account_id, thread_id, limit=max(limit * 3, 240))
    idx = next((i for i, m in enumerate(rows) if str(m.get("message_id") or "") == message_id), None)
    if idx is None:
        return {"messages": [], "media_map": {}, "has_older": False}
    half = max(10, limit // 2)
    start = max(0, idx - half)
    end = min(len(rows), idx + half + 1)
    sliced = rows[start:end]
    media_map = _storage_list_media_for_messages(
        storage,
        account_id,
        [str(m["message_id"]) for m in sliced],
    )
    return {"messages": sliced, "media_map": media_map, "has_older": start > 0}


def _build_chat_view_stylesheet(theme: str) -> str:
    """Build a scoped, high-craft QSS stylesheet tailored to Light/Dark palettes."""
    is_dark = theme == "dark"
    p = get_palette(theme)

    bg_canvas = p.get("bg_canvas", "#0B1120" if is_dark else "#F3F6FB")
    bg_surface = p.get("bg_surface", "#131C2E" if is_dark else "#FFFFFF")
    bg_subtle = p.get("bg_subtle", "#1B263B" if is_dark else "#F1F5F9")
    border = p.get("border", "#24324A" if is_dark else "#E2E8F0")
    text_primary = p.get("text_primary", "#F1F5F9" if is_dark else "#0F172A")
    text_secondary = p.get("text_secondary", "#CBD5E1" if is_dark else "#475569")
    text_muted = p.get("text_muted", "#64748B" if is_dark else "#94A3B8")
    accent = p.get("accent", "#38BDF8" if is_dark else "#0068FF")
    accent_soft = p.get("accent_soft", "rgba(56, 189, 248, 0.16)" if is_dark else "rgba(0, 104, 255, 0.10)")
    accent_text = p.get("accent_text", "#7DD3FC" if is_dark else "#0056D6")
    success_soft = p.get("success_soft", "rgba(34, 197, 94, 0.16)" if is_dark else "#DCFCE7")
    success_text = p.get("success_text", "#4ADE80" if is_dark else "#15803D")
    warning = p.get("warning", "#FBBF24" if is_dark else "#D97706")
    warning_soft = p.get("warning_soft", "rgba(245, 158, 11, 0.16)" if is_dark else "#FEF3C7")
    warning_text = p.get("warning_text", "#FCD34D" if is_dark else "#B45309")
    unread_dot = p.get("unread_dot", "#38BDF8" if is_dark else "#0068FF")
    unread_text = p.get("unread_text", "#7DD3FC" if is_dark else "#0056D6")

    bubble_in_bg = "#182236" if is_dark else "#FFFFFF"
    bubble_in_border = "#283652" if is_dark else "#E2E8F0"
    bubble_self_bg = "#143056" if is_dark else "#E6F1FF"
    bubble_self_border = "#1E4B85" if is_dark else "#C2DCFF"
    bubble_unread_bg = "#182A46" if is_dark else "#F4F9FF"
    bubble_unread_border = "#2563EB" if is_dark else "#93C5FD"
    bubble_recalled_bg = "#271F16" if is_dark else "#FFFBEB"
    bubble_recalled_border = "#78350F" if is_dark else "#FCD34D"
    quote_bg = "rgba(15, 23, 42, 0.48)" if is_dark else "rgba(15, 23, 42, 0.045)"
    media_card_bg = "rgba(15, 23, 42, 0.42)" if is_dark else "#F8FAFC"
    scroll_thumb = "rgba(148, 163, 184, 0.28)" if is_dark else "rgba(100, 116, 139, 0.26)"
    scroll_thumb_hover = "rgba(148, 163, 184, 0.48)" if is_dark else "rgba(100, 116, 139, 0.46)"

    return f"""
    QWidget#ChatViewRoot {{
        background-color: {bg_canvas};
        color: {text_primary};
    }}
    QSplitter::handle:horizontal {{
        background-color: {border};
        width: 1px;
    }}
    QFrame#ThreadSidebar {{
        background-color: {bg_surface};
        border-right: 1px solid {border};
    }}
    QWidget#PageContainer, QWidget#ScrollHost {{
        background-color: {bg_canvas};
    }}
    QFrame#ChatHeader {{
        background-color: {bg_surface};
        border-bottom: 1px solid {border};
    }}
    QLineEdit#ThreadSearchInput {{
        background-color: {bg_subtle};
        border: 1px solid transparent;
        border-radius: 17px;
        padding: 6px 12px;
        color: {text_primary};
        font-size: 12.5px;
        selection-background-color: {accent};
        selection-color: #FFFFFF;
    }}
    QLineEdit#ThreadSearchInput:focus {{
        background-color: {bg_surface};
        border: 1px solid {accent};
    }}
    QScrollArea#FilterStripScroll, QWidget#FilterStripHost {{
        background: transparent;
        border: none;
    }}
    QPushButton#FilterPill {{
        background-color: {bg_subtle};
        color: {text_secondary};
        border: 1px solid transparent;
        border-radius: 12px;
        padding: 2px 11px;
        font-size: 11.5px;
        font-weight: 600;
    }}
    QPushButton#FilterPill:hover {{
        background-color: {accent_soft};
        color: {accent_text};
    }}
    QPushButton#FilterPill:checked {{
        background-color: {accent};
        color: #FFFFFF;
    }}
    QComboBox#ConversationStateFilter {{
        background-color: {bg_subtle};
        color: {text_secondary};
        border: 1px solid {border};
        border-radius: 12px;
        padding: 2px 10px;
        font-size: 11.5px;
        font-weight: 600;
        min-height: 22px;
    }}
    QComboBox#ConversationStateFilter:hover {{
        border-color: {accent};
        color: {text_primary};
    }}
    QListWidget#ConversationList {{
        background: transparent;
        border: none;
        outline: none;
    }}
    QListWidget#ConversationList::item {{
        border: none;
        background: transparent;
    }}
    QPushButton#SmallAction {{
        background-color: {bg_subtle};
        color: {text_secondary};
        border: 1px solid {border};
        border-radius: 14px;
        padding: 4px 11px;
        font-size: 11.5px;
        font-weight: 600;
    }}
    QPushButton#SmallAction:hover:enabled {{
        background-color: {accent_soft};
        border-color: {accent};
        color: {accent_text};
    }}
    QPushButton#SmallAction:checked {{
        background-color: {accent_soft};
        border-color: {accent};
        color: {accent_text};
    }}
    QPushButton#SmallAction:disabled {{
        opacity: 0.48;
    }}
    QPushButton#RecallPill {{
        background-color: {bg_subtle};
        color: {text_secondary};
        border: 1px solid {border};
        border-radius: 14px;
        padding: 4px 11px;
        font-size: 11.5px;
        font-weight: 600;
    }}
    QPushButton#RecallPill:hover {{
        background-color: {warning_soft};
        border-color: {warning};
        color: {warning_text};
    }}
    QPushButton#RecallPill:checked {{
        background-color: {warning_soft};
        border-color: {warning};
        color: {warning_text};
    }}
    QPushButton#AiTogglePill {{
        background-color: {bg_subtle};
        color: {text_secondary};
        border: 1px solid {border};
        border-radius: 14px;
        padding: 4px 11px;
        font-size: 11.5px;
        font-weight: 600;
    }}
    QPushButton#AiTogglePill:hover:enabled {{
        background-color: {success_soft};
        border-color: {success_text};
        color: {success_text};
    }}
    QPushButton#AiTogglePill:checked {{
        background-color: {success_soft};
        border-color: {success_text};
        color: {success_text};
    }}
    QPushButton#HeaderIconButton {{
        background-color: {bg_subtle};
        border: 1px solid {border};
        border-radius: 16px;
        min-width: 32px;
        max-width: 32px;
        min-height: 32px;
        max-height: 32px;
        padding: 0px;
    }}
    QPushButton#HeaderIconButton:hover:enabled {{
        background-color: {accent_soft};
        border-color: {accent};
    }}
    QPushButton#HeaderIconButton:checked {{
        background-color: {accent_soft};
        border-color: {accent};
    }}

    /* Message Bubbles */
    QFrame#MessageCard {{
        background-color: {bubble_in_bg};
        border: 1px solid {bubble_in_border};
        border-radius: 16px;
    }}
    QFrame#MessageCardSelf {{
        background-color: {bubble_self_bg};
        border: 1px solid {bubble_self_border};
        border-radius: 16px;
    }}
    QFrame#MessageCardUnread {{
        background-color: {bubble_unread_bg};
        border: 1.5px solid {bubble_unread_border};
        border-radius: 16px;
    }}
    QFrame#MessageCardRecalled {{
        background-color: {bubble_recalled_bg};
        border: 1px solid {bubble_recalled_border};
        border-radius: 16px;
    }}
    QFrame#MessageCard[searchHighlight="true"],
    QFrame#MessageCardSelf[searchHighlight="true"],
    QFrame#MessageCardUnread[searchHighlight="true"],
    QFrame#MessageCardRecalled[searchHighlight="true"] {{
        border: 2px solid {accent};
        background-color: {accent_soft};
    }}

    QLabel#MsgSender {{
        font-size: 12px;
        font-weight: 700;
    }}
    QLabel#MsgText {{
        color: {text_primary};
        font-size: 13.5px;
        line-height: 1.42;
    }}
    QLabel#MsgTime {{
        color: {text_muted};
        font-size: 10.5px;
    }}
    QLabel#MsgReadState, QLabel#MsgDeliveryState {{
        color: {text_muted};
        font-size: 10.5px;
        font-weight: 500;
    }}
    QLabel#MsgDeliveryState[status="failed"] {{
        color: #EF4444;
        font-weight: 700;
    }}
    QLabel#MsgDeliveryState[status="read"] {{
        color: {accent_text};
    }}
    QLabel#MsgAiTag {{
        background-color: {success_soft};
        color: {success_text};
        border-radius: 6px;
        padding: 1px 6px;
        font-size: 10px;
        font-weight: 700;
    }}
    QLabel#UnreadDotLabel {{
        background-color: {unread_dot};
        border-radius: 3.5px;
        min-width: 7px;
        max-width: 7px;
        min-height: 7px;
        max-height: 7px;
    }}
    QLabel#UnreadMsgTag {{
        color: {unread_text};
        font-size: 10.5px;
        font-weight: 700;
    }}
    QLabel#ReactionPill {{
        background-color: {bg_subtle};
        border: 1px solid {border};
        border-radius: 10px;
        padding: 1px 7px;
        color: {text_primary};
        font-size: 11px;
        font-weight: 600;
    }}

    /* Quote & Recall Banners */
    QFrame#QuoteBox {{
        background-color: {quote_bg};
        border-left: 3px solid {accent};
        border-top-right-radius: 10px;
        border-bottom-right-radius: 10px;
        border-top-left-radius: 4px;
        border-bottom-left-radius: 4px;
    }}
    QLabel#QuoteSender {{
        color: {accent_text};
        font-size: 11.5px;
        font-weight: 700;
    }}
    QFrame#RecallBanner {{
        background-color: {warning_soft};
        border-left: 3px solid {warning};
        border-radius: 8px;
    }}
    QLabel#MsgRecallText {{
        color: {warning_text};
        font-size: 11.5px;
        font-weight: 600;
    }}

    /* Floating Row Quick Actions */
    QFrame#RowQuickActions {{
        background-color: {bg_surface};
        border: 1px solid {border};
        border-radius: 14px;
    }}
    QPushButton#RowQuickBtn {{
        background: transparent;
        border: none;
        border-radius: 10px;
        padding: 3px 7px;
        color: {text_secondary};
        font-size: 11px;
        font-weight: 600;
    }}
    QPushButton#RowQuickBtn:hover {{
        background-color: {accent_soft};
        color: {accent_text};
    }}

    /* Media Tiles & Cards */
    QFrame#MediaCard {{
        background-color: {media_card_bg};
        border: 1px solid {border};
        border-radius: 12px;
    }}
    QLabel#MediaTitle {{
        color: {text_primary};
        font-size: 12.5px;
        font-weight: 600;
    }}
    QFrame#MediaImageTile {{
        background-color: {bg_subtle};
        border: 1px solid {border};
        border-radius: 12px;
    }}
    QFrame#MediaStickerTile {{
        background: transparent;
        border: none;
        border-radius: 10px;
    }}
    QLabel#MediaTileImage, QLabel#MediaThumbPlaceholder {{
        color: {text_muted};
        font-size: 11.5px;
        font-weight: 500;
    }}
    QLabel#MediaZoomBadge {{
        background-color: rgba(15, 23, 42, 0.72);
        color: #FFFFFF;
        border: 1px solid rgba(255, 255, 255, 0.16);
        border-radius: 9px;
        padding: 2px 8px;
        font-size: 10.5px;
        font-weight: 600;
    }}
    QPushButton#MediaTileDownload {{
        background-color: rgba(0, 104, 255, 0.92);
        color: #FFFFFF;
        border: 1px solid rgba(255, 255, 255, 0.25);
        border-radius: 10px;
        padding: 3px 10px;
        font-size: 11px;
        font-weight: 700;
    }}
    QPushButton#MediaTileDownload:hover {{
        background-color: #0056D6;
    }}
    QPushButton#MediaTileRetry {{
        background-color: {warning_soft};
        color: {warning_text};
        border: 1px solid {warning};
        border-radius: 10px;
        padding: 3px 10px;
        font-size: 11px;
        font-weight: 700;
    }}
    QFrame#MediaVideoPlayer {{
        background-color: {media_card_bg};
        border: 1px solid {border};
        border-radius: 12px;
        padding: 6px;
    }}
    QLabel#MediaVideoPlaceholder {{
        background-color: rgba(15, 23, 42, 0.65);
        color: #E2E8F0;
        font-size: 12px;
        font-weight: 600;
        padding: 8px;
    }}
    QLabel#MediaVideoTime {{
        color: {text_muted};
        font-size: 11px;
        font-weight: 600;
    }}
    QPushButton#MediaVideoPlay {{
        background-color: {accent};
        color: #FFFFFF;
        border: none;
        border-radius: 11px;
        padding: 4px 12px;
        font-size: 11.5px;
        font-weight: 700;
    }}
    QPushButton#MediaVideoPlay:hover:enabled {{
        background-color: {accent_text};
    }}

    /* File Extension Badges */
    QLabel#ExtBadgeDefault, QLabel#ExtBadgePdf, QLabel#ExtBadgeDoc,
    QLabel#ExtBadgeSheet, QLabel#ExtBadgeArchive, QLabel#ExtBadgeVideo {{
        border-radius: 8px;
        font-size: 10.5px;
        font-weight: 800;
    }}
    QLabel#ExtBadgeDefault {{ background-color: {bg_subtle}; color: {text_secondary}; border: 1px solid {border}; }}
    QLabel#ExtBadgePdf {{ background-color: rgba(239, 68, 68, 0.14); color: #EF4444; }}
    QLabel#ExtBadgeDoc {{ background-color: rgba(59, 130, 246, 0.14); color: #3B82F6; }}
    QLabel#ExtBadgeSheet {{ background-color: rgba(16, 185, 129, 0.14); color: #10B981; }}
    QLabel#ExtBadgeArchive {{ background-color: rgba(245, 158, 11, 0.14); color: #F59E0B; }}
    QLabel#ExtBadgeVideo {{ background-color: rgba(139, 92, 246, 0.14); color: #8B5CF6; }}

    /* Status Badges */
    QLabel#BadgeNeutral, QLabel#BadgeSuccess, QLabel#BadgeWarning, QLabel#BadgeDanger, QLabel#BadgeAccent {{
        border-radius: 9px;
        padding: 2px 8px;
        font-size: 10.5px;
        font-weight: 700;
    }}
    QLabel#BadgeNeutral {{ background-color: {bg_subtle}; color: {text_secondary}; }}
    QLabel#BadgeSuccess {{ background-color: {success_soft}; color: {success_text}; }}
    QLabel#BadgeWarning {{ background-color: {warning_soft}; color: {warning_text}; }}
    QLabel#BadgeDanger {{ background-color: rgba(239, 68, 68, 0.15); color: #EF4444; }}
    QLabel#BadgeAccent {{ background-color: {accent_soft}; color: {accent_text}; }}

    /* Floating Pills & Banners */
    QPushButton#FloatingPill {{
        background-color: {accent};
        color: #FFFFFF;
        border: 1px solid rgba(255, 255, 255, 0.22);
        border-radius: 17px;
        padding: 7px 15px;
        font-size: 12px;
        font-weight: 700;
    }}
    QPushButton#FloatingPill:hover {{
        background-color: {accent_text};
    }}
    QLabel#LoadingIndicator {{
        background-color: {bg_surface};
        color: {text_secondary};
        border: 1px solid {border};
        border-radius: 14px;
        padding: 6px 14px;
        font-size: 11.5px;
        font-weight: 600;
    }}
    QFrame#AiTypingBanner {{
        background-color: {accent_soft};
        border-top: 1px solid {border};
    }}
    QLabel#AiTypingText {{
        color: {accent_text};
        font-size: 12px;
        font-weight: 600;
    }}
    QFrame#EmptyIconHalo {{
        background-color: {accent_soft};
        border: 1px solid {border};
        border-radius: 42px;
    }}

    /* Sleek Custom Scrollbars */
    QScrollBar:vertical {{
        background: transparent;
        width: 7px;
        margin: 4px 1px 4px 1px;
    }}
    QScrollBar::handle:vertical {{
        background: {scroll_thumb};
        border-radius: 3.5px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {scroll_thumb_hover};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: transparent;
        height: 0px;
    }}
    """


def sanitize_filename(value: Any, fallback: str = "download") -> str:
    """Return a portable basename safe for a Windows Save As dialog."""
    raw = str(value or "").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(
        "_" if ord(char) < 32 or char in '<>:"/\\|?*' else char
        for char in raw
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(". ")
    if not cleaned or cleaned in {".", ".."}:
        if not fallback:
            return ""
        cleaned = str(fallback)
    suffix = Path(cleaned).suffix
    stem = cleaned[: -len(suffix)] if suffix else cleaned
    if stem.upper() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    cleaned = f"{stem}{suffix}"
    # Leave room for a numbered suffix when a destination file already exists.
    return cleaned[:180] or str(fallback or "download")


def infer_media_filename(media: dict[str, Any]) -> str:
    """Infer an export name without changing the archived original bytes."""
    original = sanitize_filename(media.get("original_name") or media.get("originalName"), fallback="")
    if original and Path(original).suffix:
        return original

    detected = str(media.get("detected_mime") or media.get("mime") or "").split(";", 1)[0].strip().lower()
    declared = str(media.get("declared_mime") or "").split(";", 1)[0].strip().lower()
    extension = _MIME_EXTENSIONS.get(detected) or _MIME_EXTENSIONS.get(declared)
    if not extension:
        extension = mimetypes.guess_extension(detected or declared) or ""
    if not extension:
        extension = _KIND_EXTENSIONS.get(str(media.get("kind") or ""), "")

    stem = Path(original).stem if original else ""
    if not stem:
        media_id = sanitize_filename(media.get("media_id") or media.get("id"), fallback="")
        stem = f"media-{media_id}" if media_id else KIND_LABELS.get(str(media.get("kind") or ""), "media")
    return sanitize_filename(f"{stem}{extension}", fallback=f"download{extension}")


ZALO_REACTION_OPTIONS: tuple[tuple[str, str], ...] = (
    ("❤️ Tim", "/-heart"),
    ("👍 Thích", "/-strong"),
    ("😂 Cười", ":>"),
    ("🤣 Cười nghiêng ngả", ":))"),
    ("😮 Ngạc nhiên", ":o"),
    ("😭 Khóc", ":-(("),
    ("😡 Tức giận", ":-h"),
    ("😘 Hôn", ":-*"),
    ("🌹 Hoa hồng", "/-rose"),
    ("👏 Vỗ tay", ":handclap"),
)


def _message_is_self(message: dict[str, Any]) -> bool:
    value = message.get("is_self")
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "self"}:
            return True
        value = False
    if value is not None and bool(value):
        return True
    return str(message.get("direction") or "").strip().lower() in {"out", "outgoing", "sent", "self"}


def _message_is_unread(message: dict[str, Any]) -> bool:
    return not _message_is_self(message) and not bool(message.get("is_read", 1))


def _format_size(value: int | None) -> str:
    if not value:
        return ""
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def _to_dt(ms: int | None) -> datetime | None:
    if not ms or ms <= 0:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000.0)
    except (OSError, OverflowError, ValueError):
        return None


def _format_time_short(ms: int | None) -> str:
    dt = _to_dt(ms)
    return dt.strftime("%H:%M") if dt else ""


def _format_time_full(ms: int | None) -> str:
    dt = _to_dt(ms)
    return dt.strftime("%d/%m/%Y %H:%M:%S") if dt else ""


def _format_conv_time(ms: int | None) -> str:
    dt = _to_dt(ms)
    if not dt:
        return ""
    now = datetime.now()
    diff_sec = int((now - dt).total_seconds())
    if 0 <= diff_sec < 60:
        return "Vừa xong"
    if 60 <= diff_sec < 3600:
        return f"{diff_sec // 60} phút"
    today = date.today()
    d = dt.date()
    if d == today:
        if 3600 <= diff_sec < 86400:
            return f"{diff_sec // 3600} giờ"
        return dt.strftime("%H:%M")
    if d == today - timedelta(days=1):
        return "Hôm qua"
    if d.year == today.year:
        return dt.strftime("%d/%m")
    return dt.strftime("%d/%m/%Y")


def _date_group_key(ms: int | None) -> tuple[str, str]:
    dt = _to_dt(ms)
    if not dt:
        return ("unknown", "Không rõ ngày")
    d = dt.date()
    today = date.today()
    if d == today:
        return (d.isoformat(), "Hôm nay")
    if d == today - timedelta(days=1):
        return (d.isoformat(), "Hôm qua")
    weekdays = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"]
    return (d.isoformat(), f"{weekdays[d.weekday()]}, {d.strftime('%d/%m/%Y')}")


def _load_pixmap_safe(path: Path) -> QPixmap:
    if not path.is_file():
        return QPixmap()
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and size.width() * size.height() > 50_000_000:
        return QPixmap()
    pixmap = QPixmap.fromImageReader(reader)
    if not pixmap.isNull():
        return pixmap
    try:
        with Image.open(path) as img:
            w, h = img.size
            if w * h > 50_000_000:
                return QPixmap()
            img = ImageOps.exif_transpose(img)
            if img.mode != "RGBA":
                img = img.convert("RGBA")
            data = img.tobytes("raw", "RGBA")
            qimg = QImage(data, img.width, img.height, img.width * 4, QImage.Format_RGBA8888).copy()
            return QPixmap.fromImage(qimg)
    except Exception:
        return QPixmap()


def _is_animation_candidate(path: Path, mime: str, original_name: str = "") -> bool:
    normalized = mime.split(";", 1)[0].strip().lower()
    if normalized in {"image/gif", "image/webp"}:
        return True
    if path.suffix.lower() in {".gif", ".webp"} or Path(original_name).suffix.lower() in {".gif", ".webp"}:
        return True
    try:
        with path.open("rb") as handle:
            header = handle.read(12)
    except OSError:
        return False
    return header.startswith((b"GIF87a", b"GIF89a")) or (
        len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    )


def _scaled_thumbnail_size(width: int, height: int, max_w: int, max_h: int) -> QSize:
    if width <= 0 or height <= 0 or max_w <= 0 or max_h <= 0:
        return QSize()
    scale = min(1.0, max_w / width, max_h / height)
    return QSize(max(1, round(width * scale)), max(1, round(height * scale)))


def _rounded_pixmap(pixmap: QPixmap, radius: int) -> QPixmap:
    """Return a cached-size copy with transparent, antialiased corners."""
    radius = max(0, int(radius))
    if pixmap.isNull() or radius <= 0:
        return pixmap
    rounded = QPixmap(pixmap.size())
    rounded.fill(Qt.transparent)
    painter = QPainter(rounded)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setBrush(QBrush(pixmap))
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(QRectF(rounded.rect()), radius, radius)
    painter.end()
    return rounded


def _load_qimage_safe(path: Path, max_w: int, max_h: int) -> QImage:
    """Decode a thumbnail off the GUI thread, retaining EXIF orientation and Pillow fallback."""
    try:
        if not path.is_file():
            return QImage()
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        source_size = reader.size()
        if source_size.isValid() and source_size.width() * source_size.height() > 50_000_000:
            return QImage()
        target_size = _scaled_thumbnail_size(source_size.width(), source_size.height(), max_w, max_h)
        if target_size.isValid():
            reader.setScaledSize(target_size)
        image = reader.read()
        if not image.isNull():
            if target_size.isValid() and image.size() != target_size:
                image = image.scaled(target_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            return image
    except Exception:
        pass

    try:
        with Image.open(path) as img:
            width, height = img.size
            if width * height > 50_000_000:
                return QImage()
            img = ImageOps.exif_transpose(img)
            target_size = _scaled_thumbnail_size(img.width, img.height, max_w, max_h)
            if target_size.isValid() and img.size != (target_size.width(), target_size.height()):
                img = img.resize((target_size.width(), target_size.height()), Image.Resampling.LANCZOS)
            if img.mode != "RGBA":
                img = img.convert("RGBA")
            data = img.tobytes("raw", "RGBA")
            return QImage(data, img.width, img.height, img.width * 4, QImage.Format_RGBA8888).copy()
    except Exception:
        return QImage()


class _ThumbnailResult(QObject):
    ready = Signal(str, int, int, int, QImage)


class _ThumbnailTask(QRunnable):
    def __init__(self, path_str: str, max_w: int, max_h: int, radius: int, emitter: _ThumbnailResult):
        super().__init__()
        self.path_str = path_str
        self.max_w = max_w
        self.max_h = max_h
        self.radius = radius
        self.emitter = emitter

    def run(self) -> None:
        image = _load_qimage_safe(Path(self.path_str), self.max_w, self.max_h)
        try:
            self.emitter.ready.emit(self.path_str, self.max_w, self.max_h, self.radius, image)
        except RuntimeError:
            pass


class _MessageLoadResult(QObject):
    ready = Signal(int, str, object)
    failed = Signal(int, str, str)


class _MessageLoadTask(QRunnable):
    """Fetch a keyset page and its media without touching Qt widgets."""

    def __init__(
        self,
        storage: Storage,
        account_id: str,
        thread_id: str,
        generation: int,
        mode: str,
        emitter: _MessageLoadResult,
        *,
        before: tuple[int, int, str] | None = None,
        recalled_only: bool = False,
        search_query: str = "",
        thread_version: Any = None,
    ):
        super().__init__()
        self.storage = storage
        self.account_id = account_id
        self.thread_id = thread_id
        self.generation = generation
        self.mode = mode
        self.emitter = emitter
        self.before = before
        self.recalled_only = recalled_only
        self.search_query = search_query
        self.thread_version = thread_version

    def run(self) -> None:
        try:
            raw_messages = _storage_list_messages(
                self.storage,
                self.account_id,
                self.thread_id,
                limit=INITIAL_PAGE_SIZE + 1,
                before=self.before,
                recalled_only=self.recalled_only,
                search_query=self.search_query,
            )
            messages = raw_messages[-INITIAL_PAGE_SIZE:]
            media_map = _storage_list_media_for_messages(
                self.storage,
                self.account_id,
                [str(message["message_id"]) for message in messages],
            )
            page = {
                "messages": messages,
                "media_map": media_map,
                "has_more": len(raw_messages) > INITIAL_PAGE_SIZE,
                "thread_id": self.thread_id,
                "mode": self.mode,
                "before": self.before,
                "thread_version": self.thread_version,
            }
            self.emitter.ready.emit(self.generation, self.mode, page)
        except Exception as error:
            try:
                self.emitter.failed.emit(self.generation, self.mode, str(error))
            except RuntimeError:
                pass


class _MessageContextResult(QObject):
    ready = Signal(int, str, str, object)
    failed = Signal(int, str)


class _MessageContextTask(QRunnable):
    def __init__(
        self,
        storage: Storage,
        account_id: str,
        thread_id: str,
        message_id: str,
        generation: int,
        emitter: _MessageContextResult,
        *,
        limit: int = 80,
    ):
        super().__init__()
        self.storage = storage
        self.account_id = account_id
        self.thread_id = thread_id
        self.message_id = message_id
        self.generation = generation
        self.emitter = emitter
        self.limit = limit

    def run(self) -> None:
        try:
            context = _storage_message_context(
                self.storage,
                self.account_id,
                self.thread_id,
                self.message_id,
                limit=self.limit,
            )
            try:
                self.emitter.ready.emit(self.generation, self.thread_id, self.message_id, context)
            except RuntimeError:
                pass
        except Exception as error:
            try:
                self.emitter.failed.emit(self.generation, str(error))
            except RuntimeError:
                pass


class _PixmapCache(QObject):
    def __init__(self, max_bytes: int = 64 * 1024 * 1024, max_items: int = 320):
        super().__init__()
        self.max_bytes = max(1, int(max_bytes))
        self.max_items = max(1, int(max_items))
        self._total_bytes = 0
        self._store: OrderedDict[tuple[str, int, int, int], tuple[QPixmap, int]] = OrderedDict()
        self._pending: dict[tuple[str, int, int, int], list[Any]] = {}
        self._failed: OrderedDict[tuple[str, int, int, int], None] = OrderedDict()
        self._emitter = _ThumbnailResult(self)
        self._emitter.ready.connect(self._on_ready)

    @staticmethod
    def _key(path: Path, max_w: int, max_h: int, radius: int = 0) -> tuple[str, int, int, int]:
        return (str(path), int(max_w), int(max_h), max(0, int(radius)))

    def peek_scaled(self, path: Path, max_w: int, max_h: int, radius: int = 0) -> QPixmap:
        key = self._key(path, max_w, max_h, radius)
        entry = self._store.get(key)
        if entry is not None:
            self._store.move_to_end(key)
            return entry[0]
        return QPixmap()

    def get_scaled(self, path: Path, max_w: int, max_h: int, radius: int = 0) -> QPixmap:
        """Compatibility alias: never decode synchronously."""
        return self.peek_scaled(path, max_w, max_h, radius)

    def request_scaled(self, path: Path, max_w: int, max_h: int, target_ref, radius: int = 0) -> None:
        key = self._key(path, max_w, max_h, radius)
        cached = self._store.get(key)
        if cached is not None:
            self._store.move_to_end(key)
            target_ref(cached[0])
            return
        if key in self._failed:
            self._failed.move_to_end(key)
            target_ref(QPixmap())
            return
        waiters = self._pending.get(key)
        if waiters is not None:
            waiters.append(target_ref)
            return
        self._pending[key] = [target_ref]
        QThreadPool.globalInstance().start(
            _ThumbnailTask(str(path), int(max_w), int(max_h), max(0, int(radius)), self._emitter)
        )

    def _put(self, key: tuple[str, int, int, int], pixmap: QPixmap) -> None:
        old = self._store.pop(key, None)
        if old is not None:
            self._total_bytes -= old[1]
        nbytes = max(1, pixmap.width() * pixmap.height() * 4)
        if nbytes > self.max_bytes:
            return
        self._store[key] = (pixmap, nbytes)
        self._total_bytes += nbytes
        while len(self._store) > self.max_items or self._total_bytes > self.max_bytes:
            _key, (_pixmap, removed_bytes) = self._store.popitem(last=False)
            self._total_bytes -= removed_bytes

    def _on_ready(self, path_str: str, max_w: int, max_h: int, radius: int, image: QImage) -> None:
        key = self._key(Path(path_str), max_w, max_h, radius)
        pixmap = QPixmap.fromImage(image) if not image.isNull() else QPixmap()
        pixmap = _rounded_pixmap(pixmap, radius)
        if pixmap.isNull():
            self._failed[key] = None
            self._failed.move_to_end(key)
            while len(self._failed) > 320:
                self._failed.popitem(last=False)
        else:
            self._failed.pop(key, None)
            self._put(key, pixmap)
        waiters = self._pending.pop(key, [])
        for callback in waiters:
            try:
                callback(pixmap)
            except RuntimeError:
                pass


KIND_PREVIEW_ICONS = {
    "image": "📷 Ảnh",
    "sticker": "🎭 Sticker",
    "file": "📎 Tệp",
    "video": "🎬 Video",
    "audio": "🎤 Âm thanh",
}
_MENTION_PATTERN = re.compile(r"(?:^|(?<=\s))@[\wÀ-ỹ]+(?:\s+[\wÀ-ỹ]+){0,2}", re.UNICODE)
_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


def _utf16_index_to_python(text: str, offset: int) -> int:
    encoded = text.encode("utf-16-le")
    units = max(0, min(int(offset), len(encoded) // 2))
    return len(encoded[: units * 2].decode("utf-16-le", errors="ignore"))


def _format_message_text(text: str, mentions: list[dict[str, Any]] | None, mention_color: str) -> tuple[bool, str]:
    """Return (is_rich, content) highlighting @mentions and clickable URLs cleanly."""
    if not text:
        return False, ""
    spans: list[tuple[int, int, str]] = []
    utf16_length = len(text.encode("utf-16-le")) // 2
    if mentions:
        for m in mentions:
            if not isinstance(m, dict):
                continue
            pos = m.get("pos")
            length = m.get("len")
            if isinstance(pos, int) and isinstance(length, int) and 0 <= pos < utf16_length and length > 0:
                python_pos = _utf16_index_to_python(text, pos)
                python_end = _utf16_index_to_python(text, pos + length)
                if python_pos < len(text) and python_end > python_pos and text[python_pos:python_end].strip():
                    spans.append((python_pos, python_end, "mention"))
    if not spans:
        for match in _MENTION_PATTERN.finditer(text):
            spans.append((match.start(), match.end(), "mention"))

    for match in _URL_PATTERN.finditer(text):
        u_start, u_end = match.start(), match.end()
        if not any(not (u_end <= s or u_start >= e) for s, e, _ in spans):
            spans.append((u_start, u_end, "url"))

    if not spans:
        return False, text

    spans.sort(key=lambda item: item[0])
    merged: list[tuple[int, int, str]] = []
    for start, end, kind in spans:
        if not merged or start >= merged[-1][1]:
            merged.append((start, end, kind))

    parts: list[str] = []
    cursor = 0
    for start, end, kind in merged:
        if start > cursor:
            parts.append(html.escape(text[cursor:start]).replace("\n", "<br>"))
        raw_segment = text[start:end]
        escaped_segment = html.escape(raw_segment).replace("\n", "<br>")
        if kind == "mention":
            parts.append(f'<span style="color: {mention_color}; font-weight: 600;">{escaped_segment}</span>')
        else:
            href = html.escape(raw_segment, quote=True)
            parts.append(
                f'<a href="{href}" style="color: {mention_color}; text-decoration: underline;">{escaped_segment}</a>'
            )
        cursor = end
    if cursor < len(text):
        parts.append(html.escape(text[cursor:]).replace("\n", "<br>"))
    return True, "".join(parts)


def _conversation_display_fields(conv: dict[str, Any], media_dir: Path | None) -> dict[str, Any]:
    """Normalize everything the delegate needs once per conversation refresh."""
    name = " ".join(str(conv.get("name") or conv.get("thread_id") or "Hội thoại").split())
    thread_id = str(conv.get("thread_id") or name)
    is_group = conv.get("kind") == "group"
    unread_count = int(conv.get("unread_count") or 0)
    recalled_count = int(conv.get("recalled_count") or 0)
    last_recalled = bool(conv.get("last_recalled"))
    last_sender = str(conv.get("last_sender_name") or "").strip()
    preview = str(conv.get("last_text") or "").strip()
    kind_icon = KIND_PREVIEW_ICONS.get(str(conv.get("last_kind") or ""))
    if kind_icon:
        preview = f"{kind_icon} {preview}".strip() if preview else kind_icon
    if is_group and last_sender and not last_recalled:
        preview = f"{last_sender}: {preview}" if preview else f"{last_sender}: [Tin nhắn]"
    preview = " ".join(preview.split()) or "Chưa có nội dung xem trước"

    avatar_rel = str(conv.get("avatar_path") or "")
    avatar_path = (media_dir / avatar_rel) if media_dir is not None and avatar_rel else None
    member_paths: list[Path] = []
    if media_dir is not None:
        for item in conv.get("member_avatars") or []:
            if isinstance(item, dict) and item.get("path"):
                member_paths.append(media_dir / str(item["path"]))

    state_badge = ""
    if conv.get("is_pinned"):
        state_badge = "Ghim"
    elif conv.get("is_muted"):
        state_badge = "Tắt tiếng"
    elif conv.get("is_hidden"):
        state_badge = "Đã ẩn"
    elif conv.get("is_archived"):
        state_badge = "Lưu trữ"
    elif conv.get("unread_marked"):
        state_badge = "Đánh dấu chưa đọc"

    return {
        "name": name,
        "thread_id": thread_id,
        "is_group": is_group,
        "member_count": int(conv.get("member_count") or 0),
        "unread_count": unread_count,
        "recalled_count": recalled_count,
        "time": _format_conv_time(conv.get("last_ts_ms") or conv.get("last_event_at_ms")),
        "preview": preview,
        "recalled_preview": preview if preview != "Chưa có nội dung xem trước" else "Tin nhắn đã bị thu hồi",
        "unread_badge": ("99+" if unread_count > 99 else str(unread_count)) if unread_count > 0 else "",
        "recalled_badge": "Đã thu hồi" if last_recalled else (f"{recalled_count} thu hồi" if recalled_count > 0 else ""),
        "group_badge": "Nhóm" if is_group else "",
        "state_badge": state_badge,
        "ai_enabled": bool(conv.get("ai_enabled")),
        "ai_replying": bool(conv.get("ai_replying")),
        "avatar_path": avatar_path,
        "member_paths": tuple(member_paths),
    }


def _conversation_signature(conv: dict[str, Any]) -> tuple[Any, ...]:
    display = conv.get("_display")
    if not isinstance(display, dict):
        display = _conversation_display_fields(conv, None)
    return (
        display["name"],
        display["thread_id"],
        display["is_group"],
        display["member_count"],
        display["unread_count"],
        display["recalled_count"],
        display["time"],
        display["preview"],
        display["recalled_preview"],
        display["unread_badge"],
        display["recalled_badge"],
        display["group_badge"],
        display.get("state_badge", ""),
        display.get("ai_enabled", False),
        display.get("ai_replying", False),
        display["avatar_path"],
        display["member_paths"],
    )


def _conversation_with_unread(conv: dict[str, Any], unread_count: int) -> dict[str, Any]:
    updated = dict(conv)
    updated["unread_count"] = int(unread_count)
    display = dict(updated.get("_display") or _conversation_display_fields(updated, None))
    display["unread_count"] = int(unread_count)
    display["unread_badge"] = ("99+" if unread_count > 99 else str(unread_count)) if unread_count > 0 else ""
    updated["_display"] = display
    return updated


def layout_conversation_row(
    outer: QRectF,
    display: dict[str, Any],
    *,
    title_fm: QFontMetrics,
    group_fm: QFontMetrics,
    time_fm: QFontMetrics,
    preview_fm: QFontMetrics,
    badge_fm: QFontMetrics,
) -> dict[str, Any]:
    """Compute bounded, non-overlapping rects for a 76px conversation row."""
    av_size = 44.0
    av_rect = QRectF(outer.left() + 10.0, outer.center().y() - av_size / 2.0, av_size, av_size)
    text_left = float(av_rect.right() + 12.0)
    text_right = float(outer.right() - 10.0)
    avail_w = max(0.0, text_right - text_left)

    top_y = float(outer.top() + 7.0)
    raw_time = str(display.get("time") or "")
    ts_w = 0.0
    ts_text = ""
    time_rect: QRectF | None = None
    if raw_time and avail_w > 40.0:
        max_ts_w = max(36.0, avail_w * 0.42)
        ts_w = min(max_ts_w, float(time_fm.horizontalAdvance(raw_time)) + 4.0)
        ts_text = time_fm.elidedText(raw_time, Qt.ElideRight, max(8, int(ts_w)))
        time_rect = QRectF(text_right - ts_w, top_y, ts_w, 22.0)

    left_avail = max(0.0, avail_w - (ts_w + 6.0 if ts_w > 0.0 else 0.0))
    raw_group = str(display.get("group_badge") or "")
    raw_name = str(display.get("name") or "")
    group_w = float(group_fm.horizontalAdvance(raw_group)) + 10.0 if raw_group else 0.0
    min_title_w = 48.0

    group_rect: QRectF | None = None
    group_text = ""
    if group_w > 0.0 and left_avail >= min_title_w + group_w + 6.0:
        max_title_w = max(0.0, left_avail - group_w - 6.0)
        title_text = title_fm.elidedText(raw_name, Qt.ElideRight, max(8, int(max_title_w)))
        actual_title_w = min(max_title_w, float(title_fm.horizontalAdvance(title_text)))
        title_rect = QRectF(text_left, top_y, max_title_w, 22.0)
        group_rect = QRectF(text_left + actual_title_w + 6.0, top_y + 3.0, group_w, 16.0)
        group_text = raw_group
    else:
        title_text = title_fm.elidedText(raw_name, Qt.ElideRight, max(8, int(left_avail)))
        title_rect = QRectF(text_left, top_y, left_avail, 22.0)

    bot_y = float(outer.top() + 35.0)
    candidates: list[tuple[str, str, float]] = []
    if display.get("unread_badge"):
        candidates.append(("unread", str(display["unread_badge"]), 52.0))
    if display.get("recalled_badge"):
        candidates.append(("recalled", str(display["recalled_badge"]), 84.0))
    if display.get("state_badge"):
        candidates.append(("state", str(display["state_badge"]), 74.0))
    ai_replying = bool(display.get("ai_replying"))
    ai_enabled = bool(display.get("ai_enabled"))
    ai_badge_text = "AI đang trả lời..." if ai_replying else ("AI" if ai_enabled else "")
    if ai_badge_text:
        candidates.append(("ai", ai_badge_text, 88.0))

    min_preview_w = (
        max(44.0, min(86.0, avail_w * 0.36))
        if avail_w >= 64.0
        else max(20.0, avail_w * 0.5)
    )
    max_badges_w = max(0.0, avail_w - min_preview_w - 6.0)
    gap = 5.0
    pad_x = 12.0
    cursor_right = text_right
    used_w = 0.0
    badges: list[dict[str, Any]] = []

    for kind, raw_badge, max_cap in candidates:
        natural_w = float(badge_fm.horizontalAdvance(raw_badge)) + pad_x
        min_w = 19.0 if kind == "unread" else 38.0
        target_w = max(19.0, min(natural_w, max_cap)) if kind == "unread" else min(natural_w, max_cap)
        needed_gap = gap if badges else 0.0
        remaining = max_badges_w - used_w - needed_gap
        if remaining < min_w:
            break
        if target_w > remaining:
            if kind == "unread":
                break
            target_w = remaining
        elided_badge = (
            raw_badge
            if kind == "unread"
            else badge_fm.elidedText(raw_badge, Qt.ElideRight, max(12, int(target_w - pad_x)))
        )
        badge_rect = QRectF(cursor_right - target_w, bot_y + 3.0, target_w, 18.0)
        badges.append(
            {
                "kind": kind,
                "rect": badge_rect,
                "text": elided_badge,
            }
        )
        cursor_right = float(badge_rect.left()) - gap
        used_w += target_w + needed_gap

    preview_right = float(badges[-1]["rect"].left()) - 6.0 if badges else text_right
    preview_w = max(0.0, preview_right - text_left)
    raw_preview = (
        str(display.get("recalled_preview") or "")
        if display.get("recalled_badge") == "Đã thu hồi"
        else str(display.get("preview") or "")
    )
    preview_text = preview_fm.elidedText(raw_preview, Qt.ElideRight, max(8, int(preview_w)))
    preview_rect = QRectF(text_left, bot_y, preview_w, 22.0)

    return {
        "avatar_rect": av_rect,
        "text_left": text_left,
        "text_right": text_right,
        "title_rect": title_rect,
        "title_text": title_text,
        "group_rect": group_rect,
        "group_text": group_text,
        "time_rect": time_rect,
        "time_text": ts_text,
        "preview_rect": preview_rect,
        "preview_text": preview_text,
        "badges": badges,
    }


class ConversationDelegate(QStyledItemDelegate):
    def __init__(self, parent: QObject | None = None, media_dir: Path | None = None):
        super().__init__(parent)
        self._theme = "light"
        self._media_dir = media_dir
        self._font_bases: dict[str, QFont] = {}
        self._font_cache: dict[tuple[str, int, int, bool], tuple[QFont, QFontMetrics]] = {}
        self._paint_cache: dict[str, dict[str, Any]] = {}

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        self._paint_cache.clear()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        return QSize(option.rect.width(), 76)

    def _font_metrics(
        self,
        option: QStyleOptionViewItem,
        pixel_size: int,
        weight: int = QFont.Weight.Normal,
        *,
        tabular: bool = False,
    ) -> tuple[QFont, QFontMetrics]:
        font_key = str(option.font.key())
        base = self._font_bases.get(font_key)
        if base is None:
            base = QFont(option.font)
            self._font_bases[font_key] = base
        key = (font_key, int(pixel_size), int(weight), bool(tabular))
        cached = self._font_cache.get(key)
        if cached is not None:
            return cached
        font = QFont(base)
        font.setPixelSize(int(pixel_size))
        font.setWeight(QFont.Weight(int(weight)))
        if tabular:
            try:
                font.setFeature(QFont.Tag("tnum"), 1)
            except (AttributeError, TypeError, ValueError):
                pass
        cached = (font, QFontMetrics(font))
        self._font_cache[key] = cached
        return cached

    def _resources(self) -> dict[str, Any]:
        cached = self._paint_cache.get(self._theme)
        if cached is not None:
            return cached
        p = get_palette(self._theme)
        color_names = (
            "bg_surface", "conv_selected_bg", "conv_selected_border", "bg_subtle",
            "conv_unread_bg", "text_primary", "text_muted", "unread_dot",
            "warning", "warning_soft", "warning_text", "accent", "accent_soft",
            "success_soft", "success_text",
        )
        colors = {name: QColor(p[name]) for name in color_names}
        colors["white"] = QColor("#FFFFFF")
        colors["active_bar"] = QColor("#0068FF" if self._theme == "light" else "#38BDF8")
        hairline = QColor(p.get("border", "#E2E8F0" if self._theme == "light" else "#1E293B"))
        hairline.setAlpha(110 if self._theme == "light" else 85)
        colors["hairline"] = hairline
        brushes = {name: QBrush(color) for name, color in colors.items()}
        pens = {
            "none": QPen(Qt.NoPen),
            "selected": QPen(colors["conv_selected_border"], 1.0),
            "hairline": QPen(hairline, 1.0),
            "primary": QPen(colors["text_primary"]),
            "muted": QPen(colors["text_muted"]),
            "unread": QPen(colors["unread_dot"]),
            "warning": QPen(colors["warning"]),
            "warning_text": QPen(colors["warning_text"]),
            "accent": QPen(colors["accent"]),
            "success_text": QPen(colors["success_text"]),
            "white": QPen(colors["white"]),
            "active_bar": QPen(colors["active_bar"]),
        }
        cached = {"palette": p, "colors": colors, "pens": pens, "brushes": brushes}
        self._paint_cache[self._theme] = cached
        return cached

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        conv = index.data(Qt.UserRole)
        if not isinstance(conv, dict):
            super().paint(painter, option, index)
            return
        display = conv.get("_display")
        if not isinstance(display, dict):
            display = _conversation_display_fields(conv, self._media_dir)

        resources = self._resources()
        pens = resources["pens"]
        brushes = resources["brushes"]
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        outer = QRectF(option.rect).adjusted(5, 2, -5, -2)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        unread_count = display["unread_count"]
        if selected:
            row_bg = "conv_selected_bg"
            painter.setPen(pens["selected"])
        elif hovered:
            row_bg = "bg_subtle"
            painter.setPen(pens["none"])
        elif unread_count > 0:
            row_bg = "conv_unread_bg"
            painter.setPen(pens["none"])
        else:
            row_bg = "bg_surface"
            painter.setPen(pens["none"])
        painter.setBrush(brushes[row_bg])
        painter.drawRoundedRect(outer, 12, 12)

        if selected:
            bar = QRectF(option.rect.left() + 2, outer.center().y() - 18, 3.5, 36)
            bar_grad = QLinearGradient(bar.topLeft(), bar.bottomLeft())
            bar_grad.setColorAt(0.0, QColor("#0068FF"))
            bar_grad.setColorAt(1.0, QColor("#38BDF8"))
            painter.setPen(pens["none"])
            painter.setBrush(QBrush(bar_grad))
            painter.drawRoundedRect(bar, 1.75, 1.75)
        elif not hovered:
            painter.setPen(pens["hairline"])
            painter.drawLine(
                QPointF(outer.left() + 66.0, float(option.rect.bottom())),
                QPointF(outer.right() - 10.0, float(option.rect.bottom())),
            )

        ts_font, ts_fm = self._font_metrics(
            option, 11, QFont.Weight.Bold if unread_count > 0 else QFont.Weight.Normal, tabular=True
        )
        title_font, title_fm = self._font_metrics(
            option, 13.5, QFont.Weight.Bold if unread_count > 0 else QFont.Weight.DemiBold
        )
        group_font, group_fm = self._font_metrics(option, 9, QFont.Weight.Bold)
        badge_font, badge_fm = self._font_metrics(option, 10, QFont.Weight.Bold, tabular=True)
        prev_font, prev_fm = self._font_metrics(
            option, 12, QFont.Weight.DemiBold if unread_count > 0 else QFont.Weight.Normal
        )

        geo = layout_conversation_row(
            outer,
            display,
            title_fm=title_fm,
            group_fm=group_fm,
            time_fm=ts_fm,
            preview_fm=prev_fm,
            badge_fm=badge_fm,
        )

        av_rect = geo["avatar_rect"]
        _invoke_compatible(
            paint_avatar,
            painter,
            av_rect,
            display["name"],
            display["thread_id"],
            is_group=display["is_group"],
            avatar_path=display["avatar_path"],
            member_count=display["member_count"],
            member_avatar_paths=list(display["member_paths"]),
            badge_bg=resources["palette"][row_bg],
            font_base=option.font,
        )
        if unread_count > 0:
            dot_center = QPointF(av_rect.right() - 3.5, av_rect.top() + 4.5)
            painter.setPen(pens["none"])
            painter.setBrush(brushes[row_bg])
            painter.drawEllipse(dot_center, 6.5, 6.5)
            painter.setBrush(brushes["unread_dot"])
            painter.drawEllipse(dot_center, 4.5, 4.5)

        painter.setFont(title_font)
        painter.setPen(pens["primary"])
        painter.drawText(geo["title_rect"], Qt.AlignVCenter | Qt.AlignLeft, geo["title_text"])

        if geo["group_rect"] is not None:
            painter.setPen(pens["none"])
            painter.setBrush(brushes["accent_soft"])
            painter.drawRoundedRect(geo["group_rect"], 5, 5)
            painter.setFont(group_font)
            painter.setPen(pens["accent"])
            painter.drawText(geo["group_rect"], Qt.AlignCenter, geo["group_text"])

        if geo["time_rect"] is not None:
            painter.setFont(ts_font)
            painter.setPen(pens["unread"] if unread_count > 0 else pens["muted"])
            painter.drawText(geo["time_rect"], Qt.AlignVCenter | Qt.AlignRight, geo["time_text"])

        painter.setFont(prev_font)
        painter.setPen(
            pens["warning"]
            if display.get("recalled_badge")
            else pens["primary"] if unread_count > 0 else pens["muted"]
        )
        painter.drawText(geo["preview_rect"], Qt.AlignVCenter | Qt.AlignLeft, geo["preview_text"])

        ai_replying = bool(display.get("ai_replying"))
        state_text_raw = display.get("state_badge", "")
        for badge in geo["badges"]:
            kind = badge["kind"]
            rect = badge["rect"]
            text = badge["text"]
            painter.setPen(pens["none"])
            if kind == "unread":
                painter.setBrush(brushes["unread_dot"])
                text_pen = pens["white"]
            elif kind == "recalled":
                painter.setBrush(brushes["warning_soft"])
                text_pen = pens["warning_text"]
            elif kind == "state":
                if state_text_raw == "Tắt tiếng":
                    painter.setBrush(brushes["warning_soft"])
                    text_pen = pens["warning_text"]
                elif state_text_raw == "Lưu trữ":
                    painter.setBrush(brushes["success_soft"])
                    text_pen = pens["success_text"]
                else:
                    painter.setBrush(brushes["accent_soft"])
                    text_pen = pens["accent"]
            else:
                painter.setBrush(brushes["accent_soft"] if ai_replying else brushes["success_soft"])
                text_pen = pens["accent"] if ai_replying else pens["success_text"]
            painter.drawRoundedRect(rect, 9, 9)
            painter.setFont(badge_font)
            painter.setPen(text_pen)
            painter.drawText(rect, Qt.AlignCenter, text)

        painter.restore()


class _HeaderElidedLabel(QLabel):
    """Single-line elided header label so long thread names never push header buttons off-screen."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(min(260, fm.horizontalAdvance(self.text()) + 4), fm.height() + 2)

    def minimumSizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(0, fm.height() + 2)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setFont(self.font())
        fm = self.fontMetrics()
        elided = fm.elidedText(self.text(), Qt.ElideRight, max(0, self.width()))
        self.style().drawItemText(
            painter,
            self.rect(),
            int(self.alignment() | Qt.AlignVCenter),
            self.palette(),
            self.isEnabled(),
            elided,
            self.foregroundRole(),
        )


class DateDividerLabel(QLabel):
    """A full-width date separator with a frosted pill capsule and fading gradient hairlines."""

    def __init__(self, text: str, theme: str = "light", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._theme = theme
        self.setObjectName("DateDividerLabel")
        self.setAlignment(Qt.AlignCenter)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumHeight(34)

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        font = QFont(self.font())
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setRenderHint(QPainter.Antialiasing, True)

        palette = get_palette(self._theme)
        is_dark = self._theme == "dark"
        line_color = QColor(palette.get("text_muted", "#94A3B8"))
        line_color.setAlpha(68 if is_dark else 80)
        line_transparent = QColor(line_color)
        line_transparent.setAlpha(0)

        fm = painter.fontMetrics()
        text = fm.elidedText(self.text(), Qt.ElideRight, max(0, self.width() - 64))
        text_w = fm.horizontalAdvance(text)
        pill_w = text_w + 24
        pill_h = 22
        center_x = self.width() // 2
        center_y = self.height() // 2
        pill_rect = QRectF(center_x - pill_w / 2.0, center_y - pill_h / 2.0, pill_w, pill_h)

        left_end = max(12.0, pill_rect.left() - 12.0)
        right_start = min(float(self.width() - 12), pill_rect.right() + 12.0)

        if left_end > 24.0:
            left_grad = QLinearGradient(16.0, center_y, left_end, center_y)
            left_grad.setColorAt(0.0, line_transparent)
            left_grad.setColorAt(1.0, line_color)
            painter.setPen(QPen(QBrush(left_grad), 1.0))
            painter.drawLine(QPointF(16.0, center_y), QPointF(left_end, center_y))

        if self.width() - 16.0 > right_start + 8.0:
            right_grad = QLinearGradient(right_start, center_y, float(self.width() - 16), center_y)
            right_grad.setColorAt(0.0, line_color)
            right_grad.setColorAt(1.0, line_transparent)
            painter.setPen(QPen(QBrush(right_grad), 1.0))
            painter.drawLine(QPointF(right_start, center_y), QPointF(float(self.width() - 16), center_y))

        pill_bg = QColor("#1E293B" if is_dark else "#FFFFFF")
        pill_bg.setAlpha(215 if is_dark else 235)
        pill_border = QColor(palette.get("border", "#334155" if is_dark else "#E2E8F0"))
        painter.setPen(QPen(pill_border, 1.0))
        painter.setBrush(QBrush(pill_bg))
        painter.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)

        painter.setPen(QPen(QColor(palette.get("text_secondary", "#CBD5E1" if is_dark else "#475569")), 1.0))
        painter.drawText(pill_rect, Qt.AlignCenter, text)


class UnreadDividerLabel(QLabel):
    """A full-width accent rule with a centered badge marking the first unread message."""

    def __init__(self, text: str, theme: str = "light", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._theme = theme
        self.setObjectName("UnreadDividerLabel")
        self.setAlignment(Qt.AlignCenter)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumHeight(34)

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        font = QFont(self.font())
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.setRenderHint(QPainter.Antialiasing, True)

        palette = get_palette(self._theme)
        accent = QColor(palette.get("unread_dot", "#0068FF"))
        accent_fade = QColor(accent)
        accent_fade.setAlpha(0)

        fm = painter.fontMetrics()
        text = fm.elidedText(self.text(), Qt.ElideRight, max(0, self.width() - 64))
        pill_w = fm.horizontalAdvance(text) + 26
        pill_h = 22
        center_x = self.width() / 2.0
        center_y = self.height() / 2.0
        pill_rect = QRectF(center_x - pill_w / 2.0, center_y - pill_h / 2.0, pill_w, pill_h)

        left_grad = QLinearGradient(12.0, center_y, max(14.0, pill_rect.left() - 8.0), center_y)
        left_grad.setColorAt(0.0, accent_fade)
        left_grad.setColorAt(1.0, accent)
        painter.setPen(QPen(QBrush(left_grad), 1.5))
        painter.drawLine(QPointF(12.0, center_y), QPointF(max(14.0, pill_rect.left() - 8.0), center_y))

        right_grad = QLinearGradient(min(float(self.width() - 14), pill_rect.right() + 8.0), center_y, float(self.width() - 12), center_y)
        right_grad.setColorAt(0.0, accent)
        right_grad.setColorAt(1.0, accent_fade)
        painter.setPen(QPen(QBrush(right_grad), 1.5))
        painter.drawLine(QPointF(min(float(self.width() - 14), pill_rect.right() + 8.0), center_y), QPointF(float(self.width() - 12), center_y))

        badge_bg = QColor(palette.get("accent_soft", "#E6F1FF"))
        painter.setPen(QPen(accent, 1.0))
        painter.setBrush(QBrush(badge_bg))
        painter.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)

        painter.setPen(QPen(QColor(palette.get("unread_text", "#0056D6")), 1.0))
        painter.drawText(pill_rect, Qt.AlignCenter, text)


class ImagePreviewDialog(QDialog):
    def __init__(
        self,
        path: Path,
        media: dict[str, Any],
        download_callback,
        folder_callback,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.path = path
        self.media = media
        self.download_callback = download_callback
        self._zoom = 1.0
        self._fit_on_resize = True
        animated = _is_animation_candidate(
            path,
            str(media.get("detected_mime") or media.get("declared_mime") or ""),
            str(media.get("original_name") or ""),
        )
        self._base_pixmap = QPixmap() if animated else _load_pixmap_safe(path)
        self._preview_size = QImageReader(str(path)).size() if animated else self._base_pixmap.size()
        self._animated_label: AnimatedImageLabel | None = None

        name = str(media.get("original_name") or KIND_LABELS.get(media.get("kind", ""), "Xem ảnh"))
        self.setWindowTitle(f"Notistalker — {name}")
        self.resize(900, 680)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        top_bar = QFrame(self)
        top_bar.setObjectName("ImagePreviewToolbar")
        top = QHBoxLayout(top_bar)
        top.setContentsMargins(12, 8, 12, 8)
        top.setSpacing(8)
        title = QLabel(name, top_bar)
        title.setObjectName("SectionTitle")
        title.setTextFormat(Qt.PlainText)
        dims = f"{self._preview_size.width()}×{self._preview_size.height()}" if self._preview_size.isValid() else ""
        size = _format_size(media.get("size_bytes"))
        meta = QLabel(" • ".join(x for x in (dims, size, media.get("detected_mime")) if x), top_bar)
        meta.setObjectName("Muted")
        meta.setTextFormat(Qt.PlainText)

        self.zoom_badge = QLabel("100%", top_bar)
        self.zoom_badge.setObjectName("BadgeNeutral")
        self.zoom_badge.setAlignment(Qt.AlignCenter)
        self.zoom_badge.setMinimumWidth(52)

        zoom_out = QPushButton("Thu nhỏ (-)", top_bar)
        zoom_out.setCursor(Qt.PointingHandCursor)
        zoom_out.clicked.connect(lambda: self._set_zoom(self._zoom * 0.8))
        zoom_fit = QPushButton("Vừa khung (0)", top_bar)
        zoom_fit.setCursor(Qt.PointingHandCursor)
        zoom_fit.clicked.connect(self._fit_view)
        zoom_in = QPushButton("Phóng to (+)", top_bar)
        zoom_in.setCursor(Qt.PointingHandCursor)
        zoom_in.clicked.connect(lambda: self._set_zoom(self._zoom * 1.25))

        top.addWidget(title)
        top.addWidget(meta)
        top.addStretch(1)
        top.addWidget(self.zoom_badge)
        top.addWidget(zoom_out)
        top.addWidget(zoom_fit)
        top.addWidget(zoom_in)
        if animated:
            self.zoom_badge.hide()
            zoom_out.hide()
            zoom_fit.hide()
            zoom_in.hide()
        toolbar_shadow = QGraphicsDropShadowEffect(top_bar)
        toolbar_shadow.setBlurRadius(18)
        toolbar_shadow.setOffset(0, 3)
        toolbar_shadow.setColor(QColor(0, 0, 0, 18))
        top_bar.setGraphicsEffect(toolbar_shadow)
        layout.addWidget(top_bar)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("ImagePreviewScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.viewport().installEventFilter(self)
        if animated:
            self._animated_label = AnimatedImageLabel(self.scroll)
            self._animated_label.setAccessibleName("Xem trước ảnh động")
            _call_method(
                self._animated_label,
                "set_source",
                path,
                str(media.get("detected_mime") or media.get("declared_mime") or ""),
            )
            self.image_label = self._animated_label
        else:
            self.image_label = QLabel(self.scroll)
            self.image_label.setAlignment(Qt.AlignCenter)
        self.scroll.setWidget(self.image_label)
        layout.addWidget(self.scroll, 1)

        bottom = QHBoxLayout()
        sha = str(media.get("sha256") or "")
        sha_label = QLabel(f"SHA-256: {sha[:20]}…" if sha else "", self)
        sha_label.setObjectName("Mono")
        open_folder_btn = QPushButton("Mở thư mục", self)
        open_folder_btn.setCursor(Qt.PointingHandCursor)
        open_folder_btn.clicked.connect(lambda: folder_callback(str(path)))
        download_btn = QPushButton("Tải xuống", self)
        download_btn.setObjectName("Primary")
        download_btn.setCursor(Qt.PointingHandCursor)
        download_btn.clicked.connect(lambda: download_callback(str(media.get("media_id") or "")))
        close_btn = QPushButton("Đóng", self)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.accept)

        bottom.addWidget(sha_label)
        bottom.addStretch(1)
        bottom.addWidget(open_folder_btn)
        bottom.addWidget(download_btn)
        bottom.addWidget(close_btn)
        layout.addLayout(bottom)

        if not animated:
            QShortcut(QKeySequence("+"), self, activated=lambda: self._set_zoom(self._zoom * 1.25))
            QShortcut(QKeySequence("="), self, activated=lambda: self._set_zoom(self._zoom * 1.25))
            QShortcut(QKeySequence("-"), self, activated=lambda: self._set_zoom(self._zoom * 0.8))
            QShortcut(QKeySequence("0"), self, activated=self._fit_view)

        QTimer.singleShot(0, self._fit_view)
        self.finished.connect(self._cleanup_animated)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.scroll.viewport() and event.type() == QEvent.Type.Wheel and self._animated_label is None:
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                delta = event.angleDelta().y()
                if delta > 0:
                    self._set_zoom(self._zoom * 1.15)
                elif delta < 0:
                    self._set_zoom(self._zoom * 0.87)
                return True
        return super().eventFilter(watched, event)

    def _cleanup_animated(self) -> None:
        if self._animated_label is not None:
            _call_method(self._animated_label, "cleanup")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fit_on_resize and not self._base_pixmap.isNull():
            self._fit_view()

    def _fit_view(self) -> None:
        self._fit_on_resize = True
        if self._animated_label is not None:
            viewport = self.scroll.viewport().size()
            _call_method(self._animated_label, "resize_target", max(1, viewport.width() - 24), max(1, viewport.height() - 24))
            _call_method(self._animated_label, "activate")
            return
        if self._base_pixmap.isNull():
            self.image_label.setText("Không thể hiển thị ảnh.")
            return
        vp = self.scroll.viewport().size()
        if self._base_pixmap.width() <= vp.width() - 24 and self._base_pixmap.height() <= vp.height() - 24:
            self._zoom = 1.0
        else:
            w_ratio = max(0.1, (vp.width() - 24) / max(1, self._base_pixmap.width()))
            h_ratio = max(0.1, (vp.height() - 24) / max(1, self._base_pixmap.height()))
            self._zoom = min(w_ratio, h_ratio)
        self._render()

    def _set_zoom(self, value: float) -> None:
        self._fit_on_resize = False
        self._zoom = max(0.1, min(4.0, value))
        self._render()

    def _render(self) -> None:
        if self._animated_label is not None:
            self._fit_view()
            return
        if self._base_pixmap.isNull():
            return
        self.zoom_badge.setText(f"{round(self._zoom * 100)}%")
        target = QSize(
            max(1, int(self._base_pixmap.width() * self._zoom)),
            max(1, int(self._base_pixmap.height() * self._zoom)),
        )
        self.image_label.setPixmap(self._base_pixmap.scaled(target, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def closeEvent(self, event) -> None:
        self._cleanup_animated()
        super().closeEvent(event)


class MediaTileWidget(QFrame):
    """Compact image/sticker tile with lazy decoding and hover actions."""

    def __init__(
        self,
        paths: Any,
        media: dict[str, Any],
        pixmap_cache: _PixmapCache,
        on_save,
        on_retry,
        on_preview,
        parent: QWidget | None = None,
        *,
        auto_request_thumbnails: bool = True,
        tile_size: QSize | None = None,
    ):
        super().__init__(parent)
        self.paths = paths
        self.pixmap_cache = pixmap_cache
        self.on_save = on_save
        self.on_retry = on_retry
        self.on_preview = on_preview
        self._auto_request_thumbnails = bool(auto_request_thumbnails)
        self._media: dict[str, Any] = {}
        self._blob_path: Path | None = None
        self._tile_size = tile_size or QSize(180, 180)
        self._thumbnail_request = None
        self._activation_requested = False
        self._movie: QMovie | None = None
        self._animated_label: AnimatedImageLabel | None = None
        self._image_label: QLabel | None = None
        self.download_btn: QPushButton | None = None
        self.retry_btn: QPushButton | None = None
        self._zoom_badge: QLabel | None = None

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self.setFixedSize(self._tile_size)
        self.update_media(media)

    def _clear(self) -> None:
        if self._animated_label is not None:
            _call_method(self._animated_label, "cleanup")
            self._animated_label = None
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for child in self.findChildren(QPushButton):
            child.deleteLater()
        for child in self.findChildren(QLabel):
            if child.parentWidget() is self:
                child.deleteLater()
        self._image_label = None
        self.download_btn = None
        self.retry_btn = None
        self._zoom_badge = None

    def cleanup(self) -> None:
        self._activation_requested = False
        if self._animated_label is not None:
            _call_method(self._animated_label, "cleanup")
            self._animated_label = None
        self._movie = None

    def update_media(self, media: dict[str, Any]) -> None:
        activate_after = self._activation_requested
        self.cleanup()
        self._clear()
        self._media = dict(media)
        self._thumbnail_request = None
        self.media_id = str(media["media_id"])
        kind = str(media.get("kind") or "image")
        self.setObjectName("MediaStickerTile" if kind == "sticker" else "MediaImageTile")

        rel = str(media.get("relative_path") or "")
        blob = (self.paths.media_dir / rel) if rel else None
        exists = bool(blob and blob.is_file())
        state = str(media.get("state") or "pending")
        if state == "downloaded" and not exists:
            state = "missing"
        self._blob_path = blob if exists else None

        media_mime = str(media.get("detected_mime") or media.get("declared_mime") or "").lower()
        original_suffix = Path(str(media.get("original_name") or "")).suffix.lower()
        animation_candidate = (
            media_mime in {"image/webp", "image/gif"}
            or bool(blob and blob.suffix.lower() in {".webp", ".gif"})
            or original_suffix in {".webp", ".gif"}
        )
        if state == "downloaded" and exists and blob is not None and not animation_candidate:
            try:
                with blob.open("rb") as handle:
                    header = handle.read(12)
                animation_candidate = header.startswith((b"GIF87a", b"GIF89a")) or (
                    len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"
                )
            except OSError:
                pass

        label = AnimatedImageLabel(self) if state == "downloaded" and exists and animation_candidate else QLabel(self)
        label.setObjectName("MediaTileImage")
        label.setAlignment(Qt.AlignCenter)
        label.setTextFormat(Qt.PlainText)
        label.setCursor(Qt.PointingHandCursor if state == "downloaded" and exists else Qt.ArrowCursor)
        label.installEventFilter(self)
        self._image_label = label
        self._layout.addWidget(label)

        self._zoom_badge = QLabel("Phóng to", self)
        self._zoom_badge.setObjectName("MediaZoomBadge")
        self._zoom_badge.setAlignment(Qt.AlignCenter)
        self._zoom_badge.hide()

        if state == "downloaded" and exists and blob is not None:
            label.setToolTip("Nhấn để phóng to ảnh")
            self.download_btn = QPushButton("Tải", self)
            self.download_btn.setObjectName("MediaTileDownload")
            self.download_btn.setCursor(Qt.PointingHandCursor)
            self.download_btn.setToolTip(f"Tải {infer_media_filename(media)}")
            self.download_btn.clicked.connect(lambda _checked=False, mid=self.media_id: self.on_save(mid))
            self.download_btn.hide()

            if isinstance(label, AnimatedImageLabel):
                self._animated_label = label
                _call_method(label, "set_source", blob, media_mime)
                _call_method(label, "resize_target", self._tile_size.width(), self._tile_size.height())
                self._movie = getattr(label, "movie", None)
            if self._movie is None:
                label.setText("Đang tải ảnh…" if kind != "sticker" else "")

                def apply_thumbnail(pixmap: QPixmap, current_label: QLabel = label, current_blob: Path = blob) -> None:
                    if current_label is not self._image_label or current_blob != self._blob_path:
                        return
                    self._apply_pixmap(pixmap)

                radius = 11 if kind != "sticker" else 6
                self._thumbnail_request = lambda: self.pixmap_cache.request_scaled(
                    blob, self._tile_size.width(), self._tile_size.height(), apply_thumbnail, radius=radius
                )
                cached = self.pixmap_cache.peek_scaled(blob, self._tile_size.width(), self._tile_size.height(), radius=radius)
                if not cached.isNull():
                    self._thumbnail_request = None
                    self._apply_pixmap(cached)
                elif self._auto_request_thumbnails:
                    self.activate_thumbnails()
        else:
            label.setText(STATE_LABELS.get(state, state))
            if state in {"failed", "expired", "skipped_too_large", "missing"}:
                self.retry_btn = QPushButton("Thử lại tải", self)
                self.retry_btn.setObjectName("MediaTileRetry")
                self.retry_btn.setCursor(Qt.PointingHandCursor)
                self.retry_btn.clicked.connect(lambda _checked=False, mid=self.media_id: self.on_retry(mid))

        self._position_overlays()
        if activate_after:
            self.activate_thumbnails()

    def set_tile_size(self, size: QSize) -> None:
        size = QSize(max(48, int(size.width())), max(48, int(size.height())))
        if size == self._tile_size:
            return
        self._tile_size = size
        self.setFixedSize(size)
        if self._animated_label is not None:
            _call_method(self._animated_label, "resize_target", size.width(), size.height())
            self._position_overlays()
            return
        self.update_media(self._media)

    def _position_overlays(self) -> None:
        if self._zoom_badge is not None:
            self._zoom_badge.adjustSize()
            self._zoom_badge.move(max(6, self.width() - self._zoom_badge.width() - 8), 8)
        if self.download_btn is not None:
            self.download_btn.adjustSize()
            self.download_btn.move(max(6, self.width() - self.download_btn.width() - 8), max(6, self.height() - self.download_btn.height() - 8))
        if self.retry_btn is not None:
            self.retry_btn.adjustSize()
            self.retry_btn.move(max(6, (self.width() - self.retry_btn.width()) // 2), max(6, self.height() - self.retry_btn.height() - 8))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_overlays()

    def _target_pixmap_size(self, pixmap: QPixmap) -> QSize:
        return _scaled_thumbnail_size(pixmap.width(), pixmap.height(), self._tile_size.width(), self._tile_size.height())

    def _apply_pixmap(self, pixmap: QPixmap) -> None:
        if self._image_label is None:
            return
        if pixmap.isNull():
            self._image_label.setText("Không tải được ảnh")
            return
        target = self._target_pixmap_size(pixmap)
        scaled = pixmap.scaled(target, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self._image_label.setPixmap(scaled)
        self._image_label.setText("")

    def activate_thumbnails(self) -> None:
        self._activation_requested = True
        if self._animated_label is not None and bool(getattr(self._animated_label, "is_animated", False)):
            _call_method(self._animated_label, "activate")
            return
        request = self._thumbnail_request
        if request is not None:
            self._thumbnail_request = None
            request()

    def deactivate(self) -> None:
        if self._animated_label is not None:
            _call_method(self._animated_label, "deactivate")

    def hideEvent(self, event) -> None:
        self.deactivate()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._activation_requested:
            self.activate_thumbnails()

    def closeEvent(self, event) -> None:
        self.cleanup()
        super().closeEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._image_label:
            if event.type() in {QEvent.Enter, QEvent.HoverEnter}:
                if self._zoom_badge is not None and self._blob_path is not None:
                    self._zoom_badge.show()
                    self._zoom_badge.raise_()
                if self.download_btn is not None:
                    self.download_btn.show()
                    self.download_btn.raise_()
                return True
            if event.type() in {QEvent.Leave, QEvent.HoverLeave}:
                if self._zoom_badge is not None:
                    self._zoom_badge.hide()
                if self.download_btn is not None:
                    self.download_btn.hide()
                return True
            if event.type() == QEvent.MouseButtonRelease and self._blob_path is not None:
                self.on_preview(self._blob_path, self._media)
                return True
        return super().eventFilter(watched, event)


class MediaGridWidget(QWidget):
    """A two-column message-scope image grid, with a large single-item layout."""

    def __init__(
        self,
        paths: Any,
        media_items: list[dict[str, Any]],
        pixmap_cache: _PixmapCache,
        on_save,
        on_retry,
        on_preview,
        parent: QWidget | None = None,
        *,
        auto_request_thumbnails: bool = True,
    ):
        super().__init__(parent)
        self.paths = paths
        self.pixmap_cache = pixmap_cache
        self.on_save = on_save
        self.on_retry = on_retry
        self.on_preview = on_preview
        self._auto_request_thumbnails = bool(auto_request_thumbnails)
        self._items = list(media_items)
        self.tiles: dict[str, MediaTileWidget] = {}
        self._columns = 2 if len(self._items) > 1 else 1
        self._last_width = 0
        self._layout = QGridLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setMinimumWidth(260)
        self._rebuild_tiles()
        self._layout_tiles()

    def _rebuild_tiles(self) -> None:
        self.cleanup()
        self.tiles.clear()
        while self._layout.count():
            self._layout.takeAt(0)
        for media in self._items:
            media_id = str(media["media_id"])
            tile = MediaTileWidget(
                self.paths,
                media,
                self.pixmap_cache,
                self.on_save,
                self.on_retry,
                self.on_preview,
                self,
                auto_request_thumbnails=self._auto_request_thumbnails,
            )
            self.tiles[media_id] = tile

    def _tile_size(self, media: dict[str, Any], width: int) -> QSize:
        sticker = str(media.get("kind") or "") == "sticker"
        if self._columns == 1:
            if sticker:
                return QSize(180, 180)
            tile_w = max(220, min(380, width))
            return QSize(tile_w, max(150, min(260, round(tile_w * 0.72))))
        cell_w = max(90, (max(260, width) - 6) // 2)
        if sticker:
            size = max(72, min(132, cell_w))
            return QSize(size, size)
        return QSize(cell_w, max(96, min(210, round(cell_w * 0.8))))

    def _layout_tiles(self) -> None:
        while self._layout.count():
            self._layout.takeAt(0)
        width = max(260, self.width())
        self._columns = 2 if len(self._items) > 1 else 1
        for index, media in enumerate(self._items):
            tile = self.tiles[str(media["media_id"])]
            tile.set_tile_size(self._tile_size(media, width))
            self._layout.addWidget(tile, index // self._columns, index % self._columns, Qt.AlignCenter)
        for column in range(self._columns):
            self._layout.setColumnStretch(column, 1)
        self.setFixedHeight(self._height_for(width))

    def _height_for(self, width: int) -> int:
        if not self._items:
            return 0
        rows: list[int] = []
        for start in range(0, len(self._items), self._columns):
            row_items = self._items[start : start + self._columns]
            rows.append(max(self._tile_size(item, width).height() for item in row_items))
        return sum(rows) + max(0, len(rows) - 1) * 6

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._height_for(width)

    def sizeHint(self) -> QSize:
        return QSize(380, self._height_for(380))

    def minimumSizeHint(self) -> QSize:
        return QSize(260, self._height_for(260))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.width() > 1 and self.width() != self._last_width:
            self._last_width = self.width()
            self._layout_tiles()
            self.updateGeometry()

    def activate_thumbnails(self) -> None:
        for tile in self.tiles.values():
            if tile.isVisible():
                tile.activate_thumbnails()

    def deactivate(self) -> None:
        for tile in self.tiles.values():
            tile.deactivate()

    def cleanup(self) -> None:
        for tile in self.tiles.values():
            tile.cleanup()
            tile.deleteLater()

    def update_media_item(self, media_id: str, media: dict[str, Any]) -> None:
        tile = self.tiles.get(media_id)
        if tile is None:
            return
        for index, item in enumerate(self._items):
            if str(item.get("media_id") or "") == media_id:
                self._items[index] = media
                break
        tile.update_media(media)
        self._layout_tiles()
        self.updateGeometry()


class _VideoSurfaceWidget(QWidget):
    """Non-native widget painting QVideoSink frames safely inside QScrollArea with a play badge."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("MediaVideoSurface")
        self.setFixedHeight(220)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self._frame_image = QImage()
        self._show_play_badge = True

    def set_show_play_badge(self, show: bool) -> None:
        show = bool(show)
        if self._show_play_badge != show:
            self._show_play_badge = show
            self.update()

    def set_frame(self, frame) -> None:
        if frame is None or not frame.isValid():
            return
        if not self.isVisible():
            return
        image = frame.toImage()
        if not image.isNull():
            self._frame_image = image
            self.update()

    def clear_frame(self) -> None:
        if not self._frame_image.isNull():
            self._frame_image = QImage()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#0B1120"))
        if not self._frame_image.isNull():
            fitted = self._frame_image.size().scaled(self.size(), Qt.KeepAspectRatio)
            x = (self.width() - fitted.width()) // 2
            y = (self.height() - fitted.height()) // 2
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.drawImage(QRect(x, y, fitted.width(), fitted.height()), self._frame_image)

        if self._show_play_badge:
            cx, cy = self.width() / 2.0, self.height() / 2.0
            radius = 24.0
            painter.setPen(QPen(QColor(255, 255, 255, 110), 1.5))
            painter.setBrush(QBrush(QColor(15, 23, 42, 175)))
            painter.drawEllipse(QPointF(cx, cy), radius, radius)

            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor("#FFFFFF")))
            triangle = [
                QPointF(cx - 6.0, cy - 9.5),
                QPointF(cx - 6.0, cy + 9.5),
                QPointF(cx + 10.0, cy),
            ]
            painter.drawPolygon(triangle)


class VideoPlayerWidget(QFrame):
    """Inline video surface whose local source is loaded only when visible."""

    _active_players: weakref.WeakSet["VideoPlayerWidget"] = weakref.WeakSet()

    def __init__(
        self,
        paths: Any,
        media: dict[str, Any],
        pixmap_cache: _PixmapCache,
        on_save,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.paths = paths
        self.pixmap_cache = pixmap_cache
        self.on_save = on_save
        self._media = dict(media)
        self.media_id = str(media["media_id"])
        self._blob_path: Path | None = None
        self._activation_requested = False
        self._poster_request = None
        self._slider_dragging = False
        self._last_time_text = "0:00 / 0:00"
        self.setObjectName("MediaVideoPlayer")
        self.setMinimumWidth(300)
        self.setMaximumWidth(420)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.video_widget = _VideoSurfaceWidget(self)
        self.video_widget.setCursor(Qt.PointingHandCursor)
        self.video_widget.clicked.connect(self._toggle_playback)
        self.video_widget.installEventFilter(self)
        layout.addWidget(self.video_widget)

        self.placeholder = QLabel("Video • Nhấn phát để mở", self.video_widget)
        self.placeholder.setObjectName("MediaVideoPlaceholder")
        self.placeholder.setAlignment(Qt.AlignBottom | Qt.AlignHCenter)
        self.placeholder.setWordWrap(True)
        self.placeholder.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.poster_label = QLabel(self.video_widget)
        self.poster_label.setObjectName("MediaVideoPoster")
        self.poster_label.setAlignment(Qt.AlignCenter)
        self.poster_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.poster_label.hide()

        self.video_sink = QVideoSink(self)
        self.video_sink.videoFrameChanged.connect(self._on_video_frame)
        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.player.setVideoSink(self.video_sink)
        self.player.setAudioOutput(self.audio_output)
        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.playbackStateChanged.connect(self._on_playback_state)
        self.player.errorOccurred.connect(self._on_error)

        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.play_btn = QPushButton("Phát", self)
        self.play_btn.setObjectName("MediaVideoPlay")
        self.play_btn.setCursor(Qt.PointingHandCursor)
        self.play_btn.clicked.connect(self._toggle_playback)
        self.position_slider = QSlider(Qt.Horizontal, self)
        self.position_slider.setObjectName("MediaVideoSlider")
        self.position_slider.setRange(0, 0)
        self.position_slider.sliderPressed.connect(self._slider_pressed)
        self.position_slider.sliderMoved.connect(self.position_slider.setValue)
        self.position_slider.sliderReleased.connect(self._slider_released)
        self.time_label = QLabel(self._last_time_text, self)
        self.time_label.setObjectName("MediaVideoTime")
        self.time_label.setMinimumWidth(72)
        self.download_btn = QPushButton("Tải", self)
        self.download_btn.setObjectName("SmallAction")
        self.download_btn.setCursor(Qt.PointingHandCursor)
        self.download_btn.clicked.connect(lambda _checked=False, mid=self.media_id: self.on_save(mid))
        controls.addWidget(self.play_btn)
        controls.addWidget(self.position_slider, 1)
        controls.addWidget(self.time_label)
        controls.addWidget(self.download_btn)
        layout.addLayout(controls)
        self.update_media(media)

    def _on_video_frame(self, frame) -> None:
        self.video_widget.set_frame(frame)

    @staticmethod
    def _duration_text(milliseconds: int) -> str:
        seconds = max(0, int(milliseconds) // 1000)
        return f"{seconds // 60}:{seconds % 60:02d}"

    def _sync_time(self) -> None:
        text = f"{self._duration_text(self.player.position())} / {self._duration_text(self.player.duration())}"
        if text != self._last_time_text:
            self._last_time_text = text
            self.time_label.setText(text)

    def _on_position(self, position: int) -> None:
        if not self._slider_dragging and position != self.position_slider.value():
            self.position_slider.setValue(position)
        self._sync_time()

    def _on_duration(self, duration: int) -> None:
        self.position_slider.setRange(0, max(0, int(duration)))
        self._sync_time()

    def _on_playback_state(self, state) -> None:
        is_playing = state == QMediaPlayer.PlayingState
        self.play_btn.setText("Tạm dừng" if is_playing else "Phát")
        self.video_widget.set_show_play_badge(not is_playing)
        if is_playing:
            VideoPlayerWidget._active_players.add(self)
            self.poster_label.hide()
            self.placeholder.hide()
        elif state == QMediaPlayer.PausedState and self.player.position() > 0:
            self.poster_label.hide()
            self.placeholder.hide()
        elif not self.player.source().isEmpty():
            self.poster_label.show() if not self.poster_label.pixmap().isNull() else self.placeholder.show()

    def _on_error(self, _error, error_string: str) -> None:
        self.player.stop()
        self.video_widget.set_show_play_badge(False)
        self.placeholder.setAlignment(Qt.AlignCenter)
        self.placeholder.setText(f"Không phát được video. Bạn vẫn có thể tải tệp.\n{error_string}")
        self.placeholder.show()
        self.placeholder.raise_()

    def _slider_pressed(self) -> None:
        self._slider_dragging = True

    def _slider_released(self) -> None:
        self._slider_dragging = False
        self.player.setPosition(self.position_slider.value())

    def _pause_other_players(self) -> None:
        for other in list(VideoPlayerWidget._active_players):
            if other is self:
                continue
            try:
                if other.player.playbackState() == QMediaPlayer.PlayingState:
                    other.player.pause()
            except RuntimeError:
                pass

    def _toggle_playback(self) -> None:
        if self._blob_path is None:
            return
        if self.player.source().isEmpty():
            self.activate_thumbnails()
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self._pause_other_players()
            self.player.play()

    def _poster_path(self) -> Path | None:
        metadata = self._media.get("metadata")
        if not isinstance(metadata, dict):
            return None
        rel = (
            metadata.get("posterPath")
            or metadata.get("poster_path")
            or metadata.get("thumbnailPath")
            or metadata.get("thumbnail_path")
            or metadata.get("thumbPath")
        )
        if not rel:
            return None
        candidate = Path(str(rel))
        if not candidate.is_absolute():
            candidate = self.paths.media_dir / candidate
        return candidate if candidate.is_file() else None

    def _request_poster(self) -> None:
        path = self._poster_path()
        if path is None:
            return

        def apply_poster(pixmap: QPixmap, current_path: Path = path) -> None:
            if current_path != self._poster_path() or pixmap.isNull():
                return
            self.poster_label.setPixmap(pixmap.scaled(self.video_widget.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.poster_label.show()

        self._poster_request = lambda: self.pixmap_cache.request_scaled(path, 420, 240, apply_poster, radius=10)

    def activate_thumbnails(self) -> None:
        self._activation_requested = True
        if not self.isVisible() or self._blob_path is None or not self.player.source().isEmpty():
            return
        if self.player.videoSink() is not self.video_sink:
            self.player.setVideoSink(self.video_sink)
        self.placeholder.setText("Đang mở video…")
        self.player.setSource(QUrl.fromLocalFile(str(self._blob_path)))
        if self._poster_request is not None:
            request, self._poster_request = self._poster_request, None
            request()

    def deactivate(self) -> None:
        self._activation_requested = False
        VideoPlayerWidget._active_players.discard(self)
        self.player.stop()
        self.player.setSource(QUrl())
        self.video_widget.clear_frame()
        self.video_widget.set_show_play_badge(True)
        self.position_slider.setValue(0)
        self._last_time_text = "0:00 / 0:00"
        self.time_label.setText(self._last_time_text)
        self.placeholder.setAlignment(Qt.AlignBottom | Qt.AlignHCenter)
        self.placeholder.setText("Video • Nhấn phát để mở")
        self.placeholder.show()
        if not self.poster_label.pixmap().isNull():
            self.poster_label.show()

    def cleanup(self) -> None:
        self.deactivate()
        self.player.setVideoSink(None)

    def update_media(self, media: dict[str, Any]) -> None:
        self.deactivate()
        self._media = dict(media)
        rel = str(media.get("relative_path") or "")
        blob = (self.paths.media_dir / rel) if rel else None
        detected_mime = str(media.get("detected_mime") or "").lower()
        is_image_blob = detected_mime.startswith("image/")
        self._blob_path = blob if blob and blob.is_file() and media.get("state") == "downloaded" and not is_image_blob else None
        self.download_btn.setVisible(self._blob_path is not None)
        self.play_btn.setEnabled(self._blob_path is not None)
        self.poster_label.clear()
        self._poster_request = None
        self._request_poster()
        self._position_overlays()

    def _position_overlays(self) -> None:
        self.placeholder.setGeometry(self.video_widget.rect())
        self.poster_label.setGeometry(self.video_widget.rect())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.video_widget and event.type() == QEvent.Resize:
            self._position_overlays()
        return super().eventFilter(watched, event)

    def hideEvent(self, event) -> None:
        self.deactivate()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._activation_requested:
            self.activate_thumbnails()

    def closeEvent(self, event) -> None:
        self.cleanup()
        super().closeEvent(event)


class MediaCardWidget(QFrame):
    def __init__(
        self,
        paths: Any,
        media: dict[str, Any],
        pixmap_cache: _PixmapCache,
        on_open,
        on_folder,
        on_retry,
        on_preview,
        parent: QWidget | None = None,
        auto_request_thumbnails: bool = True,
        thumbnail_generation: int = 0,
        on_save=None,
    ):
        super().__init__(parent)
        self.setObjectName("MediaCard")
        self.setMinimumWidth(300)
        self.paths = paths
        self.media_id = str(media["media_id"])
        self.pixmap_cache = pixmap_cache
        self.on_open = on_open
        self.on_folder = on_folder
        self.on_retry = on_retry
        self.on_preview = on_preview
        self.on_save = on_save or (lambda _media_id: None)
        self._media = media
        self._blob_path: Path | None = None
        self._auto_request_thumbnails = bool(auto_request_thumbnails)
        self._thumbnail_generation = int(thumbnail_generation)
        self._thumbnail_request = None
        self._preview_label: QLabel | None = None
        self._zoom_badge: QLabel | None = None

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(11, 10, 11, 10)
        self._layout.setSpacing(7)
        self.update_media(media)

    def _clear(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
            elif item.layout():
                sublayout = item.layout()
                self._clear_sublayout(sublayout)
                sublayout.deleteLater()

    def _clear_sublayout(self, layout) -> None:
        while layout.count():
            child = layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
            elif child.layout():
                sublayout = child.layout()
                self._clear_sublayout(sublayout)
                sublayout.deleteLater()

    def update_media(self, media: dict[str, Any]) -> None:
        self._media = media
        self._clear()
        self._blob_path = None
        self._thumbnail_request = None
        self._preview_label = None
        self._zoom_badge = None

        rel = str(media.get("relative_path") or "")
        blob = (self.paths.media_dir / rel) if rel else None
        exists = bool(blob and blob.is_file())
        state = str(media.get("state") or "pending")
        if state == "downloaded" and not exists:
            state = "missing"
        kind = str(media.get("kind") or "file")

        top = QHBoxLayout()
        top.setSpacing(9)

        ext = Path(str(media.get("original_name") or "")).suffix.lstrip(".").upper()[:5]
        ext_text = ext or KIND_LABELS.get(kind, "FILE").upper()
        ext_badge = QLabel(ext_text, self)
        ext_badge.setObjectName(_EXTENSION_BADGES.get(ext, "ExtBadgeDefault"))
        ext_badge.setAlignment(Qt.AlignCenter)
        ext_badge.setFixedSize(46, 32)
        ext_badge.setTextFormat(Qt.PlainText)

        info_col = QVBoxLayout()
        info_col.setSpacing(2)
        name = infer_media_filename(media)
        size_val = media.get("size_bytes") or media.get("declared_size")
        size_str = _format_size(size_val)
        title_str = name + (f" • {size_str}" if size_str else "")
        title_lbl = QLabel(title_str, self)
        title_lbl.setObjectName("MediaTitle")
        title_lbl.setTextFormat(Qt.PlainText)
        title_lbl.setWordWrap(True)
        info_col.addWidget(title_lbl)

        sub_parts: list[str] = []
        if media.get("scope") == "quote":
            sub_parts.append("Đính kèm trích dẫn")
        err_code = str(media.get("last_error_code") or "")
        if err_code and state != "downloaded":
            sub_parts.append(ERROR_HINTS.get(err_code, f"Mã lỗi: {err_code}"))
        if sub_parts:
            sub_lbl = QLabel(" • ".join(sub_parts), self)
            sub_lbl.setObjectName("Muted")
            sub_lbl.setTextFormat(Qt.PlainText)
            sub_lbl.setWordWrap(True)
            info_col.addWidget(sub_lbl)

        status_badge = QLabel(STATE_LABELS.get(state, state), self)
        status_badge.setObjectName(STATE_BADGES.get(state, "BadgeNeutral"))
        status_badge.setAlignment(Qt.AlignCenter)
        status_badge.setTextFormat(Qt.PlainText)

        top.addWidget(ext_badge, 0, Qt.AlignTop)
        top.addLayout(info_col, 1)
        top.addWidget(status_badge, 0, Qt.AlignTop)
        self._layout.addLayout(top)

        if state == "downloaded" and exists and blob and kind in {"image", "sticker"}:
            max_w, max_h = (180, 180) if kind == "sticker" else (380, 260)
            self._blob_path = blob
            preview_lbl = QLabel("Đang tải ảnh…", self)
            preview_lbl.setObjectName("MediaThumbPlaceholder")
            preview_lbl.setFixedSize(max_w, max_h)
            preview_lbl.setAlignment(Qt.AlignCenter)
            preview_lbl.setCursor(Qt.PointingHandCursor)
            preview_lbl.setToolTip("Nhấn để phóng to ảnh")
            preview_lbl.installEventFilter(self)
            self._preview_label = preview_lbl
            zoom_badge = QLabel("Phóng to", preview_lbl)
            zoom_badge.setObjectName("MediaZoomBadge")
            zoom_badge.setAlignment(Qt.AlignCenter)
            zoom_badge.adjustSize()
            zoom_badge.move(max_w - zoom_badge.width() - 8, max_h - zoom_badge.height() - 8)
            zoom_badge.hide()
            self._zoom_badge = zoom_badge
            thumb = self.pixmap_cache.peek_scaled(blob, max_w, max_h, radius=8)
            if not thumb.isNull():
                preview_lbl.setPixmap(thumb)
                preview_lbl.setText("")
            else:

                def apply_thumbnail(pixmap: QPixmap, label: QLabel = preview_lbl) -> None:
                    if label is not self._preview_label:
                        return
                    if pixmap.isNull():
                        label.setText("Không tải được ảnh")
                    else:
                        label.setPixmap(pixmap)
                        label.setText("")

                self._thumbnail_request = lambda: self.pixmap_cache.request_scaled(
                    blob, max_w, max_h, apply_thumbnail, radius=8
                )
                if self._auto_request_thumbnails:
                    self.activate_thumbnails()
            self._layout.addWidget(preview_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        if state == "downloaded" and exists and blob:
            if kind in {"image", "sticker"}:
                zoom_btn = QPushButton("Xem lớn", self)
                zoom_btn.setObjectName("SmallAction")
                zoom_btn.setCursor(Qt.PointingHandCursor)
                zoom_btn.clicked.connect(lambda _=False, p=blob, m=media: self.on_preview(p, m))
                btn_row.addWidget(zoom_btn)
            download_btn = QPushButton("Tải", self)
            download_btn.setObjectName("Primary")
            download_btn.setCursor(Qt.PointingHandCursor)
            download_btn.setToolTip(f"Tải {name}")
            download_btn.clicked.connect(lambda _=False, mid=self.media_id: self.on_save(mid))
            btn_row.addWidget(download_btn)
        elif state in {"failed", "expired", "skipped_too_large", "missing"}:
            retry_btn = QPushButton("Thử lại tải", self)
            retry_btn.setObjectName("SmallAction")
            retry_btn.setCursor(Qt.PointingHandCursor)
            retry_btn.clicked.connect(lambda _=False, mid=self.media_id: self.on_retry(mid))
            btn_row.addWidget(retry_btn)

        if btn_row.count() > 0:
            btn_row.addStretch(1)
            self._layout.addLayout(btn_row)

    def deactivate(self) -> None:
        return

    def cleanup(self) -> None:
        self.deactivate()

    def activate_thumbnails(self) -> None:
        request = self._thumbnail_request
        if request is not None:
            self._thumbnail_request = None
            request()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._preview_label:
            if event.type() in {QEvent.Enter, QEvent.HoverEnter} and self._zoom_badge is not None:
                self._zoom_badge.show()
                self._zoom_badge.raise_()
                return True
            if event.type() in {QEvent.Leave, QEvent.HoverLeave} and self._zoom_badge is not None:
                self._zoom_badge.hide()
                return True
            if event.type() == QEvent.MouseButtonRelease and self._blob_path is not None:
                self.on_preview(self._blob_path, self._media)
                return True
        return super().eventFilter(watched, event)


class BubbleTextLabel(QLabel):
    """QLabel that sizes up to max_text_width before wrapping so short messages stay single-line."""

    def __init__(self, plain_text: str, max_text_width: int = 580, parent: QWidget | None = None):
        super().__init__(parent)
        self._plain_text = plain_text
        self._max_text_width = max_text_width
        self._metrics_cache: dict[tuple[Any, ...], int] = {}
        self.setWordWrap(True)
        self.setOpenExternalLinks(True)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)

    def _target_width(self) -> int:
        key = ("width", self.font().key())
        cached = self._metrics_cache.get(key)
        if cached is not None:
            return cached
        fm = self.fontMetrics()
        lines = self._plain_text.splitlines() or [""]
        natural_w = max((fm.horizontalAdvance(line) for line in lines), default=0) + 14
        width = min(self._max_text_width, max(24, natural_w))
        self._metrics_cache[key] = width
        return width

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        w = max(24, min(self._max_text_width, width))
        key = ("height", self.font().key(), w)
        cached = self._metrics_cache.get(key)
        if cached is not None:
            return cached
        fm = self.fontMetrics()
        rect = fm.boundingRect(QRect(0, 0, w, 100_000), Qt.TextWordWrap, self._plain_text)
        height = max(fm.height(), rect.height()) + 4
        self._metrics_cache[key] = height
        return height

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.FontChange:
            self._metrics_cache.clear()
            self.updateGeometry()

    def sizeHint(self) -> QSize:
        w = self._target_width()
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self) -> QSize:
        fm = self.fontMetrics()
        w = min(140, self._target_width())
        return QSize(w, fm.height() + 4)


class MessageCardWidget(QFrame):
    def __init__(
        self,
        paths: Any,
        message: dict[str, Any],
        media_items: list[dict[str, Any]],
        pixmap_cache: _PixmapCache,
        show_header: bool,
        is_unread_highlight: bool,
        theme: str,
        on_open,
        on_folder,
        on_retry,
        on_preview,
        parent: QWidget | None = None,
        auto_request_thumbnails: bool = True,
        thumbnail_generation: int = 0,
        on_save=None,
        on_reply=None,
        on_add_sticker=None,
    ):
        super().__init__(parent)
        self.paths = paths
        self.pixmap_cache = pixmap_cache
        self.message_id = str(message["message_id"])
        self._message = message
        self._theme = theme
        self._show_header = bool(show_header) and not _message_is_self(message)
        self._is_unread_highlight = bool(is_unread_highlight) and not _message_is_self(message)
        self._auto_request_thumbnails = bool(auto_request_thumbnails)
        self._thumbnail_generation = int(thumbnail_generation)
        self._on_open = on_open
        self._on_folder = on_folder
        self._on_retry = on_retry
        self._on_preview = on_preview
        self._on_save = on_save or (lambda _media_id: None)
        self._on_reply = on_reply
        self._on_add_sticker = on_add_sticker or (lambda _payload: None)
        self._interaction_handler = None
        self._quote_thumbnail_request = None
        self.media_widgets: dict[str, Any] = {}
        self.media_grids: list[MediaGridWidget] = []
        self._media_items: list[dict[str, Any]] = []
        self.recall_banner: QFrame | None = None
        self.recall_text: QLabel | None = None
        self.reactions_host: QWidget | None = None
        self.reactions_layout: QHBoxLayout | None = None
        self.read_dot: QLabel | None = None
        self.read_tag: QLabel | None = None
        self.read_state_lbl: QLabel | None = None
        self.delivery_state_lbl: QLabel | None = None
        self._footer: QHBoxLayout | None = None

        self.setProperty("searchHighlight", False)
        self._highlight_timer = QTimer(self)
        self._highlight_timer.setSingleShot(True)
        self._highlight_timer.setInterval(1600)
        self._highlight_timer.timeout.connect(self._clear_highlight)

        self._apply_card_style_name(bool(message.get("is_recalled")), self._is_unread_highlight, repolish=False)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Maximum)
        self.setMinimumWidth(120)
        self.setMaximumWidth(660)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(14, 10, 14, 10)
        self._layout.setSpacing(6)
        self._populate(message, media_items)

    def flash_highlight(self, duration_ms: int = 1600) -> None:
        self._highlight_timer.stop()
        self._highlight_timer.setInterval(max(100, int(duration_ms)))
        self.setProperty("searchHighlight", True)
        if self.parentWidget() is not None:
            self.style().unpolish(self)
            self.style().polish(self)
        self.update()
        self._highlight_timer.start()

    def _clear_highlight(self) -> None:
        if not self.property("searchHighlight"):
            return
        self.setProperty("searchHighlight", False)
        if self.parentWidget() is not None:
            self.style().unpolish(self)
            self.style().polish(self)
        self.update()

    @staticmethod
    def _clear_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                MessageCardWidget._clear_layout(item.layout())
                item.layout().deleteLater()

    def deactivate_media(self) -> None:
        self._quote_thumbnail_request = None
        for widget in self.media_widgets.values():
            deactivate = getattr(widget, "deactivate", None)
            if callable(deactivate):
                deactivate()
        for grid in self.media_grids:
            grid.deactivate()

    def destroy_media(self) -> None:
        self._highlight_timer.stop()
        self._quote_thumbnail_request = None
        for widget in self.media_widgets.values():
            cleanup = getattr(widget, "cleanup", None)
            if callable(cleanup):
                cleanup()
        for grid in self.media_grids:
            grid.cleanup()

    def update_message(self, message: dict[str, Any], media_items: list[dict[str, Any]] | None = None) -> None:
        self.message_id = str(message["message_id"])
        self._populate(message, list(self._media_items if media_items is None else media_items))

    def update_media(self, media_items: list[dict[str, Any]]) -> None:
        self._populate(self._message, media_items)

    def _zalo_sticker_ids(self, media: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
        def _int(value: Any) -> int | None:
            try:
                return int(str(value).strip())
            except (TypeError, ValueError):
                return None

        def _ids(mapping: Any) -> tuple[int | None, int | None, int | None]:
            if not isinstance(mapping, dict):
                return (None, None, None)
            sticker_id = _int(
                mapping.get("stickerId")
                or mapping.get("sticker_id")
                or mapping.get("eid")
                or mapping.get("id")
            )
            cate_id = _int(
                mapping.get("cateId")
                or mapping.get("catId")
                or mapping.get("cate_id")
                or mapping.get("cid")
            )
            sticker_type = _int(mapping.get("type") or mapping.get("stickerType")) or 1
            return sticker_id, cate_id, sticker_type

        for key in ("metadata", "meta", "sticker", "extra"):
            ids = _ids(media.get(key))
            if ids[0] is not None and ids[1] is not None:
                return ids
        ids = _ids(media)
        if ids[0] is not None and ids[1] is not None:
            return ids
        urls: list[str] = []
        for key in ("url", "src"):
            value = media.get(key)
            if isinstance(value, str) and value:
                urls.append(value)
        candidates = media.get("candidates")
        if isinstance(candidates, (list, tuple)):
            for candidate in candidates:
                if isinstance(candidate, dict):
                    urls.extend(str(candidate.get(k)) for k in ("url", "src") if candidate.get(k))
                elif isinstance(candidate, str):
                    urls.append(candidate)
        for url in urls:
            eid = re.search(r"[?&](?:eid|stickerId)=(\d+)", url)
            cid = re.search(r"[?&](?:cid|cateId)=(\d+)", url)
            if eid and cid:
                return int(eid.group(1)), int(cid.group(1)), 1
        return (None, None, None)

    def _sticker_import_payload(self) -> dict[str, Any] | None:
        message_kind = str(self._message.get("kind") or "")
        media: dict[str, Any] | None = None
        for item in self._media_items:
            if str(item.get("kind") or "") == "sticker":
                media = item
                break
            if media is None and message_kind == "sticker":
                media = item
        if media is None:
            media = next(
                (
                    item
                    for item in self._media_items
                    if all(value is not None for value in self._zalo_sticker_ids(item)[:2])
                ),
                None,
            )
        if media is None:
            media = next((item for item in self._media_items if _is_sticker_photo(item)), None)
        if media is None:
            return None
        sticker_id, cate_id, sticker_type = self._zalo_sticker_ids(media)
        if (
            message_kind != "sticker"
            and str(media.get("kind") or "") != "sticker"
            and (sticker_id is None or cate_id is None)
            and not _is_sticker_photo(media)
        ):
            return None
        if str(media.get("state") or "") != "downloaded":
            return None
        relative = str(media.get("relative_path") or "")
        if not relative:
            return None
        path = self.paths.media_dir / relative
        if not path.is_file():
            return None
        return {
            "path": str(path),
            "original_name": str(media.get("original_name") or path.name),
            "zalo_id": sticker_id,
            "zalo_cate_id": cate_id,
            "zalo_type": sticker_type,
        }

    def trigger_reply(self) -> None:
        if self._on_reply is None:
            return
        quote = self._message.get("quote")
        text = str(self._message.get("text") or "")
        if not text and isinstance(quote, dict):
            text = str(quote.get("text") or quote.get("title") or "[Tệp đính kèm]")
        self._on_reply(
            {
                "messageId": self.message_id,
                "cliMsgId": self._message.get("cli_msg_id"),
                "senderId": self._message.get("sender_id"),
                "senderName": self._message.get("sender_name") or "Người gửi",
                "text": " ".join(text.split())[:260],
                "kind": self._message.get("kind") or "text",
            }
        )

    def _show_context_menu(self, position: QPoint) -> None:
        if self._on_reply is None:
            return
        menu = QMenu(self)
        reply_action = menu.addAction("Trả lời")
        reaction_menu = None
        reaction_actions: list[tuple[QAction, str]] = []
        remove_reaction_action = None
        undo_action = None
        delete_action = None
        forward_action = None
        handler = getattr(self, "_interaction_handler", None)
        if handler is not None:
            reaction_menu = menu.addMenu("Thả cảm xúc")
            for label, icon in ZALO_REACTION_OPTIONS:
                action = reaction_menu.addAction(label)
                action.setData(icon)
                reaction_actions.append((action, icon))
            remove_reaction_action = reaction_menu.addAction("Gỡ cảm xúc")
            undo_action = menu.addAction("Thu hồi")
            undo_action.setEnabled(_message_is_self(self._message))
            delete_action = menu.addAction("Xóa chỉ mình tôi")
            forward_action = menu.addAction("Chuyển tiếp…")
        sticker_payload = self._sticker_import_payload()
        sticker_action = None
        if sticker_payload is not None:
            sticker_action = menu.addAction("Thêm vào sticker của AI…")
        chosen = self._exec_context_menu(menu, self.mapToGlobal(position))
        if handler is not None and chosen is not None:
            payload = self._interaction_payload()
            if chosen is remove_reaction_action:
                handler("react.remove", payload)
            elif chosen is undo_action:
                handler("message.undo", payload)
            elif chosen is delete_action:
                handler("message.delete", payload)
            elif chosen is forward_action:
                handler("message.forward", payload)
            else:
                for action, icon in reaction_actions:
                    if chosen is action:
                        handler("react.add", {**payload, "icon": icon})
                        break
        if sticker_action is not None and chosen is sticker_action:
            self._on_add_sticker(dict(sticker_payload))
        if chosen is reply_action:
            self.trigger_reply()

    def _interaction_payload(self) -> dict[str, Any]:
        message = self._message or {}
        return {
            "threadId": str(message.get("thread_id") or ""),
            "threadKind": str(message.get("thread_kind") or ""),
            "messageId": str(self.message_id),
            "cliMsgId": str(message.get("cli_msg_id") or ""),
            "senderId": str(message.get("sender_id") or ""),
            "senderName": str(message.get("sender_name") or ""),
            "text": str(message.get("text") or ""),
            "isSelf": _message_is_self(message),
            "ts": int(message.get("server_ts_ms") or 0),
        }

    def _exec_context_menu(self, menu: QMenu, position: QPoint):
        return menu.exec(position)

    def _populate(self, message: dict[str, Any], media_items: list[dict[str, Any]]) -> None:
        self.destroy_media()
        self._clear_layout(self._layout)
        self._message = message
        self._media_items = list(media_items)
        self._quote_thumbnail_request = None
        self.media_widgets = {}
        self.media_grids = []
        self.recall_banner = None
        self.recall_text = None
        self.reactions_host = None
        self.reactions_layout = None
        self.read_dot = None
        self.read_tag = None
        self.read_state_lbl = None
        self.delivery_state_lbl = None
        self._footer = None
        is_self = _message_is_self(message)
        self._show_header = self._show_header and not is_self
        self._is_unread_highlight = self._is_unread_highlight and not is_self
        is_recalled = bool(message.get("is_recalled"))
        self._apply_card_style_name(is_recalled, self._is_unread_highlight, repolish=False)
        p = get_palette(self._theme)

        ts_ms = message.get("server_ts_ms") or message.get("received_at_ms")
        time_short = _format_time_short(ts_ms)
        time_full = _format_time_full(ts_ms)
        sender_id = str(message.get("sender_id") or "")
        sender_name = str(message.get("sender_name") or sender_id or "Người gửi")

        if self._show_header:
            sender_fg, _ = _color_for_seed(sender_id or sender_name)
            sender_lbl = QLabel(sender_name, self)
            sender_lbl.setObjectName("MsgSender")
            sender_lbl.setTextFormat(Qt.PlainText)
            palette = sender_lbl.palette()
            palette.setColor(sender_lbl.foregroundRole(), QColor(sender_fg))
            sender_lbl.setPalette(palette)
            self._layout.addWidget(sender_lbl)

        self._sync_recall_banner(message)

        quote_thumb_media: dict[str, Any] | None = None
        rendered_media_items: list[dict[str, Any]] = []
        for item in media_items:
            rel = str(item.get("relative_path") or "")
            blob = (self.paths.media_dir / rel) if rel else None
            if (
                quote_thumb_media is None
                and item.get("scope") == "quote"
                and item.get("state") == "downloaded"
                and item.get("kind") in {"image", "sticker"}
                and blob
                and blob.is_file()
            ):
                quote_thumb_media = item
            else:
                rendered_media_items.append(item)

        quote = message.get("quote")
        if isinstance(quote, dict):
            quote_box = QFrame(self)
            quote_box.setObjectName("QuoteBox")
            q_outer = QHBoxLayout(quote_box)
            q_outer.setContentsMargins(10, 7, 10, 7)
            q_outer.setSpacing(9)

            if quote_thumb_media is not None:
                q_blob = self.paths.media_dir / str(quote_thumb_media["relative_path"])
                q_img_lbl = QLabel(quote_box)
                q_img_lbl.setObjectName("QuoteThumbPlaceholder")
                q_img_lbl.setFixedSize(38, 38)
                q_img_lbl.setAlignment(Qt.AlignCenter)
                q_thumb = self.pixmap_cache.peek_scaled(q_blob, 38, 38, radius=6)
                if not q_thumb.isNull():
                    q_img_lbl.setObjectName("QuoteThumb")
                    q_img_lbl.setPixmap(q_thumb)
                else:

                    def apply_quote_thumbnail(pixmap: QPixmap, label: QLabel = q_img_lbl) -> None:
                        if pixmap.isNull():
                            return
                        label.setObjectName("QuoteThumb")
                        label.setPixmap(pixmap)

                    self._quote_thumbnail_request = lambda: self.pixmap_cache.request_scaled(
                        q_blob, 38, 38, apply_quote_thumbnail, radius=6
                    )
                    if self._auto_request_thumbnails:
                        self.activate_thumbnails()
                q_outer.addWidget(q_img_lbl, 0, Qt.AlignVCenter)

            q_layout = QVBoxLayout()
            q_layout.setSpacing(2)
            q_sender = str(quote.get("senderName") or quote.get("senderId") or "Tin nhắn được trích dẫn")
            q_sender_lbl = QLabel(q_sender, quote_box)
            q_sender_lbl.setObjectName("QuoteSender")
            q_sender_lbl.setTextFormat(Qt.PlainText)
            default_q = "[Hình ảnh]" if quote_thumb_media is not None else "[Tệp đính kèm]"
            q_text = str(quote.get("text") or quote.get("title") or default_q)
            q_text_lbl = BubbleTextLabel(" ".join(q_text.split())[:260], max_text_width=520, parent=quote_box)
            q_text_lbl.setTextFormat(Qt.PlainText)
            q_text_lbl.setText(q_text_lbl._plain_text)
            q_text_lbl.setObjectName("Muted")
            q_layout.addWidget(q_sender_lbl)
            q_layout.addWidget(q_text_lbl)
            q_outer.addLayout(q_layout, 1)
            self._layout.addWidget(quote_box)

        msg_text = str(message.get("text") or "")
        if msg_text:
            is_rich, formatted = _format_message_text(
                msg_text,
                message.get("mentions"),
                p.get("mention_color", "#38BDF8" if self._theme == "dark" else "#0068FF"),
            )
            text_lbl = BubbleTextLabel(msg_text, max_text_width=580, parent=self)
            text_lbl.setObjectName("MsgText")
            text_lbl.setTextFormat(Qt.RichText if is_rich else Qt.PlainText)
            text_lbl.setText(formatted)
            self._layout.addWidget(text_lbl)
        elif not quote and not media_items:
            fallback_text = (
                "Nội dung gốc chưa kịp được ghi nhận trước khi thu hồi."
                if is_recalled
                else f"[{KIND_LABELS.get(str(message.get('kind') or ''), 'Tin nhắn không có văn bản')}]"
            )
            empty_lbl = QLabel(fallback_text, self)
            empty_lbl.setObjectName("Muted")
            self._layout.addWidget(empty_lbl)

        index = 0
        while index < len(rendered_media_items):
            media = rendered_media_items[index]
            kind = str(media.get("kind") or "file")
            rel = str(media.get("relative_path") or "")
            blob = (self.paths.media_dir / rel) if rel else None
            downloaded = bool(blob and blob.is_file() and media.get("state") == "downloaded")
            if kind in {"image", "sticker"} and media.get("scope") != "quote":
                image_group: list[dict[str, Any]] = []
                while index < len(rendered_media_items):
                    candidate = rendered_media_items[index]
                    if str(candidate.get("kind") or "") not in {"image", "sticker"} or candidate.get("scope") == "quote":
                        break
                    if _is_sticker_photo(candidate):
                        candidate = {**candidate, "kind": "sticker"}
                    image_group.append(candidate)
                    index += 1
                grid = MediaGridWidget(
                    self.paths,
                    image_group,
                    self.pixmap_cache,
                    self._on_save,
                    self._on_retry,
                    self._on_preview,
                    self,
                    auto_request_thumbnails=self._auto_request_thumbnails,
                )
                self.media_grids.append(grid)
                self.media_widgets.update(grid.tiles)
                self._layout.addWidget(grid)
                continue
            detected_mime = str(media.get("detected_mime") or "").lower()
            if kind == "video" and downloaded and blob is not None and not detected_mime.startswith("image/"):
                player = VideoPlayerWidget(self.paths, media, self.pixmap_cache, self._on_save, self)
                self.media_widgets[str(media["media_id"])] = player
                self._layout.addWidget(player)
            else:
                card = MediaCardWidget(
                    self.paths,
                    media,
                    self.pixmap_cache,
                    self._on_open,
                    self._on_folder,
                    self._on_retry,
                    self._on_preview,
                    parent=self,
                    auto_request_thumbnails=self._auto_request_thumbnails,
                    thumbnail_generation=self._thumbnail_generation,
                    on_save=self._on_save,
                )
                self.media_widgets[str(media["media_id"])] = card
                self._layout.addWidget(card)
            index += 1

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(7)
        self._footer = footer
        self._layout.addLayout(footer)
        time_lbl = QLabel(time_short, self)
        time_lbl.setObjectName("MsgTime")
        time_lbl.setToolTip(time_full)
        footer.addWidget(time_lbl, 0, Qt.AlignVCenter)

        self.read_state_lbl = QLabel("Đã đọc", self)
        self.read_state_lbl.setObjectName("MsgReadState")
        footer.addWidget(self.read_state_lbl, 0, Qt.AlignVCenter)
        if is_self:
            self.read_state_lbl.hide()
            if str(message.get("client_request_id") or "").startswith("ai:"):
                ai_tag = QLabel("AI", self)
                ai_tag.setObjectName("MsgAiTag")
                ai_tag.setToolTip("Tin nhắn do Trợ lý AI tự động trả lời")
                footer.addWidget(ai_tag, 0, Qt.AlignVCenter)
            self.delivery_state_lbl = QLabel(self)
            self.delivery_state_lbl.setObjectName("MsgDeliveryState")
            footer.addWidget(self.delivery_state_lbl, 0, Qt.AlignVCenter)
        self._sync_read_indicator(bool(message.get("is_read", 1)), self._is_unread_highlight)
        if is_self:
            self._sync_delivery_indicator()

        footer.addStretch(1)
        self.update_reactions(message.get("reactions") or [])

    def deactivate_thumbnails(self) -> None:
        for widget in self.media_widgets.values():
            deactivate = getattr(widget, "deactivate", None)
            if callable(deactivate):
                deactivate()
        for grid in self.media_grids:
            grid.deactivate()

    def activate_thumbnails(self) -> None:
        request = self._quote_thumbnail_request
        if request is not None:
            self._quote_thumbnail_request = None
            request()
        grid_media_ids = {str(media["media_id"]) for grid in self.media_grids for media in grid._items}
        for grid in self.media_grids:
            grid.activate_thumbnails()
        for media_id, widget in self.media_widgets.items():
            if media_id not in grid_media_ids:
                widget.activate_thumbnails()

    def _apply_card_style_name(
        self, is_recalled: bool, is_unread_highlight: bool, *, repolish: bool = True
    ) -> None:
        if _message_is_self(self._message):
            object_name = "MessageCardSelf"
        else:
            object_name = "MessageCardRecalled" if is_recalled else "MessageCardUnread" if is_unread_highlight else "MessageCard"
        self.setProperty("recalled", bool(is_recalled))
        self.setProperty("deliveryStatus", str(self._message.get("delivery_status") or "sent"))
        if self.objectName() != object_name:
            self.setObjectName(object_name)
            if repolish and self.parentWidget() is not None:
                self.style().unpolish(self)
                self.style().polish(self)

    def _sync_delivery_indicator(self) -> None:
        if self.delivery_state_lbl is None:
            return
        status = str(self._message.get("delivery_status") or "sent").strip().lower()
        labels = {
            "sending": "Đang gửi…",
            "queued": "Chờ gửi",
            "pending": "Chờ gửi",
            "sent": "Đã gửi",
            "delivered": "Đã nhận",
            "read": "Đã xem",
            "failed": "Gửi thất bại",
            "cancelled": "Đã hủy",
        }
        self.delivery_state_lbl.setText(labels.get(status, "Đã gửi"))
        self.delivery_state_lbl.setProperty("status", status)
        if self.delivery_state_lbl.parentWidget() is not None:
            self.style().unpolish(self.delivery_state_lbl)
            self.style().polish(self.delivery_state_lbl)
        ids = [str(self._message.get(key)) for key in ("cli_msg_id", "client_request_id") if self._message.get(key)]
        self.delivery_state_lbl.setToolTip(" • ".join(ids))

    def set_delivery_status(self, status: str) -> None:
        self._message["delivery_status"] = status
        self._apply_card_style_name(bool(self._message.get("is_recalled")), self._is_unread_highlight)
        self._sync_delivery_indicator()

    def _sync_read_indicator(self, is_read: bool, highlight_new: bool) -> None:
        if _message_is_self(self._message):
            if self.read_dot is not None:
                self.read_dot.hide()
            if self.read_tag is not None:
                self.read_tag.hide()
            if self.read_state_lbl is not None:
                self.read_state_lbl.hide()
            self._sync_delivery_indicator()
            return
        if not is_read:
            if self.read_dot is None:
                self.read_dot = QLabel(self)
                self.read_dot.setObjectName("UnreadDotLabel")
                self.read_dot.setToolTip("Tin nhắn chưa đọc")
                self._footer.insertWidget(1, self.read_dot, 0, Qt.AlignVCenter)
            if self.read_tag is None:
                self.read_tag = QLabel(self)
                self.read_tag.setObjectName("UnreadMsgTag")
                self._footer.insertWidget(2, self.read_tag, 0, Qt.AlignVCenter)
            self.read_dot.setVisible(True)
            self.read_tag.setVisible(True)
            self.read_tag.setText("Chưa đọc")
            self.read_state_lbl.hide()
        else:
            if self.read_dot is not None:
                self.read_dot.hide()
            if self.read_tag is not None:
                self.read_tag.hide()
            self.read_state_lbl.setText("• Đã đọc")
            self.read_state_lbl.show()

    def set_read_state(self, is_read: bool, highlight_new: bool = False) -> None:
        self._message["is_read"] = 1 if is_read else 0
        self._is_unread_highlight = highlight_new or (not is_read)
        self._apply_card_style_name(bool(self._message.get("is_recalled")), self._is_unread_highlight)
        self._sync_read_indicator(is_read, highlight_new)

    def update_reactions(self, reactions: list[dict[str, Any]]) -> None:
        if not reactions:
            if self.reactions_host is not None:
                self.reactions_host.hide()
            return
        if self.reactions_host is None:
            self.reactions_host = QWidget(self)
            self.reactions_layout = QHBoxLayout(self.reactions_host)
            self.reactions_layout.setContentsMargins(0, 0, 0, 0)
            self.reactions_layout.setSpacing(4)
            self._footer.insertWidget(max(0, self._footer.count() - 1), self.reactions_host, 0, Qt.AlignVCenter)
        while self.reactions_layout.count():
            item = self.reactions_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        for item in reactions[:6]:
            icon_text = str(item.get("icon") or "").strip()
            count = int(item.get("count") or 0)
            if not icon_text or count <= 0:
                continue
            pill_text = f"{icon_text} {count}" if count > 1 else f"{icon_text} 1"
            pill = QLabel(pill_text, self.reactions_host)
            pill.setObjectName("ReactionPill")
            pill.setTextFormat(Qt.PlainText)
            self.reactions_layout.addWidget(pill)
        self.reactions_host.setVisible(self.reactions_layout.count() > 0)

    def _ensure_recall_banner(self) -> None:
        if self.recall_banner is not None:
            return
        self.recall_banner = QFrame(self)
        self.recall_banner.setObjectName("RecallBanner")
        recall_layout = QHBoxLayout(self.recall_banner)
        recall_layout.setContentsMargins(9, 5, 9, 5)
        recall_layout.setSpacing(7)
        recall_icon = QLabel(self.recall_banner)
        recall_icon.setPixmap(render_icon("recall", "#D97706", size=14).pixmap(14, 14))
        self.recall_text = QLabel(self.recall_banner)
        self.recall_text.setObjectName("MsgRecallText")
        self.recall_text.setWordWrap(True)
        recall_layout.addWidget(recall_icon)
        recall_layout.addWidget(self.recall_text, 1)
        insert_at = 0
        if self._layout.count():
            first_widget = self._layout.itemAt(0).widget()
            if first_widget is not None and first_widget.objectName() == "MsgSender":
                insert_at = 1
        self._layout.insertWidget(insert_at, self.recall_banner)

    def _sync_recall_banner(self, message: dict[str, Any]) -> None:
        is_recalled = bool(message.get("is_recalled"))
        if not is_recalled:
            if self.recall_banner is not None:
                self.recall_banner.hide()
            return
        self._ensure_recall_banner()
        self.recall_banner.show()
        recalled_at = _format_time_full(message.get("recalled_at_ms"))
        suffix = f" lúc {recalled_at}" if recalled_at else ""
        self.recall_text.setText(f"Tin nhắn đã bị thu hồi/xóa{suffix} • Nội dung gốc vẫn được giữ bên dưới")

    def mark_recalled(self, message: dict[str, Any]) -> None:
        self._message = message
        self._apply_card_style_name(True, self._is_unread_highlight)
        self._sync_recall_banner(message)


class MessageRowWidget(QWidget):
    """Zalo-style message row with incoming avatar gutter on the left, self bubbles on the right, and hover quick-actions."""

    def __init__(
        self,
        paths: Any,
        message: dict[str, Any],
        card: MessageCardWidget,
        show_header: bool,
        theme: str,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.paths = paths
        self.card = card
        self.is_self = _message_is_self(message)
        self.show_header = bool(show_header) and not self.is_self
        self._message = message
        self._theme = theme
        self.avatar_widget: AvatarWidget | None = None
        self._gutter_widget: QWidget | None = None
        self._quick_bar: QFrame | None = None

        row = QHBoxLayout(self)
        left_margin = 44 if self.is_self else (0 if self.show_header else 44)
        row.setContentsMargins(left_margin, 10 if self.show_header else 4, 0, 0)
        row.setSpacing(10 if self.show_header else 0)

        if self.is_self:
            row.addStretch(1)
            row.addWidget(card, 0, Qt.AlignTop | Qt.AlignRight)
        else:
            if self.show_header:
                self.avatar_widget = AvatarWidget(34, self)
                self.update_avatar(message, theme)
                self._gutter_widget = self.avatar_widget
                row.addWidget(self.avatar_widget, 0, Qt.AlignTop)

            row.addWidget(card, 0, Qt.AlignTop | Qt.AlignLeft)
            row.addStretch(1)

    def _ensure_quick_bar(self) -> QFrame | None:
        if self.card._on_reply is None:
            return None
        if self._quick_bar is None:
            bar = QFrame(self)
            bar.setObjectName("RowQuickActions")
            layout = QHBoxLayout(bar)
            layout.setContentsMargins(4, 2, 4, 2)
            layout.setSpacing(2)

            reply_btn = QPushButton("Trả lời", bar)
            reply_btn.setObjectName("RowQuickBtn")
            reply_btn.setCursor(Qt.PointingHandCursor)
            reply_btn.setToolTip("Trả lời tin nhắn này")
            reply_btn.clicked.connect(self.card.trigger_reply)
            layout.addWidget(reply_btn)

            sticker_payload = self.card._sticker_import_payload()
            if sticker_payload is not None:
                sticker_btn = QPushButton("+ Sticker", bar)
                sticker_btn.setObjectName("RowQuickBtn")
                sticker_btn.setCursor(Qt.PointingHandCursor)
                sticker_btn.setToolTip("Thêm vào bộ sticker của AI")
                sticker_btn.clicked.connect(
                    lambda _c=False: self.card._on_add_sticker(dict(self.card._sticker_import_payload() or {}))
                )
                layout.addWidget(sticker_btn)

            shadow = QGraphicsDropShadowEffect(bar)
            shadow.setBlurRadius(12)
            shadow.setOffset(0, 2)
            shadow.setColor(QColor(0, 0, 0, 24))
            bar.setGraphicsEffect(shadow)
            self._quick_bar = bar
        return self._quick_bar

    def _position_quick_bar(self) -> None:
        if self._quick_bar is None or not self._quick_bar.isVisible():
            return
        self._quick_bar.adjustSize()
        card_geo = self.card.geometry()
        y = max(2, card_geo.top() + 4)
        if self.is_self:
            x = max(4, card_geo.left() - self._quick_bar.width() - 8)
        else:
            x = min(max(4, self.width() - self._quick_bar.width() - 4), card_geo.right() + 8)
        self._quick_bar.move(x, y)
        self._quick_bar.raise_()

    def enterEvent(self, event) -> None:
        bar = self._ensure_quick_bar()
        if bar is not None:
            bar.show()
            self._position_quick_bar()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._quick_bar is not None:
            self._quick_bar.hide()
        super().leaveEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_quick_bar()

    def set_show_header(self, show_header: bool) -> None:
        if self.is_self:
            return
        if self.show_header == show_header:
            return
        self.show_header = show_header
        layout = self.layout()
        if self._gutter_widget is not None:
            self._gutter_widget.hide()
            layout.removeWidget(self._gutter_widget)
            self._gutter_widget.deleteLater()
        self._gutter_widget = None
        self.avatar_widget = None
        margins = layout.contentsMargins()
        layout.setContentsMargins(0 if show_header else 44, margins.top(), margins.right(), margins.bottom())
        layout.setSpacing(10 if show_header else 0)
        if show_header:
            self.avatar_widget = AvatarWidget(34, self)
            self.update_avatar(self._message, self._theme)
            self._gutter_widget = self.avatar_widget
            layout.insertWidget(0, self.avatar_widget, 0, Qt.AlignTop)

    def set_group_spacing(self, pixels: int) -> None:
        layout = self.layout()
        margins = layout.contentsMargins()
        layout.setContentsMargins(margins.left(), max(0, int(pixels)), margins.right(), margins.bottom())

    def update_avatar(self, message: dict[str, Any], theme: str) -> None:
        self._message = message
        self._theme = theme
        if self.is_self or not self.avatar_widget:
            return
        p = get_palette(theme)
        sender_id = str(message.get("sender_id") or "")
        sender_name = str(message.get("sender_name") or sender_id or "Người gửi")
        rel = str(message.get("sender_avatar_path") or "")
        av_path = (self.paths.media_dir / rel) if rel else None
        _call_method(
            self.avatar_widget,
            "set_identity",
            sender_name,
            sender_id or sender_name,
            avatar_path=av_path,
            is_admin=bool(message.get("sender_is_admin")),
            badge_bg=p.get("bg_canvas", "#F3F6FB"),
        )


class ChatView(QWidget):
    openMedia = Signal(str)
    openFolder = Signal(str)
    saveMedia = Signal(str)
    retryMedia = Signal(str)
    replyRequested = Signal(object)
    sendMessage = Signal(object)
    reactRequested = Signal(object)
    undoRequested = Signal(object)
    deleteRequested = Signal(object)
    forwardRequested = Signal(object)
    conversationActionRequested = Signal(object)
    typingPingRequested = Signal(str)
    seenPingRequested = Signal(str)
    stickerSearchRequested = Signal(str)
    stickerCategoryRequested = Signal(str)
    stickerDiscoveryRequested = Signal(str)
    stickerImportRequested = Signal(dict)
    readStateChanged = Signal()
    aiToggleRequested = Signal(str, bool)
    aiSettingsRequested = Signal(str)
    aiStreamStopRequested = Signal(str)
    backfillRequested = Signal(str, str)
    boardRequested = Signal(str)
    membersRequested = Signal(str)
    exportConversationRequested = Signal(str)

    def __init__(
        self,
        paths: Any,
        storage: Storage,
        account_id: str,
        parent: QWidget | None = None,
        sticker_service: Any | None = None,
        suppress_initial_selection: bool = False,
    ):
        super().__init__(parent)
        self.setObjectName("ChatViewRoot")
        self.paths = paths
        self.storage = storage
        self._suppress_initial_selection = suppress_initial_selection
        self.account_id = account_id
        self.sticker_service = sticker_service
        self._theme = ""
        self.current_thread: str | None = None
        self._current_conversation: dict[str, Any] | None = None
        self._conversations: list[dict[str, Any]] = []
        self._filtered_thread_count = 0
        self._page_shown = False

        self._thread_filter = "all"  # all | unread | recalled | group | user
        self._conversation_state_filter = "all"
        self._thread_search = ""
        self._recalled_only = False
        self._msg_search = ""
        self._ai_commands_hint = "/hỏi, /ask"
        self._ai_busy_threads: dict[str, str] = {}
        self._ai_anim_step = 0
        self._backfill_thread_id: str | None = None
        self._backfill_mode = ""
        self._backfill_active = False
        self._backfill_status = ""
        self._backfill_error = False
        self._message_limit = INITIAL_PAGE_SIZE
        self._context_thread_id: str | None = None
        self._search_collapsed_rail = False

        self._pixmap_cache = _PixmapCache()
        self._thread_data_cache: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        self._last_refresh_data_version: Any = None
        self._last_refresh_scope: tuple[Any, ...] | None = None
        self._rendered_thread_version: Any = None
        self._rendered_messages: list[dict[str, Any]] = []
        self._pending_prepend_messages: list[dict[str, Any]] = []
        self._pending_prepend_media: dict[str, list[dict[str, Any]]] = {}
        self._prepend_generation = 0
        self._message_generation = 0
        self._loading_initial = False
        self._loading_context: tuple[str, tuple[bool, str]] | None = None
        self._loading_thread_version: Any = None
        self._loading_scroll_bottom = False
        self._pending_unread_scroll = False
        self._pending_reveal_message_id: str | None = None
        self._has_more_messages = False
        self._oldest_cursor: tuple[int, int, str] | None = None
        self._loading_older = False
        self._older_distance_from_bottom = 0
        self._older_anchor: tuple[QWidget, int, int, int] | None = None
        self._prepend_anchor: tuple[QWidget, int, int, int] | None = None
        self._load_more_btn: QPushButton | None = None
        self._message_cards: dict[str, MessageCardWidget] = {}
        self._message_rows: dict[str, MessageRowWidget] = {}
        self._media_cards: dict[str, MediaCardWidget] = {}
        self._rendered_thread: str | None = None
        self._rendered_filter: tuple[bool, str, int] | None = None
        self._rendered_signature: list[tuple[Any, ...]] = []
        self._session_unread_ids: set[str] = set()
        self._unread_divider_shown = False
        self._unread_divider_widget: QLabel | None = None
        self._first_unread_row: MessageRowWidget | None = None
        self._last_date_key: str | None = None
        self._last_sender_id: str | None = None
        self._last_message_self = False
        self._last_msg_ts: int | None = None
        self._pending_scroll_mode: str | None = None
        self._saved_scroll_val: int = 0
        self._saved_dist_from_bottom: int = 0
        self._scroll_value: int = 0
        self._page_stash: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        self._stash_host: QWidget | None = None
        self._prefetch_pending: dict[tuple[Any, ...], int] = {}
        self._prefetch_generation = 0

        self._auto_read_timer = QTimer(self)
        self._auto_read_timer.setSingleShot(True)
        self._auto_read_timer.setInterval(750)
        self._auto_read_timer.timeout.connect(self._mark_current_if_active)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(self._on_thread_search_debounced)

        self._msg_search_timer = QTimer(self)
        self._msg_search_timer.setSingleShot(True)
        self._msg_search_timer.setInterval(180)
        self._msg_search_timer.timeout.connect(self._on_msg_search_debounced)

        self._prepend_timer = QTimer(self)
        self._prepend_timer.setSingleShot(True)
        self._prepend_timer.timeout.connect(self._prepend_next_chunk)

        self._thumbnail_timer = QTimer(self)
        self._thumbnail_timer.setSingleShot(True)
        self._thumbnail_timer.setInterval(40)
        self._thumbnail_timer.timeout.connect(self._activate_visible_thumbnails)

        self._ai_anim_timer = QTimer(self)
        self._ai_anim_timer.setInterval(450)
        self._ai_anim_timer.timeout.connect(self._tick_ai_typing_animation)

        self._load_pool = QThreadPool(self)
        self._load_pool.setMaxThreadCount(2)
        self._load_result = _MessageLoadResult(self)
        self._load_result.ready.connect(self._on_message_page_loaded)
        self._load_result.failed.connect(self._on_message_page_failed)
        self._context_result = _MessageContextResult(self)
        self._context_result.ready.connect(self._on_message_context_loaded)
        self._context_result.failed.connect(self._on_message_context_failed)
        self._prefetch_result = _MessageLoadResult(self)
        self._prefetch_result.ready.connect(self._on_prefetch_page_loaded)
        self._prefetch_result.failed.connect(self._on_prefetch_page_failed)

        # Left Thread Sidebar
        thread_panel = QFrame(self)
        self.thread_panel = thread_panel
        thread_panel.setObjectName("ThreadSidebar")
        thread_panel.setMinimumWidth(260)
        thread_panel.setMaximumWidth(430)
        left_layout = QVBoxLayout(thread_panel)
        left_layout.setContentsMargins(12, 12, 12, 6)
        left_layout.setSpacing(8)

        left_header = QHBoxLayout()
        left_title = QLabel("Hội thoại", thread_panel)
        left_title.setObjectName("SectionTitle")
        self.thread_count_badge = QLabel("0", thread_panel)
        self.thread_count_badge.setObjectName("BadgeNeutral")
        self.thread_count_badge.setAlignment(Qt.AlignCenter)
        self.thread_count_badge.setTextFormat(Qt.PlainText)
        self.mark_all_read_btn = QPushButton("Đọc hết", thread_panel)
        self.mark_all_read_btn.setObjectName("SmallAction")
        self.mark_all_read_btn.setCursor(Qt.PointingHandCursor)
        self.mark_all_read_btn.setToolTip("Đánh dấu tất cả hội thoại là đã đọc")
        self.mark_all_read_btn.clicked.connect(self._mark_all_read)
        self.mark_all_read_btn.hide()
        left_header.addWidget(left_title)
        left_header.addWidget(self.thread_count_badge)
        left_header.addStretch(1)
        left_header.addWidget(self.mark_all_read_btn)
        left_layout.addLayout(left_header)

        self.thread_search_input = QLineEdit(thread_panel)
        self.thread_search_input.setObjectName("ThreadSearchInput")
        self.thread_search_input.setPlaceholderText("Tìm hội thoại hoặc tin nhắn… (Ctrl+K)")
        self.thread_search_input.setClearButtonEnabled(True)
        self._thread_search_action = self.thread_search_input.addAction(
            render_icon("search", "#858E9B", size=14), QLineEdit.LeadingPosition
        )
        self.thread_search_input.textChanged.connect(lambda _t: self._search_timer.start())

        self._ctrl_f_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self._ctrl_f_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self._ctrl_f_shortcut.activated.connect(self._on_ctrl_f)
        self._ctrl_k_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._ctrl_k_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self._ctrl_k_shortcut.activated.connect(self._focus_thread_search)
        self._search_shortcuts = [self._ctrl_f_shortcut, self._ctrl_k_shortcut]
        left_layout.addWidget(self.thread_search_input)

        self.filter_scroll = QScrollArea(thread_panel)
        self.filter_scroll.setObjectName("FilterStripScroll")
        self.filter_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.filter_scroll.setWidgetResizable(True)
        self.filter_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.filter_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.filter_scroll.setFixedHeight(30)
        self.filter_scroll.setMinimumWidth(0)
        self.filter_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        self.filter_host = QWidget(self.filter_scroll)
        self.filter_host.setObjectName("FilterStripHost")
        self.filter_host.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        pill_row = QHBoxLayout(self.filter_host)
        pill_row.setContentsMargins(0, 2, 2, 2)
        pill_row.setSpacing(5)
        pill_row.setSizeConstraint(QLayout.SetMinimumSize)

        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self.filter_buttons: dict[str, QPushButton] = {}
        for key, label in (
            ("all", "Tất cả"),
            ("unread", "Chưa đọc"),
            ("recalled", "Thu hồi"),
            ("group", "Nhóm"),
            ("user", "Cá nhân"),
        ):
            btn = QPushButton(label, self.filter_host)
            btn.setObjectName("FilterPill")
            btn.setCheckable(True)
            btn.setFixedHeight(24)
            btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setProperty("filterKey", key)
            if key == "all":
                btn.setChecked(True)
            btn.clicked.connect(lambda _c=False, k=key, b=btn: self._on_filter_pill_clicked(k, b))
            self.filter_group.addButton(btn)
            self.filter_buttons[key] = btn
            pill_row.addWidget(btn)

        self.conversation_state_filter = QComboBox(self.filter_host)
        self.conversation_state_filter.setObjectName("ConversationStateFilter")
        self.conversation_state_filter.setAccessibleName("Lọc trạng thái hội thoại")
        self.conversation_state_filter.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.conversation_state_filter.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        for key, label in (
            ("all", "Mọi trạng thái"),
            ("pinned", "Đã ghim"),
            ("muted", "Tắt tiếng"),
            ("hidden", "Đã ẩn"),
            ("archived", "Lưu trữ"),
        ):
            self.conversation_state_filter.addItem(label, key)
        self.conversation_state_filter.currentIndexChanged.connect(
            lambda _index: self._set_conversation_state_filter(str(self.conversation_state_filter.currentData()))
        )
        pill_row.addWidget(self.conversation_state_filter)
        self.filter_scroll.setWidget(self.filter_host)
        self.filter_scroll.viewport().installEventFilter(self)
        self.filter_host.installEventFilter(self)
        left_layout.addWidget(self.filter_scroll)

        self.conversation_list = QListWidget(thread_panel)
        self.conversation_list.setObjectName("ConversationList")
        self.conversation_list.setUniformItemSizes(True)
        self.conversation_list.setMouseTracking(True)
        self.conversation_list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.delegate = ConversationDelegate(self.conversation_list, paths.media_dir)
        self.conversation_list.setItemDelegate(self.delegate)
        self.conversation_list.currentItemChanged.connect(self._on_conversation_changed)
        self.conversation_list.itemClicked.connect(self._on_conversation_clicked)
        self.conversation_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.conversation_list.customContextMenuRequested.connect(self._show_conversation_context_menu)
        self.ai_settings_action = QAction("Cài đặt AI…", self.conversation_list)
        self.ai_settings_action.triggered.connect(self._request_ai_settings)
        left_layout.addWidget(self.conversation_list, 1)

        # Right Workspace
        right_panel = QWidget(self)
        self.right_panel = right_panel
        right_panel.setObjectName("PageContainer")
        right_panel.installEventFilter(self)
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # Chat Header
        self.chat_header = QFrame(right_panel)
        self.chat_header.setObjectName("ChatHeader")
        header_layout = QHBoxLayout(self.chat_header)
        header_layout.setContentsMargins(16, 10, 16, 10)
        header_layout.setSpacing(8)
        self.header_avatar = AvatarWidget(40, self.chat_header)
        header_meta = QVBoxLayout()
        header_meta.setSpacing(2)
        self.header_title = _HeaderElidedLabel("Chọn một hội thoại", self.chat_header)
        self.header_title.setObjectName("SectionTitle")
        self.header_sub = _HeaderElidedLabel("", self.chat_header)
        self.header_sub.setObjectName("Muted")
        header_meta.addWidget(self.header_title)
        header_meta.addWidget(self.header_sub)

        self.backfill_btn = QPushButton("Tải lịch sử nhóm", self.chat_header)
        self.backfill_btn.setObjectName("SmallAction")
        self.backfill_btn.setCursor(Qt.PointingHandCursor)
        self.backfill_btn.setEnabled(False)
        self.backfill_btn.clicked.connect(self._on_backfill_requested)

        self.backfill_status = QLabel("", self.chat_header)
        self.backfill_status.setObjectName("BadgeNeutral")
        self.backfill_status.setTextFormat(Qt.PlainText)
        self.backfill_status.hide()

        self.board_btn = QPushButton("Board", self.chat_header)
        self.board_btn.setObjectName("SmallAction")
        self.board_btn.setCheckable(True)
        self.board_btn.setCursor(Qt.PointingHandCursor)
        self.board_btn.clicked.connect(self._toggle_board)

        self.members_btn = QPushButton("Thành viên", self.chat_header)
        self.members_btn.setObjectName("SmallAction")
        self.members_btn.setCheckable(True)
        self.members_btn.setCursor(Qt.PointingHandCursor)
        self.members_btn.clicked.connect(self._toggle_members)

        self.thread_read_btn = QPushButton("Đánh dấu đã đọc hết", self.chat_header)
        self.thread_read_btn.setObjectName("SmallAction")
        self.thread_read_btn.setCursor(Qt.PointingHandCursor)
        self.thread_read_btn.setEnabled(False)
        self.thread_read_btn.clicked.connect(self._mark_current_thread_read)

        self.recall_only_btn = QPushButton(" Chỉ tin thu hồi", self.chat_header)
        self.recall_only_btn.setObjectName("RecallPill")
        self.recall_only_btn.setCheckable(True)
        self.recall_only_btn.setCursor(Qt.PointingHandCursor)
        self.recall_only_btn.toggled.connect(self._on_recall_only_toggled)

        self.ai_toggle_btn = QPushButton(" AI", self.chat_header)
        self.ai_toggle_btn.setObjectName("AiTogglePill")
        self.ai_toggle_btn.setCheckable(True)
        self.ai_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.ai_toggle_btn.setEnabled(False)
        self.ai_toggle_btn.clicked.connect(self._on_ai_toggle_clicked)

        self.search_btn = QPushButton(self.chat_header)
        self.search_btn.setObjectName("HeaderIconButton")
        self.search_btn.setCheckable(True)
        self.search_btn.setCursor(Qt.PointingHandCursor)
        self.search_btn.setAccessibleName("Tìm kiếm trong trò chuyện")
        self.search_btn.setToolTip("Tìm kiếm trong trò chuyện (Ctrl+F)")
        self.search_btn.clicked.connect(self._toggle_conversation_search)

        self.export_btn = QPushButton(self.chat_header)
        self.export_btn.setObjectName("HeaderIconButton")
        self.export_btn.setCursor(Qt.PointingHandCursor)
        self.export_btn.setAccessibleName("Xuất hội thoại")
        self.export_btn.setToolTip("Xuất toàn bộ hội thoại (JSON, TXT, CSV)")
        self.export_btn.setEnabled(False)
        self.export_btn.clicked.connect(
            lambda: self.exportConversationRequested.emit(self.current_thread or "")
        )

        self.more_actions_btn = QPushButton(self.chat_header)
        self.more_actions_btn.setObjectName("HeaderIconButton")
        self.more_actions_btn.setCursor(Qt.PointingHandCursor)
        self.more_actions_btn.setAccessibleName("Tùy chọn hội thoại")
        self.more_actions_btn.setToolTip("Tùy chọn hội thoại")
        self.more_actions_btn.clicked.connect(self._show_header_more_menu)
        self.more_actions_btn.hide()

        # Compatibility hidden proxy: typing here routes into the overlay search drawer.
        self.msg_search_input = QLineEdit(self.chat_header)
        self.msg_search_input.setPlaceholderText("Tìm trong hội thoại...")
        self.msg_search_input.setClearButtonEnabled(True)
        self.msg_search_input.textChanged.connect(lambda _t: self._msg_search_timer.start())
        self.msg_search_input.hide()

        header_layout.addWidget(self.header_avatar)
        header_layout.addLayout(header_meta, 1)
        header_layout.addWidget(self.backfill_btn)
        header_layout.addWidget(self.backfill_status)
        header_layout.addWidget(self.board_btn)
        header_layout.addWidget(self.members_btn)
        header_layout.addWidget(self.thread_read_btn)
        header_layout.addWidget(self.ai_toggle_btn)
        header_layout.addWidget(self.recall_only_btn)
        header_layout.addWidget(self.search_btn)
        header_layout.addWidget(self.export_btn)
        header_layout.addWidget(self.more_actions_btn)
        self.chat_header.hide()

        # Messages Scroll Area
        self.messages_host = QWidget(self)
        self.messages_host.setObjectName("ScrollHost")
        self.messages_layout = QVBoxLayout(self.messages_host)
        self.messages_layout.setContentsMargins(24, 16, 24, 22)
        self.messages_layout.setAlignment(Qt.AlignBottom)
        self.messages_layout.setSpacing(0)

        self._stash_host = QWidget(self)
        self._stash_host.setObjectName("PageStashHost")
        self._stash_host.hide()

        self.scroll = QScrollArea(self)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.messages_host)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)

        self.loading_indicator = QLabel("Đang tải tin nhắn…", self.scroll)
        self.loading_indicator.setObjectName("LoadingIndicator")
        self.loading_indicator.setAlignment(Qt.AlignCenter)
        loading_shadow = QGraphicsDropShadowEffect(self.loading_indicator)
        loading_shadow.setBlurRadius(16)
        loading_shadow.setOffset(0, 3)
        loading_shadow.setColor(QColor(0, 0, 0, 22))
        self.loading_indicator.setGraphicsEffect(loading_shadow)
        self.loading_indicator.hide()

        self.scroll_bottom_btn = QPushButton("Xuống tin chưa đọc", self.scroll)
        self.scroll_bottom_btn.setObjectName("FloatingPill")
        self.scroll_bottom_btn.setCursor(Qt.PointingHandCursor)
        self.scroll_bottom_btn.clicked.connect(self._scroll_to_unread)
        scroll_shadow = QGraphicsDropShadowEffect(self.scroll_bottom_btn)
        scroll_shadow.setBlurRadius(20)
        scroll_shadow.setOffset(0, 4)
        scroll_shadow.setColor(QColor(0, 104, 255, 65))
        self.scroll_bottom_btn.setGraphicsEffect(scroll_shadow)
        self.scroll_bottom_btn.hide()

        # Empty State
        empty_box = QWidget(self)
        empty_box.setObjectName("PageContainer")
        empty_layout = QVBoxLayout(empty_box)
        empty_layout.setAlignment(Qt.AlignCenter)
        empty_layout.setSpacing(10)

        empty_halo = QFrame(empty_box)
        empty_halo.setObjectName("EmptyIconHalo")
        empty_halo.setFixedSize(84, 84)
        halo_layout = QVBoxLayout(empty_halo)
        halo_layout.setContentsMargins(0, 0, 0, 0)
        halo_layout.setAlignment(Qt.AlignCenter)
        self.empty_icon = QLabel(empty_halo)
        self.empty_icon.setAlignment(Qt.AlignCenter)
        halo_layout.addWidget(self.empty_icon)

        self.empty_label = QLabel("Chưa có tin nhắn nào được lưu", empty_box)
        self.empty_label.setObjectName("SectionTitle")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_hint = QLabel(EMPTY_HINT, empty_box)
        self.empty_hint.setObjectName("Muted")
        self.empty_hint.setAlignment(Qt.AlignCenter)
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setMaximumWidth(420)
        empty_shortcut_hint = QLabel("Mẹo: Nhấn Ctrl+K để tìm nhanh hội thoại • Ctrl+F để tìm trong tin nhắn", empty_box)
        empty_shortcut_hint.setObjectName("Muted")
        empty_shortcut_hint.setAlignment(Qt.AlignCenter)

        empty_layout.addWidget(empty_halo, 0, Qt.AlignCenter)
        empty_layout.addWidget(self.empty_label)
        empty_layout.addWidget(self.empty_hint)
        empty_layout.addWidget(empty_shortcut_hint)
        self.reset_filter_btn = QPushButton("Đặt lại bộ lọc", empty_box)
        self.reset_filter_btn.setObjectName("FilterPill")
        self.reset_filter_btn.setCursor(Qt.PointingHandCursor)
        self.reset_filter_btn.clicked.connect(self._reset_thread_filters)
        self.reset_filter_btn.hide()
        empty_layout.addWidget(self.reset_filter_btn, 0, Qt.AlignCenter)

        self.content_stack = QStackedWidget(self)
        self.content_stack.addWidget(self.scroll)
        self.content_stack.addWidget(empty_box)

        self.chat_body = QHBoxLayout()
        self.chat_body.setContentsMargins(0, 0, 0, 0)
        self.chat_body.setSpacing(0)
        self.chat_body.addWidget(self.content_stack, 1)
        self.board_panel = GroupBoardPanel(right_panel)
        _connect_signal(self.board_panel, "refreshRequested", self._request_board)
        _connect_signal(self.board_panel, "closed", self._close_board)
        self.chat_body.addWidget(self.board_panel, 0)
        self._board_thread_id: str | None = None
        self.member_panel = GroupMemberPanel(right_panel)
        _connect_signal(self.member_panel, "refreshRequested", self._request_members)
        _connect_signal(self.member_panel, "closed", self._close_members)
        self.chat_body.addWidget(self.member_panel, 0)
        self._member_thread_id: str | None = None

        self.composer = _invoke_compatible(
            ChatComposer,
            right_panel,
            profile_provider=self._composer_profiles,
            sticker_service=sticker_service,
        )
        _connect_signal(self.composer, "submitRequested", self.sendMessage.emit)
        _connect_signal(self.composer, "typingStarted", self._on_composer_typing)
        _connect_signal(self.composer, "aiStreamStopRequested", self._on_ai_stream_stop_requested)
        _connect_signal(self.composer, "stickerSearchRequested", self.stickerSearchRequested.emit)
        _connect_signal(self.composer, "stickerCategoryRequested", self.stickerCategoryRequested.emit)
        _connect_signal(self.composer, "stickerDiscoveryRequested", self.stickerDiscoveryRequested.emit)
        insert_mention = getattr(self.composer, "insert_mention_from_profile", None)
        if callable(insert_mention):
            _connect_signal(self.member_panel, "mentionRequested", insert_mention)
        set_quote = getattr(self.composer, "set_quote", None)
        if callable(set_quote):
            self.replyRequested.connect(set_quote)

        self.ai_typing_banner = QFrame(right_panel)
        self.ai_typing_banner.setObjectName("AiTypingBanner")
        ai_banner_layout = QHBoxLayout(self.ai_typing_banner)
        ai_banner_layout.setContentsMargins(18, 6, 18, 6)
        ai_banner_layout.setSpacing(8)
        self.ai_typing_icon = QLabel(self.ai_typing_banner)
        self.ai_typing_label = QLabel("", self.ai_typing_banner)
        self.ai_typing_label.setObjectName("AiTypingText")
        self.ai_typing_label.setTextFormat(Qt.PlainText)
        ai_banner_layout.addWidget(self.ai_typing_icon, 0, Qt.AlignVCenter)
        ai_banner_layout.addWidget(self.ai_typing_label, 1, Qt.AlignVCenter)
        self.ai_typing_banner.hide()

        right_layout.addWidget(self.chat_header)
        right_layout.addLayout(self.chat_body, 1)
        right_layout.addWidget(self.ai_typing_banner)
        right_layout.addWidget(self.composer)

        self.stack = QSplitter(Qt.Horizontal, self)
        self.stack.addWidget(thread_panel)
        self.stack.addWidget(right_panel)
        self.stack.setSizes([304, 780])
        self.stack.setStretchFactor(1, 1)
        self.stack.setCollapsible(0, False)
        self.stack.setCollapsible(1, False)
        self.stack.splitterMoved.connect(self._on_splitter_moved)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.stack)

        # Overlay drawer child of ChatView (not added to splitter).
        self.search_panel = _invoke_compatible(
            ConversationSearchPanel,
            paths,
            storage,
            account_id,
            parent=self,
        )
        _connect_signal(self.search_panel, "closed", self._on_search_panel_closed)
        _connect_signal(self.search_panel, "resultActivated", self._on_search_result_activated)

        self.set_theme("light")
        self.refresh()

    def _sync_composer_thread(self, conv: dict[str, Any] | None) -> None:
        """Compatibly pass the active conversation/thread to ChatComposer regardless of API version."""
        if self.composer is None:
            return
        thread_id = str(conv.get("thread_id") or "") if isinstance(conv, dict) else ""
        for method_name in ("set_thread", "set_conversation", "set_current_thread", "set_target"):
            fn = getattr(self.composer, method_name, None)
            if callable(fn):
                _invoke_compatible(fn, conv)
                return
        for id_method in ("set_thread_id", "set_recipient", "set_target_id"):
            fn = getattr(self.composer, id_method, None)
            if callable(fn):
                _invoke_compatible(fn, thread_id or None)
                return
        for attr in ("current_thread", "thread_id", "_thread_id"):
            if hasattr(self.composer, attr):
                try:
                    setattr(self.composer, attr, thread_id or None)
                except Exception:
                    pass
        self.composer.setEnabled(bool(thread_id))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched in (self.filter_scroll.viewport(), self.filter_host) and event.type() == QEvent.Type.Wheel:
            delta = event.angleDelta().x() or event.angleDelta().y()
            if delta:
                hbar = self.filter_scroll.horizontalScrollBar()
                hbar.setValue(hbar.value() - delta)
                return True
        if watched is self.right_panel and event.type() == QEvent.Type.Resize:
            self._update_header_responsiveness()
            self._position_search_panel()
        return super().eventFilter(watched, event)

    def _on_splitter_moved(self, _pos: int, _index: int) -> None:
        self._update_header_responsiveness()
        self._position_search_panel()

    def _on_filter_pill_clicked(self, key: str, button: QPushButton) -> None:
        self.filter_scroll.ensureWidgetVisible(button, 16, 0)
        self._set_thread_filter(key)

    def set_theme(self, theme: str) -> None:
        theme = "dark" if theme == "dark" else "light"
        if theme == self._theme:
            return
        self._theme = theme
        p = get_palette(theme)
        self.setStyleSheet(_build_chat_view_stylesheet(theme))
        self.delegate.set_theme(theme)
        for host in (self.messages_host, self._stash_host):
            if host is not None:
                separators = host.findChildren(DateDividerLabel) + host.findChildren(UnreadDividerLabel)
                for separator in separators:
                    separator.set_theme(theme)
        self.conversation_list.viewport().update()
        self._thread_search_action.setIcon(render_icon("search", p.get("text_muted", "#858E9B"), size=14))
        self.mark_all_read_btn.setIcon(render_icon("check_double", p.get("accent", "#0068FF"), size=14))
        self.thread_read_btn.setIcon(render_icon("check_double", p.get("accent", "#0068FF"), size=14))
        self.recall_only_btn.setIcon(render_icon("recall", p.get("warning", "#D97706"), size=14))
        self.search_btn.setIcon(
            render_icon(
                "search",
                p.get("accent_text", "#0056D6") if self.search_btn.isChecked() else p.get("text_secondary", "#475569"),
                size=15,
            )
        )
        self.export_btn.setIcon(render_icon("download", p.get("text_secondary", "#475569"), size=15))
        self.more_actions_btn.setIcon(render_icon("more", p.get("text_secondary", "#475569"), size=15))
        self.ai_toggle_btn.setIcon(
            render_icon(
                "ai",
                p.get("success_text", "#15803D") if self.ai_toggle_btn.isChecked() else p.get("text_secondary", "#475569"),
                size=14,
            )
        )
        self.ai_typing_icon.setPixmap(render_icon("ai", p.get("accent_text", "#0056D6"), size=14).pixmap(14, 14))
        self.scroll_bottom_btn.setIcon(render_icon("arrow_down", "#FFFFFF", size=14))
        self.empty_icon.setPixmap(render_icon("chat", p.get("accent", "#0068FF"), size=40).pixmap(40, 40))
        _call_method(self.composer, "set_theme", theme)
        _call_method(self.board_panel, "set_theme", theme)
        _call_method(self.member_panel, "set_theme", theme)
        _call_method(self.search_panel, "set_theme", theme)
        if self._current_conversation is not None:
            self._update_chat_header(self._current_conversation)
        self._position_loading_indicator()

    def _composer_profiles(self, query: str = "") -> list[dict[str, Any]]:
        getter = getattr(self.storage, "list_known_profiles", None)
        if not callable(getter):
            return []
        try:
            return _invoke_compatible(getter, self.account_id, query, default=[])
        except Exception:
            return []

    def set_sending(self, sending: bool) -> None:
        _call_method(self.composer, "set_sending", sending)

    def _position_search_panel(self) -> None:
        if not self.search_panel.isVisible():
            return
        right_w = self.right_panel.width() if self.right_panel.width() > 0 else max(300, self.width() - self.thread_panel.width())
        drawer_w = min(380, max(300, int(right_w * 0.46)))
        drawer_w = min(drawer_w, max(280, self.width()))
        x = max(0, self.width() - drawer_w)
        self.search_panel.setGeometry(x, 0, drawer_w, max(0, self.height()))
        self.search_panel.raise_()

    def _maybe_collapse_rail_for_search(self) -> None:
        win = self.window()
        if (
            win is not None
            and hasattr(win, "_sidebar_target_collapsed")
            and hasattr(win, "toggle_sidebar")
            and win.width() <= 1080
            and not win._sidebar_target_collapsed
        ):
            self._search_collapsed_rail = True
            win.toggle_sidebar()

    def _restore_rail_after_search(self) -> None:
        if not self._search_collapsed_rail:
            return
        self._search_collapsed_rail = False
        win = self.window()
        if (
            win is not None
            and hasattr(win, "_sidebar_target_collapsed")
            and hasattr(win, "toggle_sidebar")
            and win._sidebar_target_collapsed
        ):
            win.toggle_sidebar()

    def _open_conversation_search(self, initial_query: str | None = None) -> None:
        if not self.current_thread:
            self._focus_thread_search()
            return
        self._close_board()
        self._close_members()
        self._maybe_collapse_rail_for_search()
        thread_name = str((self._current_conversation or {}).get("name") or self.current_thread)
        _call_method(
            self.search_panel,
            ("open_for_thread", "set_thread"),
            self.current_thread,
            thread_name,
            initial_query=initial_query,
        )
        self.search_panel.show()
        self.search_btn.setChecked(True)
        p = get_palette(self._theme)
        self.search_btn.setIcon(render_icon("search", p.get("accent_text", "#0056D6"), size=15))
        self._position_search_panel()

    def _open_search_for_thread(self, thread_id: str) -> None:
        if not thread_id:
            return
        if self.current_thread != thread_id:
            self.open_thread(thread_id)
        self._open_conversation_search()

    def _close_conversation_search(self) -> None:
        if self.search_panel.isVisible():
            if callable(getattr(self.search_panel, "request_close", None)):
                self.search_panel.request_close()
            else:
                self.search_panel.hide()
                self._on_search_panel_closed()
        else:
            self.search_btn.setChecked(False)
            p = get_palette(self._theme)
            self.search_btn.setIcon(render_icon("search", p.get("text_secondary", "#475569"), size=15))
            self._restore_rail_after_search()

    def _on_search_panel_closed(self) -> None:
        self.search_btn.setChecked(False)
        p = get_palette(self._theme)
        self.search_btn.setIcon(render_icon("search", p.get("text_secondary", "#475569"), size=15))
        self._restore_rail_after_search()

    def _toggle_conversation_search(self) -> None:
        if self.search_panel.isVisible():
            self._close_conversation_search()
        else:
            self._open_conversation_search()

    def _on_search_result_activated(self, thread_id: str, message_id: str) -> None:
        self.reveal_message_async(thread_id, message_id)

    def _request_board(self) -> None:
        if not self.current_thread or not isinstance(self._current_conversation, dict):
            return
        if self._current_conversation.get("kind") != "group":
            return
        self.boardRequested.emit(self.current_thread)

    def _toggle_board(self) -> None:
        if not self.current_thread or not isinstance(self._current_conversation, dict):
            return
        if self._current_conversation.get("kind") != "group":
            return
        if self.board_panel.isVisible():
            self._close_board()
            return
        self._close_members()
        self._close_conversation_search()
        self._board_thread_id = self.current_thread
        _call_method(self.board_panel, "set_thread", str(self._current_conversation.get("name") or self.current_thread))
        board_items = _call_method(self.storage, "list_board_items", self.account_id, self.current_thread, default=[])
        _call_method(self.board_panel, "set_items", board_items)
        self.board_panel.show()
        self.board_btn.setChecked(True)
        self._request_board()

    def _close_board(self) -> None:
        self.board_panel.hide()
        self.board_btn.setChecked(False)
        self._board_thread_id = None

    def set_board_items(self, thread_id: str, items: list[dict[str, Any]]) -> None:
        if thread_id != self.current_thread or not self.board_panel.isVisible():
            return
        _call_method(self.board_panel, "set_items", items)

    def set_board_loading(self, thread_id: str) -> None:
        if thread_id != self.current_thread or not self.board_panel.isVisible():
            return
        _call_method(self.board_panel, "set_loading", True)

    def set_board_error(self, thread_id: str, message: str) -> None:
        if thread_id != self.current_thread or not self.board_panel.isVisible():
            return
        _call_method(self.board_panel, "set_error", message)

    def _request_members(self) -> None:
        if not self.current_thread or not isinstance(self._current_conversation, dict):
            return
        if self._current_conversation.get("kind") != "group":
            return
        self.membersRequested.emit(self.current_thread)

    def _toggle_members(self) -> None:
        if not self.current_thread or not isinstance(self._current_conversation, dict):
            return
        if self._current_conversation.get("kind") != "group":
            return
        if self.member_panel.isVisible():
            self._close_members()
            return
        self._close_board()
        self._close_conversation_search()
        self._member_thread_id = self.current_thread
        extra = _call_method(self.storage, "get_group_member_extra", self.account_id, self.current_thread, default={})
        _call_method(
            self.member_panel,
            "set_thread",
            str(self._current_conversation.get("name") or self.current_thread),
            extra,
        )
        members, pending = self._attach_member_avatar_paths(
            _call_method(self.storage, "list_group_members", self.account_id, self.current_thread, default=[]),
            _call_method(self.storage, "list_pending_group_members", self.account_id, self.current_thread, default=[]),
        )
        _call_method(self.member_panel, "set_items", members, pending, extra)
        self.member_panel.show()
        self.members_btn.setChecked(True)
        self._request_members()

    def _close_members(self) -> None:
        self.member_panel.hide()
        self.members_btn.setChecked(False)
        self._member_thread_id = None

    def _attach_member_avatar_paths(
        self,
        members: list[dict[str, Any]],
        pending: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        rows = [*(members or []), *(pending or [])]
        urls = list(
            dict.fromkeys(
                url
                for row in rows
                if isinstance(row, dict)
                for url in [str(row.get("avatar") or row.get("avatar_url") or "").strip()]
                if url
            )
        )
        paths: dict[str, str] = {}
        avatar_fn = getattr(self.storage, "avatar_paths", None)
        if urls and callable(avatar_fn):
            try:
                _, _, max_pos = _inspect_callable(avatar_fn)
                raw = avatar_fn(urls) if max_pos == 1 else avatar_fn(self.account_id, urls)
                if isinstance(raw, dict):
                    paths = raw
            except Exception:
                paths = {}

        def with_path(row: dict[str, Any]) -> dict[str, Any]:
            if not isinstance(row, dict):
                return row
            url = str(row.get("avatar") or row.get("avatar_url") or "").strip()
            relative = paths.get(url)
            if not relative:
                return row
            updated = dict(row)
            updated["avatarPath"] = str(self.paths.media_dir / relative)
            return updated

        return (
            [with_path(row) for row in members or []],
            [with_path(row) for row in pending or []],
        )

    def set_group_members(self, thread_id: str, members: list[dict[str, Any]], pending: list[dict[str, Any]], extra: dict[str, Any]) -> None:
        if thread_id != self.current_thread or not self.member_panel.isVisible():
            return
        members, pending = self._attach_member_avatar_paths(members, pending)
        _call_method(self.member_panel, "set_items", members, pending, extra)

    def refresh_member_avatars(self) -> None:
        thread_id = self.current_thread
        if not thread_id or not self.member_panel.isVisible() or self._member_thread_id != thread_id:
            return
        members, pending = self._attach_member_avatar_paths(
            _call_method(self.storage, "list_group_members", self.account_id, thread_id, default=[]),
            _call_method(self.storage, "list_pending_group_members", self.account_id, thread_id, default=[]),
        )
        paths: dict[str, str] = {}
        for row in (*members, *pending):
            if not isinstance(row, dict):
                continue
            user_id = str(row.get("user_id") or row.get("id") or "").strip()
            path = str(row.get("avatarPath") or "").strip()
            if user_id and path:
                paths[user_id] = path
        if paths:
            _call_method(self.member_panel, "set_avatar_paths", paths)

    def set_group_members_loading(self, thread_id: str) -> None:
        if thread_id != self.current_thread or not self.member_panel.isVisible():
            return
        _call_method(self.member_panel, "set_loading", True)

    def set_group_members_error(self, thread_id: str, message: str, detail: str = "") -> None:
        if thread_id != self.current_thread or not self.member_panel.isVisible():
            return
        _call_method(self.member_panel, "set_error", message, detail)

    def _on_backfill_requested(self) -> None:
        if not self.current_thread or not isinstance(self._current_conversation, dict):
            return
        if self._backfill_active and self._backfill_thread_id == self.current_thread:
            return
        mode = "cloud" if self._current_conversation.get("kind") == "group" else "phone"
        self.backfillRequested.emit(self.current_thread, mode)

    def set_backfill_state(
        self,
        thread_id: str | None,
        mode: str = "",
        active: bool = False,
        status: str = "",
        error: bool = False,
    ) -> None:
        self._backfill_thread_id = str(thread_id) if thread_id else None
        self._backfill_mode = str(mode or "")
        self._backfill_active = bool(active)
        self._backfill_status = str(status or "")
        self._backfill_error = bool(error)
        self._refresh_backfill_ui()

    def _refresh_backfill_ui(self) -> None:
        is_group = bool(
            self._current_conversation and self._current_conversation.get("kind") == "group"
        )
        label = "Tải lịch sử nhóm" if is_group else "Đồng bộ từ điện thoại"
        p = get_palette(self._theme)
        self.backfill_btn.setText(label)
        self.backfill_btn.setIcon(render_icon("refresh" if is_group else "phone", p.get("accent", "#0068FF"), size=14))
        job_is_current = bool(
            self._backfill_active
            and self._backfill_thread_id
            and self._backfill_thread_id == self.current_thread
        )
        self.backfill_btn.setEnabled(bool(self.current_thread) and not job_is_current)
        self.backfill_btn.setToolTip(
            "Yêu cầu tải lịch sử đang chạy; hãy chờ hoàn tất."
            if job_is_current
            else ("Tải tin nhắn lịch sử của nhóm từ Zalo Cloud." if is_group else "Đồng bộ tin nhắn lịch sử từ Zalo trên điện thoại.")
        )
        show_status = bool(
            self._backfill_thread_id
            and self._backfill_thread_id == self.current_thread
            and self._backfill_status
        )
        self.backfill_status.setVisible(show_status)
        if show_status:
            style_name = "BadgeDanger" if self._backfill_error else (
                "BadgeNeutral" if self._backfill_active else "BadgeSuccess"
            )
            if self.backfill_status.objectName() != style_name:
                self.backfill_status.style().unpolish(self.backfill_status)
                self.backfill_status.setObjectName(style_name)
                self.backfill_status.style().polish(self.backfill_status)
            self.backfill_status.setText(self._backfill_status)
            self.backfill_status.setToolTip(self._backfill_status)

    def _update_header_responsiveness(self) -> None:
        if not self._current_conversation:
            return
        w = self.right_panel.width()
        if w <= 0:
            w = max(420, self.width() - self.thread_panel.width())
        is_group = self._current_conversation.get("kind") == "group"
        compact = w < 660
        ultra_compact = w < 520

        self.backfill_btn.setVisible(not compact)
        self.recall_only_btn.setVisible(not compact)
        self.ai_toggle_btn.setVisible(not compact)
        self.thread_read_btn.setVisible(not ultra_compact)
        self.board_btn.setVisible(is_group and not ultra_compact)
        self.members_btn.setVisible(is_group and not ultra_compact)
        self.search_btn.setVisible(True)
        self.export_btn.setVisible(True)
        self.more_actions_btn.setVisible(compact or ultra_compact)

    def _show_header_more_menu(self) -> None:
        if not self.current_thread:
            return
        menu = QMenu(self.more_actions_btn)
        menu.setObjectName("ComposerMoreMenu")
        w = self.right_panel.width()
        ultra_compact = w > 0 and w < 520
        is_group = bool(self._current_conversation and self._current_conversation.get("kind") == "group")

        if ultra_compact:
            if is_group:
                board_act = menu.addAction("Board nhóm")
                board_act.setCheckable(True)
                board_act.setChecked(self.board_btn.isChecked())
                board_act.triggered.connect(self._toggle_board)

                members_act = menu.addAction("Thành viên nhóm")
                members_act.setCheckable(True)
                members_act.setChecked(self.members_btn.isChecked())
                members_act.triggered.connect(self._toggle_members)

            read_act = menu.addAction("Đánh dấu đã đọc hết")
            read_act.setEnabled(self.thread_read_btn.isEnabled())
            read_act.triggered.connect(self._mark_current_thread_read)
            menu.addSeparator()

        backfill_act = menu.addAction(self.backfill_btn.text())
        backfill_act.setEnabled(self.backfill_btn.isEnabled())
        backfill_act.triggered.connect(self._on_backfill_requested)

        ai_act = menu.addAction("Trợ lý AI")
        ai_act.setCheckable(True)
        ai_act.setChecked(self.ai_toggle_btn.isChecked())
        ai_act.setEnabled(self.ai_toggle_btn.isEnabled())
        ai_act.triggered.connect(self.ai_toggle_btn.click)

        recall_act = menu.addAction("Chỉ tin thu hồi")
        recall_act.setCheckable(True)
        recall_act.setChecked(self.recall_only_btn.isChecked())
        recall_act.triggered.connect(self.recall_only_btn.toggle)

        menu.addSeparator()
        ai_cfg_act = menu.addAction("Cài đặt AI cho hội thoại…")
        ai_cfg_act.triggered.connect(lambda _c=False, tid=self.current_thread: self.aiSettingsRequested.emit(tid))

        menu.exec(self.more_actions_btn.mapToGlobal(QPoint(0, self.more_actions_btn.height())))

    def open_thread(self, thread_id: str, force_rebuild: bool = False) -> bool:
        thread_id = str(thread_id or "")
        conversation = next(
            (conv for conv in self._conversations if str(conv.get("thread_id") or "") == thread_id),
            None,
        )
        if not isinstance(conversation, dict):
            return False
        row = -1
        for index in range(self.conversation_list.count()):
            item = self.conversation_list.item(index)
            value = item.data(Qt.UserRole) if item else None
            if isinstance(value, dict) and str(value.get("thread_id") or "") == thread_id:
                row = index
                break
        switching = self.current_thread != thread_id
        self.conversation_list.blockSignals(True)
        try:
            self.conversation_list.setCurrentRow(row)
        finally:
            self.conversation_list.blockSignals(False)
        self.current_thread = thread_id
        self._update_chat_header(conversation)
        self.chat_header.show()
        self.content_stack.setCurrentIndex(0)
        if switching:
            self._pending_reveal_message_id = None
            if self.search_panel.isVisible():
                _call_method(self.search_panel, "set_thread", thread_id, str(conversation.get("name") or thread_id))
        self.refresh_messages(force_rebuild=force_rebuild, scroll_bottom=switching)
        return True

    def restore_message_payload(self, payload: dict[str, Any], thread_id: str | None = None) -> None:
        if thread_id and callable(getattr(self.composer, "restore_payload_for_thread", None)):
            _invoke_compatible(self.composer.restore_payload_for_thread, thread_id, payload)
        else:
            _call_method(self.composer, "restore_payload", payload)

    def set_sticker_catalog(self, items: list[dict[str, Any]]) -> None:
        _call_method(self.composer, "set_sticker_catalog", items)

    def set_sticker_discovery(self, snapshot: dict[str, Any]) -> None:
        _call_method(self.composer, "set_sticker_discovery", snapshot)

    def set_sticker_discovery_loading(self, searching: bool) -> None:
        _call_method(self.composer, "set_sticker_discovery_loading", searching)

    def set_sticker_discovery_error(self, message: str) -> None:
        _call_method(self.composer, "set_sticker_discovery_error", message)

    def set_sticker_catalog_error(self, message: str) -> None:
        _call_method(self.composer, "set_sticker_catalog_error", message)

    def set_custom_stickers(self, items: list[dict[str, Any]]) -> None:
        picker = getattr(self.composer, "sticker_picker", None)
        if picker is not None:
            _call_method(picker, "set_custom_items", items)
        else:
            _call_method(self.composer, "set_custom_stickers", items)

    def refresh_custom_stickers(self) -> None:
        if self.sticker_service is not None:
            items = _call_method(self.sticker_service, "list_items", default=[])
            self.set_custom_stickers(items)

    def _on_ctrl_f(self) -> None:
        if self.current_thread:
            self._open_conversation_search()
        else:
            self._focus_thread_search()

    def _focus_thread_search(self) -> None:
        self.thread_search_input.setFocus()
        self.thread_search_input.selectAll()

    def _reset_thread_filters(self) -> None:
        self._search_timer.stop()
        self._thread_filter = "all"
        all_button = self.filter_buttons.get("all")
        if all_button is not None:
            all_button.setChecked(True)
        self.thread_search_input.blockSignals(True)
        try:
            self.thread_search_input.clear()
        finally:
            self.thread_search_input.blockSignals(False)
        self._thread_search = ""
        self.conversation_state_filter.setCurrentIndex(0)
        self._conversation_state_filter = "all"
        self.refresh()

    def _set_thread_filter(self, key: str) -> None:
        self._thread_filter = key
        self.refresh()

    def _set_conversation_state_filter(self, key: str) -> None:
        self._conversation_state_filter = key if key in {"all", "pinned", "muted", "hidden", "archived"} else "all"
        self.refresh()

    def _on_thread_search_debounced(self) -> None:
        self._thread_search = self.thread_search_input.text().strip()
        self.refresh()

    def _on_msg_search_debounced(self) -> None:
        query = self.msg_search_input.text().strip()
        if query and self.current_thread:
            self._open_conversation_search(initial_query=query)

    def _on_recall_only_toggled(self, checked: bool) -> None:
        self._recalled_only = checked
        self.refresh_messages(force_rebuild=True)

    def set_ai_commands_hint(self, commands_hint: str) -> None:
        self._ai_commands_hint = commands_hint or "/hỏi, /ask"
        if self._current_conversation is not None:
            self._update_ai_toggle_button(bool(self._current_conversation.get("ai_enabled")))

    def _on_ai_toggle_clicked(self, checked: bool) -> None:
        if not self.current_thread:
            return
        self._update_ai_toggle_button(checked)
        self.aiToggleRequested.emit(self.current_thread, checked)

    def _update_ai_toggle_button(self, ai_enabled: bool) -> None:
        p = get_palette(self._theme)
        is_replying = bool(self.current_thread and self.current_thread in self._ai_busy_threads)
        self.ai_toggle_btn.blockSignals(True)
        try:
            self.ai_toggle_btn.setChecked(ai_enabled)
            self.ai_toggle_btn.setEnabled(bool(self.current_thread))
            if is_replying:
                self.ai_toggle_btn.setText(" AI: Đang trả lời...")
                self.ai_toggle_btn.setIcon(render_icon("ai", p.get("accent_text", "#0056D6"), size=14))
            else:
                self.ai_toggle_btn.setText(" AI: BẬT" if ai_enabled else " AI")
                self.ai_toggle_btn.setIcon(
                    render_icon(
                        "ai",
                        p.get("success_text", "#15803D") if ai_enabled else p.get("text_secondary", "#475569"),
                        size=14,
                    )
                )
            state_desc = "ĐANG TRẢ LỜI" if is_replying else ("ĐANG BẬT" if ai_enabled else "ĐANG TẮT")
            self.ai_toggle_btn.setToolTip(
                f"AI trong hội thoại này: {state_desc}\nKhi bật, AI sẽ trả lời khi người khác nhắn bắt đầu bằng: {self._ai_commands_hint}"
            )
        finally:
            self.ai_toggle_btn.blockSignals(False)

    def _refresh_ai_typing_banner(self) -> None:
        base_text = self._ai_busy_threads.get(self.current_thread or "")
        if not base_text:
            self.ai_typing_banner.hide()
            return
        dots = "." * ((self._ai_anim_step % 3) + 1)
        self.ai_typing_label.setText(f"{base_text}{dots}")
        self.ai_typing_banner.show()

    def _tick_ai_typing_animation(self) -> None:
        if not self._ai_busy_threads:
            self._ai_anim_timer.stop()
            self.ai_typing_banner.hide()
            return
        self._ai_anim_step = (self._ai_anim_step + 1) % 3
        self._refresh_ai_typing_banner()

    def begin_ai_stream(self, thread_id: str, meta: dict | None = None) -> None:
        if str(thread_id or "") != str(self.current_thread or ""):
            return
        _call_method(self.composer, "begin_ai_stream", thread_id, meta)

    def append_ai_stream(self, thread_id: str, text: str) -> None:
        _call_method(self.composer, "append_ai_stream", thread_id, text)

    def end_ai_stream(self, thread_id: str, ok: bool, error: str = "") -> None:
        _call_method(self.composer, "end_ai_stream", thread_id, ok, error)

    def set_ai_tool_status(self, thread_id: str, event: object = None) -> None:
        if str(thread_id or "") != str(self.current_thread or ""):
            return
        _call_method(self.composer, "set_ai_tool_status", thread_id, event)

    def _on_ai_stream_stop_requested(self, thread_id: str) -> None:
        self.aiStreamStopRequested.emit(str(thread_id or ""))

    def set_thread_ai_replying(self, thread_id: str, replying: bool, sender_name: str = "") -> None:
        if not thread_id:
            return
        if replying:
            who = sender_name.strip()
            label = f"AI đang soạn câu trả lời cho {who}" if who else "AI đang soạn câu trả lời"
            self._ai_busy_threads[thread_id] = label
            if not self._ai_anim_timer.isActive():
                self._ai_anim_step = 0
                self._ai_anim_timer.start()
        else:
            self._ai_busy_threads.pop(thread_id, None)
            if not self._ai_busy_threads and self._ai_anim_timer.isActive():
                self._ai_anim_timer.stop()

        for index, conv in enumerate(self._conversations):
            if str(conv.get("thread_id") or "") == thread_id:
                updated = dict(conv)
                updated["ai_replying"] = bool(replying)
                updated["_display"] = _conversation_display_fields(updated, self.paths.media_dir)
                self._conversations[index] = updated
                break
        for row in range(self.conversation_list.count()):
            item = self.conversation_list.item(row)
            conv = item.data(Qt.UserRole) if item else None
            if not isinstance(conv, dict) or str(conv.get("thread_id") or "") != thread_id:
                continue
            updated = dict(conv)
            updated["ai_replying"] = bool(replying)
            updated["_display"] = _conversation_display_fields(updated, self.paths.media_dir)
            item.setData(Qt.UserRole, updated)
            break
        if self.current_thread == thread_id:
            if isinstance(self._current_conversation, dict):
                self._current_conversation["ai_replying"] = bool(replying)
                self._update_ai_toggle_button(bool(self._current_conversation.get("ai_enabled")))
            self._refresh_ai_typing_banner()
        self.conversation_list.viewport().update()

    def set_conversation_ai_enabled(self, thread_id: str, enabled: bool) -> None:
        value = 1 if enabled else 0
        for index, conv in enumerate(self._conversations):
            if str(conv.get("thread_id") or "") == thread_id:
                updated = dict(conv)
                updated["ai_enabled"] = value
                updated["_display"] = _conversation_display_fields(updated, self.paths.media_dir)
                self._conversations[index] = updated
                break
        for row in range(self.conversation_list.count()):
            item = self.conversation_list.item(row)
            conv = item.data(Qt.UserRole) if item else None
            if not isinstance(conv, dict) or str(conv.get("thread_id") or "") != thread_id:
                continue
            updated = dict(conv)
            updated["ai_enabled"] = value
            updated["_display"] = _conversation_display_fields(updated, self.paths.media_dir)
            item.setData(Qt.UserRole, updated)
            break
        if self.current_thread == thread_id:
            if isinstance(self._current_conversation, dict):
                self._current_conversation["ai_enabled"] = value
            self._update_ai_toggle_button(bool(enabled))
        self.conversation_list.viewport().update()

    # ------------------------------------------------------------------
    # Read / Unread Tracking
    # ------------------------------------------------------------------

    def _can_auto_mark_read(self) -> bool:
        if not self._page_shown or not self.isVisible() or not self.current_thread:
            return False
        win = self.window()
        if win and win.isMinimized():
            return False
        if not self._session_unread_ids and not self._has_real_unread_target():
            return False
        bar = self.scroll.verticalScrollBar()
        if bar.maximum() == 0:
            return True
        if self._first_unread_row is not None and self._first_unread_row.isVisible():
            vp_bottom = bar.value() + self.scroll.viewport().height()
            return vp_bottom >= self._first_unread_row.y() + min(40, self._first_unread_row.height())
        return (bar.maximum() - bar.value()) <= UNREAD_BUTTON_DISTANCE

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.on_page_shown()

    def on_page_shown(self) -> None:
        self._page_shown = True
        if self._can_auto_mark_read():
            self._auto_read_timer.start()

    def on_view_focused(self) -> None:
        if self._can_auto_mark_read():
            self._auto_read_timer.start()

    def _register_session_unread(self, messages: list[dict[str, Any]]) -> None:
        for msg in messages:
            if _message_is_unread(msg):
                self._session_unread_ids.add(str(msg["message_id"]))

    def _set_conversation_unread(self, thread_id: str, unread_count: int) -> None:
        if not thread_id:
            return
        for index, conv in enumerate(self._conversations):
            if str(conv.get("thread_id") or "") == thread_id:
                self._conversations[index] = _conversation_with_unread(conv, unread_count)
                break
        if isinstance(self._current_conversation, dict) and str(self._current_conversation.get("thread_id") or "") == thread_id:
            self._current_conversation = _conversation_with_unread(self._current_conversation, unread_count)

    def _refresh_sidebar_read_state(self) -> None:
        unread_by_thread = {
            str(conv.get("thread_id") or ""): int(conv.get("unread_count") or 0)
            for conv in self._conversations
        }
        any_unread = any(count > 0 for count in unread_by_thread.values())
        for row in range(self.conversation_list.count()):
            item = self.conversation_list.item(row)
            conv = item.data(Qt.UserRole) if item else None
            if not isinstance(conv, dict):
                continue
            tid = str(conv.get("thread_id") or "")
            if tid in unread_by_thread:
                updated = _conversation_with_unread(conv, unread_by_thread[tid])
                if _conversation_signature(updated) != _conversation_signature(conv):
                    item.setData(Qt.UserRole, updated)
        self.conversation_list.viewport().update()
        self.mark_all_read_btn.setVisible(any_unread)
        current_unread = unread_by_thread.get(self.current_thread or "", 0)
        self.thread_read_btn.setEnabled(bool(self.current_thread) and current_unread > 0)

    def _clear_unread_boundary(self) -> None:
        self._unread_divider_shown = False
        self._first_unread_row = None
        if self._unread_divider_widget is not None:
            self._unread_divider_widget.hide()
            self.messages_layout.removeWidget(self._unread_divider_widget)
            self._unread_divider_widget.deleteLater()
            self._unread_divider_widget = None

    def _apply_read_state_to_cards(self, read_ids: set[str], unread_ids: set[str] | None = None) -> None:
        for mid in read_ids:
            card = self._message_cards.get(mid)
            if card:
                card.set_read_state(True, highlight_new=True)
        for mid in unread_ids or set():
            card = self._message_cards.get(mid)
            if card:
                card.set_read_state(False, highlight_new=True)

    def _mark_current_if_active(self) -> None:
        if not self.current_thread or not self._can_auto_mark_read():
            return
        changed = bool(_call_method(self.storage, "mark_thread_read", self.account_id, self.current_thread, default=False))
        if not changed and not self._session_unread_ids and not self._has_real_unread_target():
            return
        self.seenPingRequested.emit(self.current_thread)
        self._set_conversation_unread(self.current_thread, 0)
        self._apply_read_state_to_cards(set(self._session_unread_ids))
        self._session_unread_ids.clear()
        self._clear_unread_boundary()
        self._update_scroll_button()
        self._refresh_sidebar_read_state()
        if changed:
            self.readStateChanged.emit()

    def _mark_all_read(self) -> None:
        changed = bool(_call_method(self.storage, "mark_all_threads_read", self.account_id, default=False))
        for conv in self._conversations:
            tid = str(conv.get("thread_id") or "")
            if tid:
                self._set_conversation_unread(tid, 0)
        self._apply_read_state_to_cards(set(self._session_unread_ids))
        self._session_unread_ids.clear()
        self._clear_unread_boundary()
        self._update_scroll_button()
        self._refresh_sidebar_read_state()
        if changed:
            self.readStateChanged.emit()

    def _mark_thread_read_by_id(self, thread_id: str) -> None:
        self.seenPingRequested.emit(thread_id)
        changed = bool(_call_method(self.storage, "mark_thread_read", self.account_id, thread_id, default=False))
        self._set_conversation_unread(thread_id, 0)
        if thread_id == self.current_thread:
            self._apply_read_state_to_cards(set(self._session_unread_ids))
            self._session_unread_ids.clear()
            self._clear_unread_boundary()
            self._update_scroll_button()
        self._refresh_sidebar_read_state()
        if changed:
            self.readStateChanged.emit()

    def _mark_thread_unread_by_id(self, thread_id: str) -> None:
        conversation = next((c for c in self._conversations if str(c.get("thread_id") or "") == thread_id), None)
        if isinstance(conversation, dict):
            self.conversationActionRequested.emit({
                "action": "unread",
                "threadId": thread_id,
                "threadKind": str(conversation.get("kind") or "user"),
                "value": True,
            })
        changed = bool(_call_method(self.storage, "mark_thread_unread", self.account_id, thread_id, default=False))
        unread_count = int(_call_method(self.storage, "get_thread_unread_count", self.account_id, thread_id, default=1) or 0)
        self._set_conversation_unread(thread_id, unread_count)
        if thread_id == self.current_thread:
            unread_ids: set[str] = set()
            for mid, card in self._message_cards.items():
                if not _message_is_self(card._message):
                    unread_ids.add(mid)
            self._session_unread_ids.update(unread_ids)
            self._apply_read_state_to_cards(set(), unread_ids=unread_ids)
            self._update_scroll_button()
        self._refresh_sidebar_read_state()
        if changed:
            self.readStateChanged.emit()

    def _mark_current_thread_read(self) -> None:
        if self.current_thread:
            self._mark_thread_read_by_id(self.current_thread)

    # ------------------------------------------------------------------
    # Refresh & Conversation List
    # ------------------------------------------------------------------

    def _storage_data_version(self) -> Any:
        getter = getattr(self.storage, "data_version", None)
        if callable(getter):
            try:
                return getter()
            except Exception:
                return None
        return None

    def _storage_thread_version(self, thread_id: str) -> Any:
        getter = getattr(self.storage, "thread_data_version", None)
        if callable(getter):
            try:
                return getter(self.account_id, thread_id)
            except Exception:
                return None
        return None

    @staticmethod
    def _message_cursor(message: dict[str, Any]) -> tuple[int, int, str]:
        return (
            int(message.get("server_ts_ms") or 0),
            int(message.get("id") or 0),
            str(message.get("message_id") or ""),
        )

    def _query_conversations(
        self,
        *,
        search_query: str = "",
        filter_mode: str = "all",
        state_filter: str = "all",
    ) -> list[dict[str, Any]]:
        fn = getattr(self.storage, "list_conversations", None)
        if not callable(fn):
            return []
        kw_names, accepts_kwargs, _ = _inspect_callable(fn)

        kwargs: dict[str, Any] = {}
        handled_search = False
        handled_filter = False
        handled_state = False

        if search_query:
            for candidate in ("search_query", "query", "search"):
                if accepts_kwargs or candidate in kw_names:
                    kwargs[candidate] = search_query
                    handled_search = True
                    break

        if filter_mode != "all":
            if accepts_kwargs or "filter_mode" in kw_names:
                kwargs["filter_mode"] = filter_mode
                handled_filter = True
            elif "thread_filter" in kw_names:
                kwargs["thread_filter"] = filter_mode
                handled_filter = True
            elif filter_mode == "unread" and "unread_only" in kw_names:
                kwargs["unread_only"] = True
                handled_filter = True
            elif filter_mode == "recalled" and "recalled_only" in kw_names:
                kwargs["recalled_only"] = True
                handled_filter = True
            elif filter_mode in {"group", "user"} and "kind" in kw_names:
                kwargs["kind"] = filter_mode
                handled_filter = True

        if state_filter != "all":
            if accepts_kwargs or "state_filter" in kw_names:
                kwargs["state_filter"] = state_filter
                handled_state = True

        try:
            rows = list(fn(self.account_id, **kwargs))
        except TypeError:
            rows = list(fn(self.account_id))
            handled_search = False
            handled_filter = False
            handled_state = False

        if search_query and not handled_search:
            q = search_query.strip().lower()
            if q:
                rows = [
                    c for c in rows
                    if q in str(c.get("name") or "").lower()
                    or q in str(c.get("thread_id") or "").lower()
                    or q in str(c.get("last_text") or "").lower()
                    or q in str(c.get("last_sender_name") or "").lower()
                ]

        if filter_mode != "all" and not handled_filter:
            if filter_mode == "unread":
                rows = [
                    c for c in rows
                    if int(c.get("unread_count") or 0) > 0 or bool(c.get("unread_marked"))
                ]
            elif filter_mode == "recalled":
                rows = [
                    c for c in rows
                    if int(c.get("recalled_count") or 0) > 0 or bool(c.get("last_recalled"))
                ]
            elif filter_mode == "group":
                rows = [c for c in rows if str(c.get("kind") or "") == "group"]
            elif filter_mode == "user":
                rows = [c for c in rows if str(c.get("kind") or "") != "group"]

        if state_filter != "all" and not handled_state:
            state_field = {
                "pinned": "is_pinned",
                "muted": "is_muted",
                "hidden": "is_hidden",
                "archived": "is_archived",
            }.get(state_filter)
            if state_field:
                rows = [c for c in rows if bool(c.get(state_field))]

        return rows

    def refresh(self, refresh_messages: bool = True) -> None:
        data_version = self._storage_data_version()
        scope = (self.account_id, self._thread_filter, self._conversation_state_filter, self._thread_search)
        if (
            data_version is not None
            and data_version == self._last_refresh_data_version
            and scope == self._last_refresh_scope
        ):
            return
        self._last_refresh_data_version = data_version
        self._last_refresh_scope = scope

        all_conversations = self._query_conversations()
        conversations = (
            all_conversations
            if self._thread_filter == "all" and self._conversation_state_filter == "all" and not self._thread_search
            else self._query_conversations(
                search_query=self._thread_search,
                filter_mode=self._thread_filter,
                state_filter=self._conversation_state_filter,
            )
        )
        for conv in conversations:
            conv["ai_replying"] = str(conv.get("thread_id") or "") in self._ai_busy_threads
            conv["_display"] = _conversation_display_fields(conv, self.paths.media_dir)
        self._conversations = conversations
        self._filtered_thread_count = len(conversations)

        total_count = len(all_conversations)
        is_filtering = bool(self._thread_search or self._thread_filter != "all" or self._conversation_state_filter != "all")
        self.thread_count_badge.setText(
            f"{self._filtered_thread_count}/{total_count}" if is_filtering else str(total_count)
        )
        any_unread = any(int(c.get("unread_count") or 0) > 0 for c in all_conversations)
        self.mark_all_read_btn.setVisible(any_unread)

        previous_thread = self.current_thread
        if not conversations:
            self.conversation_list.clear()
            self.current_thread = None
            self._current_conversation = None
            self.chat_header.hide()
            self._close_board()
            self._close_members()
            self._close_conversation_search()
            self.ai_typing_banner.hide()
            self._sync_composer_thread(None)
            self._clear_messages()
            self.content_stack.setCurrentIndex(1)
            if total_count > 0:
                self.empty_label.setText("Không tìm thấy hội thoại phù hợp")
                self.empty_hint.setText("Thử đổi từ khóa tìm kiếm hoặc chọn bộ lọc khác.")
                self.reset_filter_btn.show()
            else:
                self.empty_label.setText("Chưa có tin nhắn nào được lưu")
                self.empty_hint.setText(EMPTY_HINT)
                self.reset_filter_btn.hide()
            return

        self.reset_filter_btn.hide()
        self.content_stack.setCurrentIndex(0)

        target_thread = previous_thread if any(c["thread_id"] == previous_thread for c in conversations) else conversations[0]["thread_id"]
        target_conv = next((c for c in conversations if c["thread_id"] == target_thread), conversations[0])
        existing_items: dict[str, QListWidgetItem] = {}
        for index in range(self.conversation_list.count()):
            item = self.conversation_list.item(index)
            value = item.data(Qt.UserRole) if item else None
            if isinstance(value, dict) and value.get("thread_id"):
                existing_items[str(value["thread_id"])] = item

        self.conversation_list.blockSignals(True)
        self.conversation_list.setUpdatesEnabled(False)
        try:
            desired_ids = {str(conv["thread_id"]) for conv in conversations}
            for row in range(self.conversation_list.count() - 1, -1, -1):
                item = self.conversation_list.item(row)
                value = item.data(Qt.UserRole) if item else None
                tid = str(value.get("thread_id") or "") if isinstance(value, dict) else ""
                if tid not in desired_ids:
                    self.conversation_list.takeItem(row)
                    existing_items.pop(tid, None)

            selected_row = 0
            for index, conv in enumerate(conversations):
                tid = str(conv["thread_id"])
                item = existing_items.get(tid)
                if item is None:
                    item = QListWidgetItem()
                    item.setSizeHint(QSize(0, 76))
                    item.setData(Qt.UserRole, conv)
                    self.conversation_list.insertItem(index, item)
                else:
                    current_row = self.conversation_list.row(item)
                    if current_row != index:
                        self.conversation_list.takeItem(current_row)
                        self.conversation_list.insertItem(index, item)
                    old_conv = item.data(Qt.UserRole)
                    if not isinstance(old_conv, dict) or _conversation_signature(old_conv) != _conversation_signature(conv):
                        item.setData(Qt.UserRole, conv)
                if tid == target_thread:
                    selected_row = index

            if previous_thread is None and self._suppress_initial_selection:
                self.conversation_list.setCurrentRow(-1)
                self.current_thread = None
            else:
                self.conversation_list.setCurrentRow(selected_row)
                self.current_thread = target_thread
        finally:
            self.conversation_list.setUpdatesEnabled(True)
            self.conversation_list.blockSignals(False)
        self.conversation_list.viewport().update()

        if previous_thread is None and self._suppress_initial_selection:
            self._current_conversation = None
            self.chat_header.hide()
            self._close_board()
            self._close_members()
            self._close_conversation_search()
            self.ai_typing_banner.hide()
            self._sync_composer_thread(None)
            self._clear_messages()
            self.content_stack.setCurrentIndex(1)
            self.empty_label.setText("Chọn một hội thoại để bắt đầu")
            self.empty_hint.setText("Chọn một hội thoại từ danh sách bên trái để xem tin nhắn.")
            self.reset_filter_btn.hide()
            return

        self._update_chat_header(target_conv)
        self.chat_header.show()
        if refresh_messages:
            self.refresh_messages(scroll_bottom=(target_thread != previous_thread))
        self._prefetch_top_conversations(conversations, exclude_thread=target_thread)

    def _update_chat_header(self, conv: dict[str, Any]) -> None:
        self._current_conversation = conv
        name = str(conv.get("name") or conv.get("thread_id") or "Hội thoại")
        tid = str(conv.get("thread_id") or "")
        is_group = conv.get("kind") == "group"
        member_count = int(conv.get("member_count") or 0)
        rel = str(conv.get("avatar_path") or "")
        av_path = (self.paths.media_dir / rel) if rel else None
        member_paths = [
            self.paths.media_dir / str(m["path"])
            for m in (conv.get("member_avatars") or [])
            if isinstance(m, dict) and m.get("path")
        ]
        _call_method(
            self.header_avatar,
            "set_identity",
            name,
            tid or name,
            is_group=is_group,
            avatar_path=av_path,
            member_count=member_count,
            member_avatar_paths=member_paths,
        )
        self.header_title.setText(name)
        self.header_title.setToolTip(name)
        msg_count = int(conv.get("message_count") or 0)
        recalled_count = int(conv.get("recalled_count") or 0)
        unread_count = int(conv.get("unread_count") or 0)
        parts = [f"Nhóm ({member_count} thành viên)" if is_group and member_count else ("Nhóm" if is_group else "Cá nhân"), f"{msg_count} tin nhắn"]
        if unread_count > 0:
            parts.append(f"{unread_count} chưa đọc")
        if recalled_count > 0:
            parts.append(f"{recalled_count} bị thu hồi")
        sub_text = " • ".join(parts)
        self.header_sub.setText(sub_text)
        self.header_sub.setToolTip(sub_text)
        self.thread_read_btn.setEnabled(unread_count > 0)
        self._refresh_backfill_ui()
        if is_group:
            self.board_btn.show()
            self.members_btn.show()
            if self.board_panel.isVisible() and self._board_thread_id != tid:
                self._board_thread_id = tid
                _call_method(self.board_panel, "set_thread", name)
                board_items = _call_method(self.storage, "list_board_items", self.account_id, tid, default=[])
                _call_method(self.board_panel, "set_items", board_items)
                self._request_board()
            if self.member_panel.isVisible() and self._member_thread_id != tid:
                self._member_thread_id = tid
                extra = _call_method(self.storage, "get_group_member_extra", self.account_id, tid, default={})
                _call_method(self.member_panel, "set_thread", name, extra)
                members, pending = self._attach_member_avatar_paths(
                    _call_method(self.storage, "list_group_members", self.account_id, tid, default=[]),
                    _call_method(self.storage, "list_pending_group_members", self.account_id, tid, default=[]),
                )
                _call_method(self.member_panel, "set_items", members, pending, extra)
                self._request_members()
        else:
            self._close_board()
            self.board_btn.hide()
            self._close_members()
            self.members_btn.hide()
        self.export_btn.setEnabled(bool(tid))
        self._update_ai_toggle_button(bool(conv.get("ai_enabled")))
        self._refresh_ai_typing_banner()
        self._sync_composer_thread(conv)
        self._update_header_responsiveness()

    def _on_conversation_clicked(self, item: QListWidgetItem | None) -> None:
        if not item:
            return
        conv = item.data(Qt.UserRole)
        if not isinstance(conv, dict):
            return
        tid = str(conv.get("thread_id") or "")
        if not tid or tid != self.current_thread:
            return
        self._update_chat_header(conv)
        self.chat_header.show()
        self.content_stack.setCurrentIndex(0)
        if self._rendered_thread != tid:
            self.refresh_messages(scroll_bottom=True)

    def _exec_conversation_menu(self, menu: QMenu, global_pos):
        return menu.exec(global_pos)

    def _show_conversation_context_menu(self, pos) -> None:
        item = self.conversation_list.itemAt(pos)
        if not item:
            return
        conv = item.data(Qt.UserRole)
        if not isinstance(conv, dict):
            return
        tid = str(conv.get("thread_id") or "")
        if not tid:
            return
        unread_count = int(conv.get("unread_count") or 0)
        ai_enabled = bool(conv.get("ai_enabled"))
        menu = QMenu(self)
        act_read = menu.addAction("Đánh dấu đã đọc")
        act_read.setEnabled(unread_count > 0)
        act_unread = menu.addAction("Đánh dấu chưa đọc")
        act_unread.setEnabled(unread_count == 0)
        menu.addSeparator()
        is_pinned = bool(conv.get("is_pinned"))
        is_muted = bool(conv.get("is_muted"))
        is_archived = bool(conv.get("is_archived"))
        act_pin = menu.addAction("Bỏ ghim hội thoại" if is_pinned else "Ghim hội thoại")
        act_mute = menu.addAction("Bật thông báo" if is_muted else "Tắt thông báo")
        act_archive = menu.addAction("Bỏ lưu trữ" if is_archived else "Lưu trữ hội thoại")
        act_labels = menu.addAction("Nhãn hội thoại…")
        menu.addSeparator()
        act_delete = menu.addAction("Xóa hội thoại…")
        menu.addSeparator()
        act_search = menu.addAction("Tìm trong hội thoại…")
        act_export = menu.addAction("Xuất hội thoại…")
        menu.addSeparator()
        act_ai = menu.addAction("Tắt Trợ lý AI cho hội thoại này" if ai_enabled else "Bật Trợ lý AI cho hội thoại này")
        self._context_thread_id = tid
        menu.addAction(self.ai_settings_action)
        chosen = self._exec_conversation_menu(menu, self.conversation_list.viewport().mapToGlobal(pos))
        self._context_thread_id = None
        if chosen == act_read:
            self._mark_thread_read_by_id(tid)
        elif chosen == act_unread:
            self._mark_thread_unread_by_id(tid)
        elif chosen in {act_pin, act_mute, act_archive}:
            action = "pin" if chosen is act_pin else ("mute" if chosen is act_mute else "archive")
            value = (not is_pinned) if action == "pin" else ((not is_muted) if action == "mute" else (not is_archived))
            self.conversationActionRequested.emit({
                "action": action,
                "threadId": tid,
                "threadKind": str(conv.get("kind") or "user"),
                "value": value,
            })
        elif chosen == act_labels:
            label_ids = self._choose_conversation_labels(conv)
            if label_ids is not None:
                self.conversationActionRequested.emit({
                    "action": "labels",
                    "threadId": tid,
                    "threadKind": str(conv.get("kind") or "user"),
                    "labelIds": label_ids,
                })
        elif chosen == act_delete:
            answer = QMessageBox.question(
                self,
                "Xóa hội thoại",
                "Xóa hội thoại này trên Zalo? Hành động này không thể hoàn tác.",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer == QMessageBox.Yes:
                self.conversationActionRequested.emit({
                    "action": "delete",
                    "threadId": tid,
                    "threadKind": str(conv.get("kind") or "user"),
                })
        elif chosen == act_search:
            self._open_search_for_thread(tid)
        elif chosen == act_export:
            self.exportConversationRequested.emit(tid)
        elif chosen == act_ai:
            if tid == self.current_thread:
                self._on_ai_toggle_clicked(not ai_enabled)
            else:
                self.set_conversation_ai_enabled(tid, not ai_enabled)
                self.aiToggleRequested.emit(tid, not ai_enabled)

    def _request_ai_settings(self) -> None:
        tid = self._context_thread_id or self.current_thread or ""
        if tid:
            self.aiSettingsRequested.emit(tid)

    def _on_conversation_changed(self, current: QListWidgetItem | None, previous: QListWidgetItem | None) -> None:
        if not current:
            return
        conv = current.data(Qt.UserRole)
        if not isinstance(conv, dict):
            return
        tid = str(conv.get("thread_id") or "")
        if not tid:
            return
        switching = tid != self.current_thread
        if switching:
            self._pending_reveal_message_id = None
        self.current_thread = tid
        self._update_chat_header(conv)
        self.chat_header.show()
        self.content_stack.setCurrentIndex(0)
        if switching and self.search_panel.isVisible():
            _call_method(self.search_panel, "set_thread", tid, str(conv.get("name") or tid))
        self.refresh_messages(scroll_bottom=switching)

    # ------------------------------------------------------------------
    # Message Rendering (Incremental + Stashed Switch + Async Initial)
    # ------------------------------------------------------------------

    def _page_stash_key(self, thread_id: str, filter_key: tuple[bool, str]) -> tuple[str, str, bool, str]:
        return (self.account_id, thread_id, bool(filter_key[0]), str(filter_key[1]))

    def _new_message_host(self) -> tuple[QWidget, QVBoxLayout]:
        host = QWidget(self)
        host.setObjectName("ScrollHost")
        layout = QVBoxLayout(host)
        layout.setContentsMargins(24, 16, 24, 22)
        layout.setAlignment(Qt.AlignBottom)
        layout.setSpacing(0)
        return host, layout

    def _reset_message_metadata(self) -> None:
        self._prepend_generation += 1
        self._prepend_timer.stop()
        self._pending_prepend_messages.clear()
        self._pending_prepend_media.clear()
        self._message_cards.clear()
        self._message_rows.clear()
        self._media_cards.clear()
        self._rendered_messages = []
        self._rendered_thread = None
        self._rendered_filter = None
        self._rendered_thread_version = None
        self._rendered_signature = []
        self._session_unread_ids.clear()
        self._unread_divider_shown = False
        self._unread_divider_widget = None
        self._first_unread_row = None
        self._last_date_key = None
        self._last_sender_id = None
        self._last_message_self = False
        self._last_msg_ts = None
        self._pending_unread_scroll = False
        self._has_more_messages = False
        self._oldest_cursor = None
        self._loading_older = False
        self._older_distance_from_bottom = 0
        self._older_anchor = None
        self._prepend_anchor = None
        self._load_more_btn = None

    def _deactivate_message_media(self) -> None:
        for card in self._message_cards.values():
            card.deactivate_media()

    def _stash_active_page(self) -> None:
        if (
            self._stash_host is None
            or self._rendered_thread is None
            or self._rendered_filter is None
            or not self._rendered_messages
        ):
            return
        self._prepend_generation += 1
        self._prepend_timer.stop()
        self._pending_prepend_messages.clear()
        self._pending_prepend_media.clear()
        self._deactivate_message_media()
        bar = self.scroll.verticalScrollBar()
        scroll_val = bar.value()
        dist_from_bottom = max(0, bar.maximum() - scroll_val)
        key = self._page_stash_key(self._rendered_thread, self._rendered_filter[:2])
        old = self._page_stash.pop(key, None)
        if old is not None:
            old["host"].deleteLater()
        host = self.scroll.takeWidget()
        if host is None:
            return
        host.setParent(self._stash_host)
        host.hide()
        self._page_stash[key] = {
            "host": host,
            "layout": self.messages_layout,
            "rendered_thread": self._rendered_thread,
            "rendered_filter": self._rendered_filter,
            "rendered_thread_version": self._rendered_thread_version,
            "rendered_messages": list(self._rendered_messages),
            "rendered_signature": list(self._rendered_signature),
            "message_cards": dict(self._message_cards),
            "message_rows": dict(self._message_rows),
            "media_cards": dict(self._media_cards),
            "session_unread_ids": set(self._session_unread_ids),
            "unread_divider_shown": self._unread_divider_shown,
            "unread_divider_widget": self._unread_divider_widget,
            "first_unread_row": self._first_unread_row,
            "last_date_key": self._last_date_key,
            "last_sender_id": self._last_sender_id,
            "last_message_self": self._last_message_self,
            "last_msg_ts": self._last_msg_ts,
            "has_more_messages": self._has_more_messages,
            "oldest_cursor": self._oldest_cursor,
            "load_more_btn": self._load_more_btn,
            "scroll_val": scroll_val,
            "dist_from_bottom": dist_from_bottom,
        }
        while len(self._page_stash) > PAGE_STASH_SIZE:
            _evicted_key, evicted = self._page_stash.popitem(last=False)
            for card in evicted["message_cards"].values():
                card.destroy_media()
            evicted["host"].deleteLater()
        self.messages_host, self.messages_layout = self._new_message_host()
        self.scroll.setWidget(self.messages_host)
        self._reset_message_metadata()

    def _restore_stashed_page(self, entry: dict[str, Any]) -> None:
        self._reset_message_metadata()
        old_host = self.scroll.takeWidget()
        if old_host is not None:
            old_host.deleteLater()
        host = entry["host"]
        host.setParent(self.scroll)
        host.show()
        self.messages_host = host
        self.messages_layout = entry["layout"]
        self.scroll.setWidget(host)
        self._rendered_thread = entry["rendered_thread"]
        self._rendered_filter = entry["rendered_filter"]
        self._rendered_thread_version = entry["rendered_thread_version"]
        self._rendered_messages = entry["rendered_messages"]
        self._rendered_signature = entry["rendered_signature"]
        self._message_cards = entry["message_cards"]
        self._message_rows = entry["message_rows"]
        self._media_cards = entry["media_cards"]
        self._session_unread_ids = entry["session_unread_ids"]
        self._unread_divider_shown = entry["unread_divider_shown"]
        self._unread_divider_widget = entry["unread_divider_widget"]
        self._first_unread_row = entry["first_unread_row"]
        self._last_date_key = entry["last_date_key"]
        self._last_sender_id = entry["last_sender_id"]
        self._last_message_self = entry["last_message_self"]
        self._last_msg_ts = entry["last_msg_ts"]
        self._has_more_messages = entry["has_more_messages"]
        self._oldest_cursor = entry["oldest_cursor"]
        self._load_more_btn = entry["load_more_btn"]
        self._saved_scroll_val = int(entry.get("scroll_val") or 0)
        self._saved_dist_from_bottom = int(entry.get("dist_from_bottom") or 0)
        self._set_loading(False)
        self._schedule_scroll("restore")
        self._schedule_thumbnail_activation()

    def _activate_message_page(
        self,
        thread_id: str,
        filter_key: tuple[bool, str],
        *,
        force_rebuild: bool,
        scroll_bottom: bool,
    ) -> bool:
        if self._rendered_thread is not None and self._rendered_thread != thread_id:
            self._stash_active_page()
        key = self._page_stash_key(thread_id, filter_key)
        entry = self._page_stash.pop(key, None)
        if entry is None:
            return False
        if force_rebuild:
            for card in entry["message_cards"].values():
                card.destroy_media()
            entry["host"].deleteLater()
            return False
        self._restore_stashed_page(entry)
        if scroll_bottom:
            self._schedule_scroll("bottom")
        return True

    def _clear_messages(self) -> None:
        self._auto_read_timer.stop()
        self._thumbnail_timer.stop()
        for card in self._message_cards.values():
            card.destroy_media()
        self._reset_message_metadata()
        while self.messages_layout.count():
            item = self.messages_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
            elif item.layout():
                item.layout().deleteLater()
        self.scroll_bottom_btn.hide()

    def _position_loading_indicator(self) -> None:
        if not self.loading_indicator.isVisible():
            return
        vp = self.scroll.viewport()
        self.loading_indicator.adjustSize()
        x = max(12, (vp.width() - self.loading_indicator.width()) // 2)
        self.loading_indicator.move(x, 14)
        self.loading_indicator.raise_()

    def _set_loading(self, loading: bool, text: str = "Đang tải tin nhắn…") -> None:
        self._loading_initial = bool(loading)
        if loading:
            self.loading_indicator.setText(text)
            self.loading_indicator.show()
            self._position_loading_indicator()
        else:
            self.loading_indicator.hide()

    def _message_signature(self, msg: dict[str, Any]) -> tuple[Any, ...]:
        reactions = tuple(
            (str(r.get("icon") or ""), int(r.get("count") or 0))
            for r in (msg.get("reactions") or [])
        )
        return (
            str(msg.get("message_id") or ""),
            bool(msg.get("is_recalled")),
            int(msg.get("recalled_at_ms") or 0),
            str(msg.get("text") or ""),
            str(msg.get("sender_name") or ""),
            str(msg.get("sender_avatar_path") or ""),
            bool(msg.get("sender_is_admin")),
            str(msg.get("delivery_status") or ""),
            reactions,
        )

    def _should_show_header(self, msg: dict[str, Any], prev_sender_id: str | None, prev_is_self: bool, prev_ts: int | None, date_changed: bool) -> bool:
        if _message_is_self(msg):
            return False
        sender_id = str(msg.get("sender_id") or "")
        ts_ms = msg.get("server_ts_ms") or msg.get("received_at_ms")
        gap_ok = bool(ts_ms and prev_ts and (ts_ms - prev_ts) <= 5 * 60 * 1000)
        return date_changed or prev_is_self or sender_id != prev_sender_id or not gap_ok

    def _row_spacing_from(
        self,
        msg: dict[str, Any],
        prev_msg: dict[str, Any] | None,
        show_header: bool,
        date_changed: bool,
    ) -> int:
        if prev_msg is None or date_changed:
            return 0
        if _message_is_self(msg):
            if not _message_is_self(prev_msg):
                return 10
            ts_ms = msg.get("server_ts_ms") or msg.get("received_at_ms")
            prev_ts = prev_msg.get("server_ts_ms") or prev_msg.get("received_at_ms")
            gap_ok = bool(ts_ms and prev_ts and (ts_ms - prev_ts) <= 5 * 60 * 1000)
            return 4 if gap_ok else 10
        return 10 if show_header else 4

    def _create_message_row(
        self,
        msg: dict[str, Any],
        media_items: list[dict[str, Any]],
        show_header: bool,
        is_unread: bool,
        *,
        auto_request_thumbnails: bool = False,
        spacing_top: int | None = None,
    ) -> tuple[MessageRowWidget, MessageCardWidget]:
        mid = str(msg["message_id"])
        card = MessageCardWidget(
            self.paths,
            msg,
            media_items,
            self._pixmap_cache,
            show_header=show_header,
            is_unread_highlight=is_unread,
            theme=self._theme,
            on_open=self.openMedia.emit,
            on_folder=self.openFolder.emit,
            on_retry=self.retryMedia.emit,
            on_preview=self._open_image_preview,
            parent=self.messages_host,
            auto_request_thumbnails=auto_request_thumbnails,
            thumbnail_generation=self._message_generation,
            on_save=self.saveMedia.emit,
            on_reply=self.replyRequested.emit,
            on_add_sticker=self.stickerImportRequested.emit,
        )
        card._interaction_handler = self._on_message_interaction
        row = MessageRowWidget(self.paths, msg, card, show_header, self._theme, self.messages_host)
        if spacing_top is not None:
            row.set_group_spacing(spacing_top)
        self._message_cards[mid] = card
        self._message_rows[mid] = row
        self._track_media_cards(card)
        return row, card

    def _choose_conversation_labels(self, conv: dict[str, Any]) -> list[str] | None:
        known: dict[str, str] = {}
        for label in conv.get("labels") or []:
            if isinstance(label, dict) and label.get("id") is not None:
                known[str(label["id"])] = str(label.get("text") or label["id"])
        for other in self._conversations:
            for label in other.get("labels") or []:
                if isinstance(label, dict) and label.get("id") is not None:
                    known.setdefault(str(label["id"]), str(label.get("text") or label["id"]))
        current = {str(label.get("id")) for label in conv.get("labels") or [] if isinstance(label, dict)}
        dialog = QDialog(self)
        dialog.setWindowTitle("Nhãn hội thoại")
        layout = QVBoxLayout(dialog)
        if not known:
            hint = QLabel("Zalo chưa có nhãn nào. Hãy tạo nhãn trên ứng dụng Zalo trước.", dialog)
            hint.setWordWrap(True)
            layout.addWidget(hint)
            close_button = QPushButton("Đóng", dialog)
            close_button.clicked.connect(dialog.reject)
            layout.addWidget(close_button)
            dialog.exec()
            return None
        checks: list[tuple[QCheckBox, str]] = []
        for label_id, text in sorted(known.items(), key=lambda item: item[1]):
            check = QCheckBox(text, dialog)
            check.setChecked(label_id in current)
            layout.addWidget(check)
            checks.append((check, label_id))
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_button = QPushButton("Huỷ", dialog)
        save_button = QPushButton("Lưu", dialog)
        save_button.setDefault(True)
        buttons.addWidget(cancel_button)
        buttons.addWidget(save_button)
        layout.addLayout(buttons)
        cancel_button.clicked.connect(dialog.reject)
        save_button.clicked.connect(dialog.accept)
        if dialog.exec() != QDialog.Accepted:
            return None
        return [label_id for check, label_id in checks if check.isChecked()]

    def _on_composer_typing(self) -> None:
        if self.current_thread:
            self.typingPingRequested.emit(self.current_thread)

    def _on_message_interaction(self, action: str, payload: dict[str, Any]) -> None:
        thread_id = str(payload.get("threadId") or self.current_thread or "")
        if not thread_id:
            return
        if not payload.get("threadKind"):
            conversation = self.storage.get_conversation(self.account_id, thread_id)
            payload["threadKind"] = str(conversation.get("kind") or "") if isinstance(conversation, dict) else ""
        if payload.get("threadKind") not in {"user", "group"}:
            return
        if action == "message.forward":
            targets = self._choose_forward_targets()
            if targets:
                self.forwardRequested.emit({**payload, "targets": targets})
            return
        signal_map = {
            "react.add": self.reactRequested,
            "react.remove": self.reactRequested,
            "message.undo": self.undoRequested,
            "message.delete": self.deleteRequested,
        }
        signal = signal_map.get(action)
        if signal is None:
            return
        payload["remove"] = action == "react.remove"
        signal.emit(payload)

    def _choose_forward_targets(self) -> list[dict[str, str]]:
        dialog = QDialog(self)
        dialog.setWindowTitle("Chuyển tiếp tin nhắn")
        dialog.setAccessibleName("Chọn hội thoại để chuyển tiếp")
        dialog.resize(420, 480)
        layout = QVBoxLayout(dialog)
        hint = QLabel("Chọn một hoặc nhiều hội thoại:", dialog)
        layout.addWidget(hint)
        search = QLineEdit(dialog)
        search.setPlaceholderText("Tìm hội thoại…")
        layout.addWidget(search)
        listing = QListWidget(dialog)
        listing.setSelectionMode(QListWidget.MultiSelection)
        listing.setAccessibleName("Danh sách hội thoại chuyển tiếp")
        layout.addWidget(listing, 1)
        for conversation in self._conversations:
            thread_id = str(conversation.get("thread_id") or "")
            if not thread_id:
                continue
            item = QListWidgetItem(str(conversation.get("name") or thread_id))
            item.setData(Qt.UserRole, {
                "threadId": thread_id,
                "threadKind": str(conversation.get("kind") or "user"),
            })
            if thread_id == self.current_thread:
                item.setSelected(True)
            listing.addItem(item)
        search.textChanged.connect(
            lambda text: [
                listing.item(index).setHidden(bool(text) and text.lower() not in listing.item(index).text().lower())
                for index in range(listing.count())
            ]
        )
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_button = QPushButton("Huỷ", dialog)
        cancel_button.setAccessibleName("Huỷ chuyển tiếp")
        send_button = QPushButton("Chuyển tiếp", dialog)
        send_button.setDefault(True)
        send_button.setAccessibleName("Xác nhận chuyển tiếp")
        buttons.addWidget(cancel_button)
        buttons.addWidget(send_button)
        layout.addLayout(buttons)
        cancel_button.clicked.connect(dialog.reject)
        send_button.clicked.connect(dialog.accept)
        if dialog.exec() != QDialog.Accepted:
            return []
        targets = []
        for item in listing.selectedItems():
            data = item.data(Qt.UserRole)
            if isinstance(data, dict):
                targets.append({"threadId": str(data["threadId"]), "threadKind": str(data["threadKind"])})
        return targets[:10]

    def _track_media_cards(self, card: MessageCardWidget) -> None:
        for media_id, widget in card.media_widgets.items():
            self._media_cards[media_id] = widget

    def _untrack_media_cards(self, card: MessageCardWidget) -> None:
        for media_id, widget in list(card.media_widgets.items()):
            if self._media_cards.get(media_id) is widget:
                self._media_cards.pop(media_id, None)

    def _visible_viewport_rect(self) -> QRect:
        viewport = self.scroll.viewport()
        offset = self.messages_host.mapTo(viewport, QPoint(0, 0))
        rect = QRect(QPoint(-offset.x(), -offset.y()), viewport.size())
        return rect.adjusted(0, -180, 0, 240)

    def _schedule_thumbnail_activation(self) -> None:
        if self._message_cards:
            self._thumbnail_timer.start()

    def _activate_visible_thumbnails(self) -> None:
        if not self._message_cards:
            return
        visible_rect = self._visible_viewport_rect()
        for mid, row in list(self._message_rows.items()):
            if not row.isVisible():
                continue
            row_rect = row.geometry()
            card = self._message_cards.get(mid)
            if card is None:
                continue
            if not row_rect.isValid() or row_rect.intersects(visible_rect):
                card.activate_thumbnails()
            else:
                card.deactivate_thumbnails()

    def _cache_key(self, thread_id: str, filter_key: tuple[bool, str], before: tuple[int, int, str] | None = None) -> tuple[Any, ...]:
        return (self.account_id, thread_id, filter_key[0], filter_key[1], before)

    def _get_cached_thread_page(
        self,
        thread_id: str,
        filter_key: tuple[bool, str],
        thread_version: Any,
        before: tuple[int, int, str] | None = None,
    ) -> dict[str, Any] | None:
        if thread_version is None:
            return None
        key = self._cache_key(thread_id, filter_key, before)
        entry = self._thread_data_cache.get(key)
        if not entry or entry.get("thread_version") != thread_version:
            return None
        self._thread_data_cache.move_to_end(key)
        return entry

    def _store_cached_thread_page(
        self,
        thread_id: str,
        filter_key: tuple[bool, str],
        thread_version: Any,
        page: dict[str, Any],
        before: tuple[int, int, str] | None = None,
    ) -> None:
        if thread_version is None:
            return
        key = self._cache_key(thread_id, filter_key, before)
        self._thread_data_cache[key] = {
            "thread_version": thread_version,
            "messages": list(page["messages"]),
            "media_map": dict(page["media_map"]),
            "has_more": bool(page["has_more"]),
        }
        self._thread_data_cache.move_to_end(key)
        while len(self._thread_data_cache) > THREAD_DATA_CACHE_SIZE:
            self._thread_data_cache.popitem(last=False)

    def _ensure_load_more_button(self) -> None:
        if not self._has_more_messages:
            if self._load_more_btn is not None:
                self._load_more_btn.hide()
                self.messages_layout.removeWidget(self._load_more_btn)
                self._load_more_btn.deleteLater()
                self._load_more_btn = None
            return
        if self._load_more_btn is None:
            btn = QPushButton("Tải thêm tin nhắn cũ hơn", self.messages_host)
            btn.setObjectName("SmallAction")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(self._load_older_messages)
            self._load_more_btn = btn
            self.messages_layout.insertWidget(0, btn, 0, Qt.AlignCenter)
        self._load_more_btn.setEnabled(not self._loading_older)
        self._load_more_btn.setText("Đang tải tin nhắn cũ hơn…" if self._loading_older else "Tải thêm tin nhắn cũ hơn")
        self._load_more_btn.show()

    def _capture_scroll_anchor(self) -> tuple[QWidget, int, int, int] | None:
        bar = self.scroll.verticalScrollBar()
        scroll_val = bar.value()
        for idx in range(self.messages_layout.count()):
            widget = self.messages_layout.itemAt(idx).widget()
            if widget is None or widget is self._load_more_btn or not widget.isVisible():
                continue
            if widget.y() + widget.height() >= scroll_val:
                return (widget, widget.y(), scroll_val, max(0, bar.maximum() - scroll_val))
        return None

    def _restore_scroll_anchor(self, anchor: tuple[QWidget, int, int, int] | None) -> bool:
        if anchor is None:
            return False
        widget, old_y, old_scroll, old_dist = anchor
        try:
            if not widget.isVisible():
                return False
            new_y = widget.y()
        except RuntimeError:
            return False
        bar = self.scroll.verticalScrollBar()
        if new_y != old_y:
            bar.setValue(max(0, min(bar.maximum(), old_scroll + (new_y - old_y))))
        else:
            bar.setValue(max(0, min(bar.maximum(), bar.maximum() - old_dist)))
        return True

    def _load_older_messages(self) -> None:
        if not self.current_thread or self._loading_older or not self._has_more_messages or self._oldest_cursor is None:
            return
        if self._pending_prepend_messages:
            self._flush_pending_prepend()
        thread_id = self.current_thread
        filter_key = (self._recalled_only, self._msg_search)
        thread_version = self._storage_thread_version(thread_id)
        bar = self.scroll.verticalScrollBar()
        self._older_distance_from_bottom = max(0, bar.maximum() - bar.value())
        self._older_anchor = self._capture_scroll_anchor()
        self._loading_older = True
        self._ensure_load_more_button()

        cached = self._get_cached_thread_page(thread_id, filter_key, thread_version, before=self._oldest_cursor)
        if cached is not None:
            self._apply_loaded_page(
                self._message_generation,
                "older",
                {
                    "messages": cached["messages"],
                    "media_map": cached["media_map"],
                    "has_more": cached["has_more"],
                    "thread_id": thread_id,
                    "mode": "older",
                    "before": self._oldest_cursor,
                    "thread_version": thread_version,
                },
                store_cache=False,
            )
            return

        task = _MessageLoadTask(
            self.storage,
            self.account_id,
            thread_id,
            self._message_generation,
            "older",
            self._load_result,
            before=self._oldest_cursor,
            recalled_only=self._recalled_only,
            search_query=self._msg_search,
            thread_version=thread_version,
        )
        self._load_pool.start(task)

    def _prefetch_top_conversations(self, conversations: list[dict[str, Any]], *, exclude_thread: str | None) -> None:
        if self._recalled_only or self._msg_search:
            return
        filter_key = (False, "")
        candidates = [
            str(conv["thread_id"])
            for conv in conversations[:5]
            if str(conv.get("thread_id") or "") and str(conv.get("thread_id")) != exclude_thread
        ][:3]
        for tid in candidates:
            if self._page_stash_key(tid, filter_key) in self._page_stash:
                continue
            thread_version = self._storage_thread_version(tid)
            if self._get_cached_thread_page(tid, filter_key, thread_version, before=None) is not None:
                continue
            key = self._cache_key(tid, filter_key, None)
            if key in self._prefetch_pending:
                continue
            self._prefetch_generation += 1
            generation = self._prefetch_generation
            self._prefetch_pending[key] = generation
            task = _MessageLoadTask(
                self.storage,
                self.account_id,
                tid,
                generation,
                "prefetch",
                self._prefetch_result,
                before=None,
                recalled_only=False,
                search_query="",
                thread_version=thread_version,
            )
            self._load_pool.start(task)

    def _on_prefetch_page_loaded(self, generation: int, _mode: str, page: dict[str, Any]) -> None:
        tid = str(page.get("thread_id") or "")
        key = self._cache_key(tid, (False, ""), None)
        if self._prefetch_pending.get(key) == generation:
            self._prefetch_pending.pop(key, None)
        self._store_cached_thread_page(tid, (False, ""), page.get("thread_version"), page, before=None)

    def _on_prefetch_page_failed(self, generation: int, _mode: str, _error: str) -> None:
        for key, gen in list(self._prefetch_pending.items()):
            if gen == generation:
                self._prefetch_pending.pop(key, None)

    def _on_message_page_failed(self, generation: int, mode: str, _error: str) -> None:
        if generation != self._message_generation:
            return
        if mode == "initial":
            self._loading_context = None
            self._loading_thread_version = None
            self._set_loading(False)
            self._pending_reveal_message_id = None
        elif mode == "older":
            self._loading_older = False
            self._older_anchor = None
            self._ensure_load_more_button()

    def _on_message_page_loaded(self, generation: int, mode: str, page: dict[str, Any]) -> None:
        self._apply_loaded_page(generation, mode, page, store_cache=True)

    def _apply_loaded_page(
        self,
        generation: int,
        mode: str,
        page: dict[str, Any],
        *,
        store_cache: bool,
    ) -> None:
        if generation != self._message_generation:
            return
        thread_id = str(page.get("thread_id") or "")
        if thread_id != self.current_thread:
            return
        filter_key = (self._recalled_only, self._msg_search)
        if store_cache:
            self._store_cached_thread_page(
                thread_id,
                filter_key,
                page.get("thread_version"),
                page,
                before=page.get("before"),
            )

        messages: list[dict[str, Any]] = page["messages"]
        media_map: dict[str, list[dict[str, Any]]] = page["media_map"]
        has_more = bool(page["has_more"])

        if mode == "initial":
            self._loading_context = None
            self._loading_thread_version = None
            self._set_loading(False)
            self._has_more_messages = has_more
            self._oldest_cursor = self._message_cursor(messages[0]) if messages else None
            self._rebuild_messages(
                thread_id,
                filter_key,
                messages,
                media_map,
                scroll_bottom=self._loading_scroll_bottom,
                thread_version=page.get("thread_version"),
            )
            reveal_id = self._pending_reveal_message_id
            if reveal_id:
                self._pending_reveal_message_id = None
                self.reveal_message(reveal_id)
            return

        if mode == "older":
            self._loading_older = False
            self._has_more_messages = has_more
            self._ensure_load_more_button()
            if not messages:
                self._older_anchor = None
                return
            existing_ids = set(self._message_cards) | {
                str(msg.get("message_id") or "") for msg in self._pending_prepend_messages
            }
            older = [msg for msg in messages if str(msg["message_id"]) not in existing_ids]
            if not older:
                self._older_anchor = None
                return
            self._oldest_cursor = self._message_cursor(older[0])
            self._prepend_messages(older, media_map)
            self._rendered_thread_version = self._storage_thread_version(thread_id)

    def _start_initial_page_load(
        self,
        thread_id: str,
        filter_key: tuple[bool, str],
        thread_version: Any,
        *,
        scroll_bottom: bool,
    ) -> None:
        if (
            self._loading_initial
            and self._loading_context == (thread_id, filter_key)
            and self._loading_thread_version == thread_version
        ):
            self._loading_scroll_bottom = self._loading_scroll_bottom or scroll_bottom
            return
        self._message_generation += 1
        generation = self._message_generation
        self._loading_context = (thread_id, filter_key)
        self._loading_thread_version = thread_version
        self._loading_scroll_bottom = scroll_bottom

        cached = self._get_cached_thread_page(thread_id, filter_key, thread_version, before=None)
        if cached is not None:
            if self._rendered_thread != thread_id:
                self._clear_messages()
            self._apply_loaded_page(
                generation,
                "initial",
                {
                    "messages": cached["messages"],
                    "media_map": cached["media_map"],
                    "has_more": cached["has_more"],
                    "thread_id": thread_id,
                    "mode": "initial",
                    "before": None,
                    "thread_version": thread_version,
                },
                store_cache=False,
            )
            return

        if self._rendered_thread != thread_id:
            self._clear_messages()
        self._set_loading(True)
        task = _MessageLoadTask(
            self.storage,
            self.account_id,
            thread_id,
            generation,
            "initial",
            self._load_result,
            before=None,
            recalled_only=self._recalled_only,
            search_query=self._msg_search,
            thread_version=thread_version,
        )
        self._load_pool.start(task)

    def refresh_messages(self, force_rebuild: bool = False, scroll_bottom: bool = False) -> None:
        if not self.current_thread:
            self._clear_messages()
            return

        thread_id = self.current_thread
        filter_key = (self._recalled_only, self._msg_search)
        if self._rendered_thread != thread_id:
            self._activate_message_page(
                thread_id,
                filter_key,
                force_rebuild=force_rebuild,
                scroll_bottom=scroll_bottom,
            )
        thread_version = self._storage_thread_version(thread_id)
        if (
            not force_rebuild
            and self._rendered_thread == thread_id
            and self._rendered_filter == filter_key
            and thread_version is not None
            and self._rendered_thread_version == thread_version
        ):
            if scroll_bottom:
                self._schedule_scroll("bottom")
            return

        if force_rebuild or self._rendered_thread != thread_id or self._rendered_filter != filter_key:
            self._start_initial_page_load(thread_id, filter_key, thread_version, scroll_bottom=scroll_bottom)
            return

        raw_messages = _storage_list_messages(
            self.storage,
            self.account_id,
            thread_id,
            limit=INITIAL_PAGE_SIZE + 1,
            recalled_only=self._recalled_only,
            search_query=self._msg_search,
        )
        messages = raw_messages[-INITIAL_PAGE_SIZE:]
        media_map = _storage_list_media_for_messages(
            self.storage,
            self.account_id,
            [str(message["message_id"]) for message in messages],
        )
        self._store_cached_thread_page(
            thread_id,
            filter_key,
            thread_version,
            {"messages": messages, "media_map": media_map, "has_more": len(raw_messages) > INITIAL_PAGE_SIZE},
            before=None,
        )

        new_ids = [str(m["message_id"]) for m in messages]
        old_ids = [str(m["message_id"]) for m in self._rendered_messages]
        if not old_ids or not new_ids:
            self._has_more_messages = len(raw_messages) > INITIAL_PAGE_SIZE
            self._oldest_cursor = self._message_cursor(messages[0]) if messages else None
            self._rebuild_messages(
                thread_id,
                filter_key,
                messages,
                media_map,
                scroll_bottom=scroll_bottom,
                thread_version=thread_version,
            )
            return

        oldest_new_id = new_ids[0]
        if oldest_new_id in old_ids:
            overlap_idx = old_ids.index(oldest_new_id)
            if old_ids[overlap_idx:] == new_ids[: len(old_ids) - overlap_idx]:
                existing_slice = messages[: len(old_ids) - overlap_idx]
                appended_slice = messages[len(old_ids) - overlap_idx :]
                self._patch_existing_messages(existing_slice)
                if appended_slice:
                    self._append_messages(appended_slice, media_map)
                elif scroll_bottom:
                    self._schedule_scroll("bottom")
                self._rendered_thread_version = thread_version
                return

        self._has_more_messages = len(raw_messages) > INITIAL_PAGE_SIZE
        self._oldest_cursor = self._message_cursor(messages[0]) if messages else None
        self._rebuild_messages(
            thread_id,
            filter_key,
            messages,
            media_map,
            scroll_bottom=scroll_bottom,
            thread_version=thread_version,
        )

    def _patch_existing_messages(self, messages: list[dict[str, Any]]) -> None:
        id_to_index = {str(m["message_id"]): idx for idx, m in enumerate(self._rendered_messages)}
        for msg in messages:
            mid = str(msg["message_id"])
            idx = id_to_index.get(mid)
            if idx is None:
                continue
            new_sig = self._message_signature(msg)
            old_sig = self._rendered_signature[idx] if idx < len(self._rendered_signature) else None
            if new_sig == old_sig:
                continue
            prev_msg = self._rendered_messages[idx]
            card = self._message_cards.get(mid)
            if card:
                text_changed = str(prev_msg.get("text") or "") != str(msg.get("text") or "")
                sender_changed = str(prev_msg.get("sender_name") or "") != str(msg.get("sender_name") or "")
                if text_changed or sender_changed:
                    card.update_message(msg)
                else:
                    if not prev_msg.get("is_recalled") and msg.get("is_recalled"):
                        card.mark_recalled(msg)
                    if (prev_msg.get("reactions") or []) != (msg.get("reactions") or []):
                        card.update_reactions(msg.get("reactions") or [])
                    if str(prev_msg.get("delivery_status") or "") != str(msg.get("delivery_status") or ""):
                        card.set_delivery_status(str(msg.get("delivery_status") or "sent"))
            row = self._message_rows.get(mid)
            if row and (
                str(prev_msg.get("sender_name") or "") != str(msg.get("sender_name") or "")
                or str(prev_msg.get("sender_avatar_path") or "") != str(msg.get("sender_avatar_path") or "")
                or bool(prev_msg.get("sender_is_admin")) != bool(msg.get("sender_is_admin"))
            ):
                row.update_avatar(msg, self._theme)
            self._rendered_messages[idx] = msg
            if idx < len(self._rendered_signature):
                self._rendered_signature[idx] = new_sig

    def _rebuild_messages(
        self,
        thread_id: str,
        filter_key: tuple[bool, str],
        messages: list[dict[str, Any]],
        media_map: dict[str, list[dict[str, Any]]],
        scroll_bottom: bool,
        *,
        thread_version: Any = None,
    ) -> None:
        bar = self.scroll.verticalScrollBar()
        self._saved_scroll_val = bar.value()
        self._saved_dist_from_bottom = max(0, bar.maximum() - bar.value())
        has_more = self._has_more_messages
        oldest_cursor = self._oldest_cursor

        self._clear_messages()
        self._has_more_messages = has_more
        self._oldest_cursor = oldest_cursor
        self._rendered_thread = thread_id
        self._rendered_filter = filter_key
        self._rendered_thread_version = thread_version if thread_version is not None else self._storage_thread_version(thread_id)

        if not messages:
            self._ensure_load_more_button()
            empty = QLabel(
                "Không có tin nhắn khớp bộ lọc."
                if (self._recalled_only or self._msg_search)
                else "Chưa có tin nhắn trong hội thoại này.",
                self.messages_host,
            )
            empty.setObjectName("Muted")
            empty.setAlignment(Qt.AlignCenter)
            self.messages_layout.addWidget(empty)
            self.scroll_bottom_btn.hide()
            return

        self._register_session_unread(messages)

        visible_start = max(0, len(messages) - SYNC_RENDER_BATCH)
        older_messages = messages[:visible_start]
        visible_messages = messages[visible_start:]

        self.messages_host.setUpdatesEnabled(False)
        try:
            self._ensure_load_more_button()
            first_unread_idx = next((idx for idx, m in enumerate(visible_messages) if _message_is_unread(m)), None)
            prev_date_key: str | None = None
            prev_sender_id: str | None = None
            prev_is_self = False
            prev_ts: int | None = None
            prev_msg: dict[str, Any] | None = None

            for idx, msg in enumerate(visible_messages):
                mid = str(msg["message_id"])
                ts_ms = msg.get("server_ts_ms") or msg.get("received_at_ms")
                date_key, date_label = _date_group_key(ts_ms)
                date_changed = date_key != prev_date_key
                if date_changed:
                    divider = DateDividerLabel(date_label, theme=self._theme, parent=self.messages_host)
                    self.messages_layout.addWidget(divider)
                    prev_date_key = date_key

                if first_unread_idx is not None and idx == first_unread_idx and not self._unread_divider_shown:
                    unread_div = UnreadDividerLabel("Tin nhắn mới chưa đọc", theme=self._theme, parent=self.messages_host)
                    self.messages_layout.addWidget(unread_div)
                    self._unread_divider_widget = unread_div
                    self._unread_divider_shown = True

                show_header = self._should_show_header(msg, prev_sender_id, prev_is_self, prev_ts, date_changed)
                spacing_top = self._row_spacing_from(msg, prev_msg, show_header, date_changed)
                is_unread = mid in self._session_unread_ids
                row, _card = self._create_message_row(
                    msg,
                    media_map.get(mid, []),
                    show_header,
                    is_unread,
                    auto_request_thumbnails=False,
                    spacing_top=spacing_top,
                )
                if first_unread_idx is not None and idx == first_unread_idx:
                    self._first_unread_row = row
                self.messages_layout.addWidget(row)

                self._rendered_messages.append(msg)
                self._rendered_signature.append(self._message_signature(msg))
                prev_sender_id = str(msg.get("sender_id") or "")
                prev_is_self = _message_is_self(msg)
                prev_ts = ts_ms
                prev_msg = msg

            self._last_date_key = prev_date_key
            self._last_sender_id = prev_sender_id
            self._last_message_self = prev_is_self
            self._last_msg_ts = prev_ts
        finally:
            self.messages_host.setUpdatesEnabled(True)

        if older_messages:
            self._prepend_messages(older_messages, media_map)

        if self._first_unread_row is not None and scroll_bottom:
            self._pending_unread_scroll = True
            self._schedule_scroll("unread")
        elif scroll_bottom:
            self._schedule_scroll("bottom")
        else:
            self._schedule_scroll("restore")
        self._schedule_thumbnail_activation()

    def _prepend_messages(
        self,
        older_messages: list[dict[str, Any]],
        media_map: dict[str, list[dict[str, Any]]],
    ) -> None:
        if not older_messages:
            return
        self._register_session_unread(older_messages)
        for msg in older_messages:
            mid = str(msg["message_id"])
            self._pending_prepend_media[mid] = media_map.get(mid, [])
        self._pending_prepend_messages = older_messages + self._pending_prepend_messages
        self._prepend_generation += 1
        self._prepend_timer.start(16)

    def _flush_pending_prepend(self) -> None:
        self._prepend_timer.stop()
        while self._pending_prepend_messages:
            self._prepend_next_chunk(schedule_next=False)

    def _prepend_next_chunk(self, *, schedule_next: bool = True) -> None:
        if not self._pending_prepend_messages or not self._rendered_messages:
            self._older_anchor = None
            return
        gen = self._prepend_generation
        chunk = self._pending_prepend_messages[-ASYNC_CHUNK:]
        del self._pending_prepend_messages[-ASYNC_CHUNK:]

        self._prepend_anchor = self._older_anchor or self._capture_scroll_anchor()
        self._older_anchor = None
        bar = self.scroll.verticalScrollBar()
        self._saved_scroll_val = bar.value()
        self._saved_dist_from_bottom = max(0, bar.maximum() - bar.value())

        first_rendered = self._rendered_messages[0]
        first_rendered_id = str(first_rendered["message_id"])
        first_rendered_ts = first_rendered.get("server_ts_ms") or first_rendered.get("received_at_ms")
        first_rendered_date, _ = _date_group_key(first_rendered_ts)

        insert_pos = 1 if self._load_more_btn is not None and self.messages_layout.indexOf(self._load_more_btn) == 0 else 0
        if (
            self.messages_layout.count() > insert_pos
            and isinstance(self.messages_layout.itemAt(insert_pos).widget(), DateDividerLabel)
        ):
            old_divider = self.messages_layout.takeAt(insert_pos).widget()
            if old_divider:
                old_divider.deleteLater()

        self.messages_host.setUpdatesEnabled(False)
        try:
            prev_date_key: str | None = None
            prev_sender_id: str | None = None
            prev_is_self = False
            prev_ts: int | None = None
            prev_msg: dict[str, Any] | None = None

            for msg in chunk:
                mid = str(msg["message_id"])
                ts_ms = msg.get("server_ts_ms") or msg.get("received_at_ms")
                date_key, date_label = _date_group_key(ts_ms)
                date_changed = date_key != prev_date_key
                if date_changed:
                    divider = DateDividerLabel(date_label, theme=self._theme, parent=self.messages_host)
                    self.messages_layout.insertWidget(insert_pos, divider)
                    insert_pos += 1
                    prev_date_key = date_key

                show_header = self._should_show_header(msg, prev_sender_id, prev_is_self, prev_ts, date_changed)
                spacing_top = self._row_spacing_from(msg, prev_msg, show_header, date_changed)
                is_unread = mid in self._session_unread_ids
                row, _card = self._create_message_row(
                    msg,
                    self._pending_prepend_media.pop(mid, []),
                    show_header,
                    is_unread,
                    auto_request_thumbnails=False,
                    spacing_top=spacing_top,
                )
                self.messages_layout.insertWidget(insert_pos, row)
                insert_pos += 1

                prev_sender_id = str(msg.get("sender_id") or "")
                prev_is_self = _message_is_self(msg)
                prev_ts = ts_ms
                prev_msg = msg

            boundary_date_changed = first_rendered_date != prev_date_key
            if boundary_date_changed:
                _, first_date_label = _date_group_key(first_rendered_ts)
                divider = DateDividerLabel(first_date_label, theme=self._theme, parent=self.messages_host)
                self.messages_layout.insertWidget(insert_pos, divider)
                insert_pos += 1

            first_row = self._message_rows.get(first_rendered_id)
            if first_row:
                new_show_header = self._should_show_header(
                    first_rendered, prev_sender_id, prev_is_self, prev_ts, boundary_date_changed
                )
                first_row.set_show_header(new_show_header)
                first_row.set_group_spacing(
                    self._row_spacing_from(first_rendered, prev_msg, new_show_header, boundary_date_changed)
                )

            self._rendered_messages = chunk + self._rendered_messages
            self._rendered_signature = [self._message_signature(m) for m in chunk] + self._rendered_signature
        finally:
            self.messages_host.setUpdatesEnabled(True)

        self._schedule_scroll("prepend_keep")
        if schedule_next and self._pending_prepend_messages and gen == self._prepend_generation:
            self._prepend_timer.start(16)
        elif not self._pending_prepend_messages:
            self._schedule_thumbnail_activation()

    def _append_messages(
        self,
        new_messages: list[dict[str, Any]],
        media_map: dict[str, list[dict[str, Any]]],
    ) -> None:
        if not new_messages:
            return
        bar = self.scroll.verticalScrollBar()
        was_near_bottom = (bar.maximum() - bar.value()) <= UNREAD_BUTTON_DISTANCE
        self._register_session_unread(new_messages)

        self.messages_host.setUpdatesEnabled(False)
        try:
            prev_date_key = self._last_date_key
            prev_sender_id = self._last_sender_id
            prev_is_self = self._last_message_self
            prev_ts = self._last_msg_ts
            prev_msg = self._rendered_messages[-1] if self._rendered_messages else None

            for msg in new_messages:
                mid = str(msg["message_id"])
                if mid in self._message_cards:
                    continue
                ts_ms = msg.get("server_ts_ms") or msg.get("received_at_ms")
                date_key, date_label = _date_group_key(ts_ms)
                date_changed = date_key != prev_date_key
                if date_changed:
                    divider = DateDividerLabel(date_label, theme=self._theme, parent=self.messages_host)
                    self.messages_layout.addWidget(divider)
                    prev_date_key = date_key

                is_unread = mid in self._session_unread_ids
                if is_unread and not self._unread_divider_shown and not was_near_bottom:
                    unread_div = UnreadDividerLabel("Tin nhắn mới chưa đọc", theme=self._theme, parent=self.messages_host)
                    self.messages_layout.addWidget(unread_div)
                    self._unread_divider_widget = unread_div
                    self._unread_divider_shown = True

                show_header = self._should_show_header(msg, prev_sender_id, prev_is_self, prev_ts, date_changed)
                spacing_top = self._row_spacing_from(msg, prev_msg, show_header, date_changed)
                row, _card = self._create_message_row(
                    msg,
                    media_map.get(mid, []),
                    show_header,
                    is_unread,
                    auto_request_thumbnails=was_near_bottom,
                    spacing_top=spacing_top,
                )
                if is_unread and self._first_unread_row is None:
                    self._first_unread_row = row
                self.messages_layout.addWidget(row)

                self._rendered_messages.append(msg)
                self._rendered_signature.append(self._message_signature(msg))
                prev_sender_id = str(msg.get("sender_id") or "")
                prev_is_self = _message_is_self(msg)
                prev_ts = ts_ms
                prev_msg = msg

            self._last_date_key = prev_date_key
            self._last_sender_id = prev_sender_id
            self._last_message_self = prev_is_self
            self._last_msg_ts = prev_ts
        finally:
            self.messages_host.setUpdatesEnabled(True)

        if was_near_bottom:
            self._schedule_scroll("bottom")
            if self._can_auto_mark_read():
                self._auto_read_timer.start()
        else:
            self._update_scroll_button()
            self._schedule_thumbnail_activation()

    # ------------------------------------------------------------------
    # Scroll & Unread Floating Button
    # ------------------------------------------------------------------

    def _schedule_scroll(self, mode: str) -> None:
        if mode == "bottom" or self._pending_scroll_mode is None:
            self._pending_scroll_mode = mode
        elif self._pending_scroll_mode != "bottom":
            self._pending_scroll_mode = mode
        QTimer.singleShot(0, self._apply_pending_scroll)

    def _apply_pending_scroll(self) -> None:
        mode = self._pending_scroll_mode
        self._pending_scroll_mode = None
        bar = self.scroll.verticalScrollBar()
        if mode == "bottom":
            bar.setValue(bar.maximum())
        elif mode == "unread":
            self._pending_unread_scroll = False
            if self._first_unread_row is not None and self._first_unread_row.isVisible():
                target = max(0, self._first_unread_row.y() - 56)
                bar.setValue(min(bar.maximum(), target))
            else:
                bar.setValue(bar.maximum())
        elif mode == "prepend_keep":
            if not self._restore_scroll_anchor(self._prepend_anchor):
                bar.setValue(max(0, bar.maximum() - self._saved_dist_from_bottom))
            self._prepend_anchor = None
        elif mode == "restore":
            bar.setValue(max(0, bar.maximum() - self._saved_dist_from_bottom))
        self._update_scroll_button()
        self._schedule_thumbnail_activation()
        if self._can_auto_mark_read():
            self._auto_read_timer.start()

    def _on_scroll_changed(self, value: int) -> None:
        self._scroll_value = value
        self._update_scroll_button()
        self._schedule_thumbnail_activation()
        if (
            value <= INFINITE_SCROLL_THRESHOLD
            and self._has_more_messages
            and not self._loading_older
            and not self._loading_initial
        ):
            self._load_older_messages()
        if self._can_auto_mark_read():
            self._auto_read_timer.start()

    def _has_real_unread_target(self) -> bool:
        if self._session_unread_ids:
            return True
        if self._first_unread_row is not None:
            return True
        if not self.current_thread:
            return False
        return any(
            str(c.get("thread_id") or "") == self.current_thread and int(c.get("unread_count") or 0) > 0
            for c in self._conversations
        )

    def _update_scroll_button(self) -> None:
        bar = self.scroll.verticalScrollBar()
        if bar.maximum() <= 0 or not self._message_cards:
            self.scroll_bottom_btn.hide()
            return
        dist = bar.maximum() - bar.value()
        has_unread = self._has_real_unread_target()
        if has_unread:
            if dist <= UNREAD_BUTTON_DISTANCE and self._first_unread_row is None:
                self.scroll_bottom_btn.hide()
                return
            self.scroll_bottom_btn.setText("Xuống tin chưa đọc")
        else:
            if dist <= UNREAD_BUTTON_DISTANCE:
                self.scroll_bottom_btn.hide()
                return
            self.scroll_bottom_btn.setText("Xuống mới nhất")

        vp = self.scroll.viewport()
        self.scroll_bottom_btn.adjustSize()
        self.scroll_bottom_btn.move(
            max(16, vp.width() - self.scroll_bottom_btn.width() - 24),
            max(16, vp.height() - self.scroll_bottom_btn.height() - 18),
        )
        self.scroll_bottom_btn.show()
        self.scroll_bottom_btn.raise_()

    def _scroll_to_unread(self) -> None:
        bar = self.scroll.verticalScrollBar()
        if self._first_unread_row is not None and self._first_unread_row.isVisible():
            target = max(0, self._first_unread_row.y() - 56)
            bar.setValue(min(bar.maximum(), target))
        else:
            bar.setValue(bar.maximum())
        self._update_scroll_button()
        if self._can_auto_mark_read():
            self._auto_read_timer.start()

    def _scroll_to_bottom(self) -> None:
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        self._update_scroll_button()
        if self._can_auto_mark_read():
            self._auto_read_timer.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_loading_indicator()
        self._update_scroll_button()
        self._schedule_thumbnail_activation()
        self._update_header_responsiveness()
        self._position_search_panel()

    # ------------------------------------------------------------------
    # Incremental Updates & Preview
    # ------------------------------------------------------------------

    def update_media_item(self, media_id: str) -> None:
        media = _storage_get_media(self.storage, self.account_id, media_id)
        if not media:
            return
        card = self._media_cards.get(media_id)
        if card:
            msg_id = str(media.get("message_id") or "")
            msg_card = self._message_cards.get(msg_id)
            if msg_card is not None:
                for grid in msg_card.media_grids:
                    if media_id in grid.tiles:
                        grid.update_media_item(media_id, media)
                        break
                else:
                    card.update_media(media)
            else:
                card.update_media(media)
            self._schedule_thumbnail_activation()
            return
        msg_id = str(media.get("message_id") or "")
        msg_card = self._message_cards.get(msg_id)
        if msg_card and self.current_thread:
            msg_card.update_media(_storage_list_media_for_message(self.storage, self.account_id, msg_id))
            self._track_media_cards(msg_card)
            self._schedule_thumbnail_activation()

    def refresh_message(self, first: Any = None, second: Any = None) -> None:
        """Refresh a single message in the active thread (or fall back to refreshing messages)."""
        thread_id: str | None = None
        message_id: str | None = None
        single_arg_ambiguous = False

        if isinstance(first, dict):
            raw_tid = first.get("thread_id") or first.get("threadId")
            raw_mid = first.get("message_id") or first.get("messageId")
            thread_id = str(raw_tid) if raw_tid else self.current_thread
            message_id = str(raw_mid) if raw_mid else None
        elif second is not None:
            thread_id = str(first) if first else None
            message_id = str(second) if second else None
        elif first is not None:
            single_arg_ambiguous = True
            thread_id = self.current_thread
            message_id = str(first) if first else None
        else:
            thread_id = self.current_thread

        evict_threads = {
            tid
            for tid in (thread_id, str(first) if single_arg_ambiguous and first else None)
            if tid
        }
        if evict_threads:
            for key in [k for k in self._thread_data_cache if k[1] in evict_threads]:
                self._thread_data_cache.pop(key, None)
        else:
            self._thread_data_cache.clear()

        if not self.current_thread:
            return
        if not single_arg_ambiguous and thread_id and thread_id != self.current_thread:
            return

        active_thread = self.current_thread
        if not message_id:
            self.refresh_messages()
            return

        message = _storage_get_message(self.storage, self.account_id, active_thread, message_id)
        if not message:
            if not single_arg_ambiguous or message_id == active_thread:
                self.refresh_messages()
            return

        media_items = _storage_list_media_for_message(self.storage, self.account_id, message_id)

        for idx, pending in enumerate(self._pending_prepend_messages):
            if str(pending.get("message_id") or "") == message_id:
                self._pending_prepend_messages[idx] = message
                self._pending_prepend_media[message_id] = media_items
                return

        card = self._message_cards.get(message_id)
        if card is None:
            self.refresh_messages()
            return

        rendered_idx = next(
            (i for i, item in enumerate(self._rendered_messages) if str(item.get("message_id") or "") == message_id),
            None,
        )
        prev_message = self._rendered_messages[rendered_idx] if rendered_idx is not None else card._message

        row = self._message_rows.get(message_id)
        if row is not None and (
            str(prev_message.get("sender_name") or "") != str(message.get("sender_name") or "")
            or str(prev_message.get("sender_avatar_path") or "") != str(message.get("sender_avatar_path") or "")
            or bool(prev_message.get("sender_is_admin")) != bool(message.get("sender_is_admin"))
        ):
            row.update_avatar(message, self._theme)

        self._untrack_media_cards(card)
        card.update_message(message, media_items)
        self._track_media_cards(card)

        if _message_is_unread(message):
            self._session_unread_ids.add(message_id)
            card.set_read_state(False, highlight_new=True)
        else:
            card.set_read_state(True, highlight_new=(message_id in self._session_unread_ids))

        if rendered_idx is not None:
            self._rendered_messages[rendered_idx] = message
            if rendered_idx < len(self._rendered_signature):
                self._rendered_signature[rendered_idx] = self._message_signature(message)

        self._rendered_thread_version = self._storage_thread_version(active_thread)
        self._schedule_thumbnail_activation()

    def mark_message_recalled(self, thread_id: str, message_id: str) -> None:
        if thread_id != self.current_thread:
            return
        if self._recalled_only:
            self.refresh_messages(force_rebuild=True)
            return
        card = self._message_cards.get(message_id)
        message = _storage_get_message(self.storage, self.account_id, thread_id, message_id)
        if card and message:
            card.mark_recalled(message)
            for idx, item in enumerate(self._rendered_messages):
                if str(item.get("message_id") or "") == message_id:
                    self._rendered_messages[idx] = message
                    if idx < len(self._rendered_signature):
                        self._rendered_signature[idx] = self._message_signature(message)
                    break
            self._rendered_thread_version = self._storage_thread_version(thread_id)
            return
        self.refresh_messages(force_rebuild=True)

    def _open_image_preview(self, path: Path, media: dict[str, Any]) -> None:
        dialog = ImagePreviewDialog(path, media, self.saveMedia.emit, self.openFolder.emit, self)
        dialog.exec()

    def reveal_message(self, message_id: str) -> bool:
        message_id = str(message_id or "")
        if not message_id:
            return False
        if self._pending_prepend_messages and any(
            str(m.get("message_id") or "") == message_id for m in self._pending_prepend_messages
        ):
            self._flush_pending_prepend()
        row = self._message_rows.get(message_id)
        card = self._message_cards.get(message_id)
        if row is None or card is None:
            return False
        bar = self.scroll.verticalScrollBar()
        vp_h = self.scroll.viewport().height()
        target = max(0, row.y() - max(24, (vp_h - row.height()) // 3))
        bar.setValue(min(bar.maximum(), target))
        self._update_scroll_button()
        self._schedule_thumbnail_activation()
        card.flash_highlight()
        return True

    def reveal_message_async(self, thread_id: str, message_id: str) -> None:
        thread_id = str(thread_id or "")
        message_id = str(message_id or "")
        if not thread_id or not message_id:
            return
        if self.current_thread == thread_id and not self._recalled_only and not self._msg_search:
            if self.reveal_message(message_id):
                return
            if self._loading_initial:
                self._pending_reveal_message_id = message_id
                return

        if self._recalled_only or self._msg_search:
            self._recalled_only = False
            self._msg_search = ""
            self.recall_only_btn.blockSignals(True)
            try:
                self.recall_only_btn.setChecked(False)
            finally:
                self.recall_only_btn.blockSignals(False)

        if self.current_thread != thread_id:
            conversation = next(
                (conv for conv in self._conversations if str(conv.get("thread_id") or "") == thread_id),
                None,
            )
            if not isinstance(conversation, dict):
                return
            self.current_thread = thread_id
            for index in range(self.conversation_list.count()):
                item = self.conversation_list.item(index)
                value = item.data(Qt.UserRole) if item else None
                if isinstance(value, dict) and str(value.get("thread_id") or "") == thread_id:
                    self.conversation_list.blockSignals(True)
                    try:
                        self.conversation_list.setCurrentRow(index)
                    finally:
                        self.conversation_list.blockSignals(False)
                    break
            self._update_chat_header(conversation)
            self.chat_header.show()
            self.content_stack.setCurrentIndex(0)

        self._message_generation += 1
        generation = self._message_generation
        self._loading_context = (thread_id, (False, ""))
        self._loading_thread_version = self._storage_thread_version(thread_id)
        self._loading_scroll_bottom = False
        self._pending_reveal_message_id = message_id
        self._clear_messages()
        self._set_loading(True, "Đang tìm tới tin nhắn…")
        task = _MessageContextTask(
            self.storage,
            self.account_id,
            thread_id,
            message_id,
            generation,
            self._context_result,
            limit=80,
        )
        self._load_pool.start(task)

    def _on_message_context_loaded(
        self,
        generation: int,
        thread_id: str,
        message_id: str,
        context: dict[str, Any],
    ) -> None:
        if generation != self._message_generation or thread_id != self.current_thread:
            return
        self._loading_context = None
        self._loading_thread_version = None
        self._set_loading(False)
        messages: list[dict[str, Any]] = context.get("messages") or []
        media_map: dict[str, list[dict[str, Any]]] = context.get("media_map") or {}
        if not messages:
            self._pending_reveal_message_id = None
            self.refresh_messages(force_rebuild=True, scroll_bottom=True)
            return
        self._has_more_messages = bool(context.get("has_older"))
        self._oldest_cursor = self._message_cursor(messages[0])
        self._rebuild_messages(
            thread_id,
            (False, ""),
            messages,
            media_map,
            scroll_bottom=False,
            thread_version=self._storage_thread_version(thread_id),
        )
        self._pending_reveal_message_id = None
        self._flush_pending_prepend()
        QTimer.singleShot(0, lambda mid=message_id: self.reveal_message(mid))

    def _on_message_context_failed(self, generation: int, _error: str) -> None:
        if generation != self._message_generation:
            return
        self._loading_context = None
        self._loading_thread_version = None
        self._pending_reveal_message_id = None
        self._set_loading(False)