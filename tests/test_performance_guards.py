from __future__ import annotations

from notistalker.security import new_key
from notistalker.storage import Storage


def _event(index: int, *, media: bool = False):
    normalized = {
        "messageId": f"message-{index}",
        "threadId": "thread-1",
        "threadKind": "user",
        "senderId": f"sender-{index % 2}",
        "senderName": "Người gửi",
        "serverTsMs": 1_700_000_000_000 + index,
        "kind": "image" if media else "text",
        "text": f"Tin nhắn {index}",
        "media": [
            {
                "kind": "image",
                "scope": "message",
                "ordinal": 0,
                "candidates": [f"https://photo.zadn.vn/{index}.jpg"],
                "originalName": f"{index}.jpg",
            }
        ] if media else [],
    }
    return {
        "eventId": f"event-{index}",
        "connectionId": "connection-1",
        "seq": index,
        "eventType": "message",
        "accountId": "account-1",
        "normalized": normalized,
        "raw": {"index": index},
    }


def test_message_and_sender_queries_use_covering_indexes(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_event(1))
    try:
        plan = storage.connection.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM messages WHERE account_id = ? AND thread_id = ? ORDER BY COALESCE(server_ts_ms, received_at_ms) DESC, received_at_ms DESC, message_id DESC LIMIT ?",
            ("account-1", "thread-1", 60),
        ).fetchall()
        detail = " ".join(str(row[3]) for row in plan)
        assert "idx_messages_thread_sort" in detail
        assert "USE TEMP B-TREE" not in detail

        sender_plan = storage.connection.execute(
            "EXPLAIN QUERY PLAN SELECT 1 FROM messages WHERE account_id = ? AND sender_id = ? LIMIT 1",
            ("account-1", "sender-1"),
        ).fetchall()
        assert "idx_messages_sender" in " ".join(str(row[3]) for row in sender_plan)
    finally:
        storage.close()


def test_read_cache_invalidates_after_direct_sql_write(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_event(1))
    try:
        assert storage.unread_count("account-1") == 1
        before = storage.data_version()
        storage.connection.execute("UPDATE messages SET is_read = 1, read_at_ms = 1 WHERE account_id = 'account-1'")
        assert storage.data_version() != before
        assert storage.unread_count("account-1") == 0
    finally:
        storage.close()


def test_apply_events_batch_uses_one_transaction(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    statements: list[str] = []
    storage.connection.set_trace_callback(statements.append)
    try:
        results = storage.apply_events_batch([_event(1), _event(2), _event(3)])
        assert len(results) == 3
        assert sum(statement.upper().startswith("BEGIN") for statement in statements) == 1
        assert sum(statement.upper().startswith("COMMIT") for statement in statements) == 1
    finally:
        storage.close()


def test_verify_uses_metadata_without_decrypting_media(tmp_path, monkeypatch):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    media_ids = storage.apply_event(_event(1, media=True))["mediaIds"]
    storage.media_downloaded(media_ids[0], "a" * 64, "blobs/aa/" + "a" * 64, "image/jpeg", 10)
    storage.apply_event(_event(2, media=True))
    second_id = storage.list_media_for_message("account-1", "message-2")[0]["media_id"]
    storage.media_downloaded(second_id, "a" * 64, "blobs/aa/" + "a" * 64, "image/jpeg", 10)

    def fail_decode(_media):
        raise AssertionError("verify must not decrypt media payloads")

    monkeypatch.setattr(storage, "_decode_media", fail_decode)
    try:
        rows = storage.downloaded_media_for_verify()
        assert len(rows) == 2
        assert storage.total_downloaded_media_bytes() == 10
    finally:
        storage.close()
