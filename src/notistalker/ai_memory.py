from __future__ import annotations

import hashlib
import math
import re
import struct
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable


# ============================================================================
# Bộ lọc dữ liệu nhạy cảm & bảo vệ quyền riêng tư
# ============================================================================

_SENSITIVE_FOLDED_PATTERN = re.compile(
    r"(?:"
    r"mat\s*khau|password|passwd|ma\s*pin|pin\s*code|"
    r"otp|ma\s*xac\s*thuc|2fa|cvv|cvc|"
    r"api[\s_-]?key|secret[\s_-]?key|private[\s_-]?key|access[\s_-]?token|bearer\s+[a-z0-9._-]+|"
    r"stk|so\s*(?:the|tk|tai\s*khoan|cmnd|cccd|ho\s*chieu|bhyt|bao\s*hiem)|"
    r"can\s*cuoc|passport|ma\s*so\s*thue"
    r")",
    re.IGNORECASE,
)

# Nhận diện chuỗi API key / token thô trên văn bản gốc trước khi fold
_SENSITIVE_RAW_TOKEN_PATTERN = re.compile(
    r"(?:\bAIza[0-9A-Za-z_-]{20,}\b|\bsk-[0-9A-Za-z_-]{20,}\b|\bghp_[0-9A-Za-z]{20,}\b)"
)


# ============================================================================
# Bộ nhận diện ngữ nghĩa tiếng Việt (tránh bắt nhầm từ đa nghĩa & câu hỏi)
# ============================================================================

_QUESTION_PATTERN = re.compile(
    r"(?:\?\s*$|"
    r"\b(?:khi\s+nao|bao\s+gio|may\s+gio|bao\s+nhieu|o\s+dau|tai\s+sao|vi\s+sao|"
    r"ai\s+biet|co\s+ai|phai\s+khong|dung\s+khong|chua\s+vay|chua\s+nhi|ha|ho)\s*[?!.]*\s*$|"
    r"\bco\s+(?:thich|can|phai|chot|hop)\s+[^.?!]{1,40}\s+khong\b)",
    re.IGNORECASE,
)

_DEADLINE_PATTERN = re.compile(
    r"(?:"
    r"\bdeadline\b|\bhan\s+(?:chot|cuoi|nop|ban\s+giao)\b|\btre\s+nhat\b|\bkip\s+truoc\b|"
    r"\b(?:truoc|dung|vao\s+luc)\s+\d{1,2}(?::\d{2})?\s*(?:gio|h)\b|"
    r"\btruoc\s+(?:thu\s*[2-7]|chu\s*nhat|cn|ngay\s*mai|mai|mot|tuan\s*sau|cuoi\s*tuan|cuoi\s*thang)\b|"
    r"\bngay\s+\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b"
    r")",
    re.IGNORECASE,
)

_DECISION_PATTERN = re.compile(
    r"(?:"
    r"\bquyet\s+(?:dinh|vay)\b|\bchot(?:\s+(?:don|keo|lich|nha|nhe|di|luon|vay))?\b|"
    r"\bthong\s+nhat(?:\s+la)?\b|\b(?:doi|chuyen)\s+(?:lich|sang)\b|"
    r"\b(?:hop\s+vao|lich\s+hop|huy\s+lich|hoan\s+lich)\b|\bcu\s+the\s+(?:nhe|nha|di)\b"
    r")",
    re.IGNORECASE,
)

_COMMITMENT_PATTERN = re.compile(
    r"(?:"
    r"\b(?:toi|minh|tao|to|em|anh|chi|bon\s+minh|nhom\s+minh)\s+"
    r"(?:se|hua|cam\s+ket|nhan\s+vu|phu\s+trach|lo\s+vu)\b|"
    r"\bde\s+(?:toi|minh|tao|to|em|anh|chi)\s+"
    r"(?:gui|lam|xong|lo|check|kiem\s+tra|sua|viet|book|dat|lien\s+he)\b|"
    r"\b(?:se|can|phai)\s+(?:gui|lam|xong|hoan\s+thanh|nop|ban\s+giao)\b"
    r")",
    re.IGNORECASE,
)

_PREFERENCE_PATTERN = re.compile(
    r"(?:"
    r"\b(?:toi|minh|tao|to|em|anh|chi)?\s*(?:rat\s+|cuc\s+|sieu\s+)?"
    r"(?:thich|me|nghien|khoai|chuong|uu\s+tien)\b|"
    r"\b(?:khong\s+thich|ghet|di\s+ung|so|kieng|khong\s+an\s+duoc|khong\s+uong\s+duoc)\b|"
    r"\bgu\s+(?:cua\s+)?(?:toi|minh|tao|to|em|anh|chi)\b|"
    r"\b(?:toi|minh|tao|to|em|anh|chi|rat|thuong)\s+hay\s+"
    r"(?:an|uong|di|choi|xem|nghe|dung|thuc|ngu|noi|nhan|chat)\b|"
    r"\b(?:toi|minh|tao|to|em|anh|chi)\s+luon\b|\bluon\s+(?:thich|chon|uu\s+tien)\b|"
    r"\b(?:toi|minh|tao|to|em|anh|chi)\s+(?:thuong|hay)\s+"
    r"(?:tra\s+loi|noi|viet|lam)\b|"
    r"\bthuong\s+(?:tra\s+loi|tra\s+loi\s+ngan|noi|viet|lam)\b|"
    r"\bquen\s+xung\s+ho\b|\bgioi\s+dieu\b"
    r")",
    re.IGNORECASE,
)

