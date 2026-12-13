from __future__ import annotations

from notistalker.ai import AiSettings
from notistalker.ui.ai_page import AiPage


def test_ai_page_thinking_controls_and_face_tab(qtbot):
    page = AiPage()
    qtbot.addWidget(page)
    page.resize(680, 720)
    page.show()
    qtbot.waitExposed(page)
    assert len(page._assistant_tab_meta) == 5
    assert page._assistant_tab_meta[-1][0] == "Khuôn mặt"
    assert page.assistant_stack.count() == 5
    page.load_settings(
        AiSettings(thinking_mode="enabled", thinking_effort="high", face_enabled=True, face_similarity_threshold=0.65),
        has_api_key=False, masked_api_key="", has_fallback_api_key=False, masked_fallback_api_key="",
    )
    assert page.thinking_mode_combo.currentData() == "enabled"
    assert page.thinking_effort_combo.currentData() == "high"
    payload = page.current_payload()
    assert payload["thinkingMode"] == "enabled"
    assert payload["thinkingEffort"] == "high"
    assert payload["faceEnabled"] is True
    assert payload["faceSimilarityThreshold"] == 0.65
    assert page.face_page.minimumWidth() <= 680


def test_face_page_real_payload_and_label_signal(qtbot):
    page = AiPage()
    qtbot.addWidget(page)
    face = page.face_page
    face.set_status({"state": "ready", "configured_enabled": True, "enabled": True, "auto_label": True, "similarity_threshold": 0.60})
    face.set_clusters({"items": [{
        "cluster_id": 1, "label": "unknown_01", "prompt_label": "Ngườii lạ #01",
        "display_name": "", "sample_count": 3, "pending_count": 1,
    }], "total": 1})
    face.set_cluster_detail({
        "cluster": {"cluster_id": 1, "label": "unknown_01", "user_id": "", "display_name": ""},
        "samples": [], "suggestions": [],
    })
    assert face.detail_card.isVisible() or not face.detail_card.isHidden()
    emitted = []
    face.labelRequested.connect(lambda *args: emitted.append(args))
    face.uid_input.setText("user-1")
    face.name_input.setText("Trần Nam")
    face._save_label()
    assert emitted == [(1, "user-1", "Trần Nam")]
