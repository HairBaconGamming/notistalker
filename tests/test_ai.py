from __future__ import annotations

import json
import sqlite3
import time
import unicodedata

import httpx
from PySide6.QtCore import QObject, Qt

from notistalker.ai import (
    AiEngine,
    AiSecretsStore,
    AiSettings,
    clean_for_zalo,
    extract_ai_command,
    is_gemini_api_key,
    is_key_compatible,
    mask_api_key,
    parse_commands,
    resolve_effective_base_url,
    should_search_web,
    split_message_for_zalo,
)
from notistalker.app import Controller
from notistalker.paths import AppPaths
from notistalker.security import SecretsStore, new_key
from notistalker.storage import SCHEMA_VERSION, Storage


def test_command_parser_and_unicode_boundaries():
    assert extract_ai_command("/hỏi hôm nay ăn gì?") == ("/hỏi", "hôm nay ăn gì?")
    assert extract_ai_command("  /ASK   summarize this  ") == ("/ask", "summarize this")
    assert extract_ai_command("/hỏi\ndòng 1\ndòng 2") == ("/hỏi", "dòng 1\ndòng 2")
    # NFD input should still match NFC '/hỏi'
    nfd_msg = unicodedata.normalize("NFD", "/hỏi câu hỏi NFD")
    assert extract_ai_command(nfd_msg) == ("/hỏi", "câu hỏi NFD")

    # Boundary and empty query checks
    assert extract_ai_command("/hỏiabc") is None
    assert extract_ai_command("/hỏi") is None
    assert extract_ai_command("/ask   ") is None
    assert extract_ai_command("/ask", allow_empty=True) == ("/ask", "")
    assert extract_ai_command("@Rem", ["@Rem"], allow_empty=True) == ("@Rem", "")
    assert extract_ai_command("xin chào /hỏi nhé") is None

    mention_text = "@Lê Hoàng Anh /ask chào"
    mention = "@Lê Hoàng Anh"
    mention_len = len(mention.encode("utf-16-le")) // 2
    assert extract_ai_command(mention_text) == ("/ask", "chào")
    assert extract_ai_command(
        mention_text,
        mentions=[{"uid": "user-3", "pos": 0, "len": mention_len}],
    ) == ("/ask", "chào")
    assert extract_ai_command("@Lê Hoàng Anh /ask") is None
    assert extract_ai_command("@Lê Hoàng Anh /askabc") is None
    assert extract_ai_command("@Lê Hoàng Anh /ask chào /hỏi lại") == ("/ask", "chào /hỏi lại")
    assert extract_ai_command(
        "@Lê Hoàng Anh\n/ask chào",
        mentions=[{"uid": "user-3", "pos": 0, "len": mention_len}],
    ) == ("/ask", "chào")

    # Custom commands
    custom = parse_commands("/bot, /gpt; !ai")
    assert custom == ["/bot", "/gpt", "!ai"]
    assert extract_ai_command("!ai hello world", custom) == ("!ai", "hello world")
    assert extract_ai_command("/hỏi hello", custom) is None


def test_clean_for_zalo_and_split_message():
    raw = "### Tiêu đề\n**Quan trọng**: dùng `code` và *nghiêng* tại [Link](https://example.com)\n\n\nXong."
    cleaned = clean_for_zalo(raw)
    assert "**" not in cleaned
    assert "`" not in cleaned
    assert "###" not in cleaned
    assert "📌 Tiêu đề" in cleaned
    assert "Link (https://example.com)" in cleaned

    long_text = ("Đây là một đoạn văn bản dài. " * 100).strip()
    parts = split_message_for_zalo(long_text, max_chunk_len=500, max_chunks=3)
    assert len(parts) == 3
    assert parts[0].startswith("[1/3] ")
    assert parts[1].startswith("[2/3] ")
    assert parts[2].startswith("[3/3] ")