_FACT_PATTERN = re.compile(
    r"(?:"
    r"\bsinh\s+nhat\b|\bque\s+(?:o|tai)\b|\b(?:nha|song|lam\s+viec|hoc)\s+(?:o|tai)\b|"
    r"\b(?:nuoi\s+meo|nuoi\s+cho|an\s+chay|khong\s+uong\s+duoc\s+bia|khong\s+uong\s+duoc\s+ruou)\b"
    r")",
    re.IGNORECASE,
)

_PLACEHOLDER_ONLY_RE = re.compile(
    r"^\[(?:sticker|hình ảnh|tin nhắn thoại|video|tệp đính kèm|liên kết)(?::[^\]]*)?\]$",
    re.IGNORECASE,
)

_KIND_PRIORITY: dict[str, int] = {
    "deadline": 5,
    "decision": 4,
    "commitment": 3,
    "fact": 2,
    "preference": 1,
}


@dataclass(frozen=True)
class MemoryCandidate:
    subject_type: str
    subject_id: str
    kind: str
    content: str
    source_message_id: str
    confidence: float
    thread_id: str = ""


_KIND_TRAIT_LABELS = {
    "personality": "Xu hướng giao tiếp",
    "preference": "Sở thích & ưu tiên",
    "decision": "Cách ra quyết định",
    "commitment": "Cam kết & trách nhiệm",
    "deadline": "Hạn chót quan tâm",
    "fact": "Thông tin",
}


@dataclass(frozen=True)
class MemberTraitCandidate:
    subject_id: str
    label: str
    content: str
    source_message_id: str
    confidence: float
    thread_id: str = ""
    origin: str = "ai"


def _fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).casefold()


def _clean_sentence(text: str) -> str:
    cleaned = " ".join(str(text or "").split()).strip(" -–—•\t")
    if len(cleaned) > 320:
        cleaned = cleaned[:317].rstrip() + "..."
    return cleaned


def _fingerprint(text: str) -> str:
    """Chuẩn hóa câu về dạng dấu vân tay không dấu, bỏ dấu câu thừa để khử trùng lặp chính xác."""
    folded = _fold(text)
    return re.sub(r"[^a-z0-9\s]+", " ", folded).strip()


def _token_set(text: str) -> set[str]:
    return {tok for tok in _fingerprint(text).split() if len(tok) >= 2}


def _is_near_duplicate(text_a: str, text_b: str, *, threshold: float = 0.75) -> bool:
    fp_a = _fingerprint(text_a)
    fp_b = _fingerprint(text_b)
    if not fp_a or not fp_b:
        return False
    if fp_a == fp_b:
        return True
    if min(len(fp_a), len(fp_b)) >= 14 and (fp_a in fp_b or fp_b in fp_a):
        return True
    tokens_a = _token_set(fp_a)
    tokens_b = _token_set(fp_b)
    if not tokens_a or not tokens_b:
        return False
    overlap = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
    return overlap >= threshold


def is_sensitive_text(text: str) -> bool:
    raw = str(text or "")
    if not raw.strip():
        return False
    if _SENSITIVE_RAW_TOKEN_PATTERN.search(raw):
        return True
    return bool(_SENSITIVE_FOLDED_PATTERN.search(_fold(raw)))


def _classify(text: str) -> str | None:
    cleaned = _clean_sentence(text)
    if not cleaned or _PLACEHOLDER_ONLY_RE.match(cleaned):
        return None
    folded = _fold(cleaned)
    # Bỏ qua câu hỏi thuần túy để tránh lưu câu hỏi thành quyết định/deadline giả
    if _QUESTION_PATTERN.search(folded):
        return None
    if _DEADLINE_PATTERN.search(folded):
        return "deadline"
    if _DECISION_PATTERN.search(folded):
        return "decision"
    if _COMMITMENT_PATTERN.search(folded):
        return "commitment"
    if _PREFERENCE_PATTERN.search(folded):
        return "preference"
    if _FACT_PATTERN.search(folded):
        return "fact"
    return None


