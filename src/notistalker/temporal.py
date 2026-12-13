from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

try:
    VN_TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")
except Exception:  # Thiếu tzdata (vd. bản đóng gói tối giản): Việt Nam cố định UTC+7.
    VN_TIMEZONE = timezone(timedelta(hours=7), "Asia/Ho_Chi_Minh")
TEMPORAL_MARKER = "### [THỜI GIAN THỰC & NHẬN THỨC THỜI GIAN]"
_WEEKDAYS = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")


def parse_temporal(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        try:
            number = float(value)
            parsed = datetime.fromtimestamp(number / 1000 if abs(number) >= 100_000_000_000 else number, tz=UTC)
        except (ValueError, OverflowError, OSError):
            return None
    elif isinstance(value, str):
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(VN_TIMEZONE)


def _reference(now: Any = None) -> datetime:
    return parse_temporal(now) or datetime.now(tz=VN_TIMEZONE)


def format_absolute_temporal(value: Any) -> str:
    parsed = parse_temporal(value)
    if parsed is None:
        return "không rõ thờii gian"
    return parsed.strftime("%d/%m/%Y %H:%M:%S (UTC+7)")


def format_relative_temporal(value: Any, now: Any = None) -> str:
    parsed = parse_temporal(value)
    if parsed is None:
        return "không rõ thờii gian"
    reference = _reference(now)
    seconds = int((reference - parsed).total_seconds())
    if seconds < -60:
        return "mốc thờii gian tương lai"
    if seconds < 60:
        return "vừa xong"
    day_difference = (reference.date() - parsed.date()).days
    if day_difference == 1:
        return "hôm qua"
    if day_difference > 1:
        if day_difference < 7:
            return f"{day_difference} ngày trước"
        if day_difference < 30:
            return f"{day_difference // 7} tuần trước"
        if day_difference < 365:
            return f"{day_difference // 30} tháng trước"
        return f"{day_difference // 365} năm trước"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} phút trước"
    return f"{minutes // 60} giờ trước"


def format_temporal_timestamp(value: Any, now: Any = None) -> str:
    if parse_temporal(value) is None:
        return "không rõ thờii gian"
    return f"{format_absolute_temporal(value)} — {format_relative_temporal(value, now)}"


def temporal_timestamp_for(data: dict[str, Any]) -> Any:
    for key in (
        "event_at_ms", "server_ts_ms", "received_at_ms", "source_event_at_ms",
        "created_at_ms", "updated_at_ms", "event_at", "created_at", "updated_at",
        "timestamp", "timestamp_ms",
    ):
        value = data.get(key)
        if value not in (None, "", 0, "0"):
            return value
    return None


def build_temporal_context(now: Any = None) -> str:
    reference = _reference(now)
    weekday = _WEEKDAYS[reference.weekday()]
    return (
        f"{TEMPORAL_MARKER}\n"
        f"- Bây giờ là {weekday}, {format_absolute_temporal(reference)}.\n"
        "- Múi giờ chuẩn: Asia/Ho_Chi_Minh (UTC+7).\n"
        "- Tin nhắn và ký ức có mốc tuyệt đối và tương đối. Dùng các mốc này để phân biệt "
        "sự việc mới, đã lâu, tương lai hoặc không rõ thờii gian; không suy diễn mốc bị thiếu."
    )


def with_temporal_context(prompt: str, now: Any = None) -> str:
    text = str(prompt or "")
    if TEMPORAL_MARKER in text:
        return text
    return f"{build_temporal_context(now)}\n\n{text}"


def format_history_timestamps(history: list[dict[str, Any]] | None, now: Any = None) -> list[dict[str, Any]]:
    formatted: list[dict[str, Any]] = []
    for message in history or []:
        if not isinstance(message, dict):
            continue
        item = dict(message)
        text = str(item.get("text") or "")
        if text and not text.startswith("[Thờii gian:"):
            item["text"] = f"[Thờii gian: {format_temporal_timestamp(temporal_timestamp_for(item), now)}] {text}"
        formatted.append(item)
    return formatted
