from __future__ import annotations

import re
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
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

from .icons import AvatarWidget, render_icon
from .style import get_palette


_INVALID_MEMBER_IDS = {
    "", "0", "none", "null", "undefined", "n/a", "na", "unknown", "nil",
    "false", "true", "nan", "infinity", "+infinity", "-infinity",
}
_NUMERIC_MEMBER_ID = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[+-]?[0-9]+)?$", re.IGNORECASE)


def _member_id(member: dict[str, Any]) -> str:
    for key in ("id", "user_id"):
        value = member.get(key)
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            continue
        if isinstance(value, int) and value <= 0:
            continue
        user_id = str(value).strip()
        if user_id.lower() in _INVALID_MEMBER_IDS:
            continue
        if _NUMERIC_MEMBER_ID.fullmatch(user_id) and not (
            user_id.isascii() and user_id.isdigit() and user_id.strip("0")
        ):
            continue
        return user_id
    return ""


def _member_label(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    label = " ".join(value.split())
    return "" if label.lower() in _INVALID_MEMBER_IDS else label


def _clean_member(member: dict[str, Any]) -> dict[str, Any] | None:
    user_id = _member_id(member)
    if not user_id:
        return None
    cleaned = dict(member)
    cleaned["id"] = user_id
    for key in ("displayName", "display_name", "zaloName", "zalo_name", "alias"):
        if key in cleaned:
            cleaned[key] = _member_label(cleaned[key])
    return cleaned


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())
            item.layout().deleteLater()


def _is_uid_only_member(member: dict[str, Any]) -> bool:
    user_id = _member_id(member)
    display_name = _member_label(member.get("displayName") or member.get("display_name"))
    zalo_name = _member_label(member.get("zaloName") or member.get("zalo_name"))
    alias = _member_label(member.get("alias"))
    if not display_name:
        return True
    return bool(user_id and display_name == user_id and not zalo_name and not alias)


