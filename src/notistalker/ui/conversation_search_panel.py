from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from PySide6.QtCore import QDate, QEvent, QObject, QPointF, QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen, QTextCharFormat, QTextLayout
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from ..storage import Storage
from ..text_search import fold_search_text, match_ranges, snippet
from .icons import paint_avatar, render_icon, render_icon_pixmap
from .style import get_palette


SEARCH_PAGE_SIZE = 30
SEARCH_DEBOUNCE_MS = 180


def format_search_timestamp(ms: int | None, *, now: datetime | None = None) -> str:
    if not ms or ms <= 0:
        return ""
    try:
        dt = datetime.fromtimestamp(ms / 1000.0)
    except (OSError, OverflowError, ValueError):
        return ""
    ref = now or datetime.now()
    if dt.date() == ref.date():
        return dt.strftime("%H:%M")
    if dt.year == ref.year:
        return dt.strftime("%d/%m %H:%M")
    return dt.strftime("%d/%m/%Y")


def resolve_date_range(
    preset: str,
    start_date: date | None = None,
    end_date: date | None = None,
    *,
    now: datetime | None = None,
) -> tuple[int | None, int | None]:
    """Return [start_ms, end_ms) using local calendar day boundaries."""
    ref = now or datetime.now()
    today_start = datetime(ref.year, ref.month, ref.day)
    tomorrow_start = today_start + timedelta(days=1)

    if preset == "today":
        return int(today_start.timestamp() * 1000), int(tomorrow_start.timestamp() * 1000)
    if preset == "yesterday":
        yest_start = today_start - timedelta(days=1)
        return int(yest_start.timestamp() * 1000), int(today_start.timestamp() * 1000)
    if preset == "7d":
        start = today_start - timedelta(days=6)
        return int(start.timestamp() * 1000), int(tomorrow_start.timestamp() * 1000)
    if preset == "30d":
        start = today_start - timedelta(days=29)
        return int(start.timestamp() * 1000), int(tomorrow_start.timestamp() * 1000)
    if preset == "custom":
        d_start = start_date or ref.date()
        d_end = end_date or d_start
        if d_start > d_end:
            d_start, d_end = d_end, d_start
        s_dt = datetime(d_start.year, d_start.month, d_start.day)
        e_dt = datetime(d_end.year, d_end.month, d_end.day) + timedelta(days=1)
        return int(s_dt.timestamp() * 1000), int(e_dt.timestamp() * 1000)
    return None, None


def _build_search_display(message: dict[str, Any], query: str, media_dir: Path | None) -> dict[str, Any]:
    sender_id = str(message.get("sender_id") or "")
    sender_name = str(message.get("resolved_sender_name") or message.get("sender_name") or sender_id or "Người gửi")
    ts_ms = message.get("server_ts_ms") or message.get("received_at_ms")
    time_text = format_search_timestamp(ts_ms)
    raw_text = " ".join(str(message.get("text") or "").split())
    if not raw_text:
        kind = str(message.get("kind") or "text")
        raw_text = f"[{kind}]"
    ranges = match_ranges(raw_text, query)
    snip_text = snippet(raw_text, ranges, max_chars=160)
    snip_ranges = match_ranges(snip_text, query)
    rel_avatar = str(message.get("sender_avatar_path") or "")
    avatar_path = (media_dir / rel_avatar) if (media_dir is not None and rel_avatar) else None
    return {
        "message_id": str(message.get("message_id") or ""),
        "thread_id": str(message.get("thread_id") or ""),
        "sender_id": sender_id,
        "sender_name": sender_name,
        "time": time_text,
        "snippet": snip_text,
        "ranges": snip_ranges,
        "avatar_path": avatar_path,
    }


class _SearchWorkerEmitter(QObject):
    ready = Signal(int, str, object)
    failed = Signal(int, str, str)


