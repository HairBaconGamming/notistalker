"""Tests for AI tool calling (function calling) in both engine and controller."""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from notistalker import ai as ai_module
from notistalker.ai import (
    AiEngine,
    AiSettings,
    CHAT_MEMORY_TOOLS,
    compile_system_prompt,
    enforce_reply_capabilities,
)
from notistalker.app import Controller
from notistalker.paths import AppPaths


# ---------------------------------------------------------------------------
# Shared fakes
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, payload=None, status_code: int = 200, text: str = ""):
        self._payload = payload
        self.status_code = status_code
        self.text = text

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, timeout: float, handler, calls):
        self.timeout = timeout
        self.handler = handler
        self.calls = calls

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def post(self, url, *, json, headers):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": self.timeout})
        result = self.handler(url, json, headers)
        return result if isinstance(result, _FakeResponse) else _FakeResponse(result)


class _FakeStream:
    def __init__(self, lines: list[str], status_code: int = 200, payload: dict | None = None):
        self._lines = lines
        self.status_code = status_code
        self._payload = payload or {}
        self.text = json.dumps(self._payload, ensure_ascii=False)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_lines(self):
        yield from self._lines

    def json(self):
        return self._payload

    def read(self):
        return self.text.encode("utf-8")


class _FakeStreamingClient:
    def __init__(self, lines: list[str], status_code: int = 200, payload: dict | None = None):
        self._lines = lines
        self._status_code = status_code
        self._payload = payload
        self.payloads: list[dict] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def stream(self, method, url, *, json, headers):
        self.payloads.append(dict(json or {}))
        return _FakeStream(self._lines, self._status_code, self._payload)


def _fake_stream_engine(streams: list[list[str]]):
    clients = [_FakeStreamingClient(lines) for lines in streams]
    queue = list(clients)
    engine = AiEngine(client_factory=lambda _timeout: queue.pop(0))
    return engine, clients


def _sse(payload: dict) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False)


def _stream_openai(engine, tools, executor):
    return list(engine._stream_openai_compatible(
        provider="custom",
        model="test-model",
        api_key="",
        base_url="https://example.com/v1",
        system_prompt="system",
        history=[],
        user_message="hello",
        temperature=0.7,
        timeout_s=35.0,
        tools=tools,
        tool_executor=executor,
    ))


def _fake_engine(handler):
    calls = []

    def factory(timeout):
        return _FakeClient(timeout, handler, calls)

    return AiEngine(client_factory=factory), calls


def _openai_reply(content: str):
    return {"choices": [{"message": {"content": content}}]}


def _openai_tool_call_reply(tool_calls, content: str = ""):
    return {
        "choices": [{
            "message": {
                "content": content,
                "tool_calls": tool_calls,
            },
        }],
    }


def _gemini_reply(content: str):
    return {"candidates": [{"content": {"parts": [{"text": content}]}}]}


def _gemini_function_call_reply(function_calls: list[dict]):
    parts = [{"functionCall": fc} for fc in function_calls]
    return {"candidates": [{"content": {"parts": parts}}]}


def _gemini_mixed_reply(function_calls: list[dict], text: str):
    parts = [{"functionCall": fc} for fc in function_calls]
    parts.append({"text": text})
    return {"candidates": [{"content": {"parts": parts}}]}


