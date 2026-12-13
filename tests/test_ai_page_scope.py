from __future__ import annotations

from PySide6.QtWidgets import QFileDialog

from notistalker.ai import AiSettings
from notistalker.ui.ai_page import AiPage


def test_ai_page_scope_selector_round_trip(qtbot):
    page = AiPage()
    qtbot.addWidget(page)
    page.set_conversation_options(
        [
            {"thread_id": "thread-1", "name": "Nhóm Dự án"},
            {"thread_id": "thread-2", "name": "Trần Quốc Bảo"},
        ]
    )
    assert page.current_scope() == ""
    emitted = []
    page.scopeChanged.connect(emitted.append)
    page.scope_combo.setCurrentIndex(1)
    assert emitted[-1] == "thread-1"
    page.set_scope("thread-2")
    assert page.current_scope() == "thread-2"
    assert page.current_payload()["scopeThreadId"] == "thread-2"
    page.set_scope("")
    assert page.current_scope() == ""
    reset = []
    page.scopeResetRequested.connect(reset.append)
    page.set_scope("thread-1")
    assert not page.scope_reset_btn.isHidden()
    page.scope_reset_btn.click()
    assert reset == ["thread-1"]
    changes = []
    page.featureSettingsChanged.connect(changes.append)
    page.memory_enabled_check.setChecked(False)
    page.auto_index_check.setChecked(False)
    assert {"memory_enabled": False} in changes
    assert {"archive_search_auto_index": False} in changes
    assert page.current_payload()["features"]["memory"]["enabled"] is False
    assert page.current_payload()["features"]["archiveSearch"]["autoIndex"] is False
    page.close()


def test_ai_page_forwards_member_context_and_google_controls(qtbot):
    page = AiPage()
    qtbot.addWidget(page)
    profile = {
        "user_id": "member-1",
        "display_name": "Thành viên A",
        "summary": "Hồ sơ mẫu",
        "summary_source": "user",
        "confidence": 0.7,
        "traits": [],
    }
    page.set_member_profiles([profile])
    page.set_context_summary({"summary": "Tóm tắt mẫu", "source_count": 3})
    page.set_google_settings(False, True, "engine-id")
    assert page.memory_panel.member_list.count() == 1
    assert page.memory_panel.profile_summary_editor.toPlainText() == "Hồ sơ mẫu"

    deleted = []
    context_changed = []
    google_changed = []
    configured = []
    page.memberTraitDeleteRequested.connect(lambda user, key: deleted.append((user, key)))
    page.contextSettingsChanged.connect(lambda threshold, recent: context_changed.append((threshold, recent)))
    page.featureSettingsChanged.connect(google_changed.append)
    page.googleConfigureRequested.connect(lambda key, cx, enabled: configured.append((key, cx, enabled)))

    page.memory_panel.memberTraitDeleteRequested.emit("member-1", "trait-1")
    page.memory_panel.context_threshold.setValue(90)
    page.memory_panel.context_recent.setValue(20)
    page.memory_panel.google_toggle.click()
    page.memory_panel.googleConfigureRequested.emit("", "engine-id", True)
    assert deleted == [("member-1", "trait-1")]
    assert (90, 20) in context_changed
    assert {"google_search_enabled": True} in google_changed
    assert configured == [("", "engine-id", True)]
    payload = page.current_payload()
    assert payload["features"]["context"]["threshold"] == 90
    assert payload["features"]["context"]["recentMessages"] == 20
    assert payload["features"]["googleSearch"]["enabled"] is True
    assert payload["features"]["googleSearch"]["cx"] == "engine-id"
    page.close()