def test_ai_key_helpers_and_encrypted_secrets(tmp_path):
    assert is_gemini_api_key("AIzaSyDummyKey123456")
    assert is_gemini_api_key("AQ.Ab8RN6DummyKey")
    assert not is_gemini_api_key("sk-openai-12345")
    assert is_key_compatible("AIzaSyTest", "gemini")
    assert not is_key_compatible("AIzaSyTest", "deepseek")
    assert is_key_compatible("sk-deepseek", "deepseek")
    assert is_key_compatible("", "ollama")
    assert resolve_effective_base_url("https://api.deepseek.com/v1", "gemini") == ""
    assert resolve_effective_base_url("https://custom.proxy/v1", "openai") == "https://custom.proxy/v1"
    assert mask_api_key("AIzaSy1234567890abcd") == "AIzaSy...****...abcd"

    paths = AppPaths(tmp_path)
    paths.ensure()
    secrets = SecretsStore(paths)
    ai_secrets = AiSecretsStore(paths, secrets)
    ai_secrets.save(
        api_key="AIzaSecretPrimary1234",
        fallback_api_key="sk-fallback-9999",
        google_api_key="google-secret-key",
        google_search_cx="engine-id",
    )
    raw_file = ai_secrets.file_path.read_bytes()
    assert b"AIzaSecretPrimary1234" not in raw_file
    assert b"sk-fallback-9999" not in raw_file
    assert b"google-secret-key" not in raw_file
    loaded = ai_secrets.load()
    assert loaded == {
        "apiKey": "AIzaSecretPrimary1234",
        "fallbackApiKey": "sk-fallback-9999",
        "shadowProfilerApiKey": "",
        "googleApiKey": "google-secret-key",
        "googleSearchCx": "engine-id",
    }
    assert ai_secrets.save(google_search_cx="engine-id-2")["googleApiKey"] == "google-secret-key"
    assert ai_secrets.save(shadow_profiler_api_key="sk-observer-123")["shadowProfilerApiKey"] == "sk-observer-123"
    assert ai_secrets.load()["shadowProfilerApiKey"] == "sk-observer-123"


def test_google_search_is_opt_in_and_sends_only_query_parameters():
    disabled = AiSettings()
    assert disabled.google_search_enabled is False
    assert not should_search_web("Thời tiết Hà Nội hôm nay?", disabled)
    enabled = AiSettings(google_search_enabled=True)
    assert should_search_web("Thời tiết Hà Nội hôm nay?", enabled)
    assert should_search_web("Tìm trên web tài liệu mới nhất", enabled)
    assert should_search_web("Tìm kiếm thông tin cập nhật", enabled)
    assert should_search_web("Giá vàng hiện tại bao nhiêu?", enabled)
    assert should_search_web("Tin tức bây giờ thế nào?", enabled)
    assert not should_search_web("Chào bạn", enabled)
    assert not should_search_web("x" * 257, enabled)

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "title": "Dự báo &amp; thời tiết",
                        "link": "https://weather.example/report",
                        "htmlSnippet": "<b>Hôm nay</b> có mưa.",
                    },
                    {"title": "Không có link", "snippet": "Bỏ qua"},
                ]
            },
        )

    engine = AiEngine(client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout))
    results = engine.search_google(
        api_key="google-secret-key",
        cx="engine-id",
        query="Thời tiết Hà Nội hôm nay?",
        limit=3,
    )
    assert results == [{
        "title": "Dự báo & thời tiết",
        "url": "https://weather.example/report",
        "snippet": "Hôm nay có mưa.",
    }]
    assert calls == [{
        "key": "google-secret-key",
        "cx": "engine-id",
        "q": "Thời tiết Hà Nội hôm nay?",
        "num": "3",
        "safe": "active",
    }]