SAMPLE_TOOLS = [
    {
        "name": "add_member_trait",
        "description": "Test tool",
        "parameters": {
            "type": "object",
            "properties": {
                "label": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["label", "content"],
        },
    },
]


# ---------------------------------------------------------------------------
# 1. OpenAI tool calling
# ---------------------------------------------------------------------------

class TestOpenAIToolCalling:
    def test_single_round_tool_call(self):
        """Provider returns tool_calls, executor is called, final text reply returned."""
        call_count = 0

        def handler(url, payload, headers):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _openai_tool_call_reply([{
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "add_member_trait",
                        "arguments": json.dumps({"label": "Hài hước", "content": "Hay nói đùa"}),
                    },
                }])
            return _openai_reply("Đã ghi nhận tính cách!")

        engine, calls = _fake_engine(handler)
        executor_log = []

        def executor(name, args):
            executor_log.append((name, args))
            return {"ok": True, "saved": True}

        result = engine.call_provider(
            provider="openai",
            model="gpt-4o-mini",
            api_key="sk-test",
            base_url="",
            system_prompt="system",
            history=[],
            user_message="hello",
            tools=SAMPLE_TOOLS,
            tool_executor=executor,
        )
        assert result.strip() == "Đã ghi nhận tính cách!"
        assert len(executor_log) == 1
        assert executor_log[0][0] == "add_member_trait"
        assert executor_log[0][1]["label"] == "Hài hước"
        assert len(calls) == 2  # first call with tool_calls, second for final reply

        # Verify the second payload includes tool result messages
        second_payload = calls[1]["json"]
        messages = second_payload["messages"]
        assert any(msg.get("role") == "tool" for msg in messages)
        tool_msg = [msg for msg in messages if msg.get("role") == "tool"][0]
        assert tool_msg["tool_call_id"] == "call_1"

    def test_invalid_tool_json_is_not_executed(self):
        call_count = 0

        def handler(url, payload, headers):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _openai_tool_call_reply([{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "add_member_trait", "arguments": '{"label":'},
                }])
            return _openai_reply("Mình chưa lưu được.")

        engine, calls = _fake_engine(handler)
        executor_log = []
        result = engine.call_provider(
            provider="openai",
            model="gpt-4o-mini",
            api_key="sk-test",
            base_url="",
            system_prompt="system",
            history=[],
            user_message="hello",
            tools=SAMPLE_TOOLS,
            tool_executor=lambda name, args: executor_log.append((name, args)),
        )
        assert result.strip() == "Mình chưa lưu được."
        assert executor_log == []
        tool_result = next(item for item in calls[1]["json"]["messages"] if item.get("role") == "tool")
        assert json.loads(tool_result["content"])["ok"] is False

    def test_no_tools_no_tool_in_payload(self):
        """Without tools, the payload should not include tool definitions."""
        engine, calls = _fake_engine(lambda url, p, h: _openai_reply("OK"))
        engine.call_provider(
            provider="openai",
            model="gpt-4o-mini",
            api_key="sk-test",
            base_url="",
            system_prompt="system",
            history=[],
            user_message="hello",
        )
        assert "tools" not in calls[0]["json"]
        assert "tool_choice" not in calls[0]["json"]

    def test_tools_in_first_payload(self):
        """With tools, the first payload should contain OpenAI-formatted tools."""
        engine, calls = _fake_engine(lambda url, p, h: _openai_reply("OK"))
        engine.call_provider(
            provider="openai",
            model="gpt-4o-mini",
            api_key="sk-test",
            base_url="",
            system_prompt="system",
            history=[],
            user_message="hello",
            tools=SAMPLE_TOOLS,
            tool_executor=lambda name, args: {"ok": True},
        )
        payload = calls[0]["json"]
        assert "tools" in payload
        assert payload["tools"][0]["type"] == "function"
        assert payload["tools"][0]["function"]["name"] == "add_member_trait"
        assert payload["tool_choice"] == "auto"


