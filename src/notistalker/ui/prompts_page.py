from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..prompt_store import (
    DEFAULT_SCOPE_PROMPT,
    DEFAULT_SOUL_PROMPT,
    PROMPT_BY_KEY,
    PROMPT_DEFINITIONS,
    build_prompt_export,
    effective_system_prompt,
    history_label,
    is_system_prompt_overridden,
    make_prompt_preset,
    normalize_prompt_history,
    normalize_prompt_presets,
    normalize_prompt_snapshot,
    normalize_system_prompt_overrides,
    parse_prompt_import,
    preset_snapshot,
    snapshot_from_settings,
)


class PromptsPage(QWidget):
    """Central editor for user prompts, editable system prompts, presets and history."""

    saveRequested = Signal(dict)
    valuesChanged = Signal(dict)
    previewRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._theme = "light"
        self._loading = False
        self._presets: list[dict[str, Any]] = []
        self._history: list[dict[str, Any]] = []
        self._active_preset = ""
        self._system_overrides: dict[str, str] = {}
        self._current_system_key = PROMPT_DEFINITIONS[0].key
        self._thread_scope = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setObjectName("AiInnerScroll")
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        content = QWidget()
        content.setObjectName("AiInnerScrollHost")
        scroll.setWidget(content)
        outer.addWidget(scroll)

        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 4, 12)
        layout.setSpacing(14)

        self.scope_hint = QLabel(
            "Đang dùng mặc định toàn cục. Chuyển phạm vi ở thanh trên để tùy chỉnh riêng cho một hội thoại.",
            content,
        )
        self.scope_hint.setObjectName("Muted")
        self.scope_hint.setWordWrap(True)
        layout.addWidget(self.scope_hint)

        layout.addWidget(self._build_presets_card(content))
        layout.addWidget(self._build_user_prompts_card(content))
        layout.addWidget(self._build_system_prompt_card(content))
        layout.addWidget(self._build_history_card(content))
        layout.addWidget(self._build_preview_card(content))

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.status_label = QLabel("Sẵn sàng.", content)
        self.status_label.setObjectName("Muted")
        self.status_label.setWordWrap(True)
        actions.addWidget(self.status_label, 1)
        self.save_btn = QPushButton("Lưu thư viện prompt", content)
        self.save_btn.setObjectName("Primary")
        self.save_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.clicked.connect(lambda: self.saveRequested.emit(self.current_payload()))
        actions.addWidget(self.save_btn)
        layout.addLayout(actions)
        layout.addStretch(1)

    @staticmethod
    def _card_header(title: str, subtitle: str, parent: QWidget) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(3)
        title_label = QLabel(title, parent)
        title_label.setObjectName("SectionTitle")
        subtitle_label = QLabel(subtitle, parent)
        subtitle_label.setObjectName("Muted")
        subtitle_label.setWordWrap(True)
        box.addWidget(title_label)
        box.addWidget(subtitle_label)
        return box

    def _build_presets_card(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        layout.addLayout(
            self._card_header(
                "Bộ prompt mẫu",
                "Chọn nhanh một bộ prompt đã lưu, hoặc tạo/nhân bản bộ hiện tại. Bộ prompt gồm nhân cách, tri thức, quy tắc và các prompt hệ thống.",
                card,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.preset_combo = QComboBox(card)
        self.preset_combo.setMinimumWidth(220)
        row.addWidget(self.preset_combo, 1)

        self.apply_preset_btn = QPushButton("Áp dụng", card)
        self.apply_preset_btn.setObjectName("SmallAction")
        self.apply_preset_btn.clicked.connect(self._apply_selected_preset)
        row.addWidget(self.apply_preset_btn)

        self.new_preset_btn = QPushButton("Lưu bộ mới", card)
        self.new_preset_btn.setObjectName("SmallAction")
        self.new_preset_btn.clicked.connect(self._create_preset)
        row.addWidget(self.new_preset_btn)

        self.duplicate_preset_btn = QPushButton("Nhân bản", card)
        self.duplicate_preset_btn.setObjectName("SmallAction")
        self.duplicate_preset_btn.clicked.connect(self._duplicate_preset)
        row.addWidget(self.duplicate_preset_btn)

        self.delete_preset_btn = QPushButton("Xóa", card)
        self.delete_preset_btn.setObjectName("SmallAction")
        self.delete_preset_btn.clicked.connect(self._delete_preset)
        row.addWidget(self.delete_preset_btn)
        layout.addLayout(row)

        io_row = QHBoxLayout()
        io_row.setSpacing(8)
        self.export_btn = QPushButton("Xuất JSON…", card)
        self.export_btn.setObjectName("SmallAction")
        self.export_btn.clicked.connect(self._export_json)
        io_row.addWidget(self.export_btn)
        self.import_btn = QPushButton("Nhập JSON…", card)
        self.import_btn.setObjectName("SmallAction")
        self.import_btn.clicked.connect(self._import_json)
        io_row.addWidget(self.import_btn)
        io_row.addStretch(1)
        layout.addLayout(io_row)
        return card

    def _build_user_prompts_card(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        layout.addLayout(
            self._card_header(
                "Nhân cách & tri thức của bạn",
                "Luôn được ưu tiên cao trong prompt: AI phải giữ đúng vai trò, giọng điệu và dựa vào tri thức này.",
                card,
            )
        )

        self.soul_title = QLabel("Nhân cách (SOUL)", card)
        self.soul_title.setObjectName("LimitTitle")
        self.soul_edit = QPlainTextEdit(card)
        self.soul_edit.setObjectName("AiPromptEdit")
        self.soul_edit.setMinimumHeight(95)
        self.soul_edit.setPlaceholderText(DEFAULT_SOUL_PROMPT)
        self.soul_edit.textChanged.connect(self._on_user_prompt_changed)
        layout.addWidget(self.soul_title)
        layout.addWidget(self.soul_edit)

        self.memory_title = QLabel("Tri thức nền (MEMORY)", card)
        self.memory_title.setObjectName("LimitTitle")
        self.memory_edit = QPlainTextEdit(card)
        self.memory_edit.setObjectName("AiPromptEdit")
        self.memory_edit.setMinimumHeight(95)
        self.memory_edit.setPlaceholderText("Thông tin sản phẩm, FAQ, ghi chú, dữ liệu bạn muốn AI dựa vào để trả lời…")
        self.memory_edit.textChanged.connect(self._on_user_prompt_changed)
        layout.addWidget(self.memory_title)
        layout.addWidget(self.memory_edit)

        self.scope_title = QLabel("Quy tắc bổ sung (SCOPE)", card)
        self.scope_title.setObjectName("LimitTitle")
        self.scope_edit = QPlainTextEdit(card)
        self.scope_edit.setObjectName("AiPromptEdit")
        self.scope_edit.setMinimumHeight(80)
        self.scope_edit.setPlaceholderText(DEFAULT_SCOPE_PROMPT)
        self.scope_edit.textChanged.connect(self._on_user_prompt_changed)
        layout.addWidget(self.scope_title)
        layout.addWidget(self.scope_edit)

        self.user_counts_label = QLabel("", card)
        self.user_counts_label.setObjectName("Muted")
        layout.addWidget(self.user_counts_label)
        return card

    def _build_system_prompt_card(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        layout.addLayout(
            self._card_header(
                "Prompt hệ thống (chính & phụ)",
                "Có thể xem, sửa và khôi phục mặc định từng prompt. Giữ các quy tắc an toàn cốt lõi; biến trong {{...}} do ứng dụng tự điền.",
                card,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.system_combo = QComboBox(card)
        self.system_combo.setMinimumWidth(260)
        for definition in PROMPT_DEFINITIONS:
            group = "Chính" if definition.group == "main" else "Phụ"
            self.system_combo.addItem(f"[{group}] {definition.title}", definition.key)
        self.system_combo.currentIndexChanged.connect(self._on_system_selected)
        row.addWidget(self.system_combo, 1)
        self.reset_system_btn = QPushButton("Khôi phục mặc định", card)
        self.reset_system_btn.setObjectName("SmallAction")
        self.reset_system_btn.clicked.connect(self._reset_system_prompt)
        row.addWidget(self.reset_system_btn)
        layout.addLayout(row)

        self.system_desc_label = QLabel("", card)
        self.system_desc_label.setObjectName("Muted")
        self.system_desc_label.setWordWrap(True)
        layout.addWidget(self.system_desc_label)

        self.system_status_label = QLabel("", card)
        self.system_status_label.setObjectName("Muted")
        layout.addWidget(self.system_status_label)

        self.system_edit = QPlainTextEdit(card)
        self.system_edit.setObjectName("AiPromptEdit")
        self.system_edit.setMinimumHeight(170)
        self.system_edit.textChanged.connect(self._on_system_prompt_changed)
        layout.addWidget(self.system_edit)

        self.system_placeholder_label = QLabel("", card)
        self.system_placeholder_label.setObjectName("Muted")
        self.system_placeholder_label.setWordWrap(True)
        layout.addWidget(self.system_placeholder_label)
        return card

    def _build_history_card(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        layout.addLayout(
            self._card_header(
                "Lịch sử thay đổi & hoàn tác",
                "Mỗi lần lưu prompt khác đi, bản trước được giữ lại. Chọn một bản để khôi phục, rồi bấm Lưu.",
                card,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        self.history_combo = QComboBox(card)
        self.history_combo.setMinimumWidth(240)
        row.addWidget(self.history_combo, 1)
        self.restore_history_btn = QPushButton("Khôi phục bản này", card)
        self.restore_history_btn.setObjectName("SmallAction")
        self.restore_history_btn.clicked.connect(self._restore_selected_history)
        row.addWidget(self.restore_history_btn)
        self.undo_btn = QPushButton("Hoàn tác nhanh", card)
        self.undo_btn.setObjectName("SmallAction")
        self.undo_btn.clicked.connect(self._quick_undo)
        row.addWidget(self.undo_btn)
        layout.addLayout(row)
        return card

    def _build_preview_card(self, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        header_row = QHBoxLayout()
        header_row.addLayout(
            self._card_header(
                "Xem trước prompt hoàn chỉnh",
                "Prompt thực tế sẽ gửi AI, dùng ngữ cảnh mẫu an toàn (không lấy dữ liệu chat thật).",
                card,
            ),
            1,
        )
        self.preview_btn = QPushButton("Xem trước", card)
        self.preview_btn.setObjectName("SmallAction")
        self.preview_btn.clicked.connect(self.previewRequested.emit)
        header_row.addWidget(self.preview_btn, 0, Qt.AlignTop)
        layout.addLayout(header_row)
        self.preview_edit = QPlainTextEdit(card)
        self.preview_edit.setObjectName("AiPromptEdit")
        self.preview_edit.setReadOnly(True)
        self.preview_edit.setMinimumHeight(190)
        self.preview_edit.setPlaceholderText("Bấm Xem trước để xem prompt hoàn chỉnh…")
        layout.addWidget(self.preview_edit)
        return card

    # ------------------------------------------------------------------
    # State helpers
    # ------------------------------------------------------------------
    def _snapshot(self) -> dict[str, Any]:
        return normalize_prompt_snapshot(
            {
                "soulPrompt": self.soul_edit.toPlainText().strip(),
                "memoryPrompt": self.memory_edit.toPlainText().strip(),
                "scopePrompt": self.scope_edit.toPlainText().strip(),
                "systemPrompts": self._system_overrides,
            }
        )

    def current_payload(self) -> dict[str, Any]:
        return {
            **self._snapshot(),
            "promptPresets": normalize_prompt_presets(self._presets),
            "promptHistory": normalize_prompt_history(self._history),
            "activePromptPreset": self._active_preset,
        }

    def sync_user_prompts(self, soul: str, memory: str, scope: str) -> None:
        self._loading = True
        try:
            for edit, value in (
                (self.soul_edit, soul),
                (self.memory_edit, memory),
                (self.scope_edit, scope),
            ):
                if edit.toPlainText() != value:
                    edit.blockSignals(True)
                    edit.setPlainText(value)
                    edit.blockSignals(False)
            self._refresh_user_counts()
        finally:
            self._loading = False

    def load_from_settings(self, settings: Any) -> None:
        self._loading = True
        try:
            self._presets = normalize_prompt_presets(getattr(settings, "prompt_presets", []))
            self._history = normalize_prompt_history(getattr(settings, "prompt_history", []))
            self._active_preset = str(getattr(settings, "active_prompt_preset", "") or "").strip()
            self._system_overrides = normalize_system_prompt_overrides(
                getattr(settings, "system_prompts", {})
            )
            snapshot = snapshot_from_settings(settings)
            self.soul_edit.blockSignals(True)
            self.soul_edit.setPlainText(snapshot["soulPrompt"] if snapshot["soulPrompt"] else DEFAULT_SOUL_PROMPT)
            self.soul_edit.blockSignals(False)
            self.memory_edit.blockSignals(True)
            self.memory_edit.setPlainText(snapshot["memoryPrompt"])
            self.memory_edit.blockSignals(False)
            self.scope_edit.blockSignals(True)
            self.scope_edit.setPlainText(snapshot["scopePrompt"] or DEFAULT_SCOPE_PROMPT)
            self.scope_edit.blockSignals(False)
            self._refresh_user_counts()
            self._refresh_preset_combo()
            self._refresh_history_combo()
            self._load_system_editor()
            self.status_label.setText("Đã tải thư viện prompt.")
        finally:
            self._loading = False

    def set_scope(self, thread_id: str) -> None:
        self._thread_scope = str(thread_id or "").strip()
        if self._thread_scope:
            self.scope_hint.setText(
                "Đang chỉnh prompt riêng cho hội thoại đang chọn. Bộ prompt mẫu và lịch sử vẫn là toàn cục; "
                "nội dung prompt áp dụng riêng cho hội thoại này sau khi lưu."
            )
        else:
            self.scope_hint.setText(
                "Đang dùng mặc định toàn cục. Chuyển phạm vi ở thanh trên để tùy chỉnh riêng cho một hội thoại."
            )

    def set_theme(self, theme: str) -> None:
        self._theme = "dark" if theme == "dark" else "light"

    def set_preview(self, text: str) -> None:
        self.preview_edit.setPlainText(text or "")
        self.status_label.setText("Đã cập nhật bản xem trước prompt.")

    # ------------------------------------------------------------------
    # Signals / sync
    # ------------------------------------------------------------------
    def _emit_values_changed(self) -> None:
        if self._loading:
            return
        self.valuesChanged.emit(self.current_payload())

    def _on_user_prompt_changed(self) -> None:
        self._refresh_user_counts()
        if not self._loading:
            self._active_preset = ""
            self._refresh_preset_combo()
        self._emit_values_changed()

    def _refresh_user_counts(self) -> None:
        self.user_counts_label.setText(
            f"SOUL: {len(self.soul_edit.toPlainText())} ký tự · "
            f"MEMORY: {len(self.memory_edit.toPlainText())} ký tự · "
            f"SCOPE: {len(self.scope_edit.toPlainText())} ký tự"
        )

    def _refresh_preset_combo(self) -> None:
        was_loading = self._loading
        self._loading = True
        try:
            self.preset_combo.clear()
            self.preset_combo.addItem("— Bộ prompt hiện tại —", "")
            selected_index = 0
            current_choice = self._active_preset
            for preset in self._presets:
                self.preset_combo.addItem(str(preset.get("name") or "Bộ prompt"), str(preset.get("id") or ""))
                if current_choice and preset.get("id") == current_choice:
                    selected_index = self.preset_combo.count() - 1
            self.preset_combo.setCurrentIndex(selected_index)
        finally:
            self._loading = was_loading

    def _refresh_history_combo(self) -> None:
        self.history_combo.clear()
        for entry in self._history:
            self.history_combo.addItem(history_label(entry), str(entry.get("id") or ""))
        has_history = bool(self._history)
        self.history_combo.setEnabled(has_history)
        self.restore_history_btn.setEnabled(has_history)
        self.undo_btn.setEnabled(has_history)

    def _apply_snapshot(self, snapshot: dict[str, Any], *, active_preset: str = "") -> None:
        self._loading = True
        try:
            self.soul_edit.setPlainText(snapshot.get("soulPrompt") or DEFAULT_SOUL_PROMPT)
            self.memory_edit.setPlainText(snapshot.get("memoryPrompt") or "")
            self.scope_edit.setPlainText(snapshot.get("scopePrompt") or DEFAULT_SCOPE_PROMPT)
            self._system_overrides = normalize_system_prompt_overrides(snapshot.get("systemPrompts") or {})
            self._active_preset = active_preset
            self._refresh_user_counts()
            self._refresh_preset_combo()
            self._load_system_editor()
        finally:
            self._loading = False
        self._emit_values_changed()

    # ------------------------------------------------------------------
    # Presets and JSON
    # ------------------------------------------------------------------
    def _apply_selected_preset(self) -> None:
        preset_id = str(self.preset_combo.currentData() or "")
        preset = next((item for item in self._presets if item.get("id") == preset_id), None)
        if preset is None:
            self.status_label.setText("Chưa chọn bộ prompt mẫu.")
            return
        self._apply_snapshot(preset_snapshot(preset), active_preset=preset_id)
        self.status_label.setText(f"Đã áp dụng bộ prompt “{preset.get('name')}”. Bấm Lưu để ghi nhận.")

    def _create_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "Lưu bộ prompt", "Tên bộ prompt:")
        if not ok:
            return
        try:
            preset = make_prompt_preset(name, self._snapshot())
        except ValueError as error:
            QMessageBox.warning(self, "Bộ prompt", str(error))
            return
        self._presets = normalize_prompt_presets([*self._presets, preset])
        self._active_preset = preset["id"]
        self._refresh_preset_combo()
        self.status_label.setText(f"Đã tạo bộ prompt “{preset['name']}”. Bấm Lưu để ghi nhận.")
        self._emit_values_changed()

    def _duplicate_preset(self) -> None:
        preset_id = str(self.preset_combo.currentData() or "")
        source = next((item for item in self._presets if item.get("id") == preset_id), None)
        snapshot = preset_snapshot(source) if source is not None else self._snapshot()
        default_name = f"{source.get('name')} (bản sao)" if source is not None else "Bộ prompt hiện tại (bản sao)"
        name, ok = QInputDialog.getText(self, "Nhân bản bộ prompt", "Tên bộ prompt mới:", text=default_name)
        if not ok:
            return
        try:
            preset = make_prompt_preset(name, snapshot)
        except ValueError as error:
            QMessageBox.warning(self, "Bộ prompt", str(error))
            return
        self._presets = normalize_prompt_presets([*self._presets, preset])
        self._active_preset = preset["id"]
        self._refresh_preset_combo()
        self.status_label.setText(f"Đã nhân bản thành “{preset['name']}”. Bấm Lưu để ghi nhận.")
        self._emit_values_changed()

    def _delete_preset(self) -> None:
        preset_id = str(self.preset_combo.currentData() or "")
        if not preset_id:
            self.status_label.setText("Chưa chọn bộ prompt mẫu để xóa.")
            return
        self._presets = [item for item in self._presets if item.get("id") != preset_id]
        if self._active_preset == preset_id:
            self._active_preset = ""
        self._refresh_preset_combo()
        self.status_label.setText("Đã xóa bộ prompt mẫu. Bấm Lưu để ghi nhận.")
        self._emit_values_changed()

    def _export_json(self) -> None:
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "Xuất bộ prompt",
            "notistalker-prompts.json",
            "JSON (*.json)",
        )
        if not path:
            return
        try:
            payload = build_prompt_export(self._snapshot(), self._presets)
            Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as error:
            QMessageBox.warning(self, "Xuất prompt", f"Không thể xuất tệp: {error}")
            return
        self.status_label.setText(f"Đã xuất prompt ra {Path(path).name}.")

    def _import_json(self) -> None:
        path, _selected = QFileDialog.getOpenFileName(
            self,
            "Nhập bộ prompt",
            "",
            "JSON (*.json)",
        )
        if not path:
            return
        try:
            parsed = parse_prompt_import(Path(path).read_text(encoding="utf-8"))
        except Exception as error:
            QMessageBox.warning(self, "Nhập prompt", f"Không thể nhập tệp: {error}")
            return
        merged = normalize_prompt_presets([*self._presets, *parsed.get("presets", [])])
        self._presets = merged
        self._apply_snapshot(parsed["snapshot"])
        self.status_label.setText(
            f"Đã nhập prompt từ {Path(path).name}. Bấm Lưu để ghi nhận."
        )

    # ------------------------------------------------------------------
    # System prompts
    # ------------------------------------------------------------------
    def _on_system_selected(self, _index: int) -> None:
        self._current_system_key = str(self.system_combo.currentData() or PROMPT_DEFINITIONS[0].key)
        self._load_system_editor()
        self._emit_values_changed()

    def _load_system_editor(self) -> None:
        key = self._current_system_key
        definition = PROMPT_BY_KEY.get(key)
        if definition is None:
            return
        was_loading = self._loading
        self._loading = True
        try:
            index = self.system_combo.findData(key)
            if index >= 0 and self.system_combo.currentIndex() != index:
                self.system_combo.blockSignals(True)
                self.system_combo.setCurrentIndex(index)
                self.system_combo.blockSignals(False)
            text = effective_system_prompt(key, self._system_overrides)
            self.system_desc_label.setText(definition.description)
            self.system_status_label.setText(
                "Đang tùy chỉnh (khác mặc định)."
                if is_system_prompt_overridden(key, text, self._system_overrides)
                else "Đang dùng mặc định."
            )
            self.system_edit.blockSignals(True)
            self.system_edit.setPlainText(text)
            self.system_edit.blockSignals(False)
            if definition.placeholders:
                self.system_placeholder_label.setText(
                    f"Biến ứng dụng tự điền: {definition.placeholders}. Đây là các chỗ giữ chỗ, đừng xóa."
                )
            else:
                self.system_placeholder_label.setText("Prompt này không có biến tự điền.")
            self.reset_system_btn.setEnabled(is_system_prompt_overridden(key, text, self._system_overrides))
        finally:
            self._loading = was_loading

    def _on_system_prompt_changed(self) -> None:
        if self._loading:
            return
        key = self._current_system_key
        definition = PROMPT_BY_KEY.get(key)
        if definition is None:
            return
        text = self.system_edit.toPlainText().strip()
        if text and text != definition.default:
            self._system_overrides[key] = text
        else:
            self._system_overrides.pop(key, None)
        overridden = is_system_prompt_overridden(key, text, self._system_overrides)
        self.system_status_label.setText(
            "Đang tùy chỉnh (khác mặc định)." if overridden else "Đang dùng mặc định."
        )
        self.reset_system_btn.setEnabled(overridden)
        self._emit_values_changed()

    def _reset_system_prompt(self) -> None:
        key = self._current_system_key
        definition = PROMPT_BY_KEY.get(key)
        if definition is None:
            return
        self._system_overrides.pop(key, None)
        self._load_system_editor()
        self.status_label.setText(f"Đã đặt lại “{definition.title}” về mặc định. Bấm Lưu để ghi nhận.")
        self._emit_values_changed()

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------
    def _restore_selected_history(self) -> None:
        entry_id = str(self.history_combo.currentData() or "")
        entry = next((item for item in self._history if item.get("id") == entry_id), None)
        if entry is None:
            self.status_label.setText("Chưa chọn bản lịch sử.")
            return
        self._apply_snapshot(entry.get("snapshot") or {})
        self.status_label.setText("Đã khôi phục bản lịch sử vào trình soạn. Bấm Lưu để áp dụng.")

    def _quick_undo(self) -> None:
        if not self._history:
            self.status_label.setText("Chưa có lịch sử để hoàn tác.")
            return
        self.history_combo.setCurrentIndex(0)
        self._restore_selected_history()
