from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from notistalker.ai_memory import (
    MEMORY_COMPRESS_MIN_AGE_DAYS,
    MEMORY_COMPRESS_SCORE_THRESHOLD,
    MEMORY_DUPLICATE_COSINE,
    MEMORY_FORGET_MIN_AGE_DAYS,
    MEMORY_FORGET_SCORE_THRESHOLD,
    MEMORY_RECALL_PROTECT_COUNT,
    MEMORY_VECTOR_DIMS,
    compute_memory_importance_score,
    cosine_similarity,
    decayed_memory_score,
    encode_memory_vector,
    episodic_memory_text,
    memory_decay_half_life_days,
    memory_event_at_ms,
    memory_forget_action,
    score_memory_recall,
)
from notistalker.paths import AppPaths
from notistalker.text_search import fold_search_text


SCHEMA_VERSION = 18

# Cột chấm điểm/suy giảm ký ức sự kiện (v17). Tách riêng để migration và DB mới dùng chung.
EPISODIC_SCORING_COLUMNS = (
    ("emotion", "TEXT NOT NULL DEFAULT ''"),
    ("emotion_intensity", "REAL NOT NULL DEFAULT 0"),
    ("importance_score", "REAL NOT NULL DEFAULT 0"),
    ("decay_half_life_days", "REAL NOT NULL DEFAULT 0"),
)
_INVALID_GROUP_MEMBER_IDS = frozenset({
    "", "0", "none", "null", "undefined", "n/a", "na", "unknown", "nil",
    "false", "true", "nan", "infinity", "+infinity", "-infinity",
})
_NUMERIC_GROUP_MEMBER_ID = re.compile(
    r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[+-]?[0-9]+)?$",
    re.IGNORECASE,
)