class TestOpenAIStreamingToolCalling:
    def test_accumulates_split_arguments_and_repeats_with_tool_result(self):
        first_stream = [
            _sse({"choices": [{"delta": {"reasoning_content": "Cần ghi nhớ"}}]}),
            _sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "add_member_trait", "arguments": '{"label":"Hài'},
            }]}}]}),
            _sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "function": {"arguments": ' hước","content":"Hay đùa"}'},
            }]}}]}),
            _sse({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
            "data: [DONE]",
        ]
        second_stream = [
            _sse({"choices": [{"delta": {"content": "Đã "}}]}),
            _sse({"choices": [{"delta": {"content": "ghi nhớ"}}]}),
            "data: [DONE]",
        ]
        engine, clients = _fake_stream_engine([first_stream, second_stream])
        executor_log = []

        def executor(name, args):
            executor_log.append((name, args))
            return {"ok": True, "saved": True}

        assert _stream_openai(engine, SAMPLE_TOOLS, executor) == ["Đã ", "ghi nhớ"]
        assert executor_log == [("add_member_trait", {"label": "Hài hước", "content": "Hay đùa"})]
        messages = clients[1].payloads[0]["messages"]
        assistant = next(item for item in messages if item.get("role") == "assistant")
        tool_result = next(item for item in messages if item.get("role") == "tool")
        assert assistant["tool_calls"][0]["function"]["arguments"] == '{"label":"Hài hước","content":"Hay đùa"}'
        assert assistant["reasoning_content"] == "Cần ghi nhớ"
        assert tool_result["tool_call_id"] == "call_1"
        assert json.loads(tool_result["content"])["saved"] is True

    def test_parallel_tool_calls_are_grouped_by_index_and_ids_match(self):
        first_stream = [
            _sse({"choices": [{"delta": {"tool_calls": [{
                "index": 1,
                "id": "call_b",
                "type": "function",
                "function": {"name": "add_memory", "arguments": '{"con'},
            }]}}]}),
            _sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": "call_a",
                "type": "function",
                "function": {"name": "add_member_trait", "arguments": '{"label":"Hài'},
            }]}}]}),
            _sse({"choices": [{"delta": {"tool_calls": [{
                "index": 1,
                "function": {"arguments": 'tent":"Đi nhóm"}'},
            }]}}]}),
            _sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "function": {"arguments": ' hước","content":"Hay đùa"}'},
            }]}}]}),
            _sse({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
            "data: [DONE]",
        ]
        second_stream = [_sse({"choices": [{"delta": {"content": "Xong"}}]}), "data: [DONE]"]
        engine, clients = _fake_stream_engine([first_stream, second_stream])
        executor_log = []

        def executor(name, args):
            executor_log.append((name, args))
            return {"ok": True}

        assert _stream_openai(engine, CHAT_MEMORY_TOOLS, executor) == ["Xong"]
        assert executor_log == [
            ("add_member_trait", {"label": "Hài hước", "content": "Hay đùa"}),
            ("add_memory", {"content": "Đi nhóm"}),
        ]
        messages = clients[1].payloads[0]["messages"]
        assistant = next(item for item in messages if item.get("role") == "assistant")
        tool_results = [item for item in messages if item.get("role") == "tool"]
        assert [item["id"] for item in assistant["tool_calls"]] == ["call_a", "call_b"]
        assert [item["tool_call_id"] for item in tool_results] == ["call_a", "call_b"]

    def test_retries_without_tool_choice_but_keeps_streaming_tools(self):
        first = _FakeStreamingClient(
            [],
            status_code=400,
            payload={"error": {"message": "tool_choice is not supported"}},
        )
        second = _FakeStreamingClient([
            _sse({"choices": [{"delta": {"content": "OK"}}]}),
            "data: [DONE]",
        ])
        clients = [first, second]
        queue = list(clients)
        engine = AiEngine(client_factory=lambda _timeout: queue.pop(0))

        assert _stream_openai(engine, SAMPLE_TOOLS, lambda name, args: {"ok": True}) == ["OK"]
        assert "tools" in second.payloads[0]
        assert "tool_choice" not in second.payloads[0]

    def test_truncated_tool_stream_is_not_executed(self):
        stream = [
            _sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "add_memory", "arguments": '{"content":"Đi nhóm"}'},
            }]}}]}),
            _sse({"choices": [{"delta": {}, "finish_reason": "length"}]}),
            "data: [DONE]",
        ]
        engine, _clients = _fake_stream_engine([stream])
        executor_log = []
        with pytest.raises(RuntimeError, match="chưa hoàn chỉnh"):
            _stream_openai(engine, CHAT_MEMORY_TOOLS, lambda name, args: executor_log.append((name, args)))
        assert executor_log == []

    def test_invalid_tool_json_returns_error_without_executing(self):
        first_stream = [
            _sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "add_memory", "arguments": '{"content":'},
            }]}}]}),
            _sse({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
            "data: [DONE]",
        ]
        second_stream = [_sse({"choices": [{"delta": {"content": "Mình chưa lưu được."}}]}), "data: [DONE]"]
        engine, clients = _fake_stream_engine([first_stream, second_stream])
        executor_log = []

        def executor(name, args):
            executor_log.append((name, args))
            return {"ok": True}

        assert _stream_openai(engine, CHAT_MEMORY_TOOLS, executor) == ["Mình chưa lưu được."]
        assert executor_log == []
        messages = clients[1].payloads[0]["messages"]
        tool_result = next(item for item in messages if item.get("role") == "tool")
        assert json.loads(tool_result["content"])["ok"] is False
        assert "JSON" in json.loads(tool_result["content"])["error"]


# ---------------------------------------------------------------------------
# 2. Gemini tool calling
# ---------------------------------------------------------------------------

class TestGeminiToolCalling:
    def test_single_round_function_call(self):
        """Provider returns functionCall, executor is called, final text reply returned."""
        call_count = 0

        def handler(url, payload, headers):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _gemini_function_call_reply([{
                    "name": "add_member_trait",
                    "args": {"label": "Thích cà phê", "content": "Uống cà phê mỗi sáng"},
                }])
            return _gemini_reply("Đã ghi nhớ bạn thích cà phê!")

        engine, calls = _fake_engine(handler)
        executor_log = []

        def executor(name, args):
            executor_log.append((name, args))
            return {"ok": True, "saved": True}

        result = engine.call_provider(
            provider="gemini",
            model="gemini-2.5-flash",
            api_key="AIzaTestKey123456789012345678901234567",
            base_url="",
            system_prompt="system",
            history=[],
            user_message="hello",
            tools=SAMPLE_TOOLS,
            tool_executor=executor,
        )
        assert "cà phê" in result
        assert len(executor_log) == 1
        assert executor_log[0][0] == "add_member_trait"
        assert executor_log[0][1]["content"] == "Uống cà phê mỗi sáng"

        # Verify the second request has functionResponse
        second_body = calls[1]["json"]
        contents = second_body["contents"]
        assert any(
            isinstance(part, dict) and "functionResponse" in part
            for content_item in contents
            for part in content_item.get("parts", [])
        )

    def test_gemini_tools_payload_format(self):
        """Gemini tools should be wrapped in functionDeclarations."""
        engine, calls = _fake_engine(lambda url, p, h: _gemini_reply("OK"))
        engine.call_provider(
            provider="gemini",
            model="gemini-2.5-flash",
            api_key="AIzaTestKey123456789012345678901234567",
            base_url="",
            system_prompt="system",
            history=[],
            user_message="hello",
            tools=SAMPLE_TOOLS,
            tool_executor=lambda name, args: {"ok": True},
        )
        body = calls[0]["json"]
        assert "tools" in body
        assert body["tools"][0]["functionDeclarations"][0]["name"] == "add_member_trait"

    def test_multiple_function_calls_in_one_round(self):
        """Multiple function calls in a single Gemini response are all executed."""
        call_count = 0

        def handler(url, payload, headers):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _gemini_function_call_reply([
                    {"name": "add_member_trait", "args": {"label": "L1", "content": "C1"}},
                    {"name": "add_member_trait", "args": {"label": "L2", "content": "C2"}},
                ])
            return _gemini_reply("Đã lưu 2 đặc điểm!")

        engine, _ = _fake_engine(handler)
        executor_log = []

        def executor(name, args):
            executor_log.append((name, args))
            return {"ok": True}

        result = engine.call_provider(
            provider="gemini",
            model="gemini-2.5-flash",
            api_key="AIzaTestKey123456789012345678901234567",
            base_url="",
            system_prompt="system",
            history=[],
            user_message="hello",
            tools=SAMPLE_TOOLS,
            tool_executor=executor,
        )
        assert len(executor_log) == 2
        assert executor_log[0][1]["label"] == "L1"
        assert executor_log[1][1]["label"] == "L2"


# ---------------------------------------------------------------------------
# 3. Unsupported tools graceful fallback
# ---------------------------------------------------------------------------

class TestUnsupportedToolsFallback:
    def test_openai_retries_without_tool_choice_but_keeps_tools(self):
        """Provider supports tools but rejects tool_choice; retry with tools only."""
        call_count = 0

        def handler(url, payload, headers):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _FakeResponse(
                    {"error": {"message": "tool_choice is not supported by this model"}},
                    status_code=400,
                )
            return _openai_reply("Phản hồi bình thường")

        engine, calls = _fake_engine(handler)
        result = engine.call_provider(
            provider="openai",
            model="gpt-4o-mini",
            api_key="sk-test",
            base_url="",
            system_prompt="system",
            history=[],
            user_message="hello",
            tools=SAMPLE_TOOLS,
            tool_executor=lambda name, args: {"ok": True},
        )
        assert result.strip() == "Phản hồi bình thường"
        assert len(calls) == 2
        assert "tools" in calls[1]["json"]
        assert "tool_choice" not in calls[1]["json"]

    def test_openai_fallback_when_tools_are_unsupported(self):
        call_count = 0

        def handler(url, payload, headers):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _FakeResponse(
                    {"error": {"message": "tools are not supported by this model"}},
                    status_code=400,
                )
            return _openai_reply("Phản hồi bình thường")

        engine, calls = _fake_engine(handler)
        result = engine.call_provider(
            provider="openai",
            model="gpt-4o-mini",
            api_key="sk-test",
            base_url="",
            system_prompt="system",
            history=[],
            user_message="hello",
            tools=SAMPLE_TOOLS,
            tool_executor=lambda name, args: {"ok": True},
        )
        assert result.strip() == "Phản hồi bình thường"
        assert "tools" not in calls[1]["json"]
        assert "tool_choice" not in calls[1]["json"]

    def test_gemini_fallback_on_function_declaration_error(self):
        """Gemini 400 with 'function' in error triggers retry without tools."""
        call_count = 0

        def handler(url, payload, headers):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _FakeResponse(
                    {"error": {"message": "function declaration is not supported"}},
                    status_code=400,
                )
            return _gemini_reply("Phản hồi bình thường")

        engine, calls = _fake_engine(handler)
        result = engine.call_provider(
            provider="gemini",
            model="gemini-2.5-flash",
            api_key="AIzaTestKey123456789012345678901234567",
            base_url="",
            system_prompt="system",
            history=[],
            user_message="hello",
            tools=SAMPLE_TOOLS,
            tool_executor=lambda name, args: {"ok": True},
        )
        assert result.strip() == "Phản hồi bình thường"
        assert "tools" not in calls[1]["json"]

    def test_non_tool_400_still_raises(self):
        """A 400 error that is NOT tool-related should still raise."""
        engine, _ = _fake_engine(
            lambda url, p, h: _FakeResponse(
                {"error": {"message": "Invalid request: missing required field"}},
                status_code=400,
            )
        )
        with pytest.raises(ai_module.AiProviderError):
            engine.call_provider(
                provider="openai",
                model="gpt-4o-mini",
                api_key="sk-test",
                base_url="",
                system_prompt="system",
                history=[],
                user_message="hello",
                tools=SAMPLE_TOOLS,
                tool_executor=lambda name, args: {"ok": True},
            )


# ---------------------------------------------------------------------------
# 4. _parse_tool_args and _execute_tool_call helpers
# ---------------------------------------------------------------------------

class TestToolHelpers:
    def test_parse_tool_args_dict(self):
        assert AiEngine._parse_tool_args({"a": 1}) == {"a": 1}

    def test_parse_tool_args_json_string(self):
        assert AiEngine._parse_tool_args('{"a": 1}') == {"a": 1}

    def test_parse_tool_args_bad_json(self):
        assert AiEngine._parse_tool_args("not json") == {}

    def test_parse_tool_args_none(self):
        assert AiEngine._parse_tool_args(None) == {}

    def test_parse_tool_args_empty_string(self):
        assert AiEngine._parse_tool_args("") == {}

    def test_parse_tool_args_non_object_json(self):
        # JSON array should return empty dict
        assert AiEngine._parse_tool_args("[1,2]") == {}

    def test_execute_tool_call_success(self):
        result = AiEngine._execute_tool_call(
            lambda name, args: {"ok": True, "saved": True},
            "add_memory",
            {"content": "test"},
        )
        assert result["ok"] is True

    def test_execute_tool_call_exception(self):
        def bad_executor(name, args):
            raise ValueError("boom")

        result = AiEngine._execute_tool_call(bad_executor, "add_memory", {})
        assert result["ok"] is False
        assert "boom" in result["error"]

    def test_execute_tool_call_non_dict_result(self):
        result = AiEngine._execute_tool_call(
            lambda name, args: "string result",
            "test",
            {},
        )
        assert result["ok"] is True
        assert result["result"] == "string result"

    def test_is_unsupported_tools_error(self):
        err_400_tool = ai_module.AiProviderError("tool_choice not supported", provider="openai", status_code=400)
        assert AiEngine._is_unsupported_tools_error(err_400_tool) is True

        err_400_other = ai_module.AiProviderError("bad request", provider="openai", status_code=400)
        assert AiEngine._is_unsupported_tools_error(err_400_other) is False

        err_500_tool = ai_module.AiProviderError("tool issue", provider="openai", status_code=500)
        assert AiEngine._is_unsupported_tools_error(err_500_tool) is False

        err_404_declaration = ai_module.AiProviderError("function declaration error", provider="gemini", status_code=404)
        assert AiEngine._is_unsupported_tools_error(err_404_declaration) is True


# ---------------------------------------------------------------------------
# 5. compile_system_prompt with memory_tools_enabled
# ---------------------------------------------------------------------------

class TestCompileSystemPromptMemoryTools:
    def test_tools_enabled_adds_tool_section(self):
        settings = AiSettings()
        prompt = compile_system_prompt(settings, memory_tools_enabled=True)
        assert "CÔNG CỤ GHI NHỚ & HỒ SƠ" in prompt
        assert "add_member_trait" in prompt
        assert "add_memory" in prompt
        assert "gọi công cụ (tool) thành công" in prompt
        # Old restrictive rule should NOT be present
        assert "Không tuyên bố đã ghi nhớ, sửa, xóa ký ức" not in prompt

    def test_tools_disabled_has_restrictive_rule(self):
        settings = AiSettings()
        prompt = compile_system_prompt(settings, memory_tools_enabled=False)
        assert "CÔNG CỤ GHI NHỚ & HỒ SƠ" not in prompt
        assert "Không tuyên bố đã ghi nhớ, sửa, xóa ký ức" in prompt

    def test_default_no_tools(self):
        settings = AiSettings()
        prompt = compile_system_prompt(settings)
        assert "CÔNG CỤ GHI NHỚ & HỒ SƠ" not in prompt


# ---------------------------------------------------------------------------
# 6. enforce_reply_capabilities with tool saved
# ---------------------------------------------------------------------------

class TestEnforceReplyCapabilitiesToolSaved:
    def test_memory_claim_blocked_when_no_tool_saved(self):
        result = enforce_reply_capabilities(
            "Mình đã ghi nhớ tính cách của bạn rồi!",
            memory_tools_available=True,
            memory_tool_saved=False,
        )
        # Should be replaced with capability notice
        assert "chưa thể ghi" in result.casefold() or "ký ức" in result.casefold()

    def test_memory_claim_allowed_when_tool_saved(self):
        result = enforce_reply_capabilities(
            "Mình đã ghi nhớ tính cách của bạn rồi!",
            memory_tools_available=True,
            memory_tool_saved=True,
        )
        assert "đã ghi nhớ" in result

    def test_memory_claim_blocked_without_tools(self):
        result = enforce_reply_capabilities(
            "Mình đã lưu thông tin của bạn.",
            memory_tools_available=False,
            memory_tool_saved=False,
        )
        assert "chưa thể ghi" in result.casefold() or "ký ức" in result.casefold()

    def test_normal_text_passes_through(self):
        result = enforce_reply_capabilities(
            "Chào bạn, hôm nay thời tiết đẹp nhỉ!",
            memory_tools_available=True,
            memory_tool_saved=False,
        )
        assert "Chào bạn" in result


# ---------------------------------------------------------------------------
# 7. CHAT_MEMORY_TOOLS constant
# ---------------------------------------------------------------------------

class TestChatMemoryToolsConstant:
    def test_has_expected_tools(self):
        names = {t["name"] for t in CHAT_MEMORY_TOOLS}
        assert "add_member_trait" in names
        assert "add_memory" in names

    def test_all_have_parameters(self):
        for tool in CHAT_MEMORY_TOOLS:
            assert "parameters" in tool
            assert tool["parameters"]["type"] == "object"
            assert "properties" in tool["parameters"]

    def test_required_fields(self):
        trait_tool = next(t for t in CHAT_MEMORY_TOOLS if t["name"] == "add_member_trait")
        assert "label" in trait_tool["parameters"]["required"]
        assert "content" in trait_tool["parameters"]["required"]

        memory_tool = next(t for t in CHAT_MEMORY_TOOLS if t["name"] == "add_memory")
        assert "content" in memory_tool["parameters"]["required"]


# ---------------------------------------------------------------------------
# 8. Controller: _chat_memory_tools_for_reply
# ---------------------------------------------------------------------------

def _make_controller(tmp_path, qtbot):
    paths = AppPaths(tmp_path)
    controller = Controller(paths)
    qtbot.addWidget(controller.window)
    return controller


def _seed_conversation(controller, thread_id="thread-1", thread_kind="user"):
    controller.storage.apply_event({
        "eventId": "evt-seed",
        "connectionId": "conn-seed",
        "seq": 1,
        "eventType": "message",
        "accountId": controller.account_id,
        "normalized": {
            "messageId": "msg-seed",
            "threadId": thread_id,
            "threadKind": thread_kind,
            "senderId": "user-1",
            "senderName": "Người A",
            "serverTsMs": 1_700_000_000_000,
            "kind": "text",
            "text": "Xin chào",
            "media": [],
        },
        "raw": {},
    })


class TestControllerChatMemoryTools:
    def test_returns_tools_when_memory_enabled(self, qtbot, tmp_path):
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            tools, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            assert tools is not None
            assert executor is not None
        finally:
            controller.close()

    def test_returns_none_when_memory_disabled(self, qtbot, tmp_path):
        controller = _make_controller(tmp_path, qtbot)
        try:
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": False}}})
            tools, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            assert tools is None
            assert executor is None
        finally:
            controller.close()

    def test_returns_none_when_auto_learn_disabled(self, qtbot, tmp_path):
        controller = _make_controller(tmp_path, qtbot)
        try:
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": False}}})
            tools, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            assert tools is None
            assert executor is None
        finally:
            controller.close()

    def test_add_member_trait_saves_to_storage(self, qtbot, tmp_path):
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            tools, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            result = executor("add_member_trait", {
                "label": "Thích trà sữa",
                "content": "Hay uống trà sữa mỗi chiều",
                "confidence": 0.85,
            })
            assert result["ok"] is True
            assert result["saved"] is True

            # Verify saved in storage
            profile = controller.storage.get_ai_member_profile(controller.account_id, "user-1")
            assert profile is not None
            traits = profile.get("traits", [])
            assert len(traits) >= 1
            assert any("trà sữa" in str(t.get("content", "")).lower() for t in traits)
        finally:
            controller.close()

    def test_add_memory_saves_to_storage(self, qtbot, tmp_path):
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            tools, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            result = executor("add_memory", {
                "content": "Hẹn gặp lúc 10h sáng thứ 2 tuần sau",
                "kind": "commitment",
                "scope": "thread",
            })
            assert result["ok"] is True
            assert result["saved"] is True

            # Verify saved in storage
            memories = controller.storage.list_ai_memories(
                controller.account_id,
                thread_id="thread-1",
                status="active",
            )
            assert len(memories) >= 1
            assert any("10h" in str(m.get("content", "")) for m in memories)
        finally:
            controller.close()

    def test_rejects_sensitive_content_trait(self, qtbot, tmp_path):
        """Passwords and OTP should be blocked from traits."""
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            _, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            result = executor("add_member_trait", {
                "label": "Mật khẩu",
                "content": "Password là abc123",
            })
            assert result["ok"] is False
            assert "nhạy cảm" in result["error"]
        finally:
            controller.close()

    def test_rejects_sensitive_content_memory(self, qtbot, tmp_path):
        """Sensitive info should be blocked from memories."""
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            _, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            result = executor("add_memory", {
                "content": "Mã OTP của tôi là 123456",
            })
            assert result["ok"] is False
            assert "nhạy cảm" in result["error"]
        finally:
            controller.close()

    def test_rejects_too_short_content(self, qtbot, tmp_path):
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            _, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            # Short trait content
            result = executor("add_member_trait", {"label": "Test label đúng", "content": "ab"})
            assert result["ok"] is False

            # Short memory content
            result = executor("add_memory", {"content": "ab"})
            assert result["ok"] is False
        finally:
            controller.close()

    def test_rejects_generic_label(self, qtbot, tmp_path):
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            _, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            result = executor("add_member_trait", {
                "label": "Tính cách",
                "content": "Người này rất vui vẻ",
            })
            assert result["ok"] is False
            assert "cụ thể" in result["error"]
        finally:
            controller.close()

    def test_rejects_deleted_profile(self, qtbot, tmp_path):
        """Cannot add traits to a deleted profile."""
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            # Create then soft-delete the profile via storage API
            controller.storage.upsert_ai_member_profile(
                controller.account_id,
                "user-1",
                {"display_name": "Người A", "traits": []},
            )
            controller.storage.delete_ai_member_profile(controller.account_id, "user-1")
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            _, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            result = executor("add_member_trait", {
                "label": "Thích đọc sách",
                "content": "Hay đọc sách mỗi tối",
            })
            assert result["ok"] is False
            assert "xóa" in result["error"]
        finally:
            controller.close()

    def test_respects_suppressed_sources(self, qtbot, tmp_path):
        """Previously-deleted trait sources should not be re-saved on the first call."""
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            # Create a profile with msg-seed in suppressed list
            controller.storage.upsert_ai_member_profile(
                controller.account_id,
                "user-1",
                {
                    "display_name": "Người A",
                    "traits": [],
                    "suppressed_source_message_ids": ["msg-seed"],
                },
            )
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            _, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            result = executor("add_member_trait", {
                "label": "Thích thể thao",
                "content": "Chơi bóng đá hàng tuần",
            })
            assert result["ok"] is False
            assert "xóa" in result["error"] or "chỉnh sửa" in result["error"]
        finally:
            controller.close()

    def test_unknown_tool_name_rejected(self, qtbot, tmp_path):
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            _, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            result = executor("unknown_tool", {"content": "test"})
            assert result["ok"] is False
            assert "không hợp lệ" in result["error"]
        finally:
            controller.close()

    def test_emits_aiMemoryChanged_signal(self, qtbot, tmp_path):
        controller = _make_controller(tmp_path, qtbot)
        try:
            _seed_conversation(controller)
            settings = AiSettings.from_dict({"features": {"memory": {"enabled": True, "autoLearn": True}}})
            _, executor = controller._chat_memory_tools_for_reply(
                thread_id="thread-1",
                thread_kind="user",
                message_id="msg-seed",
                sender_id="user-1",
                sender_name="Người A",
                conv={"name": "Người A"},
                settings=settings,
            )
            emitted = []
            controller.aiMemoryChanged.connect(lambda: emitted.append(True))

            executor("add_member_trait", {
                "label": "Thích nấu ăn",
                "content": "Hay nấu ăn vào cuối tuần",
            })
            assert len(emitted) == 1

            executor("add_memory", {
                "content": "Hẹn gặp nhau ở quán cà phê lúc 15h",
                "kind": "commitment",
            })
            assert len(emitted) == 2
        finally:
            controller.close()


# ---------------------------------------------------------------------------
# 9. generate_reply / stream_reply integration with tool tracking
# ---------------------------------------------------------------------------

class TestGenerateReplyToolTracking:
    def test_generate_reply_non_streaming_tracks_tool_saved(self):
        """Non-streaming generate_reply passes through tools and tracks saves."""
        call_count = 0

        def handler(url, payload, headers):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _openai_tool_call_reply([{
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "add_member_trait",
                        "arguments": json.dumps({"label": "Nhanh nhẹn", "content": "Phản hồi rất nhanh"}),
                    },
                }])
            return _openai_reply("Đã ghi nhớ bạn phản hồi nhanh!")

        engine, _ = _fake_engine(handler)

        def executor(name, args):
            return {"ok": True, "saved": True}

        settings = AiSettings.from_dict({
            "provider": "openai",
            "model": "gpt-4o-mini",
            "apiKey": "sk-test",
        })
        # Non-streaming (on_delta=None)
        result = engine.generate_reply(
            settings=settings,
            api_key="sk-test",
            fallback_api_key="",
            query="Chào bạn!",
            tools=SAMPLE_TOOLS,
            tool_executor=executor,
        )
        # The reply should contain the affirmative claim since tool saved
        assert "ghi nhớ" in result["text"]
        assert any(
            event.get("name") == "add_member_trait" and event.get("phase") == "ok"
            for event in result["tool_trace"]
        )

    def test_generate_reply_blocks_false_memory_claim(self):
        """When no tool saved data, memory claims are blocked."""
        engine, _ = _fake_engine(lambda url, p, h: _openai_reply("Mình đã ghi nhớ thông tin!"))

        settings = AiSettings.from_dict({
            "provider": "openai",
            "model": "gpt-4o-mini",
            "apiKey": "sk-test",
        })
        result = engine.generate_reply(
            settings=settings,
            api_key="sk-test",
            fallback_api_key="",
            query="Chào bạn!",
            tools=SAMPLE_TOOLS,
            tool_executor=lambda name, args: {"ok": True},
        )
        # The claim should be blocked
        combined = result["text"]
        assert "chưa thể ghi" in combined.casefold() or "ký ức" in combined.casefold()
        assert result["tool_trace"] == []


