from __future__ import annotations

import pytest

from notistalker.ai_search import build_fts_match, validate_query_plan


def test_valid_plan_is_clamped_and_normalized():
    plan = validate_query_plan(
        {
            "terms": ["Deadline", "deadline", "hôm nay", "x" * 100],
            "thread_id": "thread-1",
            "sender_id": "user-1",
            "date_from_ms": 100,
            "date_to_ms": 200,
            "media_kinds": ["PDF", "image"],
            "limit": 999,
        },
        allowed_thread_ids=["thread-1"],
        allowed_sender_ids=["user-1"],
    )
    assert plan.terms == ("Deadline", "hôm nay")
    assert plan.limit == 50
    assert plan.media_kinds == ("image",)


def test_rejects_sql_fields_and_foreign_ids():
    with pytest.raises(ValueError):
        validate_query_plan({"sql": "DROP TABLE messages"})
    with pytest.raises(ValueError):
        validate_query_plan({"thread_id": "other"}, allowed_thread_ids=["thread-1"])
    with pytest.raises(ValueError):
        validate_query_plan({"sender_id": "other"}, allowed_sender_ids=["user-1"])


def test_rejects_reversed_dates_and_dangerous_fts_terms():
    with pytest.raises(ValueError):
        validate_query_plan({"date_from_ms": 200, "date_to_ms": 100})
    plan = validate_query_plan({"terms": ["foo OR bar", "deadline", 'x"y']})
    assert plan.terms == ("deadline",)
    assert build_fts_match(plan.terms) == '"deadline"'