def _valid_group_member_id(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    if isinstance(value, int) and value <= 0:
        return ""
    user_id = str(value).strip()
    if user_id.lower() in _INVALID_GROUP_MEMBER_IDS:
        return ""
    if _NUMERIC_GROUP_MEMBER_ID.fullmatch(user_id) and not (
        user_id.isascii() and user_id.isdigit() and user_id.strip("0")
    ):
        return ""
    return user_id


SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    zalo_uid TEXT UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    avatar_path TEXT NOT NULL DEFAULT '',
    capture_started_at_ms INTEGER,
    last_disconnected_at_ms INTEGER,
    state TEXT NOT NULL DEFAULT 'new',
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    account_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    avatar_path TEXT NOT NULL DEFAULT '',
    member_count INTEGER NOT NULL DEFAULT 0,
    member_avatars_json TEXT NOT NULL DEFAULT '[]',
    admin_ids_json TEXT NOT NULL DEFAULT '[]',
    message_count INTEGER NOT NULL DEFAULT 0,
    recalled_count INTEGER NOT NULL DEFAULT 0,
    unread_count INTEGER NOT NULL DEFAULT 0,
    last_message_id TEXT,
    last_event_at_ms INTEGER NOT NULL DEFAULT 0,
    ai_enabled INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, thread_id),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS thread_directory (
    account_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'user',
    name TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    member_count INTEGER NOT NULL DEFAULT 0,
    member_avatars_json TEXT NOT NULL DEFAULT '[]',
    admin_ids_json TEXT NOT NULL DEFAULT '[]',
    purpose TEXT NOT NULL DEFAULT '',
    roles_json TEXT NOT NULL DEFAULT '[]',
    updated_at_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, thread_id),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS profiles (
    account_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    updated_at_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, user_id),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS avatar_cache (
    url TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL DEFAULT '',
    relative_path TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at_ms INTEGER NOT NULL DEFAULT 0,
    updated_at_ms INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS inbound_events (
    event_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    connection_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    received_at_ms INTEGER NOT NULL,
    payload_ciphertext BLOB NOT NULL,
    payload_hash TEXT NOT NULL,
    processed_at_ms INTEGER,
    UNIQUE (connection_id, seq),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS messages (
    account_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    sender_name TEXT NOT NULL DEFAULT '',
    sender_avatar_url TEXT NOT NULL DEFAULT '',
    server_ts_ms INTEGER,
    received_at_ms INTEGER NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    quote_ciphertext BLOB,
    mentions_json TEXT NOT NULL DEFAULT '[]',
    origin TEXT NOT NULL DEFAULT 'live',
    is_self INTEGER NOT NULL DEFAULT 0,
    direction TEXT NOT NULL DEFAULT 'incoming',
    cli_msg_id TEXT NOT NULL DEFAULT '',
    delivery_status TEXT NOT NULL DEFAULT 'received',
    client_request_id TEXT NOT NULL DEFAULT '',
    is_recalled INTEGER NOT NULL DEFAULT 0,
    recalled_at_ms INTEGER,
    is_read INTEGER NOT NULL DEFAULT 0,
    read_at_ms INTEGER,
    parser_version INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (account_id, message_id),
    FOREIGN KEY (account_id, thread_id) REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE,
    FOREIGN KEY (event_id) REFERENCES inbound_events(event_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS message_reactions (
    account_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    icon TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (account_id, message_id, actor_id, icon),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS media (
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
    updated_at_ms INTEGER NOT NULL,
    UNIQUE (account_id, message_id, scope, ordinal),
    FOREIGN KEY (account_id, message_id) REFERENCES messages(account_id, message_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS custom_stickers (
    sticker_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    mime TEXT NOT NULL DEFAULT '',
    original_name TEXT NOT NULL DEFAULT '',
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    is_animated INTEGER NOT NULL DEFAULT 0,
    frame_count INTEGER NOT NULL DEFAULT 1,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    loop_count INTEGER,
    source_format TEXT NOT NULL DEFAULT '',
    converter_version TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'custom',
    zalo_id INTEGER,
    zalo_cate_id INTEGER,
    zalo_type INTEGER,
    emotion TEXT NOT NULL DEFAULT '',
    ai_enabled INTEGER NOT NULL DEFAULT 0,
    ai_last_used_ms INTEGER NOT NULL DEFAULT 0,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    UNIQUE (account_id, sha256),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS group_board_items (
    account_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_ciphertext BLOB NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (account_id, thread_id, item_id),
    FOREIGN KEY (account_id, thread_id) REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS conversation_states (
    account_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    is_pinned INTEGER NOT NULL DEFAULT 0,
    is_muted INTEGER NOT NULL DEFAULT 0,
    mute_until_ms INTEGER,
    mute_mode INTEGER,
    is_hidden INTEGER NOT NULL DEFAULT 0,
    is_archived INTEGER NOT NULL DEFAULT 0,
    unread_marked INTEGER NOT NULL DEFAULT 0,
    labels_json TEXT NOT NULL DEFAULT '[]',
    mute_metadata_json TEXT NOT NULL DEFAULT '{}',
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (account_id, thread_id),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS group_members (
    account_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    zalo_name TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    alias TEXT NOT NULL DEFAULT '',
    is_admin INTEGER NOT NULL DEFAULT 0,
    account_status INTEGER NOT NULL DEFAULT 0,
    user_type INTEGER NOT NULL DEFAULT 0,
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (account_id, thread_id, user_id),
    FOREIGN KEY (account_id, thread_id) REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS group_pending_members (
    account_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (account_id, thread_id, user_id),
    FOREIGN KEY (account_id, thread_id) REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS recalls (
    account_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    recalled_at_ms INTEGER NOT NULL,
    PRIMARY KEY (account_id, message_id),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE,
    FOREIGN KEY (event_id) REFERENCES inbound_events(event_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_messages_thread_time
ON messages(account_id, thread_id, server_ts_ms DESC, received_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_messages_unread
ON messages(account_id, is_read, thread_id);
CREATE INDEX IF NOT EXISTS idx_media_queue ON media(state, next_retry_at_ms);
CREATE INDEX IF NOT EXISTS idx_media_hash ON media(sha256);
CREATE INDEX IF NOT EXISTS idx_custom_stickers_recent
ON custom_stickers(account_id, created_at_ms DESC, sticker_id DESC);
CREATE INDEX IF NOT EXISTS idx_custom_stickers_ai
ON custom_stickers(account_id, ai_enabled, emotion);
CREATE INDEX IF NOT EXISTS idx_conversations_recent ON conversations(account_id, last_event_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_reactions_msg ON message_reactions(account_id, message_id);
CREATE INDEX IF NOT EXISTS idx_avatar_queue ON avatar_cache(state, next_retry_at_ms);
"""

COUNTER_TRIGGERS = (
    """
    CREATE TRIGGER IF NOT EXISTS trg_messages_conversation_insert
    AFTER INSERT ON messages
    BEGIN
        UPDATE conversations
        SET message_count = message_count + 1,
            recalled_count = recalled_count + CASE WHEN NEW.is_recalled = 1 THEN 1 ELSE 0 END,
            unread_count = unread_count + CASE WHEN NEW.is_read = 0 THEN 1 ELSE 0 END
        WHERE account_id = NEW.account_id AND thread_id = NEW.thread_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_messages_conversation_delete
    AFTER DELETE ON messages
    BEGIN
        UPDATE conversations
        SET message_count = message_count - 1,
            recalled_count = recalled_count - CASE WHEN OLD.is_recalled = 1 THEN 1 ELSE 0 END,
            unread_count = unread_count - CASE WHEN OLD.is_read = 0 THEN 1 ELSE 0 END
        WHERE account_id = OLD.account_id AND thread_id = OLD.thread_id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_messages_conversation_update
    AFTER UPDATE OF account_id, thread_id, is_recalled, is_read ON messages
    WHEN OLD.account_id IS NOT NEW.account_id
        OR OLD.thread_id IS NOT NEW.thread_id
        OR OLD.is_recalled IS NOT NEW.is_recalled
        OR OLD.is_read IS NOT NEW.is_read
    BEGIN
        UPDATE conversations
        SET message_count = message_count - 1,
            recalled_count = recalled_count - CASE WHEN OLD.is_recalled = 1 THEN 1 ELSE 0 END,
            unread_count = unread_count - CASE WHEN OLD.is_read = 0 THEN 1 ELSE 0 END
        WHERE account_id = OLD.account_id AND thread_id = OLD.thread_id;
        UPDATE conversations
        SET message_count = message_count + 1,
            recalled_count = recalled_count + CASE WHEN NEW.is_recalled = 1 THEN 1 ELSE 0 END,
            unread_count = unread_count + CASE WHEN NEW.is_read = 0 THEN 1 ELSE 0 END
        WHERE account_id = NEW.account_id AND thread_id = NEW.thread_id;
    END
    """,
)
SCHEMA += "\n" + "\n".join(f"{statement.strip()};" for statement in COUNTER_TRIGGERS)

EXTRA_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_messages_thread_sort
ON messages(account_id, thread_id, COALESCE(server_ts_ms, received_at_ms) DESC, received_at_ms DESC, message_id DESC);
CREATE INDEX IF NOT EXISTS idx_messages_sender
ON messages(account_id, sender_id);
CREATE INDEX IF NOT EXISTS idx_messages_cli_msg_id
ON messages(account_id, cli_msg_id);
CREATE INDEX IF NOT EXISTS idx_messages_client_request_id
ON messages(account_id, client_request_id);
CREATE INDEX IF NOT EXISTS idx_messages_conv_stats
ON messages(account_id, thread_id, is_recalled, is_read);
CREATE INDEX IF NOT EXISTS idx_conversations_avatar_url
ON conversations(avatar_url) WHERE avatar_url != '';
CREATE INDEX IF NOT EXISTS idx_group_board_items_thread
ON group_board_items(account_id, thread_id, kind, updated_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_conversation_states_flags
ON conversation_states(account_id, is_pinned, is_muted, is_hidden, is_archived);
CREATE INDEX IF NOT EXISTS idx_group_members_thread
ON group_members(account_id, thread_id, is_admin, display_name);
CREATE INDEX IF NOT EXISTS idx_group_pending_members_thread
ON group_pending_members(account_id, thread_id, updated_at_ms DESC);
"""

AI_V11_SCHEMA = (
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_media_account_media_unique
    ON media(account_id, media_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_conversation_settings (
        account_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        setting_key TEXT NOT NULL,
        value_json TEXT,
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, thread_id, setting_key),
        FOREIGN KEY (account_id, thread_id)
            REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_memories (
        memory_id TEXT NOT NULL,
        account_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        user_id TEXT,
        scope TEXT NOT NULL CHECK (scope IN ('thread', 'member')),
        memory_type TEXT NOT NULL,
        memory_key TEXT NOT NULL DEFAULT '',
        dedupe_key TEXT NOT NULL,
        content_ciphertext BLOB NOT NULL,
        confidence REAL NOT NULL DEFAULT 0.5 CHECK (confidence BETWEEN 0 AND 1),
        status TEXT NOT NULL DEFAULT 'active'
            CHECK (status IN ('active', 'superseded', 'ignored', 'deleted')),
        is_pinned INTEGER NOT NULL DEFAULT 0 CHECK (is_pinned IN (0, 1)),
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
        supersedes_memory_id TEXT,
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        expires_at_ms INTEGER,
        deleted_at_ms INTEGER,
        PRIMARY KEY (account_id, memory_id),
        UNIQUE (account_id, dedupe_key),
        FOREIGN KEY (account_id, thread_id)
            REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id, supersedes_memory_id)
            REFERENCES ai_memories(account_id, memory_id) ON DELETE SET NULL,
        CHECK (
            (scope = 'thread' AND user_id IS NULL)
            OR (scope = 'member' AND user_id IS NOT NULL AND user_id != '')
        )
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ai_memories_recall
    ON ai_memories(account_id, thread_id, user_id, status, updated_at_ms DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ai_memories_account_status
    ON ai_memories(account_id, status, updated_at_ms DESC)
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_ai_memories_detach_supersedes
    BEFORE DELETE ON ai_memories
    BEGIN
        UPDATE ai_memories
        SET supersedes_memory_id = NULL
        WHERE account_id = OLD.account_id AND supersedes_memory_id = OLD.memory_id;
    END
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_memory_sources (
        source_id TEXT NOT NULL,
        account_id TEXT NOT NULL,
        memory_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        start_offset INTEGER NOT NULL DEFAULT 0 CHECK (start_offset >= 0),
        end_offset INTEGER NOT NULL DEFAULT 0 CHECK (end_offset >= start_offset),
        evidence_ciphertext BLOB,
        created_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, source_id),
        UNIQUE (account_id, memory_id, message_id, start_offset, end_offset),
        FOREIGN KEY (account_id, memory_id)
            REFERENCES ai_memories(account_id, memory_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id, message_id)
            REFERENCES messages(account_id, message_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ai_memory_sources_message
    ON ai_memory_sources(account_id, message_id, memory_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_memory_progress (
        account_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        user_id TEXT NOT NULL DEFAULT '',
        last_message_id TEXT NOT NULL DEFAULT '',
        last_event_at_ms INTEGER NOT NULL DEFAULT 0,
        processed_count INTEGER NOT NULL DEFAULT 0 CHECK (processed_count >= 0),
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, thread_id, user_id),
        FOREIGN KEY (account_id, thread_id)
            REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_alert_rules (
        rule_id TEXT NOT NULL,
        account_id TEXT NOT NULL,
        thread_id TEXT,
        name TEXT NOT NULL DEFAULT '',
        rule_type TEXT NOT NULL,
        value_ciphertext BLOB NOT NULL,
        threshold REAL NOT NULL DEFAULT 0 CHECK (threshold >= 0),
        channels_json TEXT NOT NULL DEFAULT '["in_app"]',
        is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
        priority INTEGER NOT NULL DEFAULT 0,
        cooldown_seconds INTEGER NOT NULL DEFAULT 0 CHECK (cooldown_seconds >= 0),
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, rule_id),
        FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id, thread_id)
            REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ai_alert_rules_scope
    ON ai_alert_rules(account_id, thread_id, is_enabled, priority DESC, rule_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_alert_outbox (
        alert_id TEXT NOT NULL,
        account_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        rule_id TEXT,
        category TEXT NOT NULL DEFAULT 'important',
        title TEXT NOT NULL DEFAULT '',
        body TEXT NOT NULL DEFAULT '',
        severity TEXT NOT NULL DEFAULT 'normal',
        attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        next_retry_at_ms INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '',
        is_read INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
        is_dismissed INTEGER NOT NULL DEFAULT 0 CHECK (is_dismissed IN (0, 1)),
        delivered_at_ms INTEGER,
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, alert_id),
        UNIQUE (account_id, message_id),
        FOREIGN KEY (account_id, thread_id)
            REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id, message_id)
            REFERENCES messages(account_id, message_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id, rule_id)
            REFERENCES ai_alert_rules(account_id, rule_id) ON DELETE SET NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ai_alert_outbox_pending
    ON ai_alert_outbox(account_id, delivered_at_ms, is_dismissed, next_retry_at_ms, created_at_ms)
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_ai_alert_rules_detach_outbox
    BEFORE DELETE ON ai_alert_rules
    BEGIN
        UPDATE ai_alert_outbox
        SET rule_id = NULL
        WHERE account_id = OLD.account_id AND rule_id = OLD.rule_id;
    END
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_jobs (
        job_id TEXT NOT NULL,
        account_id TEXT NOT NULL,
        job_type TEXT NOT NULL,
        dedupe_key TEXT NOT NULL DEFAULT '',
        payload_json TEXT NOT NULL DEFAULT '{}',
        state TEXT NOT NULL DEFAULT 'pending'
            CHECK (state IN ('pending', 'running', 'completed', 'failed', 'cancelled')),
        attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
        lease_owner TEXT NOT NULL DEFAULT '',
        lease_expires_at_ms INTEGER NOT NULL DEFAULT 0,
        next_retry_at_ms INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '',
        result_json TEXT,
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        started_at_ms INTEGER,
        completed_at_ms INTEGER,
        PRIMARY KEY (account_id, job_id),
        FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_jobs_dedupe
    ON ai_jobs(account_id, job_type, dedupe_key) WHERE dedupe_key != ''
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ai_jobs_queue
    ON ai_jobs(account_id, state, next_retry_at_ms, lease_expires_at_ms, created_at_ms)
    """,
    """
    CREATE TABLE IF NOT EXISTS media_understanding (
        account_id TEXT NOT NULL,
        media_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        extractor_version TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending', 'processing', 'completed', 'failed', 'skipped')),
        caption TEXT NOT NULL DEFAULT '',
        language TEXT NOT NULL DEFAULT '',
        page_count INTEGER NOT NULL DEFAULT 0 CHECK (page_count >= 0),
        content_hash TEXT NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        next_retry_at_ms INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '',
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        completed_at_ms INTEGER,
        PRIMARY KEY (account_id, media_id),
        UNIQUE (account_id, media_id, sha256, extractor_version),
        FOREIGN KEY (account_id, media_id)
            REFERENCES media(account_id, media_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id, message_id)
            REFERENCES messages(account_id, message_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id, thread_id)
            REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_media_understanding_queue
    ON media_understanding(account_id, status, next_retry_at_ms, updated_at_ms)
    """,
    """
    CREATE TABLE IF NOT EXISTS media_understanding_pages (
        account_id TEXT NOT NULL,
        media_id TEXT NOT NULL,
        page_number INTEGER NOT NULL CHECK (page_number >= 1),
        text TEXT NOT NULL DEFAULT '',
        language TEXT NOT NULL DEFAULT '',
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, media_id, page_number),
        FOREIGN KEY (account_id, media_id)
            REFERENCES media_understanding(account_id, media_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS search_documents (
        document_id TEXT NOT NULL,
        account_id TEXT NOT NULL,
        source_type TEXT NOT NULL CHECK (source_type IN ('message', 'media')),
        source_id TEXT NOT NULL,
        message_id TEXT,
        media_id TEXT,
        thread_id TEXT NOT NULL,
        sender_id TEXT NOT NULL DEFAULT '',
        sender_name TEXT NOT NULL DEFAULT '',
        locator TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        text TEXT NOT NULL DEFAULT '',
        search_text TEXT NOT NULL DEFAULT '',
        content_hash TEXT NOT NULL DEFAULT '',
        is_hidden INTEGER NOT NULL DEFAULT 0 CHECK (is_hidden IN (0, 1)),
        is_archived INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
        is_recalled INTEGER NOT NULL DEFAULT 0 CHECK (is_recalled IN (0, 1)),
        event_at_ms INTEGER NOT NULL DEFAULT 0,
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, document_id),
        UNIQUE (account_id, source_type, source_id),
        FOREIGN KEY (account_id, thread_id)
            REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id, message_id)
            REFERENCES messages(account_id, message_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id, media_id)
            REFERENCES media(account_id, media_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_search_documents_scope
    ON search_documents(account_id, thread_id, is_hidden, is_archived, is_recalled, event_at_ms DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_search_documents_sender
    ON search_documents(account_id, sender_id, event_at_ms DESC)
    """,
)

AI_V12_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS ai_member_profiles (
        account_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        display_name TEXT NOT NULL DEFAULT '',
        profile_ciphertext BLOB NOT NULL,
        confidence REAL NOT NULL DEFAULT 0.5 CHECK (confidence BETWEEN 0 AND 1),
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted')),
        is_pinned INTEGER NOT NULL DEFAULT 0 CHECK (is_pinned IN (0, 1)),
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        deleted_at_ms INTEGER,
        PRIMARY KEY (account_id, user_id),
        FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ai_member_profiles_status
    ON ai_member_profiles(account_id, status, updated_at_ms DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_context_summaries (
        account_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        summary_ciphertext BLOB NOT NULL,
        coverage_message_id TEXT NOT NULL DEFAULT '',
        coverage_event_at_ms INTEGER NOT NULL DEFAULT 0,
        coverage_received_at_ms INTEGER NOT NULL DEFAULT 0,
        source_count INTEGER NOT NULL DEFAULT 0 CHECK (source_count >= 0),
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, thread_id),
        FOREIGN KEY (account_id, thread_id)
            REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
    )
    """,
)

AI_V14_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS ai_weakness_photos (
        account_id TEXT NOT NULL,
        photo_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        target_user_id TEXT NOT NULL DEFAULT '',
        target_name TEXT NOT NULL DEFAULT '',
        uploader_user_id TEXT NOT NULL DEFAULT '',
        uploader_name TEXT NOT NULL DEFAULT '',
        media_id TEXT NOT NULL,
        source_message_id TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        weakness_note TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted')),
        used_count INTEGER NOT NULL DEFAULT 0 CHECK (used_count >= 0),
        last_used_at_ms INTEGER NOT NULL DEFAULT 0,
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, photo_id),
        FOREIGN KEY (account_id, thread_id)
            REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ai_weakness_photos_lookup
    ON ai_weakness_photos(account_id, status, thread_id, target_user_id, updated_at_ms DESC)
    """,
)

# Semantic retrieval is deliberately opt-in. This DDL is not executed by the
# normal v12 migration or when a fresh database is created.
OPTIONAL_SEARCH_EMBEDDINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS search_embeddings (
    account_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    model_name TEXT NOT NULL,
    embedding BLOB NOT NULL,
    dimensions INTEGER NOT NULL CHECK (dimensions > 0),
    created_at_ms INTEGER NOT NULL,
    PRIMARY KEY (account_id, document_id, model_name),
    FOREIGN KEY (account_id, document_id)
        REFERENCES search_documents(account_id, document_id) ON DELETE CASCADE
)
"""

SEARCH_FTS_SCHEMA = (
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS search_documents_fts USING fts5(
        account_id UNINDEXED,
        document_id UNINDEXED,
        search_text,
        content='search_documents',
        content_rowid='rowid'
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_search_documents_fts_insert
    AFTER INSERT ON search_documents
    BEGIN
        INSERT INTO search_documents_fts(rowid, account_id, document_id, search_text)
        VALUES (new.rowid, new.account_id, new.document_id, new.search_text);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_search_documents_fts_delete
    AFTER DELETE ON search_documents
    BEGIN
        INSERT INTO search_documents_fts(
            search_documents_fts, rowid, account_id, document_id, search_text
        ) VALUES (
            'delete', old.rowid, old.account_id, old.document_id, old.search_text
        );
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_search_documents_fts_update
    AFTER UPDATE OF account_id, document_id, search_text ON search_documents
    BEGIN
        INSERT INTO search_documents_fts(
            search_documents_fts, rowid, account_id, document_id, search_text
        ) VALUES (
            'delete', old.rowid, old.account_id, old.document_id, old.search_text
        );
        INSERT INTO search_documents_fts(rowid, account_id, document_id, search_text)
        VALUES (new.rowid, new.account_id, new.document_id, new.search_text);
    END
    """,
)

AI_V15_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS user_personas (
        account_id TEXT NOT NULL DEFAULT '',
        user_id TEXT NOT NULL,
        display_name TEXT NOT NULL DEFAULT '',
        persona_json TEXT NOT NULL DEFAULT '{}',
        affection_score INTEGER NOT NULL DEFAULT 50 CHECK (affection_score BETWEEN 0 AND 100),
        interaction_count INTEGER NOT NULL DEFAULT 0 CHECK (interaction_count >= 0),
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (account_id, user_id),
        FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_user_personas_updated
    ON user_personas(account_id, updated_at DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS episodic_memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id TEXT NOT NULL DEFAULT '',
        room_id TEXT NOT NULL,
        involved_user_ids TEXT NOT NULL DEFAULT '[]',
        keywords TEXT NOT NULL,
        summary TEXT NOT NULL,
        importance INTEGER NOT NULL DEFAULT 1 CHECK (importance BETWEEN 1 AND 5),
        event_at_ms INTEGER NOT NULL DEFAULT 0,
        is_pinned INTEGER NOT NULL DEFAULT 0 CHECK (is_pinned IN (0, 1)),
        recall_count INTEGER NOT NULL DEFAULT 0 CHECK (recall_count >= 0),
        last_recalled_at_ms INTEGER NOT NULL DEFAULT 0,
        is_compressed INTEGER NOT NULL DEFAULT 0 CHECK (is_compressed IN (0, 1)),
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_episodic_memories_room
    ON episodic_memories(account_id, room_id, importance DESC, id DESC)
    """,
)

AI_V16_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS episodic_memory_vectors (
        account_id TEXT NOT NULL DEFAULT '',
        memory_id INTEGER NOT NULL,
        dims INTEGER NOT NULL DEFAULT 256 CHECK (dims > 0),
        vector BLOB NOT NULL,
        updated_at_ms INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (account_id, memory_id),
        FOREIGN KEY (memory_id) REFERENCES episodic_memories(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_episodic_memory_vectors_account
    ON episodic_memory_vectors(account_id, updated_at_ms DESC)
    """,
)

AI_V17_SCHEMA = (
    """
    CREATE INDEX IF NOT EXISTS idx_episodic_memories_score
    ON episodic_memories(account_id, room_id, importance_score DESC, id DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_episodic_memories_decay
    ON episodic_memories(account_id, importance_score ASC, id ASC)
    """,
)

AI_V18_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS face_clusters (
        cluster_id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id TEXT NOT NULL,
        label TEXT NOT NULL,
        user_id TEXT NOT NULL DEFAULT '',
        display_name TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'unknown' CHECK (status IN ('unknown', 'auto-confirmed', 'manual')),
        centroid BLOB NOT NULL,
        dimensions INTEGER NOT NULL CHECK (dimensions > 0),
        sample_count INTEGER NOT NULL DEFAULT 0 CHECK (sample_count >= 0),
        model_version TEXT NOT NULL,
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        last_seen_at_ms INTEGER NOT NULL DEFAULT 0,
        UNIQUE (account_id, label),
        FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_face_clusters_identity
    ON face_clusters(account_id, status, user_id, updated_at_ms DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS face_observations (
        observation_id TEXT PRIMARY KEY,
        cluster_id INTEGER NOT NULL,
        account_id TEXT NOT NULL,
        thread_id TEXT NOT NULL DEFAULT '',
        message_id TEXT NOT NULL DEFAULT '',
        media_id TEXT NOT NULL DEFAULT '',
        face_index INTEGER NOT NULL CHECK (face_index >= 0),
        embedding BLOB NOT NULL,
        dimensions INTEGER NOT NULL CHECK (dimensions > 0),
        crop_relative_path TEXT NOT NULL DEFAULT '',
        bbox_json TEXT NOT NULL DEFAULT '[]',
        model_version TEXT NOT NULL,
        sender_id TEXT NOT NULL DEFAULT '',
        sender_name TEXT NOT NULL DEFAULT '',
        created_at_ms INTEGER NOT NULL,
        UNIQUE (account_id, media_id, face_index, model_version),
        FOREIGN KEY (cluster_id) REFERENCES face_clusters(cluster_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_face_observations_cluster
    ON face_observations(account_id, cluster_id, created_at_ms DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_face_observations_message
    ON face_observations(account_id, message_id, media_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS face_image_analyses (
        account_id TEXT NOT NULL,
        media_id TEXT NOT NULL,
        model_version TEXT NOT NULL,
        status TEXT NOT NULL,
        face_count INTEGER NOT NULL DEFAULT 0 CHECK (face_count >= 0),
        last_error TEXT NOT NULL DEFAULT '',
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        PRIMARY KEY (account_id, media_id, model_version),
        FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS face_identity_suggestions (
        suggestion_id TEXT PRIMARY KEY,
        cluster_id INTEGER NOT NULL,
        account_id TEXT NOT NULL,
        proposed_user_id TEXT NOT NULL DEFAULT '',
        proposed_display_name TEXT NOT NULL DEFAULT '',
        evidence_message_id TEXT NOT NULL DEFAULT '',
        evidence_text TEXT NOT NULL DEFAULT '',
        rule_version TEXT NOT NULL,
        confidence REAL NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'auto-accepted', 'accepted', 'rejected', 'conflict')),
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        resolved_at_ms INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (cluster_id) REFERENCES face_clusters(cluster_id) ON DELETE CASCADE,
        FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_face_suggestions_cluster
    ON face_identity_suggestions(account_id, status, cluster_id, created_at_ms DESC)
    """,
)

MEMORIES_FTS_SCHEMA = (
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
        keywords,
        summary,
        content='episodic_memories',
        content_rowid='id'
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_episodic_memories_fts_insert
    AFTER INSERT ON episodic_memories
    BEGIN
        INSERT INTO memories_fts(rowid, keywords, summary)
        VALUES (new.id, new.keywords, new.summary);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_episodic_memories_fts_delete
    AFTER DELETE ON episodic_memories
    BEGIN
        INSERT INTO memories_fts(memories_fts, rowid, keywords, summary)
        VALUES ('delete', old.id, old.keywords, old.summary);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_episodic_memories_fts_update
    AFTER UPDATE OF keywords, summary ON episodic_memories
    BEGIN
        INSERT INTO memories_fts(memories_fts, rowid, keywords, summary)
        VALUES ('delete', old.id, old.keywords, old.summary);
        INSERT INTO memories_fts(rowid, keywords, summary)
        VALUES (new.id, new.keywords, new.summary);
    END
    """,
)

MIGRATE_V1_TO_V2 = """
CREATE TABLE IF NOT EXISTS thread_directory (
    account_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'user',
    name TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    member_count INTEGER NOT NULL DEFAULT 0,
    member_avatars_json TEXT NOT NULL DEFAULT '[]',
    admin_ids_json TEXT NOT NULL DEFAULT '[]',
    purpose TEXT NOT NULL DEFAULT '',
    roles_json TEXT NOT NULL DEFAULT '[]',
    updated_at_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, thread_id),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS profiles (
    account_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    updated_at_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, user_id),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS avatar_cache (
    url TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL DEFAULT '',
    relative_path TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at_ms INTEGER NOT NULL DEFAULT 0,
    updated_at_ms INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS message_reactions (
    account_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    icon TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (account_id, message_id, actor_id, icon),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_reactions_msg ON message_reactions(account_id, message_id);
CREATE INDEX IF NOT EXISTS idx_avatar_queue ON avatar_cache(state, next_retry_at_ms);
"""


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _stable_id(*parts: Any) -> str:
    payload = json.dumps(parts, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(payload).hexdigest()


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _bounded_limit(value: Any, default: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        parsed = default
    return max(1, min(parsed, maximum))


def _required_text(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"Thiếu {field}")
    return text


def _fold_search_text(value: str) -> str:
    return fold_search_text(value)


def _fts_match_query(value: str) -> str:
    # Only quoted tokens reach MATCH; FTS operators supplied by a user remain
    # ordinary text. Folding also makes Vietnamese tone marks and the base
    # letters đ/ơ/ư optional for local lexical search.
    tokens = re.findall(r"[^\W_]+", _fold_search_text(value), flags=re.UNICODE)
    return " AND ".join('"' + token.replace('"', '""') + '"' for token in tokens)


def _safe_relative_media_path(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Đường dẫn media cục bộ không hợp lệ")
    path = value
    parts = path.split("/")
    if (
        not path
        or path != path.strip()
        or "\\" in path
        or "\x00" in path
        or PurePosixPath(path).is_absolute()
        or bool(PureWindowsPath(path).drive)
        or any(part in {"", ".", ".."} for part in parts)
        or PurePosixPath(path).as_posix() != path
    ):
        raise ValueError("Đường dẫn media cục bộ không hợp lệ")
    return path


def _safe_custom_sticker_blob_path(sha256: Any, relative_path: Any) -> tuple[str, str]:
    if (
        not isinstance(sha256, str)
        or not sha256
        or sha256 != sha256.strip()
        or sha256 in {".", ".."}
        or any(char in sha256 for char in "/\\\x00:")
        or bool(PureWindowsPath(sha256).drive)
    ):
        raise ValueError("SHA-256 sticker không hợp lệ")
    path = _safe_relative_media_path(relative_path)
    expected = (PurePosixPath("stickers") / "blobs" / sha256[:2] / sha256).as_posix()
    if path != expected:
        raise ValueError("Đường dẫn blob sticker không hợp lệ")
    return sha256, path


def _coerce_flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _normalize_emotion(value: Any) -> str:
    return " ".join(str(value or "").split())[:60]


def _sticker_int(value: Any, field: str, *, default: int | None, minimum: int = 0) -> int | None:
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Trường {field} của sticker không hợp lệ") from exc
    if parsed < minimum:
        raise ValueError(f"Trường {field} của sticker không hợp lệ")
    return parsed


class Storage:
    def __init__(self, database: Path, data_key: bytes, paths: AppPaths | None = None):
        database = Path(database)
        database.parent.mkdir(parents=True, exist_ok=True)
        self.database = database
        self.data_key = data_key
        self.paths = paths
        self._aesgcm = AESGCM(data_key)
        self._lock = threading.RLock()
        self._read_lock = threading.RLock()
        self._cache_lock = threading.Lock()
        self._write_seq = 0
        self._media_write_seq = 0
        self._summary_cache: dict[tuple[str, int, int], dict[str, int]] = {}
        self._unread_cache: dict[tuple[str, int, int], int] = {}
        self._conv_cache: OrderedDict[tuple[Any, ...], list[dict[str, Any]]] = OrderedDict()
        self._thread_rev: dict[str, int] = {}
        self._thread_version_observed_write_seq = 0
        self._thread_version_observed_data_version = 0
        self._thread_version_external_rev = 0

        self.connection = self._open_conn(database, read_only=False)
        self._fts5_available = self._sqlite_has_fts5(self.connection)
        version = self.connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self.connection.executescript(SCHEMA)
            for statement in AI_V11_SCHEMA:
                self.connection.execute(statement)
            for statement in AI_V12_SCHEMA:
                self.connection.execute(statement)
            for statement in AI_V14_SCHEMA:
                self.connection.execute(statement)
            for statement in AI_V15_SCHEMA:
                self.connection.execute(statement)
            for statement in AI_V16_SCHEMA:
                self.connection.execute(statement)
            self._ensure_episodic_scoring_columns_locked()
            for statement in AI_V17_SCHEMA:
                self.connection.execute(statement)
            for statement in AI_V18_SCHEMA:
                self.connection.execute(statement)
            self._create_search_fts_schema_locked()
            self._create_memories_fts_schema_locked()
            self.connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        else:
            if version == 1:
                self._migrate_v1_to_v2()
                version = 2
            if version == 2:
                self._migrate_v2_to_v3()
                version = 3
            if version == 3:
                self._migrate_v3_to_v4()
                version = 4
            if version == 4:
                self._migrate_v4_to_v5()
                version = 5
            if version == 5:
                self._migrate_v5_to_v6()
                version = 6
            if version == 6:
                self._migrate_v6_to_v7()
                version = 7
            if version == 7:
                self._migrate_v7_to_v8()
                version = 8
            if version == 8:
                self._migrate_v8_to_v9()
                version = 9
            if version == 9:
                self._migrate_v9_to_v10()
                version = 10
            if version == 10:
                self._migrate_v10_to_v11()
                version = 11
            if version == 11:
                self._migrate_v11_to_v12()
                version = 12
            if version == 12:
                self._migrate_v12_to_v13()
                version = 13
            if version == 13:
                self._migrate_v13_to_v14()
                version = 14
            if version == 14:
                self._migrate_v14_to_v15()
                version = 15
            if version == 15:
                self._migrate_v15_to_v16()
                version = 16
            if version == 16:
                self._migrate_v16_to_v17()
                version = 17
            if version == 17:
                self._migrate_v17_to_v18()
                version = SCHEMA_VERSION
            if version != SCHEMA_VERSION:
                raise RuntimeError(f"Phiên bản database Notistalker không được hỗ trợ: {version}")
        self.connection.executescript(EXTRA_INDEXES)
        self._ensure_episodic_event_at_column()
        self.search_fts_available = self._search_fts_ready_locked()
        self.memories_fts_available = self._memories_fts_ready_locked()

        self._has_dedicated_reader = str(database) != ":memory:"
        if self._has_dedicated_reader:
            self._read_conn = self._open_conn(database, read_only=True)
        else:
            # SQLite in-memory databases are private to one connection. Sharing the
            # write lock prevents concurrent use of that connection by readers.
            self._read_conn = self.connection
            self._read_lock = self._lock
        self._thread_version_observed_data_version = int(
            self._read_conn.execute("PRAGMA data_version").fetchone()[0]
        )
        for account in self.list_accounts():
            self.recover_expired_ai_job_leases(str(account["account_id"]))

    @staticmethod
    def _sqlite_has_fts5(conn: sqlite3.Connection) -> bool:
        try:
            conn.execute("CREATE VIRTUAL TABLE temp.__notistalker_fts_probe USING fts5(value)")
            conn.execute("DROP TABLE temp.__notistalker_fts_probe")
            return True
        except sqlite3.OperationalError:
            return False

    def _create_search_fts_schema_locked(self) -> None:
        if not self._fts5_available:
            return
        for statement in SEARCH_FTS_SCHEMA:
            self.connection.execute(statement)

    def _create_memories_fts_schema_locked(self) -> None:
        if not self._fts5_available:
            return
        for statement in MEMORIES_FTS_SCHEMA:
            self.connection.execute(statement)

    def _memories_fts_ready_locked(self) -> bool:
        if not self._fts5_available:
            return False
        row = self.connection.execute(
            """
            SELECT COUNT(*) FROM sqlite_master
            WHERE (type = 'table' AND name = 'memories_fts')
               OR (type = 'trigger' AND name IN (
                   'trg_episodic_memories_fts_insert',
                   'trg_episodic_memories_fts_delete',
                   'trg_episodic_memories_fts_update'
               ))
            """
        ).fetchone()
        return int(row[0]) == 4

    def _search_fts_ready_locked(self) -> bool:
        if not self._fts5_available:
            return False
        row = self.connection.execute(
            """
            SELECT COUNT(*) FROM sqlite_master
            WHERE (type = 'table' AND name = 'search_documents_fts')
               OR (type = 'trigger' AND name IN (
                   'trg_search_documents_fts_insert',
                   'trg_search_documents_fts_delete',
                   'trg_search_documents_fts_update'
               ))
            """
        ).fetchone()
        return int(row[0]) == 4

    @staticmethod
    def _open_conn(database: Path, *, read_only: bool) -> sqlite3.Connection:
        conn = sqlite3.connect(database, check_same_thread=False, isolation_level=None, timeout=5)
        conn.row_factory = sqlite3.Row
        if read_only:
            conn.execute("PRAGMA query_only=ON")
        else:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA wal_autocheckpoint=1000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA cache_size=-32768")
        conn.execute("PRAGMA mmap_size=134217728")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _encrypt_json(self, value: Any, aad: bytes) -> bytes:
        plaintext = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
        nonce = secrets.token_bytes(12)
        return nonce + self._aesgcm.encrypt(nonce, plaintext, aad)

    def _decrypt_json(self, payload: bytes, aad: bytes) -> Any:
        if len(payload) < 13:
            raise ValueError("Dữ liệu mã hóa không hợp lệ")
        return json.loads(self._aesgcm.decrypt(payload[:12], payload[12:], aad).decode())

    def _observe_internal_data_version(self) -> None:
        """Keep our own commits out of the externally visible DB revision."""
        with self._read_lock:
            data_version = int(self._read_conn.execute("PRAGMA data_version").fetchone()[0])
        with self._cache_lock:
            self._thread_version_observed_write_seq = self._write_seq
            self._thread_version_observed_data_version = data_version

    def _bump_write(self, thread_id: str | None = None) -> None:
        with self._cache_lock:
            self._write_seq += 1
            if thread_id:
                self._thread_rev[thread_id] = self._thread_rev.get(thread_id, 0) + 1
        self._observe_internal_data_version()

    def _bump_media_write(self) -> None:
        with self._cache_lock:
            self._media_write_seq += 1
        self._observe_internal_data_version()

    def _db_version_token(self) -> tuple[int, int]:
        # The caller holds _read_lock. data_version also observes commits made
        # directly through self.connection or by another SQLite connection.
        data_version = int(self._read_conn.execute("PRAGMA data_version").fetchone()[0])
        with self._cache_lock:
            if data_version != self._thread_version_observed_data_version:
                if self._write_seq == self._thread_version_observed_write_seq:
                    self._thread_version_external_rev = data_version
                self._thread_version_observed_write_seq = self._write_seq
                self._thread_version_observed_data_version = data_version
            return (self._write_seq, self._thread_version_external_rev)

    def data_version(self) -> tuple[int, int]:
        with self._read_lock:
            return self._db_version_token()

    def thread_version(self, thread_id: str) -> tuple[int, int, int]:
        """Return a per-thread revision without global write noise.

        The historical three-item shape is retained for callers that treat the
        value as an opaque token. Internal writes only bump the affected
        thread(s). Media-only commits update the observed SQLite baseline, while
        a direct SQL commit is still observed when no internal write happened
        between checks, so external writers cannot leave pages stale.
        """
        with self._read_lock:
            _write_seq, external_rev = self._db_version_token()
        with self._cache_lock:
            thread_rev = self._thread_rev.get(thread_id, 0)
        return (thread_rev, external_rev, thread_rev)

    def _migrate_v1_to_v2(self) -> None:
        alter_statements = [
            ("accounts", "avatar_url", "TEXT NOT NULL DEFAULT ''"),
            ("accounts", "avatar_path", "TEXT NOT NULL DEFAULT ''"),
            ("conversations", "avatar_url", "TEXT NOT NULL DEFAULT ''"),
            ("conversations", "avatar_path", "TEXT NOT NULL DEFAULT ''"),
            ("conversations", "member_count", "INTEGER NOT NULL DEFAULT 0"),
            ("conversations", "member_avatars_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("conversations", "admin_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("messages", "sender_avatar_url", "TEXT NOT NULL DEFAULT ''"),
            ("messages", "mentions_json", "TEXT NOT NULL DEFAULT '[]'"),
        ]
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            for table, column, ddl in alter_statements:
                cols = {row[1] for row in self.connection.execute(f"PRAGMA table_info({table})").fetchall()}
                if column not in cols:
                    self.connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            for statement in MIGRATE_V1_TO_V2.split(";"):
                sql = statement.strip()
                if sql:
                    self.connection.execute(sql)
            self.connection.execute("PRAGMA user_version=2")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v2_to_v3(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            cols = {row[1] for row in self.connection.execute("PRAGMA table_info(messages)").fetchall()}
            if "is_read" not in cols:
                self.connection.execute("ALTER TABLE messages ADD COLUMN is_read INTEGER NOT NULL DEFAULT 1")
            if "read_at_ms" not in cols:
                self.connection.execute("ALTER TABLE messages ADD COLUMN read_at_ms INTEGER")
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_unread ON messages(account_id, is_read, thread_id)"
            )
            self.connection.execute("PRAGMA user_version=3")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v3_to_v4(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            cols = {row[1] for row in self.connection.execute("PRAGMA table_info(conversations)").fetchall()}
            for column in ("message_count", "recalled_count", "unread_count"):
                if column not in cols:
                    self.connection.execute(
                        f"ALTER TABLE conversations ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0"
                    )
            for statement in COUNTER_TRIGGERS:
                self.connection.execute(statement)
            self.connection.execute(
                """
                UPDATE conversations
                SET message_count = COALESCE((
                        SELECT COUNT(*) FROM messages
                        WHERE messages.account_id = conversations.account_id
                            AND messages.thread_id = conversations.thread_id
                    ), 0),
                    recalled_count = COALESCE((
                        SELECT SUM(CASE WHEN messages.is_recalled = 1 THEN 1 ELSE 0 END) FROM messages
                        WHERE messages.account_id = conversations.account_id
                            AND messages.thread_id = conversations.thread_id
                    ), 0),
                    unread_count = COALESCE((
                        SELECT SUM(CASE WHEN messages.is_read = 0 THEN 1 ELSE 0 END) FROM messages
                        WHERE messages.account_id = conversations.account_id
                            AND messages.thread_id = conversations.thread_id
                    ), 0)
                """
            )
            self.connection.execute("PRAGMA user_version=4")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v4_to_v5(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            cols = {row[1] for row in self.connection.execute("PRAGMA table_info(messages)").fetchall()}
            additions = (
                ("is_self", "INTEGER NOT NULL DEFAULT 0"),
                ("direction", "TEXT NOT NULL DEFAULT 'incoming'"),
                ("cli_msg_id", "TEXT NOT NULL DEFAULT ''"),
                ("delivery_status", "TEXT NOT NULL DEFAULT 'received'"),
                ("client_request_id", "TEXT NOT NULL DEFAULT ''"),
            )
            for column, ddl in additions:
                if column not in cols:
                    self.connection.execute(f"ALTER TABLE messages ADD COLUMN {column} {ddl}")
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_cli_msg_id ON messages(account_id, cli_msg_id)"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_client_request_id ON messages(account_id, client_request_id)"
            )
            self.connection.execute("PRAGMA user_version=5")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v5_to_v6(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS custom_stickers (
                    sticker_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    mime TEXT NOT NULL DEFAULT '',
                    original_name TEXT NOT NULL DEFAULT '',
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    is_animated INTEGER NOT NULL DEFAULT 0,
                    frame_count INTEGER NOT NULL DEFAULT 1,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    loop_count INTEGER,
                    source_format TEXT NOT NULL DEFAULT '',
                    converter_version TEXT NOT NULL DEFAULT '',
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL,
                    UNIQUE (account_id, sha256),
                    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_custom_stickers_recent
                ON custom_stickers(account_id, created_at_ms DESC, sticker_id DESC)
                """
            )
            self.connection.execute("PRAGMA user_version=6")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v6_to_v7(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            cols = {row[1] for row in self.connection.execute("PRAGMA table_info(conversations)").fetchall()}
            if "ai_enabled" not in cols:
                self.connection.execute(
                    "ALTER TABLE conversations ADD COLUMN ai_enabled INTEGER NOT NULL DEFAULT 0"
                )
            self.connection.execute("PRAGMA user_version=7")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v7_to_v8(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS group_board_items (
                    account_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_ciphertext BLOB NOT NULL,
                    updated_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (account_id, thread_id, item_id),
                    FOREIGN KEY (account_id, thread_id) REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_group_board_items_thread
                ON group_board_items(account_id, thread_id, kind, updated_at_ms DESC)
                """
            )
            self.connection.execute("PRAGMA user_version=8")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v8_to_v9(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_states (
                    account_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    is_pinned INTEGER NOT NULL DEFAULT 0,
                    is_muted INTEGER NOT NULL DEFAULT 0,
                    mute_until_ms INTEGER,
                    mute_mode INTEGER,
                    is_hidden INTEGER NOT NULL DEFAULT 0,
                    is_archived INTEGER NOT NULL DEFAULT 0,
                    unread_marked INTEGER NOT NULL DEFAULT 0,
                    labels_json TEXT NOT NULL DEFAULT '[]',
                    mute_metadata_json TEXT NOT NULL DEFAULT '{}',
                    updated_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (account_id, thread_id),
                    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
                )
                """
            )
            self.connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_conversation_states_flags
                ON conversation_states(account_id, is_pinned, is_muted, is_hidden, is_archived)
                """
            )
            self.connection.execute("PRAGMA user_version=9")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v9_to_v10(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            columns = {row[1] for row in self.connection.execute("PRAGMA table_info(thread_directory)").fetchall()}
            if "purpose" not in columns:
                self.connection.execute("ALTER TABLE thread_directory ADD COLUMN purpose TEXT NOT NULL DEFAULT ''")
            if "roles_json" not in columns:
                self.connection.execute("ALTER TABLE thread_directory ADD COLUMN roles_json TEXT NOT NULL DEFAULT '[]'")
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS group_members (
                    account_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    zalo_name TEXT NOT NULL DEFAULT '',
                    avatar_url TEXT NOT NULL DEFAULT '',
                    alias TEXT NOT NULL DEFAULT '',
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    account_status INTEGER NOT NULL DEFAULT 0,
                    user_type INTEGER NOT NULL DEFAULT 0,
                    updated_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (account_id, thread_id, user_id),
                    FOREIGN KEY (account_id, thread_id) REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
                )
                """
            )
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS group_pending_members (
                    account_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    avatar_url TEXT NOT NULL DEFAULT '',
                    updated_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (account_id, thread_id, user_id),
                    FOREIGN KEY (account_id, thread_id) REFERENCES conversations(account_id, thread_id) ON DELETE CASCADE
                )
                """
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_group_members_thread ON group_members(account_id, thread_id, is_admin, display_name)"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_group_pending_members_thread ON group_pending_members(account_id, thread_id, updated_at_ms DESC)"
            )
            self.connection.execute("PRAGMA user_version=10")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v10_to_v11(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in AI_V11_SCHEMA:
                self.connection.execute(statement)
            self._create_search_fts_schema_locked()
            self.connection.execute("PRAGMA user_version=11")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v11_to_v12(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in AI_V12_SCHEMA:
                self.connection.execute(statement)
            self.connection.execute("PRAGMA user_version=12")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v12_to_v13(self) -> None:
        """Add the AI sticker columns to the existing custom sticker library."""
        additions = (
            ("source", "TEXT NOT NULL DEFAULT 'custom'"),
            ("zalo_id", "INTEGER"),
            ("zalo_cate_id", "INTEGER"),
            ("zalo_type", "INTEGER"),
            ("emotion", "TEXT NOT NULL DEFAULT ''"),
            ("ai_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("ai_last_used_ms", "INTEGER NOT NULL DEFAULT 0"),
        )
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            cols = {row[1] for row in self.connection.execute("PRAGMA table_info(custom_stickers)").fetchall()}
            for column, ddl in additions:
                if column not in cols:
                    self.connection.execute(f"ALTER TABLE custom_stickers ADD COLUMN {column} {ddl}")
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_custom_stickers_ai "
                "ON custom_stickers(account_id, ai_enabled, emotion)"
            )
            self.connection.execute("PRAGMA user_version=13")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v13_to_v14(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in AI_V14_SCHEMA:
                self.connection.execute(statement)
            self.connection.execute("PRAGMA user_version=14")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _ensure_episodic_event_at_column(self) -> None:
        """Thêm cột event_at_ms cho DB tạo từ bản cũ (idempotent, không đổi user_version)."""
        try:
            columns = {
                str(row[1])
                for row in self.connection.execute("PRAGMA table_info(episodic_memories)").fetchall()
            }
        except sqlite3.Error:
            return
        if not columns or "event_at_ms" in columns:
            return
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                self.connection.execute(
                    "ALTER TABLE episodic_memories ADD COLUMN event_at_ms INTEGER NOT NULL DEFAULT 0"
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise

    def _migrate_v14_to_v15(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in AI_V15_SCHEMA:
                self.connection.execute(statement)
            self._create_memories_fts_schema_locked()
            self.connection.execute("PRAGMA user_version=15")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v15_to_v16(self) -> None:
        """Thêm metadata truy hồi + bảng vector BLOB cho ký ức sự kiện, giữ nguyên dữ liệu/FTS."""
        additions = (
            # DB tạo ở bản v15 cũ chưa có event_at_ms (chỉ có trong DDL mới),
            # phải thêm trước khi backfill mốc thời gian bên dưới.
            ("event_at_ms", "INTEGER NOT NULL DEFAULT 0"),
            ("is_pinned", "INTEGER NOT NULL DEFAULT 0"),
            ("recall_count", "INTEGER NOT NULL DEFAULT 0"),
            ("last_recalled_at_ms", "INTEGER NOT NULL DEFAULT 0"),
            ("is_compressed", "INTEGER NOT NULL DEFAULT 0"),
        )
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            try:
                columns = {
                    str(row[1])
                    for row in self.connection.execute("PRAGMA table_info(episodic_memories)").fetchall()
                }
            except sqlite3.Error:
                columns = set()
            if columns:
                for column, ddl in additions:
                    if column not in columns:
                        self.connection.execute(
                            f"ALTER TABLE episodic_memories ADD COLUMN {column} {ddl}"
                        )
                # Backfill ngay mốc thời gian cho ký ức cũ để trọng số suy giảm chính xác.
                self.connection.execute(
                    """
                    UPDATE episodic_memories
                    SET event_at_ms = CAST(strftime('%s', created_at) AS INTEGER) * 1000
                    WHERE (event_at_ms IS NULL OR event_at_ms = 0)
                      AND created_at IS NOT NULL
                    """
                )
            for statement in AI_V16_SCHEMA:
                self.connection.execute(statement)
            self.connection.execute("PRAGMA user_version=16")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _ensure_episodic_scoring_columns_locked(self) -> None:
        """Thêm các cột chấm điểm/suy giảm cho bảng ký ức (idempotent)."""
        try:
            columns = {
                str(row[1])
                for row in self.connection.execute("PRAGMA table_info(episodic_memories)").fetchall()
            }
        except sqlite3.Error:
            return
        if not columns:
            return
        for column, ddl in EPISODIC_SCORING_COLUMNS:
            if column not in columns:
                self.connection.execute(
                    f"ALTER TABLE episodic_memories ADD COLUMN {column} {ddl}"
                )

    def _backfill_episodic_scoring_locked(self) -> None:
        """Gán điểm ban đầu cho ký ức cũ để chúng suy giảm và được dọn dần."""
        self.connection.execute(
            """
            UPDATE episodic_memories
            SET importance_score = MIN(1.0, MAX(0.05, importance / 5.0)),
                decay_half_life_days = 45.0
            WHERE importance_score IS NULL OR importance_score <= 0
            """
        )

    def _migrate_v16_to_v17(self) -> None:
        """Thêm điểm quan trọng/cảm xúc + bán thời gian quên cho ký ức sự kiện."""
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self._ensure_episodic_scoring_columns_locked()
            self._backfill_episodic_scoring_locked()
            for statement in AI_V17_SCHEMA:
                self.connection.execute(statement)
            self.connection.execute("PRAGMA user_version=17")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def _migrate_v17_to_v18(self) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in AI_V18_SCHEMA:
                self.connection.execute(statement)
            self.connection.execute("PRAGMA user_version=18")
            self.connection.execute("COMMIT")
        except Exception:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def get_ai_conversation_settings(self, account_id: str, thread_id: str) -> dict[str, Any]:
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT setting_key, value_json FROM ai_conversation_settings
                WHERE account_id = ? AND thread_id = ?
                ORDER BY setting_key
                """,
                (account_id, thread_id),
            ).fetchall()
        settings: dict[str, Any] = {}
        for row in rows:
            if row["value_json"] is None:
                settings[str(row["setting_key"])] = None
                continue
            try:
                settings[str(row["setting_key"])] = json.loads(row["value_json"])
            except (TypeError, ValueError):
                settings[str(row["setting_key"])] = None
        return settings

    def set_ai_conversation_settings(
        self,
        account_id: str,
        thread_id: str,
        values: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(values, dict):
            raise ValueError("Cài đặt AI theo hội thoại không hợp lệ")
        now = _now_ms()
        prepared: list[tuple[str, str | None]] = []
        for raw_key, value in values.items():
            key = _required_text(raw_key, "khóa cài đặt AI")
            if len(key) > 128 or "\x00" in key:
                raise ValueError("Khóa cài đặt AI không hợp lệ")
            encoded = None if value is None else json.dumps(
                value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            )
            prepared.append((key, encoded))
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                conversation = self.connection.execute(
                    "SELECT 1 FROM conversations WHERE account_id = ? AND thread_id = ?",
                    (account_id, thread_id),
                ).fetchone()
                if conversation is None:
                    raise ValueError("Không tìm thấy hội thoại")
                for key, encoded in prepared:
                    self.connection.execute(
                        """
                        INSERT INTO ai_conversation_settings(
                            account_id, thread_id, setting_key, value_json, updated_at_ms
                        ) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(account_id, thread_id, setting_key) DO UPDATE SET
                            value_json = excluded.value_json,
                            updated_at_ms = excluded.updated_at_ms
                        """,
                        (account_id, thread_id, key, encoded, now),
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if prepared:
                self._bump_write(thread_id)
        return self.get_ai_conversation_settings(account_id, thread_id)

    def reset_ai_conversation_settings(
        self,
        account_id: str,
        thread_id: str,
        keys: list[str] | None = None,
    ) -> int:
        selected: list[str] | None = None
        if keys is not None:
            selected = [_required_text(key, "khóa cài đặt AI") for key in keys]
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                if selected is None:
                    cursor = self.connection.execute(
                        "DELETE FROM ai_conversation_settings WHERE account_id = ? AND thread_id = ?",
                        (account_id, thread_id),
                    )
                else:
                    changed = 0
                    # Delete each caller-provided key separately so no key ever
                    # becomes SQL syntax.
                    for key in selected:
                        cursor = self.connection.execute(
                            """
                            DELETE FROM ai_conversation_settings
                            WHERE account_id = ? AND thread_id = ? AND setting_key = ?
                            """,
                            (account_id, thread_id, key),
                        )
                        changed += int(cursor.rowcount)
                if selected is None:
                    changed = int(cursor.rowcount)
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if changed:
                self._bump_write(thread_id)
        return changed

    @staticmethod
    def _ai_memory_aad(account_id: str, thread_id: str, memory_id: str) -> bytes:
        return f"{account_id}:{thread_id}:memory:{memory_id}".encode()

    @staticmethod
    def _ai_memory_source_aad(
        account_id: str,
        thread_id: str,
        memory_id: str,
        source_id: str,
    ) -> bytes:
        return f"{account_id}:{thread_id}:memory:{memory_id}:source:{source_id}".encode()

    def _decode_ai_memory(
        self,
        row: sqlite3.Row | dict[str, Any],
        *,
        include_sources: bool = False,
    ) -> dict[str, Any]:
        memory = dict(row)
        account_id = str(memory["account_id"])
        memory_id = str(memory["memory_id"])
        if memory.get("status") == "deleted":
            memory["content"] = None
        else:
            memory["content"] = self._decrypt_json(
                memory["content_ciphertext"],
                self._ai_memory_aad(account_id, str(memory["thread_id"]), memory_id),
            )
        memory.pop("content_ciphertext", None)
        if include_sources:
            memory["sources"] = self.list_ai_memory_sources(account_id, memory_id)
        return memory

    def _decode_ai_memory_source(
        self,
        row: sqlite3.Row | dict[str, Any],
        thread_id: str,
    ) -> dict[str, Any]:
        source = dict(row)
        source_id = str(source["source_id"])
        if source.get("evidence_ciphertext"):
            source["evidence"] = self._decrypt_json(
                source["evidence_ciphertext"],
                self._ai_memory_source_aad(
                    str(source["account_id"]), thread_id, str(source["memory_id"]), source_id
                ),
            )
        else:
            source["evidence"] = None
        source.pop("evidence_ciphertext", None)
        source.pop("thread_id", None)
        return source

    def upsert_ai_memory(self, account_id: str, item: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(item, dict):
            raise ValueError("Ký ức AI không hợp lệ")
        thread_id = _required_text(item.get("thread_id") or item.get("threadId"), "thread_id")
        raw_user_id = item.get("user_id", item.get("userId"))
        user_id = None if raw_user_id in (None, "") else _required_text(raw_user_id, "user_id")
        scope = str(item.get("scope") or ("member" if user_id else "thread"))
        if scope not in {"thread", "member"} or (scope == "thread") != (user_id is None):
            raise ValueError("Phạm vi ký ức AI không hợp lệ")
        memory_type = _required_text(item.get("memory_type") or item.get("memoryType"), "loại ký ức")
        memory_key = str(item.get("memory_key") or item.get("memoryKey") or "")
        if "content" not in item:
            raise ValueError("Thiếu nội dung ký ức")
        content = item["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Nội dung ký ức AI không hợp lệ")
        try:
            confidence = float(item.get("confidence", 0.5))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Độ tin cậy ký ức không hợp lệ") from exc
        if not 0 <= confidence <= 1:
            raise ValueError("Độ tin cậy ký ức không hợp lệ")
        status = str(item.get("status") or "active")
        if status not in {"active", "superseded", "ignored"}:
            raise ValueError("Trạng thái ký ức AI không hợp lệ")
        dedupe_key = str(
            item.get("dedupe_key") or item.get("dedupeKey")
            or _stable_id(account_id, thread_id, user_id, memory_type, memory_key, content)
        )
        memory_id = str(
            item.get("memory_id") or item.get("memoryId")
            or _stable_id(account_id, thread_id, user_id, memory_type, memory_key, content)
        )
        if not memory_id:
            raise ValueError("Thiếu memory_id")
        supersedes = item.get("supersedes_memory_id") or item.get("supersedesMemoryId")
        supersedes = None if supersedes in (None, "") else str(supersedes)
        now = _now_ms()
        expires_at = item.get("expires_at_ms", item.get("expiresAtMs"))
        expires_at = None if expires_at in (None, "") else int(expires_at)
        pinned = 1 if item.get("is_pinned", item.get("isPinned", False)) else 0
        aad = self._ai_memory_aad(account_id, thread_id, memory_id)
        ciphertext = self._encrypt_json(content, aad)

        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                conversation = self.connection.execute(
                    "SELECT 1 FROM conversations WHERE account_id = ? AND thread_id = ?",
                    (account_id, thread_id),
                ).fetchone()
                if conversation is None:
                    raise ValueError("Không tìm thấy hội thoại")
                row = self.connection.execute(
                    "SELECT * FROM ai_memories WHERE account_id = ? AND memory_id = ?",
                    (account_id, memory_id),
                ).fetchone()
                dedupe_row = self.connection.execute(
                    "SELECT * FROM ai_memories WHERE account_id = ? AND dedupe_key = ?",
                    (account_id, dedupe_key),
                ).fetchone()
                if dedupe_row is not None and str(dedupe_row["memory_id"]) != memory_id:
                    raise ValueError("Ký ức trùng lặp thuộc memory_id khác")
                existing = row if row is not None else dedupe_row
                if existing is not None and (
                    str(existing["thread_id"]) != thread_id
                    or existing["user_id"] != user_id
                    or str(existing["scope"]) != scope
                ):
                    raise ValueError("Không thể chuyển phạm vi của ký ức đã có")
                if supersedes is not None:
                    superseded = self.connection.execute(
                        """
                        SELECT thread_id FROM ai_memories
                        WHERE account_id = ? AND memory_id = ?
                        """,
                        (account_id, supersedes),
                    ).fetchone()
                    if superseded is None or str(superseded["thread_id"]) != thread_id:
                        raise ValueError("Ký ức được thay thế không hợp lệ")
                if existing is not None:
                    if existing["status"] == "deleted":
                        self.connection.execute("COMMIT")
                        return self._decode_ai_memory(existing, include_sources=True)
                    decoded = self._decode_ai_memory(existing)
                    if (
                        decoded["content"] == content
                        and decoded["memory_type"] == memory_type
                        and decoded["memory_key"] == memory_key
                        and float(decoded["confidence"]) == confidence
                        and decoded["status"] == status
                        and int(decoded["is_pinned"]) == pinned
                        and decoded["expires_at_ms"] == expires_at
                        and decoded["supersedes_memory_id"] == supersedes
                    ):
                        self.connection.execute("COMMIT")
                        return self._decode_ai_memory(existing, include_sources=True)
                    self.connection.execute(
                        """
                        UPDATE ai_memories SET
                            thread_id = ?, user_id = ?, scope = ?, memory_type = ?, memory_key = ?,
                            dedupe_key = ?, content_ciphertext = ?, confidence = ?, status = ?,
                            is_pinned = ?, revision = revision + 1, supersedes_memory_id = ?,
                            updated_at_ms = ?, expires_at_ms = ?, deleted_at_ms = NULL
                        WHERE account_id = ? AND memory_id = ?
                        """,
                        (
                            thread_id, user_id, scope, memory_type, memory_key, dedupe_key,
                            ciphertext, confidence, status, pinned, supersedes, now, expires_at,
                            account_id, memory_id,
                        ),
                    )
                else:
                    self.connection.execute(
                        """
                        INSERT INTO ai_memories(
                            memory_id, account_id, thread_id, user_id, scope, memory_type,
                            memory_key, dedupe_key, content_ciphertext, confidence, status,
                            is_pinned, revision, supersedes_memory_id, created_at_ms,
                            updated_at_ms, expires_at_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                        """,
                        (
                            memory_id, account_id, thread_id, user_id, scope, memory_type,
                            memory_key, dedupe_key, ciphertext, confidence, status, pinned,
                            supersedes, now, now, expires_at,
                        ),
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write(thread_id)
        return self.get_ai_memory(account_id, memory_id, include_deleted=True) or {}

    save_ai_memory = upsert_ai_memory

    def get_ai_memory(
        self,
        account_id: str,
        memory_id: str,
        *,
        include_deleted: bool = False,
        include_sources: bool = True,
    ) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT m.*, (
                    SELECT COUNT(*) FROM ai_memory_sources s
                    WHERE s.account_id = m.account_id AND s.memory_id = m.memory_id
                ) AS source_count
                FROM ai_memories m
                WHERE m.account_id = ? AND m.memory_id = ?
                  AND (? = 1 OR m.status != 'deleted')
                """,
                (account_id, memory_id, 1 if include_deleted else 0),
            ).fetchone()
            if row is None:
                return None
            return self._decode_ai_memory(row, include_sources=include_sources)

    def list_ai_memories(
        self,
        account_id: str,
        *,
        thread_id: str | None = None,
        user_id: str | None = None,
        scope: str | None = None,
        status: str | None = "active",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if scope not in {None, "thread", "member"}:
            raise ValueError("Phạm vi ký ức AI không hợp lệ")
        where = ["m.account_id = ?"]
        params: list[Any] = [account_id]
        if thread_id is not None:
            where.append("m.thread_id = ?")
            params.append(thread_id)
        if user_id is not None:
            where.append("m.user_id = ?")
            params.append(user_id)
        if scope == "thread":
            where.append("m.user_id IS NULL")
        elif scope == "member":
            where.append("m.user_id IS NOT NULL")
        if status is not None:
            if status not in {"active", "superseded", "ignored", "deleted"}:
                raise ValueError("Trạng thái ký ức AI không hợp lệ")
            where.append("m.status = ?")
            params.append(status)
        params.append(_bounded_limit(limit, 200, 1000))
        with self._read_lock:
            rows = self._read_conn.execute(
                f"""
                SELECT m.*, (
                    SELECT COUNT(*) FROM ai_memory_sources s
                    WHERE s.account_id = m.account_id AND s.memory_id = m.memory_id
                ) AS source_count
                FROM ai_memories m
                WHERE {' AND '.join(where)}
                ORDER BY m.is_pinned DESC, m.updated_at_ms DESC, m.memory_id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._decode_ai_memory(row) for row in rows]

    def update_ai_memory(
        self,
        account_id: str,
        memory_id: str,
        updates: dict[str, Any],
        *,
        expected_revision: int | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(updates, dict):
            raise ValueError("Cập nhật ký ức AI không hợp lệ")
        allowed = {
            "content", "memory_type", "memory_key", "confidence", "status",
            "is_pinned", "expires_at_ms", "supersedes_memory_id",
        }
        unknown = set(updates) - allowed
        if unknown:
            raise ValueError("Trường cập nhật ký ức AI không hợp lệ")
        now = _now_ms()
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = self.connection.execute(
                    "SELECT * FROM ai_memories WHERE account_id = ? AND memory_id = ?",
                    (account_id, memory_id),
                ).fetchone()
                if row is None or row["status"] == "deleted":
                    self.connection.execute("COMMIT")
                    return None
                if expected_revision is not None and int(row["revision"]) != int(expected_revision):
                    raise ValueError("Ký ức AI đã thay đổi ở phiên bản khác")
                raw_supersedes = updates.get("supersedes_memory_id")
                if raw_supersedes not in (None, ""):
                    superseded = self.connection.execute(
                        """
                        SELECT thread_id FROM ai_memories
                        WHERE account_id = ? AND memory_id = ?
                        """,
                        (account_id, str(raw_supersedes)),
                    ).fetchone()
                    if superseded is None or str(superseded["thread_id"]) != str(row["thread_id"]):
                        raise ValueError("Ký ức được thay thế không hợp lệ")
                values: dict[str, Any] = {}
                if "content" in updates:
                    content = updates["content"]
                    if not isinstance(content, str) or not content.strip():
                        raise ValueError("Nội dung ký ức AI không hợp lệ")
                    values["content_ciphertext"] = self._encrypt_json(
                        content,
                        self._ai_memory_aad(account_id, str(row["thread_id"]), memory_id),
                    )
                if "memory_type" in updates:
                    values["memory_type"] = _required_text(updates["memory_type"], "loại ký ức")
                if "memory_key" in updates:
                    values["memory_key"] = str(updates["memory_key"] or "")
                if "confidence" in updates:
                    try:
                        confidence = float(updates["confidence"])
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise ValueError("Độ tin cậy ký ức không hợp lệ") from exc
                    if not 0 <= confidence <= 1:
                        raise ValueError("Độ tin cậy ký ức không hợp lệ")
                    values["confidence"] = confidence
                if "status" in updates:
                    status = str(updates["status"])
                    if status not in {"active", "superseded", "ignored"}:
                        raise ValueError("Trạng thái ký ức AI không hợp lệ")
                    values["status"] = status
                if "is_pinned" in updates:
                    values["is_pinned"] = 1 if updates["is_pinned"] else 0
                if "expires_at_ms" in updates:
                    raw_expiry = updates["expires_at_ms"]
                    values["expires_at_ms"] = None if raw_expiry in (None, "") else int(raw_expiry)
                if "supersedes_memory_id" in updates:
                    raw_supersedes = updates["supersedes_memory_id"]
                    values["supersedes_memory_id"] = (
                        None if raw_supersedes in (None, "") else str(raw_supersedes)
                    )
                if values:
                    assignments = ", ".join(f"{name} = ?" for name in values)
                    self.connection.execute(
                        f"""
                        UPDATE ai_memories SET {assignments}, revision = revision + 1, updated_at_ms = ?
                        WHERE account_id = ? AND memory_id = ?
                        """,
                        (*values.values(), now, account_id, memory_id),
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if values:
                self._bump_write(str(row["thread_id"]))
        return self.get_ai_memory(account_id, memory_id) if values else self._decode_ai_memory(row)

    def delete_ai_memory(self, account_id: str, memory_id: str) -> bool:
        now = _now_ms()
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = self.connection.execute(
                    "SELECT * FROM ai_memories WHERE account_id = ? AND memory_id = ?",
                    (account_id, memory_id),
                ).fetchone()
                if row is None or row["status"] == "deleted":
                    self.connection.execute("COMMIT")
                    return False
                self.connection.execute(
                    """
                    UPDATE ai_memories
                    SET status = 'deleted', is_pinned = 0, revision = revision + 1,
                        content_ciphertext = ?, deleted_at_ms = ?, updated_at_ms = ?
                    WHERE account_id = ? AND memory_id = ?
                    """,
                    (
                        self._encrypt_json(
                            "", self._ai_memory_aad(account_id, str(row["thread_id"]), memory_id)
                        ),
                        now, now, account_id, memory_id,
                    ),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write(str(row["thread_id"]))
        return True

    tombstone_ai_memory = delete_ai_memory

    def link_ai_memory_source(
        self,
        account_id: str,
        memory_id: str,
        source: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(source, dict):
            raise ValueError("Nguồn ký ức AI không hợp lệ")
        message_id = _required_text(source.get("message_id") or source.get("messageId"), "message_id")
        try:
            start_offset = int(source.get("start_offset", source.get("startOffset", 0)))
            end_offset = int(source.get("end_offset", source.get("endOffset", start_offset)))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Vị trí bằng chứng không hợp lệ") from exc
        if start_offset < 0 or end_offset < start_offset:
            raise ValueError("Vị trí bằng chứng không hợp lệ")
        evidence = source.get("evidence")
        source_id = str(
            source.get("source_id") or source.get("sourceId")
            or _stable_id(account_id, memory_id, message_id, start_offset, end_offset)
        )
        now = _now_ms()
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                memory = self.connection.execute(
                    "SELECT thread_id FROM ai_memories WHERE account_id = ? AND memory_id = ?",
                    (account_id, memory_id),
                ).fetchone()
                message = self.connection.execute(
                    "SELECT thread_id FROM messages WHERE account_id = ? AND message_id = ?",
                    (account_id, message_id),
                ).fetchone()
                if memory is None or message is None:
                    raise ValueError("Không tìm thấy ký ức hoặc tin nguồn")
                if str(memory["thread_id"]) != str(message["thread_id"]):
                    raise ValueError("Nguồn ký ức thuộc hội thoại khác")
                existing_source = self.connection.execute(
                    """
                    SELECT source_id FROM ai_memory_sources
                    WHERE account_id = ? AND memory_id = ? AND message_id = ?
                      AND start_offset = ? AND end_offset = ?
                    """,
                    (account_id, memory_id, message_id, start_offset, end_offset),
                ).fetchone()
                if existing_source is not None:
                    source_id = str(existing_source["source_id"])
                ciphertext = None
                if evidence is not None:
                    ciphertext = self._encrypt_json(
                        evidence,
                        self._ai_memory_source_aad(
                            account_id, str(memory["thread_id"]), memory_id, source_id
                        ),
                    )
                self.connection.execute(
                    """
                    INSERT INTO ai_memory_sources(
                        source_id, account_id, memory_id, message_id, start_offset,
                        end_offset, evidence_ciphertext, created_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, memory_id, message_id, start_offset, end_offset)
                    DO UPDATE SET evidence_ciphertext = excluded.evidence_ciphertext
                    """,
                    (
                        source_id, account_id, memory_id, message_id, start_offset,
                        end_offset, ciphertext, now,
                    ),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write(str(memory["thread_id"]))
        sources = self.list_ai_memory_sources(account_id, memory_id)
        return next(source_row for source_row in sources if source_row["source_id"] == source_id)

    def list_ai_memory_sources(self, account_id: str, memory_id: str) -> list[dict[str, Any]]:
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT s.*, m.thread_id
                FROM ai_memory_sources s
                JOIN ai_memories m
                  ON m.account_id = s.account_id AND m.memory_id = s.memory_id
                WHERE s.account_id = ? AND s.memory_id = ?
                ORDER BY s.created_at_ms, s.source_id
                """,
                (account_id, memory_id),
            ).fetchall()
        return [self._decode_ai_memory_source(row, str(row["thread_id"])) for row in rows]

    def unlink_ai_memory_source(self, account_id: str, memory_id: str, source_id: str) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                """
                DELETE FROM ai_memory_sources
                WHERE account_id = ? AND memory_id = ? AND source_id = ?
                """,
                (account_id, memory_id, source_id),
            )
            deleted = cursor.rowcount > 0
            if deleted:
                row = self.connection.execute(
                    "SELECT thread_id FROM ai_memories WHERE account_id = ? AND memory_id = ?",
                    (account_id, memory_id),
                ).fetchone()
                self._bump_write(str(row["thread_id"]) if row else None)
            return deleted

    def get_ai_memory_progress(
        self,
        account_id: str,
        thread_id: str,
        user_id: str | None = None,
    ) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT * FROM ai_memory_progress
                WHERE account_id = ? AND thread_id = ? AND user_id = ?
                """,
                (account_id, thread_id, user_id or ""),
            ).fetchone()
            return dict(row) if row else None

    def set_ai_memory_progress(
        self,
        account_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        last_message_id: str = "",
        last_event_at_ms: int = 0,
        processed_count: int = 0,
    ) -> dict[str, Any]:
        member_id = "" if user_id is None else _required_text(user_id, "user_id")
        last_message_id = str(last_message_id or "")
        last_event_at_ms = max(0, int(last_event_at_ms))
        processed_count = max(0, int(processed_count))
        now = _now_ms()
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                self.connection.execute(
                    """
                    INSERT INTO ai_memory_progress(
                        account_id, thread_id, user_id, last_message_id,
                        last_event_at_ms, processed_count, updated_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, thread_id, user_id) DO UPDATE SET
                        last_message_id = CASE
                            WHEN excluded.last_event_at_ms >= ai_memory_progress.last_event_at_ms
                            THEN excluded.last_message_id ELSE ai_memory_progress.last_message_id END,
                        last_event_at_ms = MAX(
                            ai_memory_progress.last_event_at_ms, excluded.last_event_at_ms
                        ),
                        processed_count = MAX(
                            ai_memory_progress.processed_count, excluded.processed_count
                        ),
                        updated_at_ms = excluded.updated_at_ms
                    """,
                    (
                        account_id, thread_id, member_id, last_message_id,
                        last_event_at_ms, processed_count, now,
                    ),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write(thread_id)
        return self.get_ai_memory_progress(account_id, thread_id, user_id) or {}

    def list_ai_memory_progress(
        self,
        account_id: str,
        thread_id: str | None = None,
    ) -> list[dict[str, Any]]:
        where = "account_id = ?"
        params: list[Any] = [account_id]
        if thread_id is not None:
            where += " AND thread_id = ?"
            params.append(thread_id)
        with self._read_lock:
            rows = self._read_conn.execute(
                f"SELECT * FROM ai_memory_progress WHERE {where} ORDER BY thread_id, user_id",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_ai_memory_progress(
        self,
        account_id: str,
        thread_id: str,
        user_id: str | None = None,
    ) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                """
                DELETE FROM ai_memory_progress
                WHERE account_id = ? AND thread_id = ? AND user_id = ?
                """,
                (account_id, thread_id, user_id or ""),
            )
            deleted = cursor.rowcount > 0
            if deleted:
                self._bump_write(thread_id)
            return deleted

    @staticmethod
    def _ai_member_profile_aad(account_id: str, user_id: str) -> bytes:
        return f"{account_id}:{user_id}:member-profile:v1".encode()

    def _decode_ai_member_profile(self, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        profile = dict(row)
        payload = self._decrypt_json(
            profile.pop("profile_ciphertext"),
            self._ai_member_profile_aad(str(profile["account_id"]), str(profile["user_id"])),
        )
        profile["summary"] = str(payload.get("summary") or "") if isinstance(payload, dict) else ""
        profile["summary_source"] = "user" if isinstance(payload, dict) and payload.get("summary_source") == "user" else "auto"
        suppressed = payload.get("suppressed_source_message_ids") if isinstance(payload, dict) else []
        profile["suppressed_source_message_ids"] = [str(item) for item in suppressed if str(item)][-500:] if isinstance(suppressed, list) else []
        traits = payload.get("traits") if isinstance(payload, dict) else []
        normalized_traits = []
        for trait in traits if isinstance(traits, list) else []:
            if not isinstance(trait, dict):
                continue
            item = dict(trait)
            if item.get("origin") not in {"ai", "user"}:
                item["origin"] = "legacy"
            normalized_traits.append(item)
        profile["traits"] = normalized_traits
        profile["psych_state"] = str(payload.get("psych_state") or "") if isinstance(payload, dict) else ""
        profile["social_note"] = str(payload.get("social_note") or "") if isinstance(payload, dict) else ""
        habits = payload.get("habits") if isinstance(payload, dict) else []
        profile["habits"] = [str(item)[:200] for item in habits if str(item).strip()][:12] if isinstance(habits, list) else []
        return profile

    def get_ai_member_profile(self, account_id: str, user_id: str, *, include_deleted: bool = False) -> dict[str, Any] | None:
        user_id = _required_text(user_id, "user_id")
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT * FROM ai_member_profiles
                WHERE account_id = ? AND user_id = ? AND (? = 1 OR status != 'deleted')
                """,
                (account_id, user_id, 1 if include_deleted else 0),
            ).fetchone()
        return self._decode_ai_member_profile(row) if row is not None else None

    def list_ai_member_profiles(
        self,
        account_id: str,
        *,
        status: str = "active",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if status not in {None, "active", "deleted"}:
            raise ValueError("Trạng thái hồ sơ thành viên không hợp lệ")
        where = "account_id = ?"
        params: list[Any] = [account_id]
        if status is not None:
            where += " AND status = ?"
            params.append(status)
        params.append(_bounded_limit(limit, 200, 1000))
        with self._read_lock:
            rows = self._read_conn.execute(
                f"SELECT * FROM ai_member_profiles WHERE {where} ORDER BY is_pinned DESC, updated_at_ms DESC, user_id LIMIT ?",
                params,
            ).fetchall()
        return [self._decode_ai_member_profile(row) for row in rows]

    def upsert_ai_member_profile(
        self,
        account_id: str,
        user_id: str,
        profile: dict[str, Any],
        *,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(profile, dict):
            raise ValueError("Hồ sơ thành viên không hợp lệ")
        user_id = _required_text(user_id, "user_id")
        display_name = str(profile.get("display_name") or profile.get("displayName") or "").strip()[:255]
        summary = str(profile.get("summary") or "").strip()
        if len(summary) > 2000:
            raise ValueError("Tóm tắt hồ sơ thành viên quá dài")
        raw_traits = profile.get("traits")
        if raw_traits is None:
            raw_traits = []
        if not isinstance(raw_traits, list) or len(raw_traits) > 50:
            raise ValueError("Danh sách đặc điểm thành viên không hợp lệ")
        traits: list[dict[str, Any]] = []
        for raw in raw_traits:
            if not isinstance(raw, dict):
                raise ValueError("Đặc điểm thành viên không hợp lệ")
            content = str(raw.get("content") or "").strip()
            label = str(raw.get("label") or content).strip()[:160]
            if not content or len(content) > 320:
                raise ValueError("Nội dung đặc điểm thành viên không hợp lệ")
            try:
                confidence = float(raw.get("confidence", 0.6))
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("Độ tin cậy đặc điểm không hợp lệ") from exc
            if not 0 <= confidence <= 1:
                raise ValueError("Độ tin cậy đặc điểm không hợp lệ")
            trait_status = str(raw.get("status") or "pending")
            if trait_status not in {"pending", "active", "ignored"}:
                raise ValueError("Trạng thái đặc điểm không hợp lệ")
            sources = raw.get("sources") if isinstance(raw.get("sources"), list) else []
            clean_sources = []
            for source in sources[:20]:
                if not isinstance(source, dict):
                    continue
                message_id = str(source.get("message_id") or source.get("messageId") or "").strip()
                thread_id = str(source.get("thread_id") or source.get("threadId") or "").strip()
                if message_id:
                    clean_sources.append({"message_id": message_id, "thread_id": thread_id})
            origin = str(raw.get("origin") or "legacy")
            if origin not in {"ai", "user"}:
                origin = "legacy"
            traits.append({
                "key": str(raw.get("key") or ""),
                "label": label,
                "content": content,
                "confidence": round(confidence, 3),
                "status": trait_status,
                "origin": origin,
                "sources": clean_sources,
            })
        raw_suppressed = profile.get("suppressed_source_message_ids", [])
        if raw_suppressed is None:
            raw_suppressed = []
        if not isinstance(raw_suppressed, list):
            raise ValueError("Danh sách nguồn bị bỏ qua không hợp lệ")
        suppressed = list(dict.fromkeys(str(item) for item in raw_suppressed if str(item)))[-500:]
        try:
            confidence = float(profile.get("confidence", 0.6))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Độ tin cậy hồ sơ không hợp lệ") from exc
        if not 0 <= confidence <= 1:
            raise ValueError("Độ tin cậy hồ sơ không hợp lệ")
        now = _now_ms()
        raw_habits = profile.get("habits") if isinstance(profile.get("habits"), list) else []
        habits = list(dict.fromkeys(str(item).strip()[:200] for item in raw_habits if str(item).strip()))[:12]
        ciphertext = self._encrypt_json(
            {
                "summary": summary,
                "summary_source": "user" if profile.get("summary_source") == "user" else "auto",
                "suppressed_source_message_ids": suppressed,
                "traits": traits,
                "psych_state": str(profile.get("psych_state") or "").strip()[:300],
                "social_note": str(profile.get("social_note") or "").strip()[:300],
                "habits": habits,
            },
            self._ai_member_profile_aad(account_id, user_id),
        )
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                account = self.connection.execute(
                    "SELECT 1 FROM accounts WHERE account_id = ?",
                    (account_id,),
                ).fetchone()
                if account is None:
                    raise ValueError("Không tìm thấy tài khoản")
                row = self.connection.execute(
                    "SELECT * FROM ai_member_profiles WHERE account_id = ? AND user_id = ?",
                    (account_id, user_id),
                ).fetchone()
                if row is not None:
                    if row["status"] == "deleted":
                        self.connection.execute("COMMIT")
                        return self._decode_ai_member_profile(row)
                    if expected_revision is not None and int(row["revision"]) != int(expected_revision):
                        raise ValueError("Hồ sơ thành viên đã thay đổi ở phiên bản khác")
                    self.connection.execute(
                        """
                        UPDATE ai_member_profiles SET
                            display_name = ?, profile_ciphertext = ?, confidence = ?, is_pinned = ?,
                            revision = revision + 1, updated_at_ms = ?
                        WHERE account_id = ? AND user_id = ?
                        """,
                        (
                            display_name or str(row["display_name"] or ""),
                            ciphertext,
                            confidence,
                            1 if profile.get("is_pinned", profile.get("isPinned", False)) else 0,
                            now,
                            account_id,
                            user_id,
                        ),
                    )
                else:
                    self.connection.execute(
                        """
                        INSERT INTO ai_member_profiles(
                            account_id, user_id, display_name, profile_ciphertext, confidence,
                            is_pinned, created_at_ms, updated_at_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            account_id,
                            user_id,
                            display_name,
                            ciphertext,
                            confidence,
                            1 if profile.get("is_pinned", profile.get("isPinned", False)) else 0,
                            now,
                            now,
                        ),
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
        return self.get_ai_member_profile(account_id, user_id, include_deleted=True) or {}

    def delete_ai_member_profile(self, account_id: str, user_id: str) -> bool:
        user_id = _required_text(user_id, "user_id")
        now = _now_ms()
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = self.connection.execute(
                    "SELECT * FROM ai_member_profiles WHERE account_id = ? AND user_id = ? AND status != 'deleted'",
                    (account_id, user_id),
                ).fetchone()
                if row is None:
                    self.connection.execute("COMMIT")
                    return False
                existing = self._decode_ai_member_profile(row)
                suppressed = [
                    str(item) for item in existing.get("suppressed_source_message_ids", [])
                    if str(item)
                ]
                for trait in existing.get("traits", []):
                    if not isinstance(trait, dict):
                        continue
                    suppressed.extend(
                        str(source.get("message_id") or "")
                        for source in trait.get("sources", [])
                        if isinstance(source, dict) and str(source.get("message_id") or "")
                    )
                suppressed = list(dict.fromkeys(suppressed))[-500:]
                self.connection.execute(
                    """
                    UPDATE ai_member_profiles
                    SET status = 'deleted', is_pinned = 0, revision = revision + 1,
                        profile_ciphertext = ?, deleted_at_ms = ?, updated_at_ms = ?
                    WHERE account_id = ? AND user_id = ? AND status != 'deleted'
                    """,
                    (
                        self._encrypt_json(
                            {"summary": "", "summary_source": "auto", "suppressed_source_message_ids": suppressed, "traits": []},
                            self._ai_member_profile_aad(account_id, user_id),
                        ),
                        now,
                        now,
                        account_id,
                        user_id,
                    ),
                )
                self.connection.execute(
                    """
                    UPDATE ai_weakness_photos
                    SET status = 'deleted', updated_at_ms = ?
                    WHERE account_id = ? AND target_user_id = ? AND status != 'deleted'
                    """,
                    (now, account_id, user_id),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
        return True

    def save_weakness_photo(self, account_id: str, item: dict[str, Any]) -> dict[str, Any]:
        thread_id = _required_text(item.get("thread_id") or item.get("threadId"), "thread_id")
        media_id = _required_text(item.get("media_id") or item.get("mediaId"), "media_id")
        target_user_id = str(item.get("target_user_id") or item.get("targetUserId") or "").strip()[:160]
        target_name = " ".join(str(item.get("target_name") or item.get("targetName") or "").split())[:160]
        uploader_user_id = str(item.get("uploader_user_id") or item.get("uploaderUserId") or "").strip()[:160]
        uploader_name = " ".join(str(item.get("uploader_name") or item.get("uploaderName") or "").split())[:160]
        source_message_id = str(item.get("source_message_id") or item.get("sourceMessageId") or "").strip()[:160]
        description = " ".join(str(item.get("description") or "").split())[:500]
        weakness_note = " ".join(str(item.get("weakness_note") or item.get("weaknessNote") or "").split())[:500]
        photo_id = str(
            item.get("photo_id") or item.get("photoId")
            or _stable_id("weakness-photo", account_id, thread_id, media_id)
        )
        now = _now_ms()
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self.connection.execute(
                    """
                    SELECT * FROM ai_weakness_photos
                    WHERE account_id = ? AND thread_id = ? AND media_id = ?
                    """,
                    (account_id, thread_id, media_id),
                ).fetchone()
                if existing is not None:
                    photo_id = str(existing["photo_id"])
                    if str(existing["status"]) == "deleted":
                        self.connection.execute("COMMIT")
                        return dict(existing)
                    self.connection.execute(
                        """
                        UPDATE ai_weakness_photos
                        SET target_user_id = COALESCE(NULLIF(?, ''), target_user_id),
                            target_name = COALESCE(NULLIF(?, ''), target_name),
                            uploader_user_id = COALESCE(NULLIF(?, ''), uploader_user_id),
                            uploader_name = COALESCE(NULLIF(?, ''), uploader_name),
                            source_message_id = COALESCE(NULLIF(?, ''), source_message_id),
                            description = COALESCE(NULLIF(?, ''), description),
                            weakness_note = COALESCE(NULLIF(?, ''), weakness_note),
                            updated_at_ms = ?
                        WHERE account_id = ? AND photo_id = ?
                        """,
                        (
                            target_user_id,
                            target_name,
                            uploader_user_id,
                            uploader_name,
                            source_message_id,
                            description,
                            weakness_note,
                            now,
                            account_id,
                            photo_id,
                        ),
                    )
                else:
                    self.connection.execute(
                        """
                        INSERT INTO ai_weakness_photos(
                            account_id, photo_id, thread_id, target_user_id, target_name,
                            uploader_user_id, uploader_name, media_id, source_message_id,
                            description, weakness_note, status, used_count, last_used_at_ms,
                            created_at_ms, updated_at_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, 0, ?, ?)
                        """,
                        (
                            account_id,
                            photo_id,
                            thread_id,
                            target_user_id,
                            target_name,
                            uploader_user_id,
                            uploader_name,
                            media_id,
                            source_message_id,
                            description,
                            weakness_note,
                            now,
                            now,
                        ),
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write()
        return self.get_weakness_photo(account_id, photo_id) or {}

    def get_weakness_photo(self, account_id: str, photo_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT wp.*, m.relative_path, m.sha256, m.declared_mime, m.detected_mime,
                       m.original_name, m.state AS media_state, m.size_bytes
                FROM ai_weakness_photos wp
                LEFT JOIN media m ON m.media_id = wp.media_id
                WHERE wp.account_id = ? AND wp.photo_id = ?
                """,
                (account_id, str(photo_id or "")),
            ).fetchone()
        return dict(row) if row is not None else None

    def list_weakness_photos(
        self,
        account_id: str,
        *,
        thread_id: str | None = None,
        target_user_id: str | None = None,
        status: str | None = "active",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        clauses = ["wp.account_id = ?"]
        params: list[Any] = [account_id]
        if status is not None:
            clauses.append("wp.status = ?")
            params.append(status)
        if thread_id:
            clauses.append("wp.thread_id = ?")
            params.append(thread_id)
        if target_user_id:
            clauses.append("wp.target_user_id = ?")
            params.append(target_user_id)
        params.append(limit)
        where = " AND ".join(clauses)
        with self._read_lock:
            rows = self._read_conn.execute(
                f"""
                SELECT wp.*, m.relative_path, m.sha256, m.declared_mime, m.detected_mime,
                       m.original_name, m.state AS media_state, m.size_bytes
                FROM ai_weakness_photos wp
                LEFT JOIN media m ON m.media_id = wp.media_id
                WHERE {where}
                ORDER BY wp.used_count ASC, wp.updated_at_ms DESC, wp.photo_id ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_weakness_photo_used(self, account_id: str, photo_id: str) -> None:
        now = _now_ms()
        with self._lock:
            self.connection.execute(
                """
                UPDATE ai_weakness_photos
                SET used_count = used_count + 1, last_used_at_ms = ?, updated_at_ms = ?
                WHERE account_id = ? AND photo_id = ? AND status = 'active'
                """,
                (now, now, account_id, str(photo_id or "")),
            )
            self._bump_write()

    def delete_weakness_photo(self, account_id: str, photo_id: str) -> bool:
        now = _now_ms()
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE ai_weakness_photos
                SET status = 'deleted', updated_at_ms = ?
                WHERE account_id = ? AND photo_id = ? AND status != 'deleted'
                """,
                (now, account_id, str(photo_id or "")),
            )
            deleted = cursor.rowcount > 0
            if deleted:
                self._bump_write()
        return deleted

    @staticmethod
    def _ai_context_summary_aad(account_id: str, thread_id: str) -> bytes:
        return f"{account_id}:{thread_id}:context-summary:v1".encode()

    def _decode_ai_context_summary(self, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        summary = dict(row)
        payload = self._decrypt_json(
            summary.pop("summary_ciphertext"),
            self._ai_context_summary_aad(str(summary["account_id"]), str(summary["thread_id"])),
        )
        summary["summary"] = str(payload.get("summary") or "") if isinstance(payload, dict) else ""
        source_ids = payload.get("source_message_ids") if isinstance(payload, dict) else []
        summary["source_message_ids"] = source_ids if isinstance(source_ids, list) else []
        return summary

    def get_ai_context_summary(self, account_id: str, thread_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT * FROM ai_context_summaries WHERE account_id = ? AND thread_id = ?",
                (account_id, thread_id),
            ).fetchone()
        return self._decode_ai_context_summary(row) if row is not None else None

    def upsert_ai_context_summary(
        self,
        account_id: str,
        thread_id: str,
        summary: str,
        *,
        source_message_ids: list[str],
        coverage_message_id: str,
        coverage_event_at_ms: int,
        coverage_received_at_ms: int,
    ) -> dict[str, Any]:
        thread_id = _required_text(thread_id, "thread_id")
        summary = str(summary or "").strip()
        if not summary or len(summary) > 6000:
            raise ValueError("Tóm tắt context không hợp lệ")
        source_ids = [str(item) for item in source_message_ids if str(item)][:500]
        now = _now_ms()
        ciphertext = self._encrypt_json(
            {"summary": summary, "source_message_ids": source_ids},
            self._ai_context_summary_aad(account_id, thread_id),
        )
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                conversation = self.connection.execute(
                    "SELECT 1 FROM conversations WHERE account_id = ? AND thread_id = ?",
                    (account_id, thread_id),
                ).fetchone()
                if conversation is None:
                    raise ValueError("Không tìm thấy hội thoại")
                self.connection.execute(
                    """
                    INSERT INTO ai_context_summaries(
                        account_id, thread_id, summary_ciphertext, coverage_message_id,
                        coverage_event_at_ms, coverage_received_at_ms, source_count,
                        revision, updated_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    ON CONFLICT(account_id, thread_id) DO UPDATE SET
                        summary_ciphertext = excluded.summary_ciphertext,
                        coverage_message_id = excluded.coverage_message_id,
                        coverage_event_at_ms = excluded.coverage_event_at_ms,
                        coverage_received_at_ms = excluded.coverage_received_at_ms,
                        source_count = excluded.source_count,
                        revision = ai_context_summaries.revision + 1,
                        updated_at_ms = excluded.updated_at_ms
                    """,
                    (
                        account_id,
                        thread_id,
                        ciphertext,
                        str(coverage_message_id or ""),
                        max(0, int(coverage_event_at_ms)),
                        max(0, int(coverage_received_at_ms)),
                        len(source_ids),
                        now,
                    ),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write(thread_id)
        return self.get_ai_context_summary(account_id, thread_id) or {}

    def delete_ai_context_summary(self, account_id: str, thread_id: str) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                "DELETE FROM ai_context_summaries WHERE account_id = ? AND thread_id = ?",
                (account_id, thread_id),
            )
            deleted = cursor.rowcount > 0
            if deleted:
                self._bump_write(thread_id)
            return deleted

    @staticmethod
    def _ai_alert_rule_aad(account_id: str, thread_id: str | None, rule_id: str) -> bytes:
        return f"{account_id}:{thread_id or ''}:alert-rule:{rule_id}".encode()

    def _decode_ai_alert_rule(self, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        rule = dict(row)
        rule["value"] = self._decrypt_json(
            rule["value_ciphertext"],
            self._ai_alert_rule_aad(
                str(rule["account_id"]),
                str(rule["thread_id"]) if rule["thread_id"] is not None else None,
                str(rule["rule_id"]),
            ),
        )
        rule.pop("value_ciphertext", None)
        try:
            rule["channels"] = json.loads(rule.pop("channels_json") or '["in_app"]')
        except (TypeError, ValueError):
            rule["channels"] = ["in_app"]
        return rule

    def upsert_ai_alert_rule(self, account_id: str, item: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(item, dict):
            raise ValueError("Luật cảnh báo AI không hợp lệ")
        raw_thread_id = item.get("thread_id", item.get("threadId"))
        thread_id = None if raw_thread_id in (None, "") else _required_text(raw_thread_id, "thread_id")
        rule_type = _required_text(item.get("rule_type") or item.get("ruleType"), "loại luật")
        if "value" not in item:
            raise ValueError("Thiếu giá trị luật cảnh báo")
        value = item["value"]
        try:
            threshold = float(item.get("threshold", 0))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Ngưỡng cảnh báo không hợp lệ") from exc
        if not threshold >= 0:
            raise ValueError("Ngưỡng cảnh báo không hợp lệ")
        channels = item.get("channels", ["in_app"])
        if not isinstance(channels, list) or any(not isinstance(channel, str) or not channel for channel in channels):
            raise ValueError("Kênh cảnh báo không hợp lệ")
        channels = list(dict.fromkeys(channels))
        if not channels or len(channels) > 32:
            raise ValueError("Kênh cảnh báo không hợp lệ")
        enabled = 1 if item.get("is_enabled", item.get("isEnabled", True)) else 0
        priority = int(item.get("priority", 0))
        cooldown = int(item.get("cooldown_seconds", item.get("cooldownSeconds", 0)))
        if cooldown < 0:
            raise ValueError("Thời gian giãn cảnh báo không hợp lệ")
        name = str(item.get("name") or "")
        rule_id = str(
            item.get("rule_id") or item.get("ruleId")
            or _stable_id(account_id, thread_id, rule_type, value)
        )
        now = _now_ms()
        ciphertext = self._encrypt_json(value, self._ai_alert_rule_aad(account_id, thread_id, rule_id))
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                if thread_id is not None:
                    conversation = self.connection.execute(
                        "SELECT 1 FROM conversations WHERE account_id = ? AND thread_id = ?",
                        (account_id, thread_id),
                    ).fetchone()
                    if conversation is None:
                        raise ValueError("Không tìm thấy hội thoại")
                row = self.connection.execute(
                    "SELECT * FROM ai_alert_rules WHERE account_id = ? AND rule_id = ?",
                    (account_id, rule_id),
                ).fetchone()
                if row is not None:
                    if row["thread_id"] != thread_id:
                        raise ValueError("Không thể chuyển phạm vi luật cảnh báo")
                    decoded = self._decode_ai_alert_rule(row)
                    if (
                        decoded["value"] == value
                        and decoded["name"] == name
                        and decoded["rule_type"] == rule_type
                        and float(decoded["threshold"]) == threshold
                        and decoded["channels"] == channels
                        and int(decoded["is_enabled"]) == enabled
                        and int(decoded["priority"]) == priority
                        and int(decoded["cooldown_seconds"]) == cooldown
                    ):
                        self.connection.execute("COMMIT")
                        return decoded
                    self.connection.execute(
                        """
                        UPDATE ai_alert_rules SET
                            name = ?, rule_type = ?, value_ciphertext = ?, threshold = ?,
                            channels_json = ?, is_enabled = ?, priority = ?,
                            cooldown_seconds = ?, updated_at_ms = ?
                        WHERE account_id = ? AND rule_id = ?
                        """,
                        (
                            name, rule_type, ciphertext, threshold,
                            json.dumps(channels, ensure_ascii=False), enabled, priority,
                            cooldown, now, account_id, rule_id,
                        ),
                    )
                else:
                    self.connection.execute(
                        """
                        INSERT INTO ai_alert_rules(
                            rule_id, account_id, thread_id, name, rule_type,
                            value_ciphertext, threshold, channels_json, is_enabled,
                            priority, cooldown_seconds, created_at_ms, updated_at_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rule_id, account_id, thread_id, name, rule_type,
                            ciphertext, threshold, json.dumps(channels, ensure_ascii=False),
                            enabled, priority, cooldown, now, now,
                        ),
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write(thread_id)
        return self.get_ai_alert_rule(account_id, rule_id) or {}

    save_ai_alert_rule = upsert_ai_alert_rule

    def get_ai_alert_rule(self, account_id: str, rule_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT * FROM ai_alert_rules WHERE account_id = ? AND rule_id = ?",
                (account_id, rule_id),
            ).fetchone()
            return self._decode_ai_alert_rule(row) if row else None

    def list_ai_alert_rules(
        self,
        account_id: str,
        thread_id: str | None = None,
        *,
        include_global: bool = True,
        enabled_only: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        where = ["account_id = ?"]
        params: list[Any] = [account_id]
        if thread_id is not None:
            if include_global:
                where.append("(thread_id = ? OR thread_id IS NULL)")
            else:
                where.append("thread_id = ?")
            params.append(thread_id)
        if enabled_only:
            where.append("is_enabled = 1")
        params.append(_bounded_limit(limit, 200, 1000))
        with self._read_lock:
            rows = self._read_conn.execute(
                f"""
                SELECT * FROM ai_alert_rules
                WHERE {' AND '.join(where)}
                ORDER BY priority DESC, updated_at_ms DESC, rule_id
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._decode_ai_alert_rule(row) for row in rows]

    def update_ai_alert_rule(
        self,
        account_id: str,
        rule_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not isinstance(updates, dict):
            raise ValueError("Cập nhật luật cảnh báo không hợp lệ")
        allowed = {
            "name", "rule_type", "value", "threshold", "channels", "is_enabled",
            "priority", "cooldown_seconds",
        }
        if set(updates) - allowed:
            raise ValueError("Trường cập nhật luật cảnh báo không hợp lệ")
        now = _now_ms()
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = self.connection.execute(
                    "SELECT * FROM ai_alert_rules WHERE account_id = ? AND rule_id = ?",
                    (account_id, rule_id),
                ).fetchone()
                if row is None:
                    self.connection.execute("COMMIT")
                    return None
                values: dict[str, Any] = {}
                if "name" in updates:
                    values["name"] = str(updates["name"] or "")
                if "rule_type" in updates:
                    values["rule_type"] = _required_text(updates["rule_type"], "loại luật")
                if "value" in updates:
                    values["value_ciphertext"] = self._encrypt_json(
                        updates["value"],
                        self._ai_alert_rule_aad(account_id, row["thread_id"], rule_id),
                    )
                if "threshold" in updates:
                    try:
                        threshold = float(updates["threshold"])
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise ValueError("Ngưỡng cảnh báo không hợp lệ") from exc
                    if not threshold >= 0:
                        raise ValueError("Ngưỡng cảnh báo không hợp lệ")
                    values["threshold"] = threshold
                if "channels" in updates:
                    channels = updates["channels"]
                    if not isinstance(channels, list) or any(
                        not isinstance(channel, str) or not channel for channel in channels
                    ):
                        raise ValueError("Kênh cảnh báo không hợp lệ")
                    channels = list(dict.fromkeys(channels))
                    if not channels or len(channels) > 32:
                        raise ValueError("Kênh cảnh báo không hợp lệ")
                    values["channels_json"] = json.dumps(channels, ensure_ascii=False)
                if "is_enabled" in updates:
                    values["is_enabled"] = 1 if updates["is_enabled"] else 0
                if "priority" in updates:
                    values["priority"] = int(updates["priority"])
                if "cooldown_seconds" in updates:
                    cooldown = int(updates["cooldown_seconds"])
                    if cooldown < 0:
                        raise ValueError("Thời gian giãn cảnh báo không hợp lệ")
                    values["cooldown_seconds"] = cooldown
                if values:
                    assignments = ", ".join(f"{name} = ?" for name in values)
                    self.connection.execute(
                        f"""
                        UPDATE ai_alert_rules
                        SET {assignments}, updated_at_ms = ?
                        WHERE account_id = ? AND rule_id = ?
                        """,
                        (*values.values(), now, account_id, rule_id),
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if values:
                self._bump_write(row["thread_id"])
        return self.get_ai_alert_rule(account_id, rule_id) if values else self._decode_ai_alert_rule(row)

    def delete_ai_alert_rule(self, account_id: str, rule_id: str) -> bool:
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = self.connection.execute(
                    "SELECT thread_id FROM ai_alert_rules WHERE account_id = ? AND rule_id = ?",
                    (account_id, rule_id),
                ).fetchone()
                if row is None:
                    self.connection.execute("COMMIT")
                    return False
                # A composite ON DELETE SET NULL would also clear the outbox's
                # required account_id. Detach explicitly to preserve history.
                self.connection.execute(
                    "UPDATE ai_alert_outbox SET rule_id = NULL, updated_at_ms = ? WHERE account_id = ? AND rule_id = ?",
                    (_now_ms(), account_id, rule_id),
                )
                self.connection.execute(
                    "DELETE FROM ai_alert_rules WHERE account_id = ? AND rule_id = ?",
                    (account_id, rule_id),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write(row["thread_id"])
            return True

    def enqueue_ai_alert(self, account_id: str, item: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(item, dict):
            raise ValueError("Cảnh báo AI không hợp lệ")
        message_id = _required_text(item.get("message_id") or item.get("messageId"), "message_id")
        rule_id = item.get("rule_id") or item.get("ruleId")
        rule_id = None if rule_id in (None, "") else str(rule_id)
        now = _now_ms()
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                message = self.connection.execute(
                    "SELECT thread_id FROM messages WHERE account_id = ? AND message_id = ?",
                    (account_id, message_id),
                ).fetchone()
                if message is None:
                    raise ValueError("Không tìm thấy tin nguồn")
                thread_id = str(message["thread_id"])
                existing = self.connection.execute(
                    "SELECT * FROM ai_alert_outbox WHERE account_id = ? AND message_id = ?",
                    (account_id, message_id),
                ).fetchone()
                if existing is not None:
                    self.connection.execute("COMMIT")
                    alert = dict(existing)
                    alert["enqueued"] = False
                    return alert
                if rule_id is not None:
                    rule = self.connection.execute(
                        "SELECT thread_id FROM ai_alert_rules WHERE account_id = ? AND rule_id = ?",
                        (account_id, rule_id),
                    ).fetchone()
                    if rule is None or (rule["thread_id"] is not None and rule["thread_id"] != thread_id):
                        raise ValueError("Luật cảnh báo không thuộc nguồn")
                alert_id = str(
                    item.get("alert_id") or item.get("alertId")
                    or _stable_id(account_id, message_id)
                )
                category = str(item.get("category") or "important")
                title = str(item.get("title") or "")
                body = str(item.get("body") or "")
                severity = str(item.get("severity") or "normal")
                self.connection.execute(
                    """
                    INSERT INTO ai_alert_outbox(
                        alert_id, account_id, thread_id, message_id, rule_id,
                        category, title, body, severity, created_at_ms, updated_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        alert_id, account_id, thread_id, message_id, rule_id,
                        category, title, body, severity, now, now,
                    ),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write(thread_id)
        row = self.connection.execute(
            "SELECT * FROM ai_alert_outbox WHERE account_id = ? AND alert_id = ?",
            (account_id, alert_id),
        ).fetchone()
        alert = dict(row)
        alert["enqueued"] = True
        return alert

    def list_ai_alerts(
        self,
        account_id: str,
        thread_id: str | None = None,
        *,
        unread_only: bool = False,
        include_dismissed: bool = False,
        pending_only: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        where = ["account_id = ?"]
        params: list[Any] = [account_id]
        if thread_id is not None:
            where.append("thread_id = ?")
            params.append(thread_id)
        if unread_only:
            where.append("is_read = 0")
        if not include_dismissed:
            where.append("is_dismissed = 0")
        if pending_only:
            where.extend(("delivered_at_ms IS NULL", "next_retry_at_ms <= ?"))
            params.append(_now_ms())
        params.append(_bounded_limit(limit, 200, 1000))
        with self._read_lock:
            rows = self._read_conn.execute(
                f"""
                SELECT * FROM ai_alert_outbox
                WHERE {' AND '.join(where)}
                ORDER BY created_at_ms DESC, alert_id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_ai_alert_read(self, account_id: str, alert_id: str, is_read: bool = True) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE ai_alert_outbox SET is_read = ?, updated_at_ms = ?
                WHERE account_id = ? AND alert_id = ? AND is_read != ?
                """,
                (1 if is_read else 0, _now_ms(), account_id, alert_id, 1 if is_read else 0),
            )
            changed = cursor.rowcount > 0
            if changed:
                self._bump_write()
            return changed

    def dismiss_ai_alert(self, account_id: str, alert_id: str, dismissed: bool = True) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE ai_alert_outbox SET is_dismissed = ?, updated_at_ms = ?
                WHERE account_id = ? AND alert_id = ? AND is_dismissed != ?
                """,
                (1 if dismissed else 0, _now_ms(), account_id, alert_id, 1 if dismissed else 0),
            )
            changed = cursor.rowcount > 0
            if changed:
                self._bump_write()
            return changed

    def retry_ai_alert(
        self,
        account_id: str,
        alert_id: str,
        retry_at_ms: int = 0,
    ) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE ai_alert_outbox
                SET delivered_at_ms = NULL, is_dismissed = 0, next_retry_at_ms = ?,
                    last_error = '', updated_at_ms = ?
                WHERE account_id = ? AND alert_id = ?
                """,
                (max(0, int(retry_at_ms)), _now_ms(), account_id, alert_id),
            )
            changed = cursor.rowcount > 0
            if changed:
                self._bump_write()
            return changed

    def mark_ai_alert_delivered(self, account_id: str, alert_id: str) -> bool:
        now = _now_ms()
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE ai_alert_outbox
                SET delivered_at_ms = ?, next_retry_at_ms = 0, last_error = '', updated_at_ms = ?
                WHERE account_id = ? AND alert_id = ? AND delivered_at_ms IS NULL
                """,
                (now, now, account_id, alert_id),
            )
            changed = cursor.rowcount > 0
            if changed:
                self._bump_write()
            return changed

    def fail_ai_alert(
        self,
        account_id: str,
        alert_id: str,
        error: str,
        retry_at_ms: int,
    ) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE ai_alert_outbox
                SET attempts = attempts + 1, next_retry_at_ms = ?, last_error = ?, updated_at_ms = ?
                WHERE account_id = ? AND alert_id = ? AND delivered_at_ms IS NULL
                """,
                (max(0, int(retry_at_ms)), str(error or ""), _now_ms(), account_id, alert_id),
            )
            changed = cursor.rowcount > 0
            if changed:
                self._bump_write()
            return changed

    def delete_ai_alert(self, account_id: str, alert_id: str) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                "DELETE FROM ai_alert_outbox WHERE account_id = ? AND alert_id = ?",
                (account_id, alert_id),
            )
            deleted = cursor.rowcount > 0
            if deleted:
                self._bump_write()
            return deleted

    @staticmethod
    def _decode_ai_job(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        job = dict(row)
        try:
            job["payload"] = json.loads(job.pop("payload_json") or "{}")
        except (TypeError, ValueError):
            job["payload"] = {}
        raw_result = job.pop("result_json", None)
        if raw_result is None:
            job["result"] = None
        else:
            try:
                job["result"] = json.loads(raw_result)
            except (TypeError, ValueError):
                job["result"] = None
        return job

    def enqueue_ai_job(self, account_id: str, item: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(item, dict):
            raise ValueError("Job AI không hợp lệ")
        job_type = _required_text(item.get("job_type") or item.get("jobType"), "loại job")
        dedupe_key = str(item.get("dedupe_key") or item.get("dedupeKey") or "")
        payload = item.get("payload", {})
        if not isinstance(payload, dict):
            raise ValueError("Payload job AI không hợp lệ")
        payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        if len(payload_json.encode()) > 65_536:
            raise ValueError("Payload job AI quá lớn")
        try:
            max_attempts = int(item.get("max_attempts", item.get("maxAttempts", 3)))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Số lần thử job không hợp lệ") from exc
        if max_attempts < 1:
            raise ValueError("Số lần thử job không hợp lệ")
        job_id = str(
            item.get("job_id") or item.get("jobId")
            or (_stable_id(account_id, job_type, dedupe_key) if dedupe_key else secrets.token_hex(16))
        )
        now = _now_ms()
        next_retry_at_ms = max(0, int(item.get("next_retry_at_ms", item.get("nextRetryAtMs", 0))))
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = None
                if dedupe_key:
                    row = self.connection.execute(
                        """
                        SELECT * FROM ai_jobs
                        WHERE account_id = ? AND job_type = ? AND dedupe_key = ?
                        """,
                        (account_id, job_type, dedupe_key),
                    ).fetchone()
                if row is None:
                    row = self.connection.execute(
                        "SELECT * FROM ai_jobs WHERE account_id = ? AND job_id = ?",
                        (account_id, job_id),
                    ).fetchone()
                if row is not None:
                    self.connection.execute("COMMIT")
                    job = self._decode_ai_job(row)
                    job["enqueued"] = False
                    return job
                self.connection.execute(
                    """
                    INSERT INTO ai_jobs(
                        job_id, account_id, job_type, dedupe_key, payload_json,
                        max_attempts, next_retry_at_ms, created_at_ms, updated_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job_id, account_id, job_type, dedupe_key, payload_json,
                        max_attempts, next_retry_at_ms, now, now,
                    ),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write()
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT * FROM ai_jobs WHERE account_id = ? AND job_id = ?",
                (account_id, job_id),
            ).fetchone()
        job = self._decode_ai_job(row)
        job["enqueued"] = True
        return job

    def get_ai_job(self, account_id: str, job_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT * FROM ai_jobs WHERE account_id = ? AND job_id = ?",
                (account_id, job_id),
            ).fetchone()
            return self._decode_ai_job(row) if row else None

    @staticmethod
    def _job_type_filter(job_types: list[str] | tuple[str, ...] | None) -> tuple[str, list[str]]:
        if job_types is None:
            return "", []
        selected = [_required_text(job_type, "loại job") for job_type in job_types]
        if not selected:
            return " AND 0", []
        placeholders = ",".join("?" for _ in selected)
        return f" AND job_type IN ({placeholders})", selected

    def claim_ai_job(
        self,
        account_id: str,
        *,
        job_types: list[str] | tuple[str, ...] | None = None,
        worker_id: str = "",
        lease_ms: int = 60_000,
        now_ms: int | None = None,
    ) -> dict[str, Any] | None:
        worker_id = str(worker_id or "")
        lease_ms = max(1, min(int(lease_ms), 86_400_000))
        now = _now_ms() if now_ms is None else int(now_ms)
        lease_expires = now + lease_ms
        type_sql, type_params = self._job_type_filter(job_types)
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = self.connection.execute(
                    f"""
                    SELECT * FROM ai_jobs
                    WHERE account_id = ?
                      AND (
                          (state = 'pending' AND next_retry_at_ms <= ?)
                          OR (state = 'running' AND lease_expires_at_ms <= ?)
                      )
                      {type_sql}
                    ORDER BY created_at_ms, job_id
                    LIMIT 1
                    """,
                    (account_id, now, now, *type_params),
                ).fetchone()
                if row is None:
                    self.connection.execute("COMMIT")
                    return None
                cursor = self.connection.execute(
                    """
                    UPDATE ai_jobs
                    SET state = 'running', attempts = attempts + 1,
                        lease_owner = ?, lease_expires_at_ms = ?,
                        started_at_ms = COALESCE(started_at_ms, ?),
                        last_error = '', updated_at_ms = ?
                    WHERE account_id = ? AND job_id = ?
                      AND (
                          (state = 'pending' AND next_retry_at_ms <= ?)
                          OR (state = 'running' AND lease_expires_at_ms <= ?)
                      )
                    """,
                    (
                        worker_id, lease_expires, now, now,
                        account_id, str(row["job_id"]), now, now,
                    ),
                )
                if cursor.rowcount != 1:
                    self.connection.execute("ROLLBACK")
                    return None
                claimed = self.connection.execute(
                    "SELECT * FROM ai_jobs WHERE account_id = ? AND job_id = ?",
                    (account_id, str(row["job_id"])),
                ).fetchone()
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write()
        return self._decode_ai_job(claimed)

    def renew_ai_job(
        self,
        account_id: str,
        job_id: str,
        worker_id: str,
        lease_ms: int = 60_000,
        *,
        now_ms: int | None = None,
    ) -> bool:
        now = _now_ms() if now_ms is None else int(now_ms)
        lease_expires = now + max(1, min(int(lease_ms), 86_400_000))
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE ai_jobs
                SET lease_expires_at_ms = ?, updated_at_ms = ?
                WHERE account_id = ? AND job_id = ? AND state = 'running'
                  AND lease_owner = ? AND lease_expires_at_ms > ?
                """,
                (lease_expires, now, account_id, job_id, str(worker_id), now),
            )
            changed = cursor.rowcount > 0
            if changed:
                self._bump_write()
            return changed

    def finish_ai_job(
        self,
        account_id: str,
        job_id: str,
        *,
        worker_id: str | None = None,
        result: Any = None,
    ) -> bool:
        result_json = None if result is None else json.dumps(
            result, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        if result_json is not None and len(result_json.encode()) > 65_536:
            raise ValueError("Kết quả job AI quá lớn")
        now = _now_ms()
        owner_sql = " AND lease_owner = ?" if worker_id is not None else ""
        params: list[Any] = [result_json, now, now, account_id, job_id]
        if worker_id is not None:
            params.append(str(worker_id))
        with self._lock:
            cursor = self.connection.execute(
                f"""
                UPDATE ai_jobs
                SET state = 'completed', lease_owner = '', lease_expires_at_ms = 0,
                    next_retry_at_ms = 0, last_error = '', result_json = ?,
                    completed_at_ms = ?, updated_at_ms = ?
                WHERE account_id = ? AND job_id = ? AND state = 'running'
                  {owner_sql}
                """,
                params,
            )
            changed = cursor.rowcount > 0
            if changed:
                self._bump_write()
            return changed

    def fail_ai_job(
        self,
        account_id: str,
        job_id: str,
        error: str,
        *,
        worker_id: str | None = None,
        retry_at_ms: int | None = None,
        now_ms: int | None = None,
    ) -> bool:
        now = _now_ms() if now_ms is None else int(now_ms)
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                owner_sql = " AND lease_owner = ?" if worker_id is not None else ""
                params: list[Any] = [account_id, job_id]
                if worker_id is not None:
                    params.append(str(worker_id))
                row = self.connection.execute(
                    f"""
                    SELECT * FROM ai_jobs
                    WHERE account_id = ? AND job_id = ? AND state = 'running'
                      {owner_sql}
                    """,
                    params,
                ).fetchone()
                if row is None:
                    self.connection.execute("COMMIT")
                    return False
                attempts = int(row["attempts"])
                exhausted = attempts >= int(row["max_attempts"])
                if retry_at_ms is None:
                    retry_at = 0 if exhausted else min(60_000, 1000 * (2 ** max(0, attempts - 1)))
                else:
                    retry_at = max(0, int(retry_at_ms))
                self.connection.execute(
                    """
                    UPDATE ai_jobs
                    SET state = ?, lease_owner = '', lease_expires_at_ms = 0,
                        next_retry_at_ms = ?, last_error = ?, updated_at_ms = ?
                    WHERE account_id = ? AND job_id = ?
                    """,
                    (
                        "failed" if exhausted else "pending", retry_at,
                        str(error or ""), now, account_id, job_id,
                    ),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write()
        return True

    def recover_expired_ai_job_leases(
        self,
        account_id: str,
        *,
        now_ms: int | None = None,
    ) -> int:
        now = _now_ms() if now_ms is None else int(now_ms)
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                rows = self.connection.execute(
                    """
                    SELECT job_id, attempts, max_attempts FROM ai_jobs
                    WHERE account_id = ? AND state = 'running' AND lease_expires_at_ms <= ?
                    ORDER BY created_at_ms, job_id
                    """,
                    (account_id, now),
                ).fetchall()
                for row in rows:
                    exhausted = int(row["attempts"]) >= int(row["max_attempts"])
                    self.connection.execute(
                        """
                        UPDATE ai_jobs
                        SET state = ?, lease_owner = '', lease_expires_at_ms = 0,
                            next_retry_at_ms = ?, last_error = 'lease_expired', updated_at_ms = ?
                        WHERE account_id = ? AND job_id = ? AND state = 'running'
                          AND lease_expires_at_ms <= ?
                        """,
                        (
                            "failed" if exhausted else "pending", 0 if exhausted else now,
                            now, account_id, str(row["job_id"]), now,
                        ),
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if rows:
                self._bump_write()
        return len(rows)

    def list_pending_ai_jobs(
        self,
        account_id: str,
        *,
        job_types: list[str] | tuple[str, ...] | None = None,
        limit: int = 100,
        now_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        now = _now_ms() if now_ms is None else int(now_ms)
        type_sql, type_params = self._job_type_filter(job_types)
        params: list[Any] = [account_id, now, *type_params, _bounded_limit(limit, 100, 1000)]
        with self._read_lock:
            rows = self._read_conn.execute(
                f"""
                SELECT * FROM ai_jobs
                WHERE account_id = ? AND state = 'pending' AND next_retry_at_ms <= ?
                  {type_sql}
                ORDER BY created_at_ms, job_id
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._decode_ai_job(row) for row in rows]

    def list_ai_jobs(
        self,
        account_id: str,
        *,
        state: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if state is not None and state not in {"pending", "running", "completed", "failed", "cancelled"}:
            raise ValueError("Trạng thái job AI không hợp lệ")
        where = "account_id = ?"
        params: list[Any] = [account_id]
        if state is not None:
            where += " AND state = ?"
            params.append(state)
        params.append(_bounded_limit(limit, 100, 1000))
        with self._read_lock:
            rows = self._read_conn.execute(
                f"SELECT * FROM ai_jobs WHERE {where} ORDER BY created_at_ms DESC, job_id DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._decode_ai_job(row) for row in rows]

    def retry_ai_job(self, account_id: str, job_id: str) -> bool:
        now = _now_ms()
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE ai_jobs
                SET state = 'pending', attempts = 0, lease_owner = '',
                    lease_expires_at_ms = 0, next_retry_at_ms = 0,
                    last_error = '', result_json = NULL, completed_at_ms = NULL,
                    updated_at_ms = ?
                WHERE account_id = ? AND job_id = ? AND state IN ('failed', 'cancelled')
                """,
                (now, account_id, job_id),
            )
            changed = cursor.rowcount > 0
            if changed:
                self._bump_write()
            return changed

    def _decode_media_understanding(
        self,
        row: sqlite3.Row | dict[str, Any],
        *,
        include_pages: bool = True,
    ) -> dict[str, Any]:
        understanding = dict(row)
        if include_pages:
            with self._read_lock:
                pages = self._read_conn.execute(
                    """
                    SELECT * FROM media_understanding_pages
                    WHERE account_id = ? AND media_id = ?
                    ORDER BY page_number
                    """,
                    (understanding["account_id"], understanding["media_id"]),
                ).fetchall()
            understanding["pages"] = [
                {
                    **dict(page),
                    "citation": f"{understanding['media_id']}:{page['page_number']}",
                }
                for page in pages
            ]
        return understanding

    def upsert_media_understanding(
        self,
        account_id: str,
        media_id: str,
        item: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(item, dict):
            raise ValueError("Kết quả hiểu media không hợp lệ")
        extractor_version = _required_text(
            item.get("extractor_version") or item.get("extractorVersion"), "phiên bản extractor"
        )
        status = str(item.get("status") or "pending")
        if status not in {"pending", "processing", "completed", "failed", "skipped"}:
            raise ValueError("Trạng thái hiểu media không hợp lệ")
        caption = str(item.get("caption") or "")
        language = str(item.get("language") or "")
        pages_raw = item.get("pages")
        prepared_pages: list[dict[str, Any]] | None = None
        if pages_raw is not None:
            if not isinstance(pages_raw, list):
                raise ValueError("Các trang hiểu media không hợp lệ")
            prepared_pages = []
            seen_pages: set[int] = set()
            for raw_page in pages_raw:
                if not isinstance(raw_page, dict):
                    raise ValueError("Trang hiểu media không hợp lệ")
                try:
                    page_number = int(raw_page.get("page_number", raw_page.get("pageNumber")))
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError("Số trang không hợp lệ") from exc
                if page_number < 1 or page_number in seen_pages:
                    raise ValueError("Số trang không hợp lệ")
                seen_pages.add(page_number)
                prepared_pages.append({
                    "page_number": page_number,
                    "text": str(raw_page.get("text") or ""),
                    "language": str(raw_page.get("language") or language),
                })
            prepared_pages.sort(key=lambda page: page["page_number"])
        page_count = len(prepared_pages) if prepared_pages is not None else max(
            0, int(item.get("page_count", item.get("pageCount", 0)))
        )
        attempts = max(0, int(item.get("attempts", 0)))
        next_retry_at_ms = max(0, int(item.get("next_retry_at_ms", item.get("nextRetryAtMs", 0))))
        last_error = str(item.get("last_error") or item.get("lastError") or "")
        now = _now_ms()
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                media = self.connection.execute(
                    """
                    SELECT media.*, m.thread_id AS understanding_thread_id
                    FROM media
                    JOIN messages m
                      ON m.account_id = media.account_id AND m.message_id = media.message_id
                    WHERE media.account_id = ? AND media.media_id = ?
                    """,
                    (account_id, media_id),
                ).fetchone()
                if media is None:
                    raise ValueError("Không tìm thấy media")
                sha256 = str(item.get("sha256") or item.get("checksum") or media["sha256"] or "")
                content_hash = str(item.get("content_hash") or item.get("contentHash") or "")
                if not content_hash:
                    content_hash = hashlib.sha256(
                        json.dumps(
                            {
                                "sha256": sha256,
                                "extractor_version": extractor_version,
                                "caption": caption,
                                "language": language,
                                "pages": prepared_pages,
                            },
                            ensure_ascii=False,
                            separators=(",", ":"),
                            sort_keys=True,
                        ).encode()
                    ).hexdigest()
                row = self.connection.execute(
                    """
                    SELECT * FROM media_understanding
                    WHERE account_id = ? AND media_id = ?
                    """,
                    (account_id, media_id),
                ).fetchone()
                changed = True
                if row is not None:
                    old_pages = self.connection.execute(
                        """
                        SELECT page_number, text, language FROM media_understanding_pages
                        WHERE account_id = ? AND media_id = ? ORDER BY page_number
                        """,
                        (account_id, media_id),
                    ).fetchall()
                    old_page_values = [dict(page) for page in old_pages]
                    same_pages = prepared_pages is None or prepared_pages == old_page_values
                    changed = not (
                        row["sha256"] == sha256
                        and row["extractor_version"] == extractor_version
                        and row["status"] == status
                        and row["caption"] == caption
                        and row["language"] == language
                        and int(row["page_count"]) == page_count
                        and row["content_hash"] == content_hash
                        and int(row["attempts"]) == attempts
                        and int(row["next_retry_at_ms"]) == next_retry_at_ms
                        and row["last_error"] == last_error
                        and same_pages
                    )
                if changed:
                    identity_changed = row is not None and (
                        row["sha256"] != sha256 or row["extractor_version"] != extractor_version
                    )
                    if row is None:
                        self.connection.execute(
                            """
                            INSERT INTO media_understanding(
                                account_id, media_id, message_id, thread_id, sha256,
                                extractor_version, status, caption, language, page_count,
                                content_hash, attempts, next_retry_at_ms, last_error,
                                created_at_ms, updated_at_ms, completed_at_ms
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                account_id, media_id, media["message_id"], media["understanding_thread_id"],
                                sha256, extractor_version, status, caption, language, page_count,
                                content_hash, attempts, next_retry_at_ms, last_error,
                                now, now, now if status == "completed" else None,
                            ),
                        )
                    else:
                        self.connection.execute(
                            """
                            UPDATE media_understanding SET
                                sha256 = ?, extractor_version = ?, status = ?, caption = ?,
                                language = ?, page_count = ?, content_hash = ?, attempts = ?,
                                next_retry_at_ms = ?, last_error = ?, updated_at_ms = ?,
                                completed_at_ms = ?
                            WHERE account_id = ? AND media_id = ?
                            """,
                            (
                                sha256, extractor_version, status, caption, language,
                                page_count, content_hash, attempts, next_retry_at_ms,
                                last_error, now, now if status == "completed" else None,
                                account_id, media_id,
                            ),
                        )
                    if prepared_pages is not None or identity_changed:
                        self.connection.execute(
                            "DELETE FROM media_understanding_pages WHERE account_id = ? AND media_id = ?",
                            (account_id, media_id),
                        )
                    if prepared_pages is not None:
                        for page in prepared_pages:
                            self.connection.execute(
                                """
                                INSERT INTO media_understanding_pages(
                                    account_id, media_id, page_number, text, language, updated_at_ms
                                ) VALUES (?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    account_id, media_id, page["page_number"],
                                    page["text"], page["language"], now,
                                ),
                            )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if changed:
                self._bump_write(str(media["understanding_thread_id"]))
        result = self.get_media_understanding(account_id, media_id) or {}
        result["changed"] = changed
        return result

    def get_media_understanding(
        self,
        account_id: str,
        media_id: str,
        *,
        include_pages: bool = True,
    ) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT * FROM media_understanding
                WHERE account_id = ? AND media_id = ?
                """,
                (account_id, media_id),
            ).fetchone()
            return (
                self._decode_media_understanding(row, include_pages=include_pages)
                if row else None
            )

    def list_media_understanding(
        self,
        account_id: str,
        *,
        thread_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if status is not None and status not in {"pending", "processing", "completed", "failed", "skipped"}:
            raise ValueError("Trạng thái hiểu media không hợp lệ")
        where = ["account_id = ?"]
        params: list[Any] = [account_id]
        if thread_id is not None:
            where.append("thread_id = ?")
            params.append(thread_id)
        if status is not None:
            where.append("status = ?")
            params.append(status)
        params.append(_bounded_limit(limit, 200, 1000))
        with self._read_lock:
            rows = self._read_conn.execute(
                f"""
                SELECT * FROM media_understanding
                WHERE {' AND '.join(where)}
                ORDER BY updated_at_ms DESC, media_id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._decode_media_understanding(row, include_pages=False) for row in rows]

    def list_pending_media_understanding(
        self,
        account_id: str,
        *,
        limit: int = 100,
        now_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        now = _now_ms() if now_ms is None else int(now_ms)
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT * FROM media_understanding
                WHERE account_id = ? AND status IN ('pending', 'failed')
                  AND next_retry_at_ms <= ?
                ORDER BY updated_at_ms, media_id
                LIMIT ?
                """,
                (account_id, now, _bounded_limit(limit, 100, 1000)),
            ).fetchall()
        return [self._decode_media_understanding(row, include_pages=False) for row in rows]

    def delete_media_understanding(self, account_id: str, media_id: str) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                "DELETE FROM media_understanding WHERE account_id = ? AND media_id = ?",
                (account_id, media_id),
            )
            deleted = cursor.rowcount > 0
            if deleted:
                self._bump_write()
            return deleted

    def clear_media_understanding(
        self,
        account_id: str,
        thread_id: str | None = None,
    ) -> int:
        where = "account_id = ?"
        params: list[Any] = [account_id]
        if thread_id is not None:
            where += " AND thread_id = ?"
            params.append(thread_id)
        with self._lock:
            cursor = self.connection.execute(
                f"DELETE FROM media_understanding WHERE {where}",
                params,
            )
            deleted = int(cursor.rowcount)
            if deleted:
                self._bump_write(thread_id)
            return deleted

    def enable_search_embeddings(self) -> None:
        """Create the optional semantic-retrieval table; no vectors are generated."""
        with self._lock:
            self.connection.executescript(OPTIONAL_SEARCH_EMBEDDINGS_SCHEMA)
            self._bump_write()

    def _upsert_search_document_locked(
        self,
        account_id: str,
        item: dict[str, Any],
    ) -> tuple[sqlite3.Row, bool]:
        source_type = str(item.get("source_type") or item.get("sourceType") or "")
        if source_type not in {"message", "media"}:
            raise ValueError("Loại tài liệu tìm kiếm không hợp lệ")
        source_id = _required_text(item.get("source_id") or item.get("sourceId"), "source_id")
        if source_type == "message":
            source = self.connection.execute(
                """
                SELECT thread_id, sender_id, sender_name, text AS source_text,
                       COALESCE(server_ts_ms, received_at_ms) AS event_at_ms,
                       is_recalled
                FROM messages WHERE account_id = ? AND message_id = ?
                """,
                (account_id, source_id),
            ).fetchone()
        else:
            source = self.connection.execute(
                """
                SELECT m.thread_id, m.sender_id, m.sender_name,
                       media.original_name AS source_title, media.message_id,
                       COALESCE(m.server_ts_ms, m.received_at_ms) AS event_at_ms,
                       m.is_recalled
                FROM media
                JOIN messages m
                  ON m.account_id = media.account_id AND m.message_id = media.message_id
                WHERE media.account_id = ? AND media.media_id = ?
                """,
                (account_id, source_id),
            ).fetchone()
        if source is None:
            raise ValueError("Không tìm thấy nguồn tài liệu")
        thread_id = str(item.get("thread_id") or item.get("threadId") or source["thread_id"])
        if thread_id != str(source["thread_id"]):
            raise ValueError("Tài liệu tìm kiếm thuộc hội thoại khác")
        message_id = item.get("message_id") or item.get("messageId")
        message_id = str(message_id) if message_id not in (None, "") else (
            source_id if source_type == "message" else str(source["message_id"])
        )
        media_id = item.get("media_id") or item.get("mediaId")
        media_id = str(media_id) if media_id not in (None, "") else (
            source_id if source_type == "media" else None
        )
        if message_id != str(source["message_id"] if source_type == "media" else source_id):
            raise ValueError("Tin của tài liệu tìm kiếm không hợp lệ")
        if source_type == "media" and media_id != source_id:
            raise ValueError("Media của tài liệu tìm kiếm không hợp lệ")
        sender_id = str(item.get("sender_id") or item.get("senderId") or source["sender_id"] or "")
        sender_name = str(
            item.get("sender_name") or item.get("senderName") or source["sender_name"] or ""
        )
        locator = str(item.get("locator") or source_id)
        title = str(item.get("title") or (source["source_title"] if source_type == "media" else "") or "")
        default_text = source["source_text"] if source_type == "message" else ""
        text = str(item.get("text") if "text" in item else default_text or "")
        event_at_ms = int(item.get("event_at_ms", item.get("eventAtMs", source["event_at_ms"] or 0)))
        state = self.connection.execute(
            """
            SELECT is_hidden, is_archived FROM conversation_states
            WHERE account_id = ? AND thread_id = ?
            """,
            (account_id, thread_id),
        ).fetchone()
        is_hidden = int(item.get("is_hidden", item.get("isHidden", state["is_hidden"] if state else 0)))
        is_archived = int(item.get("is_archived", item.get("isArchived", state["is_archived"] if state else 0)))
        is_recalled = int(item.get("is_recalled", item.get("isRecalled", source["is_recalled"])))
        if any(value not in {0, 1} for value in (is_hidden, is_archived, is_recalled)):
            raise ValueError("Cờ tài liệu tìm kiếm không hợp lệ")
        search_text = _fold_search_text(
            "\n".join(part for part in (title, text, sender_name, locator) if part)
        )
        content_hash = str(item.get("content_hash") or item.get("contentHash") or "")
        if not content_hash:
            content_hash = hashlib.sha256(
                json.dumps(
                    [title, text, sender_id, sender_name, locator],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
        document_id = str(
            item.get("document_id") or item.get("documentId")
            or _stable_id(account_id, source_type, source_id)
        )
        existing = self.connection.execute(
            """
            SELECT * FROM search_documents
            WHERE account_id = ? AND source_type = ? AND source_id = ?
            """,
            (account_id, source_type, source_id),
        ).fetchone()
        values = (
            document_id, message_id, media_id, thread_id, sender_id, sender_name,
            locator, title, text, search_text, content_hash, is_hidden, is_archived,
            is_recalled, event_at_ms,
        )
        if existing is not None and tuple(existing[name] for name in (
            "document_id", "message_id", "media_id", "thread_id", "sender_id",
            "sender_name", "locator", "title", "text", "search_text", "content_hash",
            "is_hidden", "is_archived", "is_recalled", "event_at_ms",
        )) == values:
            return existing, False
        now = _now_ms()
        self.connection.execute(
            """
            INSERT INTO search_documents(
                document_id, account_id, source_type, source_id, message_id, media_id,
                thread_id, sender_id, sender_name, locator, title, text, search_text,
                content_hash, is_hidden, is_archived, is_recalled, event_at_ms, updated_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, source_type, source_id) DO UPDATE SET
                document_id = excluded.document_id,
                message_id = excluded.message_id,
                media_id = excluded.media_id,
                thread_id = excluded.thread_id,
                sender_id = excluded.sender_id,
                sender_name = excluded.sender_name,
                locator = excluded.locator,
                title = excluded.title,
                text = excluded.text,
                search_text = excluded.search_text,
                content_hash = excluded.content_hash,
                is_hidden = excluded.is_hidden,
                is_archived = excluded.is_archived,
                is_recalled = excluded.is_recalled,
                event_at_ms = excluded.event_at_ms,
                updated_at_ms = excluded.updated_at_ms
            """,
            (
                document_id, account_id, source_type, source_id, message_id, media_id,
                thread_id, sender_id, sender_name, locator, title, text, search_text,
                content_hash, is_hidden, is_archived, is_recalled, event_at_ms, now,
            ),
        )
        row = self.connection.execute(
            """
            SELECT * FROM search_documents
            WHERE account_id = ? AND source_type = ? AND source_id = ?
            """,
            (account_id, source_type, source_id),
        ).fetchone()
        return row, True

    def upsert_search_document(self, account_id: str, item: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(item, dict):
            raise ValueError("Tài liệu tìm kiếm không hợp lệ")
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row, changed = self._upsert_search_document_locked(account_id, item)
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if changed:
                self._bump_write(str(row["thread_id"]))
        return dict(row)

    def get_search_document(self, account_id: str, document_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT * FROM search_documents WHERE account_id = ? AND document_id = ?",
                (account_id, document_id),
            ).fetchone()
            return dict(row) if row else None

    def delete_search_document(self, account_id: str, document_id: str) -> bool:
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = self.connection.execute(
                    """
                    SELECT thread_id FROM search_documents
                    WHERE account_id = ? AND document_id = ?
                    """,
                    (account_id, document_id),
                ).fetchone()
                cursor = self.connection.execute(
                    "DELETE FROM search_documents WHERE account_id = ? AND document_id = ?",
                    (account_id, document_id),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if cursor.rowcount > 0:
                self._bump_write(str(row["thread_id"]) if row else None)
            return cursor.rowcount > 0

    def delete_search_documents_for_source(
        self,
        account_id: str,
        source_type: str,
        source_id: str,
    ) -> bool:
        if source_type not in {"message", "media"}:
            raise ValueError("Loại tài liệu tìm kiếm không hợp lệ")
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = self.connection.execute(
                    """
                    SELECT thread_id FROM search_documents
                    WHERE account_id = ? AND source_type = ? AND source_id = ?
                    """,
                    (account_id, source_type, source_id),
                ).fetchone()
                cursor = self.connection.execute(
                    """
                    DELETE FROM search_documents
                    WHERE account_id = ? AND source_type = ? AND source_id = ?
                    """,
                    (account_id, source_type, source_id),
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if cursor.rowcount > 0:
                self._bump_write(str(row["thread_id"]) if row else None)
            return cursor.rowcount > 0

    @staticmethod
    def _search_document_filters(
        thread_id: str | None,
        sender_id: str | None,
        source_type: str | None,
        after_ms: int | None,
        before_ms: int | None,
        include_hidden: bool,
        include_archived: bool,
        include_recalled: bool,
    ) -> tuple[list[str], list[Any]]:
        where: list[str] = []
        params: list[Any] = []
        if thread_id is not None:
            where.append("d.thread_id = ?")
            params.append(thread_id)
        if sender_id is not None:
            where.append("d.sender_id = ?")
            params.append(sender_id)
        if source_type is not None:
            if source_type not in {"message", "media"}:
                raise ValueError("Loại tài liệu tìm kiếm không hợp lệ")
            where.append("d.source_type = ?")
            params.append(source_type)
        if after_ms is not None:
            where.append("d.event_at_ms >= ?")
            params.append(int(after_ms))
        if before_ms is not None:
            where.append("d.event_at_ms <= ?")
            params.append(int(before_ms))
        if not include_hidden:
            where.append("d.is_hidden = 0")
        if not include_archived:
            where.append("d.is_archived = 0")
        if not include_recalled:
            where.append("d.is_recalled = 0")
        return where, params

    def search_documents(
        self,
        account_id: str,
        query: str,
        *,
        thread_id: str | None = None,
        sender_id: str | None = None,
        source_type: str | None = None,
        after_ms: int | None = None,
        before_ms: int | None = None,
        include_hidden: bool = False,
        include_archived: bool = False,
        include_recalled: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        cleaned = str(query or "").strip()
        if not cleaned:
            return []
        filters, filter_params = self._search_document_filters(
            thread_id, sender_id, source_type, after_ms, before_ms,
            include_hidden, include_archived, include_recalled,
        )
        filter_sql = " AND " + " AND ".join(filters) if filters else ""
        effective_limit = _bounded_limit(limit, 50, 1000)
        match_query = _fts_match_query(cleaned)
        with self._read_lock:
            if self.search_fts_available and match_query:
                try:
                    rows = self._read_conn.execute(
                        f"""
                        SELECT d.*
                        FROM search_documents d
                        JOIN search_documents_fts ON search_documents_fts.rowid = d.rowid
                        WHERE d.account_id = ? AND search_documents_fts MATCH ?
                          {filter_sql}
                        ORDER BY bm25(search_documents_fts), d.event_at_ms DESC, d.document_id
                        LIMIT ?
                        """,
                        (account_id, match_query, *filter_params, effective_limit),
                    ).fetchall()
                    return [dict(row) for row in rows]
                except sqlite3.OperationalError:
                    # A database copied from a machine without FTS5, or a damaged
                    # optional index, must not make local search unavailable.
                    pass
            pattern = f"%{_escape_like(cleaned)}%"
            folded_pattern = f"%{_escape_like(_fold_search_text(cleaned))}%"
            rows = self._read_conn.execute(
                f"""
                SELECT d.* FROM search_documents d
                WHERE d.account_id = ?
                  AND (
                      d.title LIKE ? ESCAPE '\\'
                      OR d.text LIKE ? ESCAPE '\\'
                      OR d.sender_name LIKE ? ESCAPE '\\'
                      OR d.locator LIKE ? ESCAPE '\\'
                      OR d.search_text LIKE ? ESCAPE '\\'
                  )
                  {filter_sql}
                ORDER BY d.event_at_ms DESC, d.document_id DESC
                LIMIT ?
                """,
                (
                    account_id, pattern, pattern, pattern, pattern, folded_pattern,
                    *filter_params, effective_limit,
                ),
            ).fetchall()
        return [dict(row) for row in rows]

    def clear_search_documents(
        self,
        account_id: str,
        thread_id: str | None = None,
    ) -> int:
        where = "account_id = ?"
        params: list[Any] = [account_id]
        if thread_id is not None:
            where += " AND thread_id = ?"
            params.append(thread_id)
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = self.connection.execute(
                    f"DELETE FROM search_documents WHERE {where}",
                    params,
                )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            deleted = int(cursor.rowcount)
            if deleted:
                self._bump_write(thread_id)
        return deleted

    def rebuild_search_documents(
        self,
        account_id: str,
        thread_id: str | None = None,
    ) -> dict[str, int]:
        where = "m.account_id = ?"
        params: list[Any] = [account_id]
        if thread_id is not None:
            where += " AND m.thread_id = ?"
            params.append(thread_id)
        now = _now_ms()
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = self.connection.execute(
                    f"DELETE FROM search_documents WHERE account_id = ?"
                    + (" AND thread_id = ?" if thread_id is not None else ""),
                    params,
                )
                messages = self.connection.execute(
                    f"""
                    SELECT m.*, COALESCE(m.server_ts_ms, m.received_at_ms) AS sort_event_at_ms,
                           COALESCE(cs.is_hidden, 0) AS is_hidden,
                           COALESCE(cs.is_archived, 0) AS is_archived
                    FROM messages m
                    LEFT JOIN conversation_states cs
                      ON cs.account_id = m.account_id AND cs.thread_id = m.thread_id
                    WHERE {where}
                    ORDER BY m.message_id
                    """,
                    params,
                ).fetchall()
                message_count = 0
                for message in messages:
                    _, changed = self._upsert_search_document_locked(
                        account_id,
                        {
                            "source_type": "message",
                            "source_id": message["message_id"],
                            "thread_id": message["thread_id"],
                            "sender_id": message["sender_id"],
                            "sender_name": message["sender_name"],
                            "locator": message["message_id"],
                            "text": message["text"],
                            "event_at_ms": message["sort_event_at_ms"],
                            "is_hidden": message["is_hidden"],
                            "is_archived": message["is_archived"],
                            "is_recalled": message["is_recalled"],
                            "updated_at_ms": now,
                        },
                    )
                    message_count += int(changed)
                media_where = "media.account_id = ?"
                media_params: list[Any] = [account_id]
                if thread_id is not None:
                    media_where += " AND m.thread_id = ?"
                    media_params.append(thread_id)
                media_rows = self.connection.execute(
                    f"""
                    SELECT media.*, m.thread_id, m.sender_id, m.sender_name,
                           COALESCE(m.server_ts_ms, m.received_at_ms) AS sort_event_at_ms,
                           m.is_recalled, COALESCE(cs.is_hidden, 0) AS is_hidden,
                           COALESCE(cs.is_archived, 0) AS is_archived,
                           mu.caption, mu.language
                    FROM media
                    JOIN messages m
                      ON m.account_id = media.account_id AND m.message_id = media.message_id
                    LEFT JOIN conversation_states cs
                      ON cs.account_id = m.account_id AND cs.thread_id = m.thread_id
                    LEFT JOIN media_understanding mu
                      ON mu.account_id = media.account_id AND mu.media_id = media.media_id
                    WHERE {media_where}
                    ORDER BY media.media_id
                    """,
                    media_params,
                ).fetchall()
                media_count = 0
                for media in media_rows:
                    pages = self.connection.execute(
                        """
                        SELECT text FROM media_understanding_pages
                        WHERE account_id = ? AND media_id = ? ORDER BY page_number
                        """,
                        (account_id, media["media_id"]),
                    ).fetchall()
                    page_text = "\n".join(str(page["text"]) for page in pages if page["text"])
                    text = "\n".join(
                        part for part in (str(media["caption"] or ""), page_text) if part
                    )
                    _, changed = self._upsert_search_document_locked(
                        account_id,
                        {
                            "source_type": "media",
                            "source_id": media["media_id"],
                            "thread_id": media["thread_id"],
                            "message_id": media["message_id"],
                            "media_id": media["media_id"],
                            "sender_id": media["sender_id"],
                            "sender_name": media["sender_name"],
                            "locator": media["media_id"],
                            "title": media["original_name"],
                            "text": text,
                            "event_at_ms": media["sort_event_at_ms"],
                            "is_hidden": media["is_hidden"],
                            "is_archived": media["is_archived"],
                            "is_recalled": media["is_recalled"],
                            "updated_at_ms": now,
                        },
                    )
                    media_count += int(changed)
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write(thread_id)
        return {
            "messages": message_count,
            "media": media_count,
            "documents": message_count + media_count,
        }

    def close(self) -> None:
        with self._read_lock:
            if self._has_dedicated_reader:
                try:
                    self._read_conn.close()
                except sqlite3.Error:
                    pass
        with self._lock:
            self.connection.close()

    def conversation_exists(self, account_id: str, thread_id: str) -> bool:
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT 1 FROM conversations WHERE account_id = ? AND thread_id = ? LIMIT 1",
                (account_id, thread_id),
            ).fetchone()
            return row is not None

    def get_conversation(self, account_id: str, thread_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT
                    c.*,
                    COALESCE(NULLIF(c.name, ''), NULLIF(td.name, ''), NULLIF(pr.display_name, ''), c.thread_id) AS resolved_name
                FROM conversations c
                LEFT JOIN thread_directory td
                    ON td.account_id = c.account_id AND td.thread_id = c.thread_id
                LEFT JOIN profiles pr
                    ON pr.account_id = c.account_id AND pr.user_id = c.thread_id AND c.kind = 'user'
                WHERE c.account_id = ? AND c.thread_id = ?
                LIMIT 1
                """,
                (account_id, thread_id),
            ).fetchone()
            if not row:
                return None
            conv = dict(row)
            if conv.get("resolved_name"):
                conv["name"] = conv["resolved_name"]
            return conv

    def is_conversation_ai_enabled(self, account_id: str, thread_id: str) -> bool:
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT ai_enabled FROM conversations WHERE account_id = ? AND thread_id = ? LIMIT 1",
                (account_id, thread_id),
            ).fetchone()
            return bool(row and row["ai_enabled"])

    def set_conversation_ai_enabled(self, account_id: str, thread_id: str, enabled: bool) -> bool:
        value = 1 if enabled else 0
        with self._lock:
            cursor = self.connection.execute(
                "UPDATE conversations SET ai_enabled = ? WHERE account_id = ? AND thread_id = ?",
                (value, account_id, thread_id),
            )
            changed = cursor.rowcount > 0
            if changed:
                self._bump_write(thread_id)
            return changed

    def downloaded_media_for_verify(self) -> list[dict[str, Any]]:
        with self._read_lock:
            rows = self._read_conn.execute(
                "SELECT media_id, relative_path, sha256 FROM media WHERE state = 'downloaded' ORDER BY media_id"
            ).fetchall()
            return [dict(row) for row in rows]

    def total_downloaded_media_bytes(self) -> int:
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT COALESCE(SUM(sz), 0)
                FROM (
                    SELECT MAX(COALESCE(size_bytes, 0)) AS sz
                    FROM media
                    WHERE state = 'downloaded' AND sha256 IS NOT NULL AND sha256 != ''
                    GROUP BY sha256
                )
                """
            ).fetchone()
            return int(row[0] or 0)

    def _decode_custom_sticker(self, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        decoded = dict(row)
        if self.paths is not None:
            try:
                _, relative_path = _safe_custom_sticker_blob_path(
                    decoded.get("sha256"), decoded.get("relative_path")
                )
                blob_root = self.paths.stickers_blobs_dir.resolve()
                blob_path = (self.paths.media_dir / relative_path).resolve()
                blob_path.relative_to(blob_root)
                decoded["available"] = blob_path.is_file()
            except (OSError, RuntimeError, ValueError):
                decoded["available"] = False
        return decoded

    def save_custom_sticker(self, account_id: str, item: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(item, dict):
            raise ValueError("Dữ liệu sticker không hợp lệ")
        sha256, relative_path = _safe_custom_sticker_blob_path(item.get("sha256"), item.get("relative_path"))
        now = _now_ms()
        requested_id = item.get("sticker_id")
        sticker_id = str(requested_id).strip() if requested_id not in (None, "") else _stable_id(account_id, sha256)
        if not sticker_id:
            raise ValueError("sticker_id không hợp lệ")
        animated = item.get("is_animated", False)
        if isinstance(animated, str):
            animated = animated.strip().lower() in {"1", "true", "yes", "on"}
        metadata = {
            "relative_path": relative_path,
            "mime": str(item.get("mime") or ""),
            "original_name": str(item.get("original_name") or ""),
            "width": _sticker_int(item.get("width"), "width", default=0),
            "height": _sticker_int(item.get("height"), "height", default=0),
            "size_bytes": _sticker_int(item.get("size_bytes"), "size_bytes", default=0),
            "is_animated": 1 if animated else 0,
            "frame_count": _sticker_int(item.get("frame_count"), "frame_count", default=1, minimum=1),
            "duration_ms": _sticker_int(item.get("duration_ms"), "duration_ms", default=0),
            "loop_count": _sticker_int(item.get("loop_count"), "loop_count", default=None),
            "source_format": str(item.get("source_format") or ""),
            "converter_version": str(item.get("converter_version") or ""),
        }
        source = str(item.get("source") or "custom").strip().lower()
        if source not in {"custom", "zalo"}:
            source = "custom"
        extra = {
            "source": source,
            "zalo_id": _sticker_int(item.get("zalo_id"), "zalo_id", default=None),
            "zalo_cate_id": _sticker_int(item.get("zalo_cate_id"), "zalo_cate_id", default=None),
            "zalo_type": _sticker_int(item.get("zalo_type"), "zalo_type", default=None),
            "emotion": _normalize_emotion(item.get("emotion")),
            "ai_enabled": 1 if _coerce_flag(item.get("ai_enabled")) else 0,
            "ai_last_used_ms": _sticker_int(item.get("ai_last_used_ms"), "ai_last_used_ms", default=0),
        }
        created_at_ms = _sticker_int(item.get("created_at_ms"), "created_at_ms", default=now)
        updated_at_ms = _sticker_int(item.get("updated_at_ms"), "updated_at_ms", default=now)

        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = self.connection.execute(
                    "SELECT * FROM custom_stickers WHERE account_id = ? AND sha256 = ?",
                    (account_id, sha256),
                ).fetchone()
                changed = False
                if row is not None:
                    existing = dict(row)
                    updates = dict(metadata)
                    incoming_ids = (extra["zalo_id"], extra["zalo_cate_id"])
                    existing_ids = (existing.get("zalo_id"), existing.get("zalo_cate_id"))
                    if all(value is not None for value in incoming_ids) and not all(existing_ids):
                        for name in ("zalo_id", "zalo_cate_id", "zalo_type"):
                            if extra[name] is not None:
                                updates[name] = extra[name]
                        updates["source"] = "zalo"
                    changed = any(existing[name] != value for name, value in updates.items())
                    if changed:
                        assignments = ", ".join(f"{name} = ?" for name in updates)
                        self.connection.execute(
                            f"UPDATE custom_stickers SET {assignments}, updated_at_ms = ? WHERE sticker_id = ?",
                            (*updates.values(), updated_at_ms, existing["sticker_id"]),
                        )
                        row = self.connection.execute(
                            "SELECT * FROM custom_stickers WHERE sticker_id = ?",
                            (existing["sticker_id"],),
                        ).fetchone()
                else:
                    owner = self.connection.execute(
                        "SELECT account_id FROM custom_stickers WHERE sticker_id = ?",
                        (sticker_id,),
                    ).fetchone()
                    if owner is not None:
                        raise ValueError("sticker_id đã được sử dụng")
                    columns = (
                        "sticker_id",
                        "account_id",
                        "sha256",
                        *metadata.keys(),
                        *extra.keys(),
                        "created_at_ms",
                        "updated_at_ms",
                    )
                    placeholders = ", ".join("?" for _ in columns)
                    self.connection.execute(
                        f"INSERT INTO custom_stickers({', '.join(columns)}) VALUES ({placeholders})",
                        (
                            sticker_id,
                            account_id,
                            sha256,
                            *metadata.values(),
                            *extra.values(),
                            created_at_ms,
                            updated_at_ms,
                        ),
                    )
                    row = self.connection.execute(
                        "SELECT * FROM custom_stickers WHERE sticker_id = ?",
                        (sticker_id,),
                    ).fetchone()
                    changed = True
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if changed:
                self._bump_write()
            return self._decode_custom_sticker(row)

    def list_custom_stickers(
        self,
        account_id: str,
        limit: int = 100,
        before: tuple[int, str] | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        where = "account_id = ?"
        params: list[Any] = [account_id]
        if before is not None:
            where += " AND (created_at_ms, sticker_id) < (?, ?)"
            params.extend((int(before[0]), str(before[1])))
        params.append(limit)
        with self._read_lock:
            rows = self._read_conn.execute(
                f"""
                SELECT * FROM custom_stickers
                WHERE {where}
                ORDER BY created_at_ms DESC, sticker_id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [self._decode_custom_sticker(row) for row in rows]

    def get_custom_sticker(self, account_id: str, sticker_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT * FROM custom_stickers WHERE account_id = ? AND sticker_id = ?",
                (account_id, sticker_id),
            ).fetchone()
            return self._decode_custom_sticker(row) if row is not None else None

    def delete_custom_sticker(self, account_id: str, sticker_id: str) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                "DELETE FROM custom_stickers WHERE account_id = ? AND sticker_id = ?",
                (account_id, sticker_id),
            )
            deleted = cursor.rowcount > 0
            if deleted:
                self._bump_write()
            return deleted

    def set_sticker_ai(
        self,
        account_id: str,
        sticker_id: str,
        *,
        emotion: Any | None = None,
        ai_enabled: Any | None = None,
    ) -> dict[str, Any] | None:
        """Update the emotion label and/or the AI opt-in flag of a sticker."""
        assignments: list[str] = []
        params: list[Any] = []
        if emotion is not None:
            assignments.append("emotion = ?")
            params.append(_normalize_emotion(emotion))
        if ai_enabled is not None:
            assignments.append("ai_enabled = ?")
            params.append(1 if _coerce_flag(ai_enabled) else 0)
        if not assignments:
            return self.get_custom_sticker(account_id, sticker_id)
        assignments.append("updated_at_ms = ?")
        params.append(_now_ms())
        with self._lock:
            cursor = self.connection.execute(
                f"UPDATE custom_stickers SET {', '.join(assignments)} "
                "WHERE account_id = ? AND sticker_id = ?",
                (*params, account_id, sticker_id),
            )
            changed = cursor.rowcount > 0
            if changed:
                self._bump_write()
        if not changed:
            return None
        return self.get_custom_sticker(account_id, sticker_id)

    def list_ai_stickers(self, account_id: str, *, enabled_only: bool = True) -> list[dict[str, Any]]:
        """Return stickers the AI may use, newest label order kept stable."""
        where = "account_id = ?"
        if enabled_only:
            where += " AND ai_enabled = 1 AND TRIM(emotion) != ''"
        with self._read_lock:
            rows = self._read_conn.execute(
                f"""
                SELECT * FROM custom_stickers
                WHERE {where}
                ORDER BY emotion COLLATE NOCASE, ai_last_used_ms ASC, sticker_id
                """,
                (account_id,),
            ).fetchall()
            return [self._decode_custom_sticker(row) for row in rows]

    def mark_sticker_used(self, account_id: str, sticker_id: str, ts: int | None = None) -> None:
        with self._lock:
            self.connection.execute(
                "UPDATE custom_stickers SET ai_last_used_ms = ? WHERE account_id = ? AND sticker_id = ?",
                (_now_ms() if ts is None else int(ts), account_id, sticker_id),
            )

    def custom_sticker_blob_referenced(self, relative_path: str) -> bool:
        if not isinstance(relative_path, str) or not relative_path:
            return False
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT 1 FROM custom_stickers WHERE relative_path = ? LIMIT 1",
                (relative_path,),
            ).fetchone()
            return row is not None

    def custom_stickers_for_verify(self, account_id: str) -> list[dict[str, Any]]:
        with self._read_lock:
            rows = self._read_conn.execute(
                "SELECT * FROM custom_stickers WHERE account_id = ? ORDER BY sticker_id",
                (account_id,),
            ).fetchall()
            return [self._decode_custom_sticker(row) for row in rows]

    def total_custom_sticker_bytes(self, account_id: str) -> int:
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT COALESCE(SUM(size_bytes), 0) FROM custom_stickers WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            return int(row[0] or 0)

    def replace_group_members(
        self,
        account_id: str,
        thread_id: str,
        members: list[dict[str, Any]],
        pending: list[dict[str, Any]],
        extra: dict[str, Any],
        pending_available: bool = True,
    ) -> list[str]:
        now = _now_ms()
        avatar_urls: list[str] = []
        stored_member_count = 0
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                self.connection.execute(
                    "DELETE FROM group_members WHERE account_id = ? AND thread_id = ?",
                    (account_id, thread_id),
                )
                if pending_available:
                    self.connection.execute(
                        "DELETE FROM group_pending_members WHERE account_id = ? AND thread_id = ?",
                        (account_id, thread_id),
                    )
                for member in members:
                    user_id = _valid_group_member_id(member.get("id")) or _valid_group_member_id(member.get("user_id"))
                    if not user_id:
                        continue
                    display_name = str(member.get("displayName") or user_id).strip()
                    if display_name.lower() in _INVALID_GROUP_MEMBER_IDS:
                        display_name = user_id
                    alias = str(member.get("alias") or "").strip()
                    zalo_name = str(member.get("zaloName") or "").strip()
                    if alias.lower() in _INVALID_GROUP_MEMBER_IDS:
                        alias = ""
                    if zalo_name.lower() in _INVALID_GROUP_MEMBER_IDS:
                        zalo_name = ""
                    stored_member_count += 1
                    avatar_url = str(member.get("avatar") or "")
                    self.connection.execute(
                        """
                        INSERT INTO group_members(
                            account_id, thread_id, user_id, display_name, zalo_name, avatar_url,
                            alias, is_admin, account_status, user_type, updated_at_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            account_id,
                            thread_id,
                            user_id,
                            display_name,
                            str(zalo_name),
                            avatar_url,
                            alias,
                            1 if member.get("isAdmin") else 0,
                            int(member.get("accountStatus") or 0),
                            int(member.get("type") or 0),
                            now,
                        ),
                    )
                    self.connection.execute(
                        """
                        INSERT INTO profiles(account_id, user_id, display_name, avatar_url, updated_at_ms)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(account_id, user_id) DO UPDATE SET
                            display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE profiles.display_name END,
                            avatar_url = CASE WHEN excluded.avatar_url != '' THEN excluded.avatar_url ELSE profiles.avatar_url END,
                            updated_at_ms = excluded.updated_at_ms
                        """,
                        (account_id, user_id, alias or display_name, avatar_url, now),
                    )
                    if avatar_url:
                        avatar_urls.append(avatar_url)
                for member in (pending if pending_available else []):
                    user_id = _valid_group_member_id(member.get("id")) or _valid_group_member_id(member.get("user_id"))
                    if not user_id:
                        continue
                    avatar_url = str(member.get("avatar") or "")
                    display_name = str(member.get("displayName") or user_id).strip()
                    if display_name.lower() in _INVALID_GROUP_MEMBER_IDS:
                        display_name = user_id
                    self.connection.execute(
                        """
                        INSERT INTO group_pending_members(
                            account_id, thread_id, user_id, display_name, avatar_url, updated_at_ms
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (account_id, thread_id, user_id, display_name, avatar_url, now),
                    )
                    if avatar_url:
                        avatar_urls.append(avatar_url)
                purpose = str(extra.get("purpose") or "")
                roles = extra.get("roles") if isinstance(extra.get("roles"), list) else []
                self.connection.execute(
                    """
                    INSERT INTO thread_directory(account_id, thread_id, kind, purpose, roles_json, updated_at_ms)
                    VALUES (?, ?, 'group', ?, ?, ?)
                    ON CONFLICT(account_id, thread_id) DO UPDATE SET
                        kind = 'group',
                        purpose = CASE WHEN excluded.purpose != '' THEN excluded.purpose ELSE thread_directory.purpose END,
                        roles_json = CASE WHEN excluded.roles_json != '[]' THEN excluded.roles_json ELSE thread_directory.roles_json END,
                        updated_at_ms = excluded.updated_at_ms
                    """,
                    (account_id, thread_id, purpose, json.dumps([str(role) for role in roles], ensure_ascii=False), now),
                )
                member_count = int(extra.get("memberCount") or stored_member_count)
                self.connection.execute(
                    "UPDATE conversations SET member_count = CASE WHEN ? > 0 THEN ? ELSE member_count END WHERE account_id = ? AND thread_id = ?",
                    (member_count, member_count, account_id, thread_id),
                )
                queued = self._queue_avatar_urls_locked(avatar_urls, now)
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write(thread_id)
            return queued

    def sync_group_members(
        self,
        account_id: str,
        thread_id: str,
        members: list[dict[str, Any]],
        pending: list[dict[str, Any]],
        extra: dict[str, Any],
    ) -> list[str]:
        """Ghi danh sách thành viên đã hợp nhất (đã chứa cache cũ) và trả về avatar mới cần tải."""
        extra_for_store = dict(extra or {})
        roles = extra_for_store.get("roles")
        if isinstance(roles, dict):
            extra_for_store["roles"] = [f"{key}:{value}" for key, value in roles.items() if key and value]
        return self.replace_group_members(
            account_id,
            thread_id,
            members,
            pending,
            extra_for_store,
            pending_available=True,
        )

    def list_group_members(self, account_id: str, thread_id: str) -> list[dict[str, Any]]:
        with self._read_lock:
            rows = self._read_conn.execute(
                "SELECT * FROM group_members WHERE account_id = ? AND thread_id = ? ORDER BY is_admin DESC, display_name, user_id",
                (account_id, thread_id),
            ).fetchall()
        return [dict(row) for row in rows if _valid_group_member_id(row["user_id"])]

    def list_pending_group_members(self, account_id: str, thread_id: str) -> list[dict[str, Any]]:
        with self._read_lock:
            rows = self._read_conn.execute(
                "SELECT * FROM group_pending_members WHERE account_id = ? AND thread_id = ? ORDER BY updated_at_ms DESC, user_id",
                (account_id, thread_id),
            ).fetchall()
        return [dict(row) for row in rows if _valid_group_member_id(row["user_id"])]

    def get_group_member_extra(self, account_id: str, thread_id: str) -> dict[str, Any]:
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT purpose, roles_json FROM thread_directory WHERE account_id = ? AND thread_id = ?",
                (account_id, thread_id),
            ).fetchone()
        if row is None:
            return {"purpose": "", "roles": []}
        try:
            roles = json.loads(row["roles_json"] or "[]")
        except Exception:
            roles = []
        return {"purpose": str(row["purpose"] or ""), "roles": roles}

    def apply_conversation_state(self, account_id: str, snapshot: dict[str, Any]) -> None:
        errors = {
            str(item.get("method") or "")
            for item in snapshot.get("errors") or []
            if isinstance(item, dict)
        }
        now = _now_ms()

        def thread_id_of(item: Any) -> str:
            if isinstance(item, (str, int)):
                return str(item)
            if isinstance(item, dict):
                for key in ("threadId", "thread_id", "conversationId", "id"):
                    value = item.get(key)
                    if value not in (None, ""):
                        return str(value)
            return ""

        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                def ensure_row(thread_id: str) -> None:
                    if not thread_id:
                        return
                    self.connection.execute(
                        "INSERT OR IGNORE INTO conversation_states(account_id, thread_id, updated_at_ms) VALUES (?, ?, ?)",
                        (account_id, thread_id, now),
                    )

                if "getPinConversations" not in errors:
                    self.connection.execute(
                        "UPDATE conversation_states SET is_pinned = 0, updated_at_ms = ? WHERE account_id = ?",
                        (now, account_id),
                    )
                    for item in snapshot.get("pinned") or []:
                        thread_id = thread_id_of(item)
                        ensure_row(thread_id)
                        self.connection.execute(
                            "UPDATE conversation_states SET is_pinned = 1, updated_at_ms = ? WHERE account_id = ? AND thread_id = ?",
                            (now, account_id, thread_id),
                        )

                if "getMute" not in errors:
                    self.connection.execute(
                        "UPDATE conversation_states SET is_muted = 0, mute_until_ms = NULL, mute_mode = NULL, mute_metadata_json = '{}', updated_at_ms = ? WHERE account_id = ?",
                        (now, account_id),
                    )
                    for item in snapshot.get("muted") or []:
                        thread_id = thread_id_of(item)
                        if not thread_id:
                            continue
                        ensure_row(thread_id)
                        try:
                            duration = int(item.get("duration") or 0)
                        except (TypeError, ValueError, OverflowError):
                            duration = 0
                        try:
                            start = int(item.get("startTime") or 0)
                        except (TypeError, ValueError, OverflowError):
                            start = 0
                        until = start + duration if duration > 0 else None
                        if until is not None and until < 100_000_000_000:
                            until *= 1000
                        self.connection.execute(
                            """
                            UPDATE conversation_states
                            SET is_muted = 1, mute_until_ms = ?, mute_mode = ?, mute_metadata_json = ?, updated_at_ms = ?
                            WHERE account_id = ? AND thread_id = ?
                            """,
                            (
                                until,
                                _sticker_int(item.get("muteMode"), "muteMode", default=0),
                                json.dumps(item, ensure_ascii=False, sort_keys=True),
                                now,
                                account_id,
                                thread_id,
                            ),
                        )

                if "getHiddenConversations" not in errors:
                    self.connection.execute(
                        "UPDATE conversation_states SET is_hidden = 0, updated_at_ms = ? WHERE account_id = ?",
                        (now, account_id),
                    )
                    for item in snapshot.get("hidden") or []:
                        thread_id = thread_id_of(item)
                        ensure_row(thread_id)
                        self.connection.execute(
                            "UPDATE conversation_states SET is_hidden = 1, updated_at_ms = ? WHERE account_id = ? AND thread_id = ?",
                            (now, account_id, thread_id),
                        )

                if "getArchivedChatList" not in errors:
                    self.connection.execute(
                        "UPDATE conversation_states SET is_archived = 0, updated_at_ms = ? WHERE account_id = ?",
                        (now, account_id),
                    )
                    for item in snapshot.get("archived") or []:
                        thread_id = thread_id_of(item)
                        ensure_row(thread_id)
                        self.connection.execute(
                            "UPDATE conversation_states SET is_archived = 1, updated_at_ms = ? WHERE account_id = ? AND thread_id = ?",
                            (now, account_id, thread_id),
                        )

                if "getUnreadMark" not in errors:
                    self.connection.execute(
                        "UPDATE conversation_states SET unread_marked = 0, updated_at_ms = ? WHERE account_id = ?",
                        (now, account_id),
                    )
                    unread_data = snapshot.get("unreadMark") if isinstance(snapshot.get("unreadMark"), dict) else {}
                    unread_data = unread_data.get("data") if isinstance(unread_data.get("data"), dict) else unread_data
                    for key in ("convsGroup", "convsUser"):
                        for item in unread_data.get(key) or []:
                            thread_id = thread_id_of(item)
                            ensure_row(thread_id)
                            self.connection.execute(
                                "UPDATE conversation_states SET unread_marked = 1, updated_at_ms = ? WHERE account_id = ? AND thread_id = ?",
                                (now, account_id, thread_id),
                            )

                if "getLabels" not in errors:
                    self.connection.execute(
                        "UPDATE conversation_states SET labels_json = '[]', updated_at_ms = ? WHERE account_id = ?",
                        (now, account_id),
                    )
                    for label in snapshot.get("labels") or []:
                        if not isinstance(label, dict):
                            continue
                        for thread_id in label.get("conversations") or []:
                            thread_id = str(thread_id)
                            ensure_row(thread_id)
                            row = self.connection.execute(
                                "SELECT labels_json FROM conversation_states WHERE account_id = ? AND thread_id = ?",
                                (account_id, thread_id),
                            ).fetchone()
                            labels = json.loads(row[0]) if row and row[0] else []
                            labels.append({"id": label.get("id"), "text": label.get("text"), "color": label.get("color")})
                            self.connection.execute(
                                "UPDATE conversation_states SET labels_json = ?, updated_at_ms = ? WHERE account_id = ? AND thread_id = ?",
                                (json.dumps(labels, ensure_ascii=False), now, account_id, thread_id),
                            )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write()

    def list_conversation_states(self, account_id: str) -> list[dict[str, Any]]:
        with self._read_lock:
            rows = self._read_conn.execute(
                "SELECT * FROM conversation_states WHERE account_id = ? ORDER BY thread_id",
                (account_id,),
            ).fetchall()
        states = []
        for row in rows:
            state = dict(row)
            try:
                state["labels"] = json.loads(state.pop("labels_json") or "[]")
            except Exception:
                state["labels"] = []
            try:
                state["muteMetadata"] = json.loads(state.pop("mute_metadata_json") or "{}")
            except Exception:
                state["muteMetadata"] = {}
            states.append(state)
        return states

    def sync_board_items(
        self,
        account_id: str,
        thread_id: str,
        items: list[dict[str, Any]],
        *,
        replace: bool = True,
    ) -> None:
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                if replace:
                    self.connection.execute(
                        "DELETE FROM group_board_items WHERE account_id = ? AND thread_id = ?",
                        (account_id, thread_id),
                    )
                for item in items:
                    item_id = str(item.get("id") or "")
                    kind = str(item.get("kind") or "")
                    if not item_id or kind not in {"note", "pin", "poll", "reminder"}:
                        continue
                    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
                    aad = f"{account_id}:{thread_id}:{item_id}".encode()
                    self.connection.execute(
                        """
                        INSERT INTO group_board_items(
                            account_id, thread_id, item_id, kind, payload_ciphertext, updated_at_ms
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(account_id, thread_id, item_id) DO UPDATE SET
                            kind = excluded.kind,
                            payload_ciphertext = excluded.payload_ciphertext,
                            updated_at_ms = excluded.updated_at_ms
                        """,
                        (
                            account_id,
                            thread_id,
                            item_id,
                            kind,
                            self._encrypt_json(payload, aad),
                            int(item.get("updatedAt") or _now_ms()),
                        ),
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            self._bump_write()

    def list_board_items(
        self,
        account_id: str,
        thread_id: str,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM group_board_items WHERE account_id = ? AND thread_id = ?"
        params: list[Any] = [account_id, thread_id]
        if kind:
            query += " AND kind = ?"
            params.append(kind)
        query += " ORDER BY updated_at_ms DESC, item_id DESC"
        with self._read_lock:
            rows = self._read_conn.execute(query, params).fetchall()
        items = []
        for row in rows:
            item_id = str(row["item_id"])
            try:
                payload = self._decrypt_json(
                    row["payload_ciphertext"],
                    f"{account_id}:{thread_id}:{item_id}".encode(),
                )
            except Exception:
                continue
            items.append({
                "id": item_id,
                "kind": str(row["kind"]),
                "payload": payload,
                "updatedAt": int(row["updated_at_ms"] or 0),
            })
        return items

    def delete_board_item(self, account_id: str, thread_id: str, item_id: str) -> bool:
        with self._lock:
            cursor = self.connection.execute(
                "DELETE FROM group_board_items WHERE account_id = ? AND thread_id = ? AND item_id = ?",
                (account_id, thread_id, item_id),
            )
            deleted = cursor.rowcount > 0
            if deleted:
                self._bump_write()
            return deleted

    def ensure_account(self, account_id: str, zalo_uid: str | None = None, display_name: str = "") -> None:
        now = _now_ms()
        with self._lock:
            self.connection.execute(
                """
                INSERT INTO accounts(account_id, zalo_uid, display_name, created_at_ms, updated_at_ms)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    zalo_uid = COALESCE(excluded.zalo_uid, accounts.zalo_uid),
                    display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE accounts.display_name END,
                    updated_at_ms = excluded.updated_at_ms
                """,
                (account_id, zalo_uid, display_name, now, now),
            )
            self._bump_write()

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
            return dict(row) if row else None

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._read_lock:
            return [dict(row) for row in self._read_conn.execute("SELECT * FROM accounts ORDER BY updated_at_ms DESC")]

    def list_known_profiles(
        self,
        account_id: str,
        query: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        cleaned = str(query or "").strip()
        where = "account_id = ?"
        params: list[Any] = [account_id]
        if cleaned:
            pattern = f"%{_escape_like(cleaned)}%"
            where += " AND (display_name LIKE ? ESCAPE '\\' OR user_id LIKE ? ESCAPE '\\')"
            params.extend((pattern, pattern))
        params.append(max(1, min(int(limit), 500)))
        with self._read_lock:
            rows = self._read_conn.execute(
                f"""
                SELECT user_id AS uid, display_name AS name, avatar_url AS avatar_url
                FROM profiles
                WHERE {where}
                ORDER BY updated_at_ms DESC, user_id
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [
                {
                    "uid": str(row["uid"]),
                    "name": str(row["name"] or row["uid"]),
                    "avatar_url": str(row["avatar_url"] or ""),
                    "type": 0,
                }
                for row in rows
            ]

    def set_account_state(self, account_id: str, state: str) -> None:
        with self._lock:
            self.connection.execute(
                "UPDATE accounts SET state = ?, updated_at_ms = ? WHERE account_id = ?",
                (state, _now_ms(), account_id),
            )
            self._bump_write()

    set_state = set_account_state

    def delete_account(self, account_id: str) -> bool:
        with self._lock:
            cursor = self.connection.execute("DELETE FROM accounts WHERE account_id = ?", (account_id,))
            deleted = cursor.rowcount > 0
            if deleted:
                self._bump_write()
            return deleted

    def set_zalo_identity(self, account_id: str, zalo_uid: str, display_name: str) -> None:
        with self._lock:
            self.connection.execute(
                "UPDATE accounts SET zalo_uid = ?, display_name = ?, updated_at_ms = ? WHERE account_id = ?",
                (zalo_uid, display_name, _now_ms(), account_id),
            )
            self._bump_write()

    def begin_capture(self, account_id: str, started_at_ms: int) -> None:
        with self._lock:
            self.connection.execute(
                """
                UPDATE accounts
                SET capture_started_at_ms = COALESCE(capture_started_at_ms, ?), state = 'online', updated_at_ms = ?
                WHERE account_id = ?
                """,
                (started_at_ms, _now_ms(), account_id),
            )
            self._bump_write()

    def mark_disconnected(self, account_id: str) -> None:
        now = _now_ms()
        with self._lock:
            self.connection.execute(
                "UPDATE accounts SET last_disconnected_at_ms = ?, state = 'reconnecting', updated_at_ms = ? WHERE account_id = ?",
                (now, now, account_id),
            )
            self._bump_write()

    def apply_event(self, event: dict[str, Any]) -> dict[str, Any]:
        return self.apply_events_batch([event])[0]

    def apply_events_batch(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(events) > 32:
            raise ValueError("Tối đa 32 sự kiện mỗi batch")
        if not events:
            return []

        prepared: list[tuple[dict[str, Any], bytes, bytes]] = []
        for event in events:
            event_id = str(event["eventId"])
            raw = event.get("raw") if isinstance(event.get("raw"), dict) else event
            canonical = json.dumps(raw, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
            prepared.append((event, canonical, self._encrypt_json(raw, event_id.encode())))

        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                results = [
                    self._apply_event_locked(event, canonical, ciphertext)
                    for event, canonical, ciphertext in prepared
                ]
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
            if any(not result.get("duplicateEvent") for result in results):
                self._bump_write()
            thread_ids: set[str] = set()
            for event, result in zip(events, results):
                if result.get("duplicateEvent"):
                    continue
                normalized = event.get("normalized")
                event_thread_id = ""
                if isinstance(normalized, dict):
                    event_thread_id = str(normalized.get("threadId") or "")
                    if event_thread_id:
                        thread_ids.add(event_thread_id)
                message_id = str(result.get("messageId") or "")
                if message_id and not event_thread_id:
                    row = self.connection.execute(
                        "SELECT thread_id FROM messages WHERE account_id = ? AND message_id = ?",
                        (str(event["accountId"]), message_id),
                    ).fetchone()
                    if row:
                        thread_ids.add(str(row["thread_id"]))
            if thread_ids:
                with self._cache_lock:
                    for thread_id in thread_ids:
                        self._thread_rev[thread_id] = self._thread_rev.get(thread_id, 0) + 1
            return results

    def _apply_event_locked(
        self,
        event: dict[str, Any],
        canonical: bytes,
        ciphertext: bytes,
    ) -> dict[str, Any]:
        account_id = str(event["accountId"])
        event_id = str(event["eventId"])
        event_type = str(event["eventType"])
        received_at = int(event.get("receivedAtMs") or _now_ms())
        cursor = self.connection.execute(
            """
            INSERT INTO inbound_events(
                event_id, account_id, connection_id, seq, event_type, received_at_ms,
                payload_ciphertext, payload_hash, processed_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
            ON CONFLICT(event_id) DO NOTHING
            """,
            (
                event_id,
                account_id,
                str(event["connectionId"]),
                int(event["seq"]),
                event_type,
                received_at,
                ciphertext,
                hashlib.sha256(canonical).hexdigest(),
            ),
        )
        if cursor.rowcount == 0:
            return {
                "duplicateEvent": True,
                "eventId": event_id,
                "origin": str(event.get("origin") or "live"),
                "backfillRequestId": str(event.get("backfillRequestId") or ""),
                "mediaIds": [],
            }

        normalized = event.get("normalized") or {}
        if event_type == "undo":
            thread_id = str(normalized.get("threadId") or "")
            raw_targets = normalized.get("targets")
            has_explicit_targets = isinstance(raw_targets, list) and bool(raw_targets)
            targets = raw_targets if has_explicit_targets else [{
                "messageId": normalized.get("messageId"),
                "cliMsgId": normalized.get("cliMsgId"),
            }]
            message_id = ""
            resolved_thread_id = thread_id
            occurred_at = int(normalized.get("occurredAtMs") or received_at)
            for target in targets:
                if not isinstance(target, dict):
                    continue
                target_message_id = str(target.get("messageId") or "")
                target_cli_msg_id = str(target.get("cliMsgId") or "")
                if target_message_id == "0":
                    target_message_id = ""
                target_id = ""
                target_thread_id = thread_id
                resolved_message = False
                if target_message_id:
                    sql = "SELECT message_id, thread_id FROM messages WHERE account_id = ? AND message_id = ?"
                    params: list[Any] = [account_id, target_message_id]
                    if thread_id:
                        sql += " AND thread_id = ?"
                        params.append(thread_id)
                    row = self.connection.execute(sql + " LIMIT 1", params).fetchone()
                    if row:
                        target_id = str(row["message_id"])
                        target_thread_id = str(row["thread_id"])
                        resolved_message = True
                if not target_id and target_cli_msg_id and (has_explicit_targets or not target_message_id):
                    sql = "SELECT message_id, thread_id FROM messages WHERE account_id = ? AND cli_msg_id = ?"
                    params = [account_id, target_cli_msg_id]
                    if thread_id:
                        sql += " AND thread_id = ?"
                        params.append(thread_id)
                    row = self.connection.execute(
                        sql + " ORDER BY received_at_ms DESC, message_id DESC LIMIT 1",
                        params,
                    ).fetchone()
                    if row:
                        target_id = str(row["message_id"])
                        target_thread_id = str(row["thread_id"])
                        resolved_message = True
                if not target_id:
                    target_id = target_message_id or target_cli_msg_id
                if not target_id:
                    continue
                if not message_id:
                    message_id = target_id
                    resolved_thread_id = target_thread_id
                recall_keys = []
                if target_message_id or target_id != target_cli_msg_id:
                    recall_keys.append(target_id)
                if target_cli_msg_id:
                    recall_keys.append(f"cli:{target_thread_id}:{target_cli_msg_id}")
                for recall_key in dict.fromkeys(recall_keys):
                    self.connection.execute(
                        """
                        INSERT INTO recalls(account_id, message_id, event_id, recalled_at_ms)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(account_id, message_id) DO UPDATE SET recalled_at_ms = excluded.recalled_at_ms
                        """,
                        (account_id, recall_key, event_id, occurred_at),
                    )
                if resolved_message:
                    self.connection.execute(
                        """
                        UPDATE messages
                        SET is_recalled = 1,
                            recalled_at_ms = ?,
                            is_read = CASE WHEN is_self = 1 OR origin = 'backfill' THEN 1 ELSE 0 END,
                            read_at_ms = CASE WHEN is_self = 1 OR origin = 'backfill' THEN read_at_ms ELSE NULL END
                        WHERE account_id = ? AND message_id = ?
                        """,
                        (occurred_at, account_id, target_id),
                    )
                    self.connection.execute(
                        """
                        UPDATE search_documents SET is_recalled = 1
                        WHERE account_id = ? AND message_id = ?
                        """,
                        (account_id, target_id),
                    )
            if not message_id:
                raise ValueError("Thiếu messageId hoặc cliMsgId trong sự kiện undo")
            result = {
                "duplicateEvent": False,
                "mediaIds": [],
                "messageId": message_id,
                "threadId": resolved_thread_id,
            }
        elif event_type == "reaction":
            result = self._apply_reaction(account_id, normalized, received_at)
        elif event_type == "message":
            result = self._apply_message(event, normalized, received_at)
        else:
            raise ValueError("Loại sự kiện chưa được hỗ trợ")

        self.connection.execute(
            "UPDATE inbound_events SET processed_at_ms = ? WHERE event_id = ?",
            (_now_ms(), event_id),
        )
        result["eventId"] = event_id
        result["origin"] = str(event.get("origin") or "live")
        result["backfillRequestId"] = str(event.get("backfillRequestId") or "")
        return result

    def _queue_avatar_urls_locked(self, urls: list[str], now_ms: int) -> list[str]:
        queued: list[str] = []
        for raw_url in urls:
            url = str(raw_url or "").strip()
            if not url or not url.startswith("https://"):
                continue
            cursor = self.connection.execute(
                """
                INSERT INTO avatar_cache(url, state, updated_at_ms)
                VALUES (?, 'pending', ?)
                ON CONFLICT(url) DO NOTHING
                """,
                (url, now_ms),
            )
            if cursor.rowcount > 0:
                queued.append(url)
            else:
                row = self.connection.execute(
                    "SELECT state FROM avatar_cache WHERE url = ?",
                    (url,),
                ).fetchone()
                if row and row["state"] in {"pending", "retry_wait"}:
                    queued.append(url)
        return queued

    def _apply_reaction(self, account_id: str, normalized: dict[str, Any], received_at: int) -> dict[str, Any]:
        message_id = str(normalized.get("messageId") or "")
        if not message_id:
            raise ValueError("Thiếu messageId trong sự kiện reaction")
        actor_id = str(normalized.get("senderId") or "unknown")
        icon = str(normalized.get("icon") or "").strip()
        occurred_at = int(normalized.get("occurredAtMs") or received_at)
        if normalized.get("isRemove") or not icon:
            if icon:
                self.connection.execute(
                    "DELETE FROM message_reactions WHERE account_id = ? AND message_id = ? AND actor_id = ? AND icon = ?",
                    (account_id, message_id, actor_id, icon),
                )
            else:
                self.connection.execute(
                    "DELETE FROM message_reactions WHERE account_id = ? AND message_id = ? AND actor_id = ?",
                    (account_id, message_id, actor_id),
                )
        else:
            self.connection.execute(
                """
                INSERT INTO message_reactions(account_id, message_id, actor_id, icon, updated_at_ms)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account_id, message_id, actor_id, icon) DO UPDATE SET
                    updated_at_ms = MAX(message_reactions.updated_at_ms, excluded.updated_at_ms)
                """,
                (account_id, message_id, actor_id, icon, occurred_at),
            )
        return {"duplicateEvent": False, "mediaIds": [], "avatarUrls": [], "messageId": message_id}

    def _apply_message(self, event: dict[str, Any], normalized: dict[str, Any], received_at: int) -> dict[str, Any]:
        account_id = str(event["accountId"])
        is_self = bool(normalized.get("isSelf"))
        message_id = str(normalized.get("messageId") or "")
        thread_id = str(normalized.get("threadId") or "")
        if not message_id or not thread_id:
            raise ValueError("Tin nhắn thiếu messageId hoặc threadId")
        thread_kind = "group" if normalized.get("threadKind") == "group" else "user"
        sender_id = str(normalized.get("senderId") or "")
        sender_name = str(normalized.get("senderName") or "")
        sender_avatar = str(normalized.get("senderAvatar") or "")
        raw = event.get("raw") or {}
        raw_data = raw.get("data") if isinstance(raw.get("data"), dict) else {}

        dir_row = self.connection.execute(
            "SELECT * FROM thread_directory WHERE account_id = ? AND thread_id = ?",
            (account_id, thread_id),
        ).fetchone()
        dir_info = dict(dir_row) if dir_row else {}

        if not sender_name and sender_id:
            prof_row = self.connection.execute(
                "SELECT display_name, avatar_url FROM profiles WHERE account_id = ? AND user_id = ?",
                (account_id, sender_id),
            ).fetchone()
            if prof_row:
                sender_name = str(prof_row["display_name"] or sender_name)
                if not sender_avatar:
                    sender_avatar = str(prof_row["avatar_url"] or "")

        explicit_thread_name = str(
            normalized.get("threadName")
            or raw_data.get("threadName")
            or raw_data.get("name")
            or dir_info.get("name")
            or ""
        )
        thread_name = explicit_thread_name or (thread_id if thread_kind == "group" else sender_name)
        thread_avatar = str(normalized.get("threadAvatar") or dir_info.get("avatar_url") or "")
        member_count = int(normalized.get("threadMemberCount") or dir_info.get("member_count") or 0)
        member_avatars_raw = normalized.get("threadMemberAvatars")
        if isinstance(member_avatars_raw, list) and member_avatars_raw:
            member_avatars_json = json.dumps([str(u) for u in member_avatars_raw[:4] if u], ensure_ascii=False)
        else:
            member_avatars_json = str(dir_info.get("member_avatars_json") or "[]")
        admin_ids_raw = normalized.get("threadAdminIds")
        if isinstance(admin_ids_raw, list) and admin_ids_raw:
            admin_ids_json = json.dumps([str(a) for a in admin_ids_raw if a], ensure_ascii=False)
        else:
            admin_ids_json = str(dir_info.get("admin_ids_json") or "[]")

        server_ts = normalized.get("serverTsMs")
        server_ts = int(server_ts) if server_ts is not None else None
        sort_ts = server_ts if server_ts is not None else received_at

        self.connection.execute(
            """
            INSERT INTO conversations(
                account_id, thread_id, kind, name, avatar_url, member_count, member_avatars_json, admin_ids_json,
                last_message_id, last_event_at_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, thread_id) DO UPDATE SET
                kind = excluded.kind,
                name = CASE
                    WHEN excluded.name != '' AND excluded.name != excluded.thread_id THEN excluded.name
                    WHEN conversations.name != '' THEN conversations.name
                    ELSE excluded.name
                END,
                avatar_url = CASE WHEN excluded.avatar_url != '' THEN excluded.avatar_url ELSE conversations.avatar_url END,
                member_count = CASE WHEN excluded.member_count > 0 THEN excluded.member_count ELSE conversations.member_count END,
                member_avatars_json = CASE
                    WHEN excluded.member_avatars_json != '[]' THEN excluded.member_avatars_json
                    ELSE conversations.member_avatars_json
                END,
                admin_ids_json = CASE
                    WHEN excluded.admin_ids_json != '[]' THEN excluded.admin_ids_json
                    ELSE conversations.admin_ids_json
                END,
                last_message_id = CASE WHEN excluded.last_event_at_ms >= conversations.last_event_at_ms
                    THEN excluded.last_message_id ELSE conversations.last_message_id END,
                last_event_at_ms = MAX(conversations.last_event_at_ms, excluded.last_event_at_ms)
            """,
            (
                account_id,
                thread_id,
                thread_kind,
                thread_name,
                thread_avatar,
                member_count,
                member_avatars_json,
                admin_ids_json,
                message_id,
                sort_ts,
            ),
        )

        if sender_id and (sender_name or sender_avatar):
            self.connection.execute(
                """
                INSERT INTO profiles(account_id, user_id, display_name, avatar_url, updated_at_ms)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account_id, user_id) DO UPDATE SET
                    display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE profiles.display_name END,
                    avatar_url = CASE WHEN excluded.avatar_url != '' THEN excluded.avatar_url ELSE profiles.avatar_url END,
                    updated_at_ms = excluded.updated_at_ms
                """,
                (account_id, sender_id, sender_name, sender_avatar, received_at),
            )

        mentions = normalized.get("mentions")
        mentions_json = json.dumps(mentions, ensure_ascii=False) if isinstance(mentions, list) and mentions else "[]"

        quote = normalized.get("quote")
        quote_ciphertext = self._encrypt_json(quote, f"{account_id}:{message_id}:quote".encode()) if quote else None
        cli_msg_id = str(normalized.get("cliMsgId") or "")
        recalled = self.connection.execute(
            "SELECT recalled_at_ms FROM recalls WHERE account_id = ? AND message_id IN (?, ?)",
            (account_id, message_id, f"cli:{thread_id}:{cli_msg_id}"),
        ).fetchone()
        cursor = self.connection.execute(
            """
            INSERT INTO messages(
                account_id, message_id, event_id, thread_id, sender_id, sender_name, sender_avatar_url, server_ts_ms,
                received_at_ms, kind, text, quote_ciphertext, mentions_json, origin, is_self, direction, cli_msg_id,
                delivery_status, client_request_id, is_recalled, is_read, parser_version
            ) VALUES (?, ?, ?, ?,
                      ?, ?, ?, ?,
                      ?, ?, ?, ?,
                      ?, ?, ?, ?,
                      ?, ?, ?, ?,
                      ?, ?)
            ON CONFLICT(account_id, message_id) DO NOTHING
            """,
            (
                account_id,
                message_id,
                str(event["eventId"]),
                thread_id,
                sender_id,
                sender_name,
                sender_avatar,
                server_ts,
                received_at,
                str(normalized.get("kind") or "unknown"),
                str(normalized.get("text") or ""),
                quote_ciphertext,
                mentions_json,
                str(event.get("origin") or "live"),
                1 if is_self else 0,
                "outgoing" if is_self else "incoming",
                str(normalized.get("cliMsgId") or ""),
                str(normalized.get("deliveryStatus") or "sending") if is_self else "received",
                str(normalized.get("clientRequestId") or "") if is_self else "",
                1 if recalled else 0,
                1 if is_self or str(event.get("origin") or "live") == "backfill" else 0,
                int(event.get("parserVersion") or 1),
            ),
        )
        inserted = cursor.rowcount > 0
        if recalled:
            self.connection.execute(
                """
                UPDATE messages
                SET is_recalled = 1,
                    recalled_at_ms = ?,
                    is_read = CASE WHEN is_self = 1 OR origin = 'backfill' THEN 1 ELSE 0 END,
                    read_at_ms = CASE WHEN is_self = 1 OR origin = 'backfill' THEN read_at_ms ELSE NULL END
                WHERE account_id = ? AND message_id = ?
                """,
                (int(recalled["recalled_at_ms"]), account_id, message_id),
            )
            self.connection.execute(
                "UPDATE search_documents SET is_recalled = 1 WHERE account_id = ? AND message_id = ?",
                (account_id, message_id),
            )
        media_ids: list[str] = []
        for index, item in enumerate(normalized.get("media") or []):
            scope = "quote" if item.get("scope") == "quote" else "message"
            ordinal = int(item.get("ordinal", index))
            media_id = _stable_id(account_id, message_id, scope, ordinal)
            candidates = [str(url) for url in item.get("candidates") or [] if url]
            local_relative_path: str | None = None
            if not candidates and item.get("localRelativePath") not in (None, ""):
                local_relative_path = _safe_relative_media_path(item.get("localRelativePath"))
            if not candidates and local_relative_path is None:
                continue
            metadata = item.get("metadata") or {}
            self.connection.execute(
                """
                INSERT INTO media(
                    media_id, account_id, message_id, scope, ordinal, kind, original_name,
                    declared_mime, declared_size, detected_mime, size_bytes, sha256, relative_path, state,
                    candidates_ciphertext, metadata_ciphertext, updated_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, message_id, scope, ordinal) DO NOTHING
                """,
                (
                    media_id,
                    account_id,
                    message_id,
                    scope,
                    ordinal,
                    str(item.get("kind") or "file"),
                    str(item.get("originalName") or ""),
                    str(item.get("declaredMime") or ""),
                    int(item["declaredSize"]) if item.get("declaredSize") else None,
                    str(item.get("declaredMime") or "") if local_relative_path is not None else "",
                    int(item["declaredSize"]) if local_relative_path is not None and item.get("declaredSize") else None,
                    str(item.get("sha256") or "") if local_relative_path is not None else None,
                    local_relative_path,
                    "downloaded" if local_relative_path is not None else "pending",
                    self._encrypt_json(candidates, media_id.encode()),
                    self._encrypt_json(metadata, media_id.encode()),
                    _now_ms(),
                ),
            )
            media_ids.append(media_id)

        avatar_candidates: list[str] = []
        if thread_avatar:
            avatar_candidates.append(thread_avatar)
        if sender_avatar:
            avatar_candidates.append(sender_avatar)
        try:
            for item in json.loads(member_avatars_json):
                if isinstance(item, str) and item:
                    avatar_candidates.append(item)
        except Exception:
            pass
        avatar_urls = self._queue_avatar_urls_locked(avatar_candidates, received_at)
        return {
            "duplicateEvent": False,
            "inserted": inserted,
            "messageId": message_id,
            "threadId": thread_id,
            "threadKind": thread_kind,
            "isSelf": is_self,
            "senderId": sender_id,
            "senderName": sender_name,
            "kind": str(normalized.get("kind") or "unknown"),
            "text": str(normalized.get("text") or ""),
            "mentions": mentions if isinstance(mentions, list) else [],
            "cliMsgId": str(normalized.get("cliMsgId") or ""),
            "serverTsMs": server_ts,
            "receivedAtMs": received_at,
            "origin": str(event.get("origin") or "live"),
            "mediaIds": media_ids,
            "avatarUrls": avatar_urls,
        }

    def apply_metadata_update(self, account_id: str, payload: dict[str, Any]) -> list[str]:
        now = _now_ms()
        avatar_candidates: list[str] = []
        message_thread_ids: set[str] = set()
        account_avatar = str(payload.get("accountAvatar") or "").strip()
        users = payload.get("users") if isinstance(payload.get("users"), list) else []
        conversations = payload.get("conversations") if isinstance(payload.get("conversations"), list) else []

        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                if account_avatar:
                    self.connection.execute(
                        "UPDATE accounts SET avatar_url = ?, updated_at_ms = ? WHERE account_id = ?",
                        (account_avatar, now, account_id),
                    )
                    avatar_candidates.append(account_avatar)

                for user in users:
                    if not isinstance(user, dict):
                        continue
                    uid = str(user.get("userId") or "").strip()
                    if not uid:
                        continue
                    dname = str(user.get("displayName") or "").strip()
                    avt = str(user.get("avatarUrl") or "").strip()
                    self.connection.execute(
                        """
                        INSERT INTO profiles(account_id, user_id, display_name, avatar_url, updated_at_ms)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(account_id, user_id) DO UPDATE SET
                            display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE profiles.display_name END,
                            avatar_url = CASE WHEN excluded.avatar_url != '' THEN excluded.avatar_url ELSE profiles.avatar_url END,
                            updated_at_ms = excluded.updated_at_ms
                        """,
                        (account_id, uid, dname, avt, now),
                    )
                    if avt:
                        used = self.connection.execute(
                            "SELECT 1 FROM messages WHERE account_id = ? AND sender_id = ? LIMIT 1",
                            (account_id, uid),
                        ).fetchone()
                        if used:
                            avatar_candidates.append(avt)
                        if dname:
                            self.connection.execute(
                                "UPDATE messages SET sender_name = ? WHERE account_id = ? AND sender_id = ? AND (sender_name = '' OR sender_name = sender_id)",
                                (dname, account_id, uid),
                            )
                            message_thread_ids.update(
                                str(row[0])
                                for row in self.connection.execute(
                                    "SELECT DISTINCT thread_id FROM messages WHERE account_id = ? AND sender_id = ?",
                                    (account_id, uid),
                                ).fetchall()
                            )

                for conv in conversations:
                    if not isinstance(conv, dict):
                        continue
                    tid = str(conv.get("threadId") or "").strip()
                    if not tid:
                        continue
                    kind = "group" if conv.get("kind") == "group" else "user"
                    name = str(conv.get("name") or "").strip()
                    avt = str(conv.get("avatarUrl") or "").strip()
                    member_count = int(conv.get("memberCount") or 0)
                    mem_avts = conv.get("memberAvatars") if isinstance(conv.get("memberAvatars"), list) else []
                    mem_avts_json = json.dumps([str(u) for u in mem_avts[:4] if u], ensure_ascii=False)
                    admin_ids = conv.get("adminIds") if isinstance(conv.get("adminIds"), list) else []
                    admin_ids_json = json.dumps([str(a) for a in admin_ids if a], ensure_ascii=False)

                    self.connection.execute(
                        """
                        INSERT INTO thread_directory(
                            account_id, thread_id, kind, name, avatar_url, member_count,
                            member_avatars_json, admin_ids_json, updated_at_ms
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(account_id, thread_id) DO UPDATE SET
                            kind = excluded.kind,
                            name = CASE WHEN excluded.name != '' THEN excluded.name ELSE thread_directory.name END,
                            avatar_url = CASE WHEN excluded.avatar_url != '' THEN excluded.avatar_url ELSE thread_directory.avatar_url END,
                            member_count = CASE WHEN excluded.member_count > 0 THEN excluded.member_count ELSE thread_directory.member_count END,
                            member_avatars_json = CASE
                                WHEN excluded.member_avatars_json != '[]' THEN excluded.member_avatars_json
                                ELSE thread_directory.member_avatars_json
                            END,
                            admin_ids_json = CASE
                                WHEN excluded.admin_ids_json != '[]' THEN excluded.admin_ids_json
                                ELSE thread_directory.admin_ids_json
                            END,
                            updated_at_ms = excluded.updated_at_ms
                        """,
                        (account_id, tid, kind, name, avt, member_count, mem_avts_json, admin_ids_json, now),
                    )
                    updated = self.connection.execute(
                        """
                        UPDATE conversations SET
                            name = CASE WHEN ? != '' THEN ? ELSE name END,
                            avatar_url = CASE WHEN ? != '' THEN ? ELSE avatar_url END,
                            member_count = CASE WHEN ? > 0 THEN ? ELSE member_count END,
                            member_avatars_json = CASE WHEN ? != '[]' THEN ? ELSE member_avatars_json END,
                            admin_ids_json = CASE WHEN ? != '[]' THEN ? ELSE admin_ids_json END
                        WHERE account_id = ? AND thread_id = ?
                        """,
                        (
                            name, name,
                            avt, avt,
                            member_count, member_count,
                            mem_avts_json, mem_avts_json,
                            admin_ids_json, admin_ids_json,
                            account_id, tid,
                        ),
                    )
                    if updated.rowcount > 0:
                        message_thread_ids.add(tid)
                        if avt:
                            avatar_candidates.append(avt)
                        for m_url in mem_avts[:4]:
                            if isinstance(m_url, str) and m_url:
                                avatar_candidates.append(m_url)

                queued = self._queue_avatar_urls_locked(avatar_candidates, now)
                self.connection.execute("COMMIT")
                self._bump_write()
                if message_thread_ids:
                    with self._cache_lock:
                        for thread_id in message_thread_ids:
                            self._thread_rev[thread_id] = self._thread_rev.get(thread_id, 0) + 1
                return queued
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise

    def _avatar_map_locked(
        self,
        conn: sqlite3.Connection,
        urls: list[str],
    ) -> dict[str, dict[str, str]]:
        unique = [u for u in dict.fromkeys(str(x or "").strip() for x in urls) if u]
        if not unique:
            return {}
        result: dict[str, dict[str, str]] = {}
        for idx in range(0, len(unique), 400):
            chunk = unique[idx : idx + 400]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT url, sha256, relative_path, state FROM avatar_cache WHERE url IN ({placeholders}) AND state = 'downloaded' AND relative_path != ''",
                chunk,
            ).fetchall()
            for row in rows:
                result[str(row["url"])] = {
                    "sha256": str(row["sha256"]),
                    "path": str(row["relative_path"]),
                }
        return result

    def avatar_paths(self, urls: list[str]) -> dict[str, str]:
        """Trả về map url → đường dẫn tương đối của avatar đã tải xong."""
        with self._read_lock:
            mapping = self._avatar_map_locked(self._read_conn, urls)
        return {url: info["path"] for url, info in mapping.items() if info.get("path")}

    def unread_count(self, account_id: str) -> int:
        with self._read_lock:
            token = self._db_version_token()
            key = (account_id, *token)
            with self._cache_lock:
                cached = self._unread_cache.get(key)
            if cached is not None:
                return cached
            row = self._read_conn.execute(
                "SELECT COALESCE(SUM(unread_count), 0) FROM conversations WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            count = int(row[0] or 0)
            with self._cache_lock:
                if len(self._unread_cache) >= 512:
                    self._unread_cache.pop(next(iter(self._unread_cache)))
                self._unread_cache[key] = count
            return count

    def mark_thread_read(self, account_id: str, thread_id: str) -> int:
        now = _now_ms()
        with self._lock:
            cursor = self.connection.execute(
                "UPDATE messages SET is_read = 1, read_at_ms = ? WHERE account_id = ? AND thread_id = ? AND is_read = 0",
                (now, account_id, thread_id),
            )
            changed = cursor.rowcount
            if changed:
                self._bump_write(thread_id)
            return changed

    def mark_thread_unread(self, account_id: str, thread_id: str) -> int:
        with self._lock:
            row = self.connection.execute(
                """
                SELECT message_id FROM messages
                WHERE account_id = ? AND thread_id = ?
                ORDER BY COALESCE(server_ts_ms, received_at_ms) DESC, received_at_ms DESC, message_id DESC
                LIMIT 1
                """,
                (account_id, thread_id),
            ).fetchone()
            if not row:
                return 0
            cursor = self.connection.execute(
                "UPDATE messages SET is_read = 0, read_at_ms = NULL WHERE account_id = ? AND message_id = ?",
                (account_id, row["message_id"]),
            )
            changed = cursor.rowcount
            if changed:
                self._bump_write(thread_id)
            return changed

    def mark_message_read(self, account_id: str, message_id: str, is_read: bool = True) -> int:
        now = _now_ms() if is_read else None
        with self._lock:
            row = self.connection.execute(
                "SELECT thread_id FROM messages WHERE account_id = ? AND message_id = ?",
                (account_id, message_id),
            ).fetchone()
            cursor = self.connection.execute(
                "UPDATE messages SET is_read = ?, read_at_ms = ? WHERE account_id = ? AND message_id = ?",
                (1 if is_read else 0, now, account_id, message_id),
            )
            changed = cursor.rowcount
            if changed:
                self._bump_write(str(row["thread_id"]) if row else None)
            return changed

    def update_message_delivery(self, account_id: str, message_id: str, status: str) -> int:
        status = str(status or "")
        if status not in {"sending", "sent", "failed"}:
            raise ValueError("Trạng thái gửi tin nhắn không hợp lệ")
        with self._lock:
            row = self.connection.execute(
                "SELECT thread_id FROM messages WHERE account_id = ? AND message_id = ?",
                (account_id, message_id),
            ).fetchone()
            if not row:
                return 0
            cursor = self.connection.execute(
                """
                UPDATE messages SET delivery_status = ?
                WHERE account_id = ? AND message_id = ? AND delivery_status != ?
                """,
                (status, account_id, message_id, status),
            )
            changed = cursor.rowcount
            if changed:
                self._bump_write(str(row["thread_id"]))
            return changed

    def mark_all_read(self, account_id: str) -> int:
        now = _now_ms()
        with self._lock:
            rows = self.connection.execute(
                "SELECT DISTINCT thread_id FROM messages WHERE account_id = ? AND is_read = 0",
                (account_id,),
            ).fetchall()
            cursor = self.connection.execute(
                "UPDATE messages SET is_read = 1, read_at_ms = ? WHERE account_id = ? AND is_read = 0",
                (now, account_id),
            )
            changed = cursor.rowcount
            if changed:
                self._bump_write()
                with self._cache_lock:
                    for row in rows:
                        thread_id = str(row["thread_id"])
                        self._thread_rev[thread_id] = self._thread_rev.get(thread_id, 0) + 1
            return changed

    def list_conversations(
        self,
        account_id: str,
        limit: int | None = None,
        before: tuple[int, str] | None = None,
        recalled_only: bool = False,
        search_query: str = "",
        unread_only: bool = False,
    ) -> list[dict[str, Any]]:
        where = "c.account_id = ?"
        params: list[Any] = [account_id]
        if before:
            where += " AND (c.last_event_at_ms, c.thread_id) < (?, ?)"
            params.extend(before)
        if recalled_only:
            where += " AND c.recalled_count > 0"
        if unread_only:
            where += " AND c.unread_count > 0"
        cleaned = search_query.strip()
        if cleaned:
            pattern = f"%{_escape_like(cleaned)}%"
            where += (
                " AND (COALESCE(NULLIF(c.name, ''), NULLIF(td.name, ''), NULLIF(pr.display_name, ''), c.thread_id) LIKE ? ESCAPE '\\' "
                "OR c.thread_id LIKE ? ESCAPE '\\' OR c.thread_id IN ("
                "SELECT searched.thread_id FROM messages searched WHERE searched.account_id = ? "
                "AND (searched.text LIKE ? ESCAPE '\\' OR searched.sender_name LIKE ? ESCAPE '\\')))"
            )
            params.extend((pattern, pattern, account_id, pattern, pattern))
        limit_sql = ""
        effective_limit = max(1, min(int(limit), 1000)) if limit is not None else None
        if effective_limit is not None:
            limit_sql = " LIMIT ?"
            params.append(effective_limit)
        with self._read_lock:
            token = self._db_version_token()
            cache_key = (
                account_id,
                effective_limit,
                tuple(before) if before else None,
                bool(recalled_only),
                cleaned,
                bool(unread_only),
                *token,
            )
            with self._cache_lock:
                cached = self._conv_cache.get(cache_key)
                if cached is not None:
                    self._conv_cache.move_to_end(cache_key)
            if cached is not None:
                return [dict(conv) for conv in cached]
            rows = self._read_conn.execute(
                f"""
                SELECT
                    c.*,
                    COALESCE(NULLIF(c.avatar_url, ''), NULLIF(td.avatar_url, ''), NULLIF(pr.avatar_url, ''), '') AS resolved_avatar_url,
                    COALESCE(NULLIF(c.name, ''), NULLIF(td.name, ''), NULLIF(pr.display_name, ''), c.thread_id) AS resolved_name,
                    CASE WHEN c.member_count > 0 THEN c.member_count ELSE COALESCE(td.member_count, 0) END AS resolved_member_count,
                    CASE WHEN c.member_avatars_json != '[]' THEN c.member_avatars_json ELSE COALESCE(td.member_avatars_json, '[]') END AS resolved_member_avatars_json,
                    CASE WHEN c.admin_ids_json != '[]' THEN c.admin_ids_json ELSE COALESCE(td.admin_ids_json, '[]') END AS resolved_admin_ids_json,
                    m.text AS last_text,
                    m.kind AS last_kind,
                    m.is_recalled AS last_recalled,
                    m.sender_name AS last_sender_name,
                    COALESCE(m.server_ts_ms, m.received_at_ms, c.last_event_at_ms) AS last_ts_ms,
                    c.message_count,
                    c.recalled_count,
                    c.unread_count,
                    COALESCE(cs.is_pinned, 0) AS is_pinned,
                    COALESCE(cs.is_muted, 0) AS is_muted,
                    cs.mute_until_ms,
                    COALESCE(cs.is_hidden, 0) AS is_hidden,
                    COALESCE(cs.is_archived, 0) AS is_archived,
                    COALESCE(cs.unread_marked, 0) AS unread_marked,
                    cs.labels_json
                FROM conversations c
                LEFT JOIN thread_directory td
                    ON td.account_id = c.account_id AND td.thread_id = c.thread_id
                LEFT JOIN profiles pr
                    ON pr.account_id = c.account_id AND pr.user_id = c.thread_id AND c.kind = 'user'
                LEFT JOIN messages m
                    ON m.account_id = c.account_id AND m.message_id = c.last_message_id
                LEFT JOIN conversation_states cs
                    ON cs.account_id = c.account_id AND cs.thread_id = c.thread_id
                WHERE {where}
                ORDER BY COALESCE(cs.is_pinned, 0) DESC, c.last_event_at_ms DESC, c.thread_id{limit_sql}
                """,
                params,
            ).fetchall()
            convs = [dict(row) for row in rows]
            all_urls: list[str] = []
            for conv in convs:
                if conv.get("resolved_name"):
                    conv["name"] = conv["resolved_name"]
                if conv.get("resolved_avatar_url"):
                    conv["avatar_url"] = conv["resolved_avatar_url"]
                    all_urls.append(str(conv["resolved_avatar_url"]))
                conv["member_count"] = int(conv.get("resolved_member_count") or 0)
                try:
                    mem_urls = [str(u) for u in json.loads(conv.get("resolved_member_avatars_json") or "[]") if u]
                except Exception:
                    mem_urls = []
                conv["_mem_urls"] = mem_urls
                all_urls.extend(mem_urls)
                try:
                    conv["admin_ids"] = [str(a) for a in json.loads(conv.get("resolved_admin_ids_json") or "[]") if a]
                except Exception:
                    conv["admin_ids"] = []
                try:
                    conv["labels"] = json.loads(conv.get("labels_json") or "[]")
                except Exception:
                    conv["labels"] = []
            avatar_map = self._avatar_map_locked(self._read_conn, all_urls)
            for conv in convs:
                avt_info = avatar_map.get(str(conv.get("avatar_url") or ""))
                conv["avatar_path"] = avt_info["path"] if avt_info else str(conv.get("avatar_path") or "")
                conv["avatar_sha256"] = avt_info["sha256"] if avt_info else ""
                mem_resolved: list[dict[str, str]] = []
                for m_url in conv.pop("_mem_urls", []):
                    info = avatar_map.get(m_url)
                    if info:
                        mem_resolved.append({"url": m_url, "path": info["path"], "sha256": info["sha256"]})
                conv["member_avatars"] = mem_resolved
            with self._cache_lock:
                self._conv_cache[cache_key] = [dict(conv) for conv in convs]
                self._conv_cache.move_to_end(cache_key)
                while len(self._conv_cache) > 128:
                    self._conv_cache.popitem(last=False)
            return convs

    def matching_threads_for_query(self, account_id: str, query: str) -> set[str]:
        cleaned = query.strip()
        if not cleaned:
            return set()
        pattern = f"%{_escape_like(cleaned)}%"
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT DISTINCT thread_id FROM messages
                WHERE account_id = ? AND (text LIKE ? ESCAPE '\\' OR sender_name LIKE ? ESCAPE '\\')
                """,
                (account_id, pattern, pattern),
            ).fetchall()
            return {str(row[0]) for row in rows}

    def archive_summary(self, account_id: str) -> dict[str, int]:
        with self._read_lock:
            token = self._db_version_token()
            key = (account_id, *token)
            with self._cache_lock:
                cached = self._summary_cache.get(key)
            if cached is not None:
                return dict(cached)
            row = self._read_conn.execute(
                """
                SELECT
                    COUNT(*) AS conversations,
                    COALESCE(SUM(message_count), 0) AS messages,
                    COALESCE(SUM(recalled_count), 0) AS recalled
                FROM conversations WHERE account_id = ?
                """,
                (account_id,),
            ).fetchone()
            summary = {
                "conversations": int(row["conversations"] or 0),
                "messages": int(row["messages"] or 0),
                "recalled": int(row["recalled"] or 0),
            }
            with self._cache_lock:
                if len(self._summary_cache) >= 512:
                    self._summary_cache.pop(next(iter(self._summary_cache)))
                self._summary_cache[key] = dict(summary)
            return summary

    def count_thread_messages(
        self,
        account_id: str,
        thread_id: str,
        recalled_only: bool = False,
        search_query: str = "",
    ) -> int:
        params: list[Any] = [account_id, thread_id]
        where = ""
        if recalled_only:
            where += " AND is_recalled = 1"
        cleaned = search_query.strip()
        if cleaned:
            pattern = f"%{_escape_like(cleaned)}%"
            where += " AND (text LIKE ? ESCAPE '\\' OR sender_name LIKE ? ESCAPE '\\')"
            params.extend((pattern, pattern))
        with self._read_lock:
            row = self._read_conn.execute(
                f"SELECT COUNT(*) FROM messages WHERE account_id = ? AND thread_id = ?{where}",
                params,
            ).fetchone()
            return int(row[0])

    def list_thread_senders(self, account_id: str, thread_id: str) -> list[dict[str, Any]]:
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT
                    m.sender_id,
                    COALESCE(
                        NULLIF(MAX(NULLIF(m.sender_name, '')), ''),
                        NULLIF(MAX(pr.display_name), ''),
                        m.sender_id
                    ) AS display_name,
                    COALESCE(
                        NULLIF(MAX(NULLIF(m.sender_avatar_url, '')), ''),
                        NULLIF(MAX(pr.avatar_url), ''),
                        ''
                    ) AS avatar_url
                FROM messages m
                LEFT JOIN profiles pr
                    ON pr.account_id = m.account_id AND pr.user_id = m.sender_id
                WHERE m.account_id = ? AND m.thread_id = ?
                GROUP BY m.sender_id
                ORDER BY display_name COLLATE NOCASE, m.sender_id
                """,
                (account_id, thread_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def search_thread_messages(
        self,
        account_id: str,
        thread_id: str,
        query: str,
        *,
        sender_id: str | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        cursor: tuple[int, int, str] | None = None,
        limit: int = 30,
    ) -> dict[str, Any]:
        cleaned = str(query or "").strip()
        folded_query = fold_search_text(cleaned)
        page_size = max(1, min(int(limit), 100))
        if not folded_query:
            return {
                "messages": [],
                "next_cursor": None,
                "has_more": False,
                "thread_version": self.thread_version(thread_id),
            }

        normalized_cursor = None
        if isinstance(cursor, (tuple, list)) and len(cursor) == 3:
            normalized_cursor = (int(cursor[0]), int(cursor[1]), str(cursor[2]))
        before = normalized_cursor
        matched: list[dict[str, Any]] = []
        has_more = False
        chunk_size = 200

        while True:
            params: list[Any] = [account_id, thread_id]
            where = ""
            if sender_id:
                where += " AND m.sender_id = ?"
                params.append(str(sender_id))
            if start_ms is not None:
                where += " AND COALESCE(m.server_ts_ms, m.received_at_ms) >= ?"
                params.append(int(start_ms))
            if end_ms is not None:
                where += " AND COALESCE(m.server_ts_ms, m.received_at_ms) < ?"
                params.append(int(end_ms))
            if before is not None:
                where += " AND (COALESCE(m.server_ts_ms, m.received_at_ms), m.received_at_ms, m.message_id) < (?, ?, ?)"
                params.extend(before)
            params.append(chunk_size)
            with self._read_lock:
                rows = self._read_conn.execute(
                    f"""
                    SELECT
                        m.*,
                        COALESCE(NULLIF(m.sender_name, ''), NULLIF(pr.display_name, ''), m.sender_id) AS resolved_sender_name,
                        COALESCE(NULLIF(m.sender_avatar_url, ''), NULLIF(pr.avatar_url, ''), '') AS resolved_sender_avatar_url
                    FROM messages m
                    LEFT JOIN profiles pr
                        ON pr.account_id = m.account_id AND pr.user_id = m.sender_id
                    WHERE m.account_id = ? AND m.thread_id = ?{where}
                    ORDER BY COALESCE(m.server_ts_ms, m.received_at_ms) DESC, m.received_at_ms DESC, m.message_id DESC
                    LIMIT ?
                    """,
                    params,
                ).fetchall()
            if not rows:
                break
            scan_cursor = before
            for row in rows:
                raw = dict(row)
                event_at = raw.get("server_ts_ms")
                if event_at is None:
                    event_at = raw.get("received_at_ms") or 0
                key = (
                    int(event_at),
                    int(raw.get("received_at_ms") or 0),
                    str(raw.get("message_id") or ""),
                )
                haystack = fold_search_text(
                    f"{raw.get('text') or ''} {raw.get('resolved_sender_name') or ''}"
                )
                is_match = folded_query in haystack
                if is_match and len(matched) >= page_size:
                    has_more = True
                    break
                scan_cursor = key
                if is_match:
                    matched.append(raw)
            if has_more or len(rows) < chunk_size:
                break
            before = scan_cursor

        with self._read_lock:
            messages = self._enrich_messages(
                self._read_conn,
                account_id,
                thread_id,
                matched,
            )
        return {
            "messages": messages,
            "next_cursor": scan_cursor if has_more else None,
            "has_more": has_more,
            "thread_version": self.thread_version(thread_id),
        }

    def get_message(self, account_id: str, message_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT
                    m.*,
                    COALESCE(NULLIF(m.sender_name, ''), NULLIF(pr.display_name, ''), m.sender_id) AS resolved_sender_name,
                    COALESCE(NULLIF(m.sender_avatar_url, ''), NULLIF(pr.avatar_url, ''), '') AS resolved_sender_avatar_url
                FROM messages m
                LEFT JOIN profiles pr
                    ON pr.account_id = m.account_id AND pr.user_id = m.sender_id
                WHERE m.account_id = ? AND m.message_id = ?
                """,
                (account_id, message_id),
            ).fetchone()
            if not row:
                return None
            message = dict(row)
            return self._enrich_messages(
                self._read_conn,
                account_id,
                str(message["thread_id"]),
                [message],
            )[0]

    def list_messages(
        self,
        account_id: str,
        thread_id: str,
        limit: int = 100,
        before: tuple[int, int, str] | None = None,
        after: tuple[int, int, str] | None = None,
        recalled_only: bool = False,
        search_query: str = "",
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        params: list[Any] = [account_id, thread_id]
        where = ""
        if before:
            where += " AND (COALESCE(server_ts_ms, received_at_ms), received_at_ms, message_id) < (?, ?, ?)"
            params.extend(before)
        if after:
            where += " AND (COALESCE(server_ts_ms, received_at_ms), received_at_ms, message_id) > (?, ?, ?)"
            params.extend(after)
        if recalled_only:
            where += " AND is_recalled = 1"
        cleaned = search_query.strip()
        if cleaned:
            pattern = f"%{_escape_like(cleaned)}%"
            where += " AND (text LIKE ? ESCAPE '\\' OR sender_name LIKE ? ESCAPE '\\')"
            params.extend((pattern, pattern))
        params.append(limit)
        with self._read_lock:
            rows = self._read_conn.execute(
                f"""
                SELECT
                    m.*,
                    COALESCE(NULLIF(m.sender_name, ''), NULLIF(pr.display_name, ''), m.sender_id) AS resolved_sender_name,
                    COALESCE(NULLIF(m.sender_avatar_url, ''), NULLIF(pr.avatar_url, ''), '') AS resolved_sender_avatar_url
                FROM messages m
                LEFT JOIN profiles pr
                    ON pr.account_id = m.account_id AND pr.user_id = m.sender_id
                WHERE m.account_id = ? AND m.thread_id = ?{where}
                ORDER BY COALESCE(m.server_ts_ms, m.received_at_ms) DESC, m.received_at_ms DESC, m.message_id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            messages = [dict(row) for row in reversed(rows)]
            return self._enrich_messages(self._read_conn, account_id, thread_id, messages)

    def list_messages_in_range(
        self,
        account_id: str,
        thread_id: str,
        *,
        after_ms: int,
        before_ms: int,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        """Lấy tin nhắn thật trong khoảng thời gian [after_ms, before_ms) theo thứ tự thời gian."""
        safe_limit = max(1, min(int(limit or 40), 200))
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT
                    m.*,
                    COALESCE(NULLIF(m.sender_name, ''), NULLIF(pr.display_name, ''), m.sender_id) AS resolved_sender_name,
                    COALESCE(NULLIF(m.sender_avatar_url, ''), NULLIF(pr.avatar_url, ''), '') AS resolved_sender_avatar_url
                FROM messages m
                LEFT JOIN profiles pr
                    ON pr.account_id = m.account_id AND pr.user_id = m.sender_id
                WHERE m.account_id = ? AND m.thread_id = ?
                  AND COALESCE(m.server_ts_ms, m.received_at_ms) >= ?
                  AND COALESCE(m.server_ts_ms, m.received_at_ms) < ?
                  AND m.is_recalled = 0
                ORDER BY COALESCE(m.server_ts_ms, m.received_at_ms) DESC, m.received_at_ms DESC, m.message_id DESC
                LIMIT ?
                """,
                (account_id, thread_id, int(after_ms), int(before_ms), safe_limit),
            ).fetchall()
            messages = [dict(row) for row in reversed(rows)]
            return self._enrich_messages(self._read_conn, account_id, thread_id, messages)

    def message_context(
        self,
        account_id: str,
        thread_id: str,
        message_id: str,
        *,
        limit: int = 80,
    ) -> dict[str, Any]:
        target = self.get_message(account_id, message_id)
        if not isinstance(target, dict) or str(target.get("thread_id") or "") != str(thread_id):
            return {"messages": [], "media_map": {}, "has_more": False}
        total = max(1, min(int(limit), 200))
        event_at = target.get("server_ts_ms")
        if event_at is None:
            event_at = target.get("received_at_ms") or 0
        received_at = int(target.get("received_at_ms") or 0)
        target_key = (int(event_at), received_at, str(target.get("message_id") or message_id))
        if total == 1:
            return {
                "messages": [target],
                "media_map": self.list_media_for_messages(account_id, [str(target.get("message_id") or message_id)]),
                "has_more": False,
            }

        fetch_limit = total - 1
        older = self.list_messages(account_id, thread_id, limit=fetch_limit, before=target_key)
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT
                    m.*,
                    COALESCE(NULLIF(m.sender_name, ''), NULLIF(pr.display_name, ''), m.sender_id) AS resolved_sender_name,
                    COALESCE(NULLIF(m.sender_avatar_url, ''), NULLIF(pr.avatar_url, ''), '') AS resolved_sender_avatar_url
                FROM messages m
                LEFT JOIN profiles pr
                    ON pr.account_id = m.account_id AND pr.user_id = m.sender_id
                WHERE m.account_id = ? AND m.thread_id = ?
                  AND (COALESCE(m.server_ts_ms, m.received_at_ms), m.received_at_ms, m.message_id) > (?, ?, ?)
                ORDER BY COALESCE(m.server_ts_ms, m.received_at_ms), m.received_at_ms, m.message_id
                LIMIT ?
                """,
                (account_id, thread_id, *target_key, fetch_limit),
            ).fetchall()
            newer = self._enrich_messages(
                self._read_conn,
                account_id,
                thread_id,
                [dict(row) for row in rows],
            )

        budget = total - 1
        older_take = min(len(older), budget // 2)
        newer_take = min(len(newer), budget - older_take)
        remaining = budget - older_take - newer_take
        if remaining and len(older) > older_take:
            older_take += min(remaining, len(older) - older_take)
            remaining = budget - older_take - newer_take
        if remaining and len(newer) > newer_take:
            newer_take += min(remaining, len(newer) - newer_take)
        messages = [
            *(older[-older_take:] if older_take else []),
            target,
            *(newer[:newer_take] if newer_take else []),
        ]
        message_ids = [str(item.get("message_id") or "") for item in messages]
        return {
            "messages": messages,
            "media_map": self.list_media_for_messages(account_id, message_ids),
            "has_more": len(older) >= fetch_limit or len(newer) >= fetch_limit,
        }

    def _enrich_messages(
        self,
        conn: sqlite3.Connection,
        account_id: str,
        thread_id: str,
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        conv_row = conn.execute(
            """
            SELECT
                CASE WHEN c.admin_ids_json != '[]' THEN c.admin_ids_json ELSE COALESCE(td.admin_ids_json, '[]') END AS admin_ids_json
            FROM conversations c
            LEFT JOIN thread_directory td ON td.account_id = c.account_id AND td.thread_id = c.thread_id
            WHERE c.account_id = ? AND c.thread_id = ?
            """,
            (account_id, thread_id),
        ).fetchone()
        try:
            admin_ids = {str(a) for a in json.loads(conv_row["admin_ids_json"] if conv_row else "[]") if a}
        except Exception:
            admin_ids = set()

        msg_ids = [str(m["message_id"]) for m in messages]
        reactions_map: dict[str, list[dict[str, Any]]] = {}
        if msg_ids:
            for idx in range(0, len(msg_ids), 400):
                chunk = msg_ids[idx : idx + 400]
                placeholders = ",".join("?" for _ in chunk)
                r_rows = conn.execute(
                    f"""
                    SELECT message_id, icon, COUNT(*) AS cnt, MIN(updated_at_ms) AS first_ts
                    FROM message_reactions
                    WHERE account_id = ? AND message_id IN ({placeholders})
                    GROUP BY message_id, icon
                    ORDER BY cnt DESC, first_ts ASC
                    """,
                    [account_id, *chunk],
                ).fetchall()
                for rr in r_rows:
                    reactions_map.setdefault(str(rr["message_id"]), []).append(
                        {"icon": str(rr["icon"]), "count": int(rr["cnt"])}
                    )
        avatar_map = self._avatar_map_locked(
            conn,
            [str(m.get("resolved_sender_avatar_url") or "") for m in messages],
        )
        for message in messages:
            if message.get("resolved_sender_name"):
                message["sender_name"] = message["resolved_sender_name"]
            avt_url = str(message.get("resolved_sender_avatar_url") or "")
            message["sender_avatar_url"] = avt_url
            avt_info = avatar_map.get(avt_url)
            message["sender_avatar_path"] = avt_info["path"] if avt_info else ""
            message["sender_avatar_sha256"] = avt_info["sha256"] if avt_info else ""
            message["sender_is_admin"] = str(message.get("sender_id") or "") in admin_ids
            try:
                message["mentions"] = json.loads(message.get("mentions_json") or "[]")
            except Exception:
                message["mentions"] = []
            message["reactions"] = reactions_map.get(str(message["message_id"]), [])
            message["quote"] = (
                self._decrypt_json(
                    message["quote_ciphertext"],
                    f"{account_id}:{message['message_id']}:quote".encode(),
                )
                if message["quote_ciphertext"]
                else None
            )
            message.pop("quote_ciphertext", None)
        return messages

    def list_media_for_messages(self, account_id: str, message_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        if not message_ids:
            return grouped
        with self._read_lock:
            for idx in range(0, len(message_ids), 500):
                chunk = message_ids[idx : idx + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = self._read_conn.execute(
                    f"""
                    SELECT * FROM media
                    WHERE account_id = ? AND message_id IN ({placeholders})
                    ORDER BY scope, ordinal
                    """,
                    [account_id, *chunk],
                ).fetchall()
                for row in rows:
                    decoded = self._decode_media(dict(row))
                    grouped.setdefault(str(decoded["message_id"]), []).append(decoded)
        return grouped

    def list_media_for_message(self, account_id: str, message_id: str) -> list[dict[str, Any]]:
        return self.list_media_for_messages(account_id, [message_id]).get(message_id, [])

    def _decode_media(self, media: dict[str, Any]) -> dict[str, Any]:
        media_id = media["media_id"]
        media["candidates"] = self._decrypt_json(media["candidates_ciphertext"], media_id.encode())
        media["metadata"] = self._decrypt_json(media["metadata_ciphertext"], media_id.encode())
        media.pop("candidates_ciphertext", None)
        media.pop("metadata_ciphertext", None)
        return media

    @staticmethod
    def _public_media(row: sqlite3.Row) -> dict[str, Any]:
        state = str(row["state"])
        return {
            "id": str(row["media_id"]),
            "messageId": str(row["message_id"]),
            "kind": str(row["kind"]),
            "originalName": str(row["original_name"] or ""),
            "mime": str(row["detected_mime"] or row["declared_mime"] or "application/octet-stream"),
            "size": int(row["size_bytes"] or row["declared_size"] or 0),
            "sha256": str(row["sha256"] or ""),
            "state": state,
            "available": state == "downloaded" and bool(row["relative_path"]),
        }

    def list_public_media_for_messages(self, account_id: str, message_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        if not message_ids:
            return grouped
        with self._read_lock:
            for idx in range(0, len(message_ids), 500):
                chunk = message_ids[idx : idx + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = self._read_conn.execute(
                    f"""
                    SELECT media_id, message_id, kind, original_name, declared_mime, detected_mime,
                        declared_size, size_bytes, sha256, relative_path, state
                    FROM media
                    WHERE account_id = ? AND message_id IN ({placeholders})
                    ORDER BY scope, ordinal
                    """,
                    [account_id, *chunk],
                ).fetchall()
                for row in rows:
                    decoded = self._public_media(row)
                    grouped.setdefault(str(decoded["messageId"]), []).append(decoded)
        return grouped

    def get_public_media(self, media_id: str, account_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT media_id, message_id, kind, original_name, declared_mime, detected_mime,
                    declared_size, size_bytes, sha256, relative_path, state
                FROM media WHERE media_id = ? AND account_id = ?
                """,
                (media_id, account_id),
            ).fetchone()
            if not row:
                return None
            media = self._public_media(row)
            media["relative_path"] = str(row["relative_path"] or "")
            return media

    def get_media(self, media_id: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute("SELECT * FROM media WHERE media_id = ?", (media_id,)).fetchone()
            return self._decode_media(dict(row)) if row else None

    def pending_media_ids(self, limit: int = 100) -> list[str]:
        now = _now_ms()
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT media_id FROM media
                WHERE state IN ('pending', 'retry_wait') AND next_retry_at_ms <= ?
                ORDER BY updated_at_ms, media_id LIMIT ?
                """,
                (now, limit),
            ).fetchall()
            return [row[0] for row in rows]

    def claim_media(self, media_id: str) -> bool:
        now = _now_ms()
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE media SET state = 'downloading', attempts = attempts + 1, updated_at_ms = ?
                WHERE media_id = ? AND state IN ('pending', 'retry_wait') AND next_retry_at_ms <= ?
                """,
                (now, media_id, now),
            )
            claimed = cursor.rowcount == 1
            if claimed:
                self._bump_media_write()
            return claimed

    def reset_downloading(self) -> None:
        with self._lock:
            self.connection.execute(
                "UPDATE media SET state = 'pending', next_retry_at_ms = 0, updated_at_ms = ? WHERE state = 'downloading'",
                (_now_ms(),),
            )
            self.connection.execute(
                "UPDATE avatar_cache SET state = 'pending', next_retry_at_ms = 0, updated_at_ms = ? WHERE state = 'downloading'",
                (_now_ms(),),
            )
            self._bump_media_write()

    def pending_avatar_urls(self, limit: int = 50) -> list[str]:
        now = _now_ms()
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT url FROM avatar_cache
                WHERE state IN ('pending', 'retry_wait') AND next_retry_at_ms <= ?
                ORDER BY updated_at_ms, url LIMIT ?
                """,
                (now, limit),
            ).fetchall()
            return [str(row[0]) for row in rows]

    def claim_avatar(self, url: str) -> dict[str, Any] | None:
        now = _now_ms()
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE avatar_cache SET state = 'downloading', attempts = attempts + 1, updated_at_ms = ?
                WHERE url = ? AND state IN ('pending', 'retry_wait') AND next_retry_at_ms <= ?
                """,
                (now, url, now),
            )
            if cursor.rowcount != 1:
                return None
            row = self.connection.execute("SELECT * FROM avatar_cache WHERE url = ?", (url,)).fetchone()
            self._bump_media_write()
            return dict(row) if row else None

    def _threads_using_avatar_locked(self, url: str) -> set[str]:
        rows = self.connection.execute(
            """
            SELECT c.thread_id
            FROM conversations c
            LEFT JOIN thread_directory td
                ON td.account_id = c.account_id AND td.thread_id = c.thread_id
            LEFT JOIN profiles pr
                ON pr.account_id = c.account_id AND pr.user_id = c.thread_id AND c.kind = 'user'
            WHERE COALESCE(NULLIF(c.avatar_url, ''), NULLIF(td.avatar_url, ''), NULLIF(pr.avatar_url, '')) = ?
            UNION
            SELECT c.thread_id
            FROM conversations c
            LEFT JOIN thread_directory td
                ON td.account_id = c.account_id AND td.thread_id = c.thread_id
            CROSS JOIN json_each(
                CASE WHEN c.member_avatars_json != '[]' THEN c.member_avatars_json
                    ELSE COALESCE(td.member_avatars_json, '[]') END
            ) member_avatar
            WHERE member_avatar.value = ?
            UNION
            SELECT m.thread_id
            FROM messages m
            LEFT JOIN profiles pr
                ON pr.account_id = m.account_id AND pr.user_id = m.sender_id
            WHERE COALESCE(NULLIF(m.sender_avatar_url, ''), NULLIF(pr.avatar_url, ''), '') = ?
            """,
            (url, url, url),
        ).fetchall()
        return {str(row[0]) for row in rows}

    def avatar_downloaded(self, url: str, digest: str, relative_path: str) -> None:
        now = _now_ms()
        with self._lock:
            self.connection.execute(
                """
                UPDATE avatar_cache SET state = 'downloaded', sha256 = ?, relative_path = ?, next_retry_at_ms = 0, updated_at_ms = ?
                WHERE url = ?
                """,
                (digest, relative_path, now, url),
            )
            self.connection.execute(
                "UPDATE conversations SET avatar_path = ? WHERE avatar_url = ?",
                (relative_path, url),
            )
            self.connection.execute(
                "UPDATE accounts SET avatar_path = ? WHERE avatar_url = ?",
                (relative_path, url),
            )
            thread_ids = self._threads_using_avatar_locked(url)
            if thread_ids:
                self._bump_write()
                with self._cache_lock:
                    for thread_id in thread_ids:
                        self._thread_rev[thread_id] = self._thread_rev.get(thread_id, 0) + 1
            else:
                self._bump_media_write()

    def avatar_retry(self, url: str, retry_at_ms: int) -> None:
        with self._lock:
            self.connection.execute(
                "UPDATE avatar_cache SET state = 'retry_wait', next_retry_at_ms = ?, updated_at_ms = ? WHERE url = ?",
                (retry_at_ms, _now_ms(), url),
            )
            self._bump_media_write()

    def avatar_failed(self, url: str) -> None:
        with self._lock:
            self.connection.execute(
                "UPDATE avatar_cache SET state = 'failed', next_retry_at_ms = 0, updated_at_ms = ? WHERE url = ?",
                (_now_ms(), url),
            )
            self._bump_media_write()

    def get_avatar_by_hash(self, sha256_hex: str) -> dict[str, Any] | None:
        with self._read_lock:
            row = self._read_conn.execute(
                "SELECT sha256, relative_path FROM avatar_cache WHERE sha256 = ? AND state = 'downloaded' LIMIT 1",
                (sha256_hex,),
            ).fetchone()
            return dict(row) if row else None

    def media_downloaded(self, media_id: str, digest: str, relative_path: str, mime: str, size: int) -> None:
        with self._lock:
            self.connection.execute(
                """
                UPDATE media SET state = 'downloaded', sha256 = ?, relative_path = ?, detected_mime = ?,
                    size_bytes = ?, last_error_code = '', next_retry_at_ms = 0, updated_at_ms = ?
                WHERE media_id = ?
                """,
                (digest, relative_path, mime, size, _now_ms(), media_id),
            )
            self._bump_media_write()

    def media_retry(self, media_id: str, error_code: str, retry_at_ms: int) -> None:
        with self._lock:
            self.connection.execute(
                "UPDATE media SET state = 'retry_wait', last_error_code = ?, next_retry_at_ms = ?, updated_at_ms = ? WHERE media_id = ?",
                (error_code, retry_at_ms, _now_ms(), media_id),
            )
            self._bump_media_write()

    def media_failed(self, media_id: str, error_code: str) -> None:
        with self._lock:
            self.connection.execute(
                "UPDATE media SET state = ?, last_error_code = ?, next_retry_at_ms = 0, updated_at_ms = ? WHERE media_id = ?",
                ("skipped_too_large" if error_code == "too_large" else "expired" if error_code in {"expired", "not_found"} else "missing" if error_code in {"missing", "local_only"} else "failed", error_code, _now_ms(), media_id),
            )
            self._bump_media_write()

    def retry_media(self, media_id: str) -> int:
        now = _now_ms()
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE media SET state = 'pending', next_retry_at_ms = 0, last_error_code = '', updated_at_ms = ?
                WHERE media_id = ? AND state IN ('failed', 'expired', 'skipped_too_large', 'missing')
                """,
                (now, media_id),
            )
            changed = cursor.rowcount
            if changed:
                self._bump_media_write()
            return changed

    def retry_failed_media(self) -> int:
        now = _now_ms()
        with self._lock:
            cursor = self.connection.execute(
                """
                UPDATE media SET state = 'pending', next_retry_at_ms = 0, last_error_code = '', updated_at_ms = ?
                WHERE state IN ('failed', 'expired', 'skipped_too_large', 'missing')
                """,
                (now,),
            )
            changed = cursor.rowcount
            if changed:
                self._bump_media_write()
            return changed

    def requeue_now_allowed_media(self, host_allowed) -> int:
        from urllib.parse import urlsplit

        now = _now_ms()
        requeued = 0
        with self._lock:
            rows = self.connection.execute(
                """
                SELECT * FROM media
                WHERE (state = 'failed' AND last_error_code = 'unsafe_url')
                   OR (kind = 'video' AND state = 'downloaded' AND detected_mime LIKE 'image/%')
                """
            ).fetchall()
            for row in rows:
                decoded = self._decode_media(dict(row))
                candidates = decoded.get("candidates") or []
                allowed = False
                for url in candidates:
                    try:
                        parsed = urlsplit(str(url))
                        if parsed.scheme == "https" and parsed.hostname and host_allowed(parsed.hostname):
                            allowed = True
                            break
                    except Exception:
                        continue
                if allowed:
                    self.connection.execute(
                        """
                        UPDATE media
                        SET state = 'pending', sha256 = NULL, relative_path = NULL,
                            detected_mime = '', size_bytes = NULL,
                            next_retry_at_ms = 0, last_error_code = '', updated_at_ms = ?
                        WHERE media_id = ?
                        """,
                        (now, decoded["media_id"]),
                    )
                    requeued += 1
            if requeued:
                self._bump_media_write()
        return requeued

    def repair_failed_media(self, host_allowed) -> int:
        """Recover legacy failures caused by old URL policies and bad media kinds."""
        from urllib.parse import urlsplit

        now = _now_ms()
        repaired = 0
        image_extensions = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
        with self._lock:
            rows = self.connection.execute(
                """
                SELECT * FROM media
                WHERE (state = 'failed' AND last_error_code IN ('invalid_url', 'unsafe_content'))
                   OR (state = 'skipped_too_large' AND last_error_code = 'too_large')
                """
            ).fetchall()
            for row in rows:
                decoded = self._decode_media(dict(row))
                media_id = decoded["media_id"]
                error_code = str(decoded.get("last_error_code") or "")
                candidates = [str(url) for url in decoded.get("candidates") or []]
                https_candidates = []
                for url in candidates:
                    try:
                        parsed = urlsplit(url)
                        if parsed.scheme == "https" and parsed.hostname and host_allowed(parsed.hostname):
                            https_candidates.append(url)
                    except Exception:
                        continue

                if error_code == "invalid_url":
                    if https_candidates:
                        self.connection.execute(
                            "UPDATE media SET state = 'pending', last_error_code = '', next_retry_at_ms = 0, updated_at_ms = ? WHERE media_id = ?",
                            (now, media_id),
                        )
                    else:
                        self.connection.execute(
                            "UPDATE media SET state = 'missing', last_error_code = 'local_only', next_retry_at_ms = 0, updated_at_ms = ? WHERE media_id = ?",
                            (now, media_id),
                        )
                    repaired += 1
                    continue

                if error_code == "too_large":
                    self.connection.execute(
                        "UPDATE media SET state = 'pending', last_error_code = '', next_retry_at_ms = 0, updated_at_ms = ? WHERE media_id = ?",
                        (now, media_id),
                    )
                    repaired += 1
                    continue

                if error_code == "unsafe_content" and decoded.get("kind") in {"audio", "video"}:
                    is_image = any(urlsplit(url).path.lower().endswith(image_extensions) for url in https_candidates)
                    if is_image:
                        self.connection.execute(
                            "UPDATE media SET kind = 'image', state = 'pending', last_error_code = '', next_retry_at_ms = 0, updated_at_ms = ? WHERE media_id = ?",
                            (now, media_id),
                        )
                        repaired += 1
            if repaired:
                self._bump_media_write()
        return repaired

    def media_counts(self, account_id: str | None = None) -> dict[str, int]:
        with self._read_lock:
            if account_id:
                rows = self._read_conn.execute(
                    "SELECT state, COUNT(*) AS count FROM media WHERE account_id = ? GROUP BY state",
                    (account_id,),
                ).fetchall()
            else:
                rows = self._read_conn.execute("SELECT state, COUNT(*) AS count FROM media GROUP BY state").fetchall()
            return {row["state"]: row["count"] for row in rows}

    def all_media(self) -> list[dict[str, Any]]:
        with self._read_lock:
            rows = self._read_conn.execute("SELECT * FROM media ORDER BY media_id").fetchall()
            return [self._decode_media(dict(row)) for row in rows]

    def integrity_check(self) -> str:
        with self._read_lock:
            return self._read_conn.execute("PRAGMA integrity_check").fetchone()[0]

    # ------------------------------------------------------------------
    # Companion Persona & Episodic Memory (Schema v15)
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_persona_payload(
        raw: dict[str, Any] | None,
        *,
        display_name: str = "",
        existing: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        prev = existing if isinstance(existing, dict) else {}
        src = raw if isinstance(raw, dict) else {}

        def _clean_text(val: Any, fallback: Any = "", limit: int = 180) -> str:
            text = " ".join(str(val or "").split()).strip()
            if not text:
                text = " ".join(str(fallback or "").split()).strip()
            return text[:limit]

        def _clean_list(val: Any, fallback: Any = None) -> list[str]:
            items: list[str] = []
            seen: set[str] = set()
            source = val if isinstance(val, (list, tuple)) else (fallback if isinstance(fallback, (list, tuple)) else ())
            for entry in source:
                cleaned = " ".join(str(entry or "").split()).strip()
                if not cleaned:
                    continue
                key = cleaned.casefold()
                if key in seen:
                    continue
                seen.add(key)
                items.append(cleaned[:140])
                if len(items) >= 5:
                    break
            return items

        name = _clean_text(src.get("name"), display_name or prev.get("name"), 100)
        return {
            "name": name,
            "vibe": _clean_text(src.get("vibe"), prev.get("vibe"), 180),
            "roast_points": _clean_list(src.get("roast_points"), prev.get("roast_points")),
            "inside_jokes": _clean_list(src.get("inside_jokes"), prev.get("inside_jokes")),
            "communication_style": _clean_text(
                src.get("communication_style"),
                prev.get("communication_style"),
                180,
            ),
        }

    @staticmethod
    def _decode_user_persona(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        try:
            parsed = json.loads(str(data.get("persona_json") or "{}"))
            if not isinstance(parsed, dict):
                parsed = {}
        except (TypeError, ValueError):
            parsed = {}
        persona = Storage._normalize_persona_payload(
            parsed,
            display_name=str(data.get("display_name") or ""),
        )
        return {
            "account_id": str(data.get("account_id") or ""),
            "user_id": str(data.get("user_id") or ""),
            "display_name": str(data.get("display_name") or persona.get("name") or ""),
            "persona": persona,
            "persona_json": json.dumps(persona, ensure_ascii=False, separators=(",", ":")),
            "affection_score": max(0, min(100, int(data.get("affection_score") or 50))),
            "interaction_count": max(0, int(data.get("interaction_count") or 0)),
            "updated_at": str(data.get("updated_at") or ""),
        }

    def get_user_persona(self, account_id: str, user_id: str) -> dict[str, Any] | None:
        uid = str(user_id or "").strip()
        if not uid:
            return None
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT account_id, user_id, display_name, persona_json,
                       affection_score, interaction_count, updated_at
                FROM user_personas
                WHERE account_id = ? AND user_id = ?
                """,
                (str(account_id or ""), uid),
            ).fetchone()
        return self._decode_user_persona(row) if row else None

    def list_user_personas(
        self,
        account_id: str,
        *,
        user_ids: list[str] | tuple[str, ...] | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        acct = str(account_id or "")
        safe_limit = max(1, min(int(limit or 50), 200))
        with self._read_lock:
            if user_ids is not None:
                clean_ids = [str(u).strip() for u in user_ids if str(u or "").strip()]
                if not clean_ids:
                    return []
                placeholders = ",".join("?" for _ in clean_ids)
                rows = self._read_conn.execute(
                    f"""
                    SELECT account_id, user_id, display_name, persona_json,
                           affection_score, interaction_count, updated_at
                    FROM user_personas
                    WHERE account_id = ? AND user_id IN ({placeholders})
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (acct, *clean_ids, safe_limit),
                ).fetchall()
            else:
                rows = self._read_conn.execute(
                    """
                    SELECT account_id, user_id, display_name, persona_json,
                           affection_score, interaction_count, updated_at
                    FROM user_personas
                    WHERE account_id = ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (acct, safe_limit),
                ).fetchall()
        return [self._decode_user_persona(row) for row in rows]

    def upsert_user_persona(
        self,
        account_id: str,
        user_id: str,
        *,
        display_name: str = "",
        persona: dict[str, Any] | None = None,
        affection_score: int | None = None,
        affection_delta: int = 0,
        interaction_delta: int = 0,
    ) -> dict[str, Any]:
        uid = str(user_id or "").strip()
        if not uid:
            raise ValueError("user_id là bắt buộc.")
        acct = str(account_id or "")
        with self._lock:
            self.ensure_account(acct)
            existing = self.get_user_persona(acct, uid)
            prev_persona = existing["persona"] if existing else {}
            prev_score = int(existing["affection_score"]) if existing else 50
            prev_count = int(existing["interaction_count"]) if existing else 0
            resolved_name = " ".join(
                str(display_name or (existing or {}).get("display_name") or prev_persona.get("name") or uid).split()
            )[:120]
            merged = self._normalize_persona_payload(
                persona,
                display_name=resolved_name,
                existing=prev_persona,
            )
            if affection_score is not None:
                next_score = max(0, min(100, int(affection_score)))
            else:
                delta = max(-10, min(10, int(affection_delta or 0)))
                next_score = max(0, min(100, prev_score + delta))
            next_count = max(0, prev_count + max(0, int(interaction_delta or 0)))
            persona_json = json.dumps(merged, ensure_ascii=False, separators=(",", ":"))
            self.connection.execute(
                """
                INSERT INTO user_personas(
                    account_id, user_id, display_name, persona_json,
                    affection_score, interaction_count, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(account_id, user_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    persona_json = excluded.persona_json,
                    affection_score = excluded.affection_score,
                    interaction_count = excluded.interaction_count,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (acct, uid, resolved_name, persona_json, next_score, next_count),
            )
        return self.get_user_persona(acct, uid) or {
            "account_id": acct,
            "user_id": uid,
            "display_name": resolved_name,
            "persona": merged,
            "persona_json": persona_json,
            "affection_score": next_score,
            "interaction_count": next_count,
            "updated_at": "",
        }

    @staticmethod
    def _decode_episodic_memory(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        try:
            involved = json.loads(str(data.get("involved_user_ids") or "[]"))
            if not isinstance(involved, list):
                involved = []
        except (TypeError, ValueError):
            involved = []
        return {
            "id": int(data.get("id") or 0),
            "account_id": str(data.get("account_id") or ""),
            "room_id": str(data.get("room_id") or ""),
            "involved_user_ids": [str(u) for u in involved if str(u or "").strip()],
            "keywords": str(data.get("keywords") or ""),
            "summary": str(data.get("summary") or ""),
            "importance": max(1, min(5, int(data.get("importance") or 1))),
            "event_at_ms": int(data.get("event_at_ms") or 0),
            "emotion": str(data.get("emotion") or ""),
            "emotion_intensity": round(
                max(0.0, min(1.0, float(data.get("emotion_intensity") or 0.0))), 4
            ),
            "importance_score": round(
                max(0.0, min(1.0, float(data.get("importance_score") or 0.0))), 6
            ),
            "decay_half_life_days": max(1.0, float(data.get("decay_half_life_days") or 0.0)),
            "is_pinned": bool(int(data.get("is_pinned") or 0)),
            "recall_count": max(0, int(data.get("recall_count") or 0)),
            "last_recalled_at_ms": max(0, int(data.get("last_recalled_at_ms") or 0)),
            "is_compressed": bool(int(data.get("is_compressed") or 0)),
            "created_at": str(data.get("created_at") or ""),
        }

    @staticmethod
    def _prepare_episodic_entry(
        *,
        room_id: str,
        involved_user_ids: list[str] | tuple[str, ...] | None,
        keywords: str,
        summary: str,
        importance: int,
        event_at_ms: int,
        emotion: str = "",
        emotion_intensity: float = 0.0,
        importance_score: float | None = None,
        decay_half_life_days: float | None = None,
    ) -> dict[str, Any] | None:
        room = str(room_id or "").strip()
        clean_summary = " ".join(str(summary or "").split()).strip()[:260]
        clean_keywords = " ".join(str(keywords or "").split()).strip()[:320]
        if not room or len(clean_summary) < 6:
            return None
        if not clean_keywords:
            clean_keywords = clean_summary[:120]
        clean_users = list(
            dict.fromkeys(str(u).strip() for u in (involved_user_ids or ()) if str(u or "").strip())
        )[:12]
        safe_importance = max(1, min(5, int(importance or 1)))
        try:
            safe_intensity = max(0.0, min(1.0, float(emotion_intensity or 0.0)))
        except (TypeError, ValueError):
            safe_intensity = 0.0
        safe_emotion = " ".join(str(emotion or "").split())[:40]
        try:
            safe_score = float(importance_score or 0.0)
        except (TypeError, ValueError):
            safe_score = 0.0
        if not 0.0 < safe_score <= 1.0:
            safe_score = compute_memory_importance_score(
                safe_importance, emotion_intensity=safe_intensity
            )
        try:
            safe_half_life = float(decay_half_life_days or 0.0)
        except (TypeError, ValueError):
            safe_half_life = 0.0
        if safe_half_life <= 0:
            safe_half_life = memory_decay_half_life_days(
                safe_importance, emotion_intensity=safe_intensity
            )
        return {
            "room_id": room,
            "involved_user_ids": clean_users,
            "keywords": clean_keywords,
            "summary": clean_summary,
            "importance": safe_importance,
            "event_at_ms": max(0, int(event_at_ms or 0)),
            "emotion": safe_emotion,
            "emotion_intensity": round(safe_intensity, 4),
            "importance_score": round(max(0.05, min(1.0, safe_score)), 6),
            "decay_half_life_days": round(
                max(1.0, min(365.0, safe_half_life)), 2
            ),
        }

    def _store_episodic_vector_locked(
        self,
        account_id: str,
        memory_id: int,
        text: str,
        *,
        now_ms: int,
    ) -> bytes:
        vector = encode_memory_vector(text)
        self.connection.execute(
            """
            INSERT INTO episodic_memory_vectors(account_id, memory_id, dims, vector, updated_at_ms)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(account_id, memory_id) DO UPDATE SET
                dims = excluded.dims,
                vector = excluded.vector,
                updated_at_ms = excluded.updated_at_ms
            """,
            (account_id, memory_id, MEMORY_VECTOR_DIMS, vector, now_ms),
        )
        return vector

    def _upsert_episodic_locked(self, account_id: str, entry: dict[str, Any]) -> dict[str, Any]:
        now_ms = _now_ms()
        room = entry["room_id"]
        summary = entry["summary"]
        keywords = entry["keywords"]
        vector = encode_memory_vector(episodic_memory_text(entry))
        rows = self.connection.execute(
            """
            SELECT em.*, v.vector AS vector_blob
            FROM episodic_memories em
            LEFT JOIN episodic_memory_vectors v
                ON v.account_id = em.account_id AND v.memory_id = em.id
            WHERE em.account_id = ? AND em.room_id = ?
            ORDER BY em.is_pinned DESC, em.importance DESC, em.id DESC
            LIMIT 400
            """,
            (account_id, room),
        ).fetchall()

        best_row: sqlite3.Row | None = None
        best_similarity = 0.0
        for row in rows:
            decoded = self._decode_episodic_memory(row)
            if row["vector_blob"]:
                other_vector = bytes(row["vector_blob"])
            else:
                other_vector = self._store_episodic_vector_locked(
                    account_id,
                    decoded["id"],
                    episodic_memory_text(decoded),
                    now_ms=now_ms,
                )
            similarity = cosine_similarity(vector, other_vector)
            if decoded["summary"].strip().casefold() == summary.strip().casefold():
                similarity = 1.0
            if similarity > best_similarity:
                best_similarity = similarity
                best_row = row

        if best_row is not None and best_similarity >= MEMORY_DUPLICATE_COSINE:
            existing = self._decode_episodic_memory(best_row)
            merged_users = list(
                dict.fromkeys([*existing["involved_user_ids"], *entry["involved_user_ids"]])
            )[:12]
            keyword_parts = [
                part.strip()
                for part in f"{existing['keywords']}, {keywords}".split(",")
                if part.strip()
            ]
            merged_keywords = ", ".join(dict.fromkeys(keyword_parts))[:320]
            merged_summary = (
                summary if len(summary) >= len(existing["summary"]) else existing["summary"]
            )[:260]
            merged_importance = max(existing["importance"], entry["importance"])
            merged_event_at = max(existing["event_at_ms"], entry["event_at_ms"])
            merged_intensity = max(
                existing["emotion_intensity"], entry["emotion_intensity"]
            )
            merged_emotion = (
                entry["emotion"]
                if entry["emotion_intensity"] >= existing["emotion_intensity"]
                else existing["emotion"]
            ) or existing["emotion"] or entry["emotion"]
            merged_score = max(existing["importance_score"], entry["importance_score"])
            merged_half_life = max(
                existing["decay_half_life_days"], entry["decay_half_life_days"]
            )
            self.connection.execute(
                """
                UPDATE episodic_memories
                SET involved_user_ids = ?, keywords = ?, summary = ?, importance = ?,
                    event_at_ms = ?, emotion = ?, emotion_intensity = ?,
                    importance_score = ?, decay_half_life_days = ?
                WHERE id = ?
                """,
                (
                    json.dumps(merged_users, ensure_ascii=False),
                    merged_keywords,
                    merged_summary,
                    merged_importance,
                    merged_event_at,
                    merged_emotion,
                    merged_intensity,
                    merged_score,
                    merged_half_life,
                    existing["id"],
                ),
            )
            self._store_episodic_vector_locked(
                account_id,
                existing["id"],
                episodic_memory_text(
                    {"summary": merged_summary, "keywords": merged_keywords}
                ),
                now_ms=now_ms,
            )
            row = self.connection.execute(
                "SELECT * FROM episodic_memories WHERE id = ?", (existing["id"],)
            ).fetchone()
            return self._decode_episodic_memory(row)

        cursor = self.connection.execute(
            """
            INSERT INTO episodic_memories(
                account_id, room_id, involved_user_ids, keywords, summary, importance,
                event_at_ms, emotion, emotion_intensity, importance_score,
                decay_half_life_days
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                room,
                json.dumps(entry["involved_user_ids"], ensure_ascii=False),
                keywords,
                summary,
                entry["importance"],
                entry["event_at_ms"],
                entry["emotion"],
                entry["emotion_intensity"],
                entry["importance_score"],
                entry["decay_half_life_days"],
            ),
        )
        row_id = int(cursor.lastrowid or 0)
        self._store_episodic_vector_locked(
            account_id,
            row_id,
            episodic_memory_text(entry),
            now_ms=now_ms,
        )
        row = self.connection.execute(
            "SELECT * FROM episodic_memories WHERE id = ?", (row_id,)
        ).fetchone()
        return self._decode_episodic_memory(row)

    def add_episodic_memories_batch(
        self,
        account_id: str,
        items: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    ) -> list[dict[str, Any] | None]:
        """Thêm/nhập một batch ký ức trong đúng một transaction (dedup cosine >= 0.88)."""
        acct = str(account_id or "")
        prepared: list[dict[str, Any] | None] = []
        for item in items or ():
            if not isinstance(item, dict):
                prepared.append(None)
                continue
            prepared.append(
                self._prepare_episodic_entry(
                    room_id=str(item.get("room_id") or ""),
                    involved_user_ids=item.get("involved_user_ids"),
                    keywords=str(item.get("keywords") or ""),
                    summary=str(item.get("summary") or ""),
                    importance=int(item.get("importance") or 1),
                    event_at_ms=int(item.get("event_at_ms") or 0),
                    emotion=str(item.get("emotion") or ""),
                    emotion_intensity=item.get("emotion_intensity") or 0.0,
                    importance_score=item.get("importance_score"),
                    decay_half_life_days=item.get("decay_half_life_days"),
                )
            )
        if not prepared:
            return []
        results: list[dict[str, Any] | None] = []
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                for entry in prepared:
                    if entry is None:
                        results.append(None)
                        continue
                    results.append(self._upsert_episodic_locked(acct, entry))
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
        return results

    def add_episodic_memory(
        self,
        account_id: str,
        *,
        room_id: str,
        involved_user_ids: list[str] | tuple[str, ...] | None = None,
        keywords: str,
        summary: str,
        importance: int = 1,
        event_at_ms: int = 0,
        emotion: str = "",
        emotion_intensity: float = 0.0,
    ) -> dict[str, Any] | None:
        results = self.add_episodic_memories_batch(
            account_id,
            [
                {
                    "room_id": room_id,
                    "involved_user_ids": list(involved_user_ids or ()),
                    "keywords": keywords,
                    "summary": summary,
                    "importance": importance,
                    "event_at_ms": event_at_ms,
                    "emotion": emotion,
                    "emotion_intensity": emotion_intensity,
                }
            ],
        )
        return results[0] if results else None

    def list_episodic_memories(
        self,
        account_id: str,
        room_id: str | None = None,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        acct = str(account_id or "")
        safe_limit = max(1, min(int(limit or 50), 200))
        with self._read_lock:
            if room_id:
                rows = self._read_conn.execute(
                    """
                    SELECT * FROM episodic_memories
                    WHERE account_id = ? AND room_id = ?
                    ORDER BY is_pinned DESC, importance_score DESC, importance DESC, id DESC
                    LIMIT ?
                    """,
                    (acct, str(room_id), safe_limit),
                ).fetchall()
            else:
                rows = self._read_conn.execute(
                    """
                    SELECT * FROM episodic_memories
                    WHERE account_id = ?
                    ORDER BY is_pinned DESC, importance_score DESC, importance DESC, id DESC
                    LIMIT ?
                    """,
                    (acct, safe_limit),
                ).fetchall()
        return [self._decode_episodic_memory(row) for row in rows]

    def search_episodic_memories(
        self,
        account_id: str,
        room_id: str,
        query: str,
        *,
        limit: int = 2,
    ) -> list[dict[str, Any]]:
        acct = str(account_id or "")
        room = str(room_id or "").strip()
        if not room:
            return []
        safe_limit = max(1, min(int(limit or 2), 10))
        tokens = [
            tok for tok in re.findall(r"[^\W_]+", str(query or ""), flags=re.UNICODE)
            if len(tok) >= 2
        ][:8]
        rows: list[sqlite3.Row] = []
        with self._read_lock:
            if self.memories_fts_available and tokens:
                fts_expr = " OR ".join(f'"{tok}"' for tok in tokens)
                try:
                    rows = self._read_conn.execute(
                        """
                        SELECT em.*
                        FROM memories_fts
                        JOIN episodic_memories em ON em.id = memories_fts.rowid
                        WHERE memories_fts MATCH ? AND em.account_id = ? AND em.room_id = ?
                        ORDER BY bm25(memories_fts), em.importance_score DESC, em.id DESC
                        LIMIT ?
                        """,
                        (fts_expr, acct, room, safe_limit),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            if not rows and tokens:
                like_clauses = " OR ".join(
                    "(lower(keywords) LIKE ? OR lower(summary) LIKE ?)" for _ in tokens
                )
                params: list[Any] = [acct, room]
                for tok in tokens:
                    pattern = f"%{tok.casefold()}%"
                    params.extend([pattern, pattern])
                params.append(safe_limit)
                rows = self._read_conn.execute(
                    f"""
                    SELECT * FROM episodic_memories
                    WHERE account_id = ? AND room_id = ? AND ({like_clauses})
                    ORDER BY importance_score DESC, importance DESC, id DESC
                    LIMIT ?
                    """,
                    tuple(params),
                ).fetchall()
        return [self._decode_episodic_memory(row) for row in rows]

    def search_episodic_memories_semantic(
        self,
        account_id: str,
        room_id: str,
        query: str,
        *,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Truy hồi episodic bằng cosine vector lexical + trọng số suy giảm thời gian."""
        acct = str(account_id or "")
        room = str(room_id or "").strip()
        probe = " ".join(str(query or "").split())
        if not room or not probe:
            return []
        safe_limit = max(1, min(int(limit or 5), 10))
        now_ms = _now_ms()
        query_vector = encode_memory_vector(probe)
        with self._lock:
            rows = self.connection.execute(
                """
                SELECT em.*, v.vector AS vector_blob
                FROM episodic_memories em
                LEFT JOIN episodic_memory_vectors v
                    ON v.account_id = em.account_id AND v.memory_id = em.id
                WHERE em.account_id = ? AND em.room_id = ?
                LIMIT 500
                """,
                (acct, room),
            ).fetchall()
            if not rows:
                return []
            missing_vectors: list[tuple[int, bytes]] = []
            scored: list[tuple[float, int, int, dict[str, Any], dict[str, float]]] = []
            for row in rows:
                memory = self._decode_episodic_memory(row)
                blob = bytes(row["vector_blob"]) if row["vector_blob"] else b""
                if not blob:
                    blob = encode_memory_vector(episodic_memory_text(memory))
                    missing_vectors.append((memory["id"], blob))
                cosine = cosine_similarity(query_vector, blob)
                delta_ms = max(0, now_ms - memory_event_at_ms(memory, fallback_ms=now_ms))
                components = score_memory_recall(
                    cosine,
                    delta_ms,
                    half_life_days=memory["decay_half_life_days"],
                    importance_score=memory["importance_score"],
                    is_pinned=memory["is_pinned"],
                )
                components["decayed_score"] = decayed_memory_score(
                    memory, now_ms=now_ms
                )
                scored.append(
                    (
                        components["score"],
                        memory["importance"],
                        memory["id"],
                        memory,
                        components,
                    )
                )
            if missing_vectors:
                for memory_id, blob in missing_vectors:
                    self.connection.execute(
                        """
                        INSERT INTO episodic_memory_vectors(
                            account_id, memory_id, dims, vector, updated_at_ms
                        ) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(account_id, memory_id) DO UPDATE SET
                            dims = excluded.dims,
                            vector = excluded.vector,
                            updated_at_ms = excluded.updated_at_ms
                        """,
                        (acct, memory_id, MEMORY_VECTOR_DIMS, blob, now_ms),
                    )
        scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        selected: list[dict[str, Any]] = []
        for score, _importance, _memory_id, memory, components in scored[:safe_limit]:
            enriched = dict(memory)
            enriched.update(components)
            selected.append(enriched)
        if selected:
            self.record_episodic_recall(acct, [item["id"] for item in selected], now_ms=now_ms)
        return selected

    def record_episodic_recall(
        self,
        account_id: str,
        memory_ids: list[int] | tuple[int, ...],
        *,
        now_ms: int | None = None,
    ) -> None:
        """Cập nhật thống kê truy hồi để GC biết ký ức nào còn được dùng."""
        acct = str(account_id or "")
        ids = [int(item) for item in (memory_ids or ()) if int(item or 0) > 0]
        if not acct or not ids:
            return
        stamped = int(now_ms if now_ms is not None else _now_ms())
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            self.connection.execute(
                f"""
                UPDATE episodic_memories
                SET recall_count = recall_count + 1,
                    last_recalled_at_ms = ?,
                    importance_score = MIN(1.0, MAX(0.05, importance_score + 0.03))
                WHERE account_id = ? AND id IN ({placeholders})
                """,
                (stamped, acct, *ids),
            )

    def backfill_episodic_vectors(self, account_id: str, *, limit: int = 64) -> int:
        """Tạo vector cho ký ức cũ theo lô (idempotent)."""
        acct = str(account_id or "")
        safe_limit = max(1, min(int(limit or 64), 500))
        with self._lock:
            rows = self.connection.execute(
                """
                SELECT em.*
                FROM episodic_memories em
                LEFT JOIN episodic_memory_vectors v
                    ON v.account_id = em.account_id AND v.memory_id = em.id
                WHERE em.account_id = ? AND v.memory_id IS NULL
                ORDER BY em.id ASC
                LIMIT ?
                """,
                (acct, safe_limit),
            ).fetchall()
            if not rows:
                return 0
            now_ms = _now_ms()
            for row in rows:
                memory = self._decode_episodic_memory(row)
                self._store_episodic_vector_locked(
                    acct,
                    memory["id"],
                    episodic_memory_text(memory),
                    now_ms=now_ms,
                )
        return len(rows)

    def compress_episodic_memories(
        self,
        account_id: str,
        *,
        older_than_days: float = 60.0,
        max_recall_count: int = 0,
        max_importance: int = 2,
        limit: int = 200,
    ) -> int:
        """Nén cục bộ ký ức cũ, ít/không được nhớ lại và importance thấp; bỏ qua ký ức ghim."""
        acct = str(account_id or "")
        cutoff_ms = _now_ms() - int(max(1.0, float(older_than_days)) * 86_400_000)
        safe_limit = max(1, min(int(limit or 200), 1000))
        with self._lock:
            rows = self.connection.execute(
                """
                SELECT id, summary, keywords, event_at_ms, created_at
                FROM episodic_memories
                WHERE account_id = ?
                  AND is_pinned = 0
                  AND is_compressed = 0
                  AND recall_count <= ?
                  AND importance <= ?
                  AND COALESCE(
                        NULLIF(event_at_ms, 0),
                        CAST(strftime('%s', created_at) AS INTEGER) * 1000
                      ) < ?
                ORDER BY importance ASC, id ASC
                LIMIT ?
                """,
                (acct, max(0, int(max_recall_count)), max(1, int(max_importance)), cutoff_ms, safe_limit),
            ).fetchall()
            if not rows:
                return 0
            now_ms = _now_ms()
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                for row in rows:
                    memory = self._decode_episodic_memory(row)
                    summary = memory["summary"]
                    compressed_summary = (
                        summary[:137].rstrip() + "…" if len(summary) > 140 else summary
                    )
                    self.connection.execute(
                        """
                        UPDATE episodic_memories
                        SET summary = ?, is_compressed = 1
                        WHERE account_id = ? AND id = ?
                        """,
                        (compressed_summary, acct, memory["id"]),
                    )
                    self._store_episodic_vector_locked(
                        acct,
                        memory["id"],
                        episodic_memory_text(
                            {"summary": compressed_summary, "keywords": memory["keywords"]}
                        ),
                        now_ms=now_ms,
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
        return len(rows)

    def apply_episodic_forgetting(
        self,
        account_id: str,
        *,
        now_ms: int | None = None,
        limit: int = 500,
        forget_threshold: float = MEMORY_FORGET_SCORE_THRESHOLD,
        compress_threshold: float = MEMORY_COMPRESS_SCORE_THRESHOLD,
        forget_min_age_days: float = MEMORY_FORGET_MIN_AGE_DAYS,
        compress_min_age_days: float = MEMORY_COMPRESS_MIN_AGE_DAYS,
        recall_protect_count: int = MEMORY_RECALL_PROTECT_COUNT,
    ) -> dict[str, int]:
        """Dọn ký ức theo điểm suy giảm: xóa ký ức vụn vặt, nén ký ức còn giá trị thấp.

        Trả về {"deleted": n, "compressed": m}. Ký ức ghim hoặc được nhớ lại nhiều
        lần (recall_count >= recall_protect_count) luôn được giữ.
        """
        acct = str(account_id or "")
        if not acct:
            return {"deleted": 0, "compressed": 0}
        stamped = int(now_ms if now_ms is not None else _now_ms())
        safe_limit = max(1, min(int(limit or 500), 2000))
        with self._lock:
            rows = self.connection.execute(
                """
                SELECT * FROM episodic_memories
                WHERE account_id = ? AND is_pinned = 0
                ORDER BY importance_score ASC, id ASC
                LIMIT ?
                """,
                (acct, safe_limit),
            ).fetchall()
            if not rows:
                return {"deleted": 0, "compressed": 0}
            delete_ids: list[int] = []
            compress_items: list[dict[str, Any]] = []
            for row in rows:
                memory = self._decode_episodic_memory(row)
                action = memory_forget_action(
                    memory,
                    now_ms=stamped,
                    forget_threshold=forget_threshold,
                    compress_threshold=compress_threshold,
                    forget_min_age_days=forget_min_age_days,
                    compress_min_age_days=compress_min_age_days,
                    recall_protect_count=recall_protect_count,
                )
                if action == "delete":
                    delete_ids.append(memory["id"])
                elif action == "compress" and not memory["is_compressed"]:
                    compress_items.append(memory)
            if not delete_ids and not compress_items:
                return {"deleted": 0, "compressed": 0}
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                if delete_ids:
                    placeholders = ",".join("?" for _ in delete_ids)
                    self.connection.execute(
                        f"DELETE FROM episodic_memory_vectors "
                        f"WHERE account_id = ? AND memory_id IN ({placeholders})",
                        (acct, *delete_ids),
                    )
                    self.connection.execute(
                        f"DELETE FROM episodic_memories "
                        f"WHERE account_id = ? AND id IN ({placeholders})",
                        (acct, *delete_ids),
                    )
                for memory in compress_items:
                    summary = memory["summary"]
                    compressed_summary = (
                        summary[:137].rstrip() + "…" if len(summary) > 140 else summary
                    )
                    self.connection.execute(
                        """
                        UPDATE episodic_memories
                        SET summary = ?, is_compressed = 1
                        WHERE account_id = ? AND id = ?
                        """,
                        (compressed_summary, acct, memory["id"]),
                    )
                    self._store_episodic_vector_locked(
                        acct,
                        memory["id"],
                        episodic_memory_text(
                            {"summary": compressed_summary, "keywords": memory["keywords"]}
                        ),
                        now_ms=stamped,
                    )
                self.connection.execute("COMMIT")
            except Exception:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise
        return {"deleted": len(delete_ids), "compressed": len(compress_items)}
