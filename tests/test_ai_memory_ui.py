from __future__ import annotations

from notistalker.ai import AiSettings
from notistalker.ui.ai_feature_panels import MemoryPanel
from notistalker.ui.ai_page import AiPage


def test_memory_panel_ai_edit_toggle_defaults_off_and_emits(qtbot):
    panel = MemoryPanel()
    qtbot.addWidget(panel)
    panel.show()
    assert not panel.ai_edit_check.isChecked()
    panel.set_settings({"ai_edit": True})
    assert panel.ai_edit_check.isChecked()
    emitted: list[bool] = []
    panel.aiEditToggled.connect(emitted.append)
    panel.ai_edit_check.setChecked(False)
    assert emitted == [False]


def test_ai_page_filters_efforts_and_serializes_ai_edit(qtbot):
    page = AiPage()
    qtbot.addWidget(page)
    page.load_settings(
        AiSettings(),
        has_api_key=False,
        masked_api_key="",
        has_fallback_api_key=False,
        masked_fallback_api_key="",
    )

    page.provider_combo.setCurrentIndex(max(0, page.provider_combo.findData("openai")))
    page._populate_models(page.model_combo, "openai", "gpt-5-pro")
    page._refresh_thinking_efforts()
    assert [page.thinking_effort_combo.itemData(i) for i in range(page.thinking_effort_combo.count())] == ["high"]

    page.provider_combo.setCurrentIndex(max(0, page.provider_combo.findData("custom")))
    assert page._nearest_effort("max", ["minimal", "low", "medium", "high"]) == "high"

    page._populate_models(page.model_combo, "custom", "my-custom-model")
    page._refresh_thinking_efforts()
    assert page.thinking_effort_combo.count() == 7

    page.memory_panel.ai_edit_check.setChecked(True)
    assert page.current_payload()["features"]["memory"]["aiEdit"] is True
    page.close()
