from __future__ import annotations

from notistalker.app import Controller
from notistalker.paths import AppPaths
from notistalker.ui.ai_page import AiPage


def test_ai_page_prompts_tab_syncs_preview_and_saves_library(qtbot):
    page = AiPage()
    qtbot.addWidget(page)
    assert page._sub_tab_meta[-1][0] == "Prompts"
    assert page.sub_stack.count() == 7

    page.soul_edit.setPlainText("Bạn là trợ lý hài hước, xưng 'mình'.")
    assert page.prompts_page.soul_edit.toPlainText() == "Bạn là trợ lý hài hước, xưng 'mình'."

    page.prompts_page.memory_edit.setPlainText("Tri thức mới: bảo hành 12 tháng.")
    assert page.memory_edit.toPlainText() == "Tri thức mới: bảo hành 12 tháng."

    index = page.prompts_page.system_combo.findData("chat_output")
    page.prompts_page.system_combo.setCurrentIndex(index)
    page.prompts_page.system_edit.setPlainText("OUTPUT_UI")
    payload = page.current_payload()
    assert payload["systemPrompts"]["chat_output"] == "OUTPUT_UI"

    page.prompts_page.preview_btn.click()
    preview = page.prompts_page.preview_edit.toPlainText()
    assert "Bạn là trợ lý hài hước" in preview
    assert "Tri thức mới: bảo hành 12 tháng." in preview
    assert "OUTPUT_UI" in preview

    saved = []
    page.promptLibrarySaved.connect(saved.append)
    page.prompts_page.save_btn.click()
    assert saved
    assert saved[-1]["systemPrompts"]["chat_output"] == "OUTPUT_UI"
    assert saved[-1]["soulPrompt"] == "Bạn là trợ lý hài hước, xưng 'mình'."
    page.close()


def test_controller_records_prompt_history_and_scoped_override(qtbot, tmp_path):
    controller = Controller(AppPaths(tmp_path))
    qtbot.addWidget(controller.window)
    original_soul = controller.ai_settings.soul_prompt
    payload = controller.ai_settings.to_dict()
    payload["soulPrompt"] = "Nhân cách toàn cục mới"
    controller.apply_ai_settings(payload, notify=False)
    assert controller.ai_settings.soul_prompt == "Nhân cách toàn cục mới"
    assert controller.ai_settings.prompt_history[0]["snapshot"]["soulPrompt"] == original_soul

    thread_id = "thread-prompt-test"
    controller.storage.apply_event(
        {
            "eventId": "event-prompt-scope",
            "connectionId": "connection-prompt-scope",
            "seq": 1,
            "eventType": "message",
            "accountId": controller.account_id,
            "normalized": {
                "messageId": "message-prompt-scope",
                "threadId": thread_id,
                "threadKind": "user",
                "senderId": "sender-prompt-scope",
                "senderName": "Người gửi",
                "serverTsMs": 1_700_000_000_000,
                "kind": "text",
                "text": "Xin chào",
                "media": [],
            },
            "raw": {},
        }
    )
    scoped = controller.ai_settings.to_dict()
    scoped["scopeThreadId"] = thread_id
    scoped["soulPrompt"] = "Nhân cách riêng cho hội thoại"
    controller.apply_ai_settings(scoped, notify=False)
    assert controller.ai_settings.soul_prompt == "Nhân cách toàn cục mới"
    effective = controller._effective_ai_settings(thread_id)
    assert effective.soul_prompt == "Nhân cách riêng cho hội thoại"
    controller.close()
