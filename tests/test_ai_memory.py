from __future__ import annotations

from notistalker.ai_memory import (
    MemberTraitCandidate,
    MemoryCandidate,
    build_memory_query,
    compress_context,
    compute_memory_importance_score,
    consolidate_candidates,
    cosine_similarity,
    decayed_memory_score,
    encode_memory_vector,
    extract_local_memories,
    lexical_similarity,
    memory_decay_half_life_days,
    memory_forget_action,
    merge_member_profile,
    score_memory_recall,
    select_memory_context,
)


def _message(message_id: str, text: str, **extra):
    return {"message_id": message_id, "text": text, "is_self": 0, **extra}


def test_extracts_preferences_decisions_commitments_and_deadlines():
    messages = [
        _message("m1", "Mình thích nhận checklist ngắn."),
        _message("m2", "Chốt lịch họp vào thứ Năm lúc 20:00."),
        _message("m3", "Tôi sẽ gửi bản tài liệu trước 18:00."),
        _message("m4", "Deadline cuối là 18:00 hôm nay."),
    ]
    kinds = {item.kind for item in extract_local_memories(messages, thread_id="thread-1")}
    assert {"preference", "decision", "commitment", "deadline"} <= kinds


def test_skips_self_ai_and_sensitive_messages():
    messages = [
        _message("m1", "Mật khẩu của tôi là 123456."),
        _message("m2", "Tôi sẽ gửi tài liệu.", is_self=1),
        _message("m3", "Tôi sẽ gửi tài liệu.", client_request_id="ai:request-1"),
    ]
    assert extract_local_memories(messages, thread_id="thread-1") == []


def test_member_scope_and_consolidation_increase_confidence():
    message = _message("m1", "Thường trả lời ngắn.", sender_id="member-1")
    first = extract_local_memories([message], thread_id="thread-1", member_id="member-1")[0]
    second = extract_local_memories([message], thread_id="thread-1", member_id="member-1")[0]
    merged = consolidate_candidates([first, second])
    assert len(merged) == 1
    assert merged[0].subject_type == "member"
    assert merged[0].subject_id == "member-1"
    assert merged[0].confidence > first.confidence


def test_select_memory_context_respects_limits_and_shape():
    memories = [
        {
            "subject_type": "thread",
            "subject_id": "thread-1",
            "kind": "decision",
            "content": "Họp thứ Năm lúc 20:00.",
            "source_message_id": "m1",
            "confidence": 0.8,
        },
        {
            "subject_type": "member",
            "subject_id": "member-1",
            "kind": "preference",
            "content": "Thích câu trả lời ngắn.",
            "source_message_id": "m2",
            "confidence": 0.7,
        },
    ]
    selected = select_memory_context(memories, limit=1, max_chars=500)
    assert len(selected) == 1
    assert selected[0]["source_message_id"] == "m1"
    assert selected[0]["scope"] == "thread"


def test_member_profile_merge_keeps_tool_candidate_sources():
    candidates = [
        MemberTraitCandidate("member-1", "Thích ví dụ", "Mình thích ví dụ có số liệu.", "m1", 0.8, "thread-1"),
        MemberTraitCandidate("member-1", "Thích ví dụ", "Tôi thích ví dụ thực tế.", "m2", 0.8, "thread-1"),
    ]
    merged = merge_member_profile(None, candidates, display_name="Thành viên A")
    assert len(merged["traits"]) == 1
    assert {item["message_id"] for item in merged["traits"][0]["sources"]} == {"m1", "m2"}
    assert set(merged["suppressed_source_message_ids"]) == {"m1", "m2"}


def test_member_profile_merge_auto_activates_traits_and_keeps_manual_summary():
    existing = {
        "summary": "Luôn xác nhận trước khi gửi.",
        "summary_source": "user",
        "traits": [{
            "key": "xac-nhan",
            "label": "Muốn được xác nhận",
            "content": "Xác nhận trước khi gửi.",
            "confidence": 0.8,
            "status": "active",
            "sources": [{"message_id": "m1", "thread_id": "thread-1"}],
        }],
    }
    candidate = MemoryCandidate(
        subject_type="member",
        subject_id="member-1",
        kind="personality",
        content="Thích ví dụ cụ thể.",
        source_message_id="m2",
        confidence=0.66,
        thread_id="thread-2",
    )
    merged = merge_member_profile(existing, [candidate, candidate], display_name="Thành viên A")
    assert merged["summary"] == existing["summary"]
    assert merged["summary_source"] == "user"
    assert merged["traits"][0]["status"] == "active"
    learned = next(item for item in merged["traits"] if item["content"] == candidate.content)
    assert learned["status"] == "active"
    assert learned["sources"][0]["message_id"] == "m2"
    assert learned["sources"][0]["thread_id"] == "thread-2"
    assert learned["sources"][0]["created_at_ms"] > 0


def test_member_profile_merge_keeps_legacy_pending_traits_inactive():
    existing = {
        "traits": [{
            "key": "vi-du",
            "label": "Thích ví dụ",
            "content": "Thích ví dụ cụ thể.",
            "confidence": 0.66,
            "status": "pending",
            "sources": [{"message_id": "m1", "thread_id": "thread-1"}],
        }],
    }
    merged = merge_member_profile(existing, [], display_name="Thành viên A")
    assert merged["traits"][0]["status"] == "pending"


