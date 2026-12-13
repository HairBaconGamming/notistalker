from __future__ import annotations

from datetime import UTC, datetime

from notistalker.ai import AiSettings, compile_system_prompt
from notistalker.ai_companion import format_multi_speaker_transcript, format_shadow_profiler_transcript
from notistalker.ai_memory import select_memory_context
from notistalker.temporal import (
    TEMPORAL_MARKER,
    format_history_timestamps,
    format_relative_temporal,
    format_temporal_timestamp,
    parse_temporal,
    with_temporal_context,
)

NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)


def test_temporal_parsing_and_vietnam_calendar_boundaries():
    assert parse_temporal(1_700_000_000_000).year == 2023
    assert parse_temporal("2026-12-05 23:30:00").hour == 6
    assert parse_temporal("2026-12-05 23:30:00").day == 6
    assert format_relative_temporal("2026-12-05T16:30:00+00:00", NOW) == "hôm qua"
    assert format_relative_temporal("2026-12-03T12:00:00+00:00", NOW) == "3 ngày trước"
    assert format_relative_temporal("2026-12-06T11:58:00+00:00", NOW) == "2 phút trước"
    assert format_relative_temporal("2026-12-07T12:00:00+00:00", NOW) == "mốc thờii gian tương lai"
    assert format_temporal_timestamp("invalid", NOW) == "không rõ thờii gian"


def test_system_prompt_has_real_time_once():
    prompt = compile_system_prompt(AiSettings())
    assert TEMPORAL_MARKER in prompt
    assert "Asia/Ho_Chi_Minh (UTC+7)" in prompt
    assert with_temporal_context(prompt).count(TEMPORAL_MARKER) == 1


def test_history_timestamp_format_preserves_order_and_source():
    history = [
        {"message_id": "old", "text": "chuyện cũ", "event_at_ms": 1_700_000_000_000},
        {"message_id": "new", "text": "chuyện mới", "event_at_ms": 1_700_086_400_000},
    ]
    original = [dict(item) for item in history]
    formatted = format_history_timestamps(history, NOW)
    assert history == original
    assert [item["message_id"] for item in formatted] == ["old", "new"]
    assert all(item["text"].startswith("[Thờii gian:") for item in formatted)
    assert "—" in formatted[0]["text"]


def test_memory_context_keeps_timestamps_and_prompt_labels():
    memories = [{
        "memory_id": "mem-1", "status": "active", "kind": "event", "content": "Đội A đã chốt lịch demo",
        "source_message_id": "msg-1", "confidence": 0.9, "created_at_ms": 1_700_000_000_000,
        "updated_at_ms": 1_700_000_100_000, "event_at_ms": 1_700_000_000_000,
    }]
    selected = select_memory_context(memories, limit=3)
    assert selected[0]["created_at_ms"] == 1_700_000_000_000
    assert selected[0]["event_at_ms"] == 1_700_000_000_000
    prompt = compile_system_prompt(AiSettings(), memory_context=selected)
    assert "Nguồn: msg-1" in prompt
    assert "Thờii gian:" in prompt and "—" in prompt
    summary_prompt = compile_system_prompt(
        AiSettings(),
        untrusted_evidence=[{"source": "context-summary:room-1", "content": "Tóm tắt cũ", "event_at_ms": 1_700_000_000_000}],
    )
    assert "context-summary:room-1" in summary_prompt
    assert "Thờii gian:" in summary_prompt and "—" in summary_prompt


def test_companion_and_shadow_transcripts_use_temporal_labels():
    message = {
        "message_id": "m1", "sender_id": "u1", "sender_name": "Nam", "text": "Xin chào",
        "event_at_ms": 1_700_000_000_000, "server_ts_ms": 1_700_000_000_000,
    }
    companion = format_multi_speaker_transcript([message])
    shadow = format_shadow_profiler_transcript([message])
    assert "23:11:2023" not in companion
    assert "—" in companion and "—" in shadow
    assert "msg:m1" in companion and "u1" in shadow
