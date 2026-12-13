from __future__ import annotations

import inspect
import mimetypes
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QBuffer, QByteArray, QObject, QPoint, QRunnable, QSize, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QImageReader, QPalette, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .animated_image import AnimatedImageLabel
from .icons import render_icon, render_icon_pixmap
from .sticker_creator import StickerCreator
from .style import get_palette


MAX_ATTACHMENTS = 10
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_REMOTE_GIF_BYTES = 10 * 1024 * 1024
MAX_PREVIEW_BYTES = 5 * 1024 * 1024

_AI_STREAM_CONTROL_RE = re.compile(
    r"[\[［【]\s*(?:STICKER|MEME|REPLY|TOOL|NO_REPLY)\s*(?:[:：][^\]］】\r\n]*)?[\]］】]",
    re.IGNORECASE,
)
_AI_STREAM_PARTIAL_RE = re.compile(
    r"[\[［【]\s*(?:S(?:T(?:I(?:C(?:K(?:E(?:R)?)?)?)?)?)?|M(?:E(?:M(?:E)?)?)?|"
    r"R(?:E(?:P(?:L(?:Y)?)?)?)?|T(?:O(?:O(?:L)?)?)?|"
    r"N(?:O(?:_(?:R(?:E(?:P(?:L(?:Y)?)?)?)?)?)?)?)\s*(?:[:：][^\]］】]*)?$",
    re.IGNORECASE,
)
_AI_TOOL_STATUS_LABELS = {
    "lookup_member_info": "Đang tra cứu thành viên…",
    "search_conversation_context": "Đang tìm ngữ cảnh hội thoại…",
    "search_memory": "Đang tra ký ức dài hạn…",
    "add_memory": "Đang ghi nhớ thông tin…",
    "add_member_trait": "Đang cập nhật hồ sơ thành viên…",
    "update_memory": "Đang sửa ký ức…",
    "forget_memory": "Đang xóa ký ức…",
    "send_emotion_sticker": "Đang chọn sticker…",
    "save_weakness_photo": "Đang lưu ảnh dìm…",
    "send_weakness_photo": "Đang gửi ảnh dìm…",
}


def _sanitize_ai_stream_preview(text: str) -> str:
    cleaned = _AI_STREAM_CONTROL_RE.sub("", str(text or ""))
    cleaned = _AI_STREAM_PARTIAL_RE.sub("", cleaned)
    return cleaned
MIB = 1024 * 1024

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})
VIDEO_EXTENSIONS = frozenset({".mp4"})
FILE_EXTENSIONS = frozenset(
    {
        ".pdf", ".txt", ".csv", ".json", ".xml", ".html", ".htm", ".doc", ".docx", ".xls", ".xlsx",
        ".ppt", ".pptx", ".zip", ".rar", ".7z", ".bin", ".mp3", ".m4a", ".wav", ".ogg",
    }
)
IMAGE_FILTER = "Ảnh (*.jpg *.jpeg *.png *.webp *.gif)"
VIDEO_FILTER = "Video MP4 (*.mp4)"
FILE_FILTER = (
    "Tệp (*.pdf *.txt *.csv *.json *.xml *.html *.htm *.doc *.docx *.xls *.xlsx *.ppt *.pptx "
    "*.zip *.rar *.7z *.bin *.mp3 *.m4a *.wav *.ogg)"
)

_EMOJIS = (
    "😀", "😃", "😄", "😁", "😆", "😅", "😂", "🤣", "😊", "😇", "🙂", "🙃",
    "😉", "😌", "😍", "🥰", "😘", "😗", "😙", "😚", "😋", "😛", "😜", "🤪",
    "🤨", "🧐", "🤓", "😎", "🥳", "😏", "😒", "😞", "😔", "😟", "😕", "🙁",
    "😣", "😖", "😫", "😩", "🥺", "😢", "😭", "😤", "😠", "😡", "🤯", "😳",
    "🥵", "🥶", "😱", "😨", "😰", "😥", "😓", "🤗", "🤔", "🤭", "🤫", "😬",
    "😮", "😯", "😲", "🥱", "😴", "🤤", "😪", "😵", "🤐", "🥴", "🤢", "🤮",
    "😷", "🤒", "🤕", "🤑", "🤠", "😈", "👿", "👻", "💩", "🤖", "🎉", "🎊",
)


def _as_text(value: Any) -> str:
    return "" if value is None else str(value)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _sticker_scalar(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (str, int, float)):
        return value
    return str(value)


def _normalize_sticker(item: dict[str, Any]) -> dict[str, Any]:
    raw_type = _as_int(item.get("type"), 0)
    return {
        "id": _as_int(item.get("id"), 0),
        "cateId": _as_int(item.get("cateId", item.get("cate_id", item.get("cate"))), 0),
        "type": raw_type if raw_type > 0 else 1,
    }


def _zalo_sticker_payload(item: Any) -> dict[str, int] | None:
    """Return the native Zalo sticker payload when the library item keeps its Zalo identity."""
    if not isinstance(item, dict):
        return None
    ids: list[int] = []
    for key in ("zalo_id", "zalo_cate_id"):
        value = item.get(key)
        if value is None or value == "":
            return None
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError, OverflowError):
            return None
        if number <= 0:
            return None
        ids.append(number)
    sticker_type = _as_int(item.get("zalo_type"), 1)
    return {"id": ids[0], "cateId": ids[1], "type": sticker_type if sticker_type > 0 else 1}


def _sticker_url(item: dict[str, Any]) -> str:
    keys = (
        ("previewUrl", "preview_url", "normalUrl", "normal_url", "url", "imageUrl", "image_url", "thumbnailUrl", "thumbnail_url", "image", "thumbnail")
        if item.get("source") == "giphy"
        else ("url", "imageUrl", "image_url", "thumbnailUrl", "thumbnail_url", "previewUrl", "preview_url", "image", "thumbnail")
    )
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _normalize_quote(quote: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(quote, dict):
        return None
    return {
        "messageId": _as_text(quote.get("messageId", quote.get("message_id"))),
        "cliMsgId": _as_text(quote.get("cliMsgId", quote.get("cli_msg_id"))),
        "senderId": _as_text(quote.get("senderId", quote.get("sender_id"))),
        "senderName": _as_text(quote.get("senderName", quote.get("sender_name"))),
        "text": _as_text(quote.get("text")),
        "kind": _as_text(quote.get("kind")),
    }


def _path_key(path: str | Path) -> str:
    try:
        return str(Path(path).expanduser().resolve(strict=False)).casefold()
    except (OSError, RuntimeError, ValueError):
        return str(path).casefold()


def _file_kind(path: str | Path, hint: str | None = None) -> str | None:
    suffix = Path(path).suffix.lower()
    if hint == "image":
        return "image" if suffix in IMAGE_EXTENSIONS else None
    if hint == "video":
        return "video" if suffix in VIDEO_EXTENSIONS else None
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    return "file" if suffix in FILE_EXTENSIONS else None


def _declared_mime(path: str | Path, kind: str) -> str:
    guessed = mimetypes.guess_type(str(path))[0]
    return guessed or ("application/octet-stream" if kind == "file" else f"{kind}/octet-stream")


def _format_size(size: int) -> str:
    value = max(0, int(size))
    if value >= MIB:
        return f"{value / MIB:.1f} MB"
    if value >= 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value} B"


def _python_position(document, position: int) -> int:
    """Convert QTextDocument's UTF-16 cursor offset to a Python string offset."""
    encoded = document.toPlainText().encode("utf-16-le")
    prefix = encoded[: max(0, int(position)) * 2]
    return len(prefix.decode("utf-16-le", errors="ignore"))


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        child_layout = item.layout()
        if child_layout is not None:
            _clear_layout(child_layout)
            child_layout.deleteLater()


def _profile_list(value: Any) -> list[Any]:
    if isinstance(value, dict):
        for key in ("profiles", "members", "users", "items", "candidates", "data"):
            nested = value.get(key)
            if isinstance(nested, (list, tuple)):
                return list(nested)
        if "uid" in value or "id" in value or "displayName" in value or "name" in value:
            return [value]
        return [{"uid": uid, "name": name} for uid, name in value.items()]
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _normalize_profile(item: Any) -> dict[str, Any] | None:
    if isinstance(item, (str, int)):
        item = {"uid": item, "name": str(item)}
    if not isinstance(item, dict):
        return None
    uid = item.get("uid", item.get("id", item.get("zaloUid", item.get("zalo_uid", item.get("userId")))))
    name = " ".join(
        _as_text(item.get("name", item.get("displayName", item.get("display_name")))).strip().split()
    )
    if uid is None or uid == "" or not name:
        return None
    mention_type = item.get("type", 0)
    if not isinstance(mention_type, int):
        mention_type = _as_int(mention_type, 0)
    return {"uid": str(uid), "name": name.lstrip("@"), "type": mention_type}


class ComposerTextEdit(QTextEdit):
    submitRequested = Signal()
    viewResized = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAcceptRichText(False)
        self.setPlaceholderText("Nhập @, tin nhắn tới ...")
        self.setAccessibleName("Nội dung tin nhắn")
        self.setAccessibleDescription("Nhập tin nhắn. Enter để gửi, Shift+Enter để xuống dòng.")
        self.setObjectName("ComposerTextEdit")
        self.setMinimumHeight(58)
        self.setMaximumHeight(160)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setTabChangesFocus(True)
    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.isAutoRepeat():
            modifiers = event.modifiers()
            if modifiers & Qt.KeyboardModifier.ControlModifier:
                self.submitRequested.emit()
                event.accept()
                return
            if not modifiers & Qt.KeyboardModifier.ShiftModifier:
                self.submitRequested.emit()
                event.accept()
                return
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.viewResized.emit()


