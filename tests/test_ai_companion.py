from __future__ import annotations

import json
import sqlite3
import time

import pytest

from notistalker.ai import AiEngine, AiSettings
from notistalker.ai_companion import (
    ContextAssembler,
    HumanizerDispatcher,
    MediaCatalog,
    ModelRouter,
    ResponseParser,
    RoomSessionManager,
    ShadowProfilerTracker,
    apply_shadow_profiler_result,
    build_passive_profile_card,
    compute_debounce_ms,
    compute_typing_delay_ms,
    estimate_companion_tokens,
    format_multi_speaker_transcript,
    format_shadow_profiler_transcript,
    merge_shadow_transcript_entries,
    shadow_profiler_clean_text,
    should_retrieve_episodic_memory,
    should_track_shadow_message,
)
from notistalker.app import Controller
from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import SCHEMA_VERSION, Storage


def _storage(tmp_path) -> Storage:
    return Storage(tmp_path / "companion.sqlite3", new_key(), paths=AppPaths(tmp_path))


# ---------------------------------------------------------------------------
# Phase 1: Database v15 (user_personas, episodic_memories + memories_fts) & MediaCatalog
# ---------------------------------------------------------------------------


def test_v15_user_personas_episodic_memories_and_migration(tmp_path):
    db_path = tmp_path / "v14.sqlite3"
    key = new_key()
    storage = Storage(db_path, key, paths=AppPaths(tmp_path))
    assert SCHEMA_VERSION == 18
    assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    storage.ensure_account("acct-1")
    storage.close()

    # Simulate a v14 database upgrade
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DROP TRIGGER IF EXISTS trg_episodic_memories_fts_insert")
        conn.execute("DROP TRIGGER IF EXISTS trg_episodic_memories_fts_delete")
        conn.execute("DROP TRIGGER IF EXISTS trg_episodic_memories_fts_update")
        conn.execute("DROP TABLE IF EXISTS memories_fts")
        conn.execute("DROP TABLE IF EXISTS episodic_memories")
        conn.execute("DROP TABLE IF EXISTS user_personas")
        conn.execute("PRAGMA user_version=14")
        conn.commit()
    finally:
        conn.close()

    migrated = Storage(db_path, key, paths=AppPaths(tmp_path))
    try:
        assert migrated.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        persona = migrated.upsert_user_persona(
            "acct-1",
            "u-minh",
            display_name="Minh",
            persona={
                "vibe": "hay gáy sớm, dễ dỗi",
                "roast_points": ["rớt môn Hóa", "ngủ gật tiết 1", "sợ gián", "m1", "m2", "overflow"],
                "inside_jokes": ["đổ trà sữa lên bàn phím"],
                "communication_style": "thích khịa qua lại",
            },
            affection_delta=15,  # clamped per call to +10 -> 60
            interaction_delta=1,
        )
        assert persona["affection_score"] == 60
        assert persona["interaction_count"] == 1
        assert len(persona["persona"]["roast_points"]) == 5

        mem = migrated.add_episodic_memory(
            "acct-1",
            room_id="room-1",
            involved_user_ids=["u-minh", "u-huy"],
            keywords="trà sữa, bàn phím, trực nhật",
            summary="Minh làm đổ trà sữa lên bàn phím cơ khi trực nhật.",
            importance=4,
        )
        assert mem is not None
        hits = migrated.search_episodic_memories("acct-1", "room-1", "trà sữa", limit=2)
        assert len(hits) == 1
        assert "bàn phím" in hits[0]["summary"]
        # Room isolation check
        assert migrated.search_episodic_memories("acct-1", "room-other", "trà sữa", limit=2) == []
    finally:
        migrated.close()


