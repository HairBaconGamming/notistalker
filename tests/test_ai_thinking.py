from __future__ import annotations

import json

import httpx

from notistalker.ai import AiEngine, AiSettings
from notistalker.ai_thinking import (
    THINKING_EFFORTS,
    build_thinking_request,
    normalize_thinking_effort,
    normalize_thinking_mode,
    resolve_thinking_capability,
)
from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import Storage


def test_thinking_settings_defaults_and_round_trip():
    settings = AiSettings.from_dict({"thinkingMode": "invalid", "thinkingEffort": "extreme"})
    assert settings.thinking_mode == "auto"
    assert settings.thinking_effort == "medium"
    assert normalize_thinking_mode("ENABLED") == "enabled"
    assert normalize_thinking_effort("HIGH") == "high"
    custom = AiSettings(thinking_mode="enabled", thinking_effort="high")
    assert AiSettings.from_dict(custom.to_dict()).thinking_effort == "high"


def test_thinking_mapping_auto_and_provider_families():
    auto = build_thinking_request("gemini", "gemini-2.5-flash", "auto", "high")
    assert auto["gemini"] == {} and auto["openai"] == {} and auto["warnings"] == []
    gemini = build_thinking_request("gemini", "gemini-2.5-flash", "enabled", "medium")
    assert gemini["gemini"]["thinkingConfig"]["thinkingBudget"] == 8192
    gemini3 = build_thinking_request("gemini", "gemini-3-flash", "enabled", "high")
    assert gemini3["gemini"]["thinkingConfig"]["thinkingLevel"] == "HIGH"
    deepseek = build_thinking_request("deepseek", "deepseek-chat", "enabled", "low")
    assert deepseek["openai"] == {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}
    assert deepseek["omit_temperature"] is True
    router = build_thinking_request(
        "openrouter", "vendor/reasoner", "enabled", "high",
        metadata={"reasoning": {"supported_efforts": ["low", "medium", "high"]}},
    )
    assert router["openai"]["reasoning"] == {"enabled": True, "exclude": True, "effort": "high"}


def test_thinking_custom_supports_full_effort_set():
    assert normalize_thinking_effort("off") == "none"
    assert normalize_thinking_effort("extra high") == "xhigh"
    assert normalize_thinking_effort("maximum") == "max"
    custom = build_thinking_request("custom", "unknown-model", "enabled", "high")
    assert custom["openai"] == {"reasoning_effort": "high"}
    assert custom["warnings"] == []
    assert custom["capability"]["efforts"] == list(THINKING_EFFORTS)
    disabled = build_thinking_request("custom", "unknown-model", "disabled", "medium")
    assert disabled["openai"] == {"reasoning_effort": "none"}
    forced = build_thinking_request("gemini", "gemini-3-pro", "disabled", "medium")
    assert forced["gemini"] == {} and forced["warnings"]
    effort = build_thinking_request("zai", "glm-5.3-flash", "enabled", "medium")
    assert effort["openai"] == {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}
    assert effort["warnings"] == []


def test_thinking_openai_families_filter_efforts():
    gpt5 = resolve_thinking_capability("openai", "gpt-5")
    assert gpt5["efforts"] == ["minimal", "low", "medium", "high"]
    gpt51 = resolve_thinking_capability("openai", "gpt-5.1")
    assert gpt51["efforts"] == ["none", "low", "medium", "high"]
    codex_max = resolve_thinking_capability("openai", "gpt-5.1-codex-max")
    assert "xhigh" in codex_max["efforts"] and "max" not in codex_max["efforts"]
    pro = build_thinking_request("openai", "gpt-5-pro", "enabled", "max")
    assert pro["openai"] == {"reasoning_effort": "high"}
    gpt6 = resolve_thinking_capability("openai", "gpt-6")
    assert gpt6["efforts"] == list(THINKING_EFFORTS)


def test_thinking_retries_once_without_reasoning_effort_on_400():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        bodies.append(payload)
        if len(bodies) == 1:
            return httpx.Response(400, json={"error": {"message": "unknown field reasoning_effort"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    engine = AiEngine(client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout))
    result = engine.call_provider(
        provider="custom",
        model="my-custom-model",
        api_key="",
        base_url="https://example.com/v1",
        system_prompt="test",
        history=[],
        user_message="hello",
        thinking_mode="enabled",
        thinking_effort="high",
    )
    assert result == "OK"
    assert bodies[0]["reasoning_effort"] == "high"
    assert "reasoning_effort" not in bodies[1]


def test_gemini_auto_and_enabled_request_payloads():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})

    engine = AiEngine(client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout))
    base = dict(provider="gemini", model="gemini-2.5-flash", api_key="AIzaTest123", base_url="", system_prompt="test", history=[], user_message="hello")
    engine.call_provider(**base)
    engine.call_provider(**base, thinking_mode="enabled", thinking_effort="high")
    assert "thinkingConfig" not in bodies[0]["generationConfig"]
    assert bodies[1]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 24576}


def test_deepseek_request_and_stream_payload():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content.decode("utf-8")))
        if "stream" in json.loads(request.content.decode("utf-8")):
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    engine = AiEngine(client_factory=lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout))
    kwargs = dict(provider="deepseek", model="deepseek-chat", api_key="sk-test", base_url="", system_prompt="test", history=[], user_message="hello")
    engine.call_provider(**kwargs, thinking_mode="enabled", thinking_effort="medium")
    assert bodies[-1]["thinking"] == {"type": "enabled"}
    assert bodies[-1]["reasoning_effort"] == "medium"
    assert "temperature" not in bodies[-1]
    request = build_thinking_request("deepseek", "deepseek-chat", "enabled", "high")
    assert "".join(engine._stream_openai_compatible(**kwargs, thinking_request=request, temperature=0.7, timeout_s=35.0)) == "OK"
    assert bodies[-1]["thinking"] == {"type": "enabled"}
    assert bodies[-1]["reasoning_effort"] == "high"


def test_conversation_thinking_override_and_reset(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    storage = Storage(paths.database, new_key())
    try:
        storage.ensure_account("account-1")
        storage.connection.execute(
            "INSERT INTO conversations(account_id, thread_id, kind, name, last_event_at_ms) VALUES ('account-1', 'thread-1', 'group', 'Group', 0)"
        )
        storage.connection.commit()
        storage.set_ai_conversation_settings("account-1", "thread-1", {"thinkingMode": "enabled", "thinkingEffort": "high"})
        overrides = storage.get_ai_conversation_settings("account-1", "thread-1")
        merged = {**AiSettings().to_dict(), **overrides}
        effective = AiSettings.from_dict(merged)
        assert effective.thinking_mode == "enabled" and effective.thinking_effort == "high"
        storage.reset_ai_conversation_settings("account-1", "thread-1", ["thinkingMode", "thinkingEffort"])
        assert storage.get_ai_conversation_settings("account-1", "thread-1") == {}
    finally:
        storage.close()
