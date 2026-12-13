from __future__ import annotations

import gc
import itertools
import sqlite3

import pytest

from notistalker.ai_memory import decayed_memory_score
from notistalker.security import new_key
from notistalker.storage import SCHEMA_VERSION, Storage


_EVENT_SEQ = itertools.count(1)


def _seed_message(
    storage: Storage,
    account_id: str,
    thread_id: str,
    message_id: str,
    text: str = "Tin nguồn",
    *,
    sender_id: str = "user-1",
    with_media: bool = False,
) -> list[str]:
    storage.ensure_account(account_id)
    seq = next(_EVENT_SEQ)
    normalized = {
        "messageId": message_id,
        "threadId": thread_id,
        "threadKind": "group",
        "senderId": sender_id,
        "senderName": f"Người gửi {sender_id}",
        "serverTsMs": 1_700_000_000_000 + seq,
        "kind": "text",
        "text": text,
        "media": [],
    }
    if with_media:
        normalized["kind"] = "file"
        normalized["media"] = [
            {
                "kind": "file",
                "scope": "message",
                "ordinal": 0,
                "candidates": ["https://files.example/document.pdf"],
                "originalName": "document.pdf",
                "declaredMime": "application/pdf",
                "declaredSize": 123,
            }
        ]
    result = storage.apply_event(
        {
            "eventId": f"event-{seq}",
            "connectionId": "connection-test",
            "seq": seq,
            "eventType": "message",
            "accountId": account_id,
            "normalized": normalized,
            "raw": {},
        }
    )
    return list(result["mediaIds"])


def _make_storage(tmp_path, name: str = "archive.sqlite3") -> Storage:
    return Storage(tmp_path / name, new_key())


def _downgrade_to_v10(database) -> None:
    conn = sqlite3.connect(database)
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        for trigger in (
            "trg_search_documents_fts_insert",
            "trg_search_documents_fts_delete",
            "trg_search_documents_fts_update",
        ):
            conn.execute(f'DROP TRIGGER IF EXISTS "{trigger}"')
        for table in (
            "search_documents_fts",
            "search_documents",
            "media_understanding_pages",
            "media_understanding",
            "ai_jobs",
            "ai_alert_outbox",
            "ai_alert_rules",
            "ai_memory_sources",
            "ai_memory_progress",
            "ai_memories",
            "ai_conversation_settings",
        ):
            conn.execute(f'DROP TABLE IF EXISTS "{table}"')
        conn.execute("DROP INDEX IF EXISTS idx_media_account_media_unique")
        conn.execute("PRAGMA user_version=10")
        conn.commit()
    finally:
        conn.close()


def _downgrade_to_v11(database) -> None:
    conn = sqlite3.connect(database)
    try:
        conn.execute("DROP TABLE IF EXISTS ai_context_summaries")
        conn.execute("DROP TABLE IF EXISTS ai_member_profiles")
        conn.execute("PRAGMA user_version=11")
        conn.commit()
    finally:
        conn.close()


def _v10_database(tmp_path):
    database = tmp_path / "v10.sqlite3"
    key = new_key()
    storage = Storage(database, key)
    _seed_message(
        storage,
        "account-1",
        "thread-1",
        "message-1",
        "Dữ liệu v10 còn nguyên",
        with_media=True,
    )
    storage.close()
    _downgrade_to_v10(database)
    return database, key


def test_fresh_v11_schema_and_optional_embeddings(tmp_path):
    storage = _make_storage(tmp_path)
    try:
        assert SCHEMA_VERSION == 18
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        tables = {
            row[0]
            for row in storage.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {
            "ai_conversation_settings",
            "ai_memories",
            "ai_memory_sources",
            "ai_memory_progress",
            "ai_alert_rules",
            "ai_alert_outbox",
            "ai_jobs",
            "media_understanding",
            "media_understanding_pages",
            "ai_member_profiles",
            "ai_context_summaries",
            "search_documents",
        } <= tables
        assert "search_embeddings" not in tables
        assert storage.search_fts_available == storage._fts5_available
        if storage._fts5_available:
            triggers = {
                row[0]
                for row in storage.connection.execute(
                    """
                    SELECT name FROM sqlite_master
                    WHERE type = 'trigger' AND tbl_name = 'search_documents'
                    """
                )
            }
            assert {
                "trg_search_documents_fts_insert",
                "trg_search_documents_fts_delete",
                "trg_search_documents_fts_update",
            } <= triggers

        media_indexes = [
            row[1]
            for row in storage.connection.execute("PRAGMA index_list(media)")
            if row[2]
        ]
        assert any(
            [row[2] for row in storage.connection.execute(f"PRAGMA index_info({name})")]
            == ["account_id", "media_id"]
            for name in media_indexes
        )
        settings_columns = {
            row[1]: row for row in storage.connection.execute("PRAGMA table_info(ai_conversation_settings)")
        }
        assert settings_columns["value_json"][3] == 0
        assert storage.connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert storage.integrity_check() == "ok"

        storage.enable_search_embeddings()
        assert storage.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'search_embeddings'"
        ).fetchone()
    finally:
        storage.close()