def test_companion_budget_hard_cap_and_transcript_window():
    msgs = [
        {"message_id": f"m{i}", "sender_id": "u1", "sender_name": "Minh", "text": f"Tin nhắn số {i}"}
        for i in range(1, 21)
    ]
    ctx = ContextAssembler().assemble(
        recent_messages=msgs,
        query_hint="chào mọi người",
        budget_tokens=1200,
        window_size=20,
    )
    assert ctx.budget_tokens == 1000
    # transcript tối đa 15 tin, mặc định 12
    assert ctx.transcript.count("msg:") <= 15
    assert ctx.estimated_tokens <= 1000


def test_episodic_vectors_dedup_semantic_and_compaction(tmp_path):
    import time

    storage = Storage(tmp_path / "episodic.sqlite3", new_key(), paths=AppPaths(tmp_path))
    try:
        storage.ensure_account("acct-1")
        old_event = int(time.time() * 1000) - 90 * 86_400_000
        first = storage.add_episodic_memory(
            "acct-1",
            room_id="room-1",
            involved_user_ids=["u-minh"],
            keywords="trà sữa, bàn phím",
            summary="Minh làm đổ trà sữa lên bàn phím cơ khi trực nhật.",
            importance=2,
            event_at_ms=old_event,
        )
        duplicate = storage.add_episodic_memory(
            "acct-1",
            room_id="room-1",
            involved_user_ids=["u-huy"],
            keywords="trực nhật",
            summary="Minh làm đổ trà sữa lên bàn phím cơ khi trực nhật!",
            importance=3,
            event_at_ms=old_event + 1000,
        )
        unrelated = storage.add_episodic_memory(
            "acct-1",
            room_id="room-1",
            involved_user_ids=["u-linh"],
            keywords="giá vàng",
            summary="Cả nhóm bàn nhau chuyện giá vàng tăng mạnh cuối tuần.",
            importance=1,
            event_at_ms=old_event + 2000,
        )
        assert first is not None and duplicate is not None and unrelated is not None
        assert duplicate["id"] == first["id"]
        assert unrelated["id"] != first["id"]
        count = storage.connection.execute(
            "SELECT COUNT(*) FROM episodic_memories WHERE account_id = 'acct-1'"
        ).fetchone()[0]
        assert count == 2
        assert duplicate["involved_user_ids"] == ["u-minh", "u-huy"]
        assert duplicate["importance"] == 3

        hits = storage.search_episodic_memories_semantic(
            "acct-1", "room-1", "trà sữa bàn phím trực nhật", limit=5
        )
        assert hits and "cosine" in hits[0] and "recency" in hits[0] and hits[0]["score"] > 0
        stored = storage.list_episodic_memories("acct-1", "room-1")[0]
        assert stored["recall_count"] == 1

        assert storage.compress_episodic_memories("acct-1", older_than_days=60, max_recall_count=1) == 1
        compressed = [m for m in storage.list_episodic_memories("acct-1", "room-1") if m["importance"] == 1]
        assert compressed and compressed[0]["is_compressed"] is True
        assert storage.compress_episodic_memories("acct-1", older_than_days=60, max_recall_count=1) == 0
    finally:
        storage.close()


def test_media_catalog_loads_config_and_merges_db_items():
    catalog = MediaCatalog.load(
        db_stickers=[{"sticker_id": "stk-1", "emotion": "Cười đểu"}],
        db_weakness_photos=[
            {
                "photo_id": "wp-99",
                "target_user_id": "u1",
                "target_name": "Minh",
                "weakness_note": "ngủ gật",
            }
        ],
    )
    assert catalog.has_sticker("stk_khinh_bi")
    assert catalog.has_sticker("stk_cuoi_deu")
    assert catalog.has_sticker("stk-1")
    assert catalog.has_meme("wp-99")
    assert any(k.startswith("dim_minh_") for k in catalog.memes)


# ---------------------------------------------------------------------------
# Phase 2: Concurrency, Debounce & Multi-Speaker Transcript
# ---------------------------------------------------------------------------