class EmojiPicker(QDialog):
    emojiSelected = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("ComposerEmojiPicker")
        self.setWindowTitle("Biểu tượng cảm xúc")
        self.setAccessibleName("Chọn biểu tượng cảm xúc")
        layout = QGridLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(4)
        for index, emoji in enumerate(_EMOJIS):
            button = QPushButton(emoji, self)
            button.setObjectName("ComposerEmoji")
            button.setAccessibleName(f"Chèn biểu tượng {emoji}")
            button.setToolTip(f"Chèn {emoji}")
            button.setFixedSize(34, 34)
            button.clicked.connect(lambda _checked=False, value=emoji: self._select(value))
            layout.addWidget(button, index // 8, index % 8)

    def _select(self, emoji: str) -> None:
        self.emojiSelected.emit(emoji)
        self.accept()


class MentionPicker(QDialog):
    profileSelected = Signal(object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("MentionPicker")
        self.setWindowTitle("Nhắc đến thành viên")
        self.setAccessibleName("Chọn thành viên để nhắc đến")
        self.resize(380, 460)
        self.setModal(False)
        self.profiles: list[dict[str, Any]] = []
        self._visible_profiles: list[dict[str, Any]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(9)
        self.search_edit = QLineEdit(self)
        self.search_edit.setObjectName("ComposerSearch")
        self.search_edit.setPlaceholderText("Tìm tên thành viên…")
        self.search_edit.setAccessibleName("Tìm thành viên")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._filter)
        layout.addWidget(self.search_edit)

        self.list_widget = QListWidget(self)
        self.list_widget.setObjectName("MentionList")
        self.list_widget.setAccessibleName("Danh sách thành viên")
        self.list_widget.itemClicked.connect(self._choose_item)
        self.list_widget.itemActivated.connect(self._choose_item)
        layout.addWidget(self.list_widget, 1)

        self.empty_label = QLabel("Chưa có thành viên để chọn.", self)
        self.empty_label.setObjectName("Muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        layout.addWidget(self.empty_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.select_button = QPushButton("Chọn", self)
        self.select_button.setObjectName("Primary")
        self.select_button.setAccessibleName("Chọn thành viên đang chọn")
        self.select_button.clicked.connect(self._choose_current)
        cancel_button = QPushButton("Đóng", self)
        cancel_button.setAccessibleName("Đóng danh sách thành viên")
        cancel_button.clicked.connect(self.close)
        buttons.addWidget(self.select_button)
        buttons.addWidget(cancel_button)
        layout.addLayout(buttons)

    def set_profiles(self, profiles: list[dict[str, Any]]) -> None:
        self.profiles = list(profiles)
        self._filter(self.search_edit.text())

    def _filter(self, keyword: str) -> None:
        query = keyword.strip().casefold()
        self._visible_profiles = [
            profile for profile in self.profiles
            if not query or query in profile["name"].casefold() or query in profile["uid"].casefold()
        ]
        self.list_widget.clear()
        for profile in self._visible_profiles:
            item = QListWidgetItem(profile["name"], self.list_widget)
            item.setData(Qt.ItemDataRole.UserRole, profile)
            item.setToolTip(profile["uid"])
        has_items = bool(self._visible_profiles)
        self.list_widget.setVisible(has_items)
        self.empty_label.setVisible(not has_items)
        self.empty_label.setText(
            "Không tìm thấy thành viên." if self.profiles and not has_items else "Chưa có thành viên để chọn."
        )
        self.select_button.setEnabled(has_items)

    def _choose_item(self, item: QListWidgetItem) -> None:
        profile = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(profile, dict):
            self.select_profile(profile)

    def _choose_current(self) -> None:
        item = self.list_widget.currentItem()
        if item is not None:
            self._choose_item(item)
        elif self._visible_profiles:
            self.select_profile(self._visible_profiles[0])

    def select_profile(self, profile: dict[str, Any]) -> None:
        self.profileSelected.emit(dict(profile))
        self.close()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.search_edit.setFocus()
        self.search_edit.selectAll()


class _RemoteGifSignals(QObject):
    finished = Signal(int, str, object, str)


class _RemoteGifTask(QRunnable):
    def __init__(
        self,
        generation: int,
        url: str,
        data: bytes,
        original_name: str,
        service: Any,
        signals: _RemoteGifSignals,
    ):
        super().__init__()
        self._generation = generation
        self._url = url
        self._data = data
        self._original_name = original_name
        self._service = service
        self._signals = signals

    def run(self) -> None:
        try:
            saved = self._service.save_remote_gif(self._data, self._original_name)
        except Exception as error:
            message = str(getattr(error, "message", error) or "Không thể lưu GIF tải về.")
            self._signals.finished.emit(self._generation, self._url, None, message)
            return
        self._signals.finished.emit(self._generation, self._url, saved, "")


class StickerPicker(QDialog):
    stickerSelected = Signal(object)
    customStickerSelected = Signal(object)
    stickerImportRequested = Signal(object)
    searchRequested = Signal(str)
    categoryRequested = Signal(str)
    discoveryRequested = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        sticker_service: Any | None = None,
        *,
        import_mode: bool = False,
    ):
        super().__init__(parent)
        self._sticker_service = sticker_service
        self._import_mode = bool(import_mode)
        self.setObjectName("StickerPicker")
        self.setWindowTitle("Thêm sticker Zalo vào thư viện AI" if self._import_mode else "Chọn sticker")
        self.setAccessibleName(
            "Chọn sticker Zalo để thêm vào thư viện AI" if self._import_mode else "Tìm và chọn sticker"
        )
        self.resize(540, 500)
        self.setModal(False)
        self._theme = "light"
        self._items: list[dict[str, Any]] = []
        self._gif_items: list[dict[str, Any]] = []
        self._custom_items: list[dict[str, Any]] = []
        self._visible_items: list[dict[str, Any]] = []
        self._tab = "zalo"
        self._active_cate_id = ""
        self._discovery: dict[str, Any] = {}
        self._discovery_keyword = ""
        self._discovery_loaded = False
        self._discovery_loading = False
        self._discovery_error = ""
        self._creator: StickerCreator | None = None
        self._generation = 0
        self._pixmaps: OrderedDict[str, QPixmap] = OrderedDict()
        self._animated_previews: OrderedDict[AnimatedImageLabel, str] = OrderedDict()
        self._preview_sources: dict[AnimatedImageLabel, str] = {}
        self._custom_previews: list[AnimatedImageLabel] = []
        self._waiters: dict[str, list[tuple[QLabel, int]]] = {}
        self._replies: dict[QNetworkReply, str] = {}
        self._download_replies: dict[QNetworkReply, tuple[str, dict[str, Any], int]] = {}
        self._reply_buffers: dict[QNetworkReply, bytearray] = {}
        self._reply_limits: dict[QNetworkReply, int] = {}
        self._reply_errors: dict[QNetworkReply, str] = {}
        self._remote_gif_data: OrderedDict[str, bytes] = OrderedDict()
        self._remote_gif_bytes = 0
        self._gif_cache: dict[str, dict[str, Any]] = {}
        self._save_signals: set[_RemoteGifSignals] = set()
        self._save_pool = QThreadPool(self)
        self._save_pool.setMaxThreadCount(1)
        self._manager = QNetworkAccessManager(self)
        self._manager.finished.connect(self._on_reply)
        self._gif_search_timer = QTimer(self)
        self._gif_search_timer.setSingleShot(True)
        self._gif_search_timer.setInterval(250)
        self._gif_search_timer.timeout.connect(self._emit_gif_search)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(9)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.create_button = QPushButton("Tạo sticker", self)
        self.create_button.setObjectName("Primary")
        self.create_button.setIcon(render_icon("plus", "#FFFFFF", size=16))
        self.create_button.setAccessibleName("Tạo sticker từ ảnh hoặc GIF")
        self.create_button.clicked.connect(self._show_creator)
        action_row.addWidget(self.create_button)
        action_row.addStretch(1)
        layout.addLayout(action_row)

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("StickerPickerStack")
        catalog_page = QWidget(self.stack)
        catalog_layout = QVBoxLayout(catalog_page)
        catalog_layout.setContentsMargins(0, 0, 0, 0)
        catalog_layout.setSpacing(9)

        self.tabs = QWidget(catalog_page)
        self.tabs.setObjectName("StickerTabs")
        tabs_layout = QHBoxLayout(self.tabs)
        tabs_layout.setContentsMargins(4, 4, 4, 4)
        tabs_layout.setSpacing(4)
        self.zalo_tab = QPushButton("Sticker Zalo", self.tabs)
        self.zalo_tab.setObjectName("StickerTab")
        self.zalo_tab.setCheckable(True)
        self.zalo_tab.setChecked(True)
        self.zalo_tab.setAccessibleName("Xem sticker Zalo")
        self.gif_tab = QPushButton("GIF", self.tabs)
        self.gif_tab.setObjectName("StickerTab")
        self.gif_tab.setCheckable(True)
        self.gif_tab.setAccessibleName("Tìm và gửi GIF")
        self.custom_tab = QPushButton("Sticker của tôi", self.tabs)
        self.custom_tab.setObjectName("StickerTab")
        self.custom_tab.setCheckable(True)
        self.custom_tab.setAccessibleName("Xem sticker của tôi")
        self._tab_group = QButtonGroup(self)
        self._tab_group.addButton(self.zalo_tab)
        self._tab_group.addButton(self.gif_tab)
        self._tab_group.addButton(self.custom_tab)
        self.zalo_tab.clicked.connect(lambda: self._set_tab("zalo"))
        self.gif_tab.clicked.connect(lambda: self._set_tab("gif"))
        self.custom_tab.clicked.connect(lambda: self._set_tab("mine"))
        tabs_layout.addWidget(self.zalo_tab)
        tabs_layout.addWidget(self.gif_tab)
        tabs_layout.addWidget(self.custom_tab)
        catalog_layout.addWidget(self.tabs)

        self.choice_scroll = QScrollArea(catalog_page)
        self.choice_scroll.setObjectName("StickerChoices")
        self.choice_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.choice_scroll.setWidgetResizable(True)
        self.choice_scroll.setFixedHeight(34)
        self.choice_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.choice_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.choice_host = QWidget(self.choice_scroll)
        self.choice_layout = QHBoxLayout(self.choice_host)
        self.choice_layout.setContentsMargins(0, 0, 0, 0)
        self.choice_layout.setSpacing(6)
        self.choice_scroll.setWidget(self.choice_host)
        catalog_layout.addWidget(self.choice_scroll)

        self.search_edit = QLineEdit(catalog_page)
        self.search_edit.setObjectName("ComposerSearch")
        self.search_edit.setPlaceholderText("Tìm sticker…")
        self.search_edit.setAccessibleName("Tìm sticker")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._on_search)
        catalog_layout.addWidget(self.search_edit)

        self.status_label = QLabel("", catalog_page)
        self.status_label.setObjectName("StickerStatus")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        catalog_layout.addWidget(self.status_label)

        self.scroll_area = QScrollArea(catalog_page)
        self.scroll_area.setObjectName("StickerScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.grid_host = QWidget(self.scroll_area)
        self.grid_host.setObjectName("StickerGrid")
        self.grid_layout = QGridLayout(self.grid_host)
        self.grid_layout.setContentsMargins(0, 0, 0, 0)
        self.grid_layout.setSpacing(8)
        self.scroll_area.setWidget(self.grid_host)
        self.scroll_area.verticalScrollBar().valueChanged.connect(self._reload_visible_animated_previews)
        catalog_layout.addWidget(self.scroll_area, 1)

        self.empty_label = QLabel("Nhập từ khoá để tìm sticker.", catalog_page)
        self.empty_label.setObjectName("Muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        catalog_layout.addWidget(self.empty_label)
        self.stack.addWidget(catalog_page)
        layout.addWidget(self.stack, 1)

        close_button = QPushButton("Đóng", self)
        close_button.setAccessibleName("Đóng bảng chọn sticker")
        close_button.clicked.connect(self.close)
        layout.addWidget(close_button, 0, Qt.AlignmentFlag.AlignRight)

        self.create_button.setEnabled(self._sticker_service is not None)
        if self._import_mode:
            self.create_button.hide()
            self.gif_tab.hide()
            self.custom_tab.hide()
            self.search_edit.setPlaceholderText("Tìm sticker Zalo…")
        if self._sticker_service is not None:
            self.refresh_custom_items()

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        color = get_palette(self._theme)["text_muted"]
        for label in self.grid_host.findChildren(QLabel, "StickerPreview"):
            if isinstance(label, AnimatedImageLabel) and label.is_animated:
                continue
            if label.pixmap().isNull():
                label.setPixmap(render_icon_pixmap("sticker", color, size=48))
        self.empty_label.setPixmap(QPixmap())

    def set_items(self, items: list[dict[str, Any]]) -> None:
        self._items = [dict(item) for item in items if isinstance(item, dict) and item.get("id") not in (None, "")]
        if self._tab == "zalo":
            self._set_status("")
            self._render_grid()

    def set_discovery(self, snapshot: dict[str, Any]) -> None:
        snapshot_keyword = str(snapshot.get("keyword") or "").strip()
        if self._tab == "gif" and snapshot_keyword != self.search_edit.text().strip():
            return
        keywords = snapshot.get("keywords")
        sticker_categories = snapshot.get("stickerCategories")
        gif_categories = snapshot.get("gifCategories")
        items = snapshot.get("items")
        errors = snapshot.get("errors")
        self._discovery = {
            "keyword": snapshot_keyword,
            "keywords": [str(value).strip()[:100] for value in keywords if isinstance(value, str) and value.strip()][:40]
            if isinstance(keywords, list) else [],
            "stickerCategories": [dict(value) for value in sticker_categories if isinstance(value, dict)][:100]
            if isinstance(sticker_categories, list) else [],
            "gifCategories": [dict(value) for value in gif_categories if isinstance(value, dict)][:50]
            if isinstance(gif_categories, list) else [],
            "errors": [str(value) for value in errors if isinstance(value, str)] if isinstance(errors, list) else [],
        }
        self._gif_items = [
            dict(value) for value in items
            if isinstance(value, dict) and value.get("id") not in (None, "") and _as_text(value.get("url"))
        ][:30] if isinstance(items, list) else []
        self._discovery_keyword = snapshot_keyword
        self._discovery_loaded = True
        self._discovery_loading = False
        self._discovery_error = ""
        self._render_choices()
        if self._tab == "gif":
            self._render_grid()
            if "gifs" in self._discovery["errors"]:
                self._set_status("Không tải được danh sách GIF. Bạn vẫn có thể dùng từ khóa khác.", "error")
            else:
                self._set_status("")

    def set_discovery_loading(self, searching: bool) -> None:
        self._discovery_loading = True
        if self._tab == "gif":
            self._set_status("Đang tìm GIF…" if searching else "Đang tải GIF trending…")

    def set_discovery_error(self, message: str) -> None:
        self._discovery_loading = False
        self._discovery_error = str(message or "Không tải được sticker và GIF.")
        if self._tab == "gif":
            self._set_status(self._discovery_error, "error")

    def set_catalog_error(self, message: str) -> None:
        if self._tab == "zalo":
            self._set_status(str(message or "Không tải được sticker."), "error")

    def set_custom_items(self, items: list[dict[str, Any]]) -> None:
        self._custom_items = [dict(item) for item in items if isinstance(item, dict) and item.get("sticker_id")]
        self.custom_tab.setText(f"Sticker của tôi ({len(self._custom_items)})")
        if self._tab == "mine":
            self._render_grid()

    def refresh_custom_items(self) -> None:
        if self._sticker_service is not None:
            self.set_custom_items(self._sticker_service.list_items())

    def _set_tab(self, tab: str) -> None:
        self._tab = tab
        self._active_cate_id = ""
        self.zalo_tab.setChecked(tab == "zalo")
        self.gif_tab.setChecked(tab == "gif")
        self.custom_tab.setChecked(tab == "mine")
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        placeholders = {"zalo": "Tìm sticker…", "gif": "Tìm GIF…", "mine": "Tìm sticker của tôi…"}
        accessible_names = {"zalo": "Tìm sticker Zalo", "gif": "Tìm GIF", "mine": "Tìm sticker của tôi"}
        self.search_edit.setPlaceholderText(placeholders[tab])
        self.search_edit.setAccessibleName(accessible_names[tab])
        self._set_status("")
        if tab == "mine":
            self.refresh_custom_items()
        elif tab == "gif":
            self._discovery_keyword = ""
            if not self._discovery_loaded:
                self._request_initial_discovery()
            elif self._discovery.get("keyword"):
                self._request_initial_discovery(force=True)
            elif self._discovery_error:
                self.set_discovery_error(self._discovery_error)
        self._render_choices()
        self._render_grid()

    def _request_initial_discovery(self, force: bool = False) -> None:
        if (self._discovery_loaded and not force) or self._discovery_loading:
            return
        self._discovery_loading = True
        if self._tab == "gif":
            self._set_status("Đang tải GIF trending…")
        self.discoveryRequested.emit(self.search_edit.text().strip() if self._tab == "gif" else "")

    def _render_choices(self) -> None:
        _clear_layout(self.choice_layout)
        if self._tab == "zalo":
            for category in self._discovery.get("stickerCategories", []):
                category_id = _as_text(category.get("id"))
                if not category_id:
                    continue
                name = _as_text(category.get("name")) or f"Danh mục {category_id}"
                button = QPushButton(name, self.choice_host)
                button.setObjectName("StickerChoice")
                button.setAccessibleName(f"Mở danh mục sticker {name}")
                button.setCheckable(True)
                button.setChecked(category_id == self._active_cate_id)
                button.clicked.connect(lambda _checked=False, value=category_id: self._choose_category(value))
                self.choice_layout.addWidget(button)
            for keyword in self._discovery.get("keywords", []):
                button = QPushButton(f"#{keyword}", self.choice_host)
                button.setObjectName("StickerChoice")
                button.setAccessibleName(f"Tìm sticker bằng từ khóa {keyword}")
                button.clicked.connect(lambda _checked=False, value=keyword: self._choose_keyword(value))
                self.choice_layout.addWidget(button)
        elif self._tab == "gif":
            for category in self._discovery.get("gifCategories", []):
                name = _as_text(category.get("name")) or "GIF"
                keywords = category.get("keywords") if isinstance(category.get("keywords"), list) else []
                keyword = next((_as_text(value) for value in keywords if _as_text(value)), name)
                button = QPushButton(name, self.choice_host)
                button.setObjectName("StickerChoice")
                button.setAccessibleName(f"Tìm GIF chủ đề {name}")
                button.clicked.connect(lambda _checked=False, value=keyword: self._choose_keyword(value))
                self.choice_layout.addWidget(button)
                for value in keywords[:6]:
                    text = _as_text(value)
                    if not text:
                        continue
                    chip = QPushButton(f"#{text}", self.choice_host)
                    chip.setObjectName("StickerChoice")
                    chip.setAccessibleName(f"Tìm GIF bằng từ khóa {text}")
                    chip.clicked.connect(lambda _checked=False, value=text: self._choose_keyword(value))
                    self.choice_layout.addWidget(chip)
        self.choice_layout.addStretch(1)
        self.choice_scroll.setVisible(self.choice_layout.count() > 1)

    def _choose_category(self, cate_id: str) -> None:
        self._active_cate_id = cate_id
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        self._set_status("Đang tải danh mục sticker…")
        self._render_choices()
        self.categoryRequested.emit(cate_id)

    def _choose_keyword(self, keyword: str) -> None:
        self.search_edit.blockSignals(True)
        self.search_edit.setText(keyword)
        self.search_edit.blockSignals(False)
        if self._tab == "gif":
            self._gif_search_timer.stop()
            self._on_search(keyword)
            self._emit_gif_search()
        else:
            self._on_search(keyword)

    def _set_status(self, message: str, tone: str = "neutral") -> None:
        self.status_label.setText(message)
        self.status_label.setProperty("tone", tone)
        self.status_label.setVisible(bool(message))
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def _show_catalog(self) -> None:
        self.refresh_custom_items()
        self.stack.setCurrentIndex(0)
        self._request_initial_discovery()
        self.search_edit.setFocus()

    def _show_creator(self) -> None:
        if self._sticker_service is None:
            QMessageBox.warning(self, "Tạo sticker", "Bộ sưu tập sticker chưa sẵn sàng.")
            return
        if self._creator is None:
            self._creator = StickerCreator(
                self._sticker_service.convert,
                self._sticker_service.temp_dir,
                self,
            )
            self._creator.stickerReady.connect(self._on_created)
            self._creator.cancelled.connect(self._show_catalog)
            self.stack.addWidget(self._creator)
        self.stack.setCurrentWidget(self._creator)

    def _on_created(self, result: object) -> None:
        self.customStickerSelected.emit(result)

    def _delete_custom(self, item: dict[str, Any]) -> None:
        if self._sticker_service is None:
            return
        self._sticker_service.delete(str(item.get("sticker_id") or ""))
        self.refresh_custom_items()

    def _on_search(self, keyword: str) -> None:
        if self._tab == "zalo":
            if self._active_cate_id:
                self._active_cate_id = ""
                self._render_choices()
            self.searchRequested.emit(keyword)
        elif self._tab == "gif":
            self._gif_items = []
            self._discovery_keyword = keyword.strip()
            self._set_status("Đang tìm GIF…" if keyword.strip() else "Đang tải GIF trending…")
            self._discovery_loading = True
            self._gif_search_timer.start(250)
        self._render_grid()

    def _emit_gif_search(self) -> None:
        keyword = self.search_edit.text().strip()
        self._discovery_loading = True
        self.discoveryRequested.emit(keyword)

    def _render_grid(self) -> None:
        self._generation += 1
        generation = self._generation
        query = self.search_edit.text().strip().casefold()
        gif_items = self._gif_items if self._discovery_keyword == self.search_edit.text().strip() else []
        source = {"zalo": self._items, "gif": gif_items, "mine": self._custom_items}[self._tab]
        self._visible_items = [
            item for item in source
            if self._tab != "mine"
            or not query
            or query in _as_text(item.get("id")).casefold()
            or query in _as_text(item.get("name", item.get("title"))).casefold()
            or query in _as_text(item.get("original_name")).casefold()
        ]
        for preview in self.grid_host.findChildren(AnimatedImageLabel):
            preview.cleanup()
        self._animated_previews = OrderedDict(
            (label, url)
            for label, url in self._animated_previews.items()
            if label.parentWidget() is not None and not label._cleaned
        )
        self._preview_sources = {
            label: url for label, url in self._preview_sources.items()
            if label.parentWidget() is not None and not label._cleaned
        }
        self._custom_previews = []
        _clear_layout(self.grid_layout)
        for index, item in enumerate(self._visible_items):
            if self._tab == "zalo":
                self._add_remote_tile(item, index, generation)
            elif self._tab == "gif":
                self._add_gif_tile(item, index, generation)
            else:
                self._add_custom_tile(item, index)
        for column in range(4):
            self.grid_layout.setColumnStretch(column, 1)
        self.grid_layout.setRowStretch((len(self._visible_items) + 3) // 4, 1)
        QTimer.singleShot(0, lambda: self._reload_visible_animated_previews(0))
        has_items = bool(self._visible_items)
        self.scroll_area.setVisible(has_items)
        self.empty_label.setVisible(not has_items)
        if not has_items:
            if self._tab == "mine":
                self.empty_label.setText("Chưa có sticker của tôi." if not self._custom_items else "Không tìm thấy sticker của tôi.")
            elif self._tab == "gif":
                self.empty_label.setText("Không tìm thấy GIF." if self.search_edit.text().strip() else "Chưa có GIF để hiển thị.")
            else:
                self.empty_label.setText("Không tìm thấy sticker." if self._items else "Nhập từ khoá để tìm sticker.")

    def _add_gif_tile(self, item: dict[str, Any], index: int, generation: int) -> None:
        gif_id = _as_text(item.get("id"))
        name = _as_text(item.get("name") or item.get("title")) or f"GIF {gif_id}"
        tile = QPushButton(self.grid_host)
        tile.setObjectName("StickerTile")
        tile.setAccessibleName(f"Tải và gửi {name}")
        tile.setToolTip(f"{name}\nGIF sẽ được tải về máy và gửi dưới dạng ảnh GIF.")
        tile.setProperty("gif", item)
        tile.setFixedSize(112, 132)
        tile_layout = QVBoxLayout(tile)
        tile_layout.setContentsMargins(5, 5, 5, 5)
        tile_layout.setSpacing(2)
        preview = AnimatedImageLabel(tile)
        preview.setObjectName("StickerPreview")
        preview.setAccessibleName(f"Xem trước {name}")
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview.setFixedSize(96, 96)
        url = _sticker_url(item)
        if url:
            preview.setToolTip(url)
            preview.setText("Đang tải…")
            self._preview_sources[preview] = url
        else:
            preview.setPixmap(render_icon_pixmap("sticker", get_palette(self._theme)["text_muted"], size=48))
        caption = QLabel(name, tile)
        caption.setObjectName("StickerCaption")
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tile_layout.addWidget(preview)
        tile_layout.addWidget(caption)
        tile.clicked.connect(lambda _checked=False, value=item, button=tile: self._select_gif(value, button))
        self.grid_layout.addWidget(tile, index // 4, index % 4)

    def _add_remote_tile(self, item: dict[str, Any], index: int, generation: int) -> None:
        sticker = _normalize_sticker(item)
        tile = QPushButton(self.grid_host)
        tile.setObjectName("StickerTile")
        tile.setAccessibleName(f"Gửi sticker {sticker['id']}")
        tile.setToolTip(_as_text(item.get("name") or item.get("title") or sticker["id"]))
        tile.setProperty("sticker", sticker)
        tile.setFixedSize(112, 132)
        tile_layout = QVBoxLayout(tile)
        tile_layout.setContentsMargins(5, 5, 5, 5)
        tile_layout.setSpacing(2)
        preview = AnimatedImageLabel(tile)
        preview.setObjectName("StickerPreview")
        preview.setAccessibleName(f"Xem trước sticker {sticker['id']}")
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview.setFixedSize(96, 96)
        url = _sticker_url(item)
        if url:
            preview.setToolTip(url)
            preview.setText("Đang tải…")
            self._preview_sources[preview] = url
        else:
            preview.setPixmap(render_icon_pixmap("sticker", get_palette(self._theme)["text_muted"], size=48))
        caption = QLabel(_as_text(item.get("name") or item.get("title") or sticker["id"]), tile)
        caption.setObjectName("StickerCaption")
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        caption.setWordWrap(False)
        tile_layout.addWidget(preview)
        tile_layout.addWidget(caption)
        tile.clicked.connect(
            lambda _checked=False, value=item, normalized=sticker: self._select_remote(value, normalized)
        )
        self.grid_layout.addWidget(tile, index // 4, index % 4)

    def _add_custom_tile(self, item: dict[str, Any], index: int) -> None:
        name = _as_text(item.get("original_name") or "Sticker của tôi")
        container = QFrame(self.grid_host)
        container.setFixedSize(112, 132)
        tile = QPushButton(container)
        tile.setObjectName("StickerTile")
        tile.setAccessibleName(f"Gửi {name}")
        tile.setToolTip(name)
        tile.setProperty("customSticker", item)
        tile.setFixedSize(112, 132)
        tile_layout = QVBoxLayout(tile)
        tile_layout.setContentsMargins(5, 5, 5, 5)
        tile_layout.setSpacing(2)
        preview = AnimatedImageLabel(tile)
        preview.setObjectName("StickerPreview")
        preview.setAccessibleName(f"Xem trước {name}")
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview.setFixedSize(96, 96)
        path = self._sticker_service.path_for(item) if self._sticker_service is not None else None
        if path is not None and path.is_file() and item.get("available", True):
            preview.set_source(path, _as_text(item.get("mime")))
            preview.resize_target(96, 96)
            self._custom_previews.append(preview)
        else:
            preview.setText("Thiếu tệp")
        caption = QLabel(name, tile)
        caption.setObjectName("StickerCaption")
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        caption.setWordWrap(False)
        tile_layout.addWidget(preview)
        tile_layout.addWidget(caption)
        tile.clicked.connect(lambda _checked=False, value=item: self.select_custom(value))
        delete_button = QPushButton("Xoá", container)
        delete_button.setObjectName("StickerDelete")
        delete_button.setAccessibleName(f"Xoá {name}")
        delete_button.clicked.connect(lambda _checked=False, value=item: self._delete_custom(value))
        delete_button.move(76, 6)
        delete_button.raise_()
        self.grid_layout.addWidget(container, index // 4, index % 4)

    def _select_gif(self, item: dict[str, Any], tile: QPushButton) -> None:
        url = _as_text(item.get("url"))
        if not url:
            self._set_status("GIF này không có địa chỉ tải hợp lệ.", "error")
            return
        cached_item = self._gif_cache.get(url)
        if cached_item is not None:
            tile.setEnabled(True)
            self.customStickerSelected.emit(cached_item)
            return
        if self._sticker_service is None or not callable(getattr(self._sticker_service, "save_remote_gif", None)):
            QMessageBox.warning(self, "Gửi GIF", "Thư viện sticker chưa sẵn sàng để lưu GIF.")
            return
        parsed = QUrl(url)
        if parsed.scheme() not in {"http", "https"} or not parsed.host():
            self._set_status("Địa chỉ GIF không được hỗ trợ.", "error")
            return
        generation = self._generation
        tile.setEnabled(False)
        self._set_status("Đang tải GIF về máy…")
        data = self._remote_gif_data.get(url)
        if data is not None:
            self._remote_gif_data.move_to_end(url)
            self._start_remote_gif_save(url, data, item, generation)
            return
        reply = self._start_network_reply(url, MAX_REMOTE_GIF_BYTES)
        self._download_replies[reply] = (url, dict(item), generation)
        self._on_reply_metadata(reply)

    def _start_remote_gif_save(self, url: str, data: bytes, item: dict[str, Any], generation: int) -> None:
        signals = _RemoteGifSignals(self)
        self._save_signals.add(signals)
        signals.finished.connect(
            lambda current, value, saved, error, source=signals: self._on_remote_gif_saved(current, value, saved, error, source)
        )
        gif_id = re.sub(r"[^A-Za-z0-9_-]+", "_", _as_text(item.get("id")))[:80] or "giphy"
        task = _RemoteGifTask(generation, url, data, f"giphy-{gif_id}.gif", self._sticker_service, signals)
        self._save_pool.start(task)

    def _cache_remote_gif_data(self, url: str, data: bytes) -> None:
        if not data or len(data) > MAX_REMOTE_GIF_BYTES:
            return
        previous = self._remote_gif_data.pop(url, None)
        if previous is not None:
            self._remote_gif_bytes -= len(previous)
        self._remote_gif_data[url] = data
        self._remote_gif_bytes += len(data)
        while len(self._remote_gif_data) > 4 or self._remote_gif_bytes > 4 * MAX_REMOTE_GIF_BYTES:
            _old_url, old_data = self._remote_gif_data.popitem(last=False)
            self._remote_gif_bytes -= len(old_data)

    def _on_gif_download_reply(self, reply: QNetworkReply, url: str, item: dict[str, Any], generation: int) -> None:
        raw, transfer_error = self._take_reply_data(reply)
        if generation != self._generation:
            reply.deleteLater()
            return
        if transfer_error == "too_large":
            message = "GIF tải về vượt quá 10 MiB cho phép."
        elif reply.error() != QNetworkReply.NetworkError.NoError:
            message = "Tải GIF thất bại."
        elif not raw.startswith((b"GIF87a", b"GIF89a")):
            message = "Tệp tải về không phải GIF hợp lệ."
        else:
            message = ""
        if message:
            for button in self.grid_host.findChildren(QPushButton):
                if button.property("gif"):
                    button.setEnabled(True)
            self._set_status(message, "error")
            reply.deleteLater()
            return
        self._cache_remote_gif_data(url, raw)
        self._set_status("Đang kiểm tra và lưu GIF…")
        self._start_remote_gif_save(url, raw, item, generation)
        reply.deleteLater()

    def _on_remote_gif_saved(
        self,
        generation: int,
        url: str,
        saved: object,
        error: str,
        signals: _RemoteGifSignals,
    ) -> None:
        self._save_signals.discard(signals)
        if generation != self._generation or not self.isVisible():
            return
        for button in self.grid_host.findChildren(QPushButton):
            if button.property("gif"):
                button.setEnabled(True)
        if error or not isinstance(saved, dict):
            self._set_status(error or "Không thể lưu GIF tải về.", "error")
            return
        self._gif_cache[url] = saved
        self.refresh_custom_items()
        self._set_status("")
        self.customStickerSelected.emit(saved)

    def _start_network_reply(self, url: str, limit: int) -> QNetworkReply:
        reply = self._manager.get(self._network_request(url))
        reply.setReadBufferSize(limit + 1)
        self._reply_buffers[reply] = bytearray()
        self._reply_limits[reply] = limit
        reply.readyRead.connect(lambda current=reply: self._on_ready_read(current))
        reply.metaDataChanged.connect(lambda current=reply: self._on_reply_metadata(current))
        return reply

    def _on_reply_metadata(self, reply: QNetworkReply) -> None:
        limit = self._reply_limits.get(reply)
        if limit is None:
            return
        try:
            length = int(reply.header(QNetworkRequest.KnownHeaders.ContentLengthHeader))
        except (TypeError, ValueError):
            return
        if length > limit:
            self._reply_errors[reply] = "too_large"
            reply.abort()

    def _on_ready_read(self, reply: QNetworkReply) -> None:
        limit = self._reply_limits.get(reply)
        if limit is None:
            return
        buffer = self._reply_buffers.setdefault(reply, bytearray())
        remaining = limit - len(buffer) + 1
        if remaining > 0:
            buffer.extend(reply.read(remaining))
        if len(buffer) > limit:
            self._reply_errors[reply] = "too_large"
            reply.abort()

    def _take_reply_data(self, reply: QNetworkReply) -> tuple[bytes, str]:
        buffer = self._reply_buffers.pop(reply, bytearray())
        error = self._reply_errors.pop(reply, "")
        self._reply_limits.pop(reply, None)
        return bytes(buffer), error

    def _network_request(self, url: str) -> QNetworkRequest:
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(30_000)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        return request

    def _request_preview(self, url: str, label: QLabel, generation: int) -> None:
        cached_data = self._remote_gif_data.get(url)
        if cached_data is not None and isinstance(label, AnimatedImageLabel):
            self._remote_gif_data.move_to_end(url)
            label.set_source_data(cached_data, "image/gif")
            label.resize_target(96, 96)
            label.activate()
            self._track_animated_preview(label, url)
            return
        cached = self._pixmaps.get(url)
        if cached is not None:
            self._pixmaps.move_to_end(url)
            label.setText("")
            label.setPixmap(cached)
            return
        self._waiters.setdefault(url, []).append((label, generation))
        if not self.isVisible() or any(reply.url().toString() == url for reply in self._replies):
            return
        reply = self._start_network_reply(url, MAX_PREVIEW_BYTES)
        self._replies[reply] = url
        self._on_reply_metadata(reply)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_custom_items()
        self._request_initial_discovery()
        QTimer.singleShot(0, lambda: self._reload_visible_animated_previews(0))

    def _track_animated_preview(self, label: AnimatedImageLabel, url: str) -> None:
        self._animated_previews[label] = url
        self._animated_previews.move_to_end(label)
        while len(self._animated_previews) > 8:
            oldest, _url = self._animated_previews.popitem(last=False)
            oldest.set_source_data(b"")
            oldest.setText("Đang tải…")

    def _reload_visible_animated_previews(self, _value: int) -> None:
        viewport = self.scroll_area.viewport()
        for label in self._custom_previews:
            if not label.isVisible() or not label.is_animated:
                label.deactivate()
                continue
            top_left = label.mapTo(viewport, QPoint(0, 0))
            if viewport.rect().intersects(label.rect().translated(top_left)):
                label.activate()
            else:
                label.deactivate()
        for label, url in list(self._preview_sources.items()):
            if label._cleaned or label.parentWidget() is None:
                self._preview_sources.pop(label, None)
                self._animated_previews.pop(label, None)
                continue
            if not label.isVisible():
                label.deactivate()
                continue
            top_left = label.mapTo(viewport, QPoint(0, 0))
            in_viewport = viewport.rect().intersects(label.rect().translated(top_left))
            if label.is_animated:
                if in_viewport:
                    label.activate()
                else:
                    label.deactivate()
            elif in_viewport and label.text() == "Đang tải…":
                self._request_preview(url, label, self._generation)

    def _on_reply(self, reply: QNetworkReply) -> None:
        download = self._download_replies.pop(reply, None)
        if download is not None:
            self._on_gif_download_reply(reply, *download)
            return
        url = self._replies.pop(reply, reply.url().toString())
        waiters = self._waiters.pop(url, [])
        pixmap = QPixmap()
        raw, transfer_error = self._take_reply_data(reply)
        data = QByteArray(raw)
        if reply.error() == QNetworkReply.NetworkError.NoError and not transfer_error and data.size() <= MAX_PREVIEW_BYTES:
            buffer = QBuffer(data)
            if buffer.open(QBuffer.OpenModeFlag.ReadOnly):
                reader = QImageReader(buffer)
                size = reader.size()
                if size.isValid() and size.width() * size.height() <= 16_000_000:
                    reader.setScaledSize(size.scaled(QSize(192, 192), Qt.AspectRatioMode.KeepAspectRatio))
                    image = reader.read()
                    if not image.isNull():
                        pixmap = QPixmap.fromImage(image)
        if not pixmap.isNull():
            self._pixmaps[url] = pixmap
            self._pixmaps.move_to_end(url)
            while len(self._pixmaps) > 80:
                self._pixmaps.popitem(last=False)
        raw = raw if not transfer_error and len(raw) <= MAX_PREVIEW_BYTES else b""
        animated_mime = ""
        if raw.startswith((b"GIF87a", b"GIF89a")):
            animated_mime = "image/gif"
            self._cache_remote_gif_data(url, raw)
        elif len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            animated_mime = "image/webp"
        for label, generation in waiters:
            if generation == self._generation:
                if animated_mime and isinstance(label, AnimatedImageLabel):
                    label.set_source_data(raw, animated_mime)
                    label.resize_target(96, 96)
                    self._track_animated_preview(label, url)
                elif not pixmap.isNull():
                    label.setText("")
                    label.setPixmap(pixmap)
                else:
                    label.setText("")
                    label.setPixmap(render_icon_pixmap("sticker", get_palette(self._theme)["text_muted"], size=48))
        self._reload_visible_animated_previews(0)
        reply.deleteLater()

    def _select_remote(self, item: dict[str, Any], sticker: dict[str, Any]) -> None:
        if self._import_mode:
            self.stickerImportRequested.emit({**item, **sticker})
            return
        self.select_sticker(sticker)

    def select_sticker(self, sticker: dict[str, Any]) -> None:
        self.stickerSelected.emit(_normalize_sticker(sticker))
        self.close()

    def select_custom(self, item: dict[str, Any]) -> None:
        self.customStickerSelected.emit(item)

    def shutdown(self) -> None:
        self._generation += 1
        self._gif_search_timer.stop()
        for reply in list(self._replies):
            reply.abort()
        for reply in list(self._download_replies):
            reply.abort()
        self._replies.clear()
        self._download_replies.clear()
        self._reply_buffers.clear()
        self._reply_limits.clear()
        self._reply_errors.clear()
        self._waiters.clear()
        self._save_pool.clear()
        self._save_pool.waitForDone()
        for preview in self.grid_host.findChildren(AnimatedImageLabel):
            preview.deactivate()

    def closeEvent(self, event) -> None:
        self.shutdown()
        if self._creator is not None:
            self._creator.close()
            self.stack.removeWidget(self._creator)
            self._creator.deleteLater()
            self._creator = None
        if self._sticker_service is not None and callable(getattr(self._sticker_service, "cleanup_temp_files", None)):
            QTimer.singleShot(0, self._sticker_service.cleanup_temp_files)
        super().closeEvent(event)


class ChatComposer(QWidget):
    submitRequested = Signal(object)
    typingStarted = Signal()
    stickerSearchRequested = Signal(str)
    stickerCategoryRequested = Signal(str)
    stickerDiscoveryRequested = Signal(str)
    aiStreamStopRequested = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        profile_provider: Callable[..., Any] | None = None,
        sticker_service: Any | None = None,
    ):
        super().__init__(parent)
        self._sticker_service = sticker_service
        self.setObjectName("ChatComposer")
        self.setAccessibleName("Khung soạn tin nhắn")
        self.setAccessibleDescription("Soạn và gửi tin nhắn, tệp đính kèm, trích dẫn và sticker.")
        self._theme = "light"
        self._profile_provider = profile_provider
        self._conversation: dict[str, Any] | None = None
        self._thread_key: Any = None
        self._is_group = False
        self._sending = False
        self._drafts: dict[Any, str] = {}
        self._deferred_restores: dict[Any, dict[str, Any]] = {}
        self._mentions: list[dict[str, Any]] = []
        self._quote: dict[str, Any] | None = None
        self._attachments: list[dict[str, Any]] = []
        self._loading_text = False
        self._last_text = ""
        self._mention_cursor = None
        self._mention_thread_key: Any = None
        self._emoji_cursor = None
        self._emoji_thread_key: Any = None
        self._tool_buttons: list[tuple[QPushButton, str]] = []
        self._attachment_remove_buttons: list[QPushButton] = []
        self._status_tone = "neutral"
        self._ai_stream_thread = ""
        self._ai_stream_text = ""
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.setInterval(6000)
        self._status_timer.timeout.connect(self._clear_transient_status)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(6)

        self.quote_preview = QFrame(self)
        self.quote_preview.setObjectName("ComposerQuote")
        self.quote_preview.setAccessibleName("Xem trước trích dẫn")
        quote_layout = QHBoxLayout(self.quote_preview)
        quote_layout.setContentsMargins(10, 6, 6, 6)
        quote_layout.setSpacing(8)
        quote_text = QVBoxLayout()
        quote_text.setSpacing(1)
        self.quote_sender = QLabel(self.quote_preview)
        self.quote_sender.setObjectName("QuoteSender")
        self.quote_sender.setTextFormat(Qt.TextFormat.PlainText)
        self.quote_body = QLabel(self.quote_preview)
        self.quote_body.setObjectName("ComposerQuoteText")
        self.quote_body.setTextFormat(Qt.TextFormat.PlainText)
        self.quote_body.setWordWrap(True)
        self.quote_body.setMaximumHeight(38)
        quote_text.addWidget(self.quote_sender)
        quote_text.addWidget(self.quote_body)
        quote_layout.addLayout(quote_text, 1)
        self.quote_remove = self._icon_button("close", "Xoá trích dẫn", "Xoá trích dẫn", self.quote_preview)
        self._tool_buttons.append((self.quote_remove, "close"))
        self.quote_remove.clicked.connect(lambda: self.set_quote(None))
        quote_layout.addWidget(self.quote_remove, 0, Qt.AlignmentFlag.AlignTop)
        root.addWidget(self.quote_preview)
        self.quote_preview.hide()

        self.attachment_scroll = QScrollArea(self)
        self.attachment_scroll.setObjectName("ComposerAttachmentStrip")
        self.attachment_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.attachment_scroll.setWidgetResizable(True)
        self.attachment_scroll.setFixedHeight(58)
        self.attachment_host = QWidget(self.attachment_scroll)
        self.attachment_layout = QHBoxLayout(self.attachment_host)
        self.attachment_layout.setContentsMargins(0, 0, 0, 0)
        self.attachment_layout.setSpacing(6)
        self.attachment_scroll.setWidget(self.attachment_host)
        root.addWidget(self.attachment_scroll)
        self.attachment_scroll.hide()

        self.ai_stream_frame = QFrame(self)
        self.ai_stream_frame.setObjectName("ComposerAiStream")
        self.ai_stream_frame.setAccessibleName("Phản hồi AI đang được tạo")
        ai_stream_layout = QHBoxLayout(self.ai_stream_frame)
        ai_stream_layout.setContentsMargins(10, 6, 6, 6)
        ai_stream_layout.setSpacing(8)
        ai_stream_column = QVBoxLayout()
        ai_stream_column.setSpacing(1)
        ai_stream_header = QHBoxLayout()
        ai_stream_header.setSpacing(6)
        self.ai_stream_badge = QLabel("AI", self.ai_stream_frame)
        self.ai_stream_badge.setObjectName("ComposerAiBadge")
        self.ai_stream_title = QLabel("AI đang trả lời…", self.ai_stream_frame)
        self.ai_stream_title.setObjectName("ComposerAiTitle")
        self.ai_stream_title.setTextFormat(Qt.TextFormat.PlainText)
        ai_stream_header.addWidget(self.ai_stream_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        ai_stream_header.addWidget(self.ai_stream_title, 1, Qt.AlignmentFlag.AlignVCenter)
        self.ai_tool_status = QLabel("", self.ai_stream_frame)
        self.ai_tool_status.setObjectName("Muted")
        self.ai_tool_status.setTextFormat(Qt.TextFormat.PlainText)
        self.ai_tool_status.hide()
        self.ai_stream_body = QLabel("", self.ai_stream_frame)
        self.ai_stream_body.setObjectName("ComposerAiBody")
        self.ai_stream_body.setTextFormat(Qt.TextFormat.PlainText)
        self.ai_stream_body.setWordWrap(True)
        self.ai_stream_body.setMaximumHeight(84)
        self.ai_stream_body.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        ai_stream_column.addLayout(ai_stream_header)
        ai_stream_column.addWidget(self.ai_tool_status)
        ai_stream_column.addWidget(self.ai_stream_body)
        ai_stream_layout.addLayout(ai_stream_column, 1)
        self.ai_stream_stop = QPushButton("Dừng", self.ai_stream_frame)
        self.ai_stream_stop.setObjectName("ComposerAiStop")
        self.ai_stream_stop.setAccessibleName("Dừng phản hồi AI")
        self.ai_stream_stop.setToolTip("Dừng tạo câu trả lời AI")
        self.ai_stream_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ai_stream_stop.clicked.connect(self._stop_ai_stream)
        ai_stream_layout.addWidget(self.ai_stream_stop, 0, Qt.AlignmentFlag.AlignTop)
        self.ai_stream_frame.hide()
        root.addWidget(self.ai_stream_frame)

        self.text_edit = ComposerTextEdit(self)
        self.text_edit.submitRequested.connect(self._submit)
        self.text_edit.textChanged.connect(self._on_text_changed)
        self.text_edit.document().contentsChanged.connect(self._adjust_editor_height)
        self.text_edit.viewResized.connect(self._adjust_editor_height)
        root.addWidget(self.text_edit)

        self.toolbar = QFrame(self)
        self.toolbar.setObjectName("ComposerToolbar")
        self.toolbar.setAccessibleName("Thanh công cụ soạn tin nhắn")
        toolbar_layout = QHBoxLayout(self.toolbar)
        toolbar_layout.setContentsMargins(0, 0, 0, 0)
        toolbar_layout.setSpacing(3)
        self.emoji_button = self._tool_button("smile", "Biểu tượng cảm xúc", "Chọn biểu tượng cảm xúc")
        self.emoji_button.clicked.connect(self._open_emoji_picker)
        self.image_button = self._tool_button("image", "Đính kèm ảnh", "Chọn ảnh để đính kèm")
        self.image_button.clicked.connect(lambda: self._pick_files("image"))
        self.video_button = self._tool_button("video", "Đính kèm video", "Chọn video để đính kèm")
        self.video_button.clicked.connect(lambda: self._pick_files("video"))
        self.file_button = self._tool_button("file", "Đính kèm tệp", "Chọn tệp để đính kèm")
        self.file_button.clicked.connect(lambda: self._pick_files("file"))
        self.mention_button = self._tool_button("mention", "Nhắc đến thành viên", "Nhắc đến thành viên trong nhóm")
        self.mention_button.clicked.connect(self._open_mention_picker)
        self.sticker_button = self._tool_button("sticker", "Chọn sticker", "Tìm và gửi sticker")
        self.sticker_button.clicked.connect(self._open_sticker_picker)
        self.more_button = self._tool_button("more", "Tùy chọn khác", "Tùy chọn khác")
        self.more_button.clicked.connect(self._show_more_menu)
        toolbar_layout.addWidget(self.emoji_button)
        toolbar_layout.addWidget(self.image_button)
        toolbar_layout.addWidget(self.video_button)
        toolbar_layout.addWidget(self.file_button)
        toolbar_layout.addWidget(self.mention_button)
        toolbar_layout.addWidget(self.sticker_button)
        toolbar_layout.addWidget(self.more_button)
        toolbar_layout.addStretch(1)

        self.send_button = QPushButton(self.toolbar)
        self.send_button.setObjectName("ComposerSend")
        self.send_button.setAccessibleName("Gửi tin nhắn")
        self.send_button.setToolTip("Gửi tin nhắn (Enter hoặc Ctrl+Enter)")
        self.send_button.setIconSize(QSize(20, 20))
        self.send_button.setFixedSize(42, 38)
        self.send_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_button.clicked.connect(self._submit)
        self._tool_buttons.append((self.send_button, "send"))
        toolbar_layout.addWidget(self.send_button)
        root.addWidget(self.toolbar)

        self.status_label = QLabel(self)
        self.status_label.setObjectName("ComposerStatus")
        self.status_label.setAccessibleName("Trạng thái soạn tin nhắn")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        root.addWidget(self.status_label)

        self.emoji_picker = EmojiPicker(self)
        self.emoji_picker.emojiSelected.connect(self._insert_emoji)
        self.mention_picker = MentionPicker(self)
        self.mention_picker.profileSelected.connect(self._insert_mention)
        self.sticker_picker = StickerPicker(self, sticker_service=sticker_service)
        self.sticker_picker.searchRequested.connect(self.stickerSearchRequested.emit)
        self.sticker_picker.categoryRequested.connect(self.stickerCategoryRequested.emit)
        self.sticker_picker.discoveryRequested.connect(self.stickerDiscoveryRequested.emit)
        self.sticker_picker.stickerSelected.connect(self._send_sticker)
        self.sticker_picker.customStickerSelected.connect(self._send_custom_sticker)

        self.set_theme("light")
        self._update_enabled()

    def _tool_button(self, icon_name: str, name: str, tooltip: str) -> QPushButton:
        button = self._icon_button(icon_name, name, tooltip, self.toolbar)
        self._tool_buttons.append((button, icon_name))
        return button

    def _icon_button(self, icon_name: str, name: str, tooltip: str, parent: QWidget) -> QPushButton:
        button = QPushButton(parent)
        button.setObjectName("ComposerButton")
        button.setAccessibleName(name)
        button.setToolTip(tooltip)
        button.setIcon(render_icon(icon_name, get_palette(self._theme)["text_secondary"], size=20))
        button.setIconSize(QSize(20, 20))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        palette = get_palette(self._theme)
        widget_palette = self.palette()
        widget_palette.setColor(QPalette.ColorRole.Window, QColor(palette["bg_surface"]))
        widget_palette.setColor(QPalette.ColorRole.Base, QColor(palette["bg_subtle"]))
        widget_palette.setColor(QPalette.ColorRole.Button, QColor(palette["bg_surface"]))
        widget_palette.setColor(QPalette.ColorRole.WindowText, QColor(palette["text_primary"]))
        widget_palette.setColor(QPalette.ColorRole.Text, QColor(palette["text_primary"]))
        widget_palette.setColor(QPalette.ColorRole.ButtonText, QColor(palette["text_primary"]))
        widget_palette.setColor(QPalette.ColorRole.Highlight, QColor(palette["accent"]))
        widget_palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
        self.setPalette(widget_palette)
        seen: set[int] = set()
        for button, icon_name in self._tool_buttons:
            if id(button) in seen:
                continue
            seen.add(id(button))
            color = "#FFFFFF" if button is self.send_button else palette["text_secondary"]
            button.setIcon(render_icon(icon_name, color, size=20))
        for button in self._attachment_remove_buttons:
            button.setIcon(render_icon("close", palette["text_secondary"], size=20))
        self.sticker_picker.set_theme(self._theme)
        self.update()

    def set_conversation(self, conversation: dict | None) -> None:
        self._save_current_draft()
        new_key = self._conversation_key(conversation)
        same_thread = new_key == self._thread_key
        self._conversation = dict(conversation) if isinstance(conversation, dict) else None
        self._thread_key = new_key
        if self._conversation is None:
            self._is_group = False
        else:
            self._is_group = bool(
                self._conversation.get("kind") == "group"
                or self._conversation.get("threadKind") == "group"
                or self._conversation.get("is_group")
                or self._conversation.get("isGroup")
            )
        if not same_thread:
            self._close_pickers()
            self._mention_cursor = None
            self._emoji_cursor = None
            self._mention_thread_key = None
            self._emoji_thread_key = None
            self._set_text(self._drafts.get(new_key, "") if new_key is not None else "", [])
            self.set_quote(None)
            self.ai_stream_frame.hide()
            self._ai_stream_thread = ""
            self._ai_stream_text = ""
            self._attachments = []
            self._refresh_attachments()
            deferred = self._deferred_restores.pop(new_key, None)
            if deferred is not None:
                self.restore_payload(deferred)
        self.mention_button.setVisible(self._is_group)
        self._update_enabled()
        if self._conversation is not None and self.isVisible():
            self.text_edit.setFocus()

    @staticmethod
    def _conversation_key(conversation: dict | None) -> Any:
        if not isinstance(conversation, dict):
            return None
        identifier = (
            conversation.get("thread_id")
            or conversation.get("threadId")
            or conversation.get("conversation_id")
            or conversation.get("id")
        )
        if identifier not in (None, ""):
            return ("thread", str(identifier))
        return ("anonymous", id(conversation))

    def _save_current_draft(self) -> None:
        if self._thread_key is not None:
            self._drafts[self._thread_key] = self.text_edit.toPlainText()

    def begin_ai_stream(self, thread_id: str, meta: dict | None = None) -> None:
        self._ai_stream_thread = str(thread_id or "")
        self._ai_stream_text = ""
        label = "AI đang trả lời…"
        if isinstance(meta, dict):
            sender = str(meta.get("sender_name") or "").strip()
            if sender:
                label = f"AI đang trả lời {sender}…"
        self.ai_stream_title.setText(label)
        self.ai_stream_body.setText("")
        self.ai_stream_body.setToolTip("")
        self.ai_stream_stop.setEnabled(True)
        self.ai_tool_status.clear()
        self.ai_tool_status.hide()
        self.ai_stream_frame.show()

    def set_ai_tool_status(self, thread_id: str, event: object) -> None:
        if not self._ai_stream_thread or str(thread_id or "") != self._ai_stream_thread:
            return
        if not isinstance(event, dict):
            return
        phase = str(event.get("phase") or "").strip().casefold()
        name = str(event.get("name") or "").strip()
        if phase == "running":
            self.ai_tool_status.setText(_AI_TOOL_STATUS_LABELS.get(name, "Đang tra cứu ngữ cảnh…"))
            self.ai_tool_status.show()
        elif phase == "error":
            self.ai_tool_status.setText("Công cụ chưa lấy được dữ liệu; AI sẽ thử tiếp.")
            self.ai_tool_status.show()
        else:
            self.ai_tool_status.setText("Đã có dữ liệu, AI đang trả lời…")
            self.ai_tool_status.show()
            QTimer.singleShot(900, lambda: self._hide_ai_tool_status(thread_id))

    def _hide_ai_tool_status(self, thread_id: str) -> None:
        if str(thread_id or "") == self._ai_stream_thread:
            self.ai_tool_status.hide()

    def append_ai_stream(self, thread_id: str, text: str) -> None:
        if not self._ai_stream_thread or str(thread_id or "") != self._ai_stream_thread:
            return
        self._ai_stream_text += str(text or "")
        preview = _sanitize_ai_stream_preview(self._ai_stream_text).strip()
        if len(preview) > 600:
            preview = "…" + preview[-600:]
        self.ai_stream_body.setText(preview)
        self.ai_stream_body.setToolTip(self._ai_stream_text[-2000:])

    def end_ai_stream(self, thread_id: str, ok: bool, error: str = "") -> None:
        if str(thread_id or "") != self._ai_stream_thread:
            return
        self.ai_stream_frame.hide()
        self.ai_tool_status.clear()
        self.ai_tool_status.hide()
        self._ai_stream_thread = ""
        self._ai_stream_text = ""
        if not ok and error and error != "cancelled":
            self._show_status(f"AI gặp lỗi: {error}", "error")

    def has_ai_stream(self) -> bool:
        return bool(self._ai_stream_thread)

    def _stop_ai_stream(self) -> None:
        thread_id = self._ai_stream_thread
        if not thread_id:
            return
        self.aiStreamStopRequested.emit(thread_id)
        self.ai_stream_title.setText("Đang dừng phản hồi…")
        self.ai_stream_stop.setEnabled(False)

    def set_quote(self, quote: dict | None) -> None:
        self._quote = _normalize_quote(quote)
        self.quote_preview.setVisible(self._quote is not None)
        if self._quote is not None:
            sender = self._quote["senderName"] or self._quote["senderId"] or "Tin nhắn được trích dẫn"
            body = self._quote["text"] or {
                "image": "[Hình ảnh]", "video": "[Video]", "file": "[Tệp]", "sticker": "[Sticker]",
            }.get(self._quote["kind"], "[Tin nhắn]")
            self.quote_sender.setText(sender)
            self.quote_body.setText(body)
            self.quote_preview.setAccessibleDescription(f"Trích dẫn {sender}: {body}")
        else:
            self.quote_sender.clear()
            self.quote_body.clear()
            self.quote_preview.setAccessibleDescription("")
        self._update_enabled()

    def set_sticker_catalog(self, items: list[dict]) -> None:
        self.sticker_picker.set_items(items)

    def set_sticker_discovery(self, snapshot: dict) -> None:
        self.sticker_picker.set_discovery(snapshot)

    def set_sticker_discovery_loading(self, searching: bool) -> None:
        self.sticker_picker.set_discovery_loading(searching)

    def set_sticker_discovery_error(self, message: str) -> None:
        self.sticker_picker.set_discovery_error(message)

    def set_sticker_catalog_error(self, message: str) -> None:
        self.sticker_picker.set_catalog_error(message)

    def set_sending(self, sending: bool) -> None:
        self._sending = bool(sending)
        self._update_enabled()
        if self._sending:
            self._show_status("Đang chờ gửi tin nhắn…", "accent")
        else:
            self._clear_status()

    def restore_payload_for_thread(self, thread_id: str, payload: dict) -> None:
        key = ("thread", str(thread_id))
        if key == self._thread_key:
            self.restore_payload(payload)
        else:
            self._deferred_restores[key] = dict(payload)
            self._drafts[key] = str(payload.get("text") or "")

    def restore_payload(self, payload: dict) -> None:
        if not isinstance(payload, dict):
            return
        self._set_text(_as_text(payload.get("text")), [])
        self.set_quote(payload.get("quote"))
        restored: list[dict[str, Any]] = []
        seen: set[str] = set()
        total = 0
        for raw in payload.get("attachments") or []:
            if not isinstance(raw, dict) or len(restored) >= MAX_ATTACHMENTS:
                break
            path = _as_text(raw.get("path"))
            if not path:
                continue
            key = _path_key(path)
            if key in seen:
                continue
            kind = _as_text(raw.get("kind"))
            if kind not in {"image", "video", "file"}:
                kind = _file_kind(path) or "file"
            size = max(0, _as_int(raw.get("declaredSize"), 0))
            if size > MAX_FILE_BYTES or total + size > MAX_TOTAL_BYTES:
                continue
            seen.add(key)
            total += size
            restored_item = {
                "path": path,
                "kind": kind,
                "originalName": _as_text(raw.get("originalName")) or Path(path).name,
                "declaredMime": _as_text(raw.get("declaredMime")) or _declared_mime(path, kind),
                "declaredSize": size,
            }
            for key in ("sha256", "customStickerId"):
                value = _as_text(raw.get(key))
                if value:
                    restored_item[key] = value
            restored.append(restored_item)
        self._attachments = restored
        self._refresh_attachments()
        self._update_enabled()

    def _set_text(self, text: str, mentions: list[dict[str, Any]]) -> None:
        self._loading_text = True
        try:
            self.text_edit.setPlainText(text)
            self._mentions = [dict(mention) for mention in mentions]
            self._last_text = text
            cursor = self.text_edit.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            self.text_edit.setTextCursor(cursor)
        finally:
            self._loading_text = False
        self._adjust_editor_height()
        self._update_enabled()

    def _on_text_changed(self) -> None:
        if self._loading_text:
            return
        text = self.text_edit.toPlainText()
        previous = self._last_text if hasattr(self, "_last_text") else text
        if previous != text:
            self._mentions = self._shift_mentions(previous, text, self._mentions)
        self._last_text = text
        if self._thread_key is not None:
            self._drafts[self._thread_key] = text
        self._adjust_editor_height()
        self._update_enabled()
        if text.strip() and previous.strip() != text.strip():
            self.typingStarted.emit()

    @staticmethod
    def _shift_mentions(previous: str, current: str, mentions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        prefix = 0
        limit = min(len(previous), len(current))
        while prefix < limit and previous[prefix] == current[prefix]:
            prefix += 1
        suffix = 0
        while (
            suffix < limit - prefix
            and previous[len(previous) - suffix - 1] == current[len(current) - suffix - 1]
        ):
            suffix += 1
        old_end = len(previous) - suffix
        new_end = len(current) - suffix
        delta = new_end - old_end
        shifted: list[dict[str, Any]] = []
        for mention in mentions:
            start = _as_int(mention.get("pos"), -1)
            length = _as_int(mention.get("len"), 0)
            end = start + length
            if length <= 0 or start < 0 or end > len(previous):
                continue
            if end <= old_end and end <= prefix:
                shifted.append(mention)
            elif start >= old_end and start >= prefix:
                updated = dict(mention)
                updated["pos"] = start + delta
                shifted.append(updated)
        return shifted

    def _adjust_editor_height(self) -> None:
        height = int(self.text_edit.document().size().height()) + 12
        self.text_edit.setFixedHeight(max(58, min(160, height)))

    def _update_enabled(self) -> None:
        active = self._conversation is not None
        can_send = active and not self._sending and bool(self.text_edit.toPlainText().strip() or self._attachments)
        self.text_edit.setEnabled(active)
        self.send_button.setEnabled(can_send)
        for button in (self.image_button, self.video_button, self.file_button):
            button.setEnabled(active and not self._sending)
        self.emoji_button.setEnabled(active)
        self.mention_button.setEnabled(active and self._is_group)
        self.sticker_button.setEnabled(active and not self._sending)
        self.more_button.setEnabled(active)
        self.quote_remove.setEnabled(active and not self._sending)
        for button in self._attachment_remove_buttons:
            button.setEnabled(active and not self._sending)

    def _submit(self) -> None:
        if self._conversation is None or self._sending:
            return
        text = self.text_edit.toPlainText()
        if not text.strip() and not self._attachments:
            return
        mentions = [
            dict(mention) for mention in self._mentions
            if 0 <= _as_int(mention.get("pos"), -1)
            and _as_int(mention.get("len"), 0) > 0
            and _as_int(mention.get("pos")) + _as_int(mention.get("len")) <= len(text)
            and text[_as_int(mention.get("pos")) : _as_int(mention.get("pos")) + _as_int(mention.get("len"))].startswith("@")
        ]
        mentions.sort(key=lambda mention: mention["pos"])
        payload = {
            "text": text,
            "mentions": mentions,
            "quote": dict(self._quote) if self._quote is not None else None,
            "attachments": [dict(item) for item in self._attachments],
            "sticker": None,
        }
        self._set_text("", [])
        self.set_quote(None)
        self._attachments = []
        self._refresh_attachments()
        self._update_enabled()
        self.submitRequested.emit(payload)

    def _pick_files(self, kind: str) -> None:
        if self._conversation is None or self._sending:
            return
        caption = {"image": "Chọn ảnh đính kèm", "video": "Chọn video đính kèm", "file": "Chọn tệp đính kèm"}[kind]
        file_filter = {"image": IMAGE_FILTER, "video": VIDEO_FILTER, "file": FILE_FILTER}[kind]
        paths, _selected_filter = QFileDialog.getOpenFileNames(self, caption, "", file_filter)
        if paths:
            self._add_attachments(paths, kind)

    def _add_attachments(self, paths: list[str], kind_hint: str | None = None) -> None:
        if self._conversation is None or self._sending:
            return
        accepted: list[dict[str, Any]] = []
        errors: list[str] = []
        seen = {_path_key(item["path"]) for item in self._attachments}
        total = sum(_as_int(item.get("declaredSize"), 0) for item in self._attachments)
        for raw_path in paths:
            path = _as_text(raw_path)
            if not path:
                continue
            key = _path_key(path)
            if key in seen:
                errors.append(f"{Path(path).name}: tệp đã được đính kèm.")
                continue
            kind = _file_kind(path, kind_hint)
            if kind is None:
                errors.append(f"{Path(path).name}: định dạng không được hỗ trợ.")
                continue
            candidate = Path(path)
            try:
                size = candidate.stat().st_size
            except OSError:
                errors.append(f"{candidate.name}: không thể đọc tệp.")
                continue
            if size <= 0:
                errors.append(f"{candidate.name}: tệp rỗng không thể gửi.")
                continue
            if size > MAX_FILE_BYTES:
                errors.append(f"{candidate.name}: vượt quá giới hạn 50 MB mỗi tệp.")
                continue
            if total + size > MAX_TOTAL_BYTES:
                errors.append(f"{candidate.name}: tổng dung lượng vượt quá 100 MB.")
                continue
            if len(self._attachments) + len(accepted) >= MAX_ATTACHMENTS:
                errors.append("Chỉ được đính kèm tối đa 10 tệp.")
                continue
            seen.add(key)
            total += size
            accepted.append(
                {
                    "path": path,
                    "kind": kind,
                    "originalName": candidate.name,
                    "declaredMime": _declared_mime(path, kind),
                    "declaredSize": size,
                }
            )
        if accepted:
            self._attachments.extend(accepted)
            self._refresh_attachments()
        if errors:
            self._show_status("\n".join(errors), "error")
            self._warn("Không thể đính kèm", "\n".join(errors))
        self._update_enabled()

    def _warn(self, title: str, message: str) -> None:
        QMessageBox.warning(self, title, message)

    def _refresh_attachments(self) -> None:
        _clear_layout(self.attachment_layout)
        self._attachment_remove_buttons = []
        for index, item in enumerate(self._attachments):
            chip = QFrame(self.attachment_host)
            chip.setObjectName("ComposerAttachment")
            chip.setAccessibleName(f"Tệp đính kèm {item['originalName']}")
            chip.setToolTip(f"{item['originalName']} • {_format_size(item['declaredSize'])}")
            layout = QHBoxLayout(chip)
            layout.setContentsMargins(7, 4, 4, 4)
            layout.setSpacing(6)
            icon = QLabel(chip)
            icon.setObjectName("ComposerAttachmentIcon")
            icon.setAccessibleName("Loại tệp")
            icon.setPixmap(render_icon_pixmap(item["kind"], get_palette(self._theme)["text_secondary"], size=18))
            info = QVBoxLayout()
            info.setSpacing(0)
            name = QLabel(item["originalName"], chip)
            name.setObjectName("ComposerAttachmentName")
            name.setTextFormat(Qt.TextFormat.PlainText)
            meta = QLabel(f"{_format_size(item['declaredSize'])} • {item['kind']}", chip)
            meta.setObjectName("ComposerAttachmentMeta")
            meta.setTextFormat(Qt.TextFormat.PlainText)
            info.addWidget(name)
            info.addWidget(meta)
            layout.addWidget(icon)
            layout.addLayout(info)
            remove = self._icon_button("close", f"Xoá tệp {item['originalName']}", f"Xoá {item['originalName']}", chip)
            remove.clicked.connect(lambda _checked=False, position=index: self._remove_attachment(position))
            layout.addWidget(remove)
            self._attachment_remove_buttons.append(remove)
            self.attachment_layout.addWidget(chip)
        self.attachment_layout.addStretch(1)
        self.attachment_scroll.setVisible(bool(self._attachments))
        self._update_enabled()

    def _remove_attachment(self, index: int) -> None:
        if self._sending or not 0 <= index < len(self._attachments):
            return
        del self._attachments[index]
        self._refresh_attachments()

    def _open_emoji_picker(self) -> None:
        if self._conversation is None:
            return
        self._emoji_cursor = self.text_edit.textCursor()
        self._emoji_thread_key = self._thread_key
        self.emoji_picker.show()

    def _insert_emoji(self, emoji: str) -> None:
        cursor = self._emoji_cursor
        if cursor is not None and self._emoji_thread_key == self._thread_key and self._conversation is not None:
            cursor.insertText(emoji)
            self.text_edit.setTextCursor(cursor)
        self.emoji_picker.close()
        self.text_edit.setFocus()

    def _open_mention_picker(self) -> None:
        if self._conversation is None or not self._is_group:
            return
        self._mention_cursor = self.text_edit.textCursor()
        self._mention_thread_key = self._thread_key
        try:
            fallback = _profile_list(
                self._conversation.get("members")
                or self._conversation.get("profiles")
                or self._conversation.get("users")
                or []
            )
            provided = self._call_profile_provider() if self._profile_provider is not None else fallback
            raw_profiles = _profile_list(provided) if provided is not None else fallback
        except Exception as error:
            raw_profiles = []
            self._show_status(f"Không tải được danh sách thành viên: {error}", "error")
        profiles: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for raw in raw_profiles:
            profile = _normalize_profile(raw)
            if profile is None:
                continue
            key = (profile["uid"], profile["name"])
            if key not in seen:
                seen.add(key)
                profiles.append(profile)
        self.mention_picker.set_profiles(profiles)
        self.mention_picker.show()
        self.mention_picker.raise_()

    def _call_profile_provider(self) -> Any:
        provider = self._profile_provider
        try:
            signature = inspect.signature(provider)
        except (TypeError, ValueError):
            return provider()
        for parameter in signature.parameters.values():
            if parameter.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL,
            ) and parameter.default is inspect.Parameter.empty:
                return provider("")
        return provider()

    def _insert_mention(self, profile: dict[str, Any]) -> None:
        cursor = self._mention_cursor
        if cursor is None or self._mention_thread_key != self._thread_key or self._conversation is None:
            return
        name = _as_text(profile.get("name")).strip().lstrip("@")
        if not name:
            return
        document = self.text_edit.document()
        position = _python_position(document, cursor.position())
        token = f"@{name}"
        cursor.insertText(token)
        self.text_edit.setTextCursor(cursor)
        self._mentions.append(
            {
                "uid": _as_text(profile.get("uid")),
                "pos": position,
                "len": len(token),
                "type": _as_int(profile.get("type"), 0),
            }
        )
        self.text_edit.setFocus()

    def insert_mention_from_profile(self, profile: dict[str, Any]) -> None:
        if self._conversation is None:
            return
        self._mention_cursor = self.text_edit.textCursor()
        self._mention_thread_key = self._thread_key
        self._insert_mention(profile)
        self._mention_cursor = None
        self._mention_thread_key = None

    def _open_sticker_picker(self) -> None:
        if self._conversation is None or self._sending:
            return
        self.sticker_picker.show()
        self.sticker_picker.raise_()
        self.sticker_picker.search_edit.setFocus()

    def _send_sticker(self, sticker: dict[str, Any]) -> None:
        if self._conversation is None or self._sending:
            return
        if (self.text_edit.toPlainText().strip() or self._quote is not None or self._attachments) and QMessageBox.question(
            self,
            "Gửi sticker?",
            "Nội dung nhập, trích dẫn và tệp đính kèm hiện tại sẽ bị xoá khi gửi sticker. Tiếp tục?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        payload = {
            "text": "",
            "mentions": [],
            "quote": None,
            "attachments": [],
            "sticker": _normalize_sticker(sticker),
        }
        self._set_text("", [])
        self.set_quote(None)
        self._attachments = []
        self._refresh_attachments()
        self._update_enabled()
        self.submitRequested.emit(payload)

    def _send_custom_sticker(self, item: object) -> None:
        if self._conversation is None or self._sending or self._sticker_service is None:
            return
        if (self.text_edit.toPlainText().strip() or self._quote is not None or self._attachments) and QMessageBox.question(
            self,
            "Gửi sticker?",
            "Nội dung nhập, trích dẫn và tệp đính kèm hiện tại sẽ bị xoá khi gửi sticker. Tiếp tục?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        thread_key = self._thread_key
        try:
            saved = self._sticker_service.commit(item) if not isinstance(item, dict) else item
            sticker = _zalo_sticker_payload(saved)
            attachment = None if sticker is not None else self._sticker_service.attachment_for(saved)
        except Exception as error:
            message = str(error) or "Không thể lưu sticker."
            self._show_status(message, "error")
            self._warn("Không thể lưu sticker", message)
            return
        if self._thread_key != thread_key or self._conversation is None:
            self._show_status("Đã lưu sticker nhưng chưa gửi vì hội thoại đã thay đổi.", "warning")
            self.sticker_picker.close()
            return
        payload = {
            "text": "",
            "mentions": [],
            "quote": None,
            "attachments": [] if sticker is not None else [attachment],
            "sticker": sticker,
        }
        self._set_text("", [])
        self.set_quote(None)
        self._attachments = []
        self._refresh_attachments()
        self._update_enabled()
        self.submitRequested.emit(payload)
        self.sticker_picker.close()

    def _show_more_menu(self) -> None:
        if self._conversation is None:
            return
        menu = QMenu(self)
        menu.setObjectName("ComposerMoreMenu")
        menu.setAccessibleName("Tùy chọn soạn tin nhắn")
        clear_action = menu.addAction("Xoá bản nháp")
        limits_action = menu.addAction("Giới hạn đính kèm")
        chosen = menu.exec(self.more_button.mapToGlobal(self.more_button.rect().bottomLeft()))
        if chosen is clear_action:
            self._set_text("", [])
            self.set_quote(None)
            self._attachments = []
            self._refresh_attachments()
        elif chosen is limits_action:
            self._warn(
                "Giới hạn đính kèm",
                "Tối đa 10 tệp, mỗi tệp không quá 50 MB và tổng dung lượng không quá 100 MB.",
            )

    def _show_status(self, message: str, tone: str = "neutral") -> None:
        self._status_tone = tone
        self.status_label.setProperty("tone", tone)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)
        self.status_label.setText(message)
        self.status_label.setVisible(bool(message))
        if tone == "error":
            self._status_timer.start()
        else:
            self._status_timer.stop()

    def _clear_transient_status(self) -> None:
        if not self._sending:
            self._clear_status()

    def _clear_status(self) -> None:
        self._status_timer.stop()
        self.status_label.clear()
        self.status_label.hide()

    def _close_pickers(self) -> None:
        self.emoji_picker.close()
        self.mention_picker.close()
        self.sticker_picker.close()

    def closeEvent(self, event) -> None:
        self._save_current_draft()
        self._close_pickers()
        super().closeEvent(event)