def test_v10_to_v11_migration_preserves_archive(tmp_path):
    database, key = _v10_database(tmp_path)
    storage = Storage(database, key)
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert storage.get_message("account-1", "message-1")["text"] == "Dữ liệu v10 còn nguyên"
        assert storage.list_media_for_message("account-1", "message-1")[0]["candidates"] == [
            "https://files.example/document.pdf"
        ]
        assert storage.get_ai_conversation_settings("account-1", "thread-1") == {}
        assert storage.connection.execute("SELECT COUNT(*) FROM search_documents").fetchone()[0] == 0
        assert storage.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ai_memories'"
        ).fetchone()
        assert storage.connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert storage.integrity_check() == "ok"
    finally:
        storage.close()


def test_v11_to_v12_migration_preserves_archive(tmp_path):
    database = tmp_path / "v11.sqlite3"
    key = new_key()
    storage = Storage(database, key)
    _seed_message(storage, "account-1", "thread-1", "message-1", "Dữ liệu v11 còn nguyên")
    storage.close()
    _downgrade_to_v11(database)

    storage = Storage(database, key)
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert storage.get_message("account-1", "message-1")["text"] == "Dữ liệu v11 còn nguyên"
        assert storage.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ai_member_profiles'"
        ).fetchone()
        assert storage.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ai_context_summaries'"
        ).fetchone()
        assert storage.connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert storage.integrity_check() == "ok"
    finally:
        storage.close()


def test_v10_to_v11_migration_rolls_back_all_v11_objects(tmp_path, monkeypatch):
    database, key = _v10_database(tmp_path)

    def fail_fts(self):
        raise sqlite3.OperationalError("forced FTS failure")

    monkeypatch.setattr(Storage, "_create_search_fts_schema_locked", fail_fts)
    with pytest.raises(sqlite3.OperationalError, match="forced FTS failure"):
        Storage(database, key)
    gc.collect()

    conn = sqlite3.connect(database)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 10
        assert conn.execute(
            "SELECT text FROM messages WHERE account_id = 'account-1' AND message_id = 'message-1'"
        ).fetchone()[0] == "Dữ liệu v10 còn nguyên"
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ai_memories'"
        ).fetchone() is None
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'search_documents'"
        ).fetchone() is None
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_media_account_media_unique'"
        ).fetchone() is None
    finally:
        conn.close()


def test_v10_migration_without_fts5_uses_like(tmp_path, monkeypatch):
    database, key = _v10_database(tmp_path)
    monkeypatch.setattr(Storage, "_sqlite_has_fts5", staticmethod(lambda conn: False))
    storage = Storage(database, key)
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert storage.search_fts_available is False
        assert storage.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'search_documents_fts'"
        ).fetchone() is None
        storage.rebuild_search_documents("account-1")
        assert [
            row["message_id"]
            for row in storage.search_documents("account-1", "Dữ liệu v10")
        ] == ["message-1"]
    finally:
        storage.close()


def test_conversation_settings_are_sparse_nullable_and_isolated(tmp_path):
    storage = _make_storage(tmp_path)
    try:
        _seed_message(storage, "account-1", "thread-1", "m-1")
        _seed_message(storage, "account-1", "thread-2", "m-2")
        _seed_message(storage, "account-2", "thread-1", "m-3")
        settings = storage.set_ai_conversation_settings(
            "account-1",
            "thread-1",
            {"model": "local-model", "temperature": None, "memoryEnabled": False},
        )
        assert settings == {
            "model": "local-model",
            "temperature": None,
            "memoryEnabled": False,
        }
        raw = storage.connection.execute(
            """
            SELECT value_json FROM ai_conversation_settings
            WHERE account_id = 'account-1' AND thread_id = 'thread-1' AND setting_key = 'temperature'
            """
        ).fetchone()[0]
        assert raw is None
        assert storage.get_ai_conversation_settings("account-1", "thread-2") == {}
        assert storage.get_ai_conversation_settings("account-2", "thread-1") == {}

        storage.set_ai_conversation_settings(
            "account-1", "thread-1", {"model' OR 1=1 --": "literal-key"}
        )
        assert storage.get_ai_conversation_settings("account-1", "thread-1")["model' OR 1=1 --"] == "literal-key"
        assert storage.reset_ai_conversation_settings("account-1", "thread-1", ["temperature"]) == 1
        assert "temperature" not in storage.get_ai_conversation_settings("account-1", "thread-1")
        assert storage.reset_ai_conversation_settings("account-2", "thread-1") == 0
        assert storage.reset_ai_conversation_settings("account-1", "thread-1") == 3
        assert storage.get_ai_conversation_settings("account-1", "thread-1") == {}
    finally:
        storage.close()