def test_ai_engine_primary_and_fallback_http():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url), dict(request.headers)))
        if "generativelanguage.googleapis.com" in str(request.url):
            if str(request.url).endswith("/models"):
                return httpx.Response(
                    200,
                    json={"models": [{"name": "models/gemini-2.5-flash", "displayName": "Gemini 2.5 Flash", "supportedGenerationMethods": ["generateContent"]}]},
                )
            return httpx.Response(429, json={"error": {"message": "Quota exceeded"}})
        if "api.deepseek.com" in str(request.url):
            return httpx.Response(200, json={"choices": [{"message": {"content": "**Xin chào** từ DeepSeek!"}}]})
        return httpx.Response(404, json={"error": "Not found"})

    transport = httpx.MockTransport(handler)
    engine = AiEngine(client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout))

    models_res = engine.fetch_live_models(provider="gemini", api_key="AIzaTest123")
    assert models_res["isLive"] is True
    assert models_res["models"][0]["id"] == "gemini-2.5-flash"

    settings = AiSettings(
        enabled=True,
        provider="gemini",
        model="gemini-2.5-flash",
        fallback_enabled=True,
        fallback_provider="deepseek",
        fallback_model="deepseek-chat",
    )
    chunks = engine.generate_reply(
        settings=settings,
        api_key="AIzaTest123",
        fallback_api_key="sk-ds-123",
        query="Test fallback",
        customer_context={"thread_name": "Nhóm A", "is_group": True, "sender_name": "An"},
    )
    assert chunks == ["Xin chào từ DeepSeek!"]
    assert any("generativelanguage.googleapis.com" in url for _, url, _ in calls)
    assert any("api.deepseek.com" in url for _, url, _ in calls)


def test_custom_endpoint_provider_chat_and_model_scan():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.headers.get("authorization")))
        if str(request.url) == "http://127.0.0.1:8080/v1/models":
            return httpx.Response(200, json={"data": [{"id": "my-custom-model"}]})
        if str(request.url) == "http://127.0.0.1:8080/v1/chat/completions":
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK từ custom endpoint"}}]})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    engine = AiEngine(client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout))

    assert is_key_compatible("", "custom")
    assert is_key_compatible("AIzaProxyKey", "custom")
    assert resolve_effective_base_url("http://127.0.0.1:8080/v1", "custom") == "http://127.0.0.1:8080/v1"

    scanned = engine.fetch_live_models(
        provider="custom",
        api_key="",
        base_url="http://127.0.0.1:8080/v1/chat/completions",
    )
    assert scanned["isLive"] is True
    assert scanned["models"] == [{"id": "my-custom-model", "name": "my-custom-model"}]

    custom_settings = AiSettings(
        enabled=True,
        provider="custom",
        model="my-custom-model",
        base_url="http://127.0.0.1:8080/v1",
    )
    chunks = engine.generate_reply(
        settings=custom_settings,
        api_key="",
        fallback_api_key="",
        query="Xin chào custom",
    )
    assert chunks == ["OK từ custom endpoint"]
    assert seen[0] == ("GET", "http://127.0.0.1:8080/v1/models", None)
    assert seen[1] == ("POST", "http://127.0.0.1:8080/v1/chat/completions", None)

    import pytest
    with pytest.raises(ValueError, match="Base URL"):
        engine.call_provider(
            provider="custom",
            model="my-custom-model",
            api_key="",
            base_url="",
            system_prompt="sys",
            history=[],
            user_message="hi",
        )


def test_v6_to_v11_migration_and_conversation_ai_toggle(tmp_path):
    db_path = tmp_path / "v6.sqlite3"
    key = new_key()
    storage = Storage(db_path, key)
    storage.ensure_account("account-1")
    storage.apply_event(
        {
            "eventId": "ev-1",
            "connectionId": "conn-1",
            "seq": 1,
            "eventType": "message",
            "accountId": "account-1",
            "normalized": {
                "messageId": "msg-1",
                "threadId": "thread-1",
                "threadKind": "user",
                "senderId": "u-1",
                "senderName": "An",
                "serverTsMs": 1_700_000_000_000,
                "kind": "text",
                "text": "Chào bạn",
                "media": [],
            },
            "raw": {},
        }
    )
    storage.close()

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("ALTER TABLE conversations DROP COLUMN ai_enabled")
        conn.execute("PRAGMA user_version=6")
        conn.commit()
    finally:
        conn.close()

    migrated = Storage(db_path, key)
    try:
        assert migrated.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert migrated.is_conversation_ai_enabled("account-1", "thread-1") is False
        assert migrated.set_conversation_ai_enabled("account-1", "thread-1", True) is True
        assert migrated.is_conversation_ai_enabled("account-1", "thread-1") is True
        convs = migrated.list_conversations("account-1")
        assert convs[0]["ai_enabled"] == 1
    finally:
        migrated.close()


class _FakeSupervisor(QObject):
    def __init__(self):
        super().__init__()
        self.commands = []
        self.acked = []

    def is_connected(self):
        return True

    def send_message(self, payload):
        self.commands.append(dict(payload))
        return payload["requestId"]

    def ack_event(self, event_id):
        self.acked.append(event_id)

    def stop(self):
        return None


def test_controller_ai_tab_thread_toggle_and_command_auto_reply(qtbot, tmp_path):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)

    def fake_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_content = body["contents"][-1]["parts"][0]["text"]
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": f"Trả lời cho: {user_content}"}]}}]},
        )

    transport = httpx.MockTransport(fake_handler)
    controller.ai_engine = AiEngine(client_factory=lambda timeout: httpx.Client(transport=transport, timeout=timeout))

    supervisor = _FakeSupervisor()
    controller.supervisor = supervisor

    try:
        # 1. Configure AI through AI Tab UI
        ai_page = controller.window.ai_page
        controller.window.select_page(4)
        assert controller.window.nav_ai.isChecked()
        ai_page.enabled_toggle_btn.setChecked(True)
        ai_page.api_key_input.setText("AIzaTestIntegrationKey999")
        ai_page.commands_input.setText("/hỏi, /ask")
        ai_page.cooldown_spin.setValue(0)
        ai_page.save_btn.click()

        assert controller.ai_settings.enabled is True
        assert controller.ai_settings.commands == ["/hỏi", "/ask"]
        assert controller.ai_secrets.load()["apiKey"] == "AIzaTestIntegrationKey999"

        # 2. Seed two conversations: enable AI only on thread-on
        now_ms = time.time_ns() // 1_000_000
        for seq_idx, tid in enumerate(("thread-on", "thread-off"), start=1):
            controller.storage.apply_event(
                {
                    "eventId": f"seed-{tid}",
                    "connectionId": "conn-seed",
                    "seq": seq_idx,
                    "eventType": "message",
                    "accountId": controller.account_id,
                    "normalized": {
                        "messageId": f"seed-msg-{tid}",
                        "threadId": tid,
                        "threadKind": "group",
                        "senderId": "user-1",
                        "senderName": "Bình",
                        "serverTsMs": now_ms - 5000,
                        "kind": "text",
                        "text": "Tin mở đầu",
                        "media": [],
                    },
                    "raw": {},
                }
            )
        controller.chat_view.refresh()
        controller.window.select_page(1)

        # Toggle AI via ChatView header button for thread-on
        for row in range(controller.chat_view.conversation_list.count()):
            item = controller.chat_view.conversation_list.item(row)
            if item and item.data(Qt.UserRole)["thread_id"] == "thread-on":
                controller.chat_view.conversation_list.setCurrentRow(row)
                break
        assert controller.chat_view.ai_toggle_btn.isEnabled()
        assert not controller.chat_view.ai_toggle_btn.isChecked()
        controller.chat_view.ai_toggle_btn.click()
        assert controller.storage.is_conversation_ai_enabled(controller.account_id, "thread-on") is True
        assert controller.chat_view.ai_toggle_btn.text() == " AI: BẬT"

        # 3. Non-command message in thread-on -> should NOT reply
        controller._on_event(
            {
                "eventId": "ev-normal",
                "connectionId": "conn-live",
                "seq": 1,
                "eventType": "message",
                "accountId": controller.account_id,
                "origin": "live",
                "normalized": {
                    "messageId": "msg-normal",
                    "threadId": "thread-on",
                    "threadKind": "group",
                    "senderId": "user-1",
                    "senderName": "Bình",
                    "serverTsMs": now_ms,
                    "kind": "text",
                    "text": "Chào mọi người",
                    "media": [],
                },
                "raw": {},
            }
        )
        qtbot.wait(100)
        assert supervisor.commands == []

        # 4. Self message with /hỏi -> should NOT reply
        controller._on_event(
            {
                "eventId": "ev-self",
                "connectionId": "conn-live",
                "seq": 2,
                "eventType": "message",
                "accountId": controller.account_id,
                "origin": "live",
                "normalized": {
                    "messageId": "msg-self",
                    "threadId": "thread-on",
                    "threadKind": "group",
                    "senderId": "self-uid",
                    "senderName": "Tôi",
                    "isSelf": True,
                    "serverTsMs": now_ms,
                    "kind": "text",
                    "text": "/hỏi tự hỏi",
                    "media": [],
                },
                "raw": {},
            }
        )
        qtbot.wait(100)
        assert supervisor.commands == []

        # 5. /hỏi in thread-off (AI toggle is OFF) -> should NOT reply
        controller._on_event(
            {
                "eventId": "ev-off",
                "connectionId": "conn-live",
                "seq": 3,
                "eventType": "message",
                "accountId": controller.account_id,
                "origin": "live",
                "normalized": {
                    "messageId": "msg-off",
                    "threadId": "thread-off",
                    "threadKind": "group",
                    "senderId": "user-1",
                    "senderName": "Bình",
                    "serverTsMs": now_ms,
                    "kind": "text",
                    "text": "/hỏi có ai không",
                    "media": [],
                },
                "raw": {},
            }
        )
        qtbot.wait(100)
        assert supervisor.commands == []

        # 6. /hỏi in thread-on -> MUST reply with quote
        controller._on_event(
            {
                "eventId": "ev-ask-1",
                "connectionId": "conn-live",
                "seq": 4,
                "eventType": "message",
                "accountId": controller.account_id,
                "origin": "live",
                "normalized": {
                    "messageId": "msg-ask-1",
                    "cliMsgId": "cli-ask-1",
                    "threadId": "thread-on",
                    "threadKind": "group",
                    "senderId": "user-1",
                    "senderName": "Bình",
                    "serverTsMs": now_ms,
                    "kind": "text",
                    "text": "/hỏi 1+1 bằng mấy?",
                    "media": [],
                },
                "raw": {},
            }
        )
        qtbot.waitUntil(lambda: len(supervisor.commands) == 1, timeout=4000)
        cmd1 = supervisor.commands[0]
        assert cmd1["threadId"] == "thread-on"
        assert cmd1["threadKind"] == "group"
        assert "1+1 bằng mấy?" in cmd1["text"]
        assert cmd1["quote"]["msgId"] == "msg-ask-1"
        assert cmd1["quote"]["cliMsgId"] == "cli-ask-1"
        # Simulate command.ok so _pending_ai_outbound cleans up without touching composer
        controller._on_command_result(cmd1["requestId"], True, "ok")

        # 7. /ask in thread-on -> MUST also reply
        controller._on_event(
            {
                "eventId": "ev-ask-2",
                "connectionId": "conn-live",
                "seq": 5,
                "eventType": "message",
                "accountId": controller.account_id,
                "origin": "live",
                "normalized": {
                    "messageId": "msg-ask-2",
                    "cliMsgId": "cli-ask-2",
                    "threadId": "thread-on",
                    "threadKind": "group",
                    "senderId": "user-2",
                    "senderName": "Chi",
                    "serverTsMs": now_ms,
                    "kind": "text",
                    "text": "/ask what is AI?",
                    "media": [],
                },
                "raw": {},
            }
        )
        qtbot.waitUntil(lambda: len(supervisor.commands) == 2, timeout=4000)
        assert "what is AI?" in supervisor.commands[1]["text"]
        assert supervisor.commands[1]["requestId"].startswith("ai:")
        assert not controller.chat_view.ai_typing_banner.isHidden()
        assert "AI đang soạn câu trả lời cho Chi" in controller.chat_view.ai_typing_label.text()
        assert controller.chat_view.ai_toggle_btn.text() == " AI: Đang trả lời..."
        controller._on_command_result(supervisor.commands[1]["requestId"], True, "ok")
        assert controller.chat_view.ai_typing_banner.isHidden()
        assert controller.chat_view.ai_toggle_btn.text() == " AI: BẬT"

        # Verify archived AI-sent bubble displays MsgAiTag badge
        from PySide6.QtWidgets import QLabel
        row_ai = controller.chat_view._build_message_row(
            {
                "message_id": "msg-ai-out",
                "thread_id": "thread-on",
                "sender_id": "self-uid",
                "sender_name": "Tôi",
                "is_self": 1,
                "direction": "outgoing",
                "delivery_status": "sent",
                "client_request_id": supervisor.commands[1]["requestId"],
                "kind": "text",
                "text": "Trả lời AI",
            },
            [],
            False,
        )
        ai_tags = row_ai.card.findChildren(QLabel, "MsgAiTag")
        assert len(ai_tags) == 1
        assert ai_tags[0].text() == "AI"

        # 8. A leading sender mention must not hide the /ask command.
        mention_text = "@Lê Hoàng Anh /ask chào"
        mention = "@Lê Hoàng Anh"
        controller._on_event(
            {
                "eventId": "ev-ask-mention",
                "connectionId": "conn-live",
                "seq": 6,
                "eventType": "message",
                "accountId": controller.account_id,
                "origin": "live",
                "normalized": {
                    "messageId": "msg-ask-mention",
                    "cliMsgId": "cli-ask-mention",
                    "threadId": "thread-on",
                    "threadKind": "group",
                    "senderId": "user-3",
                    "senderName": "Lê Hoàng Anh",
                    "serverTsMs": now_ms,
                    "kind": "text",
                    "text": mention_text,
                    "mentions": [{"uid": "user-3", "pos": 0, "len": len(mention.encode("utf-16-le")) // 2}],
                    "media": [],
                },
                "raw": {},
            }
        )
        qtbot.waitUntil(lambda: len(supervisor.commands) == 3, timeout=4000)
        mention_cmd = supervisor.commands[2]
        assert "chào" in mention_cmd["text"]
        assert "Lê Hoàng Anh" in mention_cmd["text"]
        assert mention_cmd["quote"]["content"] == mention_text
        controller._on_command_result(mention_cmd["requestId"], True, "ok")

        # 9. Custom command update + simulate + ping + scan models + theme switch
        controller.window.select_page(4)
        ai_page.commands_input.setText("/bot, !gpt")
        ai_page.save_btn.click()
        assert controller.ai_settings.commands == ["/bot", "!gpt"]
        assert "Trợ lý AI" in controller.window.nav_ai.text()

        ai_page.sim_input.setText("/bot test simulator")
        ai_page.sim_send_btn.click()
        qtbot.waitUntil(lambda: ai_page.sim_send_btn.isEnabled(), timeout=4000)
        assert "test simulator" in ai_page.sim_log.toPlainText()

        ai_page.ping_primary_btn.click()
        qtbot.waitUntil(lambda: ai_page.ping_primary_btn.isEnabled(), timeout=4000)
        assert ai_page.primary_ping_badge.text() == "Thành công"

        controller.window.toggle_theme()
        assert controller.window.ai_page._theme == "dark"
        from PySide6.QtGui import QPalette
        from notistalker.ui.style import DARK_PALETTE
        popup_pal = ai_page.provider_combo.view().palette()
        assert popup_pal.color(QPalette.Base).name().lower() == DARK_PALETTE["bg_elevated"].lower()
        assert popup_pal.color(QPalette.Text).name().lower() == DARK_PALETTE["text_primary"].lower()
    finally:
        controller.supervisor = None
        controller.chat_view._auto_read_timer.stop()
        controller.close()
