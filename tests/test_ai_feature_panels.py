from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFrame, QInputDialog, QLabel, QLineEdit, QPlainTextEdit, QPushButton

from notistalker.ui.ai_feature_panels import AlertPanel, ArchiveSearchPanel, MemoryPanel
from notistalker.ui.style import APP_STYLE, build_stylesheet, get_palette


MEMORY = {
    "id": "m1",
    "scope": "Nhóm Dự án",
    "subject": "Hội thoại",
    "text": "Nhóm họp tiến độ vào thứ Năm lúc 20:00; ưu tiên việc gấp trước 18:00.",
    "source": "Tin #1842 • 12/11",
    "confidence": "Cao",
}

ALERT = {
    "id": "a1",
    "title": "Deadline tài liệu đã được nhắc",
    "detail": "Nhóm Dự án • Nguyễn Minh Anh • 11:36",
    "reason": "Từ khóa: deadline, gấp",
    "source": "Mở tin #1842",
    "unread": True,
}

RESULTS = [
    {
        "id": "r1",
        "title": "Nhóm Dự án • Nguyễn Minh Anh • 11:36",
        "text": "Deadline bản tài liệu là 18:00 hôm nay, mọi người gửi trước giờ nhé.",
        "citation": "[tin #1842]",
        "kind": "Tin nhắn",
    },
    {
        "id": "r2",
        "title": "Trần Quốc Bảo • 10:58",
        "text": "Hop-tien-do.pdf — trang 2 ghi: Hoàn thành phần đánh giá trước 18:00.",
        "citation": "[pdf #77 • trang 2]",
        "kind": "Tài liệu",
    },
]


def _show(qtbot, panel, size=(720, 620)):
    panel.setStyleSheet(APP_STYLE)
    qtbot.addWidget(panel)
    panel.resize(*size)
    panel.show()
    qtbot.waitExposed(panel)
    return panel


def _row(panel, item_id):
    return next(
        frame for frame in panel.findChildren(QFrame)
        if frame.property("itemId") == item_id
    )


def _button(owner, action):
    matches = [
        button for button in owner.findChildren(QPushButton)
        if button.property("panelAction") == action
    ]
    assert len(matches) == 1, (action, [button.text() for button in matches])
    return matches[0]


def _labels(panel):
    return [label.text() for label in panel.findChildren(QLabel)]


def test_memory_panel_renders_scope_metadata_toggles_and_empty_state(qtbot):
    panel = _show(qtbot, MemoryPanel())
    panel.set_scope("Nhóm Dự án")
    panel.set_settings({"auto_learn": True, "member_memory": False})
    panel.set_memories([MEMORY])

    assert panel.scope_label.text() == "Phạm vi: Nhóm Dự án"
    assert panel.auto_learn_check.isChecked()
    assert not panel.member_memory_check.isChecked()
    assert panel.memory_count.text() == "1 ký ức"
    assert MEMORY["text"] in _labels(panel)
    assert "Nguồn: Tin #1842 • 12/11 · Độ tin cậy: Cao" in _labels(panel)
    assert "Nhóm Dự án" in _labels(panel)
    assert "Chờ duyệt" not in _labels(panel)
    assert panel.findChild(QFrame, "Card") is not None
    assert any(label.objectName() == "SectionTitle" for label in panel.findChildren(QLabel))
    assert any(label.objectName() == "Muted" for label in panel.findChildren(QLabel))
    assert _button(panel, "addMemory").objectName() == "SmallAction"
    assert _button(panel, "forgetScope").isEnabled()
    assert _button(_row(panel, "m1"), "viewSource").isEnabled()
    assert _button(_row(panel, "m1"), "pinMemory").isCheckable()

    panel.set_memories([])
    assert panel.memory_count.text() == "0 ký ức"
    assert "Chưa có ký ức nào trong phạm vi này." in _labels(panel)


