from __future__ import annotations

import unicodedata

_VIETNAMESE_FOLD = str.maketrans({"đ": "d", "Đ": "D", "ơ": "o", "Ơ": "O", "ư": "u", "Ư": "U"})


def _fold_with_offsets(value: str) -> tuple[str, list[int]]:
    folded: list[str] = []
    offsets: list[int] = []
    for index, character in enumerate(str(value or "")):
        decomposed = unicodedata.normalize("NFD", character.casefold().translate(_VIETNAMESE_FOLD))
        for part in decomposed:
            if unicodedata.combining(part):
                continue
            folded.append(part)
            offsets.append(index)
    return "".join(folded), offsets


def fold_search_text(value: str) -> str:
    return _fold_with_offsets(value)[0]


def match_ranges(text: str, query: str) -> list[tuple[int, int]]:
    folded_text, offsets = _fold_with_offsets(text)
    folded_query = fold_search_text(query)
    if not folded_query or not folded_text:
        return []
    ranges: list[tuple[int, int]] = []
    start = 0
    while True:
        found = folded_text.find(folded_query, start)
        if found < 0:
            break
        end = found + len(folded_query)
        ranges.append((offsets[found], offsets[end - 1] + 1))
        start = end
    return ranges


def snippet(text: str, ranges: list[tuple[int, int]], max_chars: int = 160) -> str:
    value = str(text or "")
    limit = max(24, int(max_chars))
    if len(value) <= limit:
        return value
    valid = [(start, end) for start, end in ranges if 0 <= start < end <= len(value)]
    center = valid[0][0] if valid else len(value) // 2
    start = max(0, min(len(value) - limit, center - limit // 3))
    end = min(len(value), start + limit)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(value) else ""
    return f"{prefix}{value[start:end]}{suffix}"
