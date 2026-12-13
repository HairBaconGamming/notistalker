from __future__ import annotations

import json
import re
from typing import Any

from .face_repository import FaceRepository

_SELF_CLAIM_RE = re.compile(r"\b(?:đây là|ảnh này là|ảnh của)\s+(?:mình|tôi|tao|em|anh|chị)\b", re.IGNORECASE)
_NEGATION_RE = re.compile(r"\b(?:không|chẳng|đéo)\s+(?:phải|là)\b", re.IGNORECASE)
_DIRECT_CLAIM_RE = re.compile(r"\b(?:đây là|ảnh của|ngườii trong ảnh(?: này)? là|ngườii này là)\b", re.IGNORECASE)


def _fold(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _mention_ids(value: Any) -> set[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return set()
    if not isinstance(value, list):
        return set()
    result = set()
    for item in value:
        if isinstance(item, dict):
            uid = item.get("user_id") or item.get("userId") or item.get("uid") or item.get("id")
            if uid:
                result.add(str(uid))
        elif item:
            result.add(str(item))
    return result


class FaceIdentityObserver:
    def __init__(self, repository: FaceRepository):
        self.repository = repository

    def _nearby_messages(self, account_id: str, source: dict[str, Any]) -> list[dict[str, Any]]:
        event_at = int(source.get("event_at_ms") or source.get("server_ts_ms") or source.get("received_at_ms") or 0)
        thread_id = str(source.get("thread_id") or "")
        if not event_at or not thread_id:
            return []
        rows = self.repository.db.execute(
            """
            SELECT message_id, sender_id, sender_name, text, mentions_json,
                   COALESCE(server_ts_ms, received_at_ms) AS event_at_ms
            FROM messages
            WHERE account_id = ? AND thread_id = ?
              AND COALESCE(server_ts_ms, received_at_ms) BETWEEN ? AND ?
            ORDER BY event_at_ms ASC, message_id ASC
            """,
            (account_id, thread_id, event_at - 300_000, event_at + 300_000),
        ).fetchall()
        return [dict(row) for row in rows]

    def _participant_names(self, account_id: str, thread_id: str) -> list[tuple[str, str]]:
        rows = self.repository.db.execute(
            """
            SELECT DISTINCT sender_id, sender_name FROM messages
            WHERE account_id = ? AND thread_id = ? AND sender_id != '' AND sender_name != ''
            UNION
            SELECT user_id, display_name FROM group_members
            WHERE account_id = ? AND thread_id = ? AND display_name != ''
            """,
            (account_id, thread_id, account_id, thread_id),
        ).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def _evidence(self, account_id: str, source: dict[str, Any]) -> dict[str, Any] | None:
        messages = self._nearby_messages(account_id, source)
        source_sender = str(source.get("sender_id") or "")
        for message in messages:
            text = str(message.get("text") or "").strip()
            if not text or _NEGATION_RE.search(text):
                continue
            if str(message.get("sender_id") or "") == source_sender and _SELF_CLAIM_RE.search(text):
                return {
                    "user_id": source_sender,
                    "display_name": str(message.get("sender_name") or source.get("sender_name") or source_sender),
                    "evidence_message_id": message["message_id"],
                    "evidence_text": text,
                    "confidence": 0.98,
                }
        direct_messages = [message for message in messages if _DIRECT_CLAIM_RE.search(str(message.get("text") or ""))]
        mentioned: dict[str, dict[str, Any]] = {}
        for message in direct_messages:
            text = str(message.get("text") or "")
            for uid in _mention_ids(message.get("mentions_json")):
                mentioned[uid] = {
                    "user_id": uid,
                    "display_name": "",
                    "evidence_message_id": message["message_id"],
                    "evidence_text": text,
                    "confidence": 0.94,
                }
        if len(mentioned) == 1:
            evidence = next(iter(mentioned.values()))
            uid = evidence["user_id"]
            profile = self.repository.db.execute(
                "SELECT display_name FROM profiles WHERE account_id = ? AND user_id = ?",
                (account_id, uid),
            ).fetchone()
            evidence["display_name"] = str(profile[0] if profile else uid)
            return evidence
        if len(mentioned) > 1:
            return {"ambiguous": True, "reason": "Nhiều user_id được tag gần ảnh."}

        exact_matches: dict[str, dict[str, Any]] = {}
        participants = self._participant_names(account_id, str(source.get("thread_id") or ""))
        for message in direct_messages:
            text = str(message.get("text") or "")
            folded = _fold(text)
            for uid, display_name in participants:
                name = _fold(display_name)
                if not name:
                    continue
                if f"đây là {name}" in folded or f"ảnh của {name}" in folded or f"@{name}" in folded:
                    exact_matches[uid] = {
                        "user_id": uid,
                        "display_name": display_name,
                        "evidence_message_id": message["message_id"],
                        "evidence_text": text,
                        "confidence": 0.92,
                    }
        if len(exact_matches) == 1:
            return next(iter(exact_matches.values()))
        if len(exact_matches) > 1:
            return {"ambiguous": True, "reason": "Nhiều tên thành viên khớp bằng chứng."}
        return None

    def observe(self, account_id: str, source: dict[str, Any], labels: list[dict[str, Any]]) -> dict[str, Any]:
        if len(labels) != 1:
            return {"status": "review-required", "reason": "Chỉ tự định danh khi ảnh có đúng một khuôn mặt."}
        cluster = labels[0]
        evidence = self._evidence(account_id, source)
        if not evidence:
            return {"status": "no-direct-evidence"}
        if evidence.get("ambiguous"):
            suggestion = self.repository.create_suggestion(account_id, cluster["cluster_id"], evidence, conflict=True)
            return {"status": "conflict", "suggestion": suggestion}
        if cluster.get("status") in {"manual", "auto-confirmed"} and cluster.get("user_id") and cluster["user_id"] != evidence["user_id"]:
            suggestion = self.repository.create_suggestion(account_id, cluster["cluster_id"], evidence, conflict=True)
            return {"status": "conflict", "suggestion": suggestion}
        updated = self.repository.label_cluster(
            account_id,
            cluster["cluster_id"],
            evidence["user_id"],
            evidence["display_name"],
            source="observer",
        )
        audit = self.repository.create_suggestion(
            account_id,
            cluster["cluster_id"] if updated["cluster_id"] == cluster["cluster_id"] else updated["cluster_id"],
            {**evidence, "status": "auto-accepted"},
        )
        return {"status": "auto-accepted", "cluster": updated, "suggestion": audit}