def test_debounce_window_extends_for_short_typing_cues():
    assert compute_debounce_ms("Hôm nay họp lúc mấy giờ vậy mọi người?", 2000) == 2000
    assert compute_debounce_ms("ê", 2000) == 2800
    assert compute_debounce_ms("khoan", 2000) == 2800
    assert compute_debounce_ms("tao bảo này", 2000) == 2800


def test_room_session_manager_buffers_and_aborts_unsent_inflight():
    mgr = RoomSessionManager(use_timers=False)
    try:
        mgr.enqueue_message("r1", {"messageId": "m1", "text": "ê"})
        mgr.enqueue_message("r1", {"messageId": "m2", "text": "trà sữa không"})
        assert [m["messageId"] for m in mgr.pop_pending("r1")] == ["m1", "m2"]

        _lock, abort_ctrl = mgr.begin_generation("r1")
        assert abort_ctrl.aborted is False
        res = mgr.enqueue_message("r1", {"messageId": "m3", "text": "khoan đổi quán"})
        assert res["aborted_inflight"] is True
        assert abort_ctrl.aborted is True
        remaining = mgr.end_generation("r1", abort_ctrl)
        assert [m["messageId"] for m in remaining] == ["m3"]

        # Once sent_any is True, abort must NOT abort committed turn
        _lock2, abort_ctrl2 = mgr.begin_generation("r1")
        abort_ctrl2.sent_any = True
        res2 = mgr.enqueue_message("r1", {"messageId": "m4", "text": "thêm trân châu"})
        assert res2["aborted_inflight"] is False
        assert abort_ctrl2.aborted is False
        mgr.end_generation("r1", abort_ctrl2)
    finally:
        mgr.close()


def test_format_multi_speaker_transcript():
    msgs = [
        {
            "message_id": "m101",
            "sender_id": "u1",
            "sender_name": "Huy",
            "server_ts_ms": 1_700_000_000_000,
            "text": "nay ai trực nhật vậy",
        },
        {
            "message_id": "m102",
            "sender_id": "u2",
            "sender_name": "Linh",
            "server_ts_ms": 1_700_000_060_000,
            "quote": {"messageId": "m101"},
            "text": "tới lượt Minh",
        },
        {
            "message_id": "m103",
            "sender_id": "u3",
            "sender_name": "Minh",
            "server_ts_ms": 1_700_000_090_000,
            "kind": "image",
            "text": "",
        },
    ]
    out = format_multi_speaker_transcript(msgs, limit=15, vision_captions={"m103": "ảnh chụp phòng trực sạch bong"})
    assert "| msg:m101 | uid:u1 | Huy]: nay ai trực nhật vậy" in out
    assert "| msg:m102 | uid:u2 | Linh | reply:m101]: tới lượt Minh" in out
    assert "| msg:m103 | uid:u3 | Minh]: [Hình ảnh: ảnh chụp phòng trực sạch bong]" in out


# ---------------------------------------------------------------------------
# Phase 3: ContextAssembler, Conditional Episodic RAG & ModelRouter
# ---------------------------------------------------------------------------


