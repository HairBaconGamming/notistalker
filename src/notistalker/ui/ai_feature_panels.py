"""Compact, signal-only UI panels for the AI feature tabs.

The panels own presentation and draft widgets only. Callers provide records with
``set_memories``, ``set_alerts``, ``set_results`` or ``set_stickers`` and handle
every emitted action before supplying updated records back to the panel.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QBoxLayout,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .icons import ToggleSwitch, render_icon, render_icon_pixmap
from .style import get_palette


# ============================================================================
# Design System Tokens & Theme Engine (Light / Dark)
# ============================================================================

_FALLBACK_PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#F4F6FA",
        "surface": "#FFFFFF",
        "surface_alt": "#F8FAFC",
        "surface_hover": "#F1F5F9",
        "surface_pressed": "#E2E8F0",
        "border": "#E2E8F0",
        "border_strong": "#CBD5E1",
        "text_primary": "#0F172A",
        "text_secondary": "#475569",
        "text_muted": "#64748B",
        "accent": "#2563EB",
        "accent_hover": "#1D4ED8",
        "accent_pressed": "#1E40AF",
        "accent_soft": "#EFF6FF",
        "accent_border": "#BFDBFE",
        "accent_text": "#1D4ED8",
        "success_bg": "#ECFDF5",
        "success_border": "#A7F3D0",
        "success_text": "#047857",
        "warning_bg": "#FFFBEB",
        "warning_border": "#FDE68A",
        "warning_text": "#B45309",
        "danger_bg": "#FEF2F2",
        "danger_border": "#FECACA",
        "danger_text": "#B91C1C",
        "input_bg": "#FFFFFF",
        "nav_track": "#EEF2F7",
        "scrollbar": "#CBD5E1",
        "scrollbar_hover": "#94A3B8",
    },
    "dark": {
        "bg": "#0B1120",
        "surface": "#111827",
        "surface_alt": "#162033",
        "surface_hover": "#1E293B",
        "surface_pressed": "#273549",
        "border": "#1F2937",
        "border_strong": "#334155",
        "text_primary": "#F1F5F9",
        "text_secondary": "#CBD5E1",
        "text_muted": "#94A3B8",
        "accent": "#3B82F6",
        "accent_hover": "#60A5FA",
        "accent_pressed": "#2563EB",
        "accent_soft": "#172554",
        "accent_border": "#1E40AF",
        "accent_text": "#93C5FD",
        "success_bg": "#064E3B",
        "success_border": "#065F46",
        "success_text": "#6EE7B7",
        "warning_bg": "#451A03",
        "warning_border": "#78350F",
        "warning_text": "#FCD34D",
        "danger_bg": "#450A0A",
        "danger_border": "#7F1D1D",
        "danger_text": "#FCA5A5",
        "input_bg": "#0F172A",
        "nav_track": "#0F172A",
        "scrollbar": "#334155",
        "scrollbar_hover": "#475569",
    },
}


def _tokens(theme: str) -> dict[str, str]:
    normalized = "dark" if str(theme).strip().casefold() == "dark" else "light"
    merged = dict(_FALLBACK_PALETTES[normalized])
    try:
        external = get_palette(normalized)
        if isinstance(external, dict):
            for k, v in external.items():
                if isinstance(v, str) and v.strip():
                    merged[k] = v.strip()
    except Exception:
        pass
    return merged


def _build_panel_stylesheet(theme: str) -> str:
    """Comprehensive QSS for both Light & Dark modes across all AI feature panels."""
    p = _tokens(theme)
    return f"""
    QWidget#MemoryPanel,
    QWidget#AlertPanel,
    QWidget#ArchiveSearchPanel,
    QWidget#StickerPanel,
    QDialog#PollDetailDialog {{
        background-color: {p["bg"]};
        color: {p["text_primary"]};
        font-size: 13px;
    }}

    QWidget#MemoryPage,
    QWidget#MemoryMemberSplit,
    QWidget#MemoryToolHost {{
        background: transparent;
    }}

    QScrollArea#FeaturePanelScroll,
    QScrollArea#MemoryProfileScroll,
    QScrollArea#MemoryToolScroll {{
        background: transparent;
        border: none;
    }}

    QScrollArea#FeaturePanelScroll > QWidget > QWidget,
    QScrollArea#MemoryToolScroll > QWidget > QWidget {{
        background: transparent;
    }}

    QWidget#MemberProfileHost {{
        background-color: {p["surface"]};
        border: 1px solid {p["border"]};
        border-radius: 12px;
    }}

    /* Cards & Containers */
    QFrame#Card {{
        background-color: {p["surface"]};
        border: 1px solid {p["border"]};
        border-radius: 12px;
    }}

    QFrame#SubCard {{
        background-color: {p["surface_alt"]};
        border: 1px solid {p["border"]};
        border-radius: 10px;
    }}
    QFrame#SubCard[unread="true"] {{
        background-color: {p["accent_soft"]};
        border: 1px solid {p["accent_border"]};
        border-left: 3px solid {p["accent"]};
    }}

    QFrame#MemoryCard {{
        background-color: {p["surface"]};
        border: 1px solid {p["border"]};
        border-radius: 10px;
    }}
    QFrame#MemoryCard[pinned="true"] {{
        border-left: 3px solid {p["accent"]};
    }}
    QFrame#MemoryCard[pending="true"] {{
        border-left: 3px solid {p["warning_text"]};
    }}
    QFrame#MemoryCard[draft="true"] {{
        background-color: {p["surface_alt"]};
        border: 1px dashed {p["accent"]};
    }}

    QFrame#StickerItemCard {{
        background-color: {p["surface"]};
        border: 1px solid {p["border"]};
        border-radius: 11px;
    }}
    QFrame#StickerItemCard[aiActive="true"] {{
        border-color: {p["accent_border"]};
    }}

    QFrame#StickerThumbBox {{
        background-color: {p["surface_alt"]};
        border: 1px solid {p["border"]};
        border-radius: 10px;
    }}

    QFrame#ArchiveAnswerBox {{
        background-color: {p["accent_soft"]};
        border: 1px solid {p["accent_border"]};
        border-left: 3px solid {p["accent"]};
        border-radius: 10px;
    }}

    QFrame#EmptyStateBox {{
        background-color: {p["surface_alt"]};
        border: 1px dashed {p["border_strong"]};
        border-radius: 12px;
    }}

    QFrame#ErrorCallout {{
        background-color: {p["danger_bg"]};
        border: 1px solid {p["danger_border"]};
        border-radius: 8px;
    }}

    /* Stat Tiles */
    QFrame#MemoryStatTile {{
        background-color: {p["surface_alt"]};
        border: 1px solid {p["border"]};
        border-radius: 10px;
    }}
    QFrame#MemoryStatTile[tone="accent"] {{
        border-top: 2px solid {p["accent"]};
    }}
    QFrame#MemoryStatTile[tone="warning"] {{
        border-top: 2px solid {p["warning_text"]};
    }}
    QFrame#MemoryStatTile[tone="success"] {{
        border-top: 2px solid {p["success_text"]};
    }}

    QLabel#MemoryStatValue {{
        color: {p["text_primary"]};
        font-size: 18px;
        font-weight: 700;
    }}
    QLabel#MemoryStatLabel {{
        color: {p["text_muted"]};
        font-size: 11px;
        font-weight: 500;
    }}

    /* Icon Tiles */
    QLabel#AiCardIcon {{
        background-color: {p["surface_alt"]};
        border: 1px solid {p["border"]};
        border-radius: 8px;
    }}
    QLabel#AiCardIconAccent {{
        background-color: {p["accent_soft"]};
        border: 1px solid {p["accent_border"]};
        border-radius: 8px;
    }}
    QLabel#MemberAvatarBadge {{
        background-color: {p["accent_soft"]};
        border: 1px solid {p["accent_border"]};
        border-radius: 18px;
        color: {p["accent_text"]};
        font-size: 14px;
        font-weight: 700;
    }}

    /* Typography */
    QLabel {{
        color: {p["text_primary"]};
        background: transparent;
    }}
    QLabel#SectionTitle {{
        color: {p["text_primary"]};
        font-size: 14px;
        font-weight: 700;
    }}
    QLabel#MetricSmall {{
        color: {p["text_primary"]};
        font-size: 12.5px;
        font-weight: 600;
    }}
    QLabel#Muted {{
        color: {p["text_muted"]};
        font-size: 11.5px;
    }}
    QLabel#ErrorText {{
        color: {p["danger_text"]};
        font-size: 11.5px;
        font-weight: 500;
    }}
    QLabel#ArchiveAnswer {{
        color: {p["text_primary"]};
        font-size: 13px;
        line-height: 1.45;
    }}

    /* Badges & Chips */
    QLabel#BadgeNeutral {{
        background-color: {p["surface_alt"]};
        color: {p["text_secondary"]};
        border: 1px solid {p["border"]};
        border-radius: 9px;
        padding: 2px 8px;
        font-size: 11px;
        font-weight: 600;
    }}
    QLabel#BadgeAccent,
    QLabel#SummaryChipAccent {{
        background-color: {p["accent_soft"]};
        color: {p["accent_text"]};
        border: 1px solid {p["accent_border"]};
        border-radius: 9px;
        padding: 2px 9px;
        font-size: 11px;
        font-weight: 600;
    }}
    QLabel#BadgeWarning {{
        background-color: {p["warning_bg"]};
        color: {p["warning_text"]};
        border: 1px solid {p["warning_border"]};
        border-radius: 9px;
        padding: 2px 8px;
        font-size: 11px;
        font-weight: 600;
    }}
    QLabel#BadgeSuccess,
    QLabel#SecurityChip {{
        background-color: {p["success_bg"]};
        color: {p["success_text"]};
        border: 1px solid {p["success_border"]};
        border-radius: 9px;
        padding: 2px 8px;
        font-size: 11px;
        font-weight: 600;
    }}

    /* Toggle Rows */
    QFrame#SettingToggleRow {{
        background-color: {p["surface_alt"]};
        border: 1px solid {p["border"]};
        border-radius: 9px;
    }}
    QFrame#SettingToggleRow:hover {{
        background-color: {p["surface_hover"]};
        border-color: {p["border_strong"]};
    }}

    /* Segmented Section Nav */
    QFrame#MemoryNavTrack {{
        background-color: {p["nav_track"]};
        border: 1px solid {p["border"]};
        border-radius: 10px;
    }}
    QPushButton#MemorySectionTab {{
        background: transparent;
        color: {p["text_secondary"]};
        border: 1px solid transparent;
        border-radius: 7px;
        padding: 5px 12px;
        font-size: 12px;
        font-weight: 600;
    }}
    QPushButton#MemorySectionTab:hover {{
        color: {p["text_primary"]};
        background-color: {p["surface_hover"]};
    }}
    QPushButton#MemorySectionTab:checked {{
        background-color: {p["surface"]};
        color: {p["accent_text"]};
        border: 1px solid {p["border"]};
    }}

    /* Buttons */
    QPushButton#Primary {{
        background-color: {p["accent"]};
        color: #FFFFFF;
        border: 1px solid {p["accent"]};
        border-radius: 8px;
        padding: 5px 12px;
        font-size: 12px;
        font-weight: 600;
    }}
    QPushButton#Primary:hover {{
        background-color: {p["accent_hover"]};
        border-color: {p["accent_hover"]};
    }}
    QPushButton#Primary:pressed {{
        background-color: {p["accent_pressed"]};
    }}
    QPushButton#Primary:disabled {{
        background-color: {p["surface_alt"]};
        color: {p["text_muted"]};
        border-color: {p["border"]};
    }}

    QPushButton#SmallAction {{
        background-color: {p["surface_alt"]};
        color: {p["text_primary"]};
        border: 1px solid {p["border"]};
        border-radius: 7px;
        padding: 4px 10px;
        font-size: 11.5px;
        font-weight: 600;
    }}
    QPushButton#SmallAction:hover {{
        background-color: {p["surface_hover"]};
        border-color: {p["border_strong"]};
    }}
    QPushButton#SmallAction:pressed {{
        background-color: {p["surface_pressed"]};
    }}
    QPushButton#SmallAction:disabled {{
        color: {p["text_muted"]};
    }}

    QPushButton#DangerAction {{
        background-color: {p["danger_bg"]};
        color: {p["danger_text"]};
        border: 1px solid {p["danger_border"]};
        border-radius: 7px;
        padding: 4px 10px;
        font-size: 11.5px;
        font-weight: 600;
    }}
    QPushButton#DangerAction:hover {{
        border-color: {p["danger_text"]};
    }}

    QPushButton#FilterPill {{
        background-color: {p["surface_alt"]};
        color: {p["text_secondary"]};
        border: 1px solid {p["border"]};
        border-radius: 12px;
        padding: 3px 10px;
        font-size: 11.5px;
        font-weight: 600;
    }}
    QPushButton#FilterPill:hover {{
        background-color: {p["surface_hover"]};
        color: {p["text_primary"]};
    }}
    QPushButton#FilterPill:checked {{
        background-color: {p["accent_soft"]};
        color: {p["accent_text"]};
        border-color: {p["accent_border"]};
    }}

    /* Inputs & Editors */
    QLineEdit,
    QPlainTextEdit#MemoryEditor,
    QSpinBox {{
        background-color: {p["input_bg"]};
        color: {p["text_primary"]};
        border: 1px solid {p["border_strong"]};
        border-radius: 8px;
        padding: 5px 9px;
        font-size: 12.5px;
        selection-background-color: {p["accent"]};
        selection-color: #FFFFFF;
    }}
    QLineEdit:focus,
    QPlainTextEdit#MemoryEditor:focus,
    QSpinBox:focus {{
        border: 1px solid {p["accent"]};
    }}

    /* Member Rail & List */
    QFrame#MemoryMemberRail {{
        background-color: {p["surface"]};
        border: 1px solid {p["border"]};
        border-radius: 12px;
    }}
    QListWidget#MemberProfileList {{
        background: transparent;
        border: none;
        outline: none;
    }}
    QListWidget#MemberProfileList::item {{
        background-color: {p["surface_alt"]};
        color: {p["text_primary"]};
        border: 1px solid {p["border"]};
        border-radius: 8px;
        padding: 7px 9px;
        margin-bottom: 5px;
    }}
    QListWidget#MemberProfileList::item:hover {{
        background-color: {p["surface_hover"]};
    }}
    QListWidget#MemberProfileList::item:selected {{
        background-color: {p["accent_soft"]};
        color: {p["accent_text"]};
        border: 1px solid {p["accent_border"]};
    }}

    /* Progress Bar */
    QProgressBar#ArchiveIndexProgress {{
        background-color: {p["surface_alt"]};
        border: 1px solid {p["border"]};
        border-radius: 4px;
        text-align: center;
    }}
    QProgressBar#ArchiveIndexProgress::chunk {{
        background-color: {p["accent"]};
        border-radius: 3px;
    }}

    /* Footer */
    QFrame#MemoryFooter {{
        background-color: {p["surface"]};
        border: 1px solid {p["border"]};
        border-radius: 10px;
        padding: 2px 8px;
    }}

    /* Modern Scrollbars */
    QScrollBar:vertical {{
        background: transparent;
        width: 7px;
        margin: 2px 0;
    }}
    QScrollBar::handle:vertical {{
        background: {p["scrollbar"]};
        min-height: 24px;
        border-radius: 3px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {p["scrollbar_hover"]};
    }}
    QScrollBar::add-line:vertical,
    QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical,
    QScrollBar::sub-page:vertical {{
        background: transparent;
        height: 0px;
    }}
    """


def _safe_icon(name: str, color: str, size: int = 14) -> QIcon:
    try:
        return render_icon(name, color, size=size)
    except Exception:
        return QIcon()


def _safe_pixmap(name: str, color: str, size: int = 16) -> QPixmap:
    try:
        return render_icon_pixmap(name, color, size=size)
    except Exception:
        pm = QPixmap(size, size)
        pm.fill(QColor(0, 0, 0, 0))
        return pm


def _clear_layout(layout: Any) -> None:
    if layout is None:
        return
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        else:
            child_layout = item.layout()
            if child_layout is not None:
                _clear_layout(child_layout)
                child_layout.deleteLater()


def _text(value: Any, default: str = "") -> str:
    return default if value is None else str(value)


def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "on"}
    return bool(value)


def _label(text: str, parent: QWidget, object_name: str | None = None, *, wrap: bool = False) -> QLabel:
    label = QLabel(text, parent)
    if object_name:
        label.setObjectName(object_name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    return label


def _badge(text: str, parent: QWidget, tone: str = "BadgeNeutral") -> QLabel:
    return _label(text, parent, tone)


def _action(
    text: str,
    parent: QWidget,
    action: str,
    *,
    style: str = "SmallAction",
    checkable: bool = False,
    icon_name: str = "",
) -> QPushButton:
    button = QPushButton(text, parent)
    button.setObjectName(style)
    button.setProperty("panelAction", action)
    if icon_name:
        button.setProperty("aiBtnIcon", icon_name)
        button.setIconSize(QSize(13, 13))
    button.setCheckable(checkable)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _icon_tile(icon_name: str, parent: QWidget, theme: str = "light", *, accent: bool = False) -> QLabel:
    p = _tokens(theme)
    tile = QLabel(parent)
    tile.setObjectName("AiCardIconAccent" if accent else "AiCardIcon")
    tile.setProperty("aiIconName", icon_name)
    tile.setProperty("aiIconAccent", accent)
    tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tile.setFixedSize(28, 28)
    color = p["accent_text"] if accent else p["text_secondary"]
    tile.setPixmap(_safe_pixmap(icon_name, color, size=15))
    return tile


def _card(
    title: str,
    parent: QWidget,
    trailing: QWidget | None = None,
    *,
    icon_name: str = "",
    accent_icon: bool = False,
    theme: str = "light",
) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame(parent)
    card.setObjectName("Card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(9)
    title_label = _label(title, card, "SectionTitle", wrap=True)
    header = QHBoxLayout()
    header.setContentsMargins(0, 0, 0, 0)
    header.setSpacing(9)
    if icon_name:
        header.addWidget(_icon_tile(icon_name, card, theme=theme, accent=accent_icon))
    header.addWidget(title_label, 1)
    if trailing is not None:
        header.addWidget(trailing)
    layout.addLayout(header)
    return card, layout


def _empty_state(icon_name: str, text: str, parent: QWidget, theme: str = "light") -> QFrame:
    p = _tokens(theme)
    box = QFrame(parent)
    box.setObjectName("EmptyStateBox")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(18, 22, 18, 22)
    layout.setSpacing(8)
    layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
    icon_label = QLabel(box)
    icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    icon_label.setProperty("aiEmptyIcon", icon_name)
    icon_label.setPixmap(_safe_pixmap(icon_name, p["text_muted"], size=26))
    text_label = _label(text, box, "Muted", wrap=True)
    text_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(icon_label)
    layout.addWidget(text_label)
    return box


def _scroll_area(parent: QWidget) -> tuple[QScrollArea, QWidget, QVBoxLayout]:
    scroll = QScrollArea(parent)
    scroll.setObjectName("FeaturePanelScroll")
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    scroll.setMinimumHeight(100)
    host = QWidget(scroll)
    host.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 4, 0)
    layout.setSpacing(8)
    scroll.setWidget(host)
    return scroll, host, layout


def _set_checked(checkbox: QCheckBox, checked: bool) -> None:
    checkbox.blockSignals(True)
    checkbox.setChecked(checked)
    checkbox.blockSignals(False)


class _ClickableToggleRow(QFrame):
    """Toggle row that switches when clicking anywhere on the label surface."""

    def __init__(self, switch: ToggleSwitch, parent: QWidget | None = None):
        super().__init__(parent)
        self._switch = switch
        self.setObjectName("SettingToggleRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            if self._switch.isEnabled():
                self._switch.click()
        super().mouseReleaseEvent(event)


def _toggle_row(text: str, parent: QWidget, theme: str = "light") -> QCheckBox:
    """Keep long Vietnamese labels wrapping beside a sleek animated toggle."""
    switch = ToggleSwitch("", parent)
    row = _ClickableToggleRow(switch, parent)
    switch.setParent(row)
    switch.set_theme(theme)
    switch.setAccessibleName(text)
    layout = QHBoxLayout(row)
    layout.setContentsMargins(11, 8, 11, 8)
    layout.setSpacing(10)
    layout.addWidget(_label(text, row, wrap=True), 1)
    layout.addWidget(switch)
    return switch


def _apply_panel_theme(widget: QWidget, theme: str) -> None:
    normalized = "dark" if str(theme).strip().casefold() == "dark" else "light"
    p = _tokens(normalized)
    widget.setProperty("theme", normalized)
    widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    widget.setStyleSheet(_build_panel_stylesheet(normalized))

    for switch in widget.findChildren(ToggleSwitch):
        switch.set_theme(normalized)

    for label in widget.findChildren(QLabel):
        icon_name = label.property("aiIconName")
        if icon_name:
            accent = bool(label.property("aiIconAccent"))
            color = p["accent_text"] if accent else p["text_secondary"]
            label.setPixmap(_safe_pixmap(str(icon_name), color, size=15))
        empty_icon = label.property("aiEmptyIcon")
        if empty_icon:
            label.setPixmap(_safe_pixmap(str(empty_icon), p["text_muted"], size=26))

    for button in widget.findChildren(QPushButton):
        btn_icon = button.property("aiBtnIcon")
        if btn_icon:
            if button.objectName() == "Primary":
                color = "#FFFFFF"
            elif button.objectName() == "DangerAction":
                color = p["danger_text"]
            else:
                color = p["text_secondary"]
            button.setIcon(_safe_icon(str(btn_icon), color, size=13))


def _confidence_text(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
        return f"{round(value * 100)}%"
    return _text(value, "Chưa rõ")


def _memory_key(memory: dict[str, Any], index: int) -> str:
    return _text(memory.get("memory_id") or memory.get("id")) or f"index:{index}"


def _result_key(result: dict[str, Any], index: int) -> str:
    identifier = result.get("id") or result.get("document_id")
    if identifier:
        return _text(identifier)
    locator = result.get("message_id") or result.get("media_id")
    if locator:
        page = result.get("page")
        return f"{locator}:{page}" if page not in (None, "") else _text(locator)
    return _text(result.get("citation")) or f"index:{index}"


def _section_card(
    title: str,
    subtitle: str,
    parent: QWidget,
    *,
    icon_name: str = "",
    accent_icon: bool = False,
    trailing: QWidget | None = None,
    theme: str = "light",
) -> tuple[QFrame, QVBoxLayout]:
    """Card with a persistent header and a body layout callers can rebuild."""
    card = QFrame(parent)
    card.setObjectName("Card")
    outer = QVBoxLayout(card)
    outer.setContentsMargins(16, 14, 16, 14)
    outer.setSpacing(10)

    header = QHBoxLayout()
    header.setSpacing(9)
    if icon_name:
        header.addWidget(
            _icon_tile(icon_name, card, theme=theme, accent=accent_icon),
            0,
            Qt.AlignmentFlag.AlignTop,
        )
    meta = QVBoxLayout()
    meta.setSpacing(2)
    title_label = _label(title, card, "SectionTitle", wrap=True)
    title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    meta.addWidget(title_label)
    if subtitle:
        subtitle_label = _label(subtitle, card, "Muted", wrap=True)
        subtitle_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        meta.addWidget(subtitle_label)
    header.addLayout(meta, 1)
    if trailing is not None:
        header.addWidget(trailing, 0, Qt.AlignmentFlag.AlignTop)
    outer.addLayout(header)

    body = QVBoxLayout()
    body.setContentsMargins(0, 0, 0, 0)
    body.setSpacing(8)
    outer.addLayout(body)
    outer.addStretch(1)
    return card, body


# ============================================================================
# 1. MemoryPanel — Trung tâm Ký ức, Hồ sơ Thành viên & Ngữ cảnh
# ============================================================================


class MemoryPanel(QWidget):
    """Memory workspace: overview metrics, learned memories, member profiles and
    the context tooling that feeds the assistant.
    """

    addRequested = Signal(dict)
    editRequested = Signal(dict)
    deleteRequested = Signal(dict)
    pinRequested = Signal(dict, bool)
    approveRequested = Signal(dict)
    viewSourceRequested = Signal(dict)
    forgetScopeRequested = Signal(str)
    autoLearnToggled = Signal(bool)
    memberMemoryToggled = Signal(bool)
    aiEditToggled = Signal(bool)
    memberProfileSaveRequested = Signal(dict)
    memberProfileForgetRequested = Signal(str)
    memberTraitApproveRequested = Signal(str, str)
    memberTraitDeleteRequested = Signal(str, str)
    memberSourceRequested = Signal(dict)
    weaknessPhotoDeleteRequested = Signal(str)
    contextPreviewRequested = Signal()
    contextCompressionToggled = Signal(bool)
    contextSettingsChanged = Signal(int, int)
    googleSearchToggled = Signal(bool)
    googleConfigureRequested = Signal(str, str, bool)

    _SCOPE_CHIP_LIMIT = 46
    _SCOPE_CHIP_COMPACT = 26
    _NARROW_WIDTH = 760

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("MemoryPanel")
        self.setAccessibleName("Ký ức AI")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumSize(420, 360)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._theme = "light"
        self._scope = "Mặc định toàn cục"
        self._memories: list[dict[str, Any]] = []
        self._memory_filter = "all"  # "all" | "pinned" | "pending"
        self._memory_search_query = ""
        self._adding = False
        self._editing_memory: dict[str, Any] | None = None
        self._editing_key = ""
        self._memory_editor: QPlainTextEdit | None = None
        self._memory_save_button: QPushButton | None = None
        self._member_profiles: list[dict[str, Any]] = []
        self._member_search_query = ""
        self._weakness_photos: list[dict[str, Any]] = []
        self._selected_member_id = ""
        self._member_save_btn: QPushButton | None = None
        self._member_forget_btn: QPushButton | None = None
        self._context_summary: dict[str, Any] = {}
        self._google_enabled = False
        self._google_has_key = False
        self._google_cx = ""
        self._narrow_layout: bool | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        self.overview_card = self._build_overview()

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("MemoryStack")
        self.memory_page = self._build_memory_page()
        self.member_page = self._build_member_page()
        self.context_page = self._build_context_page()
        self.stack.addWidget(self.memory_page)
        self.stack.addWidget(self.member_page)
        self.stack.addWidget(self.context_page)

        self.section_nav = self._build_section_nav()

        root.addWidget(self.overview_card)
        root.addWidget(self.section_nav)
        root.addWidget(self.stack, 1)
        root.addWidget(self._build_footer())

        self._render_memories()
        self._render_member_profiles()
        self._render_context_card()
        self._render_google_card()
        self.set_theme(self._theme)

    # ------------------------------------------------------------------
    # Layout construction
    # ------------------------------------------------------------------
    def _scope_text(self) -> str:
        text = f"Phạm vi: {self._scope}"
        limit = self._SCOPE_CHIP_COMPACT if self._narrow_layout else self._SCOPE_CHIP_LIMIT
        if len(text) > limit:
            return text[: limit - 1].rstrip() + "…"
        return text

    def _stat_tile(self, caption: str, parent: QWidget, tone: str = "accent") -> tuple[QFrame, QLabel]:
        tile = QFrame(parent)
        tile.setObjectName("MemoryStatTile")
        tile.setProperty("tone", tone)
        tile_layout = QVBoxLayout(tile)
        tile_layout.setContentsMargins(12, 6, 12, 7)
        tile_layout.setSpacing(1)
        value = _label("0", tile, "MemoryStatValue")
        caption_label = _label(caption, tile, "MemoryStatLabel", wrap=True)
        caption_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        tile_layout.addWidget(value)
        tile_layout.addWidget(caption_label)
        return tile, value

    def _build_overview(self) -> QFrame:
        card = QFrame(self)
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 11, 16, 11)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(10)

        hero_icon = _icon_tile("brain", card, theme=self._theme, accent=True)
        hero_icon.setFixedSize(34, 34)

        meta = QVBoxLayout()
        meta.setSpacing(2)
        title = _label("Trung tâm ký ức", card, "SectionTitle")
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title.setMinimumWidth(120)
        subtitle = _label(
            "Chỉ dùng ký ức có nguồn và đã duyệt, tự nén ngữ cảnh dài để không mất mạch trò chuyện.",
            card,
            "Muted",
            wrap=True,
        )
        subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.overview_subtitle = subtitle
        meta.addWidget(title)
        meta.addWidget(subtitle)

        self.scope_label = _label(self._scope_text(), card, "SummaryChipAccent")
        self.scope_label.setToolTip(f"Phạm vi ký ức: {self._scope}")
        self.scope_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

        header.addWidget(hero_icon, 0, Qt.AlignmentFlag.AlignTop)
        header.addLayout(meta, 1)
        header.addWidget(self.scope_label, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)

        stats = QHBoxLayout()
        stats.setSpacing(8)
        pinned_tile, self.pinned_stat = self._stat_tile("Đã ghim", card, tone="accent")
        pending_tile, self.pending_stat = self._stat_tile("Cần duyệt", card, tone="warning")
        member_tile, self.member_stat = self._stat_tile("Hồ sơ", card, tone="success")
        self.pinned_stat.setToolTip("Ký ức được ghim luôn có mặt trong ngữ cảnh")
        self.pending_stat.setToolTip("Ký ức AI vừa học, chờ bạn duyệt")
        self.member_stat.setToolTip("Hồ sơ thành viên đã học theo từng người")
        for tile in (pinned_tile, pending_tile, member_tile):
            stats.addWidget(tile, 1)
        layout.addLayout(stats)

        toggles = QHBoxLayout()
        toggles.setSpacing(8)
        self.auto_learn_check = _toggle_row("Tự ghi nhớ", card, theme=self._theme)
        self.auto_learn_check.setAccessibleName("Tự ghi nhớ thông tin quan trọng")
        self.auto_learn_check.setToolTip("AI tự lưu thông tin quan trọng kèm nguồn và độ tin cậy")
        self.member_memory_check = _toggle_row("Hồ sơ thành viên", card, theme=self._theme)
        self.member_memory_check.setAccessibleName("Dùng hồ sơ thành viên khi trả lời nhóm")
        self.member_memory_check.setToolTip("Dùng hồ sơ đã học khi trả lời trong nhóm chat")
        self.ai_edit_check = _toggle_row("Cho AI sửa/xóa ký ức", card, theme=self._theme)
        self.ai_edit_check.setAccessibleName("Cho AI sửa hoặc xóa ký ức khi được yêu cầu rõ ràng")
        self.ai_edit_check.setToolTip(
            "Mặc định tắt. Khi bật, AI chỉ sửa/xóa ký ức đã tìm thấy trong cùng lượt và thuộc hội thoại/người đang nói."
        )
        self.auto_learn_check.setChecked(True)
        self.auto_learn_check.toggled.connect(self.autoLearnToggled.emit)
        self.member_memory_check.toggled.connect(self.memberMemoryToggled.emit)
        self.ai_edit_check.toggled.connect(self.aiEditToggled.emit)
        toggles.addWidget(self.auto_learn_check.parentWidget(), 1)
        toggles.addWidget(self.member_memory_check.parentWidget(), 1)
        toggles.addWidget(self.ai_edit_check.parentWidget(), 1)
        layout.addLayout(toggles)
        return card

    def _build_section_nav(self) -> QFrame:
        track = QFrame(self)
        track.setObjectName("MemoryNavTrack")
        row = QHBoxLayout(track)
        row.setContentsMargins(4, 3, 4, 3)
        row.setSpacing(4)
        self.section_group = QButtonGroup(self)
        self.section_group.setExclusive(True)
        self.section_buttons: list[QPushButton] = []
        self._section_meta = (
            ("Ký ức", "brain"),
            ("Thành viên", "user"),
            ("Ngữ cảnh", "sliders"),
        )
        for index, (label, _icon) in enumerate(self._section_meta):
            button = QPushButton(label, track)
            button.setObjectName("MemorySectionTab")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setIconSize(QSize(13, 13))
            if index == 0:
                button.setChecked(True)
            self.section_group.addButton(button, index)
            self.section_buttons.append(button)
            row.addWidget(button)
        row.addStretch(1)
        self.section_group.idClicked.connect(self._on_section_clicked)
        return track

    def _build_memory_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("MemoryPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        toolbar.addWidget(_label("Danh sách ký ức", page, "MetricSmall"))
        self.memory_count = _badge("0 ký ức", page)
        toolbar.addWidget(self.memory_count)
        toolbar.addStretch(1)
        self.forget_scope_button = _action(
            "Quên phạm vi", page, "forgetScope", style="DangerAction", icon_name="trash"
        )
        self.forget_scope_button.setAccessibleName("Quên ký ức của phạm vi này")
        self.forget_scope_button.setToolTip(
            "Xóa toàn bộ ký ức thuộc phạm vi đang chọn — tin nhắn gốc vẫn được giữ nguyên"
        )
        self.forget_scope_button.clicked.connect(lambda: self.forgetScopeRequested.emit(self._scope))
        toolbar.addWidget(self.forget_scope_button)
        self.add_button = _action("Thêm ký ức", page, "addMemory", style="Primary")
        self.add_button.clicked.connect(self._start_add)
        toolbar.addWidget(self.add_button)
        layout.addLayout(toolbar)

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(6)
        self._mem_filter_group = QButtonGroup(page)
        self._mem_filter_group.setExclusive(True)
        for fid, flabel in (("all", "Tất cả"), ("pinned", "Đã ghim"), ("pending", "Chờ duyệt")):
            pill = _action(flabel, page, f"filter:{fid}", style="FilterPill", checkable=True)
            pill.setProperty("memFilterId", fid)
            if fid == "all":
                pill.setChecked(True)
            self._mem_filter_group.addButton(pill)
            filter_bar.addWidget(pill)
        self._mem_filter_group.buttonClicked.connect(self._on_memory_filter_changed)

        self.memory_filter_input = QLineEdit(page)
        self.memory_filter_input.setObjectName("MemoryFilterInput")
        self.memory_filter_input.setPlaceholderText("Lọc nhanh nội dung ký ức…")
        self.memory_filter_input.setClearButtonEnabled(True)
        self.memory_filter_input.textChanged.connect(self._on_memory_search_changed)
        filter_bar.addWidget(self.memory_filter_input, 1)
        layout.addLayout(filter_bar)

        self.memory_scroll, self.memory_host, self.memory_layout = _scroll_area(page)
        self.memory_scroll.setMinimumHeight(56)
        layout.addWidget(self.memory_scroll, 1)
        return page

    def _on_memory_filter_changed(self, button: QPushButton) -> None:
        self._memory_filter = str(button.property("memFilterId") or "all")
        self._render_memories()

    def _on_memory_search_changed(self, text: str) -> None:
        self._memory_search_query = text.strip().casefold()
        self._render_memories()

    def _build_member_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("MemoryPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.member_content = QWidget(page)
        self.member_content.setObjectName("MemoryMemberSplit")
        self.member_content_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.member_content)
        self.member_content_layout.setContentsMargins(0, 0, 0, 0)
        self.member_content_layout.setSpacing(10)

        self.member_rail = QFrame(self.member_content)
        self.member_rail.setObjectName("MemoryMemberRail")
        rail_layout = QVBoxLayout(self.member_rail)
        rail_layout.setContentsMargins(9, 9, 9, 9)
        rail_layout.setSpacing(7)

        rail_head = QHBoxLayout()
        rail_head.setSpacing(6)
        rail_head.addWidget(_label("Thành viên", self.member_rail, "MetricSmall"), 1)
        self.member_count = _badge("0 hồ sơ", self.member_rail)
        rail_head.addWidget(self.member_count)
        rail_layout.addLayout(rail_head)

        self.member_search_input = QLineEdit(self.member_rail)
        self.member_search_input.setPlaceholderText("Tìm thành viên…")
        self.member_search_input.setClearButtonEnabled(True)
        self.member_search_input.textChanged.connect(self._on_member_search_changed)
        rail_layout.addWidget(self.member_search_input)

        self.member_list = QListWidget(self.member_rail)
        self.member_list.setObjectName("MemberProfileList")
        self.member_list.setMinimumWidth(0)
        self.member_list.setMinimumHeight(64)
        self.member_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.member_list.currentItemChanged.connect(self._on_member_selected)
        rail_layout.addWidget(self.member_list, 1)

        self.profile_scroll = QScrollArea(self.member_content)
        self.profile_scroll.setObjectName("MemoryProfileScroll")
        self.profile_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.profile_scroll.setWidgetResizable(True)
        self.profile_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.profile_scroll.setMinimumHeight(72)
        self.profile_host = QWidget(self.profile_scroll)
        self.profile_host.setObjectName("MemberProfileHost")
        self.profile_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.profile_layout = QVBoxLayout(self.profile_host)
        self.profile_layout.setContentsMargins(16, 14, 16, 14)
        self.profile_layout.setSpacing(9)
        self.profile_scroll.setWidget(self.profile_host)

        self.member_content_layout.addWidget(self.member_rail)
        self.member_content_layout.addWidget(self.profile_scroll, 1)
        layout.addWidget(self.member_content, 1)
        return page

    def _on_member_search_changed(self, text: str) -> None:
        self._member_search_query = text.strip().casefold()
        self._render_member_profiles()

    def _build_context_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("MemoryPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.tool_scroll = QScrollArea(page)
        self.tool_scroll.setObjectName("MemoryToolScroll")
        self.tool_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.tool_scroll.setWidgetResizable(True)
        self.tool_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tool_scroll.setMinimumHeight(96)
        self.tool_host = QWidget(self.tool_scroll)
        self.tool_host.setObjectName("MemoryToolHost")
        self.tool_host.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        tool_layout = QVBoxLayout(self.tool_host)
        tool_layout.setContentsMargins(0, 0, 4, 0)
        tool_layout.setSpacing(0)

        self.feature_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.feature_row.setContentsMargins(0, 0, 0, 0)
        self.feature_row.setSpacing(10)

        self.context_preview_button = _action("Xem trước bản nén", page, "previewContext")
        self.context_preview_button.clicked.connect(self.contextPreviewRequested.emit)
        self.context_card, self.context_body_layout = _section_card(
            "Nén ngữ cảnh tự động",
            "Tóm tắt theo khối, giữ nguyên tin gần nhất.",
            page,
            icon_name="layers",
            accent_icon=True,
            trailing=self.context_preview_button,
            theme=self._theme,
        )

        self.google_configure_button = _action("Cấu hình", page, "configureGoogle", icon_name="sliders")
        self.google_configure_button.setToolTip("Nhập API key và Search Engine ID (CX)")
        self.google_configure_button.clicked.connect(self.show_google_config)
        self.google_card, self.google_body_layout = _section_card(
            "Tìm kiếm Google",
            "Chỉ gửi truy vấn, không gửi hội thoại hay tệp.",
            page,
            icon_name="search",
            trailing=self.google_configure_button,
            theme=self._theme,
        )

        self.feature_row.addWidget(self.context_card, 1)
        self.feature_row.addWidget(self.google_card, 1)
        tool_layout.addLayout(self.feature_row)
        tool_layout.addStretch(1)
        self.tool_scroll.setWidget(self.tool_host)
        layout.addWidget(self.tool_scroll, 1)
        return page

    def _build_footer(self) -> QFrame:
        footer = QFrame(self)
        footer.setObjectName("MemoryFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(6, 5, 6, 5)
        row.setSpacing(7)
        p = _tokens(self._theme)
        icon = QLabel(footer)
        icon.setProperty("aiIconName", "shield")
        icon.setPixmap(_safe_pixmap("shield", p["text_secondary"], size=15))
        text = _label("Mỗi ký ức đều có nguồn — quên ký ức không xóa tin nhắn gốc.", footer, "Muted", wrap=True)
        text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        local = _label("Lưu cục bộ", footer, "SecurityChip")
        row.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(text, 1)
        row.addWidget(local, 0, Qt.AlignmentFlag.AlignVCenter)
        return footer

    # ------------------------------------------------------------------
    # Responsive behaviour & theme
    # ------------------------------------------------------------------
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        narrow = self.width() < self._NARROW_WIDTH
        if narrow == self._narrow_layout:
            return
        self._narrow_layout = narrow
        self._apply_responsive_layout(narrow)

    def _apply_responsive_layout(self, narrow: bool) -> None:
        self.feature_row.setDirection(
            QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
        )
        self.overview_subtitle.setVisible(not narrow)
        self.scope_label.setText(self._scope_text())
        if narrow:
            self.member_rail.setMinimumWidth(164)
            self.member_rail.setMaximumWidth(186)
        else:
            self.member_rail.setMinimumWidth(210)
            self.member_rail.setMaximumWidth(270)
        # Update button labels in-place without destroying unsaved text in profile_summary_editor
        if self._member_save_btn is not None:
            self._member_save_btn.setText("Lưu" if narrow else "Lưu hồ sơ")
        if self._member_forget_btn is not None:
            self._member_forget_btn.setText("Quên" if narrow else "Quên hồ sơ")

    def _refresh_section_icons(self) -> None:
        p = _tokens(self._theme)
        for button, (_label_text, icon_name) in zip(self.section_buttons, self._section_meta):
            color = p["accent_text"] if button.isChecked() else p["text_secondary"]
            button.setIcon(_safe_icon(icon_name, color, size=13))

    def _on_section_clicked(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self._refresh_section_icons()

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if str(theme).strip().casefold() == "dark" else "light"
        _apply_panel_theme(self, self._theme)
        self._refresh_section_icons()

    # ------------------------------------------------------------------
    # Overview metrics
    # ------------------------------------------------------------------
    @staticmethod
    def _is_approved(memory: dict[str, Any]) -> bool:
        status = _text(memory.get("status")).strip().casefold()
        return (
            _flag(memory.get("approved"))
            or status in {"active", "approved"}
            or (not status and "approved" not in memory)
        )

    @staticmethod
    def _is_pinned(memory: dict[str, Any]) -> bool:
        return _flag(memory.get("is_pinned") or memory.get("pinned"))

    def _update_overview(self) -> None:
        pinned = sum(1 for memory in self._memories if self._is_pinned(memory))
        pending = sum(1 for memory in self._memories if not self._is_approved(memory))
        self.pinned_stat.setText(str(pinned))
        self.pending_stat.setText(str(pending))
        self.member_stat.setText(str(len(self._member_profiles)))
        self.memory_count.setText(f"{len(self._memories)} ký ức")

    def _sorted_memories(self) -> list[dict[str, Any]]:
        """Pinned memories first, keeping the caller's order for the rest."""
        return sorted(self._memories, key=lambda memory: 0 if self._is_pinned(memory) else 1)

    # ------------------------------------------------------------------
    # Member profiles
    # ------------------------------------------------------------------
    def _on_member_selected(self, current, _previous) -> None:
        if current is None:
            self._selected_member_id = ""
        else:
            self._selected_member_id = str(current.data(Qt.ItemDataRole.UserRole) or "")
        self._render_member_detail()

    def set_member_profiles(self, profiles: list[dict[str, Any]]) -> None:
        self._member_profiles = [dict(item) for item in profiles if isinstance(item, dict)]
        self._render_member_profiles()

    def set_weakness_photos(self, photos: list[dict[str, Any]]) -> None:
        self._weakness_photos = [dict(item) for item in photos if isinstance(item, dict)]
        self._render_member_detail()

    def _render_member_profiles(self) -> None:
        self.member_list.blockSignals(True)
        self.member_list.clear()
        selected_row = -1
        row_idx = 0
        for profile in self._member_profiles:
            user_id = str(profile.get("user_id") or "")
            if not user_id:
                continue
            name = str(profile.get("display_name") or user_id)
            if self._member_search_query and (
                self._member_search_query not in name.casefold()
                and self._member_search_query not in user_id.casefold()
            ):
                continue
            confidence = _confidence_text(profile.get("confidence"))
            traits_count = len([t for t in profile.get("traits", []) if isinstance(t, dict)])
            meta_line = f"{confidence} · {traits_count} đặc điểm" if traits_count else f"{confidence} · toàn tài khoản"
            item = QListWidgetItem(f"{name}\n{meta_line}", self.member_list)
            item.setData(Qt.ItemDataRole.UserRole, user_id)
            item.setToolTip(name)
            if user_id == self._selected_member_id:
                selected_row = row_idx
            row_idx += 1
        if selected_row < 0 and self.member_list.count() > 0:
            selected_row = 0
        if selected_row >= 0:
            self.member_list.setCurrentRow(selected_row)
            self._selected_member_id = str(
                self.member_list.item(selected_row).data(Qt.ItemDataRole.UserRole) or ""
            )
        else:
            self._selected_member_id = ""
        self.member_list.blockSignals(False)
        self.member_count.setText(f"{len(self._member_profiles)} hồ sơ")
        self._render_member_detail()
        self._update_overview()

    def _selected_member_profile(self) -> dict[str, Any] | None:
        return next(
            (
                item
                for item in self._member_profiles
                if str(item.get("user_id") or "") == self._selected_member_id
            ),
            None,
        )

    def _render_member_detail(self) -> None:
        _clear_layout(self.profile_layout)
        self.profile_summary_editor = None
        self._member_save_btn = None
        self._member_forget_btn = None
        profile = self._selected_member_profile()
        if profile is None:
            self.profile_layout.addWidget(
                _empty_state(
                    "user",
                    "Chưa có hồ sơ thành viên. AI sẽ tạo bản nháp khi học được đặc điểm có nguồn.",
                    self.profile_host,
                    theme=self._theme,
                )
            )
            self.profile_layout.addStretch(1)
            return
        user_id = str(profile.get("user_id") or "")
        name = str(profile.get("display_name") or user_id)
        initial = (name.strip()[:1] or "?").upper()

        header = QHBoxLayout()
        header.setSpacing(10)

        avatar = _label(initial, self.profile_host, "MemberAvatarBadge")
        avatar.setFixedSize(36, 36)
        avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)

        heading = QVBoxLayout()
        heading.setSpacing(2)
        name_label = _label(name, self.profile_host, "SectionTitle", wrap=True)
        name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        heading.addWidget(name_label)
        scope_hint = _label("Hồ sơ theo người · dùng trong mọi hội thoại", self.profile_host, "Muted", wrap=True)
        scope_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        heading.addWidget(scope_hint)
        header.addLayout(heading, 1)
        header.addWidget(
            _badge(_confidence_text(profile.get("confidence")), self.profile_host, "BadgeAccent"),
            0,
            Qt.AlignmentFlag.AlignTop,
        )
        self.profile_layout.addLayout(header)

        self.profile_layout.addWidget(
            _label("AI nên đối xử với thành viên này như thế nào?", self.profile_host, "MetricSmall", wrap=True)
        )
        self.profile_summary_editor = QPlainTextEdit(self.profile_host)
        self.profile_summary_editor.setObjectName("MemoryEditor")
        self.profile_summary_editor.setPlaceholderText("Mô tả cách AI nên giao tiếp với thành viên…")
        self.profile_summary_editor.setMinimumHeight(72)
        self.profile_summary_editor.setMaximumHeight(116)
        self.profile_summary_editor.setTabChangesFocus(True)
        self.profile_summary_editor.setPlainText(str(profile.get("summary") or ""))
        self.profile_layout.addWidget(self.profile_summary_editor)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        compact = bool(self._narrow_layout)
        save = _action(
            "Lưu" if compact else "Lưu hồ sơ", self.profile_host, "saveMemberProfile", style="Primary"
        )
        save.setAccessibleName("Lưu hồ sơ thành viên")
        save.clicked.connect(self._save_member_profile)
        self._member_save_btn = save

        pin = _action("Ghim", self.profile_host, "pinMemberProfile", style="FilterPill", checkable=True)
        pin.setChecked(_flag(profile.get("is_pinned")))
        pin.clicked.connect(
            lambda checked, item=profile: self.memberProfileSaveRequested.emit(
                {
                    "user_id": str(item.get("user_id") or ""),
                    "display_name": str(item.get("display_name") or ""),
                    "summary": self.profile_summary_editor.toPlainText(),
                    "traits": item.get("traits") or [],
                    "is_pinned": bool(checked),
                    "summary_source": item.get("summary_source") or "auto",
                }
            )
        )
        forget = _action(
            "Quên" if compact else "Quên hồ sơ",
            self.profile_host,
            "forgetMemberProfile",
            style="DangerAction",
        )
        forget.setAccessibleName("Quên hồ sơ thành viên")
        forget.clicked.connect(lambda: self.memberProfileForgetRequested.emit(user_id))
        self._member_forget_btn = forget

        actions.addWidget(save)
        actions.addWidget(pin)
        actions.addWidget(forget)
        actions.addStretch(1)
        self.profile_layout.addLayout(actions)

        traits = [item for item in profile.get("traits", []) if isinstance(item, dict)]
        self.profile_layout.addWidget(
            _label(f"Đặc điểm đã học · {len(traits)} mục", self.profile_host, "MetricSmall", wrap=True)
        )
        if not traits:
            self.profile_layout.addWidget(_label("Chưa có đặc điểm nào.", self.profile_host, "Muted"))
        for trait in traits:
            row = QFrame(self.profile_host)
            row.setObjectName("SubCard")
            row_layout = QVBoxLayout(row)
            row_layout.setContentsMargins(11, 9, 11, 9)
            row_layout.setSpacing(5)
            title_row = QHBoxLayout()
            title_row.setSpacing(6)
            title_row.addWidget(
                _label(str(trait.get("label") or trait.get("content") or "Đặc điểm"), row, "MetricSmall", wrap=True),
                1,
            )
            status = str(trait.get("status") or "pending")
            title_row.addWidget(
                _badge(
                    "Đã ghi nhớ" if status == "active" else "Chờ duyệt",
                    row,
                    "BadgeSuccess" if status == "active" else "BadgeWarning",
                )
            )
            row_layout.addLayout(title_row)
            content = _label(str(trait.get("content") or ""), row, wrap=True)
            content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row_layout.addWidget(content)
            sources = trait.get("sources") if isinstance(trait.get("sources"), list) else []
            meta = QHBoxLayout()
            meta.setSpacing(6)
            meta.addWidget(
                _label(
                    f"{len(sources)} nguồn · {_confidence_text(trait.get('confidence'))}", row, "Muted", wrap=True
                ),
                1,
            )
            if status == "pending" and not self.auto_learn_check.isChecked():
                approve = _action("Duyệt", row, "approveMemberTrait")
                approve.clicked.connect(
                    lambda _checked=False, uid=user_id, key=str(trait.get("key") or ""): self.memberTraitApproveRequested.emit(
                        uid, key
                    )
                )
                meta.addWidget(approve)
            if sources and isinstance(sources[0], dict):
                source = _action("Xem nguồn", row, "viewMemberSource")
                source.clicked.connect(
                    lambda _checked=False, value=sources[0]: self.memberSourceRequested.emit(dict(value))
                )
                meta.addWidget(source)
            row_layout.addLayout(meta)
            trait_actions = QHBoxLayout()
            trait_actions.setSpacing(6)
            edit = _action("Sửa", row, "editMemberTrait", style="FilterPill")
            edit.setAccessibleName(f"Sửa đặc điểm {trait.get('label') or trait.get('content') or ''}")
            edit.clicked.connect(
                lambda _checked=False, uid=user_id, key=str(trait.get("key") or ""): self._edit_member_trait(uid, key)
            )
            remove = _action("Xóa", row, "deleteMemberTrait", style="FilterPill")
            remove.setAccessibleName(f"Xóa đặc điểm {trait.get('label') or trait.get('content') or ''}")
            remove.clicked.connect(
                lambda _checked=False, uid=user_id, key=str(trait.get("key") or ""): self.memberTraitDeleteRequested.emit(
                    uid, key
                )
            )
            trait_actions.addWidget(edit)
            trait_actions.addWidget(remove)
            trait_actions.addStretch(1)
            row_layout.addLayout(trait_actions)
            self.profile_layout.addWidget(row)

        member_photos = [
            wp
            for wp in self._weakness_photos
            if str(wp.get("target_user_id") or "") == user_id
        ]
        if member_photos:
            self.profile_layout.addWidget(
                _label(f"Ảnh dìm đã thu thập ({len(member_photos)})", self.profile_host, "MetricSmall", wrap=True)
            )
            for wp in member_photos:
                pid = str(wp.get("photo_id") or "")
                wp_row = QFrame(self.profile_host)
                wp_row.setObjectName("SubCard")
                wp_layout = QVBoxLayout(wp_row)
                wp_layout.setContentsMargins(10, 8, 10, 8)
                wp_layout.setSpacing(4)
                note = _text(wp.get("weakness_note") or wp.get("description"), "Ảnh dìm")
                wp_layout.addWidget(_label(note, wp_row, wrap=True))
                wp_meta = QHBoxLayout()
                wp_meta.setSpacing(6)
                used = int(wp.get("used_count") or 0)
                wp_meta.addWidget(
                    _label(f"Đã tung {used} lần · {pid[:8]}", wp_row, "Muted", wrap=True),
                    1,
                )
                del_btn = _action("Xóa ảnh dìm", wp_row, "deleteWeaknessPhoto", style="FilterPill")
                del_btn.clicked.connect(
                    lambda _checked=False, photo_id=pid: self.weaknessPhotoDeleteRequested.emit(photo_id)
                )
                wp_meta.addWidget(del_btn)
                wp_layout.addLayout(wp_meta)
                self.profile_layout.addWidget(wp_row)
        self.profile_layout.addStretch(1)

    def _edit_member_trait(self, user_id: str, trait_key: str) -> None:
        profile = self._selected_member_profile()
        editor = getattr(self, "profile_summary_editor", None)
        if profile is None or editor is None or str(profile.get("user_id") or "") != user_id:
            return
        trait = next(
            (
                item
                for item in profile.get("traits", [])
                if isinstance(item, dict) and str(item.get("key") or "") == trait_key
            ),
            None,
        )
        if trait is None:
            return
        dialog = QInputDialog(self)
        dialog.setWindowTitle("Sửa đặc điểm tính cách")
        dialog.setLabelText("Nội dung đặc điểm:")
        dialog.setTextEchoMode(QLineEdit.EchoMode.Normal)
        dialog.setTextValue(str(trait.get("content") or ""))
        dialog.setStyleSheet(_build_panel_stylesheet(self._theme))
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        cleaned = dialog.textValue().strip()
        if not accepted or not cleaned:
            return
        traits = [dict(item) for item in profile.get("traits", []) if isinstance(item, dict)]
        for item in traits:
            if str(item.get("key") or "") == trait_key:
                item["content"] = cleaned[:320]
                break
        summary = editor.toPlainText()
        self.memberProfileSaveRequested.emit(
            {
                "user_id": user_id,
                "display_name": str(profile.get("display_name") or ""),
                "summary": summary,
                "traits": traits,
                "is_pinned": bool(profile.get("is_pinned")),
                "summary_source": "user"
                if summary != str(profile.get("summary") or "")
                else profile.get("summary_source") or "auto",
            }
        )

    def _save_member_profile(self) -> None:
        profile = self._selected_member_profile()
        editor = getattr(self, "profile_summary_editor", None)
        if profile is None or editor is None:
            return
        summary = editor.toPlainText()
        summary_source = profile.get("summary_source") or "auto"
        if summary != str(profile.get("summary") or ""):
            summary_source = "user"
        self.memberProfileSaveRequested.emit(
            {
                "user_id": str(profile.get("user_id") or ""),
                "display_name": str(profile.get("display_name") or ""),
                "summary": summary,
                "traits": profile.get("traits") or [],
                "is_pinned": bool(profile.get("is_pinned")),
                "summary_source": summary_source,
            }
        )

    # ------------------------------------------------------------------
    # Context compression & Google search
    # ------------------------------------------------------------------
    def set_context_summary(self, summary: dict[str, Any]) -> None:
        self._context_summary = dict(summary) if isinstance(summary, dict) else {}
        count = int(self._context_summary.get("source_count") or 0)
        self.context_status_label.setText(
            f"Đã tóm tắt {count} tin nhắn" if count else "Chưa có bản tóm tắt context"
        )

    def _render_context_card(self) -> None:
        _clear_layout(self.context_body_layout)
        body = self.context_body_layout
        self.context_toggle = _toggle_row("Tự động nén context", self.context_card, theme=self._theme)
        self.context_toggle.toggled.connect(self.contextCompressionToggled.emit)
        body.addWidget(self.context_toggle.parentWidget())

        limits = QFrame(self.context_card)
        limits.setObjectName("SubCard")
        grid = QGridLayout(limits)
        grid.setContentsMargins(12, 9, 12, 9)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        grid.addWidget(_label("Tóm tắt sau", limits, "Muted"), 0, 0)
        grid.addWidget(_label("Giữ nguyên", limits, "Muted"), 0, 1)
        self.context_threshold = QSpinBox(limits)
        self.context_threshold.setRange(20, 500)
        self.context_threshold.setSuffix(" tin")
        self.context_threshold.setMinimumWidth(88)
        self.context_threshold.valueChanged.connect(
            lambda value: self.contextSettingsChanged.emit(value, self.context_recent.value())
        )
        self.context_recent = QSpinBox(limits)
        self.context_recent.setRange(4, 200)
        self.context_recent.setSuffix(" tin")
        self.context_recent.setMinimumWidth(88)
        self.context_recent.setToolTip("Số tin nhắn gần nhất được giữ nguyên ngoài bản tóm tắt")
        self.context_recent.valueChanged.connect(
            lambda value: self.contextSettingsChanged.emit(self.context_threshold.value(), value)
        )
        grid.addWidget(self.context_threshold, 1, 0)
        grid.addWidget(self.context_recent, 1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        body.addWidget(limits)

        count = int(self._context_summary.get("source_count") or 0)
        self.context_status_label = _label(
            f"Đã tóm tắt {count} tin nhắn" if count else "Chưa có bản tóm tắt context",
            self.context_card,
            "Muted",
            wrap=True,
        )
        self.context_status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        body.addWidget(self.context_status_label)

    def _google_cx_text(self) -> str:
        return f"Search Engine ID: {self._google_cx}" if self._google_cx else "Chưa có Search Engine ID (CX)"

    def set_google_settings(self, enabled: bool, has_key: bool, cx: str) -> None:
        self._google_enabled = bool(enabled)
        self._google_has_key = bool(has_key)
        self._google_cx = str(cx or "")
        self.google_toggle.blockSignals(True)
        self.google_toggle.setChecked(self._google_enabled)
        self.google_toggle.blockSignals(False)
        if self._google_enabled and not self._google_has_key:
            status = "Đã bật nhưng thiếu API key"
        elif self._google_enabled:
            status = "Đã bật · Google Programmable Search"
        else:
            status = "Chưa bật · không gửi dữ liệu ra ngoài"
        self.google_status_label.setText(status)
        if hasattr(self, "google_cx_label"):
            self.google_cx_label.setText(self._google_cx_text())

    def _render_google_card(self) -> None:
        _clear_layout(self.google_body_layout)
        body = self.google_body_layout
        self.google_toggle = _toggle_row("Cho phép AI tìm Google", self.google_card, theme=self._theme)
        self.google_toggle.toggled.connect(self.googleSearchToggled.emit)
        body.addWidget(self.google_toggle.parentWidget())
        status = (
            "Đã bật · Google Programmable Search"
            if self._google_enabled
            else "Chưa bật · không gửi dữ liệu ra ngoài"
        )
        self.google_status_label = _label(status, self.google_card, "Muted", wrap=True)
        self.google_status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        body.addWidget(self.google_status_label)
        self.google_cx_label = _label(self._google_cx_text(), self.google_card, "SecurityChip")
        self.google_cx_label.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        body.addWidget(self.google_cx_label, 0, Qt.AlignmentFlag.AlignLeft)

    def show_context_summary(self, summary: dict[str, Any]) -> None:
        dialog = QDialog(self)
        dialog.setObjectName("PollDetailDialog")
        dialog.setWindowTitle("Xem trước nén context")
        dialog.resize(460, 360)
        dialog.setStyleSheet(_build_panel_stylesheet(self._theme))
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(_label("Bản tóm tắt context", dialog, "SectionTitle", wrap=True))
        text = QPlainTextEdit(dialog)
        text.setObjectName("MemoryEditor")
        text.setReadOnly(True)
        text.setPlainText(str(summary.get("summary") or "Chưa có bản tóm tắt."))
        layout.addWidget(text, 1)
        close = _action("Đóng", dialog, "closeContext")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dialog.exec()

    def show_google_config(self) -> None:
        dialog = QDialog(self)
        dialog.setObjectName("PollDetailDialog")
        dialog.setWindowTitle("Cấu hình Google Programmable Search")
        dialog.resize(430, 300)
        dialog.setStyleSheet(_build_panel_stylesheet(self._theme))
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(_label("API key", dialog, "MetricSmall"))
        key_input = QLineEdit(dialog)
        key_input.setEchoMode(QLineEdit.EchoMode.Password)
        key_input.setPlaceholderText("Để trống nếu muốn giữ key hiện tại")
        layout.addWidget(key_input)
        layout.addWidget(_label("Search Engine ID (CX)", dialog, "MetricSmall"))
        cx_input = QLineEdit(dialog)
        cx_input.setText(self._google_cx)
        layout.addWidget(cx_input)
        note = _label("Key được mã hóa cục bộ. Google chỉ nhận truy vấn tìm kiếm.", dialog, "Muted", wrap=True)
        layout.addWidget(note)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = _action("Hủy", dialog, "cancelGoogle")
        cancel.clicked.connect(dialog.reject)
        save = _action("Lưu & bật", dialog, "saveGoogle", style="Primary")
        save.clicked.connect(dialog.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.googleConfigureRequested.emit(key_input.text(), cx_input.text().strip(), True)

    # ------------------------------------------------------------------
    # Scope & settings
    # ------------------------------------------------------------------
    def set_scope(self, scope: str) -> None:
        self._scope = _text(scope).strip() or "Mặc định toàn cục"
        self.scope_label.setText(self._scope_text())
        self.scope_label.setToolTip(f"Phạm vi ký ức: {self._scope}")
        self._cancel_edit()

    def set_memories(self, memories: list[dict[str, Any]]) -> None:
        self._memories = [dict(memory) for memory in memories if isinstance(memory, dict)]
        if not self._adding and self._editing_memory is not None:
            still_editing = any(
                _memory_key(memory, index) == self._editing_key
                for index, memory in enumerate(self._sorted_memories())
            )
            if not still_editing:
                self._editing_memory = None
                self._editing_key = ""
        self._render_memories()

    def set_settings(self, settings: dict[str, Any]) -> None:
        """Initialize toggles without emitting action signals."""
        if "auto_learn" in settings:
            _set_checked(self.auto_learn_check, _flag(settings["auto_learn"]))
        if "member_memory" in settings:
            _set_checked(self.member_memory_check, _flag(settings["member_memory"]))
        if "ai_edit" in settings:
            _set_checked(self.ai_edit_check, _flag(settings["ai_edit"]))
        if "context_compression" in settings and hasattr(self, "context_toggle"):
            _set_checked(self.context_toggle, _flag(settings["context_compression"]))
        if "context_threshold" in settings and hasattr(self, "context_threshold"):
            self.context_threshold.blockSignals(True)
            self.context_threshold.setValue(int(settings["context_threshold"]))
            self.context_threshold.blockSignals(False)
        if "context_recent" in settings and hasattr(self, "context_recent"):
            self.context_recent.blockSignals(True)
            self.context_recent.setValue(int(settings["context_recent"]))
            self.context_recent.blockSignals(False)
        if hasattr(self, "profile_layout"):
            self._render_member_detail()

    # ------------------------------------------------------------------
    # Memory list
    # ------------------------------------------------------------------
    def _start_add(self) -> None:
        self._adding = True
        self._editing_memory = None
        self._editing_key = ""
        self._render_memories()
        if self._memory_editor is not None:
            self._memory_editor.setFocus()

    def _start_edit(self, memory: dict[str, Any], index: int) -> None:
        self._adding = False
        self._editing_memory = dict(memory)
        self._editing_key = _memory_key(memory, index)
        self._render_memories()
        if self._memory_editor is not None:
            self._memory_editor.setFocus()

    def _cancel_edit(self) -> None:
        self._adding = False
        self._editing_memory = None
        self._editing_key = ""
        self._render_memories()

    def _save_memory(self) -> None:
        if self._memory_editor is None:
            return
        content = self._memory_editor.toPlainText().strip()
        if not content:
            return
        if self._adding:
            payload = {"scope": self._scope, "content": content}
            self._cancel_edit()
            self.addRequested.emit(payload)
        elif self._editing_memory is not None:
            payload = dict(self._editing_memory)
            payload["content"] = content
            payload["text"] = content
            self._cancel_edit()
            self.editRequested.emit(payload)

    def _render_memories(self) -> None:
        _clear_layout(self.memory_layout)
        self._memory_editor = None
        self._memory_save_button = None
        if self._adding:
            draft = QFrame(self.memory_host)
            draft.setObjectName("MemoryCard")
            draft.setProperty("draft", "true")
            draft_layout = QVBoxLayout(draft)
            draft_layout.setContentsMargins(13, 10, 13, 10)
            draft_layout.setSpacing(6)
            self._add_memory_editor(draft_layout, None, -1)
            self.memory_layout.addWidget(draft)

        visible_count = 0
        for index, memory in enumerate(self._sorted_memories()):
            pinned = self._is_pinned(memory)
            approved = self._is_approved(memory)
            if self._memory_filter == "pinned" and not pinned:
                continue
            if self._memory_filter == "pending" and approved:
                continue
            if self._memory_search_query:
                haystack = (
                    _text(memory.get("content") or memory.get("text"))
                    + " "
                    + _text(memory.get("subject") or memory.get("subject_name"))
                ).casefold()
                if self._memory_search_query not in haystack:
                    continue
            self._add_memory_row(memory, index)
            visible_count += 1

        if visible_count == 0 and not self._adding:
            empty_msg = (
                "Chưa có ký ức nào trong phạm vi này."
                if not self._memories
                else "Không có ký ức nào khớp với bộ lọc hiện tại."
            )
            self.memory_layout.addWidget(
                _empty_state(
                    "brain",
                    empty_msg,
                    self.memory_host,
                    theme=self._theme,
                )
            )
        self.memory_layout.addStretch(1)
        self._update_overview()

    @staticmethod
    def _memory_scope(memory: dict[str, Any], fallback: str) -> str:
        scope = _text(memory.get("scope")).strip()
        return {"thread": "Hội thoại", "member": "Thành viên", "global": "Toàn cục"}.get(scope, scope or fallback)

    @staticmethod
    def _memory_source(memory: dict[str, Any]) -> str:
        source = memory.get("source")
        if isinstance(source, dict):
            source = source.get("label") or source.get("title") or source.get("message_id")
        if source:
            return _text(source)
        sources = memory.get("sources")
        if isinstance(sources, list) and sources:
            return f"{len(sources)} nguồn"
        if memory.get("source_count"):
            return f"{memory['source_count']} nguồn"
        if memory.get("source_message_id"):
            return f"Tin #{memory['source_message_id']}"
        return "Chưa rõ nguồn"

    def _add_memory_row(self, memory: dict[str, Any], index: int) -> None:
        key = _memory_key(memory, index)
        pinned = self._is_pinned(memory)
        approved = self._is_approved(memory)
        row = QFrame(self.memory_host)
        row.setObjectName("MemoryCard")
        row.setProperty("itemId", key)
        row.setProperty("pinned", "true" if pinned else "false")
        row.setProperty("pending", "false" if approved else "true")
        layout = QVBoxLayout(row)
        layout.setContentsMargins(13, 10, 13, 10)
        layout.setSpacing(6)

        scope = self._memory_scope(memory, self._scope)
        subject = _text(
            memory.get("subject")
            or memory.get("subject_name")
            or memory.get("user_id")
            or memory.get("thread_name")
        )
        title = subject or scope or "Ký ức"
        heading = QHBoxLayout()
        heading.setSpacing(6)
        heading.addWidget(_label(title, row, "MetricSmall", wrap=True), 1)
        heading.addWidget(_badge(scope, row))
        if pinned:
            heading.addWidget(_badge("Đã ghim", row, "BadgeAccent"))
        if not approved:
            heading.addWidget(_badge("Chờ duyệt", row, "BadgeWarning"))
        layout.addLayout(heading)

        editing = not self._adding and self._editing_key == key
        if editing:
            self._add_memory_editor(layout, memory, index)
        else:
            content = _text(memory.get("content") or memory.get("text"), "Chưa có nội dung")
            content_label = _label(content, row, wrap=True)
            content_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(content_label)
            source = self._memory_source(memory)
            confidence = _confidence_text(memory.get("confidence"))
            layout.addWidget(
                _label(f"Nguồn: {source} · Độ tin cậy: {confidence}", row, "Muted", wrap=True)
            )

            actions = QHBoxLayout()
            actions.setSpacing(5)
            edit = _action("Sửa", row, "editMemory")
            edit.setAccessibleName(f"Sửa ký ức {title}")
            edit.clicked.connect(
                lambda _checked=False, item=memory, position=index: self._start_edit(item, position)
            )
            delete = _action("Xóa", row, "deleteMemory")
            delete.setAccessibleName(f"Xóa ký ức {title}")
            delete.clicked.connect(lambda _checked=False, item=memory: self.deleteRequested.emit(dict(item)))
            pin = _action("Ghim", row, "pinMemory", style="FilterPill", checkable=True)
            pin.setAccessibleName(f"Ghim ký ức {title}")
            pin.setToolTip("Bật ghim hoặc bỏ ghim ký ức")
            pin.setChecked(pinned)
            pin.clicked.connect(
                lambda checked, item=memory: self.pinRequested.emit(dict(item), bool(checked))
            )
            source_button = _action("Xem nguồn", row, "viewSource")
            source_button.setAccessibleName(f"Xem nguồn ký ức {title}")
            source_button.clicked.connect(
                lambda _checked=False, item=memory: self.viewSourceRequested.emit(dict(item))
            )
            actions.addWidget(edit)
            actions.addWidget(delete)
            actions.addWidget(pin)
            if not approved:
                approve = _action("Duyệt", row, "approveMemory", style="Primary")
                approve.setAccessibleName(f"Duyệt ký ức {title}")
                approve.clicked.connect(
                    lambda _checked=False, item=memory: self.approveRequested.emit(dict(item))
                )
                actions.addWidget(approve)
            actions.addWidget(source_button)
            actions.addStretch(1)
            layout.addLayout(actions)
        self.memory_layout.addWidget(row)

    def _add_memory_editor(
        self,
        layout: QVBoxLayout,
        memory: dict[str, Any] | None,
        index: int,
    ) -> None:
        title = "Thêm ký ức" if memory is None else "Sửa ký ức"
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(_label(title, self.memory_host, "MetricSmall"), 1)
        char_counter = _label("0/320", self.memory_host, "Muted")
        head.addWidget(char_counter)
        layout.addLayout(head)
        editor = QPlainTextEdit(self.memory_host)
        editor.setObjectName("MemoryEditor")
        editor.setPlaceholderText("Nhập nội dung ký ức…")
        editor.setMinimumHeight(64)
        editor.setMaximumHeight(110)
        editor.setTabChangesFocus(True)
        initial_text = _text(memory.get("content") or memory.get("text")) if memory else ""
        editor.setPlainText(initial_text)
        char_counter.setText(f"{len(initial_text.strip())}/320")
        self._memory_editor = editor
        layout.addWidget(editor)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        save = _action("Lưu", self.memory_host, "saveMemory", style="Primary")
        save.setEnabled(bool(editor.toPlainText().strip()))
        save.clicked.connect(self._save_memory)
        cancel = _action("Hủy", self.memory_host, "cancelMemory")
        cancel.clicked.connect(self._cancel_edit)

        def _on_editor_changed() -> None:
            length = len(editor.toPlainText().strip())
            char_counter.setText(f"{length}/320")
            save.setEnabled(length > 0)

        editor.textChanged.connect(_on_editor_changed)
        self._memory_save_button = save
        actions.addWidget(save)
        actions.addWidget(cancel)
        actions.addStretch(1)
        layout.addLayout(actions)


# ============================================================================
# 2. AlertPanel — Cảnh báo việc quan trọng
# ============================================================================


class AlertPanel(QWidget):
    """Display alert records and emit requests for caller-owned state changes."""

    windowsNotificationsToggled = Signal(bool)
    aiClassificationToggled = Signal(bool)
    openSourceRequested = Signal(dict)
    dismissRequested = Signal(dict)
    markAllReadRequested = Signal()
    retryRequested = Signal(dict)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("AlertPanel")
        self.setAccessibleName("Cảnh báo AI")
        self.setMinimumSize(420, 280)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._theme = "light"
        self._alerts: list[dict[str, Any]] = []
        self._filter_unread_only = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self.unread_count = _badge("0 chưa đọc", self, "BadgeWarning")
        settings_card, settings = _card(
            "Cảnh báo việc quan trọng",
            self,
            self.unread_count,
            icon_name="bell",
            accent_icon=True,
            theme=self._theme,
        )
        settings.setContentsMargins(14, 10, 14, 10)
        settings.setSpacing(7)

        self.windows_notifications_check = _toggle_row("Thông báo Windows", settings_card, theme=self._theme)
        self.ai_classification_check = _toggle_row(
            "AI phân loại thêm mức độ quan trọng", settings_card, theme=self._theme
        )
        settings.addWidget(self.windows_notifications_check.parentWidget())
        settings.addWidget(self.ai_classification_check.parentWidget())
        self.windows_notifications_check.toggled.connect(self.windowsNotificationsToggled.emit)
        self.ai_classification_check.toggled.connect(self.aiClassificationToggled.emit)
        settings.addWidget(_label("Luật cục bộ vẫn hoạt động khi phân loại AI tắt.", settings_card, "Muted", wrap=True))
        root.addWidget(settings_card)

        list_header = QHBoxLayout()
        list_header.setSpacing(7)
        list_header.addWidget(_label("Danh sách cảnh báo", self, "SectionTitle", wrap=True), 1)
        self.unread_only_pill = _action("Chỉ chưa đọc", self, "filterUnread", style="FilterPill", checkable=True)
        self.unread_only_pill.toggled.connect(self._on_unread_filter_toggled)
        list_header.addWidget(self.unread_only_pill)
        self.mark_all_read_button = _action("Đọc tất cả", self, "markAllRead", icon_name="check_double")
        self.mark_all_read_button.setAccessibleName("Đánh dấu tất cả cảnh báo đã đọc")
        self.mark_all_read_button.clicked.connect(self.markAllReadRequested.emit)
        list_header.addWidget(self.mark_all_read_button)
        root.addLayout(list_header)

        self.alert_scroll, self.alert_host, self.alert_layout = _scroll_area(self)
        root.addWidget(self.alert_scroll)
        self._render_alerts()
        self.set_theme(self._theme)

    def _on_unread_filter_toggled(self, checked: bool) -> None:
        self._filter_unread_only = bool(checked)
        self._render_alerts()

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if str(theme).strip().casefold() == "dark" else "light"
        _apply_panel_theme(self, self._theme)

    def set_alerts(self, alerts: list[dict[str, Any]]) -> None:
        self._alerts = [dict(alert) for alert in alerts if isinstance(alert, dict)]
        self._render_alerts()

    def set_settings(self, settings: dict[str, Any]) -> None:
        """Initialize toggles without emitting action signals."""
        if "windows_notifications" in settings:
            _set_checked(self.windows_notifications_check, _flag(settings["windows_notifications"]))
        if "ai_classification" in settings:
            _set_checked(self.ai_classification_check, _flag(settings["ai_classification"]))

    @staticmethod
    def _is_unread(alert: dict[str, Any]) -> bool:
        if alert.get("unread") is not None:
            return _flag(alert["unread"])
        if "is_read" in alert:
            return not _flag(alert["is_read"])
        return False

    @staticmethod
    def _source_label(alert: dict[str, Any]) -> str:
        source = alert.get("source") or alert.get("source_label")
        if isinstance(source, dict):
            source = source.get("label") or source.get("title") or source.get("message_id")
        return _text(source, "Mở nguồn")

    def _render_alerts(self) -> None:
        _clear_layout(self.alert_layout)
        unread = sum(self._is_unread(alert) for alert in self._alerts)
        self.unread_count.setText(f"{unread} chưa đọc")
        self.unread_count.setObjectName("BadgeWarning" if unread > 0 else "BadgeSuccess")
        self.unread_count.style().unpolish(self.unread_count)
        self.unread_count.style().polish(self.unread_count)
        self.mark_all_read_button.setEnabled(unread > 0)

        visible = 0
        for index, alert in enumerate(self._alerts):
            if self._filter_unread_only and not self._is_unread(alert):
                continue
            self._add_alert_row(alert, index)
            visible += 1

        if visible == 0:
            msg = (
                "Không có cảnh báo chưa đọc nào."
                if self._alerts and self._filter_unread_only
                else "Không còn cảnh báo nào."
            )
            self.alert_layout.addWidget(
                _empty_state("bell", msg, self.alert_host, theme=self._theme)
            )
        self.alert_layout.addStretch(1)

    def _add_alert_row(self, alert: dict[str, Any], index: int) -> None:
        is_unread = self._is_unread(alert)
        row = QFrame(self.alert_host)
        row.setObjectName("SubCard")
        row.setProperty("unread", "true" if is_unread else "false")
        row.setProperty("itemId", _text(alert.get("alert_id") or alert.get("id")) or f"index:{index}")
        layout = QVBoxLayout(row)
        layout.setContentsMargins(13, 10, 13, 10)
        layout.setSpacing(6)

        title = _text(alert.get("title"), "Cảnh báo")
        heading = QHBoxLayout()
        heading.setSpacing(6)
        heading.addWidget(_label(title, row, "MetricSmall", wrap=True), 1)
        reason = _text(alert.get("reason") or alert.get("category"))
        if reason:
            heading.addWidget(_badge(reason, row))
        heading.addWidget(
            _badge("Chưa đọc" if is_unread else "Đã đọc", row, "BadgeWarning" if is_unread else "BadgeNeutral")
        )
        layout.addLayout(heading)

        detail = _text(alert.get("detail") or alert.get("body"))
        if detail:
            detail_label = _label(detail, row, wrap=True)
            detail_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(detail_label)

        error = _text(alert.get("last_error"))
        if error:
            err_box = QFrame(row)
            err_box.setObjectName("ErrorCallout")
            err_layout = QHBoxLayout(err_box)
            err_layout.setContentsMargins(9, 5, 9, 5)
            err_layout.addWidget(_label(f"Lỗi: {error}", err_box, "ErrorText", wrap=True), 1)
            layout.addWidget(err_box)

        actions = QHBoxLayout()
        actions.setSpacing(5)
        source = _action(self._source_label(alert), row, "openSource", style="Primary" if is_unread else "SmallAction")
        source.setAccessibleName(f"Mở nguồn cảnh báo {title}")
        source.clicked.connect(lambda _checked=False, item=alert: self.openSourceRequested.emit(dict(item)))
        dismiss = _action("Bỏ qua", row, "dismissAlert")
        dismiss.setAccessibleName(f"Bỏ qua cảnh báo {title}")
        dismiss.clicked.connect(lambda _checked=False, item=alert: self.dismissRequested.emit(dict(item)))
        retry = _action("Thử lại", row, "retryAlert", icon_name="refresh")
        retry.setAccessibleName(f"Thử lại cảnh báo {title}")
        retry.clicked.connect(lambda _checked=False, item=alert: self.retryRequested.emit(dict(item)))
        actions.addWidget(source)
        actions.addWidget(retry)
        actions.addWidget(dismiss)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.alert_layout.addWidget(row)


# ============================================================================
# 3. ArchiveSearchPanel — Tìm kiếm kho lưu trữ & Hiểu tệp
# ============================================================================


class ArchiveSearchPanel(QWidget):
    """Local archive search, cited answers and media-understanding controls."""

    searchRequested = Signal(str)
    quickSearchRequested = Signal(str)
    sourceSelected = Signal(dict)
    openSourceRequested = Signal(dict)
    rebuildIndexRequested = Signal()
    clearOcrRequested = Signal()
    ocrToggled = Signal(bool)
    cloudVisionToggled = Signal(bool)
    settingsChanged = Signal(dict)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ArchiveSearchPanel")
        self.setAccessibleName("Tìm kiếm kho lưu trữ")
        self.setMinimumSize(460, 340)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._theme = "light"
        self._results: list[dict[str, Any]] = []
        self._selected_result: dict[str, Any] | None = None
        self._citation_buttons: list[QPushButton] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        local_badge = _badge("Tìm cục bộ", self, "BadgeSuccess")
        search_card, search_layout = _card(
            "Hỏi toàn bộ kho lưu trữ",
            self,
            local_badge,
            icon_name="search",
            accent_icon=True,
            theme=self._theme,
        )
        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        self.search_input = QLineEdit(search_card)
        self.search_input.setObjectName("ArchiveSearchInput")
        self.search_input.setMinimumWidth(140)
        self.search_input.setPlaceholderText("Hỏi về tin nhắn, tệp hoặc deadline…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setAccessibleName("Nội dung tìm kiếm")
        self.search_input.returnPressed.connect(self._submit_search)
        self.quick_button = _action("Tìm nhanh", search_card, "quickSearch")
        self.quick_button.clicked.connect(self._submit_quick_search)
        self.ask_button = _action("Hỏi AI", search_card, "search", style="Primary", icon_name="ai")
        self.ask_button.clicked.connect(self._submit_search)
        search_row.addWidget(self.search_input, 1)
        search_row.addWidget(self.quick_button)
        search_row.addWidget(self.ask_button)
        search_layout.addLayout(search_row)
        self.status_label = _label("Tìm cục bộ • sẵn sàng", search_card, "Muted", wrap=True)
        search_layout.addWidget(self.status_label)
        search_layout.addWidget(_label(
            "Tìm nhanh vẫn chạy khi chưa bật mô hình AI. Cloud chỉ được dùng khi bạn cho phép.",
            search_card,
            "Muted",
            wrap=True,
        ))
        root.addWidget(search_card)

        self.body_scroll, self.body_host, self.body_layout = _scroll_area(self)
        self.body_scroll.setMinimumHeight(100)
        root.addWidget(self.body_scroll)
        self._build_answer_card()
        self._build_results_card()
        self._build_source_card()
        self._build_media_card()
        self.body_layout.addStretch(1)
        self._render_results()
        self._render_selected_source()
        self.set_theme(self._theme)

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if str(theme).strip().casefold() == "dark" else "light"
        _apply_panel_theme(self, self._theme)

    def set_results(self, results: list[dict[str, Any]]) -> None:
        self._results = [dict(result) for result in results if isinstance(result, dict)]
        selected_key = _result_key(self._selected_result, -1) if self._selected_result else ""
        selected = next(
            (result for index, result in enumerate(self._results) if _result_key(result, index) == selected_key),
            None,
        )
        self._selected_result = dict(selected) if selected is not None else (
            dict(self._results[0]) if self._results else None
        )
        self._render_results()
        self._render_selected_source()

    def set_answer(self, answer: str) -> None:
        self.answer_label.setText(_text(answer).strip() or "Chưa có câu trả lời.")

    def set_status(self, status: str) -> None:
        self.status_label.setText(_text(status))

    def set_progress(self, progress: int) -> None:
        self.progress_bar.setValue(max(0, min(100, int(progress))))
        self.progress_label.setText(f"Đã hiểu {self.progress_bar.value()}% tệp phù hợp")

    def set_settings(self, settings: dict[str, Any]) -> None:
        """Initialize media toggles without emitting action signals."""
        ocr = settings.get("auto_ocr", settings.get("ocr", settings.get("ocr_enabled")))
        if ocr is not None:
            _set_checked(self.ocr_check, _flag(ocr))
        cloud = settings.get("cloud_vision", settings.get("cloudVision"))
        if cloud is not None:
            _set_checked(self.cloud_vision_check, _flag(cloud))

    def _submit_search(self) -> None:
        query = self.search_input.text().strip()
        if not query:
            self.set_status("Nhập nội dung cần tìm.")
            return
        self.searchRequested.emit(query)

    def _submit_quick_search(self) -> None:
        query = self.search_input.text().strip()
        if not query:
            self.set_status("Nhập nội dung cần tìm.")
            return
        self.quickSearchRequested.emit(query)

    def _build_answer_card(self) -> None:
        card, layout = _card(
            "Câu trả lời có nguồn",
            self.body_host,
            icon_name="ai",
            accent_icon=True,
            theme=self._theme,
        )
        answer_box = QFrame(card)
        answer_box.setObjectName("ArchiveAnswerBox")
        answer_layout = QVBoxLayout(answer_box)
        answer_layout.setContentsMargins(12, 10, 12, 10)
        answer_layout.setSpacing(4)
        self.answer_label = _label("Chưa có câu trả lời.", answer_box, "ArchiveAnswer", wrap=True)
        self.answer_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        answer_layout.addWidget(self.answer_label)
        layout.addWidget(answer_box)
        layout.addWidget(_label("Không suy đoán khi thiếu nguồn.", card, "Muted"))
        self.body_layout.addWidget(card)

    def _build_results_card(self) -> None:
        self.result_count = _badge("0 kết quả", self.body_host)
        card, layout = _card(
            "Kết quả",
            self.body_host,
            self.result_count,
            icon_name="file",
            theme=self._theme,
        )
        layout.addWidget(_label("Chọn citation để xem chi tiết.", card, "Muted", wrap=True))
        self.results_host = QWidget(card)
        self.results_layout = QVBoxLayout(self.results_host)
        self.results_layout.setContentsMargins(0, 0, 0, 0)
        self.results_layout.setSpacing(7)
        layout.addWidget(self.results_host)
        self.body_layout.addWidget(card)

    def _build_source_card(self) -> None:
        self.source_open_button = _action("Mở trong hội thoại", self.body_host, "openSelectedSource")
        self.source_open_button.setAccessibleName("Mở nguồn đang chọn trong hội thoại")
        self.source_open_button.clicked.connect(
            lambda: self.openSourceRequested.emit(dict(self._selected_result))
            if self._selected_result is not None else None
        )
        card, layout = _card(
            "Nguồn đang chọn",
            self.body_host,
            self.source_open_button,
            icon_name="link",
            theme=self._theme,
        )
        box = QFrame(card)
        box.setObjectName("SubCard")
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(12, 10, 12, 10)
        box_layout.setSpacing(5)
        self.source_title = _label("Chưa chọn nguồn", box, "MetricSmall", wrap=True)
        self.source_text = _label("Chọn một citation để xem chi tiết.", box, wrap=True)
        self.source_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.source_meta = _label("", box, "Muted", wrap=True)
        box_layout.addWidget(self.source_title)
        box_layout.addWidget(self.source_text)
        box_layout.addWidget(self.source_meta)
        layout.addWidget(box)
        self.body_layout.addWidget(card)

    def _build_media_card(self) -> None:
        card, layout = _card(
            "Hiểu ảnh & tài liệu",
            self.body_host,
            icon_name="image",
            theme=self._theme,
        )
        self.ocr_check = _toggle_row("Tự OCR sau khi tải xong", card, theme=self._theme)
        self.cloud_vision_check = _toggle_row("Cloud vision", card, theme=self._theme)
        layout.addWidget(self.ocr_check.parentWidget())
        layout.addWidget(self.cloud_vision_check.parentWidget())
        self.ocr_check.setChecked(True)
        self.ocr_check.toggled.connect(self._ocr_toggled)
        self.cloud_vision_check.toggled.connect(self._cloud_vision_toggled)
        layout.addWidget(_label("Ảnh • PDF • DOCX • XLSX • PPTX • TXT/CSV", card, "Muted", wrap=True))
        self.progress_bar = QProgressBar(card)
        self.progress_bar.setObjectName("ArchiveIndexProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setAccessibleName("Tiến độ hiểu tệp")
        self.progress_label = _label("Đã hiểu 0% tệp phù hợp", card, "Muted")
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.progress_label)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.rebuild_button = _action("Tái tạo index", card, "rebuildIndex", icon_name="refresh")
        self.rebuild_button.clicked.connect(self.rebuildIndexRequested.emit)
        self.clear_ocr_button = _action(
            "Xóa dữ liệu OCR", card, "clearOcr", style="DangerAction", icon_name="trash"
        )
        self.clear_ocr_button.clicked.connect(self.clearOcrRequested.emit)
        actions.addWidget(self.rebuild_button)
        actions.addWidget(self.clear_ocr_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.body_layout.addWidget(card)

    def _ocr_toggled(self, checked: bool) -> None:
        self.ocrToggled.emit(checked)
        self.settingsChanged.emit({"ocr": checked})

    def _cloud_vision_toggled(self, checked: bool) -> None:
        self.cloudVisionToggled.emit(checked)
        self.settingsChanged.emit({"cloud_vision": checked})

    @staticmethod
    def _result_title(result: dict[str, Any], index: int) -> str:
        return _text(result.get("title") or result.get("thread_name") or result.get("name"), f"Kết quả {index + 1}")

    @staticmethod
    def _result_text(result: dict[str, Any]) -> str:
        return _text(result.get("text") or result.get("content") or result.get("snippet"), "Chưa có nội dung.")

    @staticmethod
    def _result_citation(result: dict[str, Any], index: int) -> str:
        return _text(result.get("citation"), f"[nguồn {index + 1}]")

    def _render_results(self) -> None:
        _clear_layout(self.results_layout)
        self._citation_buttons = []
        self.result_count.setText(f"{len(self._results)} kết quả")
        if not self._results:
            self.results_layout.addWidget(_label("Không tìm thấy kết quả.", self.results_host, "Muted", wrap=True))
            return
        selected_key = _result_key(self._selected_result, -1) if self._selected_result else ""
        for index, result in enumerate(self._results):
            key = _result_key(result, index)
            title = self._result_title(result, index)
            citation = self._result_citation(result, index)
            row = QFrame(self.results_host)
            row.setObjectName("SubCard")
            row.setProperty("itemId", key)
            layout = QVBoxLayout(row)
            layout.setContentsMargins(12, 10, 12, 10)
            layout.setSpacing(6)
            heading = QHBoxLayout()
            heading.setSpacing(6)
            heading.addWidget(_label(title, row, "MetricSmall", wrap=True), 1)
            heading.addWidget(_badge(_text(result.get("kind"), "Nguồn"), row))
            layout.addLayout(heading)
            text = _label(self._result_text(result), row, wrap=True)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(text)
            citation_button = _action(citation, row, "citation", style="FilterPill", checkable=True)
            citation_button.setProperty("resultKey", key)
            citation_button.setAccessibleName(f"Chọn nguồn {citation}")
            citation_button.setChecked(key == selected_key)
            citation_button.clicked.connect(
                lambda _checked=False, item=result, position=index: self._select_result(item, position, emit=True)
            )
            self._citation_buttons.append(citation_button)
            layout.addWidget(citation_button, 0, Qt.AlignmentFlag.AlignLeft)
            self.results_layout.addWidget(row)

    def _select_result(self, result: dict[str, Any], index: int, *, emit: bool) -> None:
        self._selected_result = dict(result)
        key = _result_key(result, index)
        for button in self._citation_buttons:
            button.setChecked(button.property("resultKey") == key)
        self._render_selected_source()
        if emit:
            self.sourceSelected.emit(dict(result))

    def _render_selected_source(self) -> None:
        result = self._selected_result
        self.source_open_button.setEnabled(result is not None)
        if result is None:
            self.source_title.setText("Chưa chọn nguồn")
            self.source_text.setText("Chọn một citation để xem chi tiết.")
            self.source_meta.setText("")
            return
        self.source_title.setText(self._result_title(result, 0))
        self.source_text.setText(self._result_text(result))
        kind = _text(result.get("kind"), "Nguồn")
        citation = self._result_citation(result, 0)
        self.source_meta.setText(f"{kind} • {citation}")


# ============================================================================
# 4. StickerPanel — Kho Sticker Cảm Xúc của AI
# ============================================================================


class StickerPanel(QWidget):
    """Manage the sticker library the AI may use, with emotion labels."""

    addRequested = Signal()
    createRequested = Signal()
    editRequested = Signal(dict)
    zaloImportRequested = Signal()
    deleteRequested = Signal(str)
    stickerChanged = Signal(str, str, bool)
    settingsChanged = Signal(dict)

    _EMOTION_SUGGESTIONS: tuple[str, ...] = (
        "vui vẻ",
        "cười đểu",
        "cà khịa",
        "an ủi",
        "bất ngờ",
        "chúc mừng",
        "chào hỏi",
        "ngại ngùng",
    )

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("StickerPanel")
        self.setAccessibleName("Sticker của AI")
        self.setMinimumSize(420, 280)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._theme = "light"
        self._items: list[dict[str, Any]] = []
        self._filter_mode = "all"  # "all" | "ai" | "unlabeled"
        self._search_query = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self.count_badge = _badge("0 sticker", self, "BadgeAccent")
        card, card_layout = _card(
            "Sticker của AI",
            self,
            self.count_badge,
            icon_name="smile",
            accent_icon=True,
            theme=self._theme,
        )
        card_layout.setContentsMargins(14, 10, 14, 10)
        card_layout.setSpacing(8)
        self.enabled_toggle = _toggle_row("Cho AI dùng sticker khi bộc lộ cảm xúc", card, theme=self._theme)
        self.enabled_toggle.toggled.connect(self._on_settings_changed)
        card_layout.addWidget(self.enabled_toggle.parentWidget())

        limit_row = QHBoxLayout()
        limit_row.setSpacing(8)
        limit_row.addWidget(_label("Số sticker tối đa mỗi lượt trả lời", card, wrap=True), 1)
        self.max_spin = QSpinBox(card)
        self.max_spin.setRange(1, 4)
        self.max_spin.setValue(4)
        self.max_spin.setSuffix(" sticker")
        self.max_spin.setAccessibleName("Số sticker tối đa mỗi lượt")
        self.max_spin.valueChanged.connect(self._on_settings_changed)
        limit_row.addWidget(self.max_spin)
        card_layout.addLayout(limit_row)

        cta_row = QHBoxLayout()
        cta_row.setSpacing(6)
        self.add_file_button = _action("Thêm ảnh/GIF", card, "addSticker", style="Primary", icon_name="image")
        self.add_file_button.clicked.connect(self.addRequested.emit)
        self.create_button = _action("Tạo sticker", card, "createSticker", icon_name="ai")
        self.create_button.clicked.connect(self.createRequested.emit)
        self.zalo_import_button = _action("Nhập từ Zalo", card, "importZaloSticker")
        self.zalo_import_button.clicked.connect(self.zaloImportRequested.emit)
        cta_row.addWidget(self.add_file_button)
        cta_row.addWidget(self.create_button)
        cta_row.addWidget(self.zalo_import_button)
        cta_row.addStretch(1)
        card_layout.addLayout(cta_row)
        root.addWidget(card)

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(6)
        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        for fid, flabel in (("all", "Tất cả"), ("ai", "Đang bật AI"), ("unlabeled", "Chưa gắn nhãn")):
            pill = _action(flabel, self, f"stickerFilter:{fid}", style="FilterPill", checkable=True)
            pill.setProperty("stkFilterId", fid)
            if fid == "all":
                pill.setChecked(True)
            self._filter_group.addButton(pill)
            filter_bar.addWidget(pill)
        self._filter_group.buttonClicked.connect(self._on_filter_changed)

        self.search_input = QLineEdit(self)
        self.search_input.setPlaceholderText("Tìm theo nhãn cảm xúc hoặc tên tệp…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_changed)
        filter_bar.addWidget(self.search_input, 1)
        root.addLayout(filter_bar)

        self.scroll, self.host, self.list_layout = _scroll_area(self)
        root.addWidget(self.scroll, 1)

        self._render_stickers()
        self.set_theme(self._theme)

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if str(theme).strip().casefold() == "dark" else "light"
        _apply_panel_theme(self, self._theme)

    def set_stickers(self, items: list[dict[str, Any]]) -> None:
        self._items = [dict(item) for item in items if isinstance(item, dict)]
        self._render_stickers()

    def set_items(self, items: list[dict[str, Any]]) -> None:
        """Alias for ``set_stickers`` for caller convenience."""
        self.set_stickers(items)

    def set_settings(self, settings: dict[str, Any]) -> None:
        """Initialize sticker settings without emitting action signals."""
        enabled_val = settings.get("enabled", settings.get("sticker_enabled"))
        if enabled_val is not None:
            _set_checked(self.enabled_toggle, _flag(enabled_val))
        max_val = settings.get("max_per_reply", settings.get("stickerMaxPerReply", settings.get("max_stickers")))
        if max_val is not None:
            try:
                parsed = max(1, min(4, int(max_val)))
                self.max_spin.blockSignals(True)
                self.max_spin.setValue(parsed)
                self.max_spin.blockSignals(False)
            except (TypeError, ValueError):
                pass

    def _on_settings_changed(self) -> None:
        self.settingsChanged.emit(
            {
                "enabled": bool(self.enabled_toggle.isChecked()),
                "max_per_reply": int(self.max_spin.value()),
            }
        )

    def _on_filter_changed(self, button: QPushButton) -> None:
        self._filter_mode = str(button.property("stkFilterId") or "all")
        self._render_stickers()

    def _on_search_changed(self, text: str) -> None:
        self._search_query = text.strip().casefold()
        self._render_stickers()

    def _load_thumbnail(self, item: dict[str, Any], size: int = 56) -> QPixmap:
        raw_path = _text(item.get("path")).strip()
        if raw_path:
            path = Path(raw_path)
            if path.is_file():
                pm = QPixmap(str(path))
                if not pm.isNull():
                    return pm.scaled(
                        size,
                        size,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
        p = _tokens(self._theme)
        return _safe_pixmap("smile", p["text_muted"], size=26)

    def _render_stickers(self) -> None:
        _clear_layout(self.list_layout)
        total = len(self._items)
        ai_active = sum(1 for it in self._items if _flag(it.get("ai_enabled")))
        self.count_badge.setText(f"{ai_active}/{total} bật AI" if total else "0 sticker")

        visible = 0
        for index, item in enumerate(self._items):
            is_ai = _flag(item.get("ai_enabled"))
            emotion = _text(item.get("emotion")).strip()
            name = _text(item.get("original_name") or item.get("sticker_id"), f"Sticker {index + 1}")

            if self._filter_mode == "ai" and not is_ai:
                continue
            if self._filter_mode == "unlabeled" and emotion:
                continue
            if self._search_query and (
                self._search_query not in emotion.casefold()
                and self._search_query not in name.casefold()
            ):
                continue

            self._add_sticker_card(item, index)
            visible += 1

        if visible == 0:
            empty_text = (
                "Chưa có sticker nào. Hãy thêm ảnh/GIF, tạo mới hoặc nhập từ Zalo để AI thả cảm xúc."
                if not self._items
                else "Không có sticker nào khớp với bộ lọc hiện tại."
            )
            self.list_layout.addWidget(
                _empty_state("smile", empty_text, self.host, theme=self._theme)
            )
        self.list_layout.addStretch(1)

    def _add_sticker_card(self, item: dict[str, Any], index: int) -> None:
        sticker_id = _text(item.get("sticker_id") or item.get("id") or f"stk:{index}")
        is_ai = _flag(item.get("ai_enabled"))
        emotion = _text(item.get("emotion")).strip()
        name = _text(item.get("original_name"), "sticker.webp")
        is_animated = _flag(item.get("is_animated"))
        source_kind = _text(item.get("source"), "custom")

        card = QFrame(self.host)
        card.setObjectName("StickerItemCard")
        card.setProperty("aiActive", "true" if is_ai else "false")
        card.setProperty("itemId", sticker_id)
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(12)

        # Thumbnail preview container
        thumb_box = QFrame(card)
        thumb_box.setObjectName("StickerThumbBox")
        thumb_box.setFixedSize(68, 68)
        thumb_layout = QVBoxLayout(thumb_box)
        thumb_layout.setContentsMargins(4, 4, 4, 4)
        thumb_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb_label = QLabel(thumb_box)
        thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb_label.setPixmap(self._load_thumbnail(item, size=56))
        thumb_layout.addWidget(thumb_label)
        row.addWidget(thumb_box, 0, Qt.AlignmentFlag.AlignTop)

        # Metadata & Emotion Editor
        meta = QVBoxLayout()
        meta.setSpacing(6)

        top_line = QHBoxLayout()
        top_line.setSpacing(6)
        top_line.addWidget(_label(name, card, "MetricSmall", wrap=True), 1)
        if is_animated:
            top_line.addWidget(_badge("Động", card, "BadgeAccent"))
        top_line.addWidget(_badge("Zalo" if source_kind == "zalo" else "Tự tạo", card))
        ai_switch = ToggleSwitch("", card)
        ai_switch.set_theme(self._theme)
        ai_switch.setChecked(is_ai)
        ai_switch.setToolTip("Bật hoặc tắt quyền AI sử dụng sticker này")
        ai_switch.setAccessibleName(f"Bật AI dùng sticker {name}")
        top_line.addWidget(ai_switch)
        meta.addLayout(top_line)

        emotion_row = QHBoxLayout()
        emotion_row.setSpacing(6)
        emotion_input = QLineEdit(card)
        emotion_input.setPlaceholderText("Nhãn cảm xúc (vd: vui vẻ, cà khịa, an ủi…)")
        emotion_input.setText(emotion)
        emotion_input.setAccessibleName(f"Nhãn cảm xúc cho {name}")

        save_emotion_btn = _action("Lưu nhãn", card, "saveStickerEmotion", style="SmallAction")
        save_emotion_btn.setEnabled(False)

        def _on_emotion_edited(val: str) -> None:
            save_emotion_btn.setEnabled(val.strip() != emotion)

        def _commit_sticker_change() -> None:
            new_emotion = emotion_input.text().strip()
            new_enabled = bool(ai_switch.isChecked())
            card.setProperty("aiActive", "true" if new_enabled else "false")
            card.style().unpolish(card)
            card.style().polish(card)
            save_emotion_btn.setEnabled(False)
            self.stickerChanged.emit(sticker_id, new_emotion, new_enabled)

        emotion_input.textChanged.connect(_on_emotion_edited)
        emotion_input.returnPressed.connect(_commit_sticker_change)
        save_emotion_btn.clicked.connect(_commit_sticker_change)
        ai_switch.toggled.connect(lambda _checked: _commit_sticker_change())

        emotion_row.addWidget(emotion_input, 1)
        emotion_row.addWidget(save_emotion_btn)
        meta.addLayout(emotion_row)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        edit_btn = _action("Sửa ảnh", card, "editSticker")
        edit_btn.clicked.connect(lambda _checked=False, payload=dict(item): self.editRequested.emit(payload))
        del_btn = _action("Xóa", card, "deleteSticker", style="DangerAction", icon_name="trash")
        del_btn.clicked.connect(lambda _checked=False, sid=sticker_id: self.deleteRequested.emit(sid))
        actions.addWidget(edit_btn)
        actions.addWidget(del_btn)
        actions.addStretch(1)
        meta.addLayout(actions)

        row.addLayout(meta, 1)
        self.list_layout.addWidget(card)


__all__ = [
    "AlertPanel",
    "ArchiveSearchPanel",
    "MemoryPanel",
    "StickerPanel",
]