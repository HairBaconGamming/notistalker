from __future__ import annotations

import csv
import json
import os
import re
import tempfile
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .storage import Storage

SUPPORTED_FORMATS = ("json", "txt", "csv")
_PAGE_SIZE = 500
_WINDOWS_RESERVED_STEMS = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
    "COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³",
}


class ConversationExportError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def default_export_filename(name: str, export_format: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(name or "Hội thoại")).strip().rstrip(". ")
    cleaned = "".join("_" if char in '<>:"/\\|?*' or ord(char) < 32 else char for char in cleaned)
    cleaned = cleaned[:120].strip() or "Hội thoại"
    if cleaned.split(".", 1)[0].upper() in _WINDOWS_RESERVED_STEMS:
        cleaned = f"_{cleaned[:119]}".rstrip(". ")
    return f"{cleaned}.{export_format}"


def _iso_timestamp(value: Any) -> str:
    try:
        timestamp = int(value or 0) / 1000
    except (TypeError, ValueError):
        timestamp = 0
    if timestamp <= 0:
        return ""
    return datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec="seconds")


def _cursor(message: dict[str, Any]) -> tuple[int, int, str]:
    event_at = message.get("server_ts_ms")
    if event_at is None:
        event_at = message.get("received_at_ms") or 0
    return (
        int(event_at or 0),
        int(message.get("received_at_ms") or 0),
        str(message.get("message_id") or ""),
    )


def _load_messages(storage: Storage, account_id: str, thread_id: str) -> list[dict[str, Any]]:
    pages: list[list[dict[str, Any]]] = []
    before: tuple[int, int, str] | None = None
    while True:
        page = storage.list_messages(account_id, thread_id, limit=_PAGE_SIZE, before=before)
        if not page:
            break
        pages.append(page)
        if len(page) < _PAGE_SIZE:
            break
        before = _cursor(page[0])

    messages: list[dict[str, Any]] = []
    for page in reversed(pages):
        messages.extend(page)
    return messages


def build_conversation_export(storage: Storage, account_id: str, thread_id: str) -> dict[str, Any]:
    conversation = storage.get_conversation(account_id, thread_id)
    if not isinstance(conversation, dict):
        raise ConversationExportError("not_found")

    stored_messages = _load_messages(storage, account_id, thread_id)
    media_map: dict[str, list[dict[str, Any]]] = {}
    for index in range(0, len(stored_messages), _PAGE_SIZE):
        chunk = stored_messages[index : index + _PAGE_SIZE]
        media_map.update(
            storage.list_public_media_for_messages(
                account_id,
                [str(message.get("message_id") or "") for message in chunk],
            )
        )

    messages = []
    for message in stored_messages:
        message_id = str(message.get("message_id") or "")
        timestamp_ms = message.get("server_ts_ms")
        if timestamp_ms is None:
            timestamp_ms = message.get("received_at_ms") or 0
        quote = message.get("quote") if isinstance(message.get("quote"), dict) else None
        messages.append(
            {
                "messageId": message_id,
                "timestampMs": int(timestamp_ms or 0),
                "timestamp": _iso_timestamp(timestamp_ms),
                "receivedAtMs": int(message.get("received_at_ms") or 0),
                "receivedAt": _iso_timestamp(message.get("received_at_ms")),
                "senderId": str(message.get("sender_id") or ""),
                "senderName": str(message.get("sender_name") or "Người gửi"),
                "senderIsAdmin": bool(message.get("sender_is_admin")),
                "text": str(message.get("text") or ""),
                "kind": str(message.get("kind") or "unknown"),
                "direction": str(message.get("direction") or "incoming"),
                "isSelf": bool(message.get("is_self")) or str(message.get("direction") or "") == "outgoing",
                "deliveryStatus": str(message.get("delivery_status") or "received"),
                "isRead": bool(message.get("is_read")),
                "readAt": _iso_timestamp(message.get("read_at_ms")),
                "isRecalled": bool(message.get("is_recalled")),
                "recalledAt": _iso_timestamp(message.get("recalled_at_ms")),
                "mentions": message.get("mentions") or [],
                "quote": quote,
                "reactions": message.get("reactions") or [],
                "media": media_map.get(message_id, []),
            }
        )

    return {
        "schemaVersion": 1,
        "exportedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "conversation": {
            "threadId": str(conversation.get("thread_id") or thread_id),
            "name": str(conversation.get("name") or "Hội thoại"),
            "kind": str(conversation.get("kind") or "user"),
            "memberCount": int(conversation.get("member_count") or 0),
            "messageCount": len(messages),
            "createdAt": _iso_timestamp(conversation.get("created_at_ms")),
            "lastMessageAt": _iso_timestamp(conversation.get("last_event_at_ms")),
        },
        "messageCount": len(messages),
        "messages": messages,
    }


