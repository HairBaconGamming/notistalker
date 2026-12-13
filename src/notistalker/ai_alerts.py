from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable


_DEFAULT_KEYWORDS = (
    "deadline",
    "gap",
    "khan cap",
    "chuyen khoan",
    "thanh toan",
    "huy lich",
    "doi lich",
)


def _fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).casefold()


@dataclass(frozen=True)
class AlertCandidate:
    category: str
    reason: str
    score: float
    dedupe_key: str


def is_quiet_hour(now_ms: int, quiet_hours: str, timezone_offset_minutes: int = 0) -> bool:
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*", str(quiet_hours or ""))
    if not match:
        return False
    start_hour, start_minute, end_hour, end_minute = (int(value) for value in match.groups())
    if start_hour > 23 or end_hour > 23 or start_minute > 59 or end_minute > 59:
        return False
    local = datetime.fromtimestamp(now_ms / 1000 + timezone_offset_minutes * 60)
    minutes = local.hour * 60 + local.minute
    start = start_hour * 60 + start_minute
    end = end_hour * 60 + end_minute
    if start == end:
        return False
    if start < end:
        return start <= minutes < end
    return minutes >= start or minutes < end


def evaluate_local_importance(
    message: dict[str, Any],
    *,
    rules: Iterable[dict[str, Any]] = (),
    muted: bool = False,
) -> AlertCandidate | None:
    if muted or message.get("is_self") or message.get("is_recalled"):
        return None
    text = _fold(message.get("text"))
    if not text:
        return None
    message_id = str(message.get("message_id") or "")
    if not message_id:
        return None

    active_rules = [rule for rule in rules if rule.get("enabled", True)]
    keywords = [
        _fold(rule.get("value"))
        for rule in active_rules
        if rule.get("kind") == "keyword" and _fold(rule.get("value"))
    ] or list(_DEFAULT_KEYWORDS)
    matched_keyword = next((word for word in keywords if word in text), None)
    if matched_keyword:
        return AlertCandidate("keyword", f"Từ khóa: {matched_keyword}", 0.86, f"message:{message_id}")

    sender_id = str(message.get("sender_id") or "")
    important_senders = {
        str(rule.get("value"))
        for rule in active_rules
        if rule.get("kind") == "sender" and str(rule.get("value") or "")
    }
    if sender_id and sender_id in important_senders:
        return AlertCandidate("sender", "Người gửi ưu tiên", 0.9, f"message:{message_id}")

    mentions = message.get("mentions") or []
    if isinstance(mentions, str):
        mentions = []
    mention_ids = {str(item.get("user_id") or item.get("id") or "") for item in mentions if isinstance(item, dict)}
    account_user_id = str(message.get("account_user_id") or "")
    if account_user_id and account_user_id in mention_ids:
        return AlertCandidate("mention", "Nhắc tên trực tiếp", 0.95, f"message:{message_id}")

    media_kinds = {str(item.get("kind") or "") for item in (message.get("media") or []) if isinstance(item, dict)}
    important_media = {
        str(rule.get("value"))
        for rule in active_rules
        if rule.get("kind") == "media" and str(rule.get("value") or "")
    }
    if media_kinds & important_media:
        return AlertCandidate("media", "Tệp phương tiện quan trọng", 0.78, f"message:{message_id}")
    return None