def test_memory_provenance_tombstone_encryption_and_account_isolation(tmp_path):
    storage = _make_storage(tmp_path)
    secret = "Nội dung ký ức cực nhạy cảm"
    evidence = "Bằng chứng gốc không được lưu plaintext"
    try:
        _seed_message(storage, "account-1", "thread-1", "message-1", "Họp lúc 9 giờ")
        _seed_message(storage, "account-2", "thread-1", "message-1", "Họp lúc 9 giờ")
        memory = storage.upsert_ai_memory(
            "account-1",
            {
                "memory_id": "memory-1",
                "thread_id": "thread-1",
                "user_id": "member-1",
                "memory_type": "deadline",
                "memory_key": "meeting",
                "content": secret,
                "confidence": 0.9,
                "is_pinned": True,
            },
        )
        assert memory["scope"] == "member"
        assert memory["content"] == secret
        source = storage.link_ai_memory_source(
            "account-1",
            "memory-1",
            {
                "message_id": "message-1",
                "start_offset": 0,
                "end_offset": 12,
                "evidence": evidence,
            },
        )
        assert source["evidence"] == evidence
        loaded = storage.get_ai_memory("account-1", "memory-1")
        assert loaded["source_count"] == 1
        assert loaded["sources"][0]["message_id"] == "message-1"
        assert storage.get_ai_memory("account-2", "memory-1") is None
        assert storage.list_ai_memories("account-2") == []
        with pytest.raises(ValueError):
            storage.link_ai_memory_source(
                "account-2", "memory-1", {"message_id": "message-1"}
            )

        raw = storage.connection.execute(
            """
            SELECT content_ciphertext FROM ai_memories
            WHERE account_id = 'account-1' AND memory_id = 'memory-1'
            """
        ).fetchone()[0]
        raw_evidence = storage.connection.execute(
            "SELECT evidence_ciphertext FROM ai_memory_sources WHERE account_id = 'account-1'"
        ).fetchone()[0]
        assert secret.encode() not in raw
        assert evidence.encode() not in raw_evidence

        assert storage.delete_ai_memory("account-1", "memory-1") is True
        assert storage.delete_ai_memory("account-1", "memory-1") is False
        assert storage.get_ai_memory("account-1", "memory-1") is None
        tombstone = storage.get_ai_memory("account-1", "memory-1", include_deleted=True)
        assert tombstone["status"] == "deleted"
        assert tombstone["content"] is None
        assert storage.list_ai_memories("account-1") == []
        restored = storage.upsert_ai_memory(
            "account-1",
            {
                "memory_id": "memory-1",
                "thread_id": "thread-1",
                "user_id": "member-1",
                "memory_type": "deadline",
                "content": secret,
            },
        )
        assert restored["status"] == "deleted"
        assert storage.list_ai_memories("account-1") == []
    finally:
        storage.close()


def test_memory_progress_is_monotonic_and_scoped(tmp_path):
    storage = _make_storage(tmp_path)
    try:
        _seed_message(storage, "account-1", "thread-1", "message-1")
        _seed_message(storage, "account-2", "thread-1", "message-1")
        storage.set_ai_memory_progress(
            "account-1",
            "thread-1",
            user_id="member-1",
            last_message_id="message-1",
            last_event_at_ms=100,
            processed_count=5,
        )
        storage.set_ai_memory_progress(
            "account-1",
            "thread-1",
            user_id="member-1",
            last_message_id="older",
            last_event_at_ms=50,
            processed_count=2,
        )
        progress = storage.get_ai_memory_progress("account-1", "thread-1", "member-1")
        assert progress["last_message_id"] == "message-1"
        assert progress["last_event_at_ms"] == 100
        assert progress["processed_count"] == 5
        assert storage.get_ai_memory_progress("account-2", "thread-1", "member-1") is None
        assert len(storage.list_ai_memory_progress("account-1", "thread-1")) == 1
        assert storage.delete_ai_memory_progress("account-2", "thread-1", "member-1") is False
        assert storage.delete_ai_memory_progress("account-1", "thread-1", "member-1") is True
    finally:
        storage.close()