def _score_candidate_confidence(kind: str, sentence: str) -> float:
    base = {
        "deadline": 0.78,
        "decision": 0.75,
        "commitment": 0.70,
        "fact": 0.68,
        "preference": 0.64,
    }.get(kind, 0.60)
    folded = _fold(sentence)
    # Tăng độ tin cậy nếu có mốc giờ/ngày cụ thể hoặc chủ ngữ ngôi thứ nhất rõ ràng
    if re.search(r"\b\d{1,2}(?::\d{2})?\s*(?:gio|h)\b|\b\d{1,2}[/-]\d{1,2}\b", folded):
        base += 0.06
    if re.search(r"\b(?:toi|minh|tao|to|em|anh|chi)\b", folded):
        base += 0.04
    return round(min(0.92, base), 2)


def extract_local_memories(
    messages: Iterable[dict[str, Any]],
    *,
    thread_id: str,
    member_id: str | None = None,
) -> list[MemoryCandidate]:
    """Trích xuất ký ức cục bộ từ luồng tin nhắn, lọc nhiễu và gắn đúng ngữ cảnh hội thoại."""
    candidates: list[MemoryCandidate] = []
    seen_keys: set[tuple[str, str, str, str]] = set()
    clean_thread_id = str(thread_id or "")

    for message in messages:
        if not isinstance(message, dict):
            continue
        raw_text = str(message.get("text") or "")
        text = _clean_sentence(raw_text)
        message_id = str(message.get("message_id") or message.get("messageId") or "").strip()
        if not text or not message_id or is_sensitive_text(raw_text):
            continue
        if _PLACEHOLDER_ONLY_RE.match(text):
            continue
        sender_id = str(message.get("sender_id") or message.get("senderId") or "").strip()
        if member_id and sender_id != str(member_id):
            continue
        if message.get("is_self") or message.get("isSelf") or str(message.get("client_request_id") or "").startswith("ai:"):
            continue

        for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
            cleaned = _clean_sentence(sentence)
            if len(cleaned) < 8 or is_sensitive_text(cleaned):
                continue
            kind = _classify(cleaned)
            if not kind:
                continue
            subject_type = "member" if member_id else "thread"
            subject_id = str(member_id or clean_thread_id)
            dedupe_key = (subject_type, subject_id, kind, _fingerprint(cleaned))
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)

            candidates.append(
                MemoryCandidate(
                    subject_type=subject_type,
                    subject_id=subject_id,
                    kind=kind,
                    content=cleaned,
                    source_message_id=message_id,
                    confidence=_score_candidate_confidence(kind, cleaned),
                    thread_id=clean_thread_id,
                )
            )
    return candidates