def test_context_assembler_conditional_rag_and_budget(tmp_path):
    storage = _storage(tmp_path)
    try:
        storage.ensure_account("acct-1")
        storage.upsert_user_persona(
            "acct-1",
            "u1",
            display_name="Minh",
            persona={"vibe": "cọc nhưng hài", "roast_points": ["ngủ gật"], "inside_jokes": [], "communication_style": "lầy"},
            affection_score=72,
        )
        storage.upsert_user_persona(
            "acct-1",
            "u-inactive",
            display_name="Người Vắng Mặt",
            persona={"vibe": "không liên quan", "roast_points": [], "inside_jokes": [], "communication_style": ""},
        )
        storage.add_episodic_memory(
            "acct-1",
            room_id="room-1",
            involved_user_ids=["u1"],
            keywords="trực nhật, quên quét",
            summary="Minh từng quên trực nhật nguyên tuần trước.",
            importance=5,
        )

        msgs = [
            {"message_id": f"m{i}", "sender_id": "u1", "sender_name": "Minh", "text": f"Tin nhắn số {i}"}
            for i in range(1, 16)
        ]

        # Normal message -> NO episodic memory query injected
        assert should_retrieve_episodic_memory("ăn cơm chưa") is False
        assembler = ContextAssembler()
        normal_ctx = assembler.assemble(
            storage=storage,
            account_id="acct-1",
            room_id="room-1",
            recent_messages=msgs,
            query_hint="nay ăn gì",
            budget_tokens=950,
        )
        assert normal_ctx.estimated_tokens <= 950
        # Episodic luôn được truy xuất Top 5, kể cả khi câu hiện tại không có từ khóa gợi nhớ.
        assert len(normal_ctx.episodic_memories) == 1
        assert "Người Vắng Mặt" not in normal_ctx.system_prompt
        assert "Minh" in normal_ctx.system_prompt

        # Memory cue -> FTS5 episodic memory injected
        rag_ctx = assembler.assemble(
            storage=storage,
            account_id="acct-1",
            room_id="room-1",
            recent_messages=msgs,
            query_hint="hôm bữa ai quên trực nhật ấy nhỉ?",
            budget_tokens=950,
        )
        assert len(rag_ctx.episodic_memories) == 1
        assert "quên trực nhật" in rag_ctx.system_prompt
    finally:
        storage.close()


def test_model_router_selects_fast_vs_reasoning():
    settings = AiSettings(
        provider="gemini",
        model="gemini-2.5-flash",
        fallback_enabled=True,
        fallback_provider="deepseek",
        fallback_model="deepseek-reasoner",
        reasoning_model="gemini-2.5-pro",
    )
    fast = ModelRouter.select_route("ê đi ăn bún đậu không", settings)
    assert fast.tier == "fast"
    assert fast.model == "gemini-2.5-flash"

    deep = ModelRouter.select_route("/deep giải thích kỹ thuật toán Dijkstra", settings)
    assert deep.tier == "reasoning"
    assert deep.model == "gemini-2.5-pro"


# ---------------------------------------------------------------------------
# Phase 4: ResponseParser, Inline Tools & HumanizerDispatcher
# ---------------------------------------------------------------------------


def test_response_parser_tags_no_reply_and_humanizer_dispatcher():
    catalog = MediaCatalog(
        stickers={"stk_cuoi_deu": "cười đểu"},
        memes={"dim_minh": "ảnh Minh ngủ"},
    )
    silent = ResponseParser.parse("<think>Họ tự nói chuyện với nhau.</think>\n[NO_REPLY]", catalog=catalog)
    assert silent.no_reply is True
    assert "tự nói chuyện" in silent.thinking

    raw = (
        "<think>Minh đang gáy, tung ảnh dìm nhẹ</think>"
        "[REPLY:m103] Ủa alo || ai hôm qua ngủ quên tiết 1 vậy 😂 "
        "[STICKER:stk_cuoi_deu] [STICKER:invalid_key] [MEME:dim_minh]"
    )
    parsed = ResponseParser.parse(raw, catalog=catalog)
    assert parsed.no_reply is False
    assert parsed.reply_to_message_id == "m103"
    assert parsed.bubbles == ("Ủa alo", "ai hôm qua ngủ quên tiết 1 vậy 😂")
    assert parsed.sticker_keys == ("stk_cuoi_deu",)
    assert parsed.meme_keys == ("dim_minh",)

    sent_texts: list[tuple[str, str]] = []
    sent_stickers: list[str] = []
    sent_memes: list[str] = []
    sleeps: list[float] = []
    typing_states: list[bool] = []

    dispatcher = HumanizerDispatcher(sleep_fn=sleeps.append, delay_scale=1.0)
    summary = dispatcher.dispatch(
        parsed,
        send_text=lambda t, r: sent_texts.append((t, r)),
        send_sticker=sent_stickers.append,
        send_meme=sent_memes.append,
        set_typing=typing_states.append,
    )
    assert sent_texts == [("Ủa alo", "m103"), ("ai hôm qua ngủ quên tiết 1 vậy 😂", "")]
    assert sent_stickers == ["stk_cuoi_deu"]
    assert sent_memes == ["dim_minh"]
    expected_delay = compute_typing_delay_ms("ai hôm qua ngủ quên tiết 1 vậy 😂")
    assert summary["delays_ms"] == [expected_delay]
    assert sleeps == [expected_delay / 1000.0]
    assert typing_states == [True, False]


def test_ai_engine_inline_tool_loop_and_no_reply(monkeypatch):
    engine = AiEngine()
    calls = []

    def fake_call_provider(**kwargs):
        calls.append(kwargs["user_message"])
        if len(calls) == 1:
            return "<think>cần tra giá vàng</think>[TOOL:search|giá vàng hôm nay]"
        return "Vàng SJC nay khoảng 85 triệu đó || tranh thủ bán không 😅"

    monkeypatch.setattr(engine, "call_provider", fake_call_provider)
    tool_invocations = []
    parsed_capture = []
    companion_context = {
        "sticker_keys": "(chưa có sticker)",
        "meme_keys": "(chưa có ảnh dìm)",
    }
    result = engine.generate_reply(
        settings=AiSettings(),
        api_key="k",
        fallback_api_key="",
        query="giá vàng hôm nay nhiêu vậy?",
        inline_tool_executor=lambda name, arg: (
            tool_invocations.append((name, arg)) or {"ok": True, "price": "85 triệu"}
        ),
        companion_context=companion_context,
        on_companion_parsed=parsed_capture.append,
    )
    assert tool_invocations == [("search", "giá vàng hôm nay")]
    assert len(calls) == 2
    assert "Đã có kết quả tra cứu" in calls[1]
    assert "không gọi lại tag [TOOL:...]" in calls[1]
    assert result["chunks"] == ["Vàng SJC nay khoảng 85 triệu đó", "tranh thủ bán không 😅"]
    assert result["text"] == "Vàng SJC nay khoảng 85 triệu đó\n\ntranh thủ bán không 😅"
    assert result["no_reply"] is False
    assert parsed_capture and parsed_capture[0].bubbles == tuple(result["chunks"])

    monkeypatch.setattr(engine, "call_provider", lambda **_kwargs: "<think>im</think>[NO_REPLY]")
    silent_result = engine.generate_reply(
        settings=AiSettings(),
        api_key="k",
        fallback_api_key="",
        query="nói chuyện riêng",
        companion_context=companion_context,
    )
    assert silent_result["chunks"] == []
    assert silent_result["no_reply"] is True


# ---------------------------------------------------------------------------
# Phase 5: Shadow Profiler Worker
# ---------------------------------------------------------------------------


def test_shadow_profiler_tracker_and_worker(qtbot, tmp_path, monkeypatch):
    triggered = []
    tracker = ShadowProfilerTracker(
        on_trigger=lambda tid, _batch: triggered.append(tid),
        message_threshold=15,
        use_timers=False,
    )
    for idx in range(14):
        assert tracker.record_message(
            "room-shadow",
            {
                "sender_id": "u1",
                "text": f"tin số {idx} đủ dài để phân tích",
                "message_id": f"s{idx}",
                "event_at_ms": 1_700_000_000_000 + idx * 120_000,
            },
        ) is False
    assert triggered == []
    assert tracker.record_message(
        "room-shadow",
        {
            "sender_id": "u1",
            "text": "tin số 15 đủ dài để phân tích",
            "message_id": "s15",
            "event_at_ms": 1_700_000_000_000 + 15 * 120_000,
        },
    ) is True
    assert triggered == ["room-shadow"]
    assert tracker.pending_count("room-shadow") == 0
    tracker.close()

    controller = Controller(AppPaths(tmp_path))
    qtbot.addWidget(controller.window)
    try:
        controller.storage.apply_event({
            "eventId": "ev-sp-1",
            "connectionId": "conn-1",
            "seq": 1,
            "eventType": "message",
            "accountId": controller.account_id,
            "normalized": {
                "messageId": "msg-sp-1",
                "threadId": "room-sp",
                "threadKind": "group",
                "senderId": "u-minh",
                "senderName": "Minh",
                "serverTsMs": 1_700_000_000_000,
                "kind": "text",
                "text": "hôm nay tao lại ngủ quên tiết 1 nữa rồi",
                "media": [],
            },
            "raw": {},
        })
        controller.ai_settings.provider = "ollama"
        controller.ai_settings.model = "qwen2.5:7b"

        job = controller.storage.enqueue_ai_job(
            controller.account_id,
            {
                "job_type": "shadow_profiler",
                "dedupe_key": "shadow:room-sp:1",
                "payload": {"thread_id": "room-sp"},
            },
        )
        claimed = controller.storage.claim_ai_job(
            controller.account_id,
            job_types=["shadow_profiler"],
            worker_id="w-shadow",
            lease_ms=600_000,
        )

        monkeypatch.setattr(
            controller.ai_engine,
            "generate_structured",
            lambda **_kwargs: {
                "updated_personas": {
                    "u-minh": {
                        "vibe": "hay ngủ quên tiết 1, vui tính",
                        "roast_points": ["ngủ quên tiết 1"],
                        "inside_jokes": ["vụ ngủ quên điểm danh"],
                        "communication_style": "lầy lội",
                        "affection_delta": 2,
                    }
                },
                "new_memory": {
                    "involved_user_ids": ["u-minh"],
                    "keywords": "ngủ quên, tiết 1, Minh",
                    "summary": "Minh thú nhận tiếp tục ngủ quên tiết 1 sáng nay.",
                },
            },
        )
        controller._process_shadow_profiler_job(claimed, "w-shadow")

        stored_job = controller.storage.get_ai_job(controller.account_id, job["job_id"])
        assert stored_job["state"] == "completed"

        persona = controller.storage.get_user_persona(controller.account_id, "u-minh")
        assert persona is not None
        assert persona["affection_score"] == 52
        assert "ngủ quên tiết 1" in persona["persona"]["roast_points"]

        prof = controller.storage.get_ai_member_profile(controller.account_id, "u-minh")
        assert prof is not None
        assert any("ngủ quên tiết 1" in t.get("content", "") for t in prof.get("traits", []))

        ep_hits = controller.storage.search_episodic_memories(
            controller.account_id, "room-sp", "ngủ quên", limit=2
        )
        assert len(ep_hits) == 1
        assert "Minh" in ep_hits[0]["summary"]
    finally:
        controller.close()

# ---------------------------------------------------------------------------
# Passive Listener + Batch Observer
# ---------------------------------------------------------------------------


def test_shadow_profiler_clean_filter_drops_noise_commands_and_sensitive():
    assert shadow_profiler_clean_text("") == ""
    assert shadow_profiler_clean_text("😭😭😭") == ""
    assert shadow_profiler_clean_text("???") == ""
    assert shadow_profiler_clean_text("haha") == ""
    assert shadow_profiler_clean_text("ok luôn") == ""
    assert shadow_profiler_clean_text("đỉnh vcl") == ""
    assert shadow_profiler_clean_text("tối nay tao phải làm thêm ca đêm") != ""
    assert should_track_shadow_message({"text": "ừ", "sender_id": "u1"}) is False
    assert should_track_shadow_message({"text": "mật khẩu wifi nhà tao là 12345678"}) is False
    assert should_track_shadow_message({"text": "/hỏi mai họp lúc mấy giờ"}, is_ai_command=True) is False
    assert should_track_shadow_message({"text": "mai họp lúc mấy giờ vậy tụi mày"}) is True
    assert should_track_shadow_message({"text": "nội dung đủ dài nè", "is_self": True}) is False


def test_shadow_profiler_entries_merge_same_sender_within_window():
    base = 1_700_000_000_000
    entries = [
        {
            "sender_id": "u1",
            "sender_name": "Minh",
            "text": "nay tao đi học muộn",
            "message_id": "m1",
            "event_at_ms": base,
        },
        {
            "sender_id": "u1",
            "sender_name": "Minh",
            "text": "cô giáo gọi điểm danh luôn",
            "message_id": "m2",
            "event_at_ms": base + 40_000,
        },
        {
            "sender_id": "u2",
            "sender_name": "Lan",
            "text": "trời ơi buồn cười thế",
            "message_id": "m3",
            "event_at_ms": base + 50_000,
        },
        {
            "sender_id": "u1",
            "sender_name": "Minh",
            "text": "lần sau tao xin nghỉ ở nhà luôn",
            "message_id": "m4",
            "event_at_ms": base + 300_000,
        },
    ]
    merged = merge_shadow_transcript_entries(entries)
    assert len(merged) == 3
    assert merged[0]["message_ids"] == ["m1", "m2"]
    assert merged[0]["message_id"] == "m2"
    assert merged[0]["message_count"] == 2
    assert " / " in merged[0]["text"]
    assert merged[1]["sender_id"] == "u2"
    assert merged[2]["message_id"] == "m4"
    transcript = format_shadow_profiler_transcript(merged)
    assert "(u1)" in transcript
    assert "Minh" in transcript


def test_shadow_profiler_tracker_flushes_at_threshold_and_on_idle():
    batches: list[tuple[str, dict]] = []
    tracker = ShadowProfilerTracker(
        on_trigger=lambda tid, batch: batches.append((tid, batch)),
        message_threshold=50,
        idle_seconds=900,
        use_timers=False,
    )
    base = 1_700_000_000_000

    def _entry(idx: int) -> dict:
        return {
            "sender_id": f"u{idx % 3}",
            "sender_name": f"Người {idx % 3}",
            "text": f"nội dung tin số {idx} đủ dài để phân tích",
            "message_id": f"m{idx}",
            "message_ids": [f"m{idx}"],
            "message_count": 1,
            "event_at_ms": base + idx * 120_000,
        }

    for idx in range(49):
        assert tracker.record_message("room-1", _entry(idx)) is False
    assert batches == []
    assert tracker.pending_count("room-1") == 49
    assert tracker.record_message("room-1", _entry(49)) is True
    assert len(batches) == 1
    tid, batch = batches[0]
    assert tid == "room-1"
    assert batch["message_count"] == 50
    assert len(batch["entries"]) == 50
    assert batch["first_message_id"] == "m0"
    assert batch["last_message_id"] == "m49"

    # Tin đến trong lúc in-flight vẫn nằm trong buffer mới.
    assert tracker.record_message("room-1", _entry(50)) is False
    assert tracker.pending_count("room-1") == 1
    tracker.finish_run("room-1")
    assert len(batches) == 1
    assert tracker.due_idle_rooms(now=time.monotonic() + 901) == ["room-1"]
    assert len(batches) == 2
    assert batches[1][1]["message_count"] == 1
    tracker.close()


def test_shadow_profiler_tracker_restores_batch_when_enqueue_fails():
    batches: list[tuple[str, dict]] = []
    tracker = ShadowProfilerTracker(
        on_trigger=lambda tid, batch: batches.append((tid, batch)),
        message_threshold=2,
        idle_seconds=900,
        use_timers=False,
    )
    tracker.record_message(
        "room-r",
        {"sender_id": "u1", "text": "tin một đủ dài", "message_id": "a1", "event_at_ms": 1},
    )
    assert (
        tracker.record_message(
            "room-r",
            {"sender_id": "u2", "text": "tin hai đủ dài", "message_id": "a2", "event_at_ms": 200_000},
        )
        is True
    )
    _tid, batch = batches[0]
    tracker.restore_batch("room-r", batch)
    assert tracker.pending_count("room-r") == 2
    assert (
        tracker.record_message(
            "room-r",
            {"sender_id": "u3", "text": "tin ba đủ dài", "message_id": "a3", "event_at_ms": 400_000},
        )
        is True
    )
    _tid2, batch2 = batches[1]
    assert [entry["message_id"] for entry in batch2["entries"]] == ["a1", "a2", "a3"]
    tracker.close()


def test_apply_shadow_profiler_compact_updates_accumulate_state_and_habits():
    first = {
        "updates": {
            "u1": {
                "add_traits": [
                    {"label": "Tính cách", "content": "hay kể chuyện cười nhạt", "confidence": 0.8}
                ],
                "psych_state": "đang stress vì deadline",
                "add_habits": ["uống cà phê mỗi sáng"],
                "social_note": "thân với Lan",
                "affection_delta": 2,
            },
            "u-unknown": {"psych_state": "không được phép"},
        }
    }
    profiles, _ = apply_shadow_profiler_result(
        None,
        account_id="acc",
        room_id="room",
        result=first,
        allowed_user_ids={"u1"},
        existing_profiles={},
    )
    assert set(profiles) == {"u1"}
    prof = profiles["u1"]
    assert prof["psych_state"] == "đang stress vì deadline"
    assert prof["social_note"] == "thân với Lan"
    assert prof["habits"] == ["uống cà phê mỗi sáng"]
    assert any("kể chuyện cười" in trait["content"] for trait in prof["traits"])

    second = {
        "updates": {
            "u1": {
                "psych_state": "vui vẻ trở lại",
                "add_habits": ["uống cà phê mỗi sáng", "hay thức khuya"],
                "add_traits": [
                    {
                        "label": "Tính cách",
                        "content": "nói chuyện rất nhẹ nhàng và hay quan tâm mọi người khi vui",
                        "confidence": 0.9,
                    }
                ],
            }
        }
    }
    profiles2, _ = apply_shadow_profiler_result(
        None,
        account_id="acc",
        room_id="room",
        result=second,
        allowed_user_ids={"u1"},
        existing_profiles={"u1": prof},
    )
    merged = profiles2["u1"]
    assert merged["psych_state"] == "vui vẻ trở lại"
    assert merged["habits"] == ["uống cà phê mỗi sáng", "hay thức khuya"]
    assert len(merged["traits"]) == 1
    assert "nhẹ nhàng" in merged["traits"][0]["content"]


def test_apply_shadow_profiler_scores_emotional_episodes():
    result = {
        "new_episodes": [
            {
                "involved_user_ids": ["u1"],
                "keywords": "deadline, cãi nhau",
                "summary": "Cả nhóm cãi nhau vì deadline rồi làm lành.",
                "importance": 4,
                "emotion": "tức giận",
                "emotion_intensity": 0.8,
            }
        ]
    }
    _, memories = apply_shadow_profiler_result(
        None,
        account_id="acc",
        room_id="room",
        result=result,
        allowed_user_ids={"u1"},
        existing_profiles={},
    )
    assert len(memories) == 1
    memory = memories[0]
    assert memory["emotion"] == "tức giận"
    assert memory["emotion_intensity"] == 0.8
    assert memory["importance_score"] > 0.5
    assert memory["decay_half_life_days"] > 45


def test_build_passive_profile_card_is_compact():
    card = build_passive_profile_card(
        {
            "traits": [{"content": "hay khịa nhẹ bạn bè", "status": "active"}],
            "psych_state": "đang vui",
            "habits": ["ngủ muộn"],
            "social_note": "thân với Lan",
        },
        {"persona": {"communication_style": "xưng mày tao"}},
    )
    assert "Tính cách" in card
    assert "Tâm lý hiện tại" in card
    assert "Thói quen" in card
    assert "Quan hệ trong nhóm" in card
    assert estimate_companion_tokens(card) <= 120