class GroupMemberPanel(QWidget):
    refreshRequested = Signal()
    closed = Signal()
    mentionRequested = Signal(object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("GroupMemberPanel")
        self.setAccessibleName("Thành viên nhóm")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(300)
        self.setMaximumWidth(420)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self._theme = "light"
        self._members: list[dict[str, Any]] = []
        self._pending: list[dict[str, Any]] = []
        self._extra: dict[str, Any] = {}
        self._loading = False
        self._error = ""
        self._error_detail = ""
        self._avatar_widgets: dict[str, AvatarWidget] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        header = QFrame(self)
        header.setObjectName("MemberPanelHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(12, 8, 10, 8)
        heading = QVBoxLayout()
        heading.setSpacing(1)
        self.title_label = QLabel("Thành viên", header)
        self.title_label.setObjectName("SectionTitle")
        self.subtitle_label = QLabel("", header)
        self.subtitle_label.setObjectName("Muted")
        heading.addWidget(self.title_label)
        heading.addWidget(self.subtitle_label)
        header_layout.addLayout(heading, 1)
        refresh_button = QPushButton(self)
        refresh_button.setObjectName("MemberIconButton")
        refresh_button.setAccessibleName("Tải lại thành viên")
        refresh_button.setIcon(render_icon("refresh", get_palette("light")["text_secondary"], size=16))
        refresh_button.clicked.connect(self.refreshRequested.emit)
        header_layout.addWidget(refresh_button)
        close_button = QPushButton(self)
        close_button.setObjectName("MemberIconButton")
        close_button.setAccessibleName("Đóng danh sách thành viên")
        close_button.setIcon(render_icon("close", get_palette("light")["text_secondary"], size=16))
        close_button.clicked.connect(self.closed.emit)
        header_layout.addWidget(close_button)
        root.addWidget(header)

        search_wrap = QWidget(self)
        search_wrap.setObjectName("MemberSearchWrap")
        search_wrap.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        search_layout = QHBoxLayout(search_wrap)
        search_layout.setContentsMargins(10, 4, 10, 6)
        search_layout.setSpacing(0)
        self.search = QLineEdit(search_wrap)
        self.search.setObjectName("ComposerSearch")
        self.search.setPlaceholderText("Tìm thành viên…")
        self.search.setAccessibleName("Tìm thành viên")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._render)
        search_layout.addWidget(self.search)
        root.addWidget(search_wrap)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("MemberScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.viewport().setObjectName("MemberViewport")
        self.content_host = QWidget(self.scroll)
        self.content_host.setObjectName("MemberContentHost")
        self.content_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.content_layout = QVBoxLayout(self.content_host)
        self.content_layout.setContentsMargins(10, 6, 10, 12)
        self.content_layout.setSpacing(7)
        self.scroll.setWidget(self.content_host)
        root.addWidget(self.scroll, 1)

        footer = QFrame(self)
        footer.setObjectName("MemberFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(10, 7, 10, 7)
        self.status_label = QLabel("Chỉ đọc · cập nhật từ Zalo", footer)
        self.status_label.setObjectName("Muted")
        footer_layout.addWidget(self.status_label, 1)
        footer_refresh = QPushButton("Tải lại", footer)
        footer_refresh.setObjectName("SmallAction")
        footer_refresh.clicked.connect(self.refreshRequested.emit)
        footer_layout.addWidget(footer_refresh)
        root.addWidget(footer)
        self.hide()

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        color = get_palette(self._theme)["text_secondary"]
        for button in self.findChildren(QPushButton, "MemberIconButton"):
            name = "refresh" if button.accessibleName() == "Tải lại thành viên" else "close"
            button.setIcon(render_icon(name, color, size=16))
        self._render()

    def set_thread(self, name: str, extra: dict[str, Any] | None = None) -> None:
        self.title_label.setText(str(name or "Thành viên"))
        self._extra = dict(extra or {})
        self._render()

    def set_items(self, members: list[dict[str, Any]], pending: list[dict[str, Any]], extra: dict[str, Any]) -> None:
        self._members = [cleaned for member in members if isinstance(member, dict) and (cleaned := _clean_member(member))]
        self._pending = [cleaned for member in pending if isinstance(member, dict) and (cleaned := _clean_member(member))]
        self._extra = dict(extra or {})
        self._loading = False
        self._error = ""
        self._error_detail = ""
        self._render()

    def set_avatar_paths(self, paths: dict[str, str]) -> None:
        for user_id, widget in self._avatar_widgets.items():
            path = paths.get(user_id)
            if path:
                widget.set_avatar_path(path)

    def set_loading(self, loading: bool) -> None:
        self._loading = bool(loading)
        if self._loading:
            self._error = ""
            self._error_detail = ""
        self._render()

    def set_error(self, message: str, detail: str = "") -> None:
        self._loading = False
        self._error = str(message or "Không tải được thành viên.")
        self._error_detail = str(detail or "")
        self._render()

    def _update_summary_text(self) -> tuple[bool, int, int, int]:
        loaded = len(self._members)
        try:
            reported_total = int(self._extra.get("memberCount") or 0)
        except (TypeError, ValueError):
            reported_total = 0
        total = max(loaded, reported_total)
        uid_only_count = sum(1 for member in self._members if _is_uid_only_member(member))
        has_more = bool(self._extra.get("hasMoreMember"))
        is_partial = has_more or (total > loaded) or (uid_only_count > 0)

        if total > 0:
            base = f"{loaded}/{total} thành viên"
            if has_more or loaded < total:
                base += " (một phần)"
            elif uid_only_count > 0:
                base += f" · {uid_only_count} chỉ có UID"
        else:
            base = f"{loaded} thành viên"
        if self._pending:
            base += f" · {len(self._pending)} chờ duyệt"
        self.subtitle_label.setText(base)
        return is_partial, loaded, total, uid_only_count

    def _render(self) -> None:
        _clear_layout(self.content_layout)
        self._avatar_widgets.clear()
        is_partial, loaded, total, uid_only_count = self._update_summary_text()
        has_cached = bool(self._members or self._pending)

        if self._loading:
            progress = QProgressBar(self.content_host)
            progress.setObjectName("MemberProgress")
            progress.setRange(0, 0)
            self.content_layout.addWidget(progress)
            label = QLabel(
                "Đang cập nhật danh sách từ Zalo…" if has_cached else "Đang tải thành viên…",
                self.content_host,
            )
            label.setObjectName("Muted")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter if not has_cached else Qt.AlignmentFlag.AlignLeft)
            self.content_layout.addWidget(label)
            if not has_cached:
                self.content_layout.addStretch(1)
                return

        if self._error:
            if has_cached:
                warning_box = QFrame(self.content_host)
                warning_box.setObjectName("MemberWarningBanner")
                warning_layout = QHBoxLayout(warning_box)
                warning_layout.setContentsMargins(9, 7, 9, 7)
                warning_layout.setSpacing(8)
                warning_label = QLabel(self._error, warning_box)
                warning_label.setObjectName("WarningText")
                warning_label.setWordWrap(True)
                warning_label.setToolTip(self._error_detail)
                retry = QPushButton("Thử lại", warning_box)
                retry.setObjectName("SmallAction")
                retry.clicked.connect(self.refreshRequested.emit)
                warning_layout.addWidget(warning_label, 1)
                warning_layout.addWidget(retry, 0, Qt.AlignmentFlag.AlignVCenter)
                self.content_layout.addWidget(warning_box)
            else:
                error = QLabel(self._error, self.content_host)
                error.setObjectName("MemberError")
                error.setWordWrap(True)
                error.setToolTip(self._error_detail)
                self.content_layout.addWidget(error)
                retry = QPushButton("Thử lại", self.content_host)
                retry.setObjectName("SmallAction")
                retry.clicked.connect(self.refreshRequested.emit)
                self.content_layout.addWidget(retry, 0, Qt.AlignmentFlag.AlignLeft)
                self.content_layout.addStretch(1)
                return

        if is_partial and not self._error and has_cached:
            if total > loaded or self._extra.get("hasMoreMember"):
                partial_text = f"Đang hiển thị {loaded}/{total} thành viên đã tải được từ Zalo."
            else:
                partial_text = f"{uid_only_count} thành viên chưa có tên hồ sơ (hiển thị bằng UID)."
            partial_banner = QLabel(partial_text, self.content_host)
            partial_banner.setObjectName("MemberPartialBanner")
            partial_banner.setWordWrap(True)
            self.content_layout.addWidget(partial_banner)

        purpose = _member_label(self._extra.get("purpose"))
        if purpose:
            purpose_label = QLabel(purpose, self.content_host)
            purpose_label.setObjectName("MemberPurpose")
            purpose_label.setWordWrap(True)
            self.content_layout.addWidget(purpose_label)

        query = self.search.text().strip().casefold()
        members = [
            member
            for member in self._members
            if not query
            or query in str(member.get("displayName") or member.get("display_name") or "").casefold()
            or query in str(member.get("zaloName") or member.get("zalo_name") or "").casefold()
            or query in str(member.get("alias") or "").casefold()
            or query in str(_member_id(member)).casefold()
        ]
        if not members:
            if loaded == 0 and total > 0:
                empty_text = "Zalo chưa trả về danh sách thành viên."
            elif query:
                empty_text = "Không tìm thấy thành viên"
            else:
                empty_text = "Chưa có thành viên"
            empty = QLabel(empty_text, self.content_host)
            empty.setObjectName("Muted")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.content_layout.addWidget(empty)
        for member in members:
            self._add_member(member)
        if self._pending:
            pending_title = QLabel("Chờ duyệt", self.content_host)
            pending_title.setObjectName("MemberSection")
            self.content_layout.addWidget(pending_title)
            for member in self._pending:
                self._add_member(member, pending=True)
        self.content_layout.addStretch(1)

    def _add_member(self, member: dict[str, Any], pending: bool = False) -> None:
        user_id = _member_id(member)
        display_name = _member_label(member.get("displayName") or member.get("display_name"))
        zalo_name = _member_label(member.get("zaloName") or member.get("zalo_name"))
        uid_only = not pending and _is_uid_only_member(member)
        name = display_name if display_name and display_name != user_id else (zalo_name or user_id or "Thành viên")
        alias = _member_label(member.get("alias"))
        row = QFrame(self.content_host)
        row.setObjectName("MemberRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 7, 8, 7)
        layout.setSpacing(9)
        avatar = AvatarWidget(36, row)
        avatar.set_identity(
            name,
            user_id or name,
            avatar_path=member.get("avatarPath") or member.get("avatar_path") or None,
            is_admin=bool(member.get("isAdmin") or member.get("is_admin")),
            badge_bg=get_palette(self._theme)["bg_surface"],
        )
        if user_id:
            self._avatar_widgets[user_id] = avatar
        layout.addWidget(avatar)
        text = QVBoxLayout()
        text.setSpacing(1)
        name_label = QLabel(name, row)
        name_label.setObjectName("MemberNameMuted" if uid_only else "MemberName")
        name_label.setTextFormat(Qt.PlainText)
        if uid_only:
            name_label.setToolTip("Chưa tải được hồ sơ thành viên")
        text.addWidget(name_label)
        meta = alias or (zalo_name if name != zalo_name else "")
        if uid_only and not meta:
            meta = "Chưa tải đủ hồ sơ"
        if meta:
            meta_label = QLabel(meta, row)
            meta_label.setObjectName("Muted")
            meta_label.setTextFormat(Qt.PlainText)
            text.addWidget(meta_label)
        layout.addLayout(text, 1)
        if pending:
            badge = QLabel("Chờ duyệt", row)
            badge.setObjectName("MemberPendingBadge")
            layout.addWidget(badge)
        else:
            if uid_only:
                uid_badge = QLabel("Chỉ có UID", row)
                uid_badge.setObjectName("MemberUidBadge")
                layout.addWidget(uid_badge)
            if member.get("isAdmin") or member.get("is_admin"):
                badge = QLabel("Quản trị", row)
                badge.setObjectName("MemberAdminBadge")
                layout.addWidget(badge)
            mention = QPushButton("@", row)
            mention.setObjectName("SmallAction")
            mention.setAccessibleName(f"Nhắc đến {name}")
            mention.clicked.connect(
                lambda _checked=False, value=member, uid=user_id, fallback_name=name, alt=alias: self.mentionRequested.emit({
                    "uid": uid,
                    "name": alt or fallback_name,
                    "type": 0,
                })
            )
            layout.addWidget(mention)
        self.content_layout.addWidget(row)
