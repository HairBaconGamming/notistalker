from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable


_ALLOWED_MEDIA_KINDS = {"image", "video", "audio", "file", "sticker"}
_FTS_OPERATORS = re.compile(r"(?:NEAR|AND|OR|NOT|\*|\^|:|\{|\}|\(|\))")


@dataclass(frozen=True)
class SearchQueryPlan:
    terms: tuple[str, ...] = ()
    thread_id: str | None = None
    sender_id: str | None = None
    date_from_ms: int | None = None
    date_to_ms: int | None = None
    media_kinds: tuple[str, ...] = ()
    limit: int = 20


def _clean_terms(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    terms: list[str] = []
    for item in value[:8]:
        term = " ".join(str(item or "").split())
        if not term or len(term) > 80 or _FTS_OPERATORS.search(term):
            continue
        if any(ch in term for ch in ('"', "'", ";", "\x00", "\n", "\r")):
            continue
        if term.casefold() not in {existing.casefold() for existing in terms}:
            terms.append(term)
    return tuple(terms)


def validate_query_plan(
    payload: Any,
    *,
    allowed_thread_ids: Iterable[str] = (),
    allowed_sender_ids: Iterable[str] = (),
) -> SearchQueryPlan:
    if not isinstance(payload, dict):
        raise ValueError("AI trả về query plan không hợp lệ")
    forbidden = {"sql", "query", "table", "where", "match", "raw_match", "order_by"}
    if forbidden & {str(key).casefold() for key in payload}:
        raise ValueError("Query plan chứa trường không được phép")

    thread_id = str(payload.get("thread_id") or "").strip() or None
    allowed_threads = {str(value) for value in allowed_thread_ids}
    if thread_id and allowed_threads and thread_id not in allowed_threads:
        raise ValueError("Hội thoại không thuộc tài khoản hiện tại")

    sender_id = str(payload.get("sender_id") or "").strip() or None
    allowed_senders = {str(value) for value in allowed_sender_ids}
    if sender_id and allowed_senders and sender_id not in allowed_senders:
        raise ValueError("Người gửi không thuộc tài khoản hiện tại")

    def _date(key: str) -> int | None:
        value = payload.get(key)
        if value in (None, ""):
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError) as error:
            raise ValueError("Khoảng ngày không hợp lệ") from error
        return parsed if 0 < parsed < 9_999_999_999_999 else None

    date_from = _date("date_from_ms")
    date_to = _date("date_to_ms")
    if date_from and date_to and date_from > date_to:
        raise ValueError("Khoảng ngày bị đảo ngược")

    raw_kinds = payload.get("media_kinds")
    media_kinds: list[str] = []
    if isinstance(raw_kinds, list):
        for item in raw_kinds:
            kind = str(item or "").strip().casefold()
            if kind in _ALLOWED_MEDIA_KINDS and kind not in media_kinds:
                media_kinds.append(kind)

    try:
        limit = max(1, min(int(payload.get("limit", 20)), 50))
    except (TypeError, ValueError):
        limit = 20

    return SearchQueryPlan(
        terms=_clean_terms(payload.get("terms")),
        thread_id=thread_id,
        sender_id=sender_id,
        date_from_ms=date_from,
        date_to_ms=date_to,
        media_kinds=tuple(media_kinds),
        limit=limit,
    )


def build_fts_match(terms: Iterable[str]) -> str:
    cleaned = _clean_terms(list(terms))
    return " AND ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in cleaned)