def merge_member_profile(
    profile: dict[str, Any] | None,
    candidates: Iterable[MemberTraitCandidate],
    *,
    display_name: str = "",
    analysis_summary: str = "",
) -> dict[str, Any]:
    """Hợp nhất đặc điểm thành viên vào hồ sơ, tôn trọng chỉnh sửa của người dùng và khử trùng lặp gần."""
    existing = profile if isinstance(profile, dict) else {}
    traits = [dict(item) for item in existing.get("traits", []) if isinstance(item, dict)]

    raw_suppressed = existing.get("suppressed_source_message_ids")
    suppressed = (
        [str(item) for item in raw_suppressed if str(item)][-500:]
        if isinstance(raw_suppressed, list)
        else []
    )
    for trait in traits:
        for source in trait.get("sources", []):
            if isinstance(source, dict) and str(source.get("message_id") or ""):
                suppressed.append(str(source["message_id"]))
    suppressed = list(dict.fromkeys(suppressed))[-500:]
    known_sources = set(suppressed)

    by_key = {_fingerprint(str(item.get("content") or "")): item for item in traits if item.get("content")}
    by_label = {_fold(str(item.get("label") or "")): item for item in traits if item.get("label")}
    added_any = False

    for candidate in candidates:
        source_message_id = str(candidate.source_message_id or "").strip()
        if not source_message_id or source_message_id in known_sources:
            continue
        clean_content = _clean_sentence(candidate.content)
        if not clean_content or is_sensitive_text(clean_content):
            suppressed.append(source_message_id)
            known_sources.add(source_message_id)
            continue

        key = _fingerprint(clean_content)
        raw_label = _clean_sentence(getattr(candidate, "label", "") or getattr(candidate, "kind", ""))
        raw_label = _KIND_TRAIT_LABELS.get(raw_label.casefold(), raw_label)
        label = raw_label[:160] or clean_content[:160]
        label_key = _fold(label)

        current = by_key.get(key) or by_label.get(label_key)
        if current is None:
            for existing_trait in traits:
                if _is_near_duplicate(clean_content, str(existing_trait.get("content") or ""), threshold=0.72):
                    current = existing_trait
                    break

        origin = getattr(candidate, "origin", "ai")
        now_ms = int(time.time() * 1000)
        source = {
            "message_id": source_message_id,
            "thread_id": getattr(candidate, "thread_id", "") or "",
            "event_at_ms": int(getattr(candidate, "event_at_ms", 0) or now_ms),
            "created_at_ms": now_ms,
        }
        suppressed.append(source_message_id)
        known_sources.add(source_message_id)

        if current is None:
            item = {
                "key": label_key[:120] or key[:120],
                "label": label,
                "content": clean_content,
                "confidence": float(candidate.confidence),
                "status": "active",
                "origin": origin if origin in {"ai", "user"} else "legacy",
                "created_at_ms": now_ms,
                "updated_at_ms": now_ms,
                "sources": [source],
            }
            traits.append(item)
            if key:
                by_key[key] = item
            if label_key:
                by_label[label_key] = item
            added_any = True
            continue

        # Không khôi phục hoặc ghi đè đặc điểm đã bị người dùng chủ động xóa
        if str(current.get("status") or "active") == "deleted":
            continue

        is_user_owned = current.get("origin") == "user"
        if not is_user_owned and origin == "ai" and current.get("origin") != "ai":
            current["origin"] = "ai"
        if not is_user_owned and raw_label:
            current["label"] = label
        # Cập nhật nội dung nếu bản mới chi tiết hơn và có độ tin cậy cao hơn (khi chưa bị user khóa)
        if (
            not is_user_owned
            and float(candidate.confidence) >= float(current.get("confidence") or 0.5)
            and len(clean_content) > len(str(current.get("content") or "")) + 6
        ):
            current["content"] = clean_content
            if key:
                by_key[key] = current

        sources = [dict(item) for item in current.get("sources", []) if isinstance(item, dict)]
        if not any(str(item.get("message_id") or "") == source_message_id for item in sources):
            sources.append(source)
        current["sources"] = sources[-20:]
        current["updated_at_ms"] = now_ms
        current["confidence"] = round(
            min(0.98, max(float(current.get("confidence") or 0.5), float(candidate.confidence)) + 0.03),
            3,
        )

    summary_source = "user" if existing.get("summary_source") == "user" else "auto"
    summary = str(existing.get("summary") or "").strip()
    clean_summary = _clean_sentence(analysis_summary)[:2000]
    if summary_source == "auto" and clean_summary and not is_sensitive_text(clean_summary):
        summary = clean_summary
    elif summary_source == "auto" and added_any:
        learned_labels = [
            str(item.get("label") or "")
            for item in traits
            if item.get("status") in {"active", "pending"} and str(item.get("label") or "")
        ][:5]
        if learned_labels:
            summary = "Thành viên có xu hướng: " + "; ".join(dict.fromkeys(learned_labels))

    active_confidences = [
        float(item.get("confidence") or 0.0)
        for item in traits
        if str(item.get("status") or "active") != "deleted"
    ]
    return {
        "display_name": display_name or str(existing.get("display_name") or ""),
        "summary": summary,
        "summary_source": summary_source,
        "suppressed_source_message_ids": list(dict.fromkeys(suppressed))[-500:],
        "traits": traits[-50:],
        "confidence": max(active_confidences or [0.5]),
        "is_pinned": bool(existing.get("is_pinned")),
    }


def consolidate_candidates(candidates: Iterable[MemoryCandidate]) -> list[MemoryCandidate]:
    """Gộp các ứng viên ký ức trùng lặp hoặc gần giống nhau và cộng dồn độ tin cậy."""
    merged: list[MemoryCandidate] = []
    for candidate in candidates:
        if is_sensitive_text(candidate.content):
            continue
        matched_idx: int | None = None
        for idx, current in enumerate(merged):
            if current.subject_type != candidate.subject_type or current.subject_id != candidate.subject_id:
                continue
            if _is_near_duplicate(current.content, candidate.content, threshold=0.78):
                matched_idx = idx
                break
        if matched_idx is None:
            merged.append(candidate)
            continue

        current = merged[matched_idx]
        support = round(min(0.98, max(current.confidence, candidate.confidence) + 0.08), 3)
        # Ưu tiên giữ câu diễn đạt rõ ràng/đầy đủ hơn và loại ký ức có độ ưu tiên cao hơn
        best_content = (
            candidate.content
            if len(candidate.content) > len(current.content) and candidate.confidence >= current.confidence
            else current.content
        )
        best_kind = (
            candidate.kind
            if _KIND_PRIORITY.get(candidate.kind, 0) > _KIND_PRIORITY.get(current.kind, 0)
            else current.kind
        )
        merged[matched_idx] = MemoryCandidate(
            subject_type=current.subject_type,
            subject_id=current.subject_id,
            kind=best_kind,
            content=best_content,
            source_message_id=current.source_message_id or candidate.source_message_id,
            confidence=support,
            thread_id=current.thread_id or candidate.thread_id,
        )
    return merged