def _write_text(path: str, *, encoding: str = "utf-8") -> Callable[[Any], None]:
    def write(handle) -> None:
        handle.write(path)

    return write


def _write_atomic(destination: Path, encoding: str, writer: Callable[[Any], None]) -> Path:
    destination = Path(destination).expanduser().absolute()
    if destination.is_dir():
        raise ConversationExportError("invalid_destination")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            newline="",
            prefix=".notistalker-export-",
            suffix=".part",
            dir=destination.parent,
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            writer(handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        temporary = None
        return destination
    except ConversationExportError:
        raise
    except OSError as error:
        raise ConversationExportError("write_failed") from error
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _render_json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _render_txt(data: dict[str, Any]) -> str:
    conversation = data["conversation"]
    lines = [
        "NOTISTALKER — XUẤT HỘI THOẠI",
        f"Tên: {conversation['name']}",
        f"Loại: {'Nhóm' if conversation['kind'] == 'group' else 'Cá nhân'}",
        f"Thread ID: {conversation['threadId']}",
        f"Số tin nhắn: {data['messageCount']}",
        f"Xuất lúc: {data['exportedAt']}",
        "=" * 72,
        "",
    ]
    for message in data["messages"]:
        timestamp = message["timestamp"] or message["receivedAt"] or "Không rõ thời gian"
        lines.append(f"[{timestamp}] {message['senderName']}")
        text = message["text"].strip()
        lines.append(text or ("[Tin nhắn đã thu hồi]" if message["isRecalled"] else f"[{message['kind']}]"))
        if message["isRecalled"]:
            lines.append(f"  Đã thu hồi: {message['recalledAt'] or 'Không rõ'}")
        quote = message.get("quote")
        if isinstance(quote, dict):
            quote_text = str(quote.get("text") or quote.get("title") or "").strip()
            if quote_text:
                lines.append(f"  Trả lời: {quote_text}")
        for media in message["media"]:
            name = str(media.get("originalName") or media.get("kind") or "Tệp")
            state = str(media.get("state") or "")
            lines.append(f"  Tệp: {name} ({state})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _csv_cell(value: Any) -> str:
    text = str(value if value is not None else "")
    probe = text
    while probe and (probe[0].isspace() or unicodedata.category(probe[0]) in {"Cc", "Cf"}):
        probe = probe[1:]
    return f"'{text}" if probe.startswith(("=", "+", "-", "@")) else text


def _render_csv(data: dict[str, Any]) -> str:
    from io import StringIO

    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            "timestamp",
            "received_at",
            "sender_id",
            "sender_name",
            "text",
            "kind",
            "is_self",
            "is_read",
            "is_recalled",
            "recalled_at",
            "media",
            "quote",
        ]
    )
    for message in data["messages"]:
        quote = message.get("quote") if isinstance(message.get("quote"), dict) else {}
        writer.writerow(
            [
                _csv_cell(message["timestamp"]),
                _csv_cell(message["receivedAt"]),
                _csv_cell(message["senderId"]),
                _csv_cell(message["senderName"]),
                _csv_cell(message["text"]),
                _csv_cell(message["kind"]),
                _csv_cell("true" if message["isSelf"] else "false"),
                _csv_cell("true" if message["isRead"] else "false"),
                _csv_cell("true" if message["isRecalled"] else "false"),
                _csv_cell(message["recalledAt"]),
                _csv_cell(" | ".join(str(media.get("originalName") or media.get("kind") or "Tệp") for media in message["media"])),
                _csv_cell(str(quote.get("text") or quote.get("title") or "")),
            ]
        )
    return output.getvalue()


def export_conversation(
    storage: Storage,
    account_id: str,
    thread_id: str,
    destination: Path,
    export_format: str,
) -> Path:
    normalized = str(export_format or "").lower().lstrip(".")
    if normalized not in SUPPORTED_FORMATS:
        raise ConversationExportError("invalid_format")
    data = build_conversation_export(storage, account_id, thread_id)
    if normalized == "json":
        return _write_atomic(Path(destination), "utf-8", _write_text(_render_json(data)))
    if normalized == "txt":
        return _write_atomic(Path(destination), "utf-8", _write_text(_render_txt(data)))
    return _write_atomic(Path(destination), "utf-8-sig", _write_text(_render_csv(data)))
