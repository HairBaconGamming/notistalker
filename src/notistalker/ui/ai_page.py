from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..ai import (
    CURATED_MODELS,
    DEFAULT_BASE_URLS,
    DEFAULT_INPUT_TOKENS,
    INPUT_TOKEN_PRESETS,
    PROVIDER_LABELS,
    SOUL_PRESETS,
    AiSettings,
    clamp_input_budget,
    compile_system_prompt,
    format_commands,
    mask_api_key,
    parse_commands,
)
from ..ai_thinking import (
    THINKING_EFFORTS,
    THINKING_EFFORT_LABELS,
    build_thinking_request,
    normalize_thinking_effort,
    resolve_thinking_capability,
)
from ..media_understanding import SUPPORTED_MEDIA_SUFFIXES
from .ai_feature_panels import AlertPanel, ArchiveSearchPanel, MemoryPanel, StickerPanel
from .face_page import FacePage
from .prompts_page import PromptsPage
from .icons import ToggleSwitch, make_badge_label, render_icon, render_icon_pixmap
from .style import get_palette


_MAX_SIMULATION_ATTACHMENTS = 4
_SIMULATION_FILE_FILTER = (
    "Tệp được hỗ trợ (*.txt *.csv *.pdf *.docx *.xlsx *.pptx *.png *.jpg *.jpeg *.gif *.bmp *.tif *.tiff *.webp *.avif *.heic *.heif)"
)


