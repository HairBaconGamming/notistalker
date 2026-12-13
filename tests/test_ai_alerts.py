from __future__ import annotations

from datetime import datetime

from notistalker.ai_alerts import evaluate_local_importance, is_quiet_hour


def _message(**extra):
    return {"message_id": "m1", "text": "Deadline tài liệu là 18:00.", "is_self": 0, **extra}


def test_keyword_rule_is_accent_insensitive_and_deduplicated():
    candidate = evaluate_local_importance(_message())
    assert candidate is not None
    assert candidate.category == "keyword"
    assert candidate.dedupe_key == "message:m1"


def test_sender_and_mention_rules():
    sender = evaluate_local_importance(
        _message(text="Xin chào", sender_id="u1"),
        rules=[{"kind": "sender", "value": "u1", "enabled": True}],
    )
    assert sender is not None and sender.category == "sender"

    mention = evaluate_local_importance(
        _message(text="Xin chào", mentions=[{"user_id": "self"}], account_user_id="self")
    )
    assert mention is not None and mention.category == "mention"


def test_muted_self_recalled_and_empty_messages_do_not_alert():
    assert evaluate_local_importance(_message(), muted=True) is None
    assert evaluate_local_importance(_message(is_self=1)) is None
    assert evaluate_local_importance(_message(is_recalled=1)) is None
    assert evaluate_local_importance(_message(text="")) is None


def test_quiet_hours_handle_overnight_and_invalid_values():
    dt = datetime(2026, 11, 28, 23, 0).timestamp()
    assert is_quiet_hour(int(dt * 1000), "22:00-07:00")
    morning = datetime(2026, 11, 28, 6, 0).timestamp()
    assert is_quiet_hour(int(morning * 1000), "22:00-07:00")
    noon = datetime(2026, 11, 28, 12, 0).timestamp()
    assert not is_quiet_hour(int(noon * 1000), "22:00-07:00")
    assert not is_quiet_hour(int(noon * 1000), "invalid")