def test_ai_page_playground_attachments_can_be_removed_and_retried(qtbot, tmp_path, monkeypatch):
    page = AiPage()
    qtbot.addWidget(page)
    attachment = tmp_path / "ghi-chú.txt"
    attachment.write_text("Nội dung thử nghiệm", encoding="utf-8")
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        lambda *_args: ([str(attachment)], ""),
    )
    emitted = []
    page.simulateRequested.connect(emitted.append)

    page.sim_attach_btn.click()
    assert page._simulation_attachments == [str(attachment.resolve())]
    assert not page.sim_attachments_scroll.isHidden()
    assert page._simulation_remove_buttons[0].accessibleName() == "Gỡ tệp ghi-chú.txt"

    page._simulation_remove_buttons[0].click()
    assert page._simulation_attachments == []
    assert page.sim_attachments_scroll.isHidden()

    page.sim_attach_btn.click()
    page.sim_send_btn.click()
    assert emitted[-1]["attachments"] == [str(attachment.resolve())]
    assert emitted[-1]["message"] == "Hãy phân tích các tệp đính kèm."
    assert not page.sim_send_btn.isEnabled()
    assert not page.sim_attach_btn.isEnabled()

    page.append_simulation_result(False, "Chưa đọc được tệp")
    assert page._simulation_attachments == [str(attachment.resolve())]
    assert page.sim_send_btn.isEnabled()
    page.append_simulation_result(True, "Đã phân tích")
    assert page._simulation_attachments == []
    assert "Đã phân tích" in page.sim_log.toPlainText()
    page.close()

def test_ai_page_shadow_profiler_model_round_trip(qtbot):
    page = AiPage()
    qtbot.addWidget(page)
    settings = AiSettings(
        provider="gemini",
        model="gemini-2.5-flash",
        shadow_profiler_provider="openai",
        shadow_profiler_model="observer-mini",
        shadow_profiler_base_url="https://proxy.local/v1",
        companion_shadow_profiler_enabled=True,
    )
    page.load_settings(
        settings,
        has_api_key=True,
        masked_api_key="****",
        has_fallback_api_key=False,
        masked_fallback_api_key="",
        has_shadow_api_key=True,
        masked_shadow_api_key="sk-****",
    )
    assert page.companion_shadow_check.isChecked() is True
    assert page.current_payload()["features"]["companion"]["shadowProfilerModel"] == "observer-mini"
    assert page.current_payload()["features"]["companion"]["shadowProfilerProvider"] == "openai"
    assert (
        page.current_payload()["features"]["companion"]["shadowProfilerBaseUrl"]
        == "https://proxy.local/v1"
    )
    assert page.shadow_provider_combo.currentData() == "openai"
    assert page.shadow_key_status_label.text().startswith("Đã lưu key Observer")
    assert page.shadow_model_badge.text() == "Tùy chỉnh"
    assert page.shadow_auto_btn.isEnabled() is True
    assert "observer-mini" in page.shadow_model_hint.text()

    page.shadow_auto_btn.click()
    assert page.current_payload()["features"]["companion"]["shadowProfilerModel"] == ""
    assert page.shadow_model_badge.text() == "Tự động"
    assert page.shadow_auto_btn.isEnabled() is False
    assert "gpt-4o-mini" in page.shadow_model_hint.text()

    page.shadow_model_combo.setEditText("observer-tiny")
    assert page.current_payload()["features"]["companion"]["shadowProfilerModel"] == "observer-tiny"
    assert page.shadow_model_badge.text() == "Tùy chỉnh"

    page.shadow_key_input.setText("sk-new-observer")
    assert page.current_payload()["shadowProfilerApiKey"] == "sk-new-observer"
    page.shadow_clear_key_btn.click()
    assert page.current_payload()["shadowProfilerApiKey"] == ""

    page.shadow_provider_combo.setCurrentIndex(page.shadow_provider_combo.findData(""))
    assert page.shadow_provider_combo.currentData() == ""
    page.close()


def test_ai_page_shadow_model_follows_provider(qtbot):
    page = AiPage()
    qtbot.addWidget(page)
    assert page.shadow_model_combo.count() > 1
    assert page.shadow_model_combo.itemData(0) == ""
    assert "gemini-2.5-flash" in page.shadow_model_combo.itemText(0)
    page.provider_combo.setCurrentIndex(page.provider_combo.findData("openai"))
    assert "gpt-4o-mini" in page.shadow_model_combo.itemText(0)
    assert page.current_payload()["features"]["companion"]["shadowProfilerModel"] == ""
    page.close()
