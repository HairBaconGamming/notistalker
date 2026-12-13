from __future__ import annotations

import hashlib
import shutil
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from notistalker.paths import AppPaths
from notistalker.security import new_key
from notistalker.storage import SCHEMA_VERSION, Storage


def _event(event_id: str, message_id: str = "msg-1", *, event_type: str = "message", is_self: bool = False):
    normalized = {
        "messageId": message_id,
        "threadId": "thread-1",
        "threadKind": "user",
        "senderId": "sender-1",
        "senderName": "Người gửi",
        "isSelf": is_self,
        "serverTsMs": 1_700_000_000_000,
        "kind": "image",
        "text": "Xin chào",
        "media": [
            {
                "kind": "image",
                "scope": "message",
                "ordinal": 0,
                "candidates": ["https://photo.zadn.vn/test.jpg"],
                "originalName": "test.jpg",
                "declaredMime": "image/jpeg",
                "declaredSize": 12,
            }
        ],
    }
    if event_type == "undo":
        normalized = {"messageId": message_id, "occurredAtMs": 1_700_000_001_000}
    return {
        "eventId": event_id,
        "connectionId": "connection-1",
        "seq": int(event_id.rsplit("-", 1)[-1]),
        "eventType": event_type,
        "accountId": "account-1",
        "parserVersion": 1,
        "normalized": normalized,
        "raw": {"secret": "không được lưu plaintext", "msgId": message_id},
    }


def _counters(storage: Storage, thread_id: str = "thread-1") -> tuple[int, int, int]:
    row = storage.connection.execute(
        """
        SELECT message_count, recalled_count, unread_count FROM conversations
        WHERE account_id = 'account-1' AND thread_id = ?
        """,
        (thread_id,),
    ).fetchone()
    return (int(row[0]), int(row[1]), int(row[2]))


def _custom_sticker_item(label: str, *, created_at_ms: int = 100) -> dict:
    digest = hashlib.sha256(label.encode()).hexdigest()
    return {
        "sticker_id": f"sticker-{label}",
        "sha256": digest,
        "relative_path": f"stickers/blobs/{digest[:2]}/{digest}",
        "mime": "image/png",
        "original_name": f"{label}.png",
        "width": 128,
        "height": 128,
        "size_bytes": 100 + len(label),
        "created_at_ms": created_at_ms,
    }


def _v5_database_copy(tmp_path, key: bytes, *, name: str = "v5.sqlite3") -> Path:
    source = tmp_path / f"{name}-source.sqlite3"
    storage = Storage(source, key)
    storage.ensure_account("account-1")
    storage.apply_event(_event("event-1"))
    storage.close()

    conn = sqlite3.connect(source)
    try:
        conn.execute("DROP TABLE custom_stickers")
        conn.execute("PRAGMA user_version=5")
        conn.commit()
    finally:
        conn.close()

    copied = tmp_path / name
    shutil.copy2(source, copied)
    return copied


