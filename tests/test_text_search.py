from __future__ import annotations

from notistalker.text_search import fold_search_text, match_ranges, snippet


def test_fold_search_text_handles_vietnamese_tone_marks_and_special_letters():
    assert fold_search_text("Thời tiết") == "thoi tiet"
    assert fold_search_text("Dự án") == "du an"
    assert fold_search_text("đường") == "duong"
    assert fold_search_text("  KHÔNG  ") == "  khong  "


def test_match_ranges_map_accent_folded_query_back_to_original_text():
    text = "Deadline dự án lúc 18:00"
    assert match_ranges(text, "du an") == [(9, 14)]
    assert match_ranges(text, "thoi") == []
    assert match_ranges("Thời tiết đẹp", "thoi tiet") == [(0, 9)]
    assert match_ranges("Đường đi", "duong") == [(0, 5)]


def test_match_ranges_are_literal_and_support_repeated_matches():
    text = "100% / 100% / a_b"
    assert match_ranges(text, "100%") == [(0, 4), (7, 11)]
    assert match_ranges(text, "a_b") == [(14, 17)]
    assert match_ranges(text, "") == []
    assert match_ranges(text, "́") == []


def test_snippet_keeps_match_near_center_and_adds_ellipsis():
    text = "x" * 200 + " deadline quan trọng " + "y" * 200
    ranges = match_ranges(text, "deadline")
    result = snippet(text, ranges, max_chars=80)
    assert "deadline" in result
    assert result.startswith("…")
    assert result.endswith("…")
    assert len(result) <= 82
