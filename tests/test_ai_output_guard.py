from __future__ import annotations

from notistalker.ai import AiSettings, compile_system_prompt, enforce_reply_capabilities
from notistalker.ai_companion import ResponseParser


def test_clean_for_zalo_removes_markdown_without_gluing_words():
    cleaned = enforce_reply_capabilities("**quan trọng**đấy, nhớ `code` nhé", humanize=False)
    assert "quan trọng đấy" in cleaned
    assert "quan trọngđấy" not in cleaned
    assert "code" in cleaned


def test_memory_claim_is_blocked_without_a_saved_tool_result():
    cleaned = enforce_reply_capabilities(
        "Mình đã ghi nhớ thông tin này rồi nhé.",
        memory_tools_available=True,
        memory_tool_saved=False,
        humanize=False,
    )
    assert "chưa thể ghi" in cleaned.casefold()


def test_memory_claim_is_allowed_after_a_saved_tool_result():
    text = "Mình đã ghi nhớ thông tin này rồi nhé."
    cleaned = enforce_reply_capabilities(
        text,
        memory_tools_available=True,
        memory_tool_saved=True,
        humanize=False,
    )
    assert "chưa thể ghi" not in cleaned.casefold()


def test_retrieval_claim_is_blocked_without_context_tool_or_evidence():
    cleaned = enforce_reply_capabilities(
        "Mình đã tra cứu ký ức và thấy bạn thích cà phê.",
        context_tool_used=False,
        humanize=False,
    )
    assert "chưa tra cứu" in cleaned.casefold()
    allowed = enforce_reply_capabilities(
        "Mình đã tra cứu ký ức và thấy bạn thích cà phê.",
        context_tool_used=True,
        humanize=False,
    )
    assert "chưa tra cứu" not in allowed.casefold()


def test_output_contract_is_present_and_inline_tags_are_single_mechanism():
    native = compile_system_prompt(
        AiSettings(),
        None,
        memory_tools_enabled=True,
        context_tools_enabled=True,
    )
    assert "[HỢP ĐỒNG ĐẦU RA]" in native
    assert "Có thể gọi `[TOOL:tên|tham_số]`" not in native
    inline = compile_system_prompt(
        AiSettings(),
        None,
        memory_tools_enabled=False,
        context_tools_enabled=False,
        inline_tools_enabled=True,
        companion_context={"transcript": "An: chào"},
    )
    assert "Có thể gọi `[TOOL:tên|tham_số]`" in inline


def _parse(raw: str):
    return ResponseParser.parse(raw)


def test_parser_accepts_fullwidth_brackets_colons_backticks_and_spaces():
    no_reply = _parse(" ［ NO_REPLY ］ ")
    assert no_reply.no_reply
    ticked = _parse("`[NO_REPLY]`")
    assert ticked.no_reply
    tool = _parse('［TOOL：search_memory｜{"query":"cà phê"}］')
    assert len(tool.tool_calls) == 1
    assert tool.tool_calls[0].name == "search_memory"
    assert "cà phê" in tool.tool_calls[0].argument
    assert tool.no_reply is False


def test_parser_strips_malformed_control_tags_and_keeps_real_text():
    only_tag = _parse("[TOOL:search_memory")
    assert only_tag.no_reply
    assert only_tag.bubbles == ()
    mixed = _parse("Chào bạn [STICKER:vui] nhé")
    assert mixed.bubbles == ("Chào bạn", "nhé")


def test_parser_splits_bubbles_and_keeps_reply_target():
    parsed = _parse("[REPLY:msg-1] Xin chào || Hôm nay thế nào?")
    assert parsed.reply_to_message_id == "msg-1"
    assert parsed.bubbles == ("Xin chào", "Hôm nay thế nào?")