def test_message_media_dedupe_and_recall(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        result = storage.apply_event(_event("event-1"))
        assert result["inserted"] is True
        assert len(result["mediaIds"]) == 1
        assert storage.apply_event(_event("event-1"))["duplicateEvent"] is True
        duplicate = storage.apply_event(_event("event-2"))
        assert duplicate["inserted"] is False
        messages = storage.list_messages("account-1", "thread-1")
        assert len(messages) == 1
        assert messages[0]["text"] == "Xin chào"
        assert messages[0]["is_self"] == 0
        assert messages[0]["direction"] == "incoming"
        assert messages[0]["delivery_status"] == "received"
        assert messages[0]["cli_msg_id"] == ""
        assert messages[0]["client_request_id"] == ""
        assert storage.get_message("account-1", "msg-1") == messages[0]
        assert storage.get_message("other-account", "msg-1") is None
        media = storage.list_media_for_message("account-1", "msg-1")
        assert media[0]["candidates"] == ["https://photo.zadn.vn/test.jpg"]
        row = storage.connection.execute("SELECT payload_ciphertext FROM inbound_events WHERE event_id = 'event-1'").fetchone()
        assert b"kh\xc3\xb4ng" not in row[0]
        storage.apply_event(_event("event-3", event_type="undo"))
        messages = storage.list_messages("account-1", "thread-1")
        assert messages[0]["is_recalled"] == 1
        assert messages[0]["text"] == "Xin chào"
        assert storage.integrity_check() == "ok"
    finally:
        storage.close()


def test_undo_uses_original_target_and_preserves_text_media_and_search_documents(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        event = _event("event-1", message_id="original-1")
        event["normalized"]["threadKind"] = "group"
        event["normalized"]["cliMsgId"] = "original-client-1"
        storage.apply_event(event)
        storage.upsert_search_document("account-1", {"source_type": "message", "source_id": "original-1"})
        media = storage.list_media_for_message("account-1", "original-1")[0]
        storage.upsert_search_document("account-1", {"source_type": "media", "source_id": media["media_id"]})

        result = storage.apply_event({
            "eventId": "event-2",
            "connectionId": "connection-1",
            "seq": 2,
            "eventType": "undo",
            "accountId": "account-1",
            "normalized": {
                "messageId": "undo-notification-1",
                "cliMsgId": "undo-notification-client-1",
                "threadId": "thread-1",
                "targets": [{"messageId": "original-1", "cliMsgId": "original-client-1"}],
                "occurredAtMs": 1_700_000_001_000,
            },
            "raw": {},
        })
        assert result["messageId"] == "original-1"
        message = storage.get_message("account-1", "original-1")
        assert message["is_recalled"] == 1
        assert message["text"] == "Xin chào"
        assert storage.list_media_for_message("account-1", "original-1")[0]["media_id"] == media["media_id"]
        results = storage.search_documents("account-1", "Xin", include_recalled=True)
        assert any(item["source_id"] == "original-1" and item["text"] == "Xin chào" for item in results)
        media_doc = storage.connection.execute(
            "SELECT is_recalled FROM search_documents WHERE account_id = ? AND source_type = 'media' AND source_id = ?",
            ("account-1", media["media_id"]),
        ).fetchone()
        assert media_doc[0] == 1
    finally:
        storage.close()


def test_backfill_messages_are_read_deduped_and_correlated(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        event = _event("backfill-1")
        event["origin"] = "backfill"
        event["backfillRequestId"] = "request-1"
        event["normalized"]["media"] = []
        result = storage.apply_event(event)
        assert result["origin"] == "backfill"
        assert result["backfillRequestId"] == "request-1"
        message = storage.get_message("account-1", "msg-1")
        assert message["origin"] == "backfill"
        assert message["is_read"] == 1
        assert storage.unread_count("account-1") == 0

        duplicate = storage.apply_event(event)
        assert duplicate["duplicateEvent"] is True
        assert duplicate["backfillRequestId"] == "request-1"

        storage.apply_event(_event("backfill-2", event_type="undo"))
        recalled = storage.get_message("account-1", "msg-1")
        assert recalled["is_recalled"] == 1
        assert recalled["is_read"] == 1
    finally:
        storage.close()


def test_v9_to_v10_migration_and_group_members(tmp_path):
    database = tmp_path / "archive.sqlite3"
    key = new_key()
    storage = Storage(database, key)
    storage.ensure_account("account-1")
    storage.apply_event(_event("event-1"))
    storage.close()

    conn = sqlite3.connect(database)
    try:
        conn.execute("DROP TABLE group_members")
        conn.execute("DROP TABLE group_pending_members")
        conn.execute("ALTER TABLE thread_directory DROP COLUMN purpose")
        conn.execute("ALTER TABLE thread_directory DROP COLUMN roles_json")
        conn.execute("PRAGMA user_version=9")
        conn.commit()
    finally:
        conn.close()

    storage = Storage(database, key)
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        storage.replace_group_members("account-1", "thread-1", [
            { "id": "u1", "displayName": "Alice", "zaloName": "alice", "avatar": "https://avatar.example/u1.png", "alias": "Ali", "isAdmin": True },
            { "id": "u2", "displayName": "Bob", "avatar": "https://avatar.example/u2.png" },
        ], [{ "id": "u3", "displayName": "Carol", "avatar": "https://avatar.example/u3.png" }], { "purpose": "Học tập", "roles": ["admin"], "memberCount": 2 })
        members = storage.list_group_members("account-1", "thread-1")
        assert members[0]["alias"] == "Ali"
        assert members[0]["is_admin"] == 1
        assert storage.list_pending_group_members("account-1", "thread-1")[0]["display_name"] == "Carol"
        assert storage.get_group_member_extra("account-1", "thread-1")["purpose"] == "Học tập"
        assert storage.list_known_profiles("account-1", "ali")[0]["name"] == "Ali"
    finally:
        storage.close()


def test_group_member_cache_rejects_placeholder_ids(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_event("event-members-1"))
    try:
        storage.replace_group_members(
            "account-1",
            "thread-1",
            [
                {"id": "none", "displayName": "none"},
                {"id": "false", "displayName": "false"},
                {"id": "-1", "displayName": "-1"},
                {"id": "1.5", "displayName": "1.5"},
                {"id": "NaN", "displayName": "NaN"},
                {"id": "u1", "displayName": "none", "zaloName": "alice"},
            ],
            [{"id": "null", "displayName": "none"}, {"id": "Infinity", "displayName": "Infinity"}],
            {"memberCount": 1},
        )
        assert [member["user_id"] for member in storage.list_group_members("account-1", "thread-1")] == ["u1"]
        assert storage.list_pending_group_members("account-1", "thread-1") == []

        storage.connection.execute(
            """
            INSERT INTO group_members(account_id, thread_id, user_id, display_name, updated_at_ms)
            VALUES (?, ?, ?, ?, ?)
            """,
            ("account-1", "thread-1", "none", "none", 1),
        )
        assert [member["user_id"] for member in storage.list_group_members("account-1", "thread-1")] == ["u1"]
    finally:
        storage.close()


def test_group_member_cache_preserves_pending_when_unavailable(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_event("event-members-pending-1"))
    try:
        storage.replace_group_members(
            "account-1",
            "thread-1",
            [{"id": "u1", "displayName": "Alice"}],
            [{"id": "u2", "displayName": "Bob"}],
            {"memberCount": 1},
        )
        storage.replace_group_members(
            "account-1",
            "thread-1",
            [{"id": "u1", "displayName": "Alice"}],
            [],
            {"memberCount": 1, "pendingAvailable": False},
            pending_available=False,
        )
        assert [member["user_id"] for member in storage.list_pending_group_members("account-1", "thread-1")] == ["u2"]
    finally:
        storage.close()


def test_v8_to_v9_migration_and_conversation_state_snapshot(tmp_path):
    database = tmp_path / "archive.sqlite3"
    key = new_key()
    storage = Storage(database, key)
    storage.ensure_account("account-1")
    storage.apply_event(_event("event-1"))
    storage.close()

    conn = sqlite3.connect(database)
    try:
        conn.execute("DROP TABLE conversation_states")
        conn.execute("PRAGMA user_version=8")
        conn.commit()
    finally:
        conn.close()

    storage = Storage(database, key)
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        storage.apply_conversation_state("account-1", {
            "pinned": ["thread-1"],
            "muted": [{ "id": "thread-1", "duration": 0, "muteMode": 1 }],
            "hidden": [{ "thread_id": "thread-1", "is_group": 0 }],
            "archived": [{ "id": "thread-1", "type": 0 }],
            "unreadMark": { "data": { "convsUser": [{ "id": 1 }], "convsGroup": [] } },
            "labels": [{ "id": 1, "text": "Công việc", "color": "#0068FF", "conversations": ["thread-1"] }],
            "errors": [],
        })
        state = next(item for item in storage.list_conversation_states("account-1") if item["thread_id"] == "thread-1")
        assert state["is_pinned"] == 1
        assert state["is_muted"] == 1
        assert state["is_hidden"] == 1
        assert state["is_archived"] == 1
        assert state["labels"][0]["text"] == "Công việc"
        conversation = storage.list_conversations("account-1")[0]
        assert conversation["is_pinned"] == 1
        assert conversation["is_muted"] == 1

        storage.apply_conversation_state("account-1", {
            "pinned": [],
            "errors": [{ "method": "getPinConversations", "message": "failed" }],
        })
        assert next(item for item in storage.list_conversation_states("account-1") if item["thread_id"] == "thread-1")["is_pinned"] == 1
    finally:
        storage.close()


def test_v7_to_v8_migration_and_board_crud(tmp_path):
    database = tmp_path / "archive.sqlite3"
    key = new_key()
    storage = Storage(database, key)
    storage.ensure_account("account-1")
    storage.apply_event(_event("event-1"))
    storage.close()

    conn = sqlite3.connect(database)
    try:
        conn.execute("DROP TABLE group_board_items")
        conn.execute("PRAGMA user_version=7")
        conn.commit()
    finally:
        conn.close()

    storage = Storage(database, key)
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        storage.sync_board_items("account-1", "thread-1", [
            {"id": "poll-1", "kind": "poll", "payload": {"question": "Chọn ngày?", "options": []}, "updatedAt": 10},
            {"id": "note-1", "kind": "note", "payload": {"params": {"title": "Ghi chú"}}, "updatedAt": 11},
        ])
        assert [item["kind"] for item in storage.list_board_items("account-1", "thread-1", "poll")] == ["poll"]
        note = next(item for item in storage.list_board_items("account-1", "thread-1") if item["kind"] == "note")
        assert note["payload"]["params"]["title"] == "Ghi chú"
        assert storage.delete_board_item("account-1", "thread-1", "poll-1") is True
        assert storage.list_board_items("account-1", "thread-1", "poll") == []
    finally:
        storage.close()


def test_recall_before_message_and_self_persistence(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        storage.apply_event(_event("event-1", event_type="undo"))
        storage.apply_event(_event("event-2"))
        assert storage.list_messages("account-1", "thread-1")[0]["is_recalled"] == 1
        result = storage.apply_event(_event("event-3", message_id="self-1", is_self=True))
        assert result["inserted"] is True
        assert storage.connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
        self_message = storage.get_message("account-1", "self-1")
        assert self_message["is_self"] == 1
        assert self_message["direction"] == "outgoing"
        assert self_message["is_read"] == 1
        assert _counters(storage) == (2, 1, 1)
        assert storage.unread_count("account-1") == 1
    finally:
        storage.close()


def test_recall_before_message_matches_client_id_alias_and_zero_server_id(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        storage.apply_event({
            "eventId": "event-1",
            "connectionId": "connection-1",
            "seq": 1,
            "eventType": "undo",
            "accountId": "account-1",
            "normalized": {
                "threadId": "thread-1",
                "targets": [{"messageId": "missing-server-1", "cliMsgId": "late-client-1"}],
                "occurredAtMs": 1_700_000_001_000,
            },
            "raw": {},
        })
        incoming = _event("event-2", message_id="actual-server-1")
        incoming["normalized"]["cliMsgId"] = "late-client-1"
        storage.apply_event(incoming)
        assert storage.get_message("account-1", "actual-server-1")["is_recalled"] == 1

        zero = storage.apply_event({
            "eventId": "event-3",
            "connectionId": "connection-1",
            "seq": 3,
            "eventType": "undo",
            "accountId": "account-1",
            "normalized": {
                "threadId": "thread-1",
                "targets": [{"messageId": "0", "cliMsgId": "late-client-2"}],
                "occurredAtMs": 1_700_000_002_000,
            },
            "raw": {},
        })
        assert zero["messageId"] == "late-client-2"
        incoming = _event("event-4", message_id="actual-server-2")
        incoming["normalized"]["cliMsgId"] = "late-client-2"
        storage.apply_event(incoming)
        assert storage.get_message("account-1", "actual-server-2")["is_recalled"] == 1

        other_thread = _event("event-5", message_id="other-thread-server")
        other_thread["normalized"].update({"threadId": "thread-2", "cliMsgId": "late-client-2"})
        storage.apply_event(other_thread)
        assert storage.get_message("account-1", "other-thread-server")["is_recalled"] == 0
    finally:
        storage.close()


def test_duplicate_message_applies_pending_recall_alias(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        incoming = _event("event-1", message_id="duplicate-server")
        incoming["normalized"]["cliMsgId"] = ""
        storage.apply_event(incoming)
        storage.apply_event({
            "eventId": "event-2",
            "connectionId": "connection-1",
            "seq": 2,
            "eventType": "undo",
            "accountId": "account-1",
            "normalized": {
                "threadId": "thread-1",
                "targets": [{"messageId": "0", "cliMsgId": "duplicate-client"}],
                "occurredAtMs": 1_700_000_001_000,
            },
            "raw": {},
        })
        duplicate = _event("event-3", message_id="duplicate-server")
        duplicate["normalized"]["cliMsgId"] = "duplicate-client"
        result = storage.apply_event(duplicate)
        assert result["inserted"] is False
        assert storage.get_message("account-1", "duplicate-server")["is_recalled"] == 1
    finally:
        storage.close()


def test_multi_target_undo_preserves_each_pending_client_alias(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        storage.apply_event({
            "eventId": "event-1",
            "connectionId": "connection-1",
            "seq": 1,
            "eventType": "undo",
            "accountId": "account-1",
            "normalized": {
                "threadId": "thread-1",
                "targets": [
                    {"messageId": "missing-1", "cliMsgId": "client-1"},
                    {"messageId": "missing-2", "cliMsgId": "client-2"},
                ],
                "occurredAtMs": 1_700_000_001_000,
            },
            "raw": {},
        })
        for seq, message_id, cli_msg_id in ((2, "actual-1", "client-1"), (3, "actual-2", "client-2")):
            incoming = _event(f"event-{seq}", message_id=message_id)
            incoming["normalized"]["cliMsgId"] = cli_msg_id
            storage.apply_event(incoming)
        assert storage.get_message("account-1", "actual-1")["is_recalled"] == 1
        assert storage.get_message("account-1", "actual-2")["is_recalled"] == 1
    finally:
        storage.close()


def test_self_text_delivery_and_get_message_enrichment(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        event = _event("event-1", message_id="self-1", is_self=True)
        event["origin"] = "outbound"
        event["normalized"].update(
            {
                "threadKind": "group",
                "senderId": "self-uid",
                "senderName": "Tôi",
                "senderAvatar": "https://ava-grp-talk.zadn.vn/self.jpg",
                "threadAdminIds": ["self-uid"],
                "kind": "text",
                "text": "Tin tự gửi",
                "media": [],
                "cliMsgId": "cli-self-1",
                "deliveryStatus": "sending",
                "clientRequestId": "request-1",
                "mentions": [{"uid": "friend", "pos": 0, "len": 3}],
                "quote": {"text": "Tin trích dẫn"},
            }
        )
        assert storage.apply_event(event)["inserted"] is True
        storage.avatar_downloaded(
            "https://ava-grp-talk.zadn.vn/self.jpg",
            "d" * 64,
            "avatars/" + "d" * 64 + ".img",
        )
        storage.apply_event(
            {
                "eventId": "event-2",
                "connectionId": "connection-1",
                "seq": 2,
                "eventType": "reaction",
                "accountId": "account-1",
                "normalized": {
                    "messageId": "self-1",
                    "senderId": "self-uid",
                    "isSelf": True,
                    "icon": "👍",
                    "occurredAtMs": 1_700_000_001_000,
                },
                "raw": {},
            }
        )

        message = storage.get_message("account-1", "self-1")
        assert message == storage.list_messages("account-1", "thread-1")[0]
        assert message["is_self"] == 1
        assert message["direction"] == "outgoing"
        assert message["origin"] == "outbound"
        assert message["delivery_status"] == "sending"
        assert message["cli_msg_id"] == "cli-self-1"
        assert message["client_request_id"] == "request-1"
        assert message["is_read"] == 1
        assert message["quote"] == {"text": "Tin trích dẫn"}
        assert message["mentions"] == [{"uid": "friend", "pos": 0, "len": 3}]
        assert message["reactions"] == [{"icon": "👍", "count": 1}]
        assert message["sender_is_admin"] is True
        assert message["sender_avatar_sha256"] == "d" * 64
        assert _counters(storage) == (1, 0, 0)
        assert storage.unread_count("account-1") == 0

        storage.list_conversations("account-1")
        thread_before = storage.thread_version("thread-1")
        data_before = storage.data_version()
        assert storage.update_message_delivery("account-1", "self-1", "sent") == 1
        assert storage.get_message("account-1", "self-1")["delivery_status"] == "sent"
        assert storage.thread_version("thread-1") != thread_before
        assert storage.data_version() != data_before
        assert storage.update_message_delivery("account-1", "self-1", "sent") == 0
    finally:
        storage.close()


def test_self_undo_resolves_cli_msg_id_and_preserves_read_state(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        event = _event("event-1", message_id="self-1", is_self=True)
        event["origin"] = "outbound"
        event["normalized"].update({"kind": "text", "media": [], "cliMsgId": "cli-self-1"})
        storage.apply_event(event)
        result = storage.apply_event(
            {
                "eventId": "event-2",
                "connectionId": "connection-1",
                "seq": 2,
                "eventType": "undo",
                "accountId": "account-1",
                "normalized": {
                    "cliMsgId": "cli-self-1",
                    "isSelf": True,
                    "occurredAtMs": 1_700_000_001_000,
                },
                "raw": {},
            }
        )
        assert result["messageId"] == "self-1"
        message = storage.get_message("account-1", "self-1")
        assert message["is_recalled"] == 1
        assert message["is_read"] == 1
        assert _counters(storage) == (1, 1, 0)
        assert storage.unread_count("account-1") == 0

        incoming = _event("event-3", message_id="msg-2")
        incoming["normalized"].update({"media": [], "cliMsgId": "cli-msg-2"})
        storage.apply_event(incoming)
        fallback = storage.apply_event(
            {
                "eventId": "event-4",
                "connectionId": "connection-1",
                "seq": 4,
                "eventType": "undo",
                "accountId": "account-1",
                "normalized": {
                    "messageId": "fallback-message-id",
                    "cliMsgId": "cli-msg-2",
                    "occurredAtMs": 1_700_000_002_000,
                },
                "raw": {},
            }
        )
        assert fallback["messageId"] == "fallback-message-id"
        assert storage.get_message("account-1", "msg-2")["is_recalled"] == 0
    finally:
        storage.close()


def test_outbound_local_media_is_already_downloaded(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        event = _event("event-1", message_id="self-1", is_self=True)
        event["origin"] = "outbound"
        event["normalized"].update(
            {
                "kind": "image",
                "media": [
                    {
                        "kind": "image",
                        "scope": "message",
                        "ordinal": 0,
                        "candidates": [],
                        "localRelativePath": "outbound/request-1/photo.png",
                        "originalName": "photo.png",
                        "declaredMime": "image/png",
                        "declaredSize": 123,
                        "sha256": "a" * 64,
                        "metadata": {"source": "outbound", "width": 640},
                    }
                ],
            }
        )
        media_ids = storage.apply_event(event)["mediaIds"]
        assert len(media_ids) == 1
        media = storage.get_media(media_ids[0])
        assert media["relative_path"] == "outbound/request-1/photo.png"
        assert media["state"] == "downloaded"
        assert media["candidates"] == []
        assert media["original_name"] == "photo.png"
        assert media["declared_mime"] == "image/png"
        assert media["declared_size"] == 123
        assert media["size_bytes"] == 123
        assert media["sha256"] == "a" * 64
        assert media["metadata"] == {"source": "outbound", "width": 640}
        assert storage.pending_media_ids() == []
        assert storage.get_public_media(media_ids[0], "account-1")["available"] is True
    finally:
        storage.close()


@pytest.mark.parametrize(
    "relative_path",
    [
        "../secret.png",
        "outbound/../secret.png",
        "/tmp/photo.png",
        "C:/tmp/photo.png",
        "C:\\tmp\\photo.png",
        "outbound\\..\\secret.png",
        "outbound//photo.png",
        "outbound/./photo.png",
    ],
)
def test_outbound_local_media_rejects_unsafe_paths(tmp_path, relative_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        event = _event("event-1", message_id="self-1", is_self=True)
        event["normalized"]["media"] = [
            {
                "kind": "image",
                "candidates": [],
                "localRelativePath": relative_path,
            }
        ]
        with pytest.raises(ValueError):
            storage.apply_event(event)
        assert storage.connection.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 0
        assert storage.connection.execute("SELECT COUNT(*) FROM inbound_events").fetchone()[0] == 0
    finally:
        storage.close()


def test_quote_search_filter_pagination_and_batch_media(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        storage.apply_event(_event("event-1"))
        quoted = _event("event-2", message_id="msg-2")
        quoted["normalized"]["serverTsMs"] = None
        quoted["normalized"]["text"] = "Nội dung có ký tự % và _"
        quoted["normalized"]["quote"] = {"text": "Tin được trích dẫn", "senderName": "Người trích dẫn"}
        quoted["normalized"]["media"] = []
        storage.apply_event(quoted)
        older = _event("event-3", message_id="msg-3")
        older["normalized"]["serverTsMs"] = 1_600_000_000_000
        older["normalized"]["text"] = "Bản ghi cũ hơn"
        older["normalized"]["media"] = []
        storage.apply_event(older)
        storage.apply_event(_event("event-4", message_id="msg-1", event_type="undo"))

        conversations = storage.list_conversations("account-1")
        assert conversations[0]["message_count"] == 3
        assert conversations[0]["recalled_count"] == 1
        assert conversations[0]["last_ts_ms"] is not None
        assert storage.archive_summary("account-1") == {"conversations": 1, "messages": 3, "recalled": 1}

        recalled = storage.list_messages("account-1", "thread-1", recalled_only=True)
        assert [message["message_id"] for message in recalled] == ["msg-1"]
        literal = storage.list_messages("account-1", "thread-1", search_query="%")
        assert [message["message_id"] for message in literal] == ["msg-2"]
        quoted_message = literal[0]
        assert quoted_message["quote"]["text"] == "Tin được trích dẫn"

        latest = storage.list_messages("account-1", "thread-1", limit=1)[0]
        cursor = (latest["server_ts_ms"] or latest["received_at_ms"], latest["received_at_ms"], latest["message_id"])
        older_messages = storage.list_messages("account-1", "thread-1", before=cursor)
        assert len(older_messages) == 2
        assert storage.count_thread_messages("account-1", "thread-1") == 3
        assert storage.matching_threads_for_query("account-1", "Nội dung") == {"thread-1"}

        media_map = storage.list_media_for_messages("account-1", ["msg-1", "msg-2", "msg-3"])
        assert list(media_map) == ["msg-1"]
        assert media_map["msg-1"][0]["candidates"] == ["https://photo.zadn.vn/test.jpg"]
    finally:
        storage.close()


def test_media_retry_and_missing_state(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        media_id = storage.apply_event(_event("event-1"))["mediaIds"][0]
        assert storage.claim_media(media_id)
        assert not storage.claim_media(media_id)
        storage.media_retry(media_id, "network_error", time.time_ns() // 1_000_000 + 60_000)
        assert storage.get_media(media_id)["state"] == "retry_wait"
        storage.media_failed(media_id, "too_large")
        assert storage.get_media(media_id)["state"] == "skipped_too_large"
        assert storage.retry_failed_media() == 1
        assert storage.get_media(media_id)["state"] == "pending"
    finally:
        storage.close()


def test_metadata_avatars_reactions_and_v1_migration(tmp_path):
    db_path = tmp_path / "v1.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE accounts (
            account_id TEXT PRIMARY KEY,
            zalo_uid TEXT UNIQUE,
            display_name TEXT NOT NULL DEFAULT '',
            capture_started_at_ms INTEGER,
            last_disconnected_at_ms INTEGER,
            state TEXT NOT NULL DEFAULT 'new',
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL
        );
        CREATE TABLE conversations (
            account_id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            last_message_id TEXT,
            last_event_at_ms INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (account_id, thread_id)
        );
        CREATE TABLE inbound_events (
            event_id TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            connection_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            received_at_ms INTEGER NOT NULL,
            payload_ciphertext BLOB NOT NULL,
            payload_hash TEXT NOT NULL,
            processed_at_ms INTEGER
        );
        CREATE TABLE messages (
            account_id TEXT NOT NULL,
            message_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            sender_id TEXT NOT NULL,
            sender_name TEXT NOT NULL DEFAULT '',
            server_ts_ms INTEGER,
            received_at_ms INTEGER NOT NULL,
            kind TEXT NOT NULL,
            text TEXT NOT NULL DEFAULT '',
            quote_ciphertext BLOB,
            origin TEXT NOT NULL DEFAULT 'live',
            is_recalled INTEGER NOT NULL DEFAULT 0,
            recalled_at_ms INTEGER,
            parser_version INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (account_id, message_id)
        );
        CREATE TABLE media (
            media_id TEXT PRIMARY KEY,
            account_id TEXT NOT NULL,
            message_id TEXT NOT NULL,
            scope TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            kind TEXT NOT NULL,
            original_name TEXT NOT NULL DEFAULT '',
            declared_mime TEXT NOT NULL DEFAULT '',
            declared_size INTEGER,
            detected_mime TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER,
            sha256 TEXT,
            relative_path TEXT,
            state TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            next_retry_at_ms INTEGER NOT NULL DEFAULT 0,
            last_error_code TEXT NOT NULL DEFAULT '',
            candidates_ciphertext BLOB NOT NULL,
            metadata_ciphertext BLOB NOT NULL,
            updated_at_ms INTEGER NOT NULL
        );
        CREATE TABLE recalls (
            account_id TEXT NOT NULL,
            message_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            recalled_at_ms INTEGER NOT NULL,
            PRIMARY KEY (account_id, message_id)
        );
        PRAGMA user_version=1;
        """
    )
    conn.close()

    storage = Storage(db_path, new_key())
    storage.ensure_account("account-1")
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        storage.apply_metadata_update(
            "account-1",
            {
                "users": [
                    {
                        "userId": "u-admin",
                        "displayName": "Phạm Tuấn Kiệt",
                        "avatarUrl": "https://s120-ava-talk.zadn.vn/admin.jpg",
                    }
                ],
                "conversations": [
                    {
                        "threadId": "grp-1",
                        "kind": "group",
                        "name": "Lớp Lí 11 Cô Trang",
                        "avatarUrl": "https://ava-grp-talk.zadn.vn/grp1.jpg",
                        "memberCount": 36,
                        "memberAvatars": [
                            "https://s120-ava-talk.zadn.vn/admin.jpg",
                            "https://s120-ava-talk.zadn.vn/m2.jpg",
                        ],
                        "adminIds": ["u-admin"],
                    }
                ],
            },
        )
        # No 0-message conversations should appear in list_conversations yet
        assert storage.list_conversations("account-1") == []

        res = storage.apply_event(
            {
                "eventId": "ev-g1",
                "connectionId": "conn-1",
                "seq": 1,
                "eventType": "message",
                "accountId": "account-1",
                "normalized": {
                    "messageId": "m-g1",
                    "threadId": "grp-1",
                    "threadKind": "group",
                    "senderId": "u-admin",
                    "senderName": "",
                    "serverTsMs": 1_700_000_000_000,
                    "kind": "text",
                    "text": "@All Ktra hết chương 1",
                    "mentions": [{"uid": "-1", "pos": 0, "len": 4, "type": 1}],
                    "media": [],
                },
                "raw": {},
            }
        )
        assert "https://ava-grp-talk.zadn.vn/grp1.jpg" in res["avatarUrls"]
        storage.avatar_downloaded("https://ava-grp-talk.zadn.vn/grp1.jpg", "a" * 64, "avatars/" + "a" * 64 + ".img")
        storage.avatar_downloaded("https://s120-ava-talk.zadn.vn/admin.jpg", "b" * 64, "avatars/" + "b" * 64 + ".img")

        storage.apply_event(
            {
                "eventId": "ev-rx1",
                "connectionId": "conn-1",
                "seq": 2,
                "eventType": "reaction",
                "accountId": "account-1",
                "normalized": {"messageId": "m-g1", "senderId": "u-2", "icon": "❤️", "occurredAtMs": 1_700_000_001_000},
                "raw": {},
            }
        )

        convs = storage.list_conversations("account-1")
        assert len(convs) == 1
        assert convs[0]["name"] == "Lớp Lí 11 Cô Trang"
        assert convs[0]["member_count"] == 36
        assert convs[0]["avatar_sha256"] == "a" * 64

        msgs = storage.list_messages("account-1", "grp-1")
        assert msgs[0]["sender_name"] == "Phạm Tuấn Kiệt"
        assert msgs[0]["sender_is_admin"] is True
        assert msgs[0]["sender_avatar_sha256"] == "b" * 64
        assert msgs[0]["reactions"] == [{"icon": "❤️", "count": 1}]
        assert msgs[0]["mentions"] == [{"uid": "-1", "pos": 0, "len": 4, "type": 1}]
        assert msgs[0]["is_read"] == 0
        assert storage.unread_count("account-1") == 1
        assert storage.mark_thread_read("account-1", "grp-1") == 1
        assert storage.unread_count("account-1") == 0
        assert storage.list_messages("account-1", "grp-1")[0]["read_at_ms"] is not None
        assert storage.mark_thread_unread("account-1", "grp-1") == 1
        assert storage.unread_count("account-1") == 1
        assert storage.mark_all_read("account-1") == 1
    finally:
        storage.close()


def test_v4_to_v5_migration_adds_outbound_fields_and_indexes(tmp_path):
    db_path = tmp_path / "v4.sqlite3"
    key = new_key()
    storage = Storage(db_path, key)
    storage.ensure_account("account-1")
    storage.apply_event(_event("event-1"))
    storage.close()

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DROP INDEX idx_messages_cli_msg_id")
        conn.execute("DROP INDEX idx_messages_client_request_id")
        for column in ("is_self", "direction", "cli_msg_id", "delivery_status", "client_request_id"):
            conn.execute(f"ALTER TABLE messages DROP COLUMN {column}")
        conn.execute("PRAGMA user_version=4")
        conn.commit()
    finally:
        conn.close()

    storage = Storage(db_path, key)
    storage.ensure_account("account-1")
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        columns = {
            row[1]: (row[2], row[3], row[4])
            for row in storage.connection.execute("PRAGMA table_info(messages)").fetchall()
        }
        assert columns["is_self"] == ("INTEGER", 1, "0")
        assert columns["direction"] == ("TEXT", 1, "'incoming'")
        assert columns["cli_msg_id"] == ("TEXT", 1, "''")
        assert columns["delivery_status"] == ("TEXT", 1, "'received'")
        assert columns["client_request_id"] == ("TEXT", 1, "''")
        indexes = {
            row[0]
            for row in storage.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'messages'"
            ).fetchall()
        }
        assert {"idx_messages_cli_msg_id", "idx_messages_client_request_id"} <= indexes
        migrated = storage.get_message("account-1", "msg-1")
        assert migrated["is_self"] == 0
        assert migrated["direction"] == "incoming"
        assert migrated["delivery_status"] == "received"

        storage.apply_event(_event("event-2", message_id="self-1", is_self=True))
        assert storage.get_message("account-1", "self-1")["direction"] == "outgoing"
    finally:
        storage.close()


def test_v4_counter_lifecycle_and_filters(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        columns = {
            row[1]: (row[2], row[3], row[4])
            for row in storage.connection.execute("PRAGMA table_info(conversations)").fetchall()
        }
        for name in ("message_count", "recalled_count", "unread_count"):
            assert columns[name] == ("INTEGER", 1, "0")
        triggers = {
            row[0]
            for row in storage.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'messages'"
            ).fetchall()
        }
        assert {
            "trg_messages_conversation_insert",
            "trg_messages_conversation_delete",
            "trg_messages_conversation_update",
        } <= triggers

        storage.apply_event(_event("event-1"))
        assert _counters(storage) == (1, 0, 1)
        before_duplicate_batch = storage.data_version()
        thread_before = storage.thread_version("thread-1")
        duplicate_results = storage.apply_events_batch([_event("event-1"), _event("event-1")])
        assert all(result["duplicateEvent"] for result in duplicate_results)
        assert storage.data_version() == before_duplicate_batch
        assert storage.thread_version("thread-1") == thread_before
        assert storage.apply_event(_event("event-2"))["inserted"] is False
        assert _counters(storage) == (1, 0, 1)

        assert storage.mark_message_read("account-1", "msg-1") == 1
        assert _counters(storage) == (1, 0, 0)
        assert storage.mark_message_read("account-1", "msg-1", False) == 1
        assert _counters(storage) == (1, 0, 1)
        assert storage.mark_thread_read("account-1", "thread-1") == 1
        assert _counters(storage) == (1, 0, 0)
        assert storage.mark_thread_unread("account-1", "thread-1") == 1
        assert _counters(storage) == (1, 0, 1)
        assert storage.mark_all_read("account-1") == 1
        assert _counters(storage) == (1, 0, 0)

        storage.apply_event(_event("event-3", event_type="undo"))
        assert _counters(storage) == (1, 1, 1)
        assert [row["thread_id"] for row in storage.list_conversations("account-1", recalled_only=True)] == [
            "thread-1"
        ]
        assert [row["thread_id"] for row in storage.list_conversations("account-1", unread_only=True)] == [
            "thread-1"
        ]
        assert storage.unread_count("account-1") == 1
        assert storage.archive_summary("account-1") == {"conversations": 1, "messages": 1, "recalled": 1}
        assert len(storage.thread_version("thread-1")) == 3

        storage.connection.execute(
            "UPDATE messages SET is_recalled = 0, is_read = 1 WHERE account_id = 'account-1' AND message_id = 'msg-1'"
        )
        assert _counters(storage) == (1, 0, 0)
        assert storage.list_conversations("account-1", recalled_only=True) == []
        assert storage.list_conversations("account-1", unread_only=True) == []
        assert storage.unread_count("account-1") == 0
    finally:
        storage.close()


def test_v4_counters_follow_direct_sql_insert_update_move_and_delete(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        storage.apply_event(_event("event-1"))
        storage.mark_message_read("account-1", "msg-1")
        storage.connection.execute(
            "INSERT INTO conversations(account_id, thread_id, kind) VALUES ('account-1', 'thread-2', 'user')"
        )
        storage.connection.execute(
            """
            INSERT INTO messages(
                account_id, message_id, event_id, thread_id, sender_id, received_at_ms, kind, is_recalled, is_read
            ) VALUES ('account-1', 'msg-2', 'event-1', 'thread-1', 'sender-1', 1, 'text', 1, 0)
            """
        )
        assert _counters(storage) == (2, 1, 1)
        storage.connection.execute(
            """
            INSERT OR IGNORE INTO messages(
                account_id, message_id, event_id, thread_id, sender_id, received_at_ms, kind, is_recalled, is_read
            ) VALUES ('account-1', 'msg-2', 'event-1', 'thread-1', 'sender-1', 1, 'text', 0, 1)
            """
        )
        assert _counters(storage) == (2, 1, 1)

        storage.connection.execute(
            "UPDATE messages SET thread_id = 'thread-2' WHERE account_id = 'account-1' AND message_id = 'msg-2'"
        )
        assert _counters(storage) == (1, 0, 0)
        assert _counters(storage, "thread-2") == (1, 1, 1)
        storage.connection.execute(
            "UPDATE messages SET is_recalled = 0, is_read = 1 WHERE account_id = 'account-1' AND message_id = 'msg-2'"
        )
        assert _counters(storage, "thread-2") == (1, 0, 0)
        storage.connection.execute(
            "DELETE FROM messages WHERE account_id = 'account-1' AND message_id = 'msg-2'"
        )
        assert _counters(storage, "thread-2") == (0, 0, 0)
        assert storage.archive_summary("account-1") == {"conversations": 2, "messages": 1, "recalled": 0}
        assert storage.unread_count("account-1") == 0
    finally:
        storage.close()


def test_v3_migration_backfills_counters_once(tmp_path):
    db_path = tmp_path / "v3.sqlite3"
    storage = Storage(db_path, new_key())
    storage.ensure_account("account-1")
    storage.apply_event(_event("event-1"))
    storage.apply_event(_event("event-2", message_id="msg-2"))
    storage.mark_message_read("account-1", "msg-2")
    storage.apply_event(_event("event-3", event_type="undo"))
    storage.close()

    conn = sqlite3.connect(db_path)
    try:
        trigger_names = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'messages'"
            ).fetchall()
        ]
        for name in trigger_names:
            conn.execute(f'DROP TRIGGER "{name}"')
        for column in ("message_count", "recalled_count", "unread_count"):
            conn.execute(f"ALTER TABLE conversations DROP COLUMN {column}")
        conn.execute("PRAGMA user_version=3")
        conn.commit()
    finally:
        conn.close()

    storage = Storage(db_path, new_key())
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert _counters(storage) == (2, 1, 1)
        storage.apply_event(_event("event-4", message_id="msg-3"))
        assert _counters(storage) == (3, 1, 2)
    finally:
        storage.close()

    storage = Storage(db_path, new_key())
    try:
        assert _counters(storage) == (3, 1, 2)
        assert storage.archive_summary("account-1") == {"conversations": 1, "messages": 3, "recalled": 1}
    finally:
        storage.close()


def test_media_and_avatar_queue_writes_preserve_conversation_versions(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    event = _event("event-1")
    avatar_url = "https://ava-grp-talk.zadn.vn/thread.jpg"
    event["normalized"]["threadAvatar"] = avatar_url
    media_id = storage.apply_event(event)["mediaIds"][0]
    try:
        storage.list_conversations("account-1")
        storage.archive_summary("account-1")
        assert storage.unread_count("account-1") == 1
        conversation_version = storage.data_version()
        thread_before = storage.thread_version("thread-1")

        def assert_versions_unchanged():
            assert storage.data_version() == conversation_version
            assert storage.thread_version("thread-1") == thread_before

        assert storage.claim_media(media_id)
        assert not storage.claim_media(media_id)
        assert_versions_unchanged()
        storage.media_downloaded(media_id, "a" * 64, "blobs/aa/" + "a" * 64, "image/jpeg", 10)
        assert_versions_unchanged()
        storage.media_retry(media_id, "network_error", 0)
        assert_versions_unchanged()
        storage.media_failed(media_id, "unsafe_url")
        assert_versions_unchanged()
        assert storage.requeue_now_allowed_media(lambda _host: True) == 1
        assert_versions_unchanged()
        assert storage.claim_media(media_id)
        storage.media_failed(media_id, "network_error")
        assert storage.retry_media(media_id) == 1
        assert_versions_unchanged()
        storage.media_failed(media_id, "network_error")
        assert storage.retry_failed_media() == 1
        assert_versions_unchanged()
        assert storage.claim_media(media_id)
        storage.reset_downloading()
        assert_versions_unchanged()

        assert storage.claim_avatar(avatar_url) is not None
        assert_versions_unchanged()
        storage.avatar_retry(avatar_url, 0)
        assert_versions_unchanged()
        assert storage.claim_avatar(avatar_url) is not None
        storage.avatar_failed(avatar_url)
        assert_versions_unchanged()

        statements: list[str] = []
        storage._read_conn.set_trace_callback(statements.append)
        try:
            assert storage.list_conversations("account-1")[0]["message_count"] == 1
            assert storage.archive_summary("account-1") == {"conversations": 1, "messages": 1, "recalled": 0}
            assert storage.unread_count("account-1") == 1
            assert_versions_unchanged()
        finally:
            storage._read_conn.set_trace_callback(None)
        assert not any("FROM conversations" in statement.upper() for statement in statements)
        assert not any("FROM messages" in statement.upper() for statement in statements)

        before_external = storage.data_version()
        external = sqlite3.connect(storage.database)
        try:
            external.execute("UPDATE messages SET is_read = 1 WHERE account_id = 'account-1' AND message_id = 'msg-1'")
            external.commit()
        finally:
            external.close()
        assert storage.data_version() != before_external
        assert storage.thread_version("thread-1")[1] != thread_before[1]
        assert _counters(storage) == (1, 0, 0)
        assert storage.unread_count("account-1") == 0
    finally:
        storage.close()


def test_avatar_download_invalidates_only_affected_threads(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    avatar_url = "https://ava-grp-talk.zadn.vn/shared.jpg"
    storage.apply_metadata_update(
        "account-1",
        {
            "users": [{"userId": "sender-4", "avatarUrl": avatar_url}],
            "conversations": [
                {"threadId": "thread-2", "kind": "group", "memberAvatars": [avatar_url]}
            ],
        },
    )

    def thread_event(index: int, thread_id: str, **updates):
        event = _event(f"event-{index}", message_id=f"msg-{index}")
        event["normalized"]["threadId"] = thread_id
        event["normalized"]["senderId"] = f"sender-{index}"
        event["normalized"]["media"] = []
        event["normalized"].update(updates)
        return event

    storage.apply_event(thread_event(1, "thread-1", threadAvatar=avatar_url))
    storage.apply_event(thread_event(2, "thread-2", threadKind="group"))
    storage.apply_event(thread_event(3, "thread-3", senderAvatar=avatar_url))
    storage.apply_event(thread_event(4, "thread-4"))
    storage.apply_event(thread_event(5, "thread-5"))
    try:
        thread_ids = [f"thread-{index}" for index in range(1, 6)]
        before = {thread_id: storage.thread_version(thread_id) for thread_id in thread_ids}
        conversation_before = storage.data_version()
        digest = "c" * 64
        relative_path = "avatars/" + digest + ".img"
        storage.avatar_downloaded(avatar_url, digest, relative_path)

        assert storage.data_version() != conversation_before
        for thread_id in thread_ids[:4]:
            after = storage.thread_version(thread_id)
            assert after[0] == before[thread_id][0] + 1
            assert after[1] == before[thread_id][1]
            assert after[2] == after[0]
        assert storage.thread_version("thread-5") == before["thread-5"]

        conversations = {row["thread_id"]: row for row in storage.list_conversations("account-1")}
        assert conversations["thread-1"]["avatar_sha256"] == digest
        assert conversations["thread-2"]["member_avatars"] == [
            {"url": avatar_url, "path": relative_path, "sha256": digest}
        ]
        assert conversations["thread-5"]["avatar_sha256"] == ""
        assert storage.list_messages("account-1", "thread-3")[0]["sender_avatar_sha256"] == digest
        assert storage.list_messages("account-1", "thread-4")[0]["sender_avatar_sha256"] == digest
    finally:
        storage.close()


def test_custom_sticker_paths_and_ensure(tmp_path):
    paths = AppPaths(tmp_path / "data")
    digest = "ab" * 32
    assert paths.stickers_blobs_dir == tmp_path / "data" / "media" / "stickers" / "blobs"
    assert paths.stickers_tmp_dir == tmp_path / "data" / "media" / "stickers" / "tmp"
    assert paths.sticker_blob_path(digest) == paths.stickers_blobs_dir / digest[:2] / digest
    assert paths.sticker_blob_relative_path(digest) == f"stickers/blobs/{digest[:2]}/{digest}"

    paths.ensure()
    assert paths.stickers_blobs_dir.is_dir()
    assert paths.stickers_tmp_dir.is_dir()


def test_fresh_database_uses_current_custom_sticker_schema(tmp_path):
    db_path = tmp_path / "fresh.sqlite3"
    key = new_key()
    storage = Storage(db_path, key)
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        columns = list(storage.connection.execute("PRAGMA table_info(custom_stickers)").fetchall())
        assert [row[1] for row in columns] == [
            "sticker_id",
            "account_id",
            "sha256",
            "relative_path",
            "mime",
            "original_name",
            "width",
            "height",
            "size_bytes",
            "is_animated",
            "frame_count",
            "duration_ms",
            "loop_count",
            "source_format",
            "converter_version",
            "source",
            "zalo_id",
            "zalo_cate_id",
            "zalo_type",
            "emotion",
            "ai_enabled",
            "ai_last_used_ms",
            "created_at_ms",
            "updated_at_ms",
        ]
        by_name = {row[1]: row for row in columns}
        assert by_name["sticker_id"][5] == 1
        assert by_name["account_id"][3] == 1
        assert by_name["frame_count"][4] == "1"
        assert by_name["duration_ms"][4] == "0"
        assert by_name["loop_count"][4] is None
        foreign_keys = list(storage.connection.execute("PRAGMA foreign_key_list(custom_stickers)").fetchall())
        assert any(row[2] == "accounts" and row[3] == "account_id" and row[6] == "CASCADE" for row in foreign_keys)
        unique_indexes = [row for row in storage.connection.execute("PRAGMA index_list(custom_stickers)") if row[2] and row[3] == "u"]
        assert len(unique_indexes) == 1
        unique_columns = [
            row[2]
            for row in storage.connection.execute(f"PRAGMA index_info({unique_indexes[0][1]})").fetchall()
        ]
        assert unique_columns == ["account_id", "sha256"]
        recent_sql = storage.connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'idx_custom_stickers_recent'"
        ).fetchone()[0]
        assert "created_at_ms DESC, sticker_id DESC" in recent_sql

        storage.ensure_account("account-1")
        saved = storage.save_custom_sticker("account-1", _custom_sticker_item("no-paths"))
        assert "available" not in saved
    finally:
        storage.close()

    storage = Storage(db_path, key)
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert storage.get_custom_sticker("account-1", saved["sticker_id"])["sha256"] == saved["sha256"]
    finally:
        storage.close()


def test_v5_to_v6_migration_preserves_data_and_adds_stickers(tmp_path):
    key = new_key()
    db_path = _v5_database_copy(tmp_path, key)
    paths = AppPaths(tmp_path / "data")
    storage = Storage(db_path, key, paths=paths)
    storage.ensure_account("account-1")
    try:
        assert storage.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert storage.get_message("account-1", "msg-1")["text"] == "Xin chào"
        assert storage.list_custom_stickers("account-1") == []
        saved = storage.save_custom_sticker("account-1", _custom_sticker_item("migrated"))
        assert saved["account_id"] == "account-1"
        assert saved["available"] is False
        assert storage.connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert storage.integrity_check() == "ok"
    finally:
        storage.close()


def test_v5_to_v6_migration_rolls_back_on_failure(tmp_path, monkeypatch):
    key = new_key()
    db_path = _v5_database_copy(tmp_path, key, name="v5-rollback.sqlite3")
    original_open = Storage._open_conn

    def deny_index_creation(database, *, read_only):
        conn = original_open(database, read_only=read_only)
        if not read_only:
            conn.set_authorizer(
                lambda action, _arg1, _arg2, _database, _source: (
                    sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_CREATE_INDEX else sqlite3.SQLITE_OK
                )
            )
        return conn

    monkeypatch.setattr(Storage, "_open_conn", staticmethod(deny_index_creation))
    with pytest.raises(sqlite3.DatabaseError):
        Storage(db_path, key)

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'custom_stickers'"
        ).fetchone() is None
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_custom_stickers_recent'"
        ).fetchone() is None
        assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1
    finally:
        conn.close()


def test_database_newer_than_current_schema_is_rejected(tmp_path):
    db_path = tmp_path / "future.sqlite3"
    key = new_key()
    storage = Storage(db_path, key)
    storage.close()
    future_version = SCHEMA_VERSION + 1
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(f"PRAGMA user_version={future_version}")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(RuntimeError, match="không được hỗ trợ"):
        Storage(db_path, key)
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == future_version
    finally:
        conn.close()


def test_custom_sticker_crud_dedupe_availability_and_totals(tmp_path):
    paths = AppPaths(tmp_path / "data")
    paths.ensure()
    storage = Storage(tmp_path / "archive.sqlite3", new_key(), paths=paths)
    storage.ensure_account("account-1")
    try:
        item = _custom_sticker_item("crud")
        blob_path = paths.sticker_blob_path(item["sha256"])
        blob_path.parent.mkdir(parents=True, exist_ok=True)
        blob_path.write_bytes(b"sticker")

        saved = storage.save_custom_sticker("account-1", item)
        assert saved["sticker_id"] == item["sticker_id"]
        assert saved["account_id"] == "account-1"
        assert saved["sha256"] == item["sha256"]
        assert saved["relative_path"] == item["relative_path"]
        assert saved["frame_count"] == 1
        assert saved["duration_ms"] == 0
        assert saved["loop_count"] is None
        assert saved["source_format"] == ""
        assert saved["converter_version"] == ""
        assert saved["available"] is True
        assert storage.save_custom_sticker("account-1", item) == saved

        updated_item = dict(
            item,
            sticker_id="ignored-duplicate-id",
            original_name="renamed.gif",
            mime="image/gif",
            is_animated=True,
            frame_count=4,
            duration_ms=800,
            loop_count=0,
            source_format="gif",
            converter_version="1.0",
            updated_at_ms=saved["updated_at_ms"] + 5,
        )
        updated = storage.save_custom_sticker("account-1", updated_item)
        assert updated["sticker_id"] == saved["sticker_id"]
        assert updated["created_at_ms"] == saved["created_at_ms"]
        assert updated["updated_at_ms"] == saved["updated_at_ms"] + 5
        assert updated["original_name"] == "renamed.gif"
        assert updated["is_animated"] == 1
        assert updated["frame_count"] == 4
        assert updated["duration_ms"] == 800
        assert updated["loop_count"] == 0
        assert updated["source_format"] == "gif"
        assert updated["converter_version"] == "1.0"
        assert storage.connection.execute("SELECT COUNT(*) FROM custom_stickers").fetchone()[0] == 1
        assert storage.get_custom_sticker("account-1", saved["sticker_id"]) == updated
        assert storage.list_custom_stickers("account-1") == [updated]
        assert storage.custom_stickers_for_verify("account-1") == [updated]
        assert storage.total_custom_sticker_bytes("account-1") == item["size_bytes"]
        assert storage.custom_sticker_blob_referenced(item["relative_path"]) is True

        blob_path.unlink()
        assert storage.get_custom_sticker("account-1", saved["sticker_id"])["available"] is False
        assert storage.delete_custom_sticker("account-1", saved["sticker_id"]) is True
        assert storage.delete_custom_sticker("account-1", saved["sticker_id"]) is False
        assert storage.get_custom_sticker("account-1", saved["sticker_id"]) is None
        assert storage.custom_sticker_blob_referenced(item["relative_path"]) is False
        assert storage.total_custom_sticker_bytes("account-1") == 0
    finally:
        storage.close()


def test_custom_sticker_account_isolation_shared_blob_and_cascade(tmp_path):
    paths = AppPaths(tmp_path / "data")
    paths.ensure()
    storage = Storage(tmp_path / "archive.sqlite3", new_key(), paths=paths)
    storage.ensure_account("account-1")
    storage.ensure_account("account-2")
    try:
        item = _custom_sticker_item("shared")
        blob_path = paths.sticker_blob_path(item["sha256"])
        blob_path.parent.mkdir(parents=True, exist_ok=True)
        blob_path.write_bytes(b"shared")
        first = storage.save_custom_sticker("account-1", dict(item, sticker_id="sticker-account-1"))
        second = storage.save_custom_sticker("account-2", dict(item, sticker_id="sticker-account-2"))
        assert first["sha256"] == second["sha256"]
        assert storage.connection.execute("SELECT COUNT(*) FROM custom_stickers").fetchone()[0] == 2
        assert [row["sticker_id"] for row in storage.list_custom_stickers("account-1")] == ["sticker-account-1"]
        assert [row["sticker_id"] for row in storage.list_custom_stickers("account-2")] == ["sticker-account-2"]
        assert storage.get_custom_sticker("account-2", "sticker-account-1") is None
        assert storage.custom_stickers_for_verify("account-1") == [first]
        assert storage.custom_stickers_for_verify("account-2") == [second]
        assert storage.total_custom_sticker_bytes("account-1") == item["size_bytes"]
        assert storage.total_custom_sticker_bytes("account-2") == item["size_bytes"]
        assert storage.delete_custom_sticker("account-2", "sticker-account-1") is False
        assert storage.delete_custom_sticker("account-1", "sticker-account-1") is True
        assert storage.custom_sticker_blob_referenced(item["relative_path"]) is True

        storage.connection.execute("DELETE FROM accounts WHERE account_id = 'account-2'")
        assert storage.list_custom_stickers("account-2") == []
        assert storage.get_custom_sticker("account-2", "sticker-account-2") is None
        assert storage.custom_sticker_blob_referenced(item["relative_path"]) is False
        assert storage.connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        storage.close()


@pytest.mark.parametrize(
    "relative_path",
    [
        "",
        None,
        123,
        "../secret.png",
        "stickers/blobs/../secret.png",
        "/tmp/photo.png",
        "C:/tmp/photo.png",
        "C:\\tmp\\photo.png",
        "stickers\\blobs\\photo.png",
        "stickers//blobs/photo.png",
        "stickers/./blobs/photo.png",
        "stickers/tmp/photo.png",
        "stickers/blobs/wrong-digest-layout",
    ],
)
def test_custom_sticker_rejects_unsafe_or_misplaced_paths(tmp_path, relative_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        item = _custom_sticker_item("unsafe")
        item["relative_path"] = relative_path
        with pytest.raises(ValueError):
            storage.save_custom_sticker("account-1", item)
        assert storage.connection.execute("SELECT COUNT(*) FROM custom_stickers").fetchone()[0] == 0
    finally:
        storage.close()


def test_custom_sticker_keyset_pagination_and_stable_created_time(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        for label, created_at in (("a", 200), ("b", 200), ("c", 300), ("d", 200), ("e", 100)):
            storage.save_custom_sticker("account-1", _custom_sticker_item(label, created_at_ms=created_at))

        first_page = storage.list_custom_stickers("account-1", limit=2)
        assert [row["sticker_id"] for row in first_page] == ["sticker-c", "sticker-d"]
        second_page = storage.list_custom_stickers(
            "account-1", limit=2, before=(first_page[-1]["created_at_ms"], first_page[-1]["sticker_id"])
        )
        assert [row["sticker_id"] for row in second_page] == ["sticker-b", "sticker-a"]
        third_page = storage.list_custom_stickers(
            "account-1", limit=2, before=(second_page[-1]["created_at_ms"], second_page[-1]["sticker_id"])
        )
        assert [row["sticker_id"] for row in third_page] == ["sticker-e"]
        fourth_page = storage.list_custom_stickers(
            "account-1", limit=2, before=(third_page[-1]["created_at_ms"], third_page[-1]["sticker_id"])
        )
        assert fourth_page == []

        original = storage.get_custom_sticker("account-1", "sticker-a")
        updated = storage.save_custom_sticker(
            "account-1",
            _custom_sticker_item("a", created_at_ms=999),
        )
        assert updated["created_at_ms"] == original["created_at_ms"] == 200
        assert [row["sticker_id"] for row in storage.list_custom_stickers("account-1")] == [
            "sticker-c",
            "sticker-d",
            "sticker-b",
            "sticker-a",
            "sticker-e",
        ]
    finally:
        storage.close()


def test_custom_sticker_concurrent_dedupe_and_writes(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    storage.ensure_account("account-1")
    try:
        item = _custom_sticker_item("concurrent-duplicate")
        with ThreadPoolExecutor(max_workers=8) as pool:
            duplicates = list(
                pool.map(
                    lambda index: storage.save_custom_sticker(
                        "account-1", dict(item, sticker_id=f"duplicate-{index}")
                    ),
                    range(8),
                )
            )
        assert len({row["sticker_id"] for row in duplicates}) == 1
        assert storage.connection.execute("SELECT COUNT(*) FROM custom_stickers").fetchone()[0] == 1

        with ThreadPoolExecutor(max_workers=8) as pool:
            saved = list(
                pool.map(
                    lambda index: storage.save_custom_sticker(
                        "account-1", _custom_sticker_item(f"concurrent-{index}")
                    ),
                    range(8),
                )
            )
        assert len({row["sticker_id"] for row in saved}) == 8
        assert storage.connection.execute("SELECT COUNT(*) FROM custom_stickers").fetchone()[0] == 9
        assert len(storage.list_custom_stickers("account-1")) == 9
    finally:
        storage.close()


def test_media_counts_and_delete_account_are_scoped(tmp_path):
    storage = Storage(tmp_path / "archive.sqlite3", new_key())
    try:
        storage.ensure_account("account-1")
        storage.ensure_account("account-2")
        storage.apply_event(_event("event-1"))
        second = _event("event-2")
        second["accountId"] = "account-2"
        storage.apply_event(second)

        assert storage.media_counts("account-1") == {"pending": 1}
        assert storage.media_counts("account-2") == {"pending": 1}
        assert storage.media_counts() == {"pending": 2}

        assert storage.delete_account("account-1") is True
        assert storage.get_account("account-1") is None
        assert storage.get_account("account-2") is not None
        assert storage.list_messages("account-1", "thread-1") == []
        assert len(storage.list_messages("account-2", "thread-1")) == 1
        assert storage.media_counts("account-2") == {"pending": 1}
        assert storage.media_counts() == {"pending": 1}
    finally:
        storage.close()