def test_alert_rules_outbox_dedupe_and_lifecycle(tmp_path):
    storage = _make_storage(tmp_path)
    secret_rule_value = "khóa-bí-mật-cảnh-báo"
    try:
        _seed_message(storage, "account-1", "thread-1", "message-1")
        _seed_message(storage, "account-2", "thread-1", "message-1")
        rule = storage.upsert_ai_alert_rule(
            "account-1",
            {
                "rule_id": "rule-global",
                "rule_type": "keyword",
                "value": {"keywords": [secret_rule_value]},
                "channels": ["in_app", "windows"],
                "priority": 5,
            },
        )
        assert rule["value"]["keywords"] == [secret_rule_value]
        storage.upsert_ai_alert_rule(
            "account-1",
            {
                "rule_id": "rule-thread",
                "thread_id": "thread-1",
                "rule_type": "mention",
                "value": ["member-1"],
            },
        )
        assert len(storage.list_ai_alert_rules("account-1", "thread-1")) == 2
        assert storage.list_ai_alert_rules("account-2") == []
        assert storage.get_ai_alert_rule("account-2", "rule-global") is None
        raw_rule = storage.connection.execute(
            "SELECT value_ciphertext FROM ai_alert_rules WHERE account_id = 'account-1' AND rule_id = 'rule-global'"
        ).fetchone()[0]
        assert secret_rule_value.encode() not in raw_rule

        first = storage.enqueue_ai_alert(
            "account-1",
            {
                "message_id": "message-1",
                "rule_id": "rule-global",
                "title": "Cần chú ý",
                "body": "Nội dung cảnh báo",
            },
        )
        duplicate = storage.enqueue_ai_alert(
            "account-1", {"message_id": "message-1", "title": "Không ghi đè"}
        )
        assert first["enqueued"] is True
        assert duplicate["enqueued"] is False
        assert duplicate["alert_id"] == first["alert_id"]
        assert duplicate["title"] == "Cần chú ý"
        assert len(storage.list_ai_alerts("account-1")) == 1
        storage.enqueue_ai_alert("account-2", {"message_id": "message-1"})
        assert len(storage.list_ai_alerts("account-2")) == 1

        alert_id = first["alert_id"]
        assert storage.mark_ai_alert_read("account-1", alert_id) is True
        assert storage.list_ai_alerts("account-1", unread_only=True) == []
        assert storage.mark_ai_alert_read("account-2", alert_id) is False
        assert storage.dismiss_ai_alert("account-1", alert_id) is True
        assert storage.list_ai_alerts("account-1") == []
        assert storage.retry_ai_alert("account-1", alert_id) is True
        assert len(storage.list_ai_alerts("account-1", pending_only=True)) == 1
        assert storage.mark_ai_alert_delivered("account-1", alert_id) is True
        assert storage.list_ai_alerts("account-1", pending_only=True) == []
        assert storage.retry_ai_alert("account-1", alert_id) is True
        assert storage.fail_ai_alert("account-1", alert_id, "temporary", 0) is True
        alert = storage.list_ai_alerts("account-1", pending_only=True)[0]
        assert alert["attempts"] == 1
        assert alert["last_error"] == "temporary"

        assert storage.delete_ai_alert_rule("account-1", "rule-global") is True
        assert storage.list_ai_alerts("account-1")[0]["rule_id"] is None
    finally:
        storage.close()


def test_durable_jobs_dedupe_lease_recovery_and_idempotent_finish(tmp_path):
    storage = _make_storage(tmp_path)
    try:
        storage.ensure_account("account-1")
        storage.ensure_account("account-2")
        first = storage.enqueue_ai_job(
            "account-1",
            {
                "job_type": "memory_extract",
                "dedupe_key": "message-1",
                "payload": {"message_id": "message-1"},
                "max_attempts": 2,
            },
        )
        duplicate = storage.enqueue_ai_job(
            "account-1",
            {
                "job_type": "memory_extract",
                "dedupe_key": "message-1",
                "payload": {"message_id": "ignored"},
            },
        )
        assert first["enqueued"] is True
        assert duplicate["enqueued"] is False
        assert duplicate["job_id"] == first["job_id"]
        assert duplicate["payload"] == {"message_id": "message-1"}
        assert len(storage.list_ai_jobs("account-1")) == 1

        claimed = storage.claim_ai_job(
            "account-1", worker_id="worker-1", lease_ms=1_000, now_ms=10_000
        )
        assert claimed["attempts"] == 1
        assert storage.claim_ai_job("account-1", now_ms=10_100) is None
        assert storage.claim_ai_job("account-2", now_ms=10_100) is None
        assert storage.renew_ai_job(
            "account-1", claimed["job_id"], "worker-2", now_ms=10_100
        ) is False
        assert storage.renew_ai_job(
            "account-1", claimed["job_id"], "worker-1", lease_ms=2_000, now_ms=10_100
        ) is True
        assert storage.recover_expired_ai_job_leases("account-1", now_ms=12_101) == 1
        recovered = storage.get_ai_job("account-1", claimed["job_id"])
        assert recovered["state"] == "pending"
        assert recovered["attempts"] == 1

        reclaimed = storage.claim_ai_job(
            "account-1", worker_id="worker-2", lease_ms=1_000, now_ms=12_200
        )
        assert reclaimed["attempts"] == 2
        assert storage.finish_ai_job(
            "account-1", reclaimed["job_id"], worker_id="worker-1"
        ) is False
        assert storage.finish_ai_job(
            "account-1", reclaimed["job_id"], worker_id="worker-2", result={"ok": True}
        ) is True
        assert storage.finish_ai_job("account-1", reclaimed["job_id"]) is False
        completed = storage.enqueue_ai_job(
            "account-1",
            {"job_type": "memory_extract", "dedupe_key": "message-1"},
        )
        assert completed["state"] == "completed"
        assert completed["enqueued"] is False
        assert completed["result"] == {"ok": True}
        assert len(storage.list_ai_jobs("account-1")) == 1

        retry_job = storage.enqueue_ai_job(
            "account-1",
            {
                "job_type": "search_index",
                "dedupe_key": "message-2",
                "max_attempts": 2,
            },
        )
        storage.claim_ai_job("account-1", worker_id="worker-1", now_ms=20_000)
        assert storage.fail_ai_job(
            "account-1", retry_job["job_id"], "retry", worker_id="worker-1", now_ms=20_000
        ) is True
        assert storage.get_ai_job("account-1", retry_job["job_id"])["state"] == "pending"
        storage.claim_ai_job("account-1", worker_id="worker-2", now_ms=21_000)
        assert storage.fail_ai_job(
            "account-1", retry_job["job_id"], "failed", worker_id="worker-2", now_ms=21_000
        ) is True
        assert storage.get_ai_job("account-1", retry_job["job_id"])["state"] == "failed"
        assert storage.retry_ai_job("account-2", retry_job["job_id"]) is False
        assert storage.retry_ai_job("account-1", retry_job["job_id"]) is True
        assert storage.get_ai_job("account-1", retry_job["job_id"])["attempts"] == 0
    finally:
        storage.close()