class _SearchWorkerTask(QRunnable):
    def __init__(
        self,
        storage: Storage,
        account_id: str,
        thread_id: str,
        query: str,
        generation: int,
        emitter: _SearchWorkerEmitter,
        *,
        sender_id: str | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        cursor: tuple[int, int, str] | None = None,
        limit: int = SEARCH_PAGE_SIZE,
    ):
        super().__init__()
        self.storage = storage
        self.account_id = account_id
        self.thread_id = thread_id
        self.query = query
        self.generation = generation
        self.emitter = emitter
        self.sender_id = sender_id
        self.start_ms = start_ms
        self.end_ms = end_ms
        self.cursor = cursor
        self.limit = limit

    def run(self) -> None:
        try:
            before_version = self.storage.thread_version(self.thread_id)
            payload = self.storage.search_thread_messages(
                self.account_id,
                self.thread_id,
                self.query,
                sender_id=self.sender_id,
                start_ms=self.start_ms,
                end_ms=self.end_ms,
                cursor=self.cursor,
                limit=self.limit,
            )
            if before_version != self.storage.thread_version(self.thread_id):
                payload = {**payload, "_stale": True}
            try:
                self.emitter.ready.emit(self.generation, self.thread_id, payload)
            except RuntimeError:
                pass
        except Exception as error:
            try:
                self.emitter.failed.emit(self.generation, self.thread_id, str(error))
            except RuntimeError:
                pass


class SearchResultDelegate(QStyledItemDelegate):
    def __init__(self, parent: QObject | None = None, media_dir: Path | None = None):
        super().__init__(parent)
        self._theme = "light"
        self._media_dir = media_dir

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        return QSize(option.rect.width(), 74)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        data = index.data(Qt.UserRole)
        if not isinstance(data, dict):
            super().paint(painter, option, index)
            return
        display = data.get("_search_display")
        if not isinstance(display, dict):
            display = _build_search_display(data, "", self._media_dir)

        p = get_palette(self._theme)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        outer = QRectF(option.rect).adjusted(4, 2, -4, -2)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        if selected:
            row_bg = p["conv_selected_bg"]
            painter.setPen(QPen(QColor(p["conv_selected_border"]), 1.0))
        elif hovered:
            row_bg = p["bg_subtle"]
            painter.setPen(Qt.NoPen)
        else:
            row_bg = p["bg_surface"]
            painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor(row_bg)))
        painter.drawRoundedRect(outer, 10, 10)

        if selected:
            bar = QRectF(option.rect.left() + 1, outer.center().y() - 16, 3, 32)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(p["accent"])))
            painter.drawRoundedRect(bar, 1.5, 1.5)

        av_size = 36
        av_rect = QRectF(outer.left() + 10, outer.center().y() - av_size / 2.0, av_size, av_size)
        paint_avatar(
            painter,
            av_rect,
            display["sender_name"],
            display["sender_id"] or display["sender_name"],
            avatar_path=display.get("avatar_path"),
            badge_bg=row_bg,
            font_base=option.font,
        )

        text_left = float(av_rect.right() + 10)
        text_right = float(outer.right() - 10)
        avail_w = max(40.0, text_right - text_left)

        ts_font = QFont(option.font)
        ts_font.setPixelSize(11)
        try:
            ts_font.setFeature(QFont.Tag("tnum"), 1)
        except (AttributeError, TypeError, ValueError):
            pass
        ts_fm = QFontMetrics(ts_font)
        ts_text = str(display.get("time") or "")
        ts_w = min(avail_w * 0.42, float(ts_fm.horizontalAdvance(ts_text)) + 4.0) if ts_text else 0.0

        name_font = QFont(option.font)
        name_font.setPixelSize(12.5)
        name_font.setWeight(QFont.Weight.DemiBold)
        name_fm = QFontMetrics(name_font)
        name_w = max(20.0, avail_w - (ts_w + 6.0 if ts_w > 0 else 0.0))
        top_y = float(outer.top() + 6)

        painter.setFont(name_font)
        painter.setPen(QColor(p["text_primary"]))
        painter.drawText(
            QRectF(text_left, top_y, name_w, 20.0),
            Qt.AlignLeft | Qt.AlignVCenter,
            name_fm.elidedText(display["sender_name"], Qt.ElideRight, int(name_w)),
        )
        if ts_text and ts_w > 0:
            painter.setFont(ts_font)
            painter.setPen(QColor(p["text_muted"]))
            painter.drawText(
                QRectF(text_right - ts_w, top_y, ts_w, 20.0),
                Qt.AlignRight | Qt.AlignVCenter,
                ts_fm.elidedText(ts_text, Qt.ElideRight, int(ts_w)),
            )

        snip_text = str(display.get("snippet") or "")
        snip_ranges = list(display.get("ranges") or [])
        snip_font = QFont(option.font)
        snip_font.setPixelSize(12)
        snip_fm = QFontMetrics(snip_font)
        snip_y = float(outer.top() + 28)

        painter.setFont(snip_font)
        painter.setPen(QColor(p["text_secondary"]))

        highlight_fmt = QTextCharFormat()
        highlight_fmt.setBackground(QBrush(QColor(p["accent_soft"])))
        highlight_fmt.setForeground(QBrush(QColor(p["accent_text"])))
        highlight_fmt.setFontWeight(QFont.Weight.DemiBold)

        layout = QTextLayout(snip_text, snip_font)
        format_ranges = []
        for start, end in snip_ranges:
            if 0 <= start < end <= len(snip_text):
                fr = QTextLayout.FormatRange()
                fr.start = start
                fr.length = end - start
                fr.format = highlight_fmt
                format_ranges.append(fr)
        if format_ranges:
            layout.setFormats(format_ranges)

        layout.beginLayout()
        line1 = layout.createLine()
        line2 = None
        if line1.isValid():
            line1.setLineWidth(avail_w)
            line1.setPosition(QPointF(0.0, 0.0))
            line2 = layout.createLine()
            if line2.isValid():
                line2.setLineWidth(avail_w)
                line2.setPosition(QPointF(0.0, line1.height()))
        layout.endLayout()

        if line1.isValid():
            line1.draw(painter, QPointF(text_left, snip_y))
        if line2 is not None and line2.isValid():
            line2_end = line2.textStart() + line2.textLength()
            if line2_end < len(snip_text):
                tail = snip_text[line2.textStart() :]
                elided_tail = snip_fm.elidedText(tail, Qt.ElideRight, max(16, int(avail_w)))
                elided_layout = QTextLayout(elided_tail, snip_font)
                tail_formats = []
                tail_limit = max(0, len(elided_tail) - 1)
                for start, end in snip_ranges:
                    rel_start = start - line2.textStart()
                    rel_end = min(end - line2.textStart(), tail_limit)
                    if 0 <= rel_start < rel_end:
                        fr = QTextLayout.FormatRange()
                        fr.start = rel_start
                        fr.length = rel_end - rel_start
                        fr.format = highlight_fmt
                        tail_formats.append(fr)
                if tail_formats:
                    elided_layout.setFormats(tail_formats)
                elided_layout.beginLayout()
                elided_line = elided_layout.createLine()
                if elided_line.isValid():
                    elided_line.setLineWidth(avail_w)
                elided_layout.endLayout()
                if elided_line.isValid():
                    elided_line.draw(painter, QPointF(text_left, snip_y + line1.height()))
            else:
                line2.draw(painter, QPointF(text_left, snip_y + line1.height()))

        painter.restore()