def _clear_chip_layout(layout: QHBoxLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()


class _StyledComboBox(QComboBox):
    """ComboBox with theme-aware popup surface and crisp vector chevron."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._theme = "light"
        popup_view = QListView(self)
        popup_view.setFrameShape(QFrame.NoFrame)
        popup_view.setUniformItemSizes(True)
        popup_view.setSpacing(2)
        self.setView(popup_view)
        self.setMinimumHeight(38)
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(14)
        self.set_theme("light")

    def setEditable(self, editable: bool) -> None:
        super().setEditable(editable)
        edit = self.lineEdit()
        if edit is not None:
            edit.setTextMargins(0, 0, 24, 0)
        self.set_theme(self._theme)

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        p = get_palette(self._theme)
        view = self.view()
        pal = view.palette()
        pal.setColor(QPalette.Base, QColor(p["bg_elevated"]))
        pal.setColor(QPalette.Window, QColor(p["bg_elevated"]))
        pal.setColor(QPalette.Text, QColor(p["text_primary"]))
        pal.setColor(QPalette.WindowText, QColor(p["text_primary"]))
        pal.setColor(QPalette.Highlight, QColor(p["accent_soft"]))
        pal.setColor(QPalette.HighlightedText, QColor(p["accent_text"]))
        view.setPalette(pal)
        view.setAutoFillBackground(True)
        view.setStyleSheet(
            f"QListView {{ background: {p['bg_elevated']}; color: {p['text_primary']}; border: none; padding: 4px; outline: none; }}"
            f"QListView::item {{ min-height: 30px; padding: 5px 10px; border-radius: 6px; color: {p['text_primary']}; }}"
            f"QListView::item:hover {{ background: {p['bg_hover']}; color: {p['text_primary']}; }}"
            f"QListView::item:selected {{ background: {p['accent_soft']}; color: {p['accent_text']}; }}"
        )
        container = view.parentWidget()
        if container is not None and container is not self:
            container.setPalette(pal)
            container.setAutoFillBackground(True)
            container.setStyleSheet(
                f"background: {p['bg_elevated']}; border: 1px solid {p['border_strong']}; border-radius: 10px;"
            )
        edit = self.lineEdit()
        if edit is not None:
            edit.setStyleSheet(
                f"background: transparent; border: none; color: {p['text_primary']}; padding: 0px;"
            )
        self.update()

    def showPopup(self) -> None:
        self.set_theme(self._theme)
        super().showPopup()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = get_palette(self._theme)
        color = p["text_secondary"] if self.isEnabled() else p["text_muted"]
        chevron = render_icon_pixmap("chevron_down", color, size=14)
        if not chevron.isNull():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing, True)
            x = self.width() - 22.0
            y = (self.height() - 14.0) / 2.0
            painter.drawPixmap(QRectF(x, y, 14.0, 14.0), chevron, QRectF(chevron.rect()))
            painter.end()


class _SettingToggleRow(QFrame):
    """Full-width setting row pairing title/description with a right-aligned ToggleSwitch."""

    def __init__(
        self,
        title: str,
        description: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("SettingToggleRow")
        self.setCursor(Qt.PointingHandCursor)

        row = QHBoxLayout(self)
        row.setContentsMargins(14, 11, 14, 11)
        row.setSpacing(12)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("MetricSmall")
        self.title_label.setWordWrap(True)
        text_col.addWidget(self.title_label)
        if description:
            self.desc_label = QLabel(description, self)
            self.desc_label.setObjectName("Muted")
            self.desc_label.setWordWrap(True)
            text_col.addWidget(self.desc_label)
        else:
            self.desc_label = None

        self.switch = ToggleSwitch("", self)
        self.switch.setAccessibleName(title)
        row.addLayout(text_col, 1)
        row.addWidget(self.switch, 0, Qt.AlignVCenter)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            if self.switch.isEnabled():
                self.switch.click()
        super().mouseReleaseEvent(event)


class AiPage(QWidget):
    settingsSaved = Signal(dict)
    promptLibrarySaved = Signal(dict)
    testConnectionRequested = Signal(dict)
    scanModelsRequested = Signal(dict)
    simulateRequested = Signal(dict)
    scopeChanged = Signal(str)
    scopeResetRequested = Signal(str)
    memoryAddRequested = Signal(dict)
    memoryEditRequested = Signal(dict)
    memoryDeleteRequested = Signal(dict)
    memoryPinRequested = Signal(dict, bool)
    memorySourceRequested = Signal(dict)
    memoryForgetRequested = Signal(str)
    memberProfileSaveRequested = Signal(dict)
    memberProfileForgetRequested = Signal(str)
    memberTraitApproveRequested = Signal(str, str)
    memberTraitDeleteRequested = Signal(str, str)
    memberSourceRequested = Signal(dict)
    weaknessPhotoDeleteRequested = Signal(str)
    contextPreviewRequested = Signal()
    contextSettingsChanged = Signal(int, int)
    googleConfigureRequested = Signal(str, str, bool)
    alertOpenSourceRequested = Signal(dict)
    alertDismissRequested = Signal(dict)
    alertMarkAllReadRequested = Signal()
    alertRetryRequested = Signal(dict)
    archiveSearchRequested = Signal(str)
    archiveQuickSearchRequested = Signal(str)
    archiveSourceRequested = Signal(dict)
    archiveRebuildIndexRequested = Signal()
    archiveClearOcrRequested = Signal()
    stickerAddRequested = Signal()
    stickerCreateRequested = Signal()
    stickerEditRequested = Signal(dict)
    stickerZaloImportRequested = Signal()
    stickerDeleteRequested = Signal(str)
    stickerChanged = Signal(str, str, bool)
    featureSettingsChanged = Signal(dict)
    faceEnabledChanged = Signal(bool)
    faceThresholdChanged = Signal(float)
    faceAutoLabelChanged = Signal(bool)
    faceRefreshRequested = Signal()
    faceClusterRequested = Signal(int)
    faceLabelRequested = Signal(int, str, str)
    faceSuggestionRequested = Signal(str, bool)
    faceDeleteRequested = Signal(int)
    faceCropRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._theme = "light"
        self._loading = False
        self._dirty = False
        self._has_api_key = False
        self._masked_api_key = ""
        self._has_fallback_api_key = False
        self._masked_fallback_api_key = ""
        self._clear_api_key = False
        self._clear_fallback_api_key = False
        self._search_answer = ""
        self._search_results: list[dict[str, Any]] = []
        self._memory_items: list[dict[str, Any]] = []
        self._alert_items: list[dict[str, Any]] = []
        self._feature_defaults = AiSettings()
        self._simulation_attachments: list[str] = []
        self._simulation_remove_buttons: list[QPushButton] = []
        self._card_icon_labels: list[tuple[QLabel, str, bool]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # =====================================================================
        # Sticky Top Chrome (Header + Scope Bar + Main Segmented Tabs)
        # =====================================================================
        top_bar = QFrame(self)
        top_bar.setObjectName("AiTopBar")
        top_bar_outer = QVBoxLayout(top_bar)
        top_bar_outer.setContentsMargins(28, 16, 28, 14)
        top_bar_outer.setAlignment(Qt.AlignTop | Qt.AlignHCenter)

        top_container = QWidget(top_bar)
        top_container.setMaximumWidth(1040)
        top_container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        top_layout = QVBoxLayout(top_container)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(12)

        # Header row
        header_row = QHBoxLayout()
        header_row.setSpacing(12)

        self.hero_icon = QLabel(top_container)
        self.hero_icon.setObjectName("AiHeroIcon")
        self.hero_icon.setAlignment(Qt.AlignCenter)
        self.hero_icon.setFixedSize(42, 42)

        header_meta = QVBoxLayout()
        header_meta.setSpacing(2)
        self.title = QLabel("Trợ lý AI", top_container)
        self.title.setObjectName("PageTitle")
        self.subtitle = QLabel(
            "Quản lý mô hình AI, cú pháp kích hoạt, nhân cách, ký ức và tìm kiếm thông minh cho từng hội thoại.",
            top_container,
        )
        self.subtitle.setObjectName("Muted")
        self.subtitle.setWordWrap(True)
        self.subtitle.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        header_meta.addWidget(self.title)
        header_meta.addWidget(self.subtitle)

        header_actions = QHBoxLayout()
        header_actions.setSpacing(8)
        self.dirty_badge = make_badge_label("Chưa lưu", "BadgeWarning")
        self.dirty_badge.hide()
        self.status_badge = make_badge_label("Đang tắt", "BadgeNeutral")
        self.enabled_toggle_btn = QPushButton("AI toàn cục: TẮT", top_container)
        self.enabled_toggle_btn.setObjectName("AiTogglePill")
        self.enabled_toggle_btn.setCheckable(True)
        self.enabled_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.enabled_toggle_btn.toggled.connect(self._on_master_toggled)

        self.save_btn = QPushButton("Lưu cấu hình AI", top_container)
        self.save_btn.setObjectName("Primary")
        self.save_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.clicked.connect(self._emit_save)

        header_actions.addWidget(self.dirty_badge)
        header_actions.addWidget(self.status_badge)
        header_actions.addWidget(self.enabled_toggle_btn)
        header_actions.addWidget(self.save_btn)

        header_row.addWidget(self.hero_icon, 0, Qt.AlignTop)
        header_row.addLayout(header_meta, 1)
        header_row.addLayout(header_actions, 0)
        top_layout.addLayout(header_row)

        # Scope Context Bar
        self.scope_bar = QFrame(top_container)
        self.scope_bar.setObjectName("AiScopeBar")
        self.scope_bar.setProperty("scoped", "false")
        scope_row = QHBoxLayout(self.scope_bar)
        scope_row.setContentsMargins(12, 8, 12, 8)
        scope_row.setSpacing(10)

        self.scope_icon_label = QLabel(self.scope_bar)
        self.scope_icon_label.setFixedSize(16, 16)
        scope_label = QLabel("Phạm vi", self.scope_bar)
        scope_label.setObjectName("MetricSmall")
        self.scope_combo = _StyledComboBox(self.scope_bar)
        self.scope_combo.addItem("Mặc định toàn cục", "")
        self.scope_combo.setMinimumWidth(190)
        self.scope_combo.setMaximumWidth(280)
        self.scope_hint = QLabel("Áp dụng cho mọi hội thoại", self.scope_bar)
        self.scope_hint.setObjectName("Muted")
        self.scope_hint.setWordWrap(True)
        self.scope_hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.scope_combo.currentIndexChanged.connect(self._on_scope_combo_changed)

        self.scope_reset_btn = QPushButton("Đặt về mặc định", self.scope_bar)
        self.scope_reset_btn.setObjectName("SmallAction")
        self.scope_reset_btn.setCursor(Qt.PointingHandCursor)
        self.scope_reset_btn.clicked.connect(lambda: self.scopeResetRequested.emit(self.current_scope()))
        self.scope_reset_btn.hide()

        scope_row.addWidget(self.scope_icon_label)
        scope_row.addWidget(scope_label)
        scope_row.addWidget(self.scope_combo)
        scope_row.addWidget(self.scope_hint, 1)
        scope_row.addWidget(self.scope_reset_btn)
        top_layout.addWidget(self.scope_bar)

        # Primary Segmented Tab Bar
        tab_track = QFrame(top_container)
        tab_track.setObjectName("AiTabTrack")
        sub_nav_row = QHBoxLayout(tab_track)
        sub_nav_row.setContentsMargins(4, 4, 4, 4)
        sub_nav_row.setSpacing(4)
        self.sub_tab_group = QButtonGroup(self)
        self.sub_tab_group.setExclusive(True)
        self.sub_tab_buttons: list[QPushButton] = []
        self._sub_tab_meta = (
            ("Trợ lý", "cpu"),
            ("Ký ức", "brain"),
            ("Cảnh báo", "bell"),
            ("Sticker", "smile"),
            ("Tìm & Tệp", "search"),
            ("Nâng cao", "sliders"),
            ("Prompts", "terminal"),
        )
        for idx, (label, _icon) in enumerate(self._sub_tab_meta):
            btn = QPushButton(label, tab_track)
            btn.setObjectName("AiSubTab")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setIconSize(QSize(15, 15))
            if idx == 0:
                btn.setChecked(True)
            self.sub_tab_group.addButton(btn, idx)
            self.sub_tab_buttons.append(btn)
            sub_nav_row.addWidget(btn)
        sub_nav_row.addStretch(1)
        top_layout.addWidget(tab_track)

        top_bar_outer.addWidget(top_container)
        root.addWidget(top_bar)

        # =====================================================================
        # Main Centered Viewport Host (Zero Nested ScrollAreas!)
        # =====================================================================
        body_host = QWidget(self)
        body_host.setObjectName("PageContainer")
        body_outer = QVBoxLayout(body_host)
        body_outer.setContentsMargins(28, 18, 28, 20)
        body_outer.setAlignment(Qt.AlignHCenter)

        body_container = QWidget(body_host)
        body_container.setMaximumWidth(1040)
        body_container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        body_container_layout = QVBoxLayout(body_container)
        body_container_layout.setContentsMargins(0, 0, 0, 0)
        body_container_layout.setSpacing(0)

        self.sub_stack = QStackedWidget(body_container)
        self.sub_tab_group.idClicked.connect(self.sub_stack.setCurrentIndex)
        self.sub_tab_group.idClicked.connect(lambda _idx: self._refresh_tab_icons())
        body_container_layout.addWidget(self.sub_stack, 1)
        body_outer.addWidget(body_container, 1)
        root.addWidget(body_host, 1)

        # Feature Panels (Tabs 1, 2, 3)
        self.memory_panel = MemoryPanel(self)
        self.alert_panel = AlertPanel(self)
        self.sticker_panel = StickerPanel(self)
        self.search_panel = ArchiveSearchPanel(self)
        self.face_page = FacePage(self)
        self.face_page.enabledChanged.connect(self.faceEnabledChanged.emit)
        self.face_page.thresholdChanged.connect(self.faceThresholdChanged.emit)
        self.face_page.autoLabelChanged.connect(self.faceAutoLabelChanged.emit)
        self.face_page.refreshRequested.connect(self.faceRefreshRequested.emit)
        self.face_page.clusterRequested.connect(self.faceClusterRequested.emit)
        self.face_page.labelRequested.connect(self.faceLabelRequested.emit)
        self.face_page.suggestionRequested.connect(self.faceSuggestionRequested.emit)
        self.face_page.deleteRequested.connect(self.faceDeleteRequested.emit)
        self.face_page.cropRequested.connect(self.faceCropRequested.emit)
        self.memory_panel.addRequested.connect(self.memoryAddRequested.emit)
        self.memory_panel.editRequested.connect(self.memoryEditRequested.emit)
        self.memory_panel.deleteRequested.connect(self.memoryDeleteRequested.emit)
        self.memory_panel.pinRequested.connect(self.memoryPinRequested.emit)
        self.memory_panel.viewSourceRequested.connect(self.memorySourceRequested.emit)
        self.memory_panel.forgetScopeRequested.connect(self.memoryForgetRequested.emit)
        self.memory_panel.autoLearnToggled.connect(
            lambda value: self._set_feature_setting("memory_auto_learn", value)
        )
        self.memory_panel.memberMemoryToggled.connect(
            lambda value: self._set_feature_setting("memory_group_member_replies", value)
        )
        self.memory_panel.aiEditToggled.connect(
            lambda value: self._set_feature_setting("memory_ai_edit_enabled", value)
        )
        self.memory_panel.memberProfileSaveRequested.connect(self.memberProfileSaveRequested.emit)
        self.memory_panel.memberProfileForgetRequested.connect(self.memberProfileForgetRequested.emit)
        self.memory_panel.memberTraitApproveRequested.connect(self.memberTraitApproveRequested.emit)
        self.memory_panel.memberTraitDeleteRequested.connect(self.memberTraitDeleteRequested.emit)
        self.memory_panel.memberSourceRequested.connect(self.memberSourceRequested.emit)
        self.memory_panel.weaknessPhotoDeleteRequested.connect(self.weaknessPhotoDeleteRequested.emit)
        self.memory_panel.contextPreviewRequested.connect(
            lambda: self.contextPreviewRequested.emit()
        )
        self.memory_panel.contextCompressionToggled.connect(
            lambda value: self._set_feature_setting("context_compression_enabled", value)
        )
        self.memory_panel.contextSettingsChanged.connect(self.contextSettingsChanged.emit)
        self.memory_panel.googleSearchToggled.connect(
            lambda value: self._set_feature_setting("google_search_enabled", value)
        )
        self.memory_panel.googleConfigureRequested.connect(self.googleConfigureRequested.emit)
        self.alert_panel.openSourceRequested.connect(self.alertOpenSourceRequested.emit)
        self.alert_panel.dismissRequested.connect(self.alertDismissRequested.emit)
        self.alert_panel.markAllReadRequested.connect(self.alertMarkAllReadRequested.emit)
        self.alert_panel.retryRequested.connect(self.alertRetryRequested.emit)
        self.alert_panel.windowsNotificationsToggled.connect(
            lambda value: self._set_feature_setting("alerts_windows_notifications", value)
        )
        self.alert_panel.aiClassificationToggled.connect(
            lambda value: self._set_feature_setting("alerts_ai_classification", value)
        )
        self.sticker_panel.addRequested.connect(self.stickerAddRequested.emit)
        self.sticker_panel.createRequested.connect(self.stickerCreateRequested.emit)
        self.sticker_panel.editRequested.connect(self.stickerEditRequested.emit)
        self.sticker_panel.zaloImportRequested.connect(self.stickerZaloImportRequested.emit)
        self.sticker_panel.deleteRequested.connect(self.stickerDeleteRequested.emit)
        self.sticker_panel.stickerChanged.connect(self.stickerChanged.emit)
        self.sticker_panel.settingsChanged.connect(self.featureSettingsChanged.emit)
        self.search_panel.searchRequested.connect(self.archiveSearchRequested.emit)
        self.search_panel.quickSearchRequested.connect(self.archiveQuickSearchRequested.emit)
        self.search_panel.openSourceRequested.connect(self.archiveSourceRequested.emit)
        self.search_panel.rebuildIndexRequested.connect(self.archiveRebuildIndexRequested.emit)
        self.search_panel.clearOcrRequested.connect(self.archiveClearOcrRequested.emit)
        self.search_panel.ocrToggled.connect(
            lambda value: self._set_feature_setting("media_auto_ocr", value)
        )
        self.search_panel.cloudVisionToggled.connect(
            lambda value: self._set_feature_setting("allow_cloud_vision", value)
        )

        # =====================================================================
        # Tab 0: Trợ lý (Clean 4-Section Underline Sub-Navigation)
        # =====================================================================
        assistant_page = QWidget(self)
        assistant_layout = QVBoxLayout(assistant_page)
        assistant_layout.setContentsMargins(0, 0, 0, 0)
        assistant_layout.setSpacing(14)

        inner_tab_bar = QFrame(assistant_page)
        inner_tab_bar.setObjectName("AiInnerTabBar")
        inner_tab_row = QHBoxLayout(inner_tab_bar)
        inner_tab_row.setContentsMargins(0, 0, 0, 0)
        inner_tab_row.setSpacing(6)
        self.assistant_tab_group = QButtonGroup(self)
        self.assistant_tab_group.setExclusive(True)
        self.assistant_tab_buttons: list[QPushButton] = []
        self._assistant_tab_meta = (
            ("Mô hình & API", "cpu"),
            ("Lệnh & Phản hồi", "terminal"),
            ("Nhân cách & Tri thức", "ai"),
            ("Thử nghiệm AI", "play"),
            ("Khuôn mặt", "scan"),
        )
        for idx, (label, _icon) in enumerate(self._assistant_tab_meta):
            btn = QPushButton(label, inner_tab_bar)
            btn.setObjectName("AiInnerTab")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setIconSize(QSize(14, 14))
            if idx == 0:
                btn.setChecked(True)
            self.assistant_tab_group.addButton(btn, idx)
            self.assistant_tab_buttons.append(btn)
            inner_tab_row.addWidget(btn)
        inner_tab_row.addStretch(1)
        assistant_layout.addWidget(inner_tab_bar)

        self.assistant_stack = QStackedWidget(assistant_page)
        self.assistant_tab_group.idClicked.connect(self.assistant_stack.setCurrentIndex)
        self.assistant_tab_group.idClicked.connect(lambda _idx: self._refresh_tab_icons())
        assistant_layout.addWidget(self.assistant_stack, 1)

        # ---------------------------------------------------------------------
        # Sub-view 0.0: Engine & API
        # ---------------------------------------------------------------------
        engine_page = QWidget()
        engine_layout = QVBoxLayout(engine_page)
        engine_layout.setContentsMargins(0, 0, 4, 12)
        engine_layout.setSpacing(14)

        # Live Engine Summary Chips
        summary_strip = QHBoxLayout()
        summary_strip.setSpacing(8)
        self.summary_provider_chip = QLabel("Nhà cung cấp: Gemini", engine_page)
        self.summary_provider_chip.setObjectName("SummaryChipAccent")
        self.summary_model_chip = QLabel("Model: gemini-2.5-flash", engine_page)
        self.summary_model_chip.setObjectName("SummaryChip")
        self.summary_key_chip = QLabel("Khóa: Chưa có", engine_page)
        self.summary_key_chip.setObjectName("SummaryChip")
        self.summary_fb_chip = QLabel("Dự phòng: Tắt", engine_page)
        self.summary_fb_chip.setObjectName("SummaryChip")
        for chip in (
            self.summary_provider_chip,
            self.summary_model_chip,
            self.summary_key_chip,
            self.summary_fb_chip,
        ):
            summary_strip.addWidget(chip)
        summary_strip.addStretch(1)
        engine_layout.addLayout(summary_strip)

        # Primary Provider Card
        primary_card = QFrame(engine_page)
        primary_card.setObjectName("Card")
        primary_layout = QVBoxLayout(primary_card)
        primary_layout.setContentsMargins(20, 18, 20, 18)
        primary_layout.setSpacing(14)

        self.primary_ping_badge = make_badge_label("Chưa kiểm tra", "BadgeNeutral")
        primary_layout.addLayout(
            self._card_header(
                "Nhà cung cấp & Model chính",
                "Chọn nhà cung cấp LLM, model thực thi và khóa API được mã hóa cục bộ.",
                "cpu",
                trailing=self.primary_ping_badge,
                accent=True,
                parent=primary_card,
            )
        )

        p_grid = QGridLayout()
        p_grid.setHorizontalSpacing(14)
        p_grid.setVerticalSpacing(6)
        p_grid.setColumnStretch(0, 1)
        p_grid.setColumnStretch(1, 1)
        p_grid.addWidget(self._field_label("Nhà cung cấp"), 0, 0)
        p_grid.addWidget(self._field_label("Model thực thi"), 0, 1)

        self.provider_combo = _StyledComboBox(primary_card)
        for key, label in PROVIDER_LABELS.items():
            self.provider_combo.addItem(label, key)
        self.provider_combo.currentIndexChanged.connect(self._on_primary_provider_changed)

        self.model_combo = _StyledComboBox(primary_card)
        self.model_combo.setEditable(True)
        self.model_combo.setInsertPolicy(QComboBox.NoInsert)
        self.model_combo.currentTextChanged.connect(self._on_engine_field_edited)

        p_grid.addWidget(self.provider_combo, 1, 0)
        p_grid.addWidget(self.model_combo, 1, 1)
        primary_layout.addLayout(p_grid)

        key_box = QFrame(primary_card)
        key_box.setObjectName("SubCard")
        key_box_layout = QVBoxLayout(key_box)
        key_box_layout.setContentsMargins(14, 12, 14, 12)
        key_box_layout.setSpacing(8)

        key_head = QHBoxLayout()
        key_head.setSpacing(8)
        key_head.addWidget(self._field_label("API Key"))
        sec_chip = QLabel("DPAPI + AES-256-GCM", key_box)
        sec_chip.setObjectName("SecurityChip")
        key_head.addWidget(sec_chip)
        key_head.addStretch(1)
        self.api_key_status_label = QLabel("Chưa có API Key", key_box)
        self.api_key_status_label.setObjectName("Muted")
        key_head.addWidget(self.api_key_status_label)
        key_box_layout.addLayout(key_head)

        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        self.api_key_input = QLineEdit(key_box)
        self.api_key_input.setEchoMode(QLineEdit.Password)
        self.api_key_input.setPlaceholderText("Nhập API Key mới (để trống để giữ nguyên key đã lưu)…")
        self.api_key_input.textChanged.connect(self._on_primary_key_edited)

        self.toggle_key_btn = QPushButton("Hiện", key_box)
        self.toggle_key_btn.setObjectName("SmallAction")
        self.toggle_key_btn.setCheckable(True)
        self.toggle_key_btn.setCursor(Qt.PointingHandCursor)
        self.toggle_key_btn.toggled.connect(
            lambda checked: self._toggle_password(self.api_key_input, self.toggle_key_btn, checked)
        )

        self.clear_key_btn = QPushButton("Xóa key", key_box)
        self.clear_key_btn.setObjectName("SmallAction")
        self.clear_key_btn.setCursor(Qt.PointingHandCursor)
        self.clear_key_btn.clicked.connect(self._on_clear_primary_key)

        key_row.addWidget(self.api_key_input, 1)
        key_row.addWidget(self.toggle_key_btn)
        key_row.addWidget(self.clear_key_btn)
        key_box_layout.addLayout(key_row)
        primary_layout.addWidget(key_box)

        url_col = QVBoxLayout()
        url_col.setSpacing(5)
        url_col.addWidget(self._field_label("Base URL tùy chỉnh (tùy chọn cho Proxy / Ollama)"))
        self.base_url_input = QLineEdit(primary_card)
        self.base_url_input.setPlaceholderText("Để trống để dùng endpoint mặc định của nhà cung cấp")
        self.base_url_input.textChanged.connect(self._on_engine_field_edited)
        url_col.addWidget(self.base_url_input)
        primary_layout.addLayout(url_col)

        p_divider = QFrame(primary_card)
        p_divider.setObjectName("Divider")
        primary_layout.addWidget(p_divider)

        p_btn_row = QHBoxLayout()
        p_btn_row.setSpacing(8)
        p_btn_hint = QLabel("Quét model để cập nhật danh sách mới nhất trực tiếp từ API nhà cung cấp.", primary_card)
        p_btn_hint.setObjectName("Muted")
        p_btn_hint.setWordWrap(True)
        self.scan_primary_btn = QPushButton("Quét Model", primary_card)
        self.scan_primary_btn.setCursor(Qt.PointingHandCursor)
        self.scan_primary_btn.clicked.connect(lambda: self._emit_scan(is_fallback=False))
        self.ping_primary_btn = QPushButton("Test kết nối", primary_card)
        self.ping_primary_btn.setObjectName("PillAction")
        self.ping_primary_btn.setCursor(Qt.PointingHandCursor)
        self.ping_primary_btn.clicked.connect(lambda: self._emit_ping(is_fallback=False))
        p_btn_row.addWidget(p_btn_hint, 1)
        p_btn_row.addWidget(self.scan_primary_btn)
        p_btn_row.addWidget(self.ping_primary_btn)
        primary_layout.addLayout(p_btn_row)
        engine_layout.addWidget(primary_card)

        # Observer Model Card (Shadow Profiler)
        observer_card = QFrame(engine_page)
        observer_card.setObjectName("Card")
        observer_layout = QVBoxLayout(observer_card)
        observer_layout.setContentsMargins(20, 16, 20, 16)
        observer_layout.setSpacing(12)

        self.shadow_model_badge = make_badge_label("Tự động", "BadgeNeutral")
        observer_layout.addLayout(
            self._card_header(
                "Model quan sát ngầm (Shadow Profiler)",
                "Observer đọc lô tin sạch mỗi 50 tin / 15 phút để cập nhật hồ sơ thành viên. Không đổi model trả lời của @Rem.",
                "eye",
                trailing=self.shadow_model_badge,
                parent=observer_card,
            )
        )

        observer_grid = QGridLayout()
        observer_grid.setHorizontalSpacing(14)
        observer_grid.setVerticalSpacing(6)
        observer_grid.setColumnStretch(0, 1)
        observer_grid.setColumnStretch(1, 1)
        observer_grid.addWidget(self._field_label("Nhà cung cấp cho Observer"), 0, 0)
        observer_grid.addWidget(self._field_label("Model dùng để quan sát"), 0, 1)

        self.shadow_provider_combo = _StyledComboBox(observer_card)
        self.shadow_provider_combo.addItem("Theo model chính", "")
        for key, label in PROVIDER_LABELS.items():
            self.shadow_provider_combo.addItem(label, key)
        self.shadow_provider_combo.setAccessibleName("Nhà cung cấp API cho Observer")
        self.shadow_provider_combo.currentIndexChanged.connect(self._on_shadow_provider_changed)

        self.shadow_model_combo = _StyledComboBox(observer_card)
        self.shadow_model_combo.setEditable(True)
        self.shadow_model_combo.setInsertPolicy(QComboBox.NoInsert)
        self.shadow_model_combo.setAccessibleName("Model quan sát ngầm (Shadow Profiler)")
        self.shadow_model_combo.setToolTip(
            "Chọn 'Tự động' để dùng model nhẹ của provider đã chọn, hoặc gõ model riêng cho Observer."
        )
        self.shadow_model_combo.currentTextChanged.connect(self._on_shadow_model_changed)

        observer_grid.addWidget(self.shadow_provider_combo, 1, 0)
        observer_grid.addWidget(self.shadow_model_combo, 1, 1)
        observer_layout.addLayout(observer_grid)

        self.shadow_base_url_input = QLineEdit(observer_card)
        self.shadow_base_url_input.setPlaceholderText("Để trống để dùng endpoint mặc định của provider")
        self.shadow_base_url_input.textChanged.connect(self._on_shadow_endpoint_edited)
        observer_layout.addWidget(self.shadow_base_url_input)

        shadow_key_box = QFrame(observer_card)
        shadow_key_box.setObjectName("SubCard")
        shadow_key_layout = QVBoxLayout(shadow_key_box)
        shadow_key_layout.setContentsMargins(14, 12, 14, 12)
        shadow_key_layout.setSpacing(8)

        shadow_key_head = QHBoxLayout()
        shadow_key_head.addWidget(self._field_label("API key riêng cho Observer"))
        shadow_key_head.addStretch(1)
        self.shadow_key_status_label = QLabel("Chưa có key riêng", shadow_key_box)
        self.shadow_key_status_label.setObjectName("Muted")
        shadow_key_head.addWidget(self.shadow_key_status_label)
        shadow_key_layout.addLayout(shadow_key_head)

        shadow_key_row = QHBoxLayout()
        shadow_key_row.setSpacing(8)
        self.shadow_key_input = QLineEdit(shadow_key_box)
        self.shadow_key_input.setEchoMode(QLineEdit.Password)
        self.shadow_key_input.setPlaceholderText(
            "Nhập API key riêng (để trống để dùng key model chính khi cùng endpoint)…"
        )
        self.shadow_key_input.textChanged.connect(self._on_shadow_key_edited)

        self.shadow_toggle_key_btn = QPushButton("Hiện", shadow_key_box)
        self.shadow_toggle_key_btn.setObjectName("SmallAction")
        self.shadow_toggle_key_btn.setCheckable(True)
        self.shadow_toggle_key_btn.setCursor(Qt.PointingHandCursor)
        self.shadow_toggle_key_btn.toggled.connect(
            lambda checked: self._toggle_password(
                self.shadow_key_input, self.shadow_toggle_key_btn, checked
            )
        )

        self.shadow_clear_key_btn = QPushButton("Xóa key", shadow_key_box)
        self.shadow_clear_key_btn.setObjectName("SmallAction")
        self.shadow_clear_key_btn.setCursor(Qt.PointingHandCursor)
        self.shadow_clear_key_btn.clicked.connect(self._on_clear_shadow_key)

        shadow_key_row.addWidget(self.shadow_key_input, 1)
        shadow_key_row.addWidget(self.shadow_toggle_key_btn)
        shadow_key_row.addWidget(self.shadow_clear_key_btn)
        shadow_key_layout.addLayout(shadow_key_row)
        observer_layout.addWidget(shadow_key_box)

        observer_footer = QHBoxLayout()
        observer_footer.setSpacing(8)
        self.shadow_model_hint = QLabel("", observer_card)
        self.shadow_model_hint.setObjectName("Muted")
        self.shadow_model_hint.setWordWrap(True)
        observer_footer.addWidget(self.shadow_model_hint, 1)
        self.shadow_auto_btn = QPushButton("Về tự động", observer_card)
        self.shadow_auto_btn.setObjectName("SmallAction")
        self.shadow_auto_btn.setCursor(Qt.PointingHandCursor)
        self.shadow_auto_btn.setToolTip(
            "Bỏ model riêng và để Observer tự chọn model nhẹ của provider đã chọn."
        )
        self.shadow_auto_btn.clicked.connect(self._on_reset_shadow_model)
        observer_footer.addWidget(self.shadow_auto_btn, 0, Qt.AlignBottom)
        observer_layout.addLayout(observer_footer)

        self._populate_shadow_models(self._effective_shadow_provider())
        self.shadow_base_url_input.setPlaceholderText(self._shadow_base_url_placeholder())
        self._update_shadow_key_status()
        engine_layout.addWidget(observer_card)

        # Fallback Card (Collapsible)
        fallback_card = QFrame(engine_page)
        fallback_card.setObjectName("Card")
        fallback_layout = QVBoxLayout(fallback_card)
        fallback_layout.setContentsMargins(20, 16, 20, 16)
        fallback_layout.setSpacing(12)

        fb_head = QHBoxLayout()
        fb_head.setSpacing(10)
        fb_icon = self._make_card_icon("layers", fallback_card, accent=False)
        fb_meta = QVBoxLayout()
        fb_meta.setSpacing(2)
        fb_title = QLabel("Mô hình dự phòng tự động (Auto-Fallback)", fallback_card)
        fb_title.setObjectName("SectionTitle")
        fb_hint = QLabel(
            "Khi model chính gặp lỗi 429 (hết quota), lỗi mạng hoặc timeout, hệ thống tự chuyển sang model dự phòng.",
            fallback_card,
        )
        fb_hint.setObjectName("Muted")
        fb_hint.setWordWrap(True)
        fb_meta.addWidget(fb_title)
        fb_meta.addWidget(fb_hint)

        self.fallback_ping_badge = make_badge_label("Tắt", "BadgeNeutral")
        self.fallback_enabled_check = ToggleSwitch("", fallback_card)
        self.fallback_enabled_check.setAccessibleName("Bật mô hình dự phòng tự động (Auto-Fallback)")
        self.fallback_enabled_check.toggled.connect(self._on_fallback_toggled)

        fb_head.addWidget(fb_icon, 0, Qt.AlignTop)
        fb_head.addLayout(fb_meta, 1)
        fb_head.addWidget(self.fallback_ping_badge)
        fb_head.addWidget(self.fallback_enabled_check)
        fallback_layout.addLayout(fb_head)

        self.fallback_body = QWidget(fallback_card)
        fb_body_layout = QVBoxLayout(self.fallback_body)
        fb_body_layout.setContentsMargins(0, 4, 0, 0)
        fb_body_layout.setSpacing(12)

        fb_divider = QFrame(self.fallback_body)
        fb_divider.setObjectName("Divider")
        fb_body_layout.addWidget(fb_divider)

        fb_grid = QGridLayout()
        fb_grid.setHorizontalSpacing(14)
        fb_grid.setVerticalSpacing(6)
        fb_grid.setColumnStretch(0, 1)
        fb_grid.setColumnStretch(1, 1)
        fb_grid.addWidget(self._field_label("Nhà cung cấp dự phòng"), 0, 0)
        fb_grid.addWidget(self._field_label("Model dự phòng"), 0, 1)

        self.fb_provider_combo = _StyledComboBox(self.fallback_body)
        for key, label in PROVIDER_LABELS.items():
            self.fb_provider_combo.addItem(label, key)
        self.fb_provider_combo.currentIndexChanged.connect(self._on_fb_provider_changed)

        self.fb_model_combo = _StyledComboBox(self.fallback_body)
        self.fb_model_combo.setEditable(True)
        self.fb_model_combo.setInsertPolicy(QComboBox.NoInsert)
        self.fb_model_combo.currentTextChanged.connect(self._on_engine_field_edited)

        fb_grid.addWidget(self.fb_provider_combo, 1, 0)
        fb_grid.addWidget(self.fb_model_combo, 1, 1)
        fb_body_layout.addLayout(fb_grid)

        fb_key_box = QFrame(self.fallback_body)
        fb_key_box.setObjectName("SubCard")
        fb_key_box_layout = QVBoxLayout(fb_key_box)
        fb_key_box_layout.setContentsMargins(14, 12, 14, 12)
        fb_key_box_layout.setSpacing(8)

        fb_key_head = QHBoxLayout()
        fb_key_head.addWidget(self._field_label("API Key dự phòng (tùy chọn nếu dùng chung nhà cung cấp)"))
        fb_key_head.addStretch(1)
        self.fb_key_status_label = QLabel("Chưa có key dự phòng", fb_key_box)
        self.fb_key_status_label.setObjectName("Muted")
        fb_key_head.addWidget(self.fb_key_status_label)
        fb_key_box_layout.addLayout(fb_key_head)

        fb_key_row = QHBoxLayout()
        fb_key_row.setSpacing(8)
        self.fb_key_input = QLineEdit(fb_key_box)
        self.fb_key_input.setEchoMode(QLineEdit.Password)
        self.fb_key_input.setPlaceholderText("Nhập API Key dự phòng…")
        self.fb_key_input.textChanged.connect(self._on_fallback_key_edited)

        self.fb_toggle_key_btn = QPushButton("Hiện", fb_key_box)
        self.fb_toggle_key_btn.setObjectName("SmallAction")
        self.fb_toggle_key_btn.setCheckable(True)
        self.fb_toggle_key_btn.setCursor(Qt.PointingHandCursor)
        self.fb_toggle_key_btn.toggled.connect(
            lambda checked: self._toggle_password(self.fb_key_input, self.fb_toggle_key_btn, checked)
        )

        self.fb_clear_key_btn = QPushButton("Xóa key", fb_key_box)
        self.fb_clear_key_btn.setObjectName("SmallAction")
        self.fb_clear_key_btn.setCursor(Qt.PointingHandCursor)
        self.fb_clear_key_btn.clicked.connect(self._on_clear_fallback_key)

        fb_key_row.addWidget(self.fb_key_input, 1)
        fb_key_row.addWidget(self.fb_toggle_key_btn)
        fb_key_row.addWidget(self.fb_clear_key_btn)
        fb_key_box_layout.addLayout(fb_key_row)
        fb_body_layout.addWidget(fb_key_box)

        fb_url_col = QVBoxLayout()
        fb_url_col.setSpacing(5)
        fb_url_col.addWidget(self._field_label("Base URL dự phòng (tùy chọn)"))
        self.fb_base_url_input = QLineEdit(self.fallback_body)
        self.fb_base_url_input.setPlaceholderText("Để trống để dùng endpoint mặc định")
        self.fb_base_url_input.textChanged.connect(self._on_engine_field_edited)
        fb_url_col.addWidget(self.fb_base_url_input)
        fb_body_layout.addLayout(fb_url_col)

        fb_btn_row = QHBoxLayout()
        fb_btn_row.addStretch(1)
        self.scan_fb_btn = QPushButton("Quét Model", self.fallback_body)
        self.scan_fb_btn.setCursor(Qt.PointingHandCursor)
        self.scan_fb_btn.clicked.connect(lambda: self._emit_scan(is_fallback=True))
        self.ping_fb_btn = QPushButton("Test kết nối dự phòng", self.fallback_body)
        self.ping_fb_btn.setObjectName("PillAction")
        self.ping_fb_btn.setCursor(Qt.PointingHandCursor)
        self.ping_fb_btn.clicked.connect(lambda: self._emit_ping(is_fallback=True))
        fb_btn_row.addWidget(self.scan_fb_btn)
        fb_btn_row.addWidget(self.ping_fb_btn)
        fb_body_layout.addLayout(fb_btn_row)

        fallback_layout.addWidget(self.fallback_body)
        engine_layout.addWidget(fallback_card)
        engine_layout.addStretch(1)

        # ---------------------------------------------------------------------
        # Sub-view 0.1: Commands & Inference Behavior
        # ---------------------------------------------------------------------
        behavior_page = QWidget()
        behavior_layout = QVBoxLayout(behavior_page)
        behavior_layout.setContentsMargins(0, 0, 4, 12)
        behavior_layout.setSpacing(14)

        cmd_card = QFrame(behavior_page)
        cmd_card.setObjectName("Card")
        cmd_layout = QVBoxLayout(cmd_card)
        cmd_layout.setContentsMargins(20, 18, 20, 18)
        cmd_layout.setSpacing(12)

        cmd_layout.addLayout(
            self._card_header(
                "Cú pháp lệnh kích hoạt AI",
                "Trong các hội thoại đã bật AI, bot chỉ trả lời khi tin nhắn bắt đầu bằng một trong các tiền tố dưới đây.",
                "terminal",
                accent=True,
                parent=cmd_card,
            )
        )

        self.commands_input = QLineEdit(cmd_card)
        self.commands_input.setPlaceholderText("/hỏi, /ask")
        self.commands_input.textChanged.connect(self._on_commands_changed)
        cmd_layout.addWidget(self.commands_input)

        chips_row = QHBoxLayout()
        chips_row.setSpacing(6)
        chips_label = QLabel("Thêm nhanh:", cmd_card)
        chips_label.setObjectName("Muted")
        chips_row.addWidget(chips_label)
        for sample_cmd in ("/hỏi", "/ask", "/ai", "/bot"):
            chip = QPushButton(f"+ {sample_cmd}", cmd_card)
            chip.setObjectName("FilterPill")
            chip.setCursor(Qt.PointingHandCursor)
            chip.clicked.connect(lambda _c=False, cmd=sample_cmd: self._append_command_chip(cmd))
            chips_row.addWidget(chip)
        chips_row.addStretch(1)
        cmd_layout.addLayout(chips_row)

        preview_box = QFrame(cmd_card)
        preview_box.setObjectName("SubCard")
        preview_box_layout = QVBoxLayout(preview_box)
        preview_box_layout.setContentsMargins(12, 10, 12, 10)
        preview_box_layout.setSpacing(8)
        self._command_chips_row = QHBoxLayout()
        self._command_chips_row.setSpacing(6)
        preview_box_layout.addLayout(self._command_chips_row)
        self.commands_preview_label = QLabel("", preview_box)
        self.commands_preview_label.setObjectName("Muted")
        self.commands_preview_label.setWordWrap(True)
        preview_box_layout.addWidget(self.commands_preview_label)
        cmd_layout.addWidget(preview_box)
        behavior_layout.addWidget(cmd_card)

        params_card = QFrame(behavior_page)
        params_card.setObjectName("Card")
        params_layout = QVBoxLayout(params_card)
        params_layout.setContentsMargins(20, 18, 20, 18)
        params_layout.setSpacing(14)

        params_layout.addLayout(
            self._card_header(
                "Tham số suy luận & Quy tắc phản hồi",
                "Tinh chỉnh mức độ sáng tạo, số lượng ngữ cảnh lịch sử và cách bot gửi tin trên Zalo.",
                "sliders",
                parent=params_card,
            )
        )

        params_grid = QHBoxLayout()
        params_grid.setSpacing(12)

        self.temperature_spin = QDoubleSpinBox(params_card)
        self.temperature_spin.setRange(0.0, 1.5)
        self.temperature_spin.setSingleStep(0.1)
        self.temperature_spin.setDecimals(2)
        self.temperature_spin.valueChanged.connect(lambda _v: self._mark_dirty())

        self.history_limit_spin = QSpinBox(params_card)
        self.history_limit_spin.setRange(0, 200)
        self.history_limit_spin.setSuffix(" tin")
        self.history_limit_spin.valueChanged.connect(lambda _v: self._mark_dirty())

        self.input_budget_combo = QComboBox(params_card)
        for preset_tokens in INPUT_TOKEN_PRESETS:
            self.input_budget_combo.addItem(f"{preset_tokens // 1000}K tokens", preset_tokens)
        self.input_budget_combo.currentIndexChanged.connect(lambda _i: self._mark_dirty())

        self.cooldown_spin = QSpinBox(params_card)
        self.cooldown_spin.setRange(0, 300)
        self.cooldown_spin.setSuffix(" giây")
        self.cooldown_spin.valueChanged.connect(lambda _v: self._mark_dirty())

        for title, control, hint in (
            ("Độ sáng tạo (Temperature)", self.temperature_spin, "0.0 chuẩn xác • 0.7 cân bằng"),
            ("Ngữ cảnh lịch sử", self.history_limit_spin, "Số tin gần nhất gửi kèm AI (tối đa 200)"),
            ("Giới hạn context (Tokens)", self.input_budget_combo, "Tối đa 100K tokens đầu vào"),
            ("Giãn cách chống spam", self.cooldown_spin, "Chờ tối thiểu giữa 2 lần trả lời"),
        ):
            tile = QFrame(params_card)
            tile.setObjectName("SubCard")
            tile_layout = QVBoxLayout(tile)
            tile_layout.setContentsMargins(12, 10, 12, 10)
            tile_layout.setSpacing(6)
            tile_layout.addWidget(self._field_label(title))
            control.setParent(tile)
            tile_layout.addWidget(control)
            hint_lbl = QLabel(hint, tile)
            hint_lbl.setObjectName("Muted")
            hint_lbl.setWordWrap(True)
            tile_layout.addWidget(hint_lbl)
            params_grid.addWidget(tile, 1)
        params_layout.addLayout(params_grid)

        thinking_grid = QHBoxLayout()
        thinking_grid.setSpacing(12)
        self.thinking_mode_combo = _StyledComboBox(params_card)
        self.thinking_mode_combo.addItem("Tự động theo model", "auto")
        self.thinking_mode_combo.addItem("Bật suy luận", "enabled")
        self.thinking_mode_combo.addItem("Tắt suy luận", "disabled")
        self.thinking_effort_combo = _StyledComboBox(params_card)
        for effort in THINKING_EFFORTS:
            self.thinking_effort_combo.addItem(THINKING_EFFORT_LABELS.get(effort, effort), effort)
        for title, control, hint in (
            ("Thinking mode", self.thinking_mode_combo, "Tự động giữ nguyên request hiện tại"),
            ("Think effort", self.thinking_effort_combo, "Mức suy luận khi được bật"),
        ):
            tile = QFrame(params_card)
            tile.setObjectName("SubCard")
            tile_layout = QVBoxLayout(tile)
            tile_layout.setContentsMargins(12, 10, 12, 10)
            tile_layout.setSpacing(6)
            tile_layout.addWidget(self._field_label(title))
            control.setParent(tile)
            tile_layout.addWidget(control)
            hint_lbl = QLabel(hint, tile)
            hint_lbl.setObjectName("Muted")
            hint_lbl.setWordWrap(True)
            tile_layout.addWidget(hint_lbl)
            thinking_grid.addWidget(tile, 1)
        self.thinking_mode_combo.currentIndexChanged.connect(lambda _i: self._on_thinking_changed())
        self.thinking_effort_combo.currentIndexChanged.connect(lambda _i: self._on_thinking_changed())
        params_layout.addLayout(thinking_grid)
        self.thinking_hint = QLabel("", params_card)
        self.thinking_hint.setObjectName("Muted")
        self.thinking_hint.setWordWrap(True)
        params_layout.addWidget(self.thinking_hint)
        self.budget_warning = QLabel("", params_card)
        self.budget_warning.setObjectName("Muted")
        self.budget_warning.setWordWrap(True)
        self.budget_warning.hide()
        params_layout.addWidget(self.budget_warning)
        self.input_budget_combo.currentIndexChanged.connect(lambda _i: self._update_budget_warning())

        toggles_col = QVBoxLayout()
        toggles_col.setSpacing(8)
        quote_row = _SettingToggleRow(
            "Trích dẫn (Quote) lại tin nhắn câu hỏi khi AI trả lời",
            "Giúp người xem dễ đối chiếu câu trả lời tương ứng với câu hỏi nào trong nhóm.",
            params_card,
        )
        sender_row = _SettingToggleRow(
            "Đính kèm tên người hỏi vào ngữ cảnh",
            "Khuyên bật cho nhóm chat để AI gọi đúng tên và phân biệt người đang hỏi.",
            params_card,
        )
        split_row = _SettingToggleRow(
            "Tự động tách câu trả lời dài (>1750 ký tự)",
            "Chia câu trả lời thành nhiều tin nhắn đánh số [1/N] phù hợp giới hạn Zalo.",
            params_card,
        )
        strip_thinking_row = _SettingToggleRow(
            "Lọc bỏ suy nghĩ nội bộ của AI (Thinking / Reasoning)",
            "Tự động ẩn nội dung <think>…</think> và reasoning_content khỏi câu trả lời (DeepSeek R1, QwQ, …).",
            params_card,
        )
        companion_mode_row = _SettingToggleRow(
            "Chế độ AI Companion (EQ cao, gom tin & giao thức action tags)",
            "Gom tin nhắn liên tiếp (1.5–2.8s), tự hủy lượt cũ khi có tin chen ngang, dùng hồ sơ persona & ký ức FTS5.",
            params_card,
        )
        companion_humanizer_row = _SettingToggleRow(
            "Nhịp gõ giống người thật (tách bong bóng '||' & độ trễ gõ)",
            "Tách nhiều ý theo dấu '||' và gửi lần lượt kèm độ trễ tự nhiên (0.6–2.2s).",
            params_card,
        )
        companion_shadow_row = _SettingToggleRow(
            "Học ngầm hồ sơ & ký ức sự kiện (Shadow Profiler)",
            "Chạy ngầm sau 50 tin sạch hoặc 15 phút im ắng để cập nhật hồ sơ tâm lý, thói quen & quan hệ.",
            params_card,
        )
        self.quote_reply_check = quote_row.switch
        self.include_sender_check = sender_row.switch
        self.split_long_check = split_row.switch
        self.strip_thinking_check = strip_thinking_row.switch
        self.companion_mode_check = companion_mode_row.switch
        self.companion_humanizer_check = companion_humanizer_row.switch
        self.companion_shadow_check = companion_shadow_row.switch
        for chk in (
            self.quote_reply_check,
            self.include_sender_check,
            self.split_long_check,
            self.strip_thinking_check,
            self.companion_mode_check,
            self.companion_humanizer_check,
            self.companion_shadow_check,
        ):
            chk.toggled.connect(lambda _v: self._mark_dirty())
        for row in (
            quote_row,
            sender_row,
            split_row,
            strip_thinking_row,
            companion_mode_row,
            companion_humanizer_row,
            companion_shadow_row,
        ):
            toggles_col.addWidget(row)
        params_layout.addLayout(toggles_col)

        behavior_layout.addWidget(params_card)
        behavior_layout.addStretch(1)

        # ---------------------------------------------------------------------
        # Sub-view 0.2: Persona & Knowledge
        # ---------------------------------------------------------------------
        persona_page = QWidget()
        persona_layout = QVBoxLayout(persona_page)
        persona_layout.setContentsMargins(0, 0, 4, 12)
        persona_layout.setSpacing(14)

        soul_card = QFrame(persona_page)
        soul_card.setObjectName("Card")
        soul_layout = QVBoxLayout(soul_card)
        soul_layout.setContentsMargins(20, 18, 20, 18)
        soul_layout.setSpacing(12)

        test_persona_btn = QPushButton("Thử trong Playground →", soul_card)
        test_persona_btn.setObjectName("SmallAction")
        test_persona_btn.setCursor(Qt.PointingHandCursor)
        test_persona_btn.clicked.connect(self._jump_to_playground)
        soul_layout.addLayout(
            self._card_header(
                "Giọng điệu & Nhân cách (System Prompt / SOUL)",
                "Định hình vai trò, cách xưng hô và phong cách phản hồi của trợ lý.",
                "ai",
                trailing=test_persona_btn,
                accent=True,
                parent=soul_card,
            )
        )

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        preset_label = QLabel("Mẫu nhanh:", soul_card)
        preset_label.setObjectName("Muted")
        preset_row.addWidget(preset_label)
        for preset_key, preset_label_text in (
            ("companion", "Bạn thân (EQ cao)"),
            ("friendly", "Thân thiện"),
            ("b2b", "Chuyên nghiệp"),
            ("support", "Kỹ thuật"),
            ("group", "Trợ lý nhóm"),
        ):
            pbtn = QPushButton(preset_label_text, soul_card)
            pbtn.setObjectName("FilterPill")
            pbtn.setCursor(Qt.PointingHandCursor)
            pbtn.clicked.connect(lambda _c=False, pk=preset_key: self.soul_edit.setPlainText(SOUL_PRESETS[pk]))
            preset_row.addWidget(pbtn)
        preset_row.addStretch(1)
        soul_layout.addLayout(preset_row)

        self.soul_edit = QPlainTextEdit(soul_card)
        self.soul_edit.setObjectName("AiPromptEdit")
        self.soul_edit.setMinimumHeight(115)
        self.soul_edit.setPlaceholderText("Mô tả vai trò, giọng điệu và cách xưng hô của AI…")
        soul_layout.addWidget(self.soul_edit)
        self.soul_count_label = QLabel("0 ký tự", soul_card)
        self.soul_count_label.setObjectName("Muted")
        self.soul_count_label.setAlignment(Qt.AlignRight)
        soul_layout.addWidget(self.soul_count_label)
        persona_layout.addWidget(soul_card)

        knowledge_card = QFrame(persona_page)
        knowledge_card.setObjectName("Card")
        knowledge_layout = QVBoxLayout(knowledge_card)
        knowledge_layout.setContentsMargins(20, 18, 20, 18)
        knowledge_layout.setSpacing(12)

        knowledge_layout.addLayout(
            self._card_header(
                "Tri thức cố định & Ranh giới",
                "Tài liệu nền và các nguyên tắc an toàn luôn được đính kèm trong prompt hệ thống.",
                "lock",
                parent=knowledge_card,
            )
        )

        mem_head = QHBoxLayout()
        mem_head.addWidget(self._field_label("Tri thức bổ sung / Bảng giá / FAQ (MEMORY)"))
        mem_head.addStretch(1)
        self.memory_count_label = QLabel("0 ký tự", knowledge_card)
        self.memory_count_label.setObjectName("Muted")
        mem_head.addWidget(self.memory_count_label)
        knowledge_layout.addLayout(mem_head)

        self.memory_edit = QPlainTextEdit(knowledge_card)
        self.memory_edit.setObjectName("AiPromptEdit")
        self.memory_edit.setMinimumHeight(110)
        self.memory_edit.setPlaceholderText("Dán thông tin sản phẩm, ghi chú, tài liệu tham khảo để AI dựa vào trả lời…")
        knowledge_layout.addWidget(self.memory_edit)

        scope_head = QHBoxLayout()
        scope_head.addWidget(self._field_label("Quy tắc & Ranh giới (SCOPE)"))
        scope_head.addStretch(1)
        self.scope_count_label = QLabel("0 ký tự", knowledge_card)
        self.scope_count_label.setObjectName("Muted")
        scope_head.addWidget(self.scope_count_label)
        knowledge_layout.addLayout(scope_head)

        self.scope_edit = QPlainTextEdit(knowledge_card)
        self.scope_edit.setObjectName("AiPromptEdit")
        self.scope_edit.setMinimumHeight(90)
        self.scope_edit.setPlaceholderText("Những điều AI không được phép làm hoặc giới hạn độ dài…")
        knowledge_layout.addWidget(self.scope_edit)

        self.soul_edit.textChanged.connect(self._on_prompt_edited)
        self.memory_edit.textChanged.connect(self._on_prompt_edited)
        self.scope_edit.textChanged.connect(self._on_prompt_edited)

        persona_layout.addWidget(knowledge_card)
        persona_layout.addStretch(1)

        # ---------------------------------------------------------------------
        # Sub-view 0.3: Simulator Playground
        # ---------------------------------------------------------------------
        sim_page = QWidget()
        sim_layout = QVBoxLayout(sim_page)
        sim_layout.setContentsMargins(0, 0, 4, 12)
        sim_layout.setSpacing(14)

        sim_card = QFrame(sim_page)
        sim_card.setObjectName("Card")
        sim_card_layout = QVBoxLayout(sim_card)
        sim_card_layout.setContentsMargins(20, 18, 20, 18)
        sim_card_layout.setSpacing(12)

        self.sim_clear_btn = QPushButton("Xóa lịch sử thử", sim_card)
        self.sim_clear_btn.setObjectName("SmallAction")
        self.sim_clear_btn.setCursor(Qt.PointingHandCursor)
        self.sim_clear_btn.clicked.connect(lambda: self.sim_log.clear())
        sim_card_layout.addLayout(
            self._card_header(
                "Thử nghiệm phản hồi AI",
                "Kiểm tra nhanh model, API key và nhân cách hiện tại. Hỗ trợ tách câu lệnh như /hỏi hoặc /ask giống trên Zalo.",
                "play",
                trailing=self.sim_clear_btn,
                accent=True,
                parent=sim_card,
            )
        )

        # Active Config Summary + Missing Key Warning
        sim_meta_row = QHBoxLayout()
        sim_meta_row.setSpacing(8)
        self.sim_model_chip = QLabel("Model: gemini-2.5-flash", sim_card)
        self.sim_model_chip.setObjectName("SummaryChipAccent")
        self.sim_scope_chip = QLabel("Phạm vi: Toàn cục", sim_card)
        self.sim_scope_chip.setObjectName("SummaryChip")
        sim_meta_row.addWidget(self.sim_model_chip)
        sim_meta_row.addWidget(self.sim_scope_chip)
        sim_meta_row.addStretch(1)
        sim_card_layout.addLayout(sim_meta_row)

        self.sim_key_warning = QFrame(sim_card)
        self.sim_key_warning.setObjectName("WarningCard")
        warn_row = QHBoxLayout(self.sim_key_warning)
        warn_row.setContentsMargins(12, 8, 12, 8)
        warn_row.setSpacing(8)
        warn_text = QLabel("Nhà cung cấp hiện tại chưa có API Key. Hãy cấu hình trước khi thử nghiệm.", self.sim_key_warning)
        warn_text.setObjectName("WarningText")
        warn_text.setWordWrap(True)
        fix_key_btn = QPushButton("Cấu hình API Key →", self.sim_key_warning)
        fix_key_btn.setObjectName("SmallAction")
        fix_key_btn.setCursor(Qt.PointingHandCursor)
        fix_key_btn.clicked.connect(lambda: self._switch_assistant_tab(0))
        warn_row.addWidget(warn_text, 1)
        warn_row.addWidget(fix_key_btn)
        self.sim_key_warning.hide()
        sim_card_layout.addWidget(self.sim_key_warning)

        # Quick Prompt Samples
        sim_samples = QHBoxLayout()
        sim_samples.setSpacing(6)
        samples_lbl = QLabel("Mẫu thử:", sim_card)
        samples_lbl.setObjectName("Muted")
        sim_samples.addWidget(samples_lbl)
        for sample_text in (
            "/hỏi tóm tắt 3 mẹo ghi chú nhanh",
            "/ask viết tin nhắn hẹn họp lịch sự",
            "Giới thiệu ngắn gọn về vai trò của bạn",
        ):
            sbtn = QPushButton(sample_text, sim_card)
            sbtn.setObjectName("FilterPill")
            sbtn.setCursor(Qt.PointingHandCursor)
            sbtn.clicked.connect(lambda _c=False, txt=sample_text: self._fill_sim_prompt(txt))
            sim_samples.addWidget(sbtn)
        sim_samples.addStretch(1)
        sim_card_layout.addLayout(sim_samples)

        self.sim_log = QPlainTextEdit(sim_card)
        self.sim_log.setObjectName("AiPlaygroundLog")
        self.sim_log.setReadOnly(True)
        self.sim_log.setMinimumHeight(260)
        self.sim_log.setPlaceholderText("Kết quả trò chuyện thử nghiệm sẽ hiển thị tại đây…")
        sim_card_layout.addWidget(self.sim_log, 1)

        composer_box = QFrame(sim_card)
        composer_box.setObjectName("SubCard")
        composer_layout = QVBoxLayout(composer_box)
        composer_layout.setContentsMargins(10, 8, 10, 8)
        composer_layout.setSpacing(8)
        self.sim_attachments_scroll = QScrollArea(composer_box)
        self.sim_attachments_scroll.setObjectName("ComposerAttachmentStrip")
        self.sim_attachments_scroll.setWidgetResizable(True)
        self.sim_attachments_scroll.setFrameShape(QFrame.NoFrame)
        self.sim_attachments_scroll.setFixedHeight(58)
        self.sim_attachments_host = QWidget(self.sim_attachments_scroll)
        self.sim_attachments_row = QHBoxLayout(self.sim_attachments_host)
        self.sim_attachments_row.setContentsMargins(0, 0, 0, 0)
        self.sim_attachments_row.setSpacing(6)
        self.sim_attachments_row.setAlignment(Qt.AlignVCenter)
        self.sim_attachments_row.addStretch(1)
        self.sim_attachments_scroll.setWidget(self.sim_attachments_host)
        self.sim_attachments_scroll.hide()
        composer_layout.addWidget(self.sim_attachments_scroll)

        sim_input_row = QHBoxLayout()
        sim_input_row.setSpacing(8)
        self.sim_input = QLineEdit(composer_box)
        self.sim_input.setPlaceholderText("Ví dụ: /hỏi tóm tắt 3 mẹo học tiếng Anh hiệu quả")
        self.sim_input.returnPressed.connect(self._emit_simulate)
        self.sim_attach_btn = QPushButton("Đính kèm tệp", composer_box)
        self.sim_attach_btn.setObjectName("SmallAction")
        self.sim_attach_btn.setCursor(Qt.PointingHandCursor)
        self.sim_attach_btn.clicked.connect(self._choose_simulation_files)
        self.sim_send_btn = QPushButton("Gửi thử", composer_box)
        self.sim_send_btn.setObjectName("Primary")
        self.sim_send_btn.setCursor(Qt.PointingHandCursor)
        self.sim_send_btn.clicked.connect(self._emit_simulate)
        sim_input_row.addWidget(self.sim_input, 1)
        sim_input_row.addWidget(self.sim_attach_btn)
        sim_input_row.addWidget(self.sim_send_btn)
        composer_layout.addLayout(sim_input_row)
        sim_card_layout.addWidget(composer_box)

        sim_layout.addWidget(sim_card, 1)

        self.assistant_stack.addWidget(self._wrap_scroll(engine_page))
        self.assistant_stack.addWidget(self._wrap_scroll(behavior_page))
        self.assistant_stack.addWidget(self._wrap_scroll(persona_page))
        self.assistant_stack.addWidget(self._wrap_scroll(sim_page))
        self.assistant_stack.addWidget(self._wrap_scroll(self.face_page))

        # =====================================================================
        # Tab 4: Nâng cao (Privacy Guardrails + Feature Modules + Quotas)
        # =====================================================================
        advanced_content = QWidget()
        advanced_layout = QVBoxLayout(advanced_content)
        advanced_layout.setContentsMargins(0, 0, 4, 12)
        advanced_layout.setSpacing(14)

        # Card 1: Privacy & Cloud Guardrails
        privacy_card = QFrame(advanced_content)
        privacy_card.setObjectName("Card")
        privacy_layout = QVBoxLayout(privacy_card)
        privacy_layout.setContentsMargins(20, 18, 20, 18)
        privacy_layout.setSpacing(10)
        self.privacy_mode_badge = make_badge_label("Ưu tiên cục bộ", "BadgeSuccess")
        privacy_layout.addLayout(
            self._card_header(
                "Quyền riêng tư & Bảo mật Cloud",
                "Kiểm soát dữ liệu nào được phép gửi ra mô hình đám mây và phạm vi tìm kiếm nhạy cảm.",
                "shield",
                trailing=self.privacy_mode_badge,
                accent=True,
                parent=privacy_card,
            )
        )
        cloud_text_row = _SettingToggleRow(
            "Cho phép cloud xử lý text",
            "Gửi ngữ cảnh tin nhắn lên API đám mây cho các tính năng tóm tắt, tìm kiếm AI và phân loại.",
            privacy_card,
        )
        cloud_vision_row = _SettingToggleRow(
            "Cho phép cloud phân tích ảnh",
            "Gửi dữ liệu ảnh sang mô hình Vision đám mây khi OCR cục bộ chưa đủ.",
            privacy_card,
        )
        search_hidden_row = _SettingToggleRow(
            "Tìm trong hội thoại đã ẩn",
            "Bao gồm cả các cuộc trò chuyện đã ẩn khỏi danh sách chính khi truy vấn kho lưu trữ.",
            privacy_card,
        )
        self.cloud_text_check = cloud_text_row.switch
        self.cloud_vision_check = cloud_vision_row.switch
        self.search_hidden_check = search_hidden_row.switch
        for row in (cloud_text_row, cloud_vision_row, search_hidden_row):
            privacy_layout.addWidget(row)
        advanced_layout.addWidget(privacy_card)

        # Card 2: Feature Module Switches
        modules_card = QFrame(advanced_content)
        modules_card.setObjectName("Card")
        modules_layout = QVBoxLayout(modules_card)
        modules_layout.setContentsMargins(20, 18, 20, 18)
        modules_layout.setSpacing(10)
        modules_layout.addLayout(
            self._card_header(
                "Bật / Tắt các phân hệ thông minh",
                "Tùy chỉnh các module tự động chạy nền để tối ưu hiệu năng và mức sử dụng tài nguyên.",
                "sliders",
                parent=modules_card,
            )
        )
        mem_row = _SettingToggleRow(
            "Bật ký ức AI",
            "Lưu giữ và đối chiếu thông tin quan trọng có nguồn gốc theo từng hội thoại.",
            modules_card,
        )
        alerts_row = _SettingToggleRow(
            "Bật cảnh báo",
            "Phát hiện deadline, tin nhắn gấp và các từ khóa quan trọng để nhắc nhở.",
            modules_card,
        )
        auto_index_row = _SettingToggleRow(
            "Tự đưa tin mới vào index",
            "Tự động lập chỉ mục tìm kiếm cục bộ ngay khi có tin nhắn mới đến.",
            modules_card,
        )
        archived_row = _SettingToggleRow(
            "Tìm cả hội thoại lưu trữ",
            "Bao gồm các đoạn chat đã lưu trữ trong phạm vi kết quả tìm kiếm.",
            modules_card,
        )
        media_row = _SettingToggleRow(
            "Bật hiểu ảnh/tài liệu",
            "Trích xuất văn bản từ hình ảnh (OCR) và các tài liệu PDF, DOCX, XLSX, PPTX.",
            modules_card,
        )
        self.memory_enabled_check = mem_row.switch
        self.alerts_enabled_check = alerts_row.switch
        self.auto_index_check = auto_index_row.switch
        self.include_archived_check = archived_row.switch
        self.media_enabled_check = media_row.switch
        for row in (mem_row, alerts_row, auto_index_row, archived_row, media_row):
            modules_layout.addWidget(row)
        advanced_layout.addWidget(modules_card)

        # Card 3: System Quotas & Alert Rules
        limits_card = QFrame(advanced_content)
        limits_card.setObjectName("Card")
        limits_layout = QVBoxLayout(limits_card)
        limits_layout.setContentsMargins(20, 18, 20, 18)
        limits_layout.setSpacing(14)
        limits_layout.addLayout(
            self._card_header(
                "Giới hạn vận hành & Quy tắc cảnh báo",
                "Đặt ngưỡng số lượng bản ghi, kích thước tệp, khung giờ yên tĩnh và từ khóa ưu tiên.",
                "clock",
                parent=limits_card,
            )
        )

        self.memory_limit_spin = QSpinBox(limits_card)
        self.memory_limit_spin.setRange(1, 40)
        self.memory_limit_spin.setSuffix(" ký ức")

        self.alert_cooldown_spin = QSpinBox(limits_card)
        self.alert_cooldown_spin.setRange(0, 86_400)
        self.alert_cooldown_spin.setSuffix(" giây")

        self.search_limit_spin = QSpinBox(limits_card)
        self.search_limit_spin.setRange(1, 100)
        self.search_limit_spin.setSuffix(" kết quả")

        self.media_page_limit_spin = QSpinBox(limits_card)
        self.media_page_limit_spin.setRange(1, 100)
        self.media_page_limit_spin.setSuffix(" trang")

        self.media_size_spin = QSpinBox(limits_card)
        self.media_size_spin.setRange(1, 500)
        self.media_size_spin.setSuffix(" MB")

        self.quiet_hours_edit = QLineEdit(limits_card)
        self.quiet_hours_edit.setPlaceholderText("22:00-07:00")

        limits_grid = QGridLayout()
        limits_grid.setHorizontalSpacing(14)
        limits_grid.setVerticalSpacing(12)
        limits_grid.setColumnStretch(0, 1)
        limits_grid.setColumnStretch(1, 1)

        quota_fields = (
            ("Số ký ức tối đa", "Số lượng ký ức tối đa đính kèm vào ngữ cảnh", self.memory_limit_spin),
            ("Giãn cảnh báo", "Thời gian chờ giữa hai lần báo cho cùng sự kiện", self.alert_cooldown_spin),
            ("Số kết quả tìm kiếm", "Số đoạn trích tối đa trả về khi truy vấn kho lưu trữ", self.search_limit_spin),
            ("Giờ yên tĩnh", "Khoảng giờ tạm ngưng thông báo (VD: 22:00-07:00)", self.quiet_hours_edit),
            ("Số trang tài liệu", "Giới hạn số trang đọc mỗi tệp PDF/Office", self.media_page_limit_spin),
            ("Dung lượng tệp tối đa", "Bỏ qua tệp đính kèm vượt quá ngưỡng dung lượng", self.media_size_spin),
        )
        for index, (field_title, field_hint, widget) in enumerate(quota_fields):
            cell = QWidget(limits_card)
            cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(4)
            cell_layout.addWidget(self._field_label(field_title))
            cell_layout.addWidget(widget)
            hint_lbl = QLabel(field_hint, cell)
            hint_lbl.setObjectName("Muted")
            hint_lbl.setWordWrap(True)
            cell_layout.addWidget(hint_lbl)
            limits_grid.addWidget(cell, index // 2, index % 2)
        limits_layout.addLayout(limits_grid)

        kw_col = QVBoxLayout()
        kw_col.setSpacing(5)
        kw_col.addWidget(self._field_label("Từ khóa cảnh báo (phân cách bằng dấu phẩy)"))
        self.alert_keywords_edit = QLineEdit(limits_card)
        self.alert_keywords_edit.setPlaceholderText("deadline, gấp, thanh toán")
        kw_col.addWidget(self.alert_keywords_edit)
        limits_layout.addLayout(kw_col)

        self.memory_limit_spin.valueChanged.connect(lambda value: self._set_feature_setting("memory_limit", value))
        self.alert_cooldown_spin.valueChanged.connect(
            lambda value: self._set_feature_setting("alerts_cooldown_seconds", value)
        )
        self.search_limit_spin.valueChanged.connect(lambda value: self._set_feature_setting("archive_search_limit", value))
        self.media_page_limit_spin.valueChanged.connect(
            lambda value: self._set_feature_setting("media_page_limit", value)
        )
        self.media_size_spin.valueChanged.connect(lambda value: self._set_feature_setting("media_max_file_mb", value))
        self.quiet_hours_edit.textChanged.connect(lambda value: self._set_feature_setting("alerts_quiet_hours", value))
        self.alert_keywords_edit.textChanged.connect(
            lambda value: self._set_feature_setting(
                "alerts_keywords",
                [item.strip() for item in value.split(",") if item.strip()],
            )
        )
        self.search_hidden_check.toggled.connect(
            lambda value: self._set_feature_setting("archive_search_include_hidden", value)
        )
        self.cloud_text_check.toggled.connect(lambda value: self._set_feature_setting("allow_cloud_text", value))
        self.cloud_vision_check.toggled.connect(lambda value: self._set_feature_setting("allow_cloud_vision", value))
        self.memory_enabled_check.toggled.connect(lambda value: self._set_feature_setting("memory_enabled", value))
        self.alerts_enabled_check.toggled.connect(lambda value: self._set_feature_setting("alerts_enabled", value))
        self.auto_index_check.toggled.connect(
            lambda value: self._set_feature_setting("archive_search_auto_index", value)
        )
        self.include_archived_check.toggled.connect(
            lambda value: self._set_feature_setting("archive_search_include_archived", value)
        )
        self.media_enabled_check.toggled.connect(
            lambda value: self._set_feature_setting("media_understanding_enabled", value)
        )

        advanced_layout.addWidget(limits_card)
        advanced_layout.addStretch(1)

        advanced_page = self._wrap_scroll(advanced_content)

        self.prompts_page = PromptsPage()
        self.prompts_page.valuesChanged.connect(self._on_prompts_values_changed)
        self.prompts_page.previewRequested.connect(self._preview_prompt)
        self.prompts_page.saveRequested.connect(self._emit_prompt_save)
        self.prompts_page.set_scope(self.current_scope())

        # Register 7 Top-Level Tabs
        self.sub_stack.addWidget(assistant_page)
        self.sub_stack.addWidget(self.memory_panel)
        self.sub_stack.addWidget(self.alert_panel)
        self.sub_stack.addWidget(self.sticker_panel)
        self.sub_stack.addWidget(self.search_panel)
        self.sub_stack.addWidget(advanced_page)
        self.sub_stack.addWidget(self.prompts_page)

        self.load_settings(
            AiSettings(),
            has_api_key=False,
            masked_api_key="",
            has_fallback_api_key=False,
            masked_fallback_api_key="",
        )
        self.set_theme("light")

    # =========================================================================
    # UI Construction Helpers
    # =========================================================================
    @staticmethod
    def _wrap_scroll(content: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("AiInnerScroll")
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        content.setObjectName("AiInnerScrollHost")
        scroll.setWidget(content)
        return scroll

    @staticmethod
    def _field_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("LimitTitle")
        return label

    def _make_card_icon(self, icon_name: str, parent: QWidget, *, accent: bool = False) -> QLabel:
        icon_label = QLabel(parent)
        icon_label.setObjectName("AiCardIconAccent" if accent else "AiCardIcon")
        icon_label.setAlignment(Qt.AlignCenter)
        icon_label.setFixedSize(32, 32)
        self._card_icon_labels.append((icon_label, icon_name, accent))
        return icon_label

    def _card_header(
        self,
        title: str,
        subtitle: str,
        icon_name: str,
        *,
        trailing: QWidget | None = None,
        accent: bool = False,
        parent: QWidget,
    ) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        icon_lbl = self._make_card_icon(icon_name, parent, accent=accent)
        meta = QVBoxLayout()
        meta.setSpacing(2)
        t_lbl = QLabel(title, parent)
        t_lbl.setObjectName("SectionTitle")
        s_lbl = QLabel(subtitle, parent)
        s_lbl.setObjectName("Muted")
        s_lbl.setWordWrap(True)
        meta.addWidget(t_lbl)
        meta.addWidget(s_lbl)
        row.addWidget(icon_lbl, 0, Qt.AlignTop)
        row.addLayout(meta, 1)
        if trailing is not None:
            row.addWidget(trailing, 0, Qt.AlignVCenter)
        return row

    def _toggle_password(self, edit: QLineEdit, btn: QPushButton, checked: bool) -> None:
        edit.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        btn.setText("Ẩn" if checked else "Hiện")
        p = get_palette(self._theme)
        btn.setIcon(render_icon("eye_off" if checked else "eye", p["text_secondary"], size=13))

    def _switch_assistant_tab(self, index: int) -> None:
        if 0 <= index < len(self.assistant_tab_buttons):
            self.assistant_tab_buttons[index].setChecked(True)
            self.assistant_stack.setCurrentIndex(index)
            self._refresh_tab_icons()

    def _jump_to_playground(self) -> None:
        self._switch_assistant_tab(3)
        self.sim_input.setFocus()

    def _fill_sim_prompt(self, text: str) -> None:
        self.sim_input.setText(text)
        self.sim_input.setFocus()

    # =========================================================================
    # Theme & State Sync
    # =========================================================================
    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"
        self.prompts_page.set_theme(self._theme)
        p = get_palette(self._theme)
        self.hero_icon.setPixmap(render_icon_pixmap("ai", p["accent_text"], size=20))
        self.scope_icon_label.setPixmap(render_icon_pixmap("layers", p["text_secondary"], size=15))
        self.scope_reset_btn.setIcon(render_icon("refresh", p["text_secondary"], size=13))
        self.save_btn.setIcon(render_icon("check", "#FFFFFF", size=14))
        self.enabled_toggle_btn.setIcon(
            render_icon("ai", p["success_text"] if self.enabled_toggle_btn.isChecked() else p["text_secondary"], size=14)
        )
        self.scan_primary_btn.setIcon(render_icon("refresh", p["text_secondary"], size=14))
        self.ping_primary_btn.setIcon(render_icon("status", p["text_secondary"], size=14))
        self.scan_fb_btn.setIcon(render_icon("refresh", p["text_secondary"], size=14))
        self.ping_fb_btn.setIcon(render_icon("status", p["text_secondary"], size=14))
        self.clear_key_btn.setIcon(render_icon("trash", p["text_secondary"], size=13))
        self.fb_clear_key_btn.setIcon(render_icon("trash", p["text_secondary"], size=13))
        self.toggle_key_btn.setIcon(
            render_icon("eye_off" if self.toggle_key_btn.isChecked() else "eye", p["text_secondary"], size=13)
        )
        self.fb_toggle_key_btn.setIcon(
            render_icon("eye_off" if self.fb_toggle_key_btn.isChecked() else "eye", p["text_secondary"], size=13)
        )
        self.sim_clear_btn.setIcon(render_icon("trash", p["text_secondary"], size=13))
        self.sim_send_btn.setIcon(render_icon("send", "#FFFFFF", size=14))

        for panel in (self.memory_panel, self.alert_panel, self.sticker_panel, self.search_panel):
            panel.set_theme(self._theme)
        self._refresh_tab_icons()
        for icon_lbl, icon_name, accent in self._card_icon_labels:
            icon_lbl.setPixmap(render_icon_pixmap(icon_name, p["accent_text"] if accent else p["text_secondary"], size=16))

        for combo in (
            self.scope_combo,
            self.provider_combo,
            self.model_combo,
            self.fb_provider_combo,
            self.fb_model_combo,
        ):
            combo.set_theme(self._theme)
        for sw in self.findChildren(ToggleSwitch):
            sw.set_theme(self._theme)
        for panel in (self.memory_panel, self.alert_panel, self.search_panel):
            panel.set_theme(self._theme)

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = bool(dirty)
        self.dirty_badge.setVisible(self._dirty)

    def _mark_dirty(self) -> None:
        if not self._loading:
            self._set_dirty(True)

    def _on_scope_combo_changed(self, _index: int) -> None:
        thread_id = str(self.scope_combo.currentData() or "")
        self._update_scope_visuals(thread_id)
        self.scopeChanged.emit(thread_id)

    def _update_scope_visuals(self, thread_id: str) -> None:
        scoped = bool(str(thread_id or "").strip())
        self.scope_bar.setProperty("scoped", "true" if scoped else "false")
        self.scope_bar.style().unpolish(self.scope_bar)
        self.scope_bar.style().polish(self.scope_bar)
        self.scope_hint.setText(
            "Đang tùy chỉnh riêng cho hội thoại này — giá trị trống sẽ kế thừa cấu hình toàn cục"
            if scoped
            else "Áp dụng cho mọi hội thoại"
        )
        self.scope_reset_btn.setVisible(scoped)
        self._refresh_summary_chips()

    def _on_master_toggled(self, checked: bool) -> None:
        p = get_palette(self._theme)
        self.enabled_toggle_btn.setText("AI toàn cục: BẬT" if checked else "AI toàn cục: TẮT")
        self.enabled_toggle_btn.setIcon(
            render_icon("ai", p["success_text"] if checked else p["text_secondary"], size=14)
        )
        self.status_badge.setText("Đang bật" if checked else "Đang tắt")
        badge_name = "BadgeSuccess" if checked else "BadgeNeutral"
        if self.status_badge.objectName() != badge_name:
            self.status_badge.setObjectName(badge_name)
            self.status_badge.style().unpolish(self.status_badge)
            self.status_badge.style().polish(self.status_badge)
        self._mark_dirty()

    def _on_fallback_toggled(self, checked: bool) -> None:
        self.fallback_body.setVisible(checked)
        self.fallback_ping_badge.setText("Đang bật" if checked else "Tắt")
        badge_name = "BadgeAccent" if checked else "BadgeNeutral"
        if self.fallback_ping_badge.objectName() != badge_name:
            self.fallback_ping_badge.setObjectName(badge_name)
            self.fallback_ping_badge.style().unpolish(self.fallback_ping_badge)
            self.fallback_ping_badge.style().polish(self.fallback_ping_badge)
        self._refresh_summary_chips()
        self._mark_dirty()

    def _on_engine_field_edited(self, *_args) -> None:
        self._refresh_summary_chips()
        self._refresh_thinking_efforts()
        self._update_thinking_hint()
        self._mark_dirty()

    def _on_thinking_changed(self) -> None:
        self._update_thinking_hint()
        self._mark_dirty()

    def _update_budget_warning(self) -> None:
        if not hasattr(self, "budget_warning"):
            return
        try:
            budget = int(self.input_budget_combo.currentData() or 0)
        except (TypeError, ValueError):
            budget = 0
        if 0 < budget < 12_000:
            self.budget_warning.setText(
                "⚠️ Ngân sách context nhỏ dễ bỏ bớt ký ức/bằng chứng. Nên dùng từ 12K token trở lên."
            )
            self.budget_warning.show()
        else:
            self.budget_warning.clear()
            self.budget_warning.hide()

    def _refresh_thinking_efforts(self) -> None:
        if not hasattr(self, "thinking_effort_combo"):
            return
        provider = str(self.provider_combo.currentData() or "gemini")
        model = self._combo_model_id(self.model_combo)
        capability = resolve_thinking_capability(provider, model)
        efforts = list(capability.get("efforts") or [])
        if not capability.get("supported") or not efforts:
            efforts = list(THINKING_EFFORTS)
        defaults = getattr(self, "_feature_defaults", None)
        current = str(
            self.thinking_effort_combo.currentData()
            or (getattr(defaults, "thinking_effort", "") if defaults is not None else "")
            or "medium"
        )
        self.thinking_effort_combo.blockSignals(True)
        try:
            self.thinking_effort_combo.clear()
            for effort in efforts:
                self.thinking_effort_combo.addItem(THINKING_EFFORT_LABELS.get(effort, effort), effort)
            target = self._nearest_effort(current, efforts)
            self.thinking_effort_combo.setCurrentIndex(max(0, self.thinking_effort_combo.findData(target)))
        finally:
            self.thinking_effort_combo.blockSignals(False)

    @staticmethod
    def _nearest_effort(value: str, efforts: list[str]) -> str:
        desired = normalize_thinking_effort(value)
        options = [str(item) for item in efforts if item]
        if not options:
            return desired
        if desired in options:
            return desired
        order = {name: index for index, name in enumerate(THINKING_EFFORTS)}
        target = order.get(desired, order["medium"])
        return min(options, key=lambda name: abs(order.get(name, target) - target))

    def _set_thinking_effort(self, value: str) -> None:
        options = [str(self.thinking_effort_combo.itemData(i) or "") for i in range(self.thinking_effort_combo.count())]
        target = self._nearest_effort(value, options)
        self.thinking_effort_combo.blockSignals(True)
        try:
            self.thinking_effort_combo.setCurrentIndex(max(0, self.thinking_effort_combo.findData(target)))
        finally:
            self.thinking_effort_combo.blockSignals(False)

    def _update_thinking_hint(self) -> None:
        if not hasattr(self, "thinking_hint"):
            return
        provider = str(self.provider_combo.currentData() or "gemini")
        request = build_thinking_request(
            provider,
            self._combo_model_id(self.model_combo),
            self.thinking_mode_combo.currentData(),
            self.thinking_effort_combo.currentData(),
        )
        if request["warnings"]:
            self.thinking_hint.setText(" ".join(request["warnings"]))
        elif request["mode"] == "auto":
            self.thinking_hint.setText("Tự động không thêm tham số thinking mới vào request. Effort được lưu để dùng khi bạn chọn Bật suy luận.")
        elif provider == "custom":
            self.thinking_hint.setText(
                "Custom endpoint: sẽ gửi reasoning_effort khi bật; nếu endpoint không hỗ trợ, request tự thử lại không kèm tham số."
            )
        else:
            self.thinking_hint.setText(
                f"Model hỗ trợ {len(request['capability'].get('efforts') or [])} mức effort. "
                "Chỉ tham số tương thích được gửi; phần suy nghĩ nội bộ vẫn được lọc theo setting bên dưới."
            )

    def _on_primary_key_edited(self, txt: str) -> None:
        if txt:
            self._clear_api_key = False
        self._refresh_summary_chips()
        self._mark_dirty()

    def _on_fallback_key_edited(self, txt: str) -> None:
        if txt:
            self._clear_fallback_api_key = False
        self._refresh_summary_chips()
        self._mark_dirty()

    def _on_commands_changed(self, *_args) -> None:
        self._refresh_commands_preview()
        self._mark_dirty()

    def _on_prompt_edited(self) -> None:
        self.soul_count_label.setText(f"{len(self.soul_edit.toPlainText())} ký tự")
        self.memory_count_label.setText(f"{len(self.memory_edit.toPlainText())} ký tự")
        self.scope_count_label.setText(f"{len(self.scope_edit.toPlainText())} ký tự")
        self._mark_dirty()
        if not self._loading and hasattr(self, "prompts_page"):
            self.prompts_page.sync_user_prompts(
                self.soul_edit.toPlainText(),
                self.memory_edit.toPlainText(),
                self.scope_edit.toPlainText(),
            )

    def _on_prompts_values_changed(self, payload: dict[str, Any]) -> None:
        if self._loading:
            return
        for edit, key in (
            (self.soul_edit, "soulPrompt"),
            (self.memory_edit, "memoryPrompt"),
            (self.scope_edit, "scopePrompt"),
        ):
            value = str(payload.get(key) or "")
            if edit.toPlainText() != value:
                edit.blockSignals(True)
                edit.setPlainText(value)
                edit.blockSignals(False)
        self._on_prompt_edited()

    def _emit_prompt_save(self, _payload: dict[str, Any] | None = None) -> None:
        self._set_dirty(False)
        self.promptLibrarySaved.emit(self.current_payload())

    def _preview_prompt(self) -> None:
        payload = self.current_payload()
        payload.pop("scopeThreadId", None)
        settings = AiSettings.from_dict(payload)
        prompt = compile_system_prompt(
            settings,
            customer_context={
                "thread_name": "Hội thoại mẫu",
                "is_group": False,
                "sender_name": "Người dùng mẫu",
            },
            untrusted_evidence=[
                {"source": "sample", "content": "Dữ liệu mẫu để xem trước prompt; không phải chat thật."}
            ],
            memory_tools_enabled=bool(settings.memory_enabled),
            context_tools_enabled=bool(settings.archive_search_enabled),
            weakness_tools_enabled=bool(settings.companion_mode),
            sticker_tools_enabled=bool(settings.sticker_enabled),
            inline_tools_enabled=bool(settings.companion_mode),
            query="Xin chào, giúp tôi một chút.",
        )
        self.prompts_page.set_preview(prompt)

    def _refresh_summary_chips(self) -> None:
        if not hasattr(self, "summary_provider_chip"):
            return
        prov = str(self.provider_combo.currentData() or "gemini")
        prov_short = PROVIDER_LABELS.get(prov, prov).split("(")[0].strip()
        model_id = self._combo_model_id(self.model_combo) or CURATED_MODELS[prov][0]["id"]
        self.summary_provider_chip.setText(f"Nhà cung cấp: {prov_short}")
        self.summary_model_chip.setText(f"Model: {model_id}")

        has_entered_key = bool(self.api_key_input.text().strip())
        if prov == "ollama":
            key_state = "Offline (không cần key)"
            needs_key = False
        elif self._clear_api_key:
            key_state = "Sẽ xóa khi lưu"
            needs_key = True
        elif has_entered_key:
            key_state = "Key mới (chưa lưu)"
            needs_key = False
        elif self._has_api_key:
            key_state = "Đã lưu (mã hóa)"
            needs_key = False
        elif prov == "custom":
            key_state = "Tùy chọn"
            needs_key = False
        else:
            key_state = "Chưa có API Key"
            needs_key = True
        self.summary_key_chip.setText(f"Khóa: {key_state}")

        fb_enabled = self.fallback_enabled_check.isChecked()
        fb_model = self._combo_model_id(self.fb_model_combo)
        self.summary_fb_chip.setText(f"Dự phòng: {fb_model}" if fb_enabled else "Dự phòng: Tắt")

        self.sim_model_chip.setText(f"Model: {prov_short} / {model_id}")
        scope_text = self.scope_combo.currentText() or "Mặc định toàn cục"
        self.sim_scope_chip.setText(f"Phạm vi: {scope_text}")
        self.sim_key_warning.setVisible(needs_key)

    def _refresh_privacy_badge(self) -> None:
        if not hasattr(self, "privacy_mode_badge"):
            return
        cloud_enabled = self.cloud_text_check.isChecked() or self.cloud_vision_check.isChecked()
        self.privacy_mode_badge.setText("Cloud được bật" if cloud_enabled else "Ưu tiên cục bộ")
        name = "BadgeWarning" if cloud_enabled else "BadgeSuccess"
        if self.privacy_mode_badge.objectName() != name:
            self.privacy_mode_badge.setObjectName(name)
            self.privacy_mode_badge.style().unpolish(self.privacy_mode_badge)
            self.privacy_mode_badge.style().polish(self.privacy_mode_badge)

    def _refresh_tab_icons(self) -> None:
        p = get_palette(self._theme)
        for btn, (_label, icon_name) in zip(self.sub_tab_buttons, self._sub_tab_meta):
            btn.setIcon(render_icon(icon_name, p["text_primary"] if btn.isChecked() else p["text_secondary"], size=15))
        for btn, (_label, icon_name) in zip(self.assistant_tab_buttons, self._assistant_tab_meta):
            btn.setIcon(render_icon(icon_name, p["accent_text"] if btn.isChecked() else p["text_muted"], size=14))

    def _refresh_tab_counters(self) -> None:
        if not hasattr(self, "sub_tab_buttons") or len(self.sub_tab_buttons) < 3:
            return
        mem_count = len(self._memory_items)
        self.sub_tab_buttons[1].setText(f"Ký ức ({mem_count})" if mem_count else "Ký ức")
        unread_alerts = sum(
            (bool(a.get("unread")) if a.get("unread") is not None else not bool(a.get("is_read")))
            for a in self._alert_items
            if isinstance(a, dict)
        )
        self.sub_tab_buttons[2].setText(f"Cảnh báo ({unread_alerts})" if unread_alerts else "Cảnh báo")

    def _populate_models(
        self,
        combo: QComboBox,
        provider: str,
        selected_model: str = "",
        models: list[dict[str, str]] | None = None,
    ) -> None:
        items = models if models is not None else CURATED_MODELS.get(provider, CURATED_MODELS["gemini"])
        combo.blockSignals(True)
        try:
            combo.clear()
            for item in items:
                model_id = str(item.get("id") or "")
                display = str(item.get("name") or model_id)
                if model_id:
                    combo.addItem(display, model_id)
            target = (selected_model or "").strip()
            if target:
                idx = combo.findData(target)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                else:
                    combo.setEditText(target)
            elif combo.count() > 0:
                combo.setCurrentIndex(0)
        finally:
            combo.blockSignals(False)

    _SHADOW_AUTO_MODELS = {
        "gemini": "gemini-2.5-flash",
        "openai": "gpt-4o-mini",
        "groq": "llama-3.1-8b-instant",
    }

    def _shadow_auto_model(self, provider: str) -> str:
        return self._SHADOW_AUTO_MODELS.get(str(provider or "").strip().lower(), "")

    def _effective_shadow_provider(self) -> str:
        return str(self.shadow_provider_combo.currentData() or "").strip() or str(
            self.provider_combo.currentData() or "gemini"
        )

    def _shadow_base_url_placeholder(self) -> str:
        provider = self._effective_shadow_provider()
        primary = str(self.provider_combo.currentData() or "gemini")
        default_url = DEFAULT_BASE_URLS.get(provider, "")
        if provider == primary:
            return f"Theo model chính — {default_url}" if default_url else "Theo model chính — endpoint mặc định"
        return f"Mặc định: {default_url}" if default_url else "Để trống để dùng endpoint mặc định của provider"

    def _populate_shadow_models(self, provider: str, selected: str = "") -> None:
        combo = self.shadow_model_combo
        combo.blockSignals(True)
        try:
            combo.clear()
            auto_model = self._shadow_auto_model(provider)
            auto_label = (
                f"Tự động — {auto_model}"
                if auto_model
                else "Tự động — dùng model chính (provider cục bộ)"
            )
            combo.addItem(auto_label, "")
            for item in CURATED_MODELS.get(provider, CURATED_MODELS["gemini"]):
                model_id = str(item.get("id") or "")
                if model_id:
                    combo.addItem(str(item.get("name") or model_id), model_id)
            target = (selected or "").strip()
            if target:
                idx = combo.findData(target)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                else:
                    combo.setCurrentIndex(0)
                    combo.setEditText(target)
            else:
                combo.setCurrentIndex(0)
        finally:
            combo.blockSignals(False)
        self._update_shadow_model_ui()

    def _update_shadow_model_ui(self) -> None:
        if not hasattr(self, "shadow_model_combo"):
            return
        provider = self._effective_shadow_provider()
        provider_label = PROVIDER_LABELS.get(provider, provider)
        custom = self._combo_model_id(self.shadow_model_combo).strip()
        base_url = self.shadow_base_url_input.text().strip()
        endpoint = base_url or "endpoint mặc định"
        if custom:
            self.shadow_model_hint.setText(
                f"Đang tách riêng: {custom} • {provider_label} ({endpoint}). "
                "Model trả lời của @Rem vẫn giữ nguyên."
            )
            self._set_shadow_badge("Tùy chỉnh", "BadgeSuccess")
            self.shadow_auto_btn.setEnabled(True)
            return
        effective = self._shadow_auto_model(provider) or "model chính"
        inherited = not str(self.shadow_provider_combo.currentData() or "").strip()
        provider_scope = (
            "dùng chung provider model chính" if inherited else f"provider riêng {provider_label}"
        )
        self.shadow_model_hint.setText(
            f"Đang tự chọn {effective} • {provider_scope} • chỉ 1 lần mỗi lô, không fallback."
        )
        self._set_shadow_badge("Tự động", "BadgeNeutral")
        self.shadow_auto_btn.setEnabled(False)

    def _set_shadow_badge(self, text: str, object_name: str) -> None:
        badge = self.shadow_model_badge
        badge.setText(text)
        if badge.objectName() != object_name:
            badge.setObjectName(object_name)
            badge.style().unpolish(badge)
            badge.style().polish(badge)

    def _on_shadow_model_changed(self, _text: str) -> None:
        self._update_shadow_model_ui()
        self._mark_dirty()

    def _on_shadow_provider_changed(self) -> None:
        provider = self._effective_shadow_provider()
        self._populate_shadow_models(provider, self._combo_model_id(self.shadow_model_combo))
        self.shadow_base_url_input.setPlaceholderText(self._shadow_base_url_placeholder())
        self._update_shadow_key_status()
        self._mark_dirty()

    def _on_shadow_endpoint_edited(self, _value: str) -> None:
        self._update_shadow_model_ui()
        self._update_shadow_key_status()
        self._mark_dirty()

    def _on_shadow_key_edited(self, _text: str) -> None:
        self._update_shadow_key_status()
        self._mark_dirty()

    def _on_clear_shadow_key(self) -> None:
        self._clear_shadow_api_key = True
        self.shadow_key_input.clear()
        self._update_shadow_key_status()
        self._mark_dirty()

    def _update_shadow_key_status(self) -> None:
        if not hasattr(self, "shadow_key_status_label"):
            return
        has_key = bool(getattr(self, "_has_shadow_api_key", False))
        clear_key = bool(getattr(self, "_clear_shadow_api_key", False))
        masked = str(getattr(self, "_masked_shadow_api_key", "") or "")
        provider = self._effective_shadow_provider()
        primary = str(self.provider_combo.currentData() or "gemini")
        same_endpoint = (
            provider == primary
            and self.shadow_base_url_input.text().strip() == self.base_url_input.text().strip()
        )
        if clear_key:
            text = "Sẽ xóa key Observer khi lưu"
        elif has_key:
            text = f"Đã lưu key Observer: {masked}"
        elif provider == "ollama":
            text = "Ollama cục bộ — không cần key"
        elif same_endpoint:
            text = "Chưa có key riêng — dùng key model chính"
        else:
            text = "Cần API key riêng cho endpoint này"
        self.shadow_key_status_label.setText(text)

    def _on_reset_shadow_model(self) -> None:
        self.shadow_model_combo.blockSignals(True)
        self.shadow_model_combo.setCurrentIndex(0)
        self.shadow_model_combo.blockSignals(False)
        self._update_shadow_model_ui()
        self._mark_dirty()

    @staticmethod
    def _base_url_placeholder(provider: str) -> str:
        if provider == "custom":
            return "Bắt buộc: https://api.example.com/v1 hoặc .../v1/chat/completions"
        default_url = DEFAULT_BASE_URLS.get(provider, "")
        return f"Mặc định: {default_url}" if default_url else "Để trống để dùng endpoint mặc định"

    def _on_primary_provider_changed(self) -> None:
        provider = str(self.provider_combo.currentData() or "gemini")
        self._populate_models(self.model_combo, provider)
        self._refresh_thinking_efforts()
        if not str(self.shadow_provider_combo.currentData() or "").strip():
            self._populate_shadow_models(provider, self._combo_model_id(self.shadow_model_combo))
        self.shadow_base_url_input.setPlaceholderText(self._shadow_base_url_placeholder())
        self._update_shadow_key_status()
        self.base_url_input.setPlaceholderText(self._base_url_placeholder(provider))
        self.api_key_input.setEnabled(provider != "ollama")
        self.clear_key_btn.setEnabled(provider != "ollama")
        if provider == "ollama":
            self.api_key_status_label.setText("Ollama chạy offline (không cần API Key)")
        else:
            self._update_key_status_labels()
        self._refresh_summary_chips()
        self._mark_dirty()

    def _on_fb_provider_changed(self) -> None:
        provider = str(self.fb_provider_combo.currentData() or "deepseek")
        self._populate_models(self.fb_model_combo, provider)
        self.fb_base_url_input.setPlaceholderText(self._base_url_placeholder(provider))
        self.fb_key_input.setEnabled(provider != "ollama")
        self.fb_clear_key_btn.setEnabled(provider != "ollama")
        if provider == "ollama":
            self.fb_key_status_label.setText("Ollama chạy offline (không cần API Key)")
        else:
            self._update_key_status_labels()
        self._refresh_summary_chips()
        self._mark_dirty()

    def _update_key_status_labels(self) -> None:
        primary_provider = str(self.provider_combo.currentData() or "")
        if primary_provider != "ollama":
            if self._clear_api_key:
                self.api_key_status_label.setText("Sẽ xóa key khi lưu")
            elif self._has_api_key:
                self.api_key_status_label.setText(f"Đã lưu: {self._masked_api_key}")
            elif primary_provider == "custom":
                self.api_key_status_label.setText("Tùy chọn (nếu endpoint yêu cầu API Key)")
            else:
                self.api_key_status_label.setText("Chưa có API Key")
        fb_provider = str(self.fb_provider_combo.currentData() or "")
        if fb_provider != "ollama":
            if self._clear_fallback_api_key:
                self.fb_key_status_label.setText("Sẽ xóa key khi lưu")
            elif self._has_fallback_api_key:
                self.fb_key_status_label.setText(f"Đã lưu: {self._masked_fallback_api_key}")
            elif fb_provider == "custom":
                self.fb_key_status_label.setText("Tùy chọn (nếu endpoint yêu cầu API Key)")
            else:
                self.fb_key_status_label.setText("Chưa có key dự phòng")

    def _on_clear_primary_key(self) -> None:
        self._clear_api_key = True
        self.api_key_input.clear()
        self._update_key_status_labels()
        self._refresh_summary_chips()
        self._mark_dirty()

    def _on_clear_fallback_key(self) -> None:
        self._clear_fallback_api_key = True
        self.fb_key_input.clear()
        self._update_key_status_labels()
        self._refresh_summary_chips()
        self._mark_dirty()

    def _append_command_chip(self, cmd: str) -> None:
        existing = parse_commands(self.commands_input.text()) if self.commands_input.text().strip() else []
        if all(item.casefold() != cmd.casefold() for item in existing):
            existing.append(cmd)
        self.commands_input.setText(", ".join(existing))

    def _refresh_commands_preview(self) -> None:
        cmds = parse_commands(self.commands_input.text())
        sample = cmds[0] if cmds else "/hỏi"
        _clear_chip_layout(self._command_chips_row)
        lbl = QLabel("Đang kích hoạt:", self)
        lbl.setObjectName("Muted")
        self._command_chips_row.addWidget(lbl)
        for cmd in cmds[:8]:
            chip = QLabel(cmd, self)
            chip.setObjectName("CommandChip")
            self._command_chips_row.addWidget(chip)
        self._command_chips_row.addStretch(1)
        self.commands_preview_label.setText(
            f"Lệnh đang kích hoạt ({len(cmds)}): {'  •  '.join(cmds)}   |   Ví dụ: \"{sample} xin chào\""
        )

    @staticmethod
    def _combo_model_id(combo: QComboBox) -> str:
        idx = combo.currentIndex()
        current_text = combo.currentText().strip()
        if idx >= 0 and combo.itemText(idx) == current_text:
            data = combo.itemData(idx)
            return str(data).strip() if data else ""
        return current_text

    # =========================================================================
    # Public Data & Scope API
    # =========================================================================
    def current_scope(self) -> str:
        return str(self.scope_combo.currentData() or "")

    def _set_feature_setting(self, key: str, value: Any) -> None:
        if not hasattr(self._feature_defaults, key):
            return
        setattr(self._feature_defaults, key, value)
        if key in {"memory_auto_learn", "memory_group_member_replies"}:
            self.memory_panel.set_settings(
                {
                    "auto_learn": self._feature_defaults.memory_auto_learn,
                    "member_memory": self._feature_defaults.memory_group_member_replies,
                }
            )
        elif key in {"alerts_windows_notifications", "alerts_ai_classification"}:
            self.alert_panel.set_settings(
                {
                    "windows_notifications": self._feature_defaults.alerts_windows_notifications,
                    "ai_classification": self._feature_defaults.alerts_ai_classification,
                }
            )
        elif key in {"media_auto_ocr", "allow_cloud_vision"}:
            self.search_panel.set_settings(
                {
                    "auto_ocr": self._feature_defaults.media_auto_ocr,
                    "cloud_vision": self._feature_defaults.allow_cloud_vision,
                }
            )
            self.cloud_vision_check.blockSignals(True)
            self.cloud_vision_check.setChecked(self._feature_defaults.allow_cloud_vision)
            self.cloud_vision_check.blockSignals(False)
        if key in {"allow_cloud_text", "allow_cloud_vision"}:
            self._refresh_privacy_badge()
        self.featureSettingsChanged.emit({key: value})

    def set_search_answer(self, text: str) -> None:
        self._search_answer = str(text or "")
        panel = getattr(self, "search_panel", None)
        if panel is not None:
            panel.set_answer(self._search_answer)

    def set_search_status(self, text: str) -> None:
        panel = getattr(self, "search_panel", None)
        if panel is not None:
            panel.set_status(str(text or ""))

    def set_search_results(self, results: list[dict[str, Any]]) -> None:
        self._search_results = list(results or [])
        panel = getattr(self, "search_panel", None)
        if panel is not None:
            panel.set_results(self._search_results)

    def set_sticker_items(self, items: list[dict[str, Any]]) -> None:
        panel = getattr(self, "sticker_panel", None)
        if panel is not None:
            panel.set_items(items)

    def set_memory_items(self, items: list[dict[str, Any]]) -> None:
        self._memory_items = list(items or [])
        panel = getattr(self, "memory_panel", None)
        if panel is not None:
            panel.set_memories(self._memory_items)
        self._refresh_tab_counters()

    def set_member_profiles(self, profiles: list[dict[str, Any]]) -> None:
        self._member_profiles = list(profiles or [])
        panel = getattr(self, "memory_panel", None)
        if panel is not None:
            panel.set_member_profiles(self._member_profiles)

    def set_weakness_photos(self, photos: list[dict[str, Any]]) -> None:
        self._weakness_photos = list(photos or [])
        panel = getattr(self, "memory_panel", None)
        if panel is not None:
            panel.set_weakness_photos(self._weakness_photos)

    def set_context_summary(self, summary: dict[str, Any] | None) -> None:
        self._context_summary = dict(summary or {})
        panel = getattr(self, "memory_panel", None)
        if panel is not None:
            panel.set_context_summary(self._context_summary)

    def set_google_settings(self, enabled: bool, has_key: bool, cx: str) -> None:
        self._feature_defaults.google_search_cx = str(cx or "")
        panel = getattr(self, "memory_panel", None)
        if panel is not None:
            panel.set_google_settings(enabled, has_key, cx)

    def show_context_summary(self, summary: dict[str, Any]) -> None:
        self.memory_panel.show_context_summary(summary)

    def set_alert_items(self, items: list[dict[str, Any]]) -> None:
        self._alert_items = list(items or [])
        panel = getattr(self, "alert_panel", None)
        if panel is not None:
            panel.set_alerts(self._alert_items)
        self._refresh_tab_counters()

    def set_scope(self, thread_id: str) -> None:
        target = str(thread_id or "")
        index = self.scope_combo.findData(target)
        if index < 0 and target:
            self.scope_combo.addItem(target, target)
            index = self.scope_combo.findData(target)
        self.scope_combo.blockSignals(True)
        try:
            self.scope_combo.setCurrentIndex(max(0, index))
        finally:
            self.scope_combo.blockSignals(False)
        self._update_scope_visuals(target)
        self.memory_panel.set_scope(target or "Mặc định toàn cục")
        if hasattr(self, "prompts_page"):
            self.prompts_page.set_scope(target)

    def set_conversation_options(self, conversations: list[dict[str, Any]]) -> None:
        current = self.current_scope()
        self.scope_combo.blockSignals(True)
        try:
            self.scope_combo.clear()
            self.scope_combo.addItem("Mặc định toàn cục", "")
            for conversation in conversations:
                thread_id = str(conversation.get("thread_id") or "")
                if not thread_id:
                    continue
                name = str(conversation.get("name") or conversation.get("resolved_name") or thread_id)
                self.scope_combo.addItem(name, thread_id)
            index = self.scope_combo.findData(current)
            self.scope_combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            self.scope_combo.blockSignals(False)
        self._update_scope_visuals(self.current_scope())

    def current_payload(self) -> dict[str, Any]:
        prompt_payload = self.prompts_page.current_payload()
        primary_provider = str(self.provider_combo.currentData() or "gemini")
        fb_provider = str(self.fb_provider_combo.currentData() or "deepseek")
        settings = AiSettings(
            enabled=self.enabled_toggle_btn.isChecked(),
            provider=primary_provider,
            model=self._combo_model_id(self.model_combo) or CURATED_MODELS[primary_provider][0]["id"],
            base_url=self.base_url_input.text().strip(),
            fallback_enabled=self.fallback_enabled_check.isChecked(),
            fallback_provider=fb_provider,
            fallback_model=self._combo_model_id(self.fb_model_combo) or CURATED_MODELS[fb_provider][0]["id"],
            fallback_base_url=self.fb_base_url_input.text().strip(),
            commands=parse_commands(self.commands_input.text()),
            temperature=float(self.temperature_spin.value()),
            history_limit=int(self.history_limit_spin.value()),
            input_token_budget=int(self.input_budget_combo.currentData() or DEFAULT_INPUT_TOKENS),
            cooldown_seconds=int(self.cooldown_spin.value()),
            quote_reply=self.quote_reply_check.isChecked(),
            include_sender_name=self.include_sender_check.isChecked(),
            split_long_messages=self.split_long_check.isChecked(),
            strip_thinking=self.strip_thinking_check.isChecked(),
            thinking_mode=str(self.thinking_mode_combo.currentData() or "auto"),
            thinking_effort=str(self.thinking_effort_combo.currentData() or "medium"),
            face_enabled=self._feature_defaults.face_enabled,
            face_similarity_threshold=self._feature_defaults.face_similarity_threshold,
            face_auto_label=self._feature_defaults.face_auto_label,
            soul_prompt=prompt_payload["soulPrompt"],
            memory_prompt=prompt_payload["memoryPrompt"],
            scope_prompt=prompt_payload["scopePrompt"],
            system_prompts=prompt_payload["systemPrompts"],
            prompt_presets=prompt_payload["promptPresets"],
            prompt_history=prompt_payload["promptHistory"],
            active_prompt_preset=prompt_payload["activePromptPreset"],
            memory_enabled=self._feature_defaults.memory_enabled,
            memory_auto_learn=self._feature_defaults.memory_auto_learn,
            memory_group_member_replies=self._feature_defaults.memory_group_member_replies,
            memory_ai_edit_enabled=self.memory_panel.ai_edit_check.isChecked(),
            memory_limit=self._feature_defaults.memory_limit,
            context_compression_enabled=self.memory_panel.context_toggle.isChecked(),
            context_compression_threshold=self.memory_panel.context_threshold.value(),
            context_recent_messages=self.memory_panel.context_recent.value(),
            google_search_enabled=self.memory_panel.google_toggle.isChecked(),
            google_search_cx=self._feature_defaults.google_search_cx,
            google_search_limit=self._feature_defaults.google_search_limit,
            alerts_enabled=self._feature_defaults.alerts_enabled,
            alerts_windows_notifications=self._feature_defaults.alerts_windows_notifications,
            alerts_ai_classification=self._feature_defaults.alerts_ai_classification,
            alerts_quiet_hours=self._feature_defaults.alerts_quiet_hours,
            alerts_cooldown_seconds=self._feature_defaults.alerts_cooldown_seconds,
            alerts_keywords=self._feature_defaults.alerts_keywords,
            archive_search_enabled=self._feature_defaults.archive_search_enabled,
            archive_search_auto_index=self._feature_defaults.archive_search_auto_index,
            archive_search_include_archived=self._feature_defaults.archive_search_include_archived,
            archive_search_include_hidden=self._feature_defaults.archive_search_include_hidden,
            archive_search_limit=self._feature_defaults.archive_search_limit,
            sticker_enabled=self.sticker_panel.enabled_toggle.isChecked(),
            sticker_max_per_reply=int(self.sticker_panel.max_spin.value()),
            companion_mode=self.companion_mode_check.isChecked(),
            companion_debounce_ms=self._feature_defaults.companion_debounce_ms,
            companion_humanizer_enabled=self.companion_humanizer_check.isChecked(),
            companion_shadow_profiler_enabled=self.companion_shadow_check.isChecked(),
            shadow_profiler_provider=str(self.shadow_provider_combo.currentData() or ""),
            shadow_profiler_model=self._combo_model_id(self.shadow_model_combo),
            shadow_profiler_base_url=self.shadow_base_url_input.text().strip(),
            companion_strict_budget=self._feature_defaults.companion_strict_budget,
            companion_budget_tokens=self._feature_defaults.companion_budget_tokens,
            reasoning_model=self._feature_defaults.reasoning_model,
            media_understanding_enabled=self._feature_defaults.media_understanding_enabled,
            media_auto_ocr=self._feature_defaults.media_auto_ocr,
            media_page_limit=self._feature_defaults.media_page_limit,
            media_max_file_mb=self._feature_defaults.media_max_file_mb,
            allow_cloud_text=self._feature_defaults.allow_cloud_text,
            allow_cloud_vision=self._feature_defaults.allow_cloud_vision,
        )
        payload = settings.to_dict()
        entered_key = self.api_key_input.text().strip()
        if entered_key:
            payload["apiKey"] = entered_key
        elif self._clear_api_key:
            payload["apiKey"] = ""
        entered_fb_key = self.fb_key_input.text().strip()
        if entered_fb_key:
            payload["fallbackApiKey"] = entered_fb_key
        elif self._clear_fallback_api_key:
            payload["fallbackApiKey"] = ""
        entered_shadow_key = self.shadow_key_input.text().strip()
        if entered_shadow_key:
            payload["shadowProfilerApiKey"] = entered_shadow_key
        elif self._clear_shadow_api_key:
            payload["shadowProfilerApiKey"] = ""
        payload["scopeThreadId"] = self.current_scope()
        return payload

    def load_settings(
        self,
        settings: AiSettings,
        *,
        has_api_key: bool,
        masked_api_key: str,
        has_fallback_api_key: bool,
        masked_fallback_api_key: str,
        has_shadow_api_key: bool = False,
        masked_shadow_api_key: str = "",
    ) -> None:
        self._loading = True
        try:
            self._feature_defaults = settings
            for widget, value in (
                (self.memory_limit_spin, settings.memory_limit),
                (self.alert_cooldown_spin, settings.alerts_cooldown_seconds),
                (self.search_limit_spin, settings.archive_search_limit),
                (self.media_page_limit_spin, settings.media_page_limit),
                (self.media_size_spin, settings.media_max_file_mb),
            ):
                widget.blockSignals(True)
                widget.setValue(int(value))
                widget.blockSignals(False)
            for widget, value in (
                (self.quiet_hours_edit, settings.alerts_quiet_hours),
                (self.alert_keywords_edit, ", ".join(settings.alerts_keywords)),
            ):
                widget.blockSignals(True)
                widget.setText(str(value))
                widget.blockSignals(False)
            for widget, value in (
                (self.search_hidden_check, settings.archive_search_include_hidden),
                (self.cloud_text_check, settings.allow_cloud_text),
                (self.cloud_vision_check, settings.allow_cloud_vision),
                (self.memory_enabled_check, settings.memory_enabled),
                (self.alerts_enabled_check, settings.alerts_enabled),
                (self.auto_index_check, settings.archive_search_auto_index),
                (self.include_archived_check, settings.archive_search_include_archived),
                (self.media_enabled_check, settings.media_understanding_enabled),
            ):
                widget.blockSignals(True)
                widget.setChecked(bool(value))
                widget.blockSignals(False)
            self.memory_panel.set_settings(
                {
                    "auto_learn": settings.memory_auto_learn,
                    "member_memory": settings.memory_group_member_replies,
                    "ai_edit": settings.memory_ai_edit_enabled,
                    "context_compression": settings.context_compression_enabled,
                    "context_threshold": settings.context_compression_threshold,
                    "context_recent": settings.context_recent_messages,
                }
            )
            self.alert_panel.set_settings(
                {
                    "windows_notifications": settings.alerts_windows_notifications,
                    "ai_classification": settings.alerts_ai_classification,
                }
            )
            self.search_panel.set_settings(
                {
                    "auto_ocr": settings.media_auto_ocr,
                    "cloud_vision": settings.allow_cloud_vision,
                }
            )
            self.sticker_panel.set_settings(
                {
                    "sticker_enabled": settings.sticker_enabled,
                    "sticker_max_per_reply": settings.sticker_max_per_reply,
                }
            )
            self.memory_panel.set_scope(self.current_scope() or "Mặc định toàn cục")
            self._has_api_key = bool(has_api_key)
            self._masked_api_key = masked_api_key or mask_api_key("")
            self._has_fallback_api_key = bool(has_fallback_api_key)
            self._masked_fallback_api_key = masked_fallback_api_key or ""
            self._has_shadow_api_key = bool(has_shadow_api_key)
            self._masked_shadow_api_key = masked_shadow_api_key or ""
            self._clear_api_key = False
            self._clear_fallback_api_key = False
            self._clear_shadow_api_key = False
            self.shadow_key_input.blockSignals(True)
            self.shadow_key_input.clear()
            self.shadow_key_input.blockSignals(False)
            self._update_shadow_key_status()

            self.enabled_toggle_btn.blockSignals(True)
            self.enabled_toggle_btn.setChecked(bool(settings.enabled))
            self.enabled_toggle_btn.blockSignals(False)
            self._on_master_toggled(bool(settings.enabled))

            p_idx = max(0, self.provider_combo.findData(settings.provider))
            self.provider_combo.blockSignals(True)
            self.provider_combo.setCurrentIndex(p_idx)
            self.provider_combo.blockSignals(False)
            self._populate_models(self.model_combo, settings.provider, settings.model)
            shadow_provider_index = max(
                0, self.shadow_provider_combo.findData(settings.shadow_profiler_provider or "")
            )
            self.shadow_provider_combo.blockSignals(True)
            self.shadow_provider_combo.setCurrentIndex(shadow_provider_index)
            self.shadow_provider_combo.blockSignals(False)
            self._populate_shadow_models(
                self._effective_shadow_provider(), settings.shadow_profiler_model
            )
            self.shadow_base_url_input.blockSignals(True)
            self.shadow_base_url_input.setText(settings.shadow_profiler_base_url)
            self.shadow_base_url_input.blockSignals(False)
            self.shadow_base_url_input.setPlaceholderText(self._shadow_base_url_placeholder())
            self._update_shadow_model_ui()
            self.base_url_input.blockSignals(True)
            self.base_url_input.setText(settings.base_url)
            self.base_url_input.blockSignals(False)
            self.base_url_input.setPlaceholderText(self._base_url_placeholder(settings.provider))
            self.api_key_input.blockSignals(True)
            self.api_key_input.clear()
            self.api_key_input.blockSignals(False)
            self.api_key_input.setEnabled(settings.provider != "ollama")
            self.clear_key_btn.setEnabled(settings.provider != "ollama")

            self.fallback_enabled_check.blockSignals(True)
            self.fallback_enabled_check.setChecked(bool(settings.fallback_enabled))
            self.fallback_enabled_check.blockSignals(False)
            self._on_fallback_toggled(bool(settings.fallback_enabled))

            fb_idx = max(0, self.fb_provider_combo.findData(settings.fallback_provider))
            self.fb_provider_combo.blockSignals(True)
            self.fb_provider_combo.setCurrentIndex(fb_idx)
            self.fb_provider_combo.blockSignals(False)
            self._populate_models(self.fb_model_combo, settings.fallback_provider, settings.fallback_model)
            self.fb_base_url_input.blockSignals(True)
            self.fb_base_url_input.setText(settings.fallback_base_url)
            self.fb_base_url_input.blockSignals(False)
            self.fb_base_url_input.setPlaceholderText(self._base_url_placeholder(settings.fallback_provider))
            self.fb_key_input.blockSignals(True)
            self.fb_key_input.clear()
            self.fb_key_input.blockSignals(False)
            self.fb_key_input.setEnabled(settings.fallback_provider != "ollama")
            self.fb_clear_key_btn.setEnabled(settings.fallback_provider != "ollama")

            self._update_key_status_labels()
            self.commands_input.blockSignals(True)
            self.commands_input.setText(format_commands(settings.commands))
            self.commands_input.blockSignals(False)
            self._refresh_commands_preview()

            for w, val in (
                (self.temperature_spin, float(settings.temperature)),
                (self.history_limit_spin, int(settings.history_limit)),
                (self.cooldown_spin, int(settings.cooldown_seconds)),
            ):
                w.blockSignals(True)
                w.setValue(val)
                w.blockSignals(False)

            budget_val = clamp_input_budget(settings.input_token_budget)
            budget_idx = max(0, self.input_budget_combo.findData(budget_val))
            self.input_budget_combo.blockSignals(True)
            self.input_budget_combo.setCurrentIndex(budget_idx)
            self.input_budget_combo.blockSignals(False)
            self._update_budget_warning()
            self._refresh_thinking_efforts()

            self.thinking_mode_combo.blockSignals(True)
            self.thinking_mode_combo.setCurrentIndex(max(0, self.thinking_mode_combo.findData(settings.thinking_mode)))
            self.thinking_mode_combo.blockSignals(False)
            self._set_thinking_effort(settings.thinking_effort)
            self._update_thinking_hint()

            for chk, val in (
                (self.quote_reply_check, bool(settings.quote_reply)),
                (self.include_sender_check, bool(settings.include_sender_name)),
                (self.split_long_check, bool(settings.split_long_messages)),
                (self.strip_thinking_check, bool(settings.strip_thinking)),
                (self.companion_mode_check, bool(settings.companion_mode)),
                (self.companion_humanizer_check, bool(settings.companion_humanizer_enabled)),
                (self.companion_shadow_check, bool(settings.companion_shadow_profiler_enabled)),
            ):
                chk.blockSignals(True)
                chk.setChecked(val)
                chk.blockSignals(False)

            for edit, text in (
                (self.soul_edit, settings.soul_prompt),
                (self.memory_edit, settings.memory_prompt),
                (self.scope_edit, settings.scope_prompt),
            ):
                edit.blockSignals(True)
                edit.setPlainText(text)
                edit.blockSignals(False)
            self.prompts_page.load_from_settings(settings)
            self.prompts_page.set_scope(self.current_scope())
            self._on_prompt_edited()
            self._refresh_summary_chips()
            self._refresh_privacy_badge()
        finally:
            self._loading = False
        self._set_dirty(False)

    # =========================================================================
    # Signal Emitters & Async Result Callbacks
    # =========================================================================
    def _emit_save(self) -> None:
        self._set_dirty(False)
        self.settingsSaved.emit(self.current_payload())

    def _emit_ping(self, *, is_fallback: bool) -> None:
        payload = self.current_payload()
        payload["isFallback"] = is_fallback
        btn = self.ping_fb_btn if is_fallback else self.ping_primary_btn
        btn.setEnabled(False)
        btn.setText("Đang kiểm tra...")
        self.testConnectionRequested.emit(payload)

    def _emit_scan(self, *, is_fallback: bool) -> None:
        payload = self.current_payload()
        payload["isFallback"] = is_fallback
        btn = self.scan_fb_btn if is_fallback else self.scan_primary_btn
        btn.setEnabled(False)
        btn.setText("Đang quét...")
        self.scanModelsRequested.emit(payload)

    def set_ping_result(self, is_fallback: bool, ok: bool, message: str) -> None:
        btn = self.ping_fb_btn if is_fallback else self.ping_primary_btn
        badge = self.fallback_ping_badge if is_fallback else self.primary_ping_badge
        btn.setEnabled(True)
        btn.setText("Test kết nối dự phòng" if is_fallback else "Test kết nối")
        badge.setText(message)
        name = "BadgeSuccess" if ok else "BadgeDanger"
        if badge.objectName() != name:
            badge.setObjectName(name)
            badge.style().unpolish(badge)
            badge.style().polish(badge)

    def set_scanned_models(self, is_fallback: bool, models: list[dict[str, str]], is_live: bool) -> None:
        btn = self.scan_fb_btn if is_fallback else self.scan_primary_btn
        btn.setEnabled(True)
        btn.setText("Quét Model")
        combo = self.fb_model_combo if is_fallback else self.model_combo
        provider = str((self.fb_provider_combo if is_fallback else self.provider_combo).currentData() or "gemini")
        current = self._combo_model_id(combo)
        self._populate_models(combo, provider, selected_model=current, models=models)
        if not is_live and not models:
            self._populate_models(combo, provider, selected_model=current)
        self._refresh_summary_chips()

    def _choose_simulation_files(self) -> None:
        if not self.sim_send_btn.isEnabled():
            return
        paths, _selected_filter = QFileDialog.getOpenFileNames(
            self,
            "Chọn tệp cho AI thử nghiệm",
            "",
            _SIMULATION_FILE_FILTER,
        )
        if not paths:
            return
        settings = AiSettings.from_dict(self.current_payload())
        max_bytes = settings.media_max_file_mb * 1024 * 1024
        seen = {str(Path(path).expanduser().resolve()).casefold() for path in self._simulation_attachments}
        accepted: list[str] = []
        errors: list[str] = []
        for raw_path in paths:
            try:
                path = Path(raw_path).expanduser().resolve()
            except (OSError, RuntimeError, ValueError):
                errors.append(f"{Path(raw_path).name}: không thể đọc đường dẫn.")
                continue
            key = str(path).casefold()
            if key in seen:
                errors.append(f"{path.name}: tệp đã được đính kèm.")
                continue
            if len(self._simulation_attachments) + len(accepted) >= _MAX_SIMULATION_ATTACHMENTS:
                errors.append(f"Chỉ được đính kèm tối đa {_MAX_SIMULATION_ATTACHMENTS} tệp mỗi lần.")
                continue
            if path.suffix.casefold() not in SUPPORTED_MEDIA_SUFFIXES:
                errors.append(f"{path.name}: định dạng chưa được hỗ trợ.")
                continue
            try:
                size = path.stat().st_size
            except OSError:
                errors.append(f"{path.name}: không thể đọc tệp.")
                continue
            if not path.is_file() or size <= 0:
                errors.append(f"{path.name}: tệp rỗng hoặc không phải tệp thường.")
                continue
            if size > max_bytes:
                errors.append(f"{path.name}: vượt quá {settings.media_max_file_mb} MB.")
                continue
            seen.add(key)
            accepted.append(str(path))
        self._simulation_attachments.extend(accepted)
        self._refresh_simulation_attachments()
        if errors:
            self.sim_log.appendPlainText("Lỗi đính kèm: " + "\n".join(errors) + "\n")

    @staticmethod
    def _attachment_size_label(size: int) -> str:
        if size < 1024 * 1024:
            return f"{max(1, size // 1024)} KB"
        return f"{size / (1024 * 1024):.1f} MB"

    def _refresh_simulation_attachments(self) -> None:
        _clear_chip_layout(self.sim_attachments_row)
        self._simulation_remove_buttons = []
        palette = get_palette(self._theme)
        for index, raw_path in enumerate(self._simulation_attachments):
            path = Path(raw_path)
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            chip = QFrame(self.sim_attachments_host)
            chip.setObjectName("ComposerAttachment")
            chip.setAccessibleName(f"Tệp đính kèm {path.name}")
            chip.setToolTip(path.name)
            row = QHBoxLayout(chip)
            row.setContentsMargins(7, 4, 4, 4)
            row.setSpacing(6)
            icon = QLabel(chip)
            icon.setObjectName("ComposerAttachmentIcon")
            is_image = path.suffix.casefold() in {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".avif", ".heic", ".heif"}
            icon.setPixmap(render_icon_pixmap("image" if is_image else "file", palette["text_secondary"], size=18))
            name = QLabel(path.name, chip)
            name.setObjectName("ComposerAttachmentName")
            name.setTextFormat(Qt.TextFormat.PlainText)
            name.setMaximumWidth(190)
            name.setText(name.fontMetrics().elidedText(path.name, Qt.TextElideMode.ElideRight, 190))
            meta = QLabel(self._attachment_size_label(size), chip)
            meta.setObjectName("ComposerAttachmentMeta")
            row.addWidget(icon)
            row.addWidget(name)
            row.addWidget(meta)
            remove = QPushButton("×", chip)
            remove.setObjectName("SmallAction")
            remove.setFixedSize(26, 26)
            remove.setAccessibleName(f"Gỡ tệp {path.name}")
            remove.setToolTip(f"Gỡ {path.name}")
            remove.setCursor(Qt.PointingHandCursor)
            remove.setEnabled(self.sim_send_btn.isEnabled())
            remove.clicked.connect(lambda _checked=False, position=index: self._remove_simulation_attachment(position))
            row.addWidget(remove)
            self._simulation_remove_buttons.append(remove)
            self.sim_attachments_row.addWidget(chip)
        self.sim_attachments_row.addStretch(1)
        self.sim_attachments_scroll.setVisible(bool(self._simulation_attachments))

    def _remove_simulation_attachment(self, index: int) -> None:
        if not self.sim_send_btn.isEnabled() or not 0 <= index < len(self._simulation_attachments):
            return
        del self._simulation_attachments[index]
        self._refresh_simulation_attachments()

    def _set_simulation_busy(self, busy: bool) -> None:
        self.sim_send_btn.setEnabled(not busy)
        self.sim_send_btn.setText("Đang trả lời..." if busy else "Gửi thử")
        self.sim_attach_btn.setEnabled(not busy)
        for button in self._simulation_remove_buttons:
            button.setEnabled(not busy)

    def _emit_simulate(self) -> None:
        if not self.sim_send_btn.isEnabled():
            return
        text = self.sim_input.text().strip()
        if not text and not self._simulation_attachments:
            return
        message = text or "Hãy phân tích các tệp đính kèm."
        payload = self.current_payload()
        payload["message"] = message
        payload["attachments"] = list(self._simulation_attachments)
        self.sim_input.clear()
        self.sim_log.appendPlainText(f"Bạn: {message}")
        if self._simulation_attachments:
            names = ", ".join(Path(path).name for path in self._simulation_attachments)
            self.sim_log.appendPlainText(f"Đính kèm: {names}")
        self._set_simulation_busy(True)
        self.simulateRequested.emit(payload)

    def append_simulation_result(self, ok: bool, text: str) -> None:
        self._set_simulation_busy(False)
        if ok:
            self._simulation_attachments.clear()
            self._refresh_simulation_attachments()
        prefix = "AI" if ok else "Lỗi AI"
        self.sim_log.appendPlainText(f"{prefix}: {text}\n")