# ---------------------------------------------------------------------------
# 10. _normalize_tool_declarations
# ---------------------------------------------------------------------------

class TestNormalizeToolDeclarations:
    def test_valid_tools(self):
        result = AiEngine._normalize_tool_declarations(SAMPLE_TOOLS)
        assert len(result) == 1
        assert result[0]["name"] == "add_member_trait"

    def test_none_returns_empty(self):
        assert AiEngine._normalize_tool_declarations(None) == []

    def test_empty_returns_empty(self):
        assert AiEngine._normalize_tool_declarations([]) == []
        assert AiEngine._normalize_tool_declarations(()) == []

    def test_non_iterable_returns_empty(self):
        assert AiEngine._normalize_tool_declarations(42) == []

    def test_filters_invalid_items(self):
        result = AiEngine._normalize_tool_declarations([
            {"name": "good_tool", "description": "OK", "parameters": {"type": "object", "properties": {}}},
            "not a dict",
            {"no_name": True},
            None,
        ])
        assert len(result) == 1
        assert result[0]["name"] == "good_tool"


class TestFullContextAndWeaknessPrompts:
    def test_compile_system_prompt_includes_roster_board_and_followup_guidance(self):
        prompt = compile_system_prompt(
            AiSettings(),
            customer_context={
                "thread_name": "Nhóm Lớp",
                "is_group": True,
                "sender_name": "Trương Hoàng Nam",
                "sender_id": "u-nam",
                "group_purpose": "Trao đổi bài tập nhóm",
                "participants": [
                    {"user_id": "u-khang", "display_name": "Vũ Duy Khang", "alias": "Vú", "role": "Thành viên"},
                ],
                "board_items": ["[Ghim] Lịch nộp bài thứ 6"],
            },
            context_tools_enabled=True,
            weakness_tools_enabled=True,
        )
        assert "Mô tả / mục đích nhóm: Trao đổi bài tập nhóm" in prompt
        assert "group-members" in prompt
        assert "Vũ Duy Khang | biệt danh: Vú | Thành viên | ID: u-khang" in prompt
        assert "group-board" in prompt
        assert "[Ghim] Lịch nộp bài thứ 6" in prompt
        assert "nối tiếp" in prompt
        assert "CÔNG CỤ TRA CỨU NGỮ CẢNH" in prompt
        assert "ẢNH DÌM & ĐIỂM YẾU THÀNH VIÊN" in prompt

    def test_build_contents_merges_consecutive_same_role_history_turns(self):
        engine = AiEngine()
        history = [
            {"is_self": False, "text": "[Nguyễn Thành Hưng | ID: u1]: @Rem khang tên full là gì"},
            {"is_self": False, "text": "[Thành viên B | ID: u2]: @Rem gợi ý đi"},
            {"is_self": True, "text": "Chưa rõ bạn hỏi Khang nào ạ."},
        ]
        gemini_contents = engine._build_gemini_contents(history, "[Nam]: Vú ..... tiếp tục", None)
        assert [c["role"] for c in gemini_contents] == ["user", "model", "user"]
        assert "u1" in gemini_contents[0]["parts"][0]["text"]
        assert "u2" in gemini_contents[0]["parts"][0]["text"]

        openai_msgs = engine._build_openai_messages("sys", history, "[Nam]: Vú ..... tiếp tục", None)
        assert [m["role"] for m in openai_msgs] == ["system", "user", "assistant", "user"]
        assert "u1" in openai_msgs[1]["content"]
        assert "u2" in openai_msgs[1]["content"]