def _pick_best_sentence(text: str) -> tuple[str, str | None]:
    """Chọn câu giàu thông tin nhất trong một tin nhắn nhiều câu thay vì chỉ lấy câu đầu tiên."""
    sentences = [_clean_sentence(s) for s in re.split(r"(?<=[.!?])\s+|\n+", text) if _clean_sentence(s)]
    if not sentences:
        return text, _classify(text)
    best_sentence = sentences[0]
    best_kind = _classify(best_sentence)
    best_rank = _KIND_PRIORITY.get(best_kind or "", 0)
    for sentence in sentences[1:]:
        kind = _classify(sentence)
        rank = _KIND_PRIORITY.get(kind or "", 0)
        if rank > best_rank or (rank == best_rank and rank > 0 and len(sentence) > len(best_sentence)):
            best_sentence = sentence
            best_kind = kind
            best_rank = rank
    return best_sentence, best_kind


def compress_context(
    messages: Iterable[dict[str, Any]],
    *,
    previous_summary: str = "",
    max_chars: int = 1800,
) -> tuple[str, list[str]]:
    """Nén lịch sử hội thoại theo độ ưu tiên sự kiện/quyết định nhưng vẫn giữ đúng trình tự thời gian."""
    items = [item for item in messages if isinstance(item, dict) and str(item.get("text") or "").strip()]
    if not items and not previous_summary.strip():
        return "", []

    lines: list[str] = []
    used = 0
    previous = " ".join(str(previous_summary or "").split())
    previous_keys: set[str] = set()
    if previous:
        snippet = previous[: min(len(previous), 700)]
        lines.append(f"Tóm tắt trước: {snippet}")
        used = len(lines[0]) + 1
        previous_keys = {
            _fingerprint(part)[:80]
            for part in re.split(r"\n+|(?<=[.!?])\s+(?=-)|\s+(?=- )", previous)
            if len(_fingerprint(part).strip(" -")) >= 12
        }

    prioritized: list[tuple[int, int, dict[str, Any], str]] = []
    fallback: list[tuple[int, int, dict[str, Any], str]] = []
    for index, message in enumerate(items):
        raw_text = str(message.get("text") or "")
        text = _clean_sentence(raw_text)
        if not text or is_sensitive_text(raw_text) or _PLACEHOLDER_ONLY_RE.match(text):
            continue
        sentence, kind = _pick_best_sentence(text)
        priority = _KIND_PRIORITY.get(kind or "", 0)
        entry = (priority, index, message, sentence)
        if priority > 0:
            prioritized.append(entry)
        else:
            fallback.append(entry)

    # Ưu tiên sự kiện quan trọng trước, bổ sung tin nhắn gần nhất để giữ mạch hội thoại
    prioritized.sort(key=lambda item: (-item[0], -item[1]))
    chosen_pool = prioritized[:12]
    if len(chosen_pool) < 6 and fallback:
        recent_fallback = fallback[-max(2, 6 - len(chosen_pool)) :]
        chosen_pool.extend(recent_fallback)

    # Sắp xếp lại theo thứ tự thời gian tăng dần (index) để bản tóm tắt đọc mạch lạc
    chosen_pool.sort(key=lambda item: item[1])

    selected_ids: list[str] = []
    selected_keys: set[str] = set()
    for _priority, _index, message, sentence in chosen_pool[:16]:
        fingerprint = _fingerprint(sentence)[:80]
        if fingerprint and (fingerprint in previous_keys or fingerprint in selected_keys):
            continue
        sender = _clean_sentence(
            str(
                message.get("sender_name")
                or message.get("resolved_sender_name")
                or message.get("sender_id")
                or "Thành viên"
            )
        )[:80]
        line = f"- {sender}: {sentence[:260]}"
        if used + len(line) + 1 > max_chars:
            continue
        lines.append(line)
        used += len(line) + 1
        if fingerprint:
            selected_keys.add(fingerprint)
        message_id = str(message.get("message_id") or message.get("messageId") or "")
        if message_id:
            selected_ids.append(message_id)

    if not lines:
        return "", []
    summary = "\n".join(lines)
    if len(summary) > max_chars:
        summary = summary[: max_chars - 1].rstrip() + "…"
    all_ids = [
        str(item.get("message_id") or item.get("messageId") or "")
        for item in items
        if str(item.get("message_id") or item.get("messageId") or "")
    ]
    return summary, list(dict.fromkeys([*selected_ids, *all_ids]))[:500]