def test_member_profile_merge_does_not_recreate_edited_or_deleted_sources():
    existing = {
        "summary": "Thành viên có xu hướng: Nội dung cũ",
        "summary_source": "auto",
        "suppressed_source_message_ids": ["m2"],
        "traits": [{
            "key": "trait-1",
            "label": "Thích ví dụ",
            "content": "Nội dung đã sửa",
            "confidence": 0.7,
            "status": "active",
            "sources": [{"message_id": "m1", "thread_id": "thread-1"}],
        }],
    }
    candidates = [
        MemoryCandidate("member", "member-1", "personality", "Nội dung gốc", "m1", 0.66, "thread-1"),
        MemoryCandidate("member", "member-1", "personality", "Nội dung đã xóa", "m2", 0.66, "thread-1"),
        MemoryCandidate("member", "member-1", "personality", "Nội dung mới", "m3", 0.66, "thread-1"),
    ]
    merged = merge_member_profile(existing, candidates, display_name="Thành viên A")
    assert [item["content"] for item in merged["traits"]] == ["Nội dung đã sửa", "Nội dung mới"]
    assert set(merged["suppressed_source_message_ids"]) == {"m1", "m2", "m3"}
    assert merged["summary"] == "Thành viên có xu hướng: Thích ví dụ; Xu hướng giao tiếp"


def test_context_compression_is_bounded_prioritized_and_keeps_previous_summary():
    messages = [
        _message("m1", "Câu chuyện thường ngày không quan trọng."),
        _message("m2", "Deadline báo cáo là 18:00 hôm nay.", sender_name="An"),
        _message("m3", "Tôi sẽ gửi tài liệu trước 17:00.", sender_name="Bình"),
        _message("m4", "Mật khẩu của tôi là 123456.", sender_name="An"),
    ]
    summary, source_ids = compress_context(messages, previous_summary="Quyết định trước đó: dùng bản A.", max_chars=500)
    assert len(summary) <= 500
    assert "Quyết định trước đó" in summary
    assert "Deadline báo cáo" in summary
    assert "Tôi sẽ gửi tài liệu" in summary
    assert "123456" not in summary
    assert "m2" in source_ids and "m3" in source_ids
    assert len(source_ids) == len(set(source_ids))

    previous = "A" * 350 + " ĐIỂM_350 " + "B" * 500 + " KẾT THỐC QUAN TRỌNG"
    summary, _source_ids = compress_context([], previous_summary=previous, max_chars=900)
    assert "ĐIỂM_350" in summary
    assert "KẾT THỐC QUAN TRỌNG" not in summary
    assert len(summary) <= 900


def test_lexical_vectors_and_recall_scoring():
    similar = lexical_similarity(
        "Minh làm đổ trà sữa lên bàn phím khi trực nhật",
        "Minh đổ trà sữa lên bàn phím cơ lúc trực nhật",
    )
    unrelated = lexical_similarity(
        "Minh làm đổ trà sữa lên bàn phím khi trực nhật",
        "giá vàng hôm nay tăng mạnh",
    )
    assert 0.0 < unrelated < similar
    assert abs(cosine_similarity(encode_memory_vector("trực nhật"), encode_memory_vector("trực nhật")) - 1.0) < 1e-5

    fresh = score_memory_recall(0.6, 0)
    old = score_memory_recall(0.6, 365 * 86_400_000)
    assert fresh["score"] > old["score"]
    assert old["score"] >= 0.8 * 0.6  # ký ức cũ vẫn giữ điểm cosine, không bị loại
    assert set(fresh) == {"score", "cosine", "recency", "importance"}


def test_memory_importance_emotion_and_time_decay():
    now = 1_750_000_000_000
    low = compute_memory_importance_score(1)
    high = compute_memory_importance_score(5, emotion_intensity=0.9)
    assert 0.0 < low < high <= 1.0
    assert compute_memory_importance_score(1, is_pinned=True) == 1.0
    assert memory_decay_half_life_days(5, emotion_intensity=1.0) > memory_decay_half_life_days(1)

    base = {"importance": 2, "event_at_ms": now, "decay_half_life_days": 30}
    fresh = decayed_memory_score(base, now_ms=now)
    aged = decayed_memory_score({**base, "event_at_ms": now - 365 * 86_400_000}, now_ms=now)
    assert fresh > aged
    assert aged >= compute_memory_importance_score(2) * 0.15 - 1e-6

    trivial = {"importance": 1, "event_at_ms": now - 400 * 86_400_000}
    moment = {"importance": 5, "emotion_intensity": 0.9, "event_at_ms": now - 400 * 86_400_000}
    assert memory_forget_action(trivial, now_ms=now) == "delete"
    assert memory_forget_action(moment, now_ms=now) == "compress"
    assert memory_forget_action({**trivial, "importance": 5}, now_ms=now) == "compress"
    assert memory_forget_action({**trivial, "is_pinned": True}, now_ms=now) == "keep"
    assert memory_forget_action({**trivial, "recall_count": 3}, now_ms=now) == "keep"


def test_build_memory_query_uses_last_two_messages_then_quote():
    recent = [
        {"message_id": "m1", "text": "tin cũ", "is_self": 0},
        {"message_id": "m2", "text": "tin trước", "is_self": 0},
        {"message_id": "m3", "text": "tin ngay trước", "is_self": 0},
    ]
    query = build_memory_query("hôm bữa sao ấy nhỉ", recent, {"text": "đoạn quote"})
    assert query == "hôm bữa sao ấy nhỉ tin trước tin ngay trước đoạn quote"