def test_memory_edit_and_delete_emit_copied_records(qtbot):
    original = {
        "memory_id": "mem-1",
        "scope": "member",
        "user_id": "u1",
        "content": "Thích nhận checklist rõ ràng.",
        "source_message_id": "msg-1",
        "confidence": 0.72,
        "status": "active",
        "is_pinned": 0,
    }
    panel = _show(qtbot, MemoryPanel())
    panel.set_memories([original])
    edited = []
    deleted = []
    panel.editRequested.connect(edited.append)
    panel.deleteRequested.connect(deleted.append)
    row = _row(panel, "mem-1")

    _button(row, "editMemory").click()
    editor = panel.findChild(QPlainTextEdit, "MemoryEditor")
    assert editor is not None
    assert editor.toPlainText() == original["content"]
    editor.setPlainText("Thích nhận checklist và deadline rõ ràng.")
    _button(panel, "saveMemory").click()

    assert len(edited) == 1
    assert edited[0]["memory_id"] == "mem-1"
    assert edited[0]["content"] == "Thích nhận checklist và deadline rõ ràng."
    assert edited[0]["text"] == edited[0]["content"]
    assert edited[0]["source_message_id"] == "msg-1"
    assert original["content"] == "Thích nhận checklist rõ ràng."
    assert original["content"] in _labels(panel)

    _button(_row(panel, "mem-1"), "deleteMemory").click()
    assert deleted == [original]
    deleted[0]["content"] = "payload changed by caller"
    assert original["content"] == "Thích nhận checklist rõ ràng."
    assert original["content"] in _labels(panel)


def test_memory_actions_and_toggles_emit_without_mutating_records(qtbot):
    pending = {
        "id": "m2",
        "scope": "Nhóm Dự án",
        "subject": "Nguyễn Minh Anh",
        "text": "Thường trả lời ngắn.",
        "source": "5 tin • 03–12/11",
        "confidence": 0.72,
        "status": "pending",
    }
    panel = _show(qtbot, MemoryPanel())
    panel.set_scope("Nhóm Dự án")
    panel.set_memories([pending])
    added = []
    pinned = []
    approved = []
    sources = []
    forgotten = []
    auto_learn = []
    member_memory = []
    panel.addRequested.connect(added.append)
    panel.pinRequested.connect(lambda item, value: pinned.append((item, value)))
    panel.approveRequested.connect(approved.append)
    panel.viewSourceRequested.connect(sources.append)
    panel.forgetScopeRequested.connect(forgotten.append)
    panel.autoLearnToggled.connect(auto_learn.append)
    panel.memberMemoryToggled.connect(member_memory.append)

    _button(panel, "addMemory").click()
    panel.findChild(QPlainTextEdit, "MemoryEditor").setPlainText("  Luôn gửi tóm tắt ngắn.  ")
    _button(panel, "saveMemory").click()
    assert added == [{"scope": "Nhóm Dự án", "content": "Luôn gửi tóm tắt ngắn."}]

    row = _row(panel, "m2")
    _button(row, "pinMemory").click()
    _button(row, "approveMemory").click()
    _button(row, "viewSource").click()
    _button(panel, "forgetScope").click()
    panel.auto_learn_check.click()
    panel.member_memory_check.click()

    assert pinned == [(pending, True)]
    assert approved == [pending]
    assert sources == [pending]
    assert forgotten == ["Nhóm Dự án"]
    assert auto_learn == [False]
    assert member_memory == [True]
    assert pending["status"] == "pending"
    assert "Chờ duyệt" in _labels(panel)


def test_alert_panel_renders_unread_reason_source_and_empty_state(qtbot):
    panel = _show(qtbot, AlertPanel())
    alerts = [
        ALERT,
        {**ALERT, "id": "a2", "title": "Có tệp PDF cần xem", "unread": False},
        {**ALERT, "id": "a3", "title": "Bạn được nhắc tên", "unread": None, "is_read": 0},
    ]
    panel.set_alerts(alerts)

    assert panel.unread_count.text() == "2 chưa đọc"
    assert ALERT["title"] in _labels(panel)
    assert ALERT["detail"] in _labels(panel)
    assert "Lý do: Từ khóa: deadline, gấp" in _labels(panel)
    assert "Chưa đọc" in _labels(panel)
    assert "Đã đọc" in _labels(panel)
    assert _button(_row(panel, "a1"), "openSource").text() == "Mở tin #1842"
    assert _button(panel, "markAllRead").isEnabled()
    assert not panel.windows_notifications_check.isChecked()
    assert not panel.ai_classification_check.isChecked()

    panel.set_alerts([])
    assert panel.unread_count.text() == "0 chưa đọc"
    assert "Không còn cảnh báo nào." in _labels(panel)


def test_alert_dismiss_retry_open_and_mark_all_emit_requests(qtbot):
    panel = _show(qtbot, AlertPanel())
    panel.set_alerts([ALERT])
    dismissed = []
    retried = []
    opened = []
    marked_all = []
    panel.dismissRequested.connect(dismissed.append)
    panel.retryRequested.connect(retried.append)
    panel.openSourceRequested.connect(opened.append)
    panel.markAllReadRequested.connect(lambda: marked_all.append(True))

    row = _row(panel, "a1")
    _button(row, "dismissAlert").click()
    _button(row, "retryAlert").click()
    _button(row, "openSource").click()
    _button(panel, "markAllRead").click()

    assert dismissed == [ALERT]
    assert retried == [ALERT]
    assert opened == [ALERT]
    assert marked_all == [True]
    assert ALERT["title"] in _labels(panel)
    assert panel.unread_count.text() == "1 chưa đọc"
    dismissed[0]["title"] = "changed by caller"
    assert ALERT["title"] == "Deadline tài liệu đã được nhắc"
    assert ALERT["title"] in _labels(panel)


def test_alert_setting_initialization_is_silent_and_toggles_emit(qtbot):
    panel = _show(qtbot, AlertPanel())
    windows = []
    classification = []
    panel.windowsNotificationsToggled.connect(windows.append)
    panel.aiClassificationToggled.connect(classification.append)

    panel.set_settings({"windows_notifications": True, "ai_classification": True})
    assert windows == []
    assert classification == []
    assert panel.windows_notifications_check.isChecked()
    assert panel.ai_classification_check.isChecked()

    panel.windows_notifications_check.click()
    panel.ai_classification_check.click()
    assert windows == [False]
    assert classification == [False]


def test_archive_search_submit_citation_and_selected_source(qtbot):
    panel = _show(qtbot, ArchiveSearchPanel(), size=(760, 760))
    panel.set_results(RESULTS)
    panel.set_answer("Deadline là 18:00 [tin #1842].")
    panel.set_status("Đã kiểm tra 1.284 tin và 86 tệp")
    panel.set_progress(72)
    searches = []
    quick_searches = []
    selected = []
    opened = []
    panel.searchRequested.connect(searches.append)
    panel.quickSearchRequested.connect(quick_searches.append)
    panel.sourceSelected.connect(selected.append)
    panel.openSourceRequested.connect(opened.append)

    assert panel.answer_label.text() == "Deadline là 18:00 [tin #1842]."
    assert panel.status_label.text() == "Đã kiểm tra 1.284 tin và 86 tệp"
    assert panel.progress_bar.value() == 72
    assert panel.progress_label.text() == "Đã hiểu 72% tệp phù hợp"
    assert panel.result_count.text() == "2 kết quả"
    assert _button(_row(panel, "r1"), "citation").isChecked()
    assert panel.source_title.text() == RESULTS[0]["title"]

    panel.search_input.setText("  Deadline hôm nay?  ")
    _button(panel, "search").click()
    assert searches == ["Deadline hôm nay?"]
    _button(panel, "quickSearch").click()
    assert quick_searches == ["Deadline hôm nay?"]

    panel.search_input.clear()
    _button(panel, "search").click()
    assert searches == ["Deadline hôm nay?"]
    assert panel.status_label.text() == "Nhập nội dung cần tìm."

    panel.search_input.setText("Tệp tiến độ")
    qtbot.keyClick(panel.search_input, Qt.Key_Return)
    assert searches == ["Deadline hôm nay?", "Tệp tiến độ"]

    _button(_row(panel, "r2"), "citation").click()
    assert selected == [RESULTS[1]]
    assert opened == []
    assert _button(_row(panel, "r2"), "citation").isChecked()
    assert not _button(_row(panel, "r1"), "citation").isChecked()
    assert panel.source_title.text() == RESULTS[1]["title"]
    assert panel.source_text.text() == RESULTS[1]["text"]
    assert panel.source_meta.text() == "Tài liệu • [pdf #77 • trang 2]"

    _button(panel, "openSelectedSource").click()
    assert opened == [RESULTS[1]]


def test_archive_settings_progress_and_maintenance_actions(qtbot):
    panel = _show(qtbot, ArchiveSearchPanel())
    settings = []
    ocr = []
    cloud = []
    rebuilt = []
    cleared = []
    panel.settingsChanged.connect(settings.append)
    panel.ocrToggled.connect(ocr.append)
    panel.cloudVisionToggled.connect(cloud.append)
    panel.rebuildIndexRequested.connect(lambda: rebuilt.append(True))
    panel.clearOcrRequested.connect(lambda: cleared.append(True))

    panel.set_settings({"auto_ocr": False, "cloud_vision": True})
    assert settings == []
    assert ocr == []
    assert cloud == []
    assert not panel.ocr_check.isChecked()
    assert panel.cloud_vision_check.isChecked()

    panel.ocr_check.click()
    panel.cloud_vision_check.click()
    _button(panel, "rebuildIndex").click()
    _button(panel, "clearOcr").click()
    assert ocr == [True]
    assert cloud == [False]
    assert settings == [{"ocr": True}, {"cloud_vision": False}]
    assert rebuilt == [True]
    assert cleared == [True]

    panel.set_progress(140)
    assert panel.progress_bar.value() == 100
    assert panel.progress_label.text() == "Đã hiểu 100% tệp phù hợp"
    panel.set_progress(-5)
    assert panel.progress_bar.value() == 0
    panel.set_results([])
    assert panel.result_count.text() == "0 kết quả"
    assert panel.source_title.text() == "Chưa chọn nguồn"
    assert not panel.source_open_button.isEnabled()


@pytest.mark.parametrize(
    ("panel_type", "max_width", "max_height"),
    [
        (MemoryPanel, 520, 460),
        (AlertPanel, 520, 320),
        (ArchiveSearchPanel, 560, 360),
    ],
)
def test_panels_render_at_compact_minimum_size(qtbot, panel_type, max_width, max_height):
    panel = _show(qtbot, panel_type(), size=(760, 620))
    if isinstance(panel, MemoryPanel):
        panel.set_memories([{**MEMORY, "status": "pending"}])
    elif isinstance(panel, AlertPanel):
        panel.set_alerts([ALERT])
    else:
        panel.set_results(RESULTS)
        panel.set_answer("Deadline là 18:00 [tin #1842].")
    panel.resize(panel.minimumSize())
    qtbot.wait(10)

    assert panel.minimumSize().width() <= max_width
    assert panel.minimumSize().height() <= max_height
    assert panel.minimumSizeHint().width() <= max_width
    assert panel.width() <= max_width
    assert panel.height() <= max_height
    assert panel.layout().contentsMargins().left() == 0
    assert panel.layout().contentsMargins().right() == 0
    for button in panel.findChildren(QPushButton):
        if button.isVisible():
            assert button.mapTo(panel, button.rect().bottomRight()).x() <= panel.width()


def _member_profile():
    return {
        "user_id": "member-1",
        "display_name": "Thành viên A",
        "summary": "Thành viên có xu hướng: Thích ví dụ",
        "summary_source": "auto",
        "confidence": 0.66,
        "is_pinned": False,
        "traits": [{
            "key": "vi-du",
            "label": "Thích ví dụ",
            "content": "Mình thích ví dụ cụ thể.",
            "confidence": 0.66,
            "status": "pending",
            "sources": [{"message_id": "m1", "thread_id": "thread-1"}],
        }],
    }


def test_member_profile_actions_edit_approve_delete_and_preserve_summary_source(qtbot, monkeypatch):
    panel = _show(qtbot, MemoryPanel())
    panel.auto_learn_check.setChecked(False)
    panel.set_member_profiles([_member_profile()])
    assert any(button.property("panelAction") == "approveMemberTrait" for button in panel.findChildren(QPushButton))
    panel.set_settings({"auto_learn": True})
    assert not any(button.property("panelAction") == "approveMemberTrait" for button in panel.findChildren(QPushButton))
    panel.set_settings({"auto_learn": False})
    saved = []
    approved = []
    deleted = []
    sources = []
    forgotten = []
    panel.memberProfileSaveRequested.connect(saved.append)
    panel.memberTraitApproveRequested.connect(lambda user, key: approved.append((user, key)))
    panel.memberTraitDeleteRequested.connect(lambda user, key: deleted.append((user, key)))
    panel.memberSourceRequested.connect(sources.append)
    panel.memberProfileForgetRequested.connect(forgotten.append)

    monkeypatch.setattr(
        QInputDialog,
        "getText",
        staticmethod(lambda *args, **kwargs: ("Thích nhận ví dụ có số liệu.", True)),
    )
    _button(panel, "editMemberTrait").click()
    assert saved[-1]["traits"][0]["content"] == "Thích nhận ví dụ có số liệu."
    assert saved[-1]["summary_source"] == "auto"

    _button(panel, "approveMemberTrait").click()
    _button(panel, "deleteMemberTrait").click()
    _button(panel, "viewMemberSource").click()
    assert approved == [("member-1", "vi-du")]
    assert deleted == [("member-1", "vi-du")]
    assert sources == [{"message_id": "m1", "thread_id": "thread-1"}]

    _button(panel, "saveMemberProfile").click()
    assert saved[-1]["summary_source"] == "auto"
    _button(panel, "pinMemberProfile").click()
    assert saved[-1]["is_pinned"] is True
    assert saved[-1]["summary_source"] == "auto"
    panel.profile_summary_editor.setPlainText("Luôn trả lời ngắn gọn.")
    _button(panel, "saveMemberProfile").click()
    assert saved[-1]["summary"] == "Luôn trả lời ngắn gọn."
    assert saved[-1]["summary_source"] == "user"
    _button(panel, "forgetMemberProfile").click()
    assert forgotten == ["member-1"]


def test_memory_panel_context_and_google_controls_emit_settings(qtbot, monkeypatch):
    panel = _show(qtbot, MemoryPanel(), size=(760, 620))
    panel.set_context_summary({"summary": "Bản tóm tắt", "source_count": 4})
    panel.set_google_settings(False, True, "engine-id")
    toggled = []
    settings = []
    previews = []
    google_toggles = []
    configured = []
    panel.contextCompressionToggled.connect(toggled.append)
    panel.contextSettingsChanged.connect(lambda threshold, recent: settings.append((threshold, recent)))
    panel.contextPreviewRequested.connect(lambda: previews.append(True))
    panel.googleSearchToggled.connect(google_toggles.append)
    panel.googleConfigureRequested.connect(lambda key, cx, enabled: configured.append((key, cx, enabled)))

    panel.context_toggle.click()
    panel.context_threshold.setValue(80)
    panel.context_recent.setValue(16)
    panel.set_context_summary({"summary": "Bản tóm tắt mới", "source_count": 9})
    assert panel.context_threshold.value() == 80
    assert panel.context_recent.value() == 16
    assert "9 tin nhắn" in panel.context_status_label.text()
    _button(panel, "previewContext").click()
    panel.google_toggle.click()
    panel.set_google_settings(True, True, "engine-id-2")
    assert panel.google_toggle.isChecked()
    assert panel._google_cx == "engine-id-2"
    assert toggled == [True]
    assert (80, 16) in settings
    assert previews == [True]
    assert google_toggles == [True]

    dialogs = []

    def fake_exec(dialog):
        dialogs.append(dialog)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    panel.show_context_summary({"summary": "Nội dung nén mẫu"})
    assert dialogs[-1].findChild(QPlainTextEdit).toPlainText() == "Nội dung nén mẫu"
    panel.show_google_config()
    assert configured[-1] == ("", "engine-id-2", True)
    key_input = next(
        widget for widget in dialogs[-1].findChildren(QLineEdit)
        if widget.echoMode() == QLineEdit.EchoMode.Password
    )
    assert key_input.text() == ""


def test_member_profile_actions_fit_compact_width(qtbot):
    panel = _show(qtbot, MemoryPanel(), size=(760, 620))
    panel.set_member_profiles([_member_profile()])
    panel.resize(420, 340)
    qtbot.wait(20)
    for button in panel.findChildren(QPushButton):
        if button.isVisible():
            assert button.mapTo(panel, button.rect().bottomRight()).x() <= panel.width()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_memory_panel_background_matches_theme_palette(qtbot, theme):
    panel = MemoryPanel()
    panel.setStyleSheet(build_stylesheet(theme))
    panel.set_theme(theme)
    qtbot.addWidget(panel)
    panel.resize(760, 620)
    panel.show()
    qtbot.wait(10)
    image = panel.grab().toImage()
    palette = get_palette(theme)
    assert image.pixelColor(3, panel.height() - 4).name().upper() == palette["bg_surface"].upper()
    position = panel.overview_card.mapTo(panel, panel.overview_card.rect().topLeft())
    assert image.pixelColor(position.x() + 8, position.y() + 8).name().upper() == palette["bg_surface"].upper()


def test_memory_panel_displays_and_deletes_weakness_photos(qtbot):
    panel = _show(qtbot, MemoryPanel(), size=(760, 620))
    deleted: list[str] = []
    panel.weaknessPhotoDeleteRequested.connect(deleted.append)
    profile = _member_profile()
    panel.set_member_profiles([profile])
    panel.set_weakness_photos([
        {
            "photo_id": "wp-1",
            "target_user_id": profile["user_id"],
            "target_name": profile["display_name"],
            "weakness_note": "Ngủ gật trên bàn",
            "used_count": 2,
        },
        {
            "photo_id": "wp-other",
            "target_user_id": "u-other",
            "target_name": "Khác",
            "weakness_note": "Không thuộc Linh",
            "used_count": 0,
        },
    ])
    labels = [lbl.text() for lbl in panel.profile_host.findChildren(QLabel)]
    assert any("Ảnh dìm đã thu thập (1)" in text for text in labels)
    assert any("Ngủ gật trên bàn" in text for text in labels)
    assert not any("Không thuộc Linh" in text for text in labels)
    _button(panel.profile_host, "deleteWeaknessPhoto").click()
    assert deleted == ["wp-1"]