def select_memory_context(
    memories: Iterable[dict[str, Any]],
    *,
    limit: int = 12,
    max_chars: int = 2400,
    query: str = "",
    thread_id: str = "",
) -> list[dict[str, Any]]:
    """Chọn và xếp hạng các ký ức liên quan nhất trong ngân sách ký tự cho phép."""
    query_tokens = _token_set(query)
    clean_thread = str(thread_id or "").strip()

    scored_memories: list[tuple[float, int, dict[str, Any], str]] = []
    for idx, memory in enumerate(memories):
        if not isinstance(memory, dict):
            continue
        status = str(memory.get("status") or "active").casefold()
        if status in {"deleted", "suppressed", "archived"}:
            continue
        raw_content = str(memory.get("content") or memory.get("text") or "")
        content = _clean_sentence(raw_content)
        if not content or is_sensitive_text(raw_content):
            continue

        kind = str(memory.get("kind") or "fact").casefold()
        confidence = float(memory.get("confidence") or 0.5)
        is_pinned = bool(memory.get("is_pinned"))
        mem_thread = str(memory.get("thread_id") or "").strip()

        score = confidence + (_KIND_PRIORITY.get(kind, 1) * 0.15)
        if is_pinned:
            score += 10.0
        if clean_thread and mem_thread == clean_thread:
            score += 1.2
        if query_tokens:
            mem_tokens = _token_set(content)
            overlap = len(query_tokens & mem_tokens)
            if overlap > 0:
                score += overlap * 0.85

        scored_memories.append((score, -idx, memory, content))

    scored_memories.sort(key=lambda item: (item[0], item[1]), reverse=True)

    selected: list[dict[str, Any]] = []
    seen_contents: list[str] = []
    used = 0
    max_items = max(1, int(limit))

    for _score, _neg_idx, memory, content in scored_memories:
        if any(_is_near_duplicate(content, prev, threshold=0.82) for prev in seen_contents):
            continue
        cost = len(content) + 80
        if used + cost > max_chars:
            continue
        selected.append(
            {
                "scope": memory.get("subject_type") or "thread",
                "subject": memory.get("subject_id") or "",
                "kind": memory.get("kind") or "fact",
                "content": content,
                "source_message_id": memory.get("source_message_id") or "",
                "event_at_ms": memory.get("event_at_ms") or memory.get("source_event_at_ms") or 0,
                "created_at_ms": memory.get("created_at_ms") or 0,
                "updated_at_ms": memory.get("updated_at_ms") or 0,
                "created_at": memory.get("created_at") or "",
                "updated_at": memory.get("updated_at") or "",
                "confidence": float(memory.get("confidence") or 0.0),
            }
        )
        seen_contents.append(content)
        used += cost
        if len(selected) >= max_items:
            break

    return selected


# ============================================================================
# Vector lexical cục bộ cho ký ức sự kiện (token + character n-gram)
# ============================================================================

MEMORY_VECTOR_DIMS = 256
MEMORY_SCORE_ALPHA = 0.8
MEMORY_RECENCY_HALF_LIFE_DAYS = 30.0
MEMORY_DUPLICATE_COSINE = 0.88
_MS_PER_DAY = 86_400_000.0


def _vector_features(text: str) -> list[str]:
    folded = _fingerprint(text)
    tokens = [tok for tok in folded.split() if tok]
    features: list[str] = [f"t:{tok}" for tok in tokens]
    features.extend(f"b:{a}_{b}" for a, b in zip(tokens, tokens[1:]))
    compact = f" {folded} "
    for size in (3, 4):
        for index in range(max(0, len(compact) - size + 1)):
            gram = compact[index : index + size]
            if gram.strip():
                features.append(f"c{size}:{gram}")
    return features


def encode_memory_vector(text: str, *, dims: int = MEMORY_VECTOR_DIMS) -> bytes:
    """Mã hoá văn bản thành vector thưa đã chuẩn hoá L2, lưu dạng float32 BLOB."""
    size = max(8, int(dims))
    counts = [0.0] * size
    for feature in _vector_features(str(text or "")):
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        counts[int.from_bytes(digest, "little") % size] += 1.0
    norm = math.sqrt(sum(value * value for value in counts))
    if norm > 0:
        counts = [value / norm for value in counts]
    return struct.pack(f"<{size}f", *counts)


def decode_memory_vector(blob: Any, *, dims: int = MEMORY_VECTOR_DIMS) -> list[float]:
    if not blob:
        return []
    byte_count = len(blob)
    if byte_count < 4 or byte_count % 4:
        return []
    count = byte_count // 4
    try:
        values = list(struct.unpack(f"<{count}f", bytes(blob)))
    except (struct.error, TypeError, ValueError):
        return []
    if count != int(dims):
        # Vector cũ/khác số chiều vẫn dùng được miễn là hai bên cùng chiều.
        return values
    return values


def cosine_similarity(left: Any, right: Any) -> float:
    left_values = decode_memory_vector(left) if isinstance(left, (bytes, bytearray, memoryview)) else list(left or [])
    right_values = decode_memory_vector(right) if isinstance(right, (bytes, bytearray, memoryview)) else list(right or [])
    if not left_values or not right_values or len(left_values) != len(right_values):
        return 0.0
    dot = 0.0
    norm_left = 0.0
    norm_right = 0.0
    for a, b in zip(left_values, right_values):
        dot += a * b
        norm_left += a * a
        norm_right += b * b
    if norm_left <= 0 or norm_right <= 0:
        return 0.0
    return max(-1.0, min(1.0, dot / math.sqrt(norm_left * norm_right)))


def lexical_similarity(left_text: str, right_text: str) -> float:
    return cosine_similarity(
        encode_memory_vector(left_text),
        encode_memory_vector(right_text),
    )