def test_member_profiles_are_encrypted_revisioned_and_account_isolated(tmp_path):
    storage = _make_storage(tmp_path)
    try:
        storage.ensure_account("account-1")
        storage.ensure_account("account-2")
        profile = {
            "display_name": "Thành viên A",
            "summary": "Thích ví dụ cụ thể.",
            "summary_source": "auto",
            "confidence": 0.72,
            "is_pinned": True,
            "traits": [{
                "key": "vi-du",
                "label": "Thích ví dụ cụ thể",
                "content": "Mình thích ví dụ cụ thể.",
                "confidence": 0.66,
                "status": "pending",
                "sources": [{"message_id": "message-1", "thread_id": "thread-1"}],
            }],
        }
        saved = storage.upsert_ai_member_profile("account-1", "member-1", profile)
        assert saved["revision"] == 1
        assert saved["summary_source"] == "auto"
        assert saved["traits"][0]["status"] == "pending"
        row = storage.connection.execute(
            "SELECT profile_ciphertext FROM ai_member_profiles WHERE account_id = ? AND user_id = ?",
            ("account-1", "member-1"),
        ).fetchone()
        raw = bytes(row["profile_ciphertext"])
        assert "Thích ví dụ cụ thể".encode() not in raw
        assert "Mình thích ví dụ cụ thể".encode() not in raw
        assert storage.get_ai_member_profile("account-2", "member-1") is None

        with pytest.raises(ValueError, match="phiên bản khác"):
            storage.upsert_ai_member_profile(
                "account-1",
                "member-1",
                {**profile, "summary": "Bản cũ"},
                expected_revision=0,
            )
        updated = storage.upsert_ai_member_profile(
            "account-1",
            "member-1",
            {**profile, "summary": "Hồ sơ do người dùng sửa.", "summary_source": "user"},
            expected_revision=saved["revision"],
        )
        assert updated["revision"] == 2
        assert updated["summary_source"] == "user"
        assert storage.list_ai_member_profiles("account-1")[0]["is_pinned"] == 1
        emptied = storage.upsert_ai_member_profile(
            "account-1",
            "member-1",
            {
                "display_name": "Thành viên A",
                "summary": "",
                "summary_source": "auto",
                "suppressed_source_message_ids": ["message-1"],
                "traits": [],
                "confidence": 0.5,
            },
            expected_revision=updated["revision"],
        )
        assert emptied["status"] == "active"
        assert emptied["summary"] == ""
        assert emptied["suppressed_source_message_ids"] == ["message-1"]

        assert storage.delete_ai_member_profile("account-1", "member-1") is True
        assert storage.get_ai_member_profile("account-1", "member-1") is None
        deleted = storage.get_ai_member_profile("account-1", "member-1", include_deleted=True)
        assert deleted["status"] == "deleted"
        assert deleted["summary"] == ""
        assert deleted["traits"] == []
        assert deleted["suppressed_source_message_ids"] == ["message-1"]
        assert storage.upsert_ai_member_profile("account-1", "member-1", profile)["status"] == "deleted"
    finally:
        storage.close()