class ConversationSearchPanel(QFrame):
    closed = Signal()
    resultActivated = Signal(str, str)

    def __init__(
        self,
        paths: Any,
        storage: Storage,
        account_id: str,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.paths = paths
        self.storage = storage
        self.account_id = account_id
        self._theme = "light"
        self._thread_id: str | None = None
        self._thread_name = ""
        self._generation = 0
        self._last_query = ""
        self._next_cursor: tuple[int, int, str] | None = None
        self._has_more = False
        self._loading = False
        self._loading_more = False
        self._error = ""
        self._results: list[dict[str, Any]] = []
        self._pending_version: Any = None

        self.setObjectName("ConversationSearchPanel")
        self.setAccessibleName("Tìm kiếm trong trò chuyện")
        self.setMinimumWidth(300)
        self.setMaximumWidth(380)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(22)
        shadow.setOffset(-3, 0)
        shadow.setColor(QColor(15, 23, 42, 36))
        self.setGraphicsEffect(shadow)

        self._search_pool = QThreadPool(self)
        self._search_pool.setMaxThreadCount(1)
        self._emitter = _SearchWorkerEmitter(self)
        self._emitter.ready.connect(self._on_search_ready)
        self._emitter.failed.connect(self._on_search_failed)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(SEARCH_DEBOUNCE_MS)
        self._debounce.timeout.connect(self._execute_new_search)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame(self)
        header.setObjectName("SearchPanelHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(12, 10, 10, 10)
        header_layout.setSpacing(8)
        heading = QVBoxLayout()
        heading.setSpacing(1)
        self.title_label = QLabel("Tìm kiếm trong trò chuyện", header)
        self.title_label.setObjectName("SectionTitle")
        self.subtitle_label = QLabel("", header)
        self.subtitle_label.setObjectName("Muted")
        self.subtitle_label.setTextFormat(Qt.PlainText)
        heading.addWidget(self.title_label)
        heading.addWidget(self.subtitle_label)
        header_layout.addLayout(heading, 1)

        self.close_btn = QPushButton(header)
        self.close_btn.setObjectName("SearchIconButton")
        self.close_btn.setAccessibleName("Đóng tìm kiếm")
        self.close_btn.setToolTip("Đóng (Esc)")
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.clicked.connect(self.request_close)
        header_layout.addWidget(self.close_btn)
        root.addWidget(header)

        controls = QWidget(self)
        controls_layout = QVBoxLayout(controls)
        controls_layout.setContentsMargins(12, 10, 12, 8)
        controls_layout.setSpacing(7)

        self.search_input = QLineEdit(controls)
        self.search_input.setObjectName("SearchPanelInput")
        self.search_input.setPlaceholderText("Nhập từ khóa cần tìm...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setAccessibleName("Từ khóa tìm kiếm trong trò chuyện")
        self._search_leading_action = self.search_input.addAction(
            render_icon("search", "#858E9B", size=14), QLineEdit.LeadingPosition
        )
        self.search_input.textChanged.connect(self._on_query_changed)
        controls_layout.addWidget(self.search_input)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.sender_combo = QComboBox(controls)
        self.sender_combo.setObjectName("SearchFilterCombo")
        self.sender_combo.setAccessibleName("Lọc theo người gửi")
        self.sender_combo.addItem("Tất cả người gửi", None)
        self.sender_combo.currentIndexChanged.connect(self._on_filter_changed)

        self.date_combo = QComboBox(controls)
        self.date_combo.setObjectName("SearchFilterCombo")
        self.date_combo.setAccessibleName("Lọc theo ngày")
        for key, label in (
            ("all", "Mọi lúc"),
            ("today", "Hôm nay"),
            ("yesterday", "Hôm qua"),
            ("7d", "7 ngày qua"),
            ("30d", "30 ngày qua"),
            ("custom", "Tùy chọn ngày..."),
        ):
            self.date_combo.addItem(label, key)
        self.date_combo.currentIndexChanged.connect(self._on_date_preset_changed)

        filter_row.addWidget(self.sender_combo, 1)
        filter_row.addWidget(self.date_combo, 1)
        controls_layout.addLayout(filter_row)

        self.custom_date_row = QWidget(controls)
        custom_layout = QHBoxLayout(self.custom_date_row)
        custom_layout.setContentsMargins(0, 0, 0, 0)
        custom_layout.setSpacing(6)
        today_qdate = QDate.currentDate()
        self.date_from = QDateEdit(today_qdate.addDays(-7), self.custom_date_row)
        self.date_from.setObjectName("SearchDateEdit")
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("dd/MM/yyyy")
        self.date_from.setAccessibleName("Từ ngày")
        self.date_from.dateChanged.connect(self._on_filter_changed)

        sep_label = QLabel("→", self.custom_date_row)
        sep_label.setObjectName("Muted")
        sep_label.setAlignment(Qt.AlignCenter)

        self.date_to = QDateEdit(today_qdate, self.custom_date_row)
        self.date_to.setObjectName("SearchDateEdit")
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("dd/MM/yyyy")
        self.date_to.setAccessibleName("Đến ngày")
        self.date_to.dateChanged.connect(self._on_filter_changed)

        custom_layout.addWidget(self.date_from, 1)
        custom_layout.addWidget(sep_label)
        custom_layout.addWidget(self.date_to, 1)
        self.custom_date_row.hide()
        controls_layout.addWidget(self.custom_date_row)

        self.loading_bar = QProgressBar(controls)
        self.loading_bar.setObjectName("SearchProgress")
        self.loading_bar.setRange(0, 0)
        self.loading_bar.hide()
        controls_layout.addWidget(self.loading_bar)

        self.status_label = QLabel("Nhập từ khóa để tìm trong hội thoại", controls)
        self.status_label.setObjectName("Muted")
        self.status_label.setTextFormat(Qt.PlainText)
        controls_layout.addWidget(self.status_label)

        self.error_banner = QFrame(controls)
        self.error_banner.setObjectName("SearchErrorBanner")
        error_layout = QHBoxLayout(self.error_banner)
        error_layout.setContentsMargins(9, 7, 9, 7)
        error_layout.setSpacing(6)
        self.error_label = QLabel("", self.error_banner)
        self.error_label.setObjectName("SearchErrorText")
        self.error_label.setWordWrap(True)
        self.retry_btn = QPushButton("Thử lại", self.error_banner)
        self.retry_btn.setObjectName("SmallAction")
        self.retry_btn.clicked.connect(self._retry_search)
        error_layout.addWidget(self.error_label, 1)
        error_layout.addWidget(self.retry_btn)
        self.error_banner.hide()
        controls_layout.addWidget(self.error_banner)
        root.addWidget(controls)

        self.stack = QStackedWidget(self)
        # Page 0: idle
        idle_box = QWidget(self.stack)
        idle_layout = QVBoxLayout(idle_box)
        idle_layout.setAlignment(Qt.AlignCenter)
        idle_layout.setSpacing(8)
        self._idle_icon = QLabel(idle_box)
        self._idle_icon.setAlignment(Qt.AlignCenter)
        idle_title = QLabel("Tìm kiếm trong trò chuyện", idle_box)
        idle_title.setObjectName("SectionTitle")
        idle_title.setAlignment(Qt.AlignCenter)
        idle_hint = QLabel("Hỗ trợ tiếng Việt không dấu, lọc theo người gửi và ngày.", idle_box)
        idle_hint.setObjectName("Muted")
        idle_hint.setWordWrap(True)
        idle_hint.setAlignment(Qt.AlignCenter)
        idle_hint.setMaximumWidth(260)
        idle_layout.addWidget(self._idle_icon)
        idle_layout.addWidget(idle_title)
        idle_layout.addWidget(idle_hint)
        self.stack.addWidget(idle_box)

        # Page 1: results
        results_box = QWidget(self.stack)
        results_layout = QVBoxLayout(results_box)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.setSpacing(0)
        self.results_list = QListWidget(results_box)
        self.results_list.setObjectName("SearchResultsList")
        self.results_list.setUniformItemSizes(True)
        self.results_list.setMouseTracking(True)
        self.results_list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.delegate = SearchResultDelegate(self.results_list, getattr(paths, "media_dir", None))
        self.results_list.setItemDelegate(self.delegate)
        self.results_list.itemClicked.connect(self._on_item_clicked)
        results_layout.addWidget(self.results_list, 1)

        self.footer = QFrame(results_box)
        self.footer.setObjectName("SearchFooter")
        footer_layout = QHBoxLayout(self.footer)
        footer_layout.setContentsMargins(10, 7, 10, 7)
        self.load_more_btn = QPushButton("Tải thêm kết quả", self.footer)
        self.load_more_btn.setObjectName("SmallAction")
        self.load_more_btn.setCursor(Qt.PointingHandCursor)
        self.load_more_btn.clicked.connect(self.load_more)
        footer_layout.addWidget(self.load_more_btn)
        self.footer.hide()
        results_layout.addWidget(self.footer)
        self.stack.addWidget(results_box)

        # Page 2: empty
        empty_box = QWidget(self.stack)
        empty_layout = QVBoxLayout(empty_box)
        empty_layout.setAlignment(Qt.AlignCenter)
        empty_layout.setSpacing(8)
        self._empty_icon = QLabel(empty_box)
        self._empty_icon.setAlignment(Qt.AlignCenter)
        empty_title = QLabel("Không tìm thấy kết quả", empty_box)
        empty_title.setObjectName("SectionTitle")
        empty_title.setAlignment(Qt.AlignCenter)
        empty_hint = QLabel("Thử từ khóa khác hoặc đặt lại bộ lọc người gửi / ngày.", empty_box)
        empty_hint.setObjectName("Muted")
        empty_hint.setWordWrap(True)
        empty_hint.setAlignment(Qt.AlignCenter)
        empty_hint.setMaximumWidth(260)
        self.clear_filters_btn = QPushButton("Xóa bộ lọc", empty_box)
        self.clear_filters_btn.setObjectName("SmallAction")
        self.clear_filters_btn.setCursor(Qt.PointingHandCursor)
        self.clear_filters_btn.clicked.connect(self._reset_filters)
        self.clear_filters_btn.hide()
        empty_layout.addWidget(self._empty_icon)
        empty_layout.addWidget(empty_title)
        empty_layout.addWidget(empty_hint)
        empty_layout.addWidget(self.clear_filters_btn, 0, Qt.AlignCenter)
        self.stack.addWidget(empty_box)

        root.addWidget(self.stack, 1)

        self.installEventFilter(self)
        self.search_input.installEventFilter(self)
        self.results_list.installEventFilter(self)

        self.set_theme("light")
        self.hide()

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        p = get_palette(self._theme)
        self.delegate.set_theme(self._theme)
        self.close_btn.setIcon(render_icon("close", p["text_secondary"], size=16))
        self._search_leading_action.setIcon(render_icon("search", p["text_muted"], size=14))
        self._idle_icon.setPixmap(render_icon_pixmap("search", p["text_muted"], size=36))
        self._empty_icon.setPixmap(render_icon_pixmap("search", p["text_muted"], size=36))
        self.results_list.viewport().update()

    def set_thread(self, thread_id: str | None, thread_name: str = "") -> None:
        normalized = str(thread_id or "") or None
        changed = normalized != self._thread_id
        self._thread_id = normalized
        self._thread_name = str(thread_name or normalized or "")
        self.subtitle_label.setText(self._thread_name)
        if changed:
            self._generation += 1
            self._debounce.stop()
            self.reset(clear_query=True)
            self._reload_senders()

    def open_for_thread(self, thread_id: str, thread_name: str = "", initial_query: str | None = None) -> None:
        self.set_thread(thread_id, thread_name)
        self.show()
        self.raise_()
        if initial_query is not None and initial_query != self.search_input.text():
            self.search_input.setText(initial_query)
            self._debounce.stop()
            self._execute_new_search()
        elif fold_search_text(self.search_input.text().strip()):
            self._debounce.stop()
            self._execute_new_search()
        self.search_input.setFocus()
        self.search_input.selectAll()

    def request_close(self) -> None:
        self._debounce.stop()
        self._generation += 1
        self._loading = False
        self._loading_more = False
        self.loading_bar.hide()
        self.hide()
        self.closed.emit()

    def reset(self, *, clear_query: bool = True) -> None:
        self._debounce.stop()
        self._generation += 1
        if clear_query:
            self.search_input.blockSignals(True)
            try:
                self.search_input.clear()
            finally:
                self.search_input.blockSignals(False)
            self._last_query = ""
        self._reset_filters(trigger_search=False)
        self._clear_results()

    def _clear_results(self) -> None:
        self._results = []
        self._next_cursor = None
        self._has_more = False
        self._loading = False
        self._loading_more = False
        self._error = ""
        self.results_list.clear()
        self.loading_bar.hide()
        self.error_banner.hide()
        self.footer.hide()
        self.status_label.setText("Nhập từ khóa để tìm trong hội thoại")
        self.stack.setCurrentIndex(0)

    def _reload_senders(self) -> None:
        self.sender_combo.blockSignals(True)
        try:
            self.sender_combo.clear()
            self.sender_combo.addItem("Tất cả người gửi", None)
            if self._thread_id:
                try:
                    senders = self.storage.list_thread_senders(self.account_id, self._thread_id)
                except Exception:
                    senders = []
                for sender in senders:
                    sid = str(sender.get("sender_id") or "")
                    if not sid:
                        continue
                    label = str(sender.get("display_name") or sid)
                    self.sender_combo.addItem(label, sid)
        finally:
            self.sender_combo.blockSignals(False)

    def _on_query_changed(self, text: str) -> None:
        if not fold_search_text(text.strip()):
            self._last_query = ""
            self._generation += 1
            self._debounce.stop()
            self._clear_results()
            return
        self._debounce.start()

    def _on_date_preset_changed(self, _index: int) -> None:
        preset = str(self.date_combo.currentData() or "all")
        self.custom_date_row.setVisible(preset == "custom")
        self._on_filter_changed()

    def _on_filter_changed(self) -> None:
        self._update_clear_filters_visibility()
        if fold_search_text(self.search_input.text().strip()):
            self._debounce.stop()
            self._execute_new_search()

    def _reset_filters(self, *, trigger_search: bool = True) -> None:
        self.sender_combo.blockSignals(True)
        self.date_combo.blockSignals(True)
        try:
            self.sender_combo.setCurrentIndex(0)
            self.date_combo.setCurrentIndex(0)
            self.custom_date_row.hide()
        finally:
            self.sender_combo.blockSignals(False)
            self.date_combo.blockSignals(False)
        self._update_clear_filters_visibility()
        if trigger_search and fold_search_text(self.search_input.text().strip()):
            self._execute_new_search()

    def _has_active_filters(self) -> bool:
        return bool(self.sender_combo.currentData()) or str(self.date_combo.currentData() or "all") != "all"

    def _update_clear_filters_visibility(self) -> None:
        self.clear_filters_btn.setVisible(self._has_active_filters())

    def _current_date_bounds(self) -> tuple[int | None, int | None]:
        preset = str(self.date_combo.currentData() or "all")
        if preset != "custom":
            return resolve_date_range(preset)
        qd_from = self.date_from.date()
        qd_to = self.date_to.date()
        return resolve_date_range(
            "custom",
            date(qd_from.year(), qd_from.month(), qd_from.day()),
            date(qd_to.year(), qd_to.month(), qd_to.day()),
        )

    def _execute_new_search(self) -> None:
        query = self.search_input.text().strip()
        if not self._thread_id or not fold_search_text(query):
            self._clear_results()
            return
        self._last_query = query
        self._generation += 1
        self._next_cursor = None
        self._has_more = False
        self._results = []
        self.results_list.clear()
        self.footer.hide()
        self._error = ""
        self.error_banner.hide()
        self._loading = True
        self._loading_more = False
        self.loading_bar.show()
        self.status_label.setText("Đang tìm kiếm...")
        self._dispatch_search(self._generation, query, cursor=None)

    def load_more(self) -> None:
        if self._loading or self._loading_more or not self._has_more or not self._next_cursor or not self._thread_id:
            return
        query = self._last_query or self.search_input.text().strip()
        if not fold_search_text(query):
            return
        self._loading_more = True
        self.load_more_btn.setEnabled(False)
        self.load_more_btn.setText("Đang tải thêm...")
        self.loading_bar.show()
        self._dispatch_search(self._generation, query, cursor=self._next_cursor)

    def _retry_search(self) -> None:
        if self._results and self._next_cursor:
            self.error_banner.hide()
            self._error = ""
            self.load_more()
        else:
            self._execute_new_search()

    def _dispatch_search(self, generation: int, query: str, *, cursor: tuple[int, int, str] | None) -> None:
        assert self._thread_id is not None
        sender_id = self.sender_combo.currentData()
        start_ms, end_ms = self._current_date_bounds()
        task = _SearchWorkerTask(
            self.storage,
            self.account_id,
            self._thread_id,
            query,
            generation,
            self._emitter,
            sender_id=str(sender_id) if sender_id else None,
            start_ms=start_ms,
            end_ms=end_ms,
            cursor=cursor,
            limit=SEARCH_PAGE_SIZE,
        )
        self._search_pool.start(task)

    def _on_search_ready(self, generation: int, thread_id: str, payload: object) -> None:
        if generation != self._generation or thread_id != self._thread_id or not isinstance(payload, dict):
            return
        if payload.get("_stale"):
            if self.isVisible() and fold_search_text(self.search_input.text().strip()):
                self._execute_new_search()
            return
        thread_version = payload.get("thread_version")
        if thread_version is not None and thread_version != self.storage.thread_version(thread_id):
            if self.isVisible() and fold_search_text(self.search_input.text().strip()):
                self._execute_new_search()
            return

        was_loading_more = self._loading_more
        self._loading = False
        self._loading_more = False
        self.loading_bar.hide()
        self.error_banner.hide()

        new_messages = [dict(item) for item in payload.get("messages") or [] if isinstance(item, dict)]
        self._next_cursor = payload.get("next_cursor")
        self._has_more = bool(payload.get("has_more")) and self._next_cursor is not None

        media_dir = getattr(self.paths, "media_dir", None)
        query = self._last_query or self.search_input.text().strip()

        if not was_loading_more:
            self._results = []
            self.results_list.clear()

        existing_ids = {str(item.get("message_id") or "") for item in self._results}
        for message in new_messages:
            msg_id = str(message.get("message_id") or "")
            if not msg_id or msg_id in existing_ids:
                continue
            existing_ids.add(msg_id)
            message["_search_display"] = _build_search_display(message, query, media_dir)
            self._results.append(message)
            item = QListWidgetItem()
            item.setData(Qt.UserRole, message)
            self.results_list.addItem(item)

        count = len(self._results)
        if count == 0:
            self.status_label.setText("0 kết quả")
            self.footer.hide()
            self._update_clear_filters_visibility()
            self.stack.setCurrentIndex(2)
            return

        if not was_loading_more and self.results_list.currentRow() < 0:
            self.results_list.setCurrentRow(0)

        suffix = "+" if self._has_more else ""
        self.status_label.setText(f"{count}{suffix} kết quả")
        self.load_more_btn.setEnabled(True)
        self.load_more_btn.setText("Tải thêm kết quả")
        self.footer.setVisible(self._has_more)
        self.stack.setCurrentIndex(1)

    def _on_search_failed(self, generation: int, thread_id: str, error: str) -> None:
        if generation != self._generation or thread_id != self._thread_id:
            return
        self._loading = False
        self._loading_more = False
        self.loading_bar.hide()
        self.load_more_btn.setEnabled(True)
        self.load_more_btn.setText("Tải thêm kết quả")
        self._error = f"Không thể tìm kiếm: {error}" if error else "Không thể tìm kiếm trong hội thoại."
        self.error_label.setText(self._error)
        self.error_banner.show()
        if not self._results:
            self.status_label.setText("Tìm kiếm thất bại")

    def _activate_row(self, row: int) -> bool:
        if row < 0 or row >= self.results_list.count():
            return False
        item = self.results_list.item(row)
        data = item.data(Qt.UserRole) if item else None
        if not isinstance(data, dict):
            return False
        thread_id = str(data.get("thread_id") or self._thread_id or "")
        message_id = str(data.get("message_id") or "")
        if not thread_id or not message_id:
            return False
        self.resultActivated.emit(thread_id, message_id)
        return True

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        self._activate_row(self.results_list.row(item))

    def _move_selection(self, delta: int) -> None:
        count = self.results_list.count()
        if count <= 0:
            return
        current = self.results_list.currentRow()
        if current < 0:
            target = 0 if delta >= 0 else count - 1
        else:
            target = max(0, min(count - 1, current + delta))
        self.results_list.setCurrentRow(target)
        item = self.results_list.item(target)
        if item is not None:
            self.results_list.scrollToItem(item)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.request_close()
                return True
            if watched is self.search_input:
                if key == Qt.Key.Key_Down:
                    self._move_selection(1)
                    return True
                if key == Qt.Key.Key_Up:
                    self._move_selection(-1)
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    query = self.search_input.text().strip()
                    if self._debounce.isActive() or query != self._last_query:
                        self._debounce.stop()
                        self._execute_new_search()
                    elif self.results_list.count() > 0:
                        row = max(0, self.results_list.currentRow())
                        self._activate_row(row)
                    return True
            if watched is self.results_list and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self._activate_row(self.results_list.currentRow()):
                    return True
        return super().eventFilter(watched, event)

    def shutdown(self) -> None:
        self._debounce.stop()
        self._generation += 1
        self._search_pool.waitForDone(1500)

    def closeEvent(self, event) -> None:
        self.shutdown()
        super().closeEvent(event)