def memory_recency_weight(delta_ms: float, *, half_life_days: float = MEMORY_RECENCY_HALF_LIFE_DAYS) -> float:
    """Trọng số suy giảm theo thời gian, không bao giờ bằng 0 nên ký ức cũ vẫn có thể truy hồi."""
    half_life_ms = max(1.0, float(half_life_days)) * _MS_PER_DAY
    lam = math.log(2.0) / half_life_ms
    return math.exp(-lam * max(0.0, float(delta_ms)))


def score_memory_recall(
    cosine: float,
    delta_ms: float,
    *,
    alpha: float = MEMORY_SCORE_ALPHA,
    half_life_days: float = MEMORY_RECENCY_HALF_LIFE_DAYS,
    importance_score: float = 1.0,
    is_pinned: bool = False,
) -> dict[str, float]:
    """score = α·cosine + (1−α)·recency·(0.55 + 0.45·importance); điểm càng cao càng liên quan.

    Ký ức quan trọng/cảm xúc mạnh giữ thứ hạng tốt hơn ký ức vụn vặt cùng tuổi.
    """
    safe_alpha = max(0.0, min(1.0, float(alpha)))
    similarity = max(0.0, min(1.0, float(cosine)))
    importance = 1.0 if is_pinned else max(0.0, min(1.0, float(importance_score)))
    recency = memory_recency_weight(delta_ms, half_life_days=half_life_days)
    relevance = recency * (0.55 + 0.45 * importance)
    return {
        "score": round(safe_alpha * similarity + (1.0 - safe_alpha) * relevance, 6),
        "cosine": round(similarity, 6),
        "recency": round(recency, 6),
        "importance": round(importance, 6),
    }


# ============================================================================
# Chấm điểm quan trọng & suy giảm ký ức sự kiện (episodic importance / forgetting)

MEMORY_IMPORTANCE_BASE_WEIGHT = 0.55
MEMORY_EMOTION_WEIGHT = 0.30
MEMORY_RECALL_REINFORCE_WEIGHT = 0.15
MEMORY_DECAY_BASE_HALF_LIFE_DAYS = 45.0
MEMORY_DECAY_MIN_HALF_LIFE_DAYS = 21.0
MEMORY_DECAY_MAX_HALF_LIFE_DAYS = 180.0
MEMORY_DECAY_FLOOR = 0.15
MEMORY_FORGET_SCORE_THRESHOLD = 0.12
MEMORY_COMPRESS_SCORE_THRESHOLD = 0.30
MEMORY_FORGET_MIN_AGE_DAYS = 45.0
MEMORY_COMPRESS_MIN_AGE_DAYS = 30.0
MEMORY_RECALL_PROTECT_COUNT = 2
MEMORY_FORGET_PROTECT_IMPORTANCE = 4


def _memory_clamp(value: Any, low: float = 0.0, high: float = 1.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(high, number))


def compute_memory_importance_score(
    importance: Any,
    *,
    emotion_intensity: Any = 0.0,
    recall_count: Any = 0,
    is_pinned: bool = False,
) -> float:
    """Điểm quan trọng 0..1 = 55% importance + 30% cảm xúc + 15% số lần được nhớ lại."""
    if is_pinned:
        return 1.0
    try:
        base = max(1, min(5, int(importance or 1)))
    except (TypeError, ValueError):
        base = 1
    try:
        recalls = max(0, int(recall_count or 0))
    except (TypeError, ValueError):
        recalls = 0
    recall_boost = min(1.0, math.log1p(recalls) / math.log1p(8))
    score = (
        MEMORY_IMPORTANCE_BASE_WEIGHT * (base / 5.0)
        + MEMORY_EMOTION_WEIGHT * _memory_clamp(emotion_intensity)
        + MEMORY_RECALL_REINFORCE_WEIGHT * recall_boost
    )
    return round(max(0.05, min(1.0, score)), 6)


def memory_decay_half_life_days(
    importance: Any = 3,
    *,
    emotion_intensity: Any = 0.0,
) -> float:
    """Bán thời gian quên: ký ức quan trọng/cảm xúc mạnh phai chậm hơn (21–180 ngày)."""
    try:
        base = max(1, min(5, int(importance or 1)))
    except (TypeError, ValueError):
        base = 1
    factor = 0.7 + 0.5 * (base / 5.0) + 0.6 * _memory_clamp(emotion_intensity)
    return round(
        max(
            MEMORY_DECAY_MIN_HALF_LIFE_DAYS,
            min(MEMORY_DECAY_MAX_HALF_LIFE_DAYS, MEMORY_DECAY_BASE_HALF_LIFE_DAYS * factor),
        ),
        2,
    )