def test_context_summary_is_encrypted_and_tracks_coverage_watermark(tmp_path):
    storage = _make_storage(tmp_path)
    try:
        _seed_message(storage, "account-1", "thread-1", "message-1")
        saved = storage.upsert_ai_context_summary(
            "account-1",
            "thread-1",
            "Deadline tài liệu là 18:00.",
            source_message_ids=["message-1"],
            coverage_message_id="message-1",
            coverage_event_at_ms=1_700_000_000_001,
            coverage_received_at_ms=1_700_000_000_002,
        )
        assert saved["revision"] == 1
        assert saved["source_count"] == 1
        assert saved["coverage_message_id"] == "message-1"
        assert saved["coverage_event_at_ms"] == 1_700_000_000_001
        assert saved["coverage_received_at_ms"] == 1_700_000_000_002
        row = storage.connection.execute(
            "SELECT summary_ciphertext FROM ai_context_summaries WHERE account_id = ? AND thread_id = ?",
            ("account-1", "thread-1"),
        ).fetchone()
        assert "Deadline tài liệu".encode() not in bytes(row["summary_ciphertext"])

        updated = storage.upsert_ai_context_summary(
            "account-1",
            "thread-1",
            "Đã chốt gửi tài liệu trước 18:00.",
            source_message_ids=["message-1", "message-2"],
            coverage_message_id="message-2",
            coverage_event_at_ms=1_700_000_000_003,
            coverage_received_at_ms=1_700_000_000_004,
        )
        assert updated["revision"] == 2
        assert updated["source_count"] == 2
        assert storage.delete_ai_context_summary("account-1", "thread-1") is True
        assert storage.get_ai_context_summary("account-1", "thread-1") is None
    finally:
        storage.close()


def test_fts_search_like_fallback_and_account_isolation(tmp_path):
    storage = _make_storage(tmp_path)
    try:
        _seed_message(
            storage,
            "account-1",
            "thread-1",
            "message-1",
            "Ký ức dự án Cairo 100% ghi_chú",
        )
        _seed_message(storage, "account-2", "thread-1", "message-1", "Nội dung khác")
        rebuilt = storage.rebuild_search_documents("account-1")
        assert rebuilt == {"messages": 1, "media": 0, "documents": 1}
        storage.rebuild_search_documents("account-2")

        if storage.search_fts_available:
            results = storage.search_documents("account-1", "ky uc du an")
            assert [row["message_id"] for row in results] == ["message-1"]
        results = storage.search_documents("account-1", "Ký ức")
        assert [row["message_id"] for row in results] == ["message-1"]
        assert [row["account_id"] for row in storage.search_documents("account-2", "Ký ức")] == []
        assert len(storage.search_documents("account-1", "%")) == 1
        assert len(storage.search_documents("account-1", "_")) == 1
        assert storage.search_documents("account-1", '" OR 1=1 --') == []

        storage.search_fts_available = False
        assert [row["message_id"] for row in storage.search_documents("account-1", "Ký ức")] == [
            "message-1"
        ]
        assert len(storage.search_documents("account-1", "%")) == 1
        assert len(storage.search_documents("account-1", "_")) == 1
        assert storage.search_documents("account-1", "không tồn tại") == []

        document = storage.get_search_document("account-1", results[0]["document_id"])
        assert storage.delete_search_document("account-2", document["document_id"]) is False
        assert storage.delete_search_document("account-1", document["document_id"]) is True
        assert storage.search_documents("account-1", "Ký ức") == []
        assert storage.rebuild_search_documents("account-1")["documents"] == 1
        assert storage.clear_search_documents("account-2") == 1
        assert storage.clear_search_documents("account-1", "thread-1") == 1
    finally:
        storage.close()


def test_media_understanding_pages_pending_and_search_rebuild(tmp_path):
    storage = _make_storage(tmp_path)
    try:
        media_id = _seed_message(
            storage,
            "account-1",
            "thread-1",
            "message-1",
            "Tin kèm tài liệu",
            with_media=True,
        )[0]
        other_media_id = _seed_message(
            storage,
            "account-2",
            "thread-1",
            "message-1",
            "Tin khác",
            with_media=True,
        )[0]
        item = {
            "sha256": "a" * 64,
            "extractor_version": "pdf-v1",
            "status": "completed",
            "caption": "Biên bản cuộc họp",
            "language": "vi",
            "pages": [
                {"page_number": 1, "text": "Trang đầu nói về Cairo", "language": "vi"},
                {"page_number": 2, "text": "Trang hai nói về ngân sách", "language": "vi"},
            ],
        }
        understanding = storage.upsert_media_understanding("account-1", media_id, item)
        assert understanding["thread_id"] == "thread-1"
        assert understanding["changed"] is True
        assert understanding["page_count"] == 2
        assert understanding["pages"][1]["citation"] == f"{media_id}:2"
        duplicate = storage.upsert_media_understanding("account-1", media_id, item)
        assert duplicate["changed"] is False
        assert storage.get_media_understanding("account-2", media_id) is None
        assert storage.get_media_understanding("account-1", other_media_id) is None
        assert storage.list_pending_media_understanding("account-1") == []

        storage.upsert_media_understanding(
            "account-1",
            media_id,
            {
                "sha256": "a" * 64,
                "extractor_version": "pdf-v1",
                "status": "failed",
                "last_error": "ocr_unavailable",
                "next_retry_at_ms": 0,
            },
        )
        pending = storage.list_pending_media_understanding("account-1")
        assert [row["media_id"] for row in pending] == [media_id]

        # Rebuild from a completed result and ensure signed download URLs never
        # enter the searchable projection.
        storage.upsert_media_understanding("account-1", media_id, item)
        storage.rebuild_search_documents("account-1")
        media_results = storage.search_documents("account-1", "Cairo", source_type="media")
        assert [row["media_id"] for row in media_results] == [media_id]
        assert "https://files.example/" not in media_results[0]["text"]
        assert storage.search_documents("account-2", "Cairo", source_type="media") == []

        assert storage.delete_media_understanding("account-2", media_id) is False
        assert storage.delete_media_understanding("account-1", media_id) is True
        assert storage.connection.execute(
            "SELECT COUNT(*) FROM media_understanding_pages WHERE account_id = 'account-1' AND media_id = ?",
            (media_id,),
        ).fetchone()[0] == 0
    finally:
        storage.close()


def test_v13_to_v14_migration_and_weakness_photos_crud(tmp_path):
    database = tmp_path / "v13.sqlite3"
    key = new_key()
    storage = Storage(database, key)
    storage.ensure_account("account-1")
    media_id = _seed_message(
        storage,
        "account-1",
        "thread-1",
        "msg-dim-1",
        "Ảnh dìm Vũ Duy Khang",
        with_media=True,
    )[0]
    storage.upsert_ai_member_profile("account-1", "u-khang", {"display_name": "Vũ Duy Khang"})
    storage.close()

    conn = sqlite3.connect(database)
    try:
        conn.execute("DROP TABLE ai_weakness_photos")
        conn.execute("PRAGMA user_version=13")
        conn.commit()
    finally:
        conn.close()

    migrated = Storage(database, key)
    try:
        assert migrated.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        saved = migrated.save_weakness_photo(
            "account-1",
            {
                "thread_id": "thread-1",
                "media_id": media_id,
                "target_user_id": "u-khang",
                "target_name": "Vũ Duy Khang",
                "uploader_user_id": "member-1",
                "uploader_name": "Thành viên 1",
                "source_message_id": "msg-dim-1",
                "description": "Ngủ gật trên bàn",
                "weakness_note": "Ngủ gật trong giờ",
            },
        )
        assert saved["target_user_id"] == "u-khang"
        assert saved["used_count"] == 0
        # Duplicate active (media_id, target_user_id) updates instead of inserting a second row
        updated = migrated.save_weakness_photo(
            "account-1",
            {
                "thread_id": "thread-1",
                "media_id": media_id,
                "target_user_id": "u-khang",
                "target_name": "Vũ Duy Khang",
                "weakness_note": "Ngủ gật cực mạnh",
            },
        )
        assert updated["photo_id"] == saved["photo_id"]
        assert updated["weakness_note"] == "Ngủ gật cực mạnh"
        listed = migrated.list_weakness_photos("account-1", target_user_id="u-khang")
        assert len(listed) == 1
        assert listed[0]["media_id"] == media_id

        migrated.mark_weakness_photo_used("account-1", saved["photo_id"])
        fetched = migrated.get_weakness_photo("account-1", saved["photo_id"])
        assert fetched["used_count"] == 1
        assert fetched["last_used_at_ms"] is not None

        # Deleting member profile also soft-deletes their weakness photos
        assert migrated.delete_ai_member_profile("account-1", "u-khang") is True
        assert migrated.list_weakness_photos("account-1", target_user_id="u-khang") == []
    finally:
        migrated.close()


def test_v15_to_v16_migration_adds_missing_event_at_and_metadata_columns(tmp_path):
    database = tmp_path / "v15-old.sqlite3"
    key = new_key()
    storage = Storage(database, key)
    storage.ensure_account("acct-1")
    storage.close()

    # Dựng lại đúng hình dạng DB v15 cũ: thiếu event_at_ms và metadata truy hồi.
    conn = sqlite3.connect(database)
    try:
        conn.execute("DROP INDEX IF EXISTS idx_episodic_memories_score")
        conn.execute("DROP INDEX IF EXISTS idx_episodic_memories_decay")
        for column in (
            "event_at_ms",
            "is_pinned",
            "recall_count",
            "last_recalled_at_ms",
            "is_compressed",
            "emotion",
            "emotion_intensity",
            "importance_score",
            "decay_half_life_days",
        ):
            conn.execute(f"ALTER TABLE episodic_memories DROP COLUMN {column}")
        conn.execute("DROP TABLE episodic_memory_vectors")
        conn.execute(
            "INSERT INTO episodic_memories (account_id, room_id, keywords, summary, importance, created_at) "
            "VALUES ('acct-1', 'room-1', 'trà sữa', 'Ký ức cũ', 3, '2025-01-02 03:04:05')"
        )
        conn.execute("PRAGMA user_version=15")
        conn.commit()
    finally:
        conn.close()

    migrated = Storage(database, key)
    try:
        assert migrated.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        columns = {
            str(row[1])
            for row in migrated.connection.execute("PRAGMA table_info(episodic_memories)").fetchall()
        }
        assert {
            "event_at_ms",
            "is_pinned",
            "recall_count",
            "last_recalled_at_ms",
            "is_compressed",
            "emotion",
            "emotion_intensity",
            "importance_score",
            "decay_half_life_days",
        } <= columns
        backfilled = migrated.connection.execute(
            "SELECT event_at_ms FROM episodic_memories WHERE summary = 'Ký ức cũ'"
        ).fetchone()
        assert backfilled[0] == 1735787045000
        memories = migrated.list_episodic_memories("acct-1", limit=5)
        assert memories and memories[0]["event_at_ms"] == 1735787045000
        assert memories[0]["importance_score"] == pytest.approx(0.6)
        assert memories[0]["decay_half_life_days"] == 45.0
    finally:
        migrated.close()


def test_episodic_importance_emotion_and_forgetting(tmp_path):
    storage = _make_storage(tmp_path, "episodic.sqlite3")
    try:
        now = 1_750_000_000_000
        day = 86_400_000
        storage.ensure_account("acct-1")
        trivial = storage.add_episodic_memory(
            "acct-1",
            room_id="room-1",
            keywords="spam",
            summary="Một câu chuyện vụn vặt không ai còn nhớ.",
            importance=1,
            event_at_ms=now - 400 * day,
        )
        mild = storage.add_episodic_memory(
            "acct-1",
            room_id="room-1",
            keywords="đi ăn",
            summary="Cả nhóm đi ăn trưa ở quán quen.",
            importance=3,
            event_at_ms=now - 35 * day,
        )
        big = storage.add_episodic_memory(
            "acct-1",
            room_id="room-1",
            keywords="cãi nhau, deadline",
            summary="Cãi nhau lớn vì deadline rồi làm lành.",
            importance=5,
            emotion="tức giận",
            emotion_intensity=0.9,
            event_at_ms=now - 200 * day,
        )
        assert big is not None and mild is not None and trivial is not None
        assert big["emotion"] == "tức giận"
        assert big["emotion_intensity"] == pytest.approx(0.9)
        assert big["importance_score"] > mild["importance_score"] > trivial["importance_score"]
        assert big["decay_half_life_days"] > trivial["decay_half_life_days"]

        assert decayed_memory_score(big, now_ms=now) > decayed_memory_score(trivial, now_ms=now)

        report = storage.apply_episodic_forgetting("acct-1", now_ms=now)
        assert report["deleted"] >= 1
        assert report["compressed"] >= 1
        remaining = {
            item["summary"]: item
            for item in storage.list_episodic_memories("acct-1", limit=20)
        }
        assert trivial["summary"] not in remaining
        assert big["summary"] in remaining
        assert mild["summary"] in remaining
        assert remaining[mild["summary"]]["is_compressed"] is True
        assert remaining[big["summary"]]["is_compressed"] is True

        # Dọn lần hai không còn gì để xóa/nén.
        assert storage.apply_episodic_forgetting("acct-1", now_ms=now) == {
            "deleted": 0,
            "compressed": 0,
        }

        # Ghim hoặc được nhớ lại nhiều lần thì được bảo vệ khỏi suy giảm.
        pinned = storage.add_episodic_memory(
            "acct-1",
            room_id="room-1",
            keywords="ghim",
            summary="Ký ức ghim luôn được giữ lại.",
            importance=1,
            event_at_ms=now - 400 * day,
        )
        storage.connection.execute(
            "UPDATE episodic_memories SET is_pinned = 1 WHERE id = ?", (pinned["id"],)
        )
        storage.connection.commit()
        storage.apply_episodic_forgetting("acct-1", now_ms=now)
        assert any(
            item["id"] == pinned["id"]
            for item in storage.list_episodic_memories("acct-1", limit=20)
        )
    finally:
        storage.close()