def decayed_memory_score(
    memory: dict[str, Any],
    *,
    now_ms: int,
    half_life_days: float | None = None,
) -> float:
    """Điểm hiện tại của ký ức sau suy giảm: base × (0.15 + 0.85·2^(−tuổi/half-life))."""
    if not isinstance(memory, dict):
        return 0.0
    if memory.get("is_pinned"):
        return 1.0
    base = _memory_clamp(
        memory.get("importance_score")
        or compute_memory_importance_score(
            memory.get("importance"),
            emotion_intensity=memory.get("emotion_intensity"),
            recall_count=memory.get("recall_count"),
        )
    )
    life = half_life_days
    if life is None:
        life = memory.get("decay_half_life_days") or memory_decay_half_life_days(
            memory.get("importance"),
            emotion_intensity=memory.get("emotion_intensity"),
        )
    try:
        life = max(1.0, float(life))
    except (TypeError, ValueError):
        life = MEMORY_DECAY_BASE_HALF_LIFE_DAYS
    event_at = memory_event_at_ms(memory, fallback_ms=now_ms)
    age_days = max(0.0, float(now_ms - event_at)) / _MS_PER_DAY
    recency = math.exp(-math.log(2.0) * age_days / life)
    return round(base * (MEMORY_DECAY_FLOOR + (1.0 - MEMORY_DECAY_FLOOR) * recency), 6)


def memory_forget_action(
    memory: dict[str, Any],
    *,
    now_ms: int,
    forget_threshold: float = MEMORY_FORGET_SCORE_THRESHOLD,
    compress_threshold: float = MEMORY_COMPRESS_SCORE_THRESHOLD,
    forget_min_age_days: float = MEMORY_FORGET_MIN_AGE_DAYS,
    compress_min_age_days: float = MEMORY_COMPRESS_MIN_AGE_DAYS,
    recall_protect_count: int = MEMORY_RECALL_PROTECT_COUNT,
) -> str:
    """Quyết định "keep" | "compress" | "delete" cho một ký ức dựa trên điểm suy giảm."""
    if not isinstance(memory, dict) or memory.get("is_pinned"):
        return "keep"
    try:
        recall_count = max(0, int(memory.get("recall_count") or 0))
    except (TypeError, ValueError):
        recall_count = 0
    if recall_count >= max(1, int(recall_protect_count)):
        return "keep"
    event_at = memory_event_at_ms(memory, fallback_ms=now_ms)
    age_days = max(0.0, float(now_ms - event_at)) / _MS_PER_DAY
    score = decayed_memory_score(memory, now_ms=now_ms)
    if score <= forget_threshold and age_days >= max(0.0, float(forget_min_age_days)):
        # Ký ức quan trọng không bao giờ bị xóa hẳn, chỉ nén lại.
        try:
            importance = max(1, min(5, int(memory.get("importance") or 1)))
        except (TypeError, ValueError):
            importance = 1
        if importance >= MEMORY_FORGET_PROTECT_IMPORTANCE:
            return "keep" if memory.get("is_compressed") else "compress"
        return "delete"
    if score <= compress_threshold and age_days >= max(0.0, float(compress_min_age_days)):
        return "compress"
    return "keep"


def build_memory_query(
    query: str,
    recent_messages: Iterable[dict[str, Any]] | None = None,
    quote: dict[str, Any] | None = None,
) -> str:
    """Query truy hồi gồm câu hiện tại, tối đa 2 tin trước và quote theo thứ tự thời gian."""
    parts: list[str] = [str(query or "").strip()]
    previous: list[str] = []
    for message in reversed([item for item in (recent_messages or []) if isinstance(item, dict)]):
        if message.get("is_self") or message.get("isSelf"):
            continue
        text = " ".join(str(message.get("text") or "").split())
        if not text or text == parts[0]:
            continue
        previous.append(text)
        if len(previous) >= 2:
            break
    parts.extend(reversed(previous))
    if isinstance(quote, dict):
        quote_text = " ".join(str(quote.get("text") or quote.get("msg") or quote.get("title") or "").split())
        if quote_text:
            parts.append(quote_text)
    return " ".join(part for part in parts if part).strip()


def episodic_memory_text(memory: dict[str, Any]) -> str:
    """Văn bản đại diện để vector hoá một ký ức sự kiện."""
    summary = " ".join(str(memory.get("summary") or "").split())
    keywords = " ".join(str(memory.get("keywords") or "").split())
    return f"{summary} {keywords}".strip()


def memory_event_at_ms(memory: dict[str, Any], *, fallback_ms: int | None = None) -> int:
    """Mốc thời gian sự kiện, quy đổi created_at (DATETIME) khi thiếu event_at_ms."""
    try:
        event_at = int(memory.get("event_at_ms") or 0)
    except (TypeError, ValueError):
        event_at = 0
    if event_at > 0:
        return event_at
    raw_created = str(memory.get("created_at") or "").strip()
    if raw_created:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                import datetime as _dt

                parsed = _dt.datetime.strptime(raw_created[:19], fmt)
                return int(parsed.timestamp() * 1000)
            except (TypeError, ValueError):
                continue
    return int(fallback_ms if fallback_ms is not None else time.time_ns() // 1_000_000)