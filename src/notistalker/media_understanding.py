from __future__ import annotations

import codecs
import csv
import html
import importlib
import inspect
import io
import json
import math
import os
import posixpath
import re
import stat
import struct
import tempfile
import threading
import time
import unicodedata
import warnings
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from datetime import date, datetime, time as datetime_time
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree


__all__ = [
    "ExtractionLimits",
    "ExtractionPage",
    "ExtractionResult",
    "MediaUnderstandingError",
    "UnsupportedMediaError",
    "RuntimeUnavailableError",
    "UnsafeMediaError",
    "CorruptMediaError",
    "MediaTooLargeError",
    "ExtractionTimeoutError",
    "SUPPORTED_MEDIA_SUFFIXES",
    "extract_text",
]


MIB = 1024 * 1024
_CHUNK_SIZE = 64 * 1024
_UNDETERMINED_LANGUAGE = "und"
_MAX_OCR_CACHE_ENTRIES = 2


class MediaUnderstandingError(Exception):
    """Base class for expected extraction failures."""

    default_code = "extraction_failed"

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code or self.default_code


class UnsupportedMediaError(MediaUnderstandingError):
    default_code = "unsupported_type"


class RuntimeUnavailableError(MediaUnderstandingError):
    default_code = "runtime_unavailable"

    def __init__(self, runtime: str, detail: str | None = None):
        self.runtime = runtime
        message = f"Optional runtime is unavailable: {runtime}"
        if detail:
            message += f" ({detail})"
        super().__init__(message)


class UnsafeMediaError(MediaUnderstandingError):
    default_code = "unsafe_input"


class CorruptMediaError(MediaUnderstandingError):
    default_code = "corrupt_input"


class MediaTooLargeError(MediaUnderstandingError):
    default_code = "input_too_large"

    def __init__(
        self,
        message: str,
        *,
        code: str = "input_too_large",
        limit: int | float | None = None,
        actual: int | float | None = None,
    ):
        super().__init__(message, code=code)
        self.limit = limit
        self.actual = actual


class ExtractionTimeoutError(MediaUnderstandingError):
    default_code = "extraction_timeout"


@dataclass(frozen=True)
class ExtractionPage:
    """Extracted text and provenance for one logical or physical page."""

    page_number: int
    text: str
    ocr_used: bool = False
    source: str = "native"


@dataclass(frozen=True)
class ExtractionResult:
    """Normalized extraction output with page breakdown and diagnostics."""

    extractor: str
    version: str
    language: str
    page_count: int
    pages: tuple[ExtractionPage, ...]
    combined_text: str
    ocr_pages_used: int = 0
    warnings: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExtractionLimits:
    """Resource ceilings for one extraction call.

    ``timeout_seconds`` is cooperative: deadlines are checked between bounded
    chunks, rows, shapes, pages, and OCR calls. A blocking third-party parser
    call cannot be forcibly interrupted.
    """

    max_bytes: int = 100 * MIB
    max_pages: int = 500
    max_image_pixels: int = 40_000_000
    max_office_entries: int = 10_000
    max_office_entry_bytes: int = 32 * MIB
    max_office_uncompressed_bytes: int = 128 * MIB
    max_office_compression_ratio: float = 200
    max_text_chars: int = 5_000_000
    max_page_chars: int = 500_000
    max_ocr_pages: int = 100
    ocr_dpi: int = 150
    max_rows: int = 100_000
    max_columns: int = 16_384
    max_cells: int = 2_000_000
    max_paragraphs: int = 100_000
    max_shapes: int = 50_000
    max_items: int = 200_000
    max_ocr_dimension: int = 2_800

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if item.name == "max_office_compression_ratio":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"{item.name} must be a positive finite number")
                if not math.isfinite(value) or value <= 0:
                    raise ValueError(f"{item.name} must be a positive finite number")
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{item.name} must be a positive integer")
        if self.max_page_chars > self.max_text_chars:
            raise ValueError("max_page_chars cannot exceed max_text_chars")
        if not 36 <= self.ocr_dpi <= 600:
            raise ValueError("ocr_dpi must be between 36 and 600")
        if not 256 <= self.max_ocr_dimension <= 16_384:
            raise ValueError("max_ocr_dimension must be between 256 and 16384")


@dataclass(frozen=True)
class _Extension:
    kind: str
    mime: str
    mime_aliases: frozenset[str] = frozenset()


_EXTENSIONS: dict[str, _Extension] = {
    ".txt": _Extension("text", "text/plain", frozenset({"text/plain"})),
    ".log": _Extension("text", "text/plain", frozenset({"text/plain", "text/x-log"})),
    ".md": _Extension("text", "text/markdown", frozenset({"text/markdown", "text/x-markdown", "text/plain"})),
    ".markdown": _Extension(
        "text",
        "text/markdown",
        frozenset({"text/markdown", "text/x-markdown", "text/plain"}),
    ),
    ".json": _Extension(
        "json",
        "application/json",
        frozenset({"application/json", "text/json", "text/plain"}),
    ),
    ".html": _Extension(
        "html",
        "text/html",
        frozenset({"text/html", "application/xhtml+xml", "text/plain"}),
    ),
    ".htm": _Extension(
        "html",
        "text/html",
        frozenset({"text/html", "application/xhtml+xml", "text/plain"}),
    ),
    ".csv": _Extension(
        "csv",
        "text/csv",
        frozenset({"text/csv", "application/csv", "application/vnd.ms-excel", "text/plain"}),
    ),
    ".tsv": _Extension(
        "tsv",
        "text/tab-separated-values",
        frozenset({"text/tab-separated-values", "text/tsv", "text/csv", "text/plain"}),
    ),
    ".pdf": _Extension("pdf", "application/pdf", frozenset({"application/pdf", "application/x-pdf"})),
    ".docx": _Extension(
        "docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    ".xlsx": _Extension(
        "xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    ".pptx": _Extension(
        "pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ),
}

_IMAGE_EXTENSIONS: dict[str, tuple[str, frozenset[str]]] = {
    ".png": ("image/png", frozenset({"PNG"})),
    ".jpg": ("image/jpeg", frozenset({"JPEG", "MPO"})),
    ".jpeg": ("image/jpeg", frozenset({"JPEG", "MPO"})),
    ".gif": ("image/gif", frozenset({"GIF"})),
    ".bmp": ("image/bmp", frozenset({"BMP"})),
    ".tif": ("image/tiff", frozenset({"TIFF"})),
    ".tiff": ("image/tiff", frozenset({"TIFF"})),
    ".webp": ("image/webp", frozenset({"WEBP"})),
    ".avif": ("image/avif", frozenset({"AVIF"})),
    ".heic": ("image/heic", frozenset({"HEIF"})),
    ".heif": ("image/heif", frozenset({"HEIF"})),
}
for _suffix, (_mime, _formats) in _IMAGE_EXTENSIONS.items():
    _aliases = {_mime}
    if _mime == "image/jpeg":
        _aliases.update({"image/jpg", "image/pjpeg"})
    elif _mime == "image/tiff":
        _aliases.add("image/x-tiff")
    elif _mime == "image/heic":
        _aliases.add("image/heif")
    _EXTENSIONS[_suffix] = _Extension("image", _mime, frozenset(_aliases))

SUPPORTED_MEDIA_SUFFIXES = frozenset(_EXTENSIONS)

_OFFICE_MAIN_PARTS = {
    "docx": "word/document.xml",
    "xlsx": "xl/workbook.xml",
    "pptx": "ppt/presentation.xml",
}
_OFFICE_CONTENT_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
}
_OFFICE_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp"})
_FORBIDDEN_OFFICE_PARTS = frozenset(
    {"embeddings", "activex", "externallinks", "macrosheets", "oleobjects", "objects", "querytables"}
)
_FORBIDDEN_RELATIONSHIP_TYPES = (
    "/oleobject",
    "/package",
    "/externallink",
    "/attachedtemplate",
    "/activex",
    "/vbaproject",
    "/altchunk",
)
_MACRO_CONTENT_MARKERS = ("macroenabled", "vbaproject", "activex", "oleobject")
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)
_DISALLOWED_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")
_CID_ARTIFACT_RE = re.compile(r"\(cid:\d+\)")
_MULTI_BLANK_LINES_RE = re.compile(r"\n{3,}")
_TRAILING_LINE_SPACE_RE = re.compile(r"[ \t]+\n")

# Vietnamese-specific characters and common function words for deterministic offline language detection
_VIETNAMESE_SPECIFIC_CHARS = frozenset("ăâđêôơưĂÂĐÊÔƠƯạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ")
_VIETNAMESE_STOPWORDS = frozenset(
    {
        "của",
        "và",
        "là",
        "có",
        "trong",
        "cho",
        "không",
        "được",
        "với",
        "các",
        "một",
        "những",
        "người",
        "này",
        "đã",
        "để",
        "khi",
        "từ",
        "như",
        "về",
        "trên",
        "sau",
        "cũng",
        "theo",
        "tại",
    }
)
_ENGLISH_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "with",
        "this",
        "from",
        "are",
        "was",
        "were",
        "have",
        "has",
        "not",
        "you",
        "your",
        "will",
        "can",
        "all",
        "their",
        "which",
        "about",
        "into",
        "other",
        "there",
        "been",
    }
)
_FRENCH_STOPWORDS = frozenset(
    {"les", "des", "est", "dans", "pour", "pas", "que", "une", "sur", "avec", "plus", "par", "sont", "cette"}
)
_SPANISH_STOPWORDS = frozenset(
    {"los", "las", "del", "por", "para", "con", "una", "como", "más", "pero", "sus", "sobre", "entre", "está"}
)
_GERMAN_STOPWORDS = frozenset(
    {"der", "die", "das", "und", "den", "von", "zu", "mit", "sich", "auf", "für", "ist", "nicht", "auch"}
)


class _Deadline:
    def __init__(self, timeout_seconds: float):
        self.expires_at = time.monotonic() + timeout_seconds

    def check(self) -> None:
        if time.monotonic() >= self.expires_at:
            raise ExtractionTimeoutError("Media extraction exceeded its time budget")


class _TextBuffer:
    def __init__(self, max_chars: int):
        self.max_chars = max_chars
        self.parts: list[str] = []
        self.size = 0

    def add(self, value: Any) -> None:
        text = _clean_text(value)
        if not text:
            return
        separator_size = 1 if self.parts else 0
        if self.size + separator_size + len(text) > self.max_chars:
            raise MediaTooLargeError(
                "Extracted page text exceeds max_page_chars",
                code="page_text_too_large",
                limit=self.max_chars,
                actual=self.size + separator_size + len(text),
            )
        self.parts.append(text)
        self.size += separator_size + len(text)

    @property
    def text(self) -> str:
        return "\n".join(self.parts)


class _PageCollector:
    def __init__(self, limits: ExtractionLimits):
        self.limits = limits
        self.pages: list[ExtractionPage] = []
        self.text_size = 0
        self.warnings: list[str] = []

    def warn(self, message: str) -> None:
        if message and message not in self.warnings and len(self.warnings) < 32:
            self.warnings.append(message)

    def add(
        self,
        page_number: int,
        value: str | _TextBuffer,
        *,
        ocr_used: bool = False,
        source: str = "native",
    ) -> None:
        if len(self.pages) >= self.limits.max_pages:
            raise MediaTooLargeError(
                "Extracted page count exceeds max_pages",
                code="page_limit",
                limit=self.limits.max_pages,
                actual=len(self.pages) + 1,
            )
        text = value.text if isinstance(value, _TextBuffer) else _clean_text(value)
        if len(text) > self.limits.max_page_chars:
            raise MediaTooLargeError(
                "Extracted page text exceeds max_page_chars",
                code="page_text_too_large",
                limit=self.limits.max_page_chars,
                actual=len(text),
            )
        separator_size = 2 if self.pages else 0
        total = self.text_size + separator_size + len(text)
        if total > self.limits.max_text_chars:
            raise MediaTooLargeError(
                "Combined extracted text exceeds max_text_chars",
                code="text_too_large",
                limit=self.limits.max_text_chars,
                actual=total,
            )
        self.pages.append(
            ExtractionPage(
                page_number=page_number,
                text=text,
                ocr_used=ocr_used,
                source=source,
            )
        )
        self.text_size = total

    def finish(
        self,
        extractor: str,
        version: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> ExtractionResult:
        combined = "\n\n".join(page.text for page in self.pages)
        ocr_pages_used = sum(1 for page in self.pages if page.ocr_used)
        return ExtractionResult(
            extractor=extractor,
            version=version,
            language=_detect_language(combined),
            page_count=len(self.pages),
            pages=tuple(self.pages),
            combined_text=combined,
            ocr_pages_used=ocr_pages_used,
            warnings=tuple(self.warnings),
            metadata=dict(metadata) if metadata else {},
        )


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = _DISALLOWED_CONTROLS.sub("", text)
    text = _TRAILING_LINE_SPACE_RE.sub("\n", text)
    text = _MULTI_BLANK_LINES_RE.sub("\n\n", text)
    return text.strip()


def _normalize_pdf_text(value: Any) -> str:
    """Clean PDF extraction artifacts while preserving valid Unicode text."""
    text = _clean_text(value)
    if not text:
        return ""
    # Replace common Latin typographic ligatures that split words in search
    text = (
        text.replace("\ufb00", "ff")
        .replace("\ufb01", "fi")
        .replace("\ufb02", "fl")
        .replace("\ufb03", "ffi")
        .replace("\ufb04", "ffl")
    )
    return _clean_text(text)


def _detect_language(text: str) -> str:
    """Deterministic, zero-dependency offline language identification."""
    if not text:
        return _UNDETERMINED_LANGUAGE

    sample = text[:16_384]
    letter_count = 0
    latin_count = 0
    vi_char_count = 0
    cjk_count = 0
    hiragana_katakana_count = 0
    hangul_count = 0
    cyrillic_count = 0
    arabic_count = 0
    thai_count = 0

    for ch in sample:
        if not ch.isalpha():
            continue
        letter_count += 1
        code = ord(ch)
        if ch in _VIETNAMESE_SPECIFIC_CHARS:
            vi_char_count += 1
            latin_count += 1
        elif (0x0041 <= code <= 0x007A) or (0x00C0 <= code <= 0x024F) or (0x1E00 <= code <= 0x1EFF):
            latin_count += 1
        elif (0x3040 <= code <= 0x30FF) or (0x31F0 <= code <= 0x31FF):
            hiragana_katakana_count += 1
        elif (0xAC00 <= code <= 0xD7AF) or (0x1100 <= code <= 0x11FF) or (0x3130 <= code <= 0x318F):
            hangul_count += 1
        elif (0x4E00 <= code <= 0x9FFF) or (0x3400 <= code <= 0x4DBF):
            cjk_count += 1
        elif 0x0400 <= code <= 0x04FF:
            cyrillic_count += 1
        elif 0x0600 <= code <= 0x06FF:
            arabic_count += 1
        elif 0x0E00 <= code <= 0x0E7F:
            thai_count += 1

    if letter_count < 8:
        return _UNDETERMINED_LANGUAGE

    if hiragana_katakana_count >= 2 and (hiragana_katakana_count + cjk_count) / letter_count >= 0.35:
        return "ja"
    if hangul_count / letter_count >= 0.4:
        return "ko"
    if cjk_count / letter_count >= 0.4:
        return "zh"
    if cyrillic_count / letter_count >= 0.5:
        return "ru"
    if arabic_count / letter_count >= 0.5:
        return "ar"
    if thai_count / letter_count >= 0.5:
        return "th"

    if latin_count / letter_count < 0.5:
        return _UNDETERMINED_LANGUAGE

    words = re.findall(r"[^\W\d_]{2,}", sample.casefold())
    if not words:
        return _UNDETERMINED_LANGUAGE

    vi_hits = sum(1 for w in words if w in _VIETNAMESE_STOPWORDS)
    if vi_char_count >= 2 or (vi_char_count >= 1 and vi_hits >= 1) or vi_hits >= 3:
        return "vi"

    scores = {
        "en": sum(1 for w in words if w in _ENGLISH_STOPWORDS),
        "fr": sum(1 for w in words if w in _FRENCH_STOPWORDS),
        "es": sum(1 for w in words if w in _SPANISH_STOPWORDS),
        "de": sum(1 for w in words if w in _GERMAN_STOPWORDS),
    }
    best_lang, best_score = max(scores.items(), key=lambda item: item[1])
    second_score = sorted(scores.values(), reverse=True)[1]
    if best_score >= 2 and best_score > second_score:
        return best_lang
    return _UNDETERMINED_LANGUAGE


def _check_count(value: int, limit: int, code: str, label: str) -> None:
    if value > limit:
        raise MediaTooLargeError(
            f"{label} exceeds its configured limit",
            code=code,
            limit=limit,
            actual=value,
        )


def _load_optional(module_name: str, runtime_name: str | None = None) -> Any:
    try:
        return importlib.import_module(module_name)
    except Exception as error:
        raise RuntimeUnavailableError(
            runtime_name or module_name,
            type(error).__name__,
        ) from error


def _module_version(module: Any) -> str:
    for attribute in ("__version__", "version", "VersionBind"):
        try:
            value = getattr(module, attribute, None)
        except Exception:
            continue
        if value is not None and str(value).strip():
            return str(value)
    return "unknown"


def _load_pillow() -> Any:
    return _load_optional("PIL", "Pillow")


def _local_ocr_model_paths(rapidocr: Any, parameters: Mapping[str, inspect.Parameter]) -> dict[str, str]:
    """Resolve OCR weights locally so RapidOCR never needs a model download."""

    model_names = ("det_model_path", "cls_model_path", "rec_model_path")
    known_names = set(parameters)
    accepts_keywords = any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )
    if not known_names.intersection(model_names) and not accepts_keywords:
        raise RuntimeUnavailableError(
            "RapidOCR ONNX Runtime",
            "cannot verify local OCR model paths; no models are downloaded",
        )
    module_file = getattr(rapidocr, "__file__", None)
    if not module_file:
        raise RuntimeUnavailableError(
            "RapidOCR ONNX Runtime",
            "cannot locate installed OCR models; no models are downloaded",
        )
    package_root = Path(module_file).resolve().parent
    discovered: dict[str, list[Path]] = {name: [] for name in model_names}
    searched = False

    def discover() -> None:
        nonlocal searched
        if searched:
            return
        searched = True
        visited = 0
        try:
            for directory, subdirectories, filenames in os.walk(package_root, followlinks=False):
                visited += 1
                _check_count(visited, 2048, "ocr_model_scan_limit", "OCR model directories")
                subdirectories[:] = [
                    name for name in subdirectories if name != "__pycache__"
                ]
                for filename in filenames:
                    if not filename.lower().endswith(".onnx"):
                        continue
                    candidate = Path(directory) / filename
                    relative = str(candidate.relative_to(package_root)).casefold()
                    for name in model_names:
                        token = name.split("_", 1)[0]
                        if token in relative:
                            discovered[name].append(candidate)
                            break
                    _check_count(
                        sum(len(items) for items in discovered.values()),
                        256,
                        "ocr_model_scan_limit",
                        "OCR model files",
                    )
        except OSError as error:
            raise RuntimeUnavailableError(
                "RapidOCR ONNX Runtime",
                "cannot inspect installed OCR models; no models are downloaded",
            ) from error

    resolved: dict[str, str] = {}
    for name in model_names:
        parameter = parameters.get(name)
        default = parameter.default if parameter is not None else None
        candidates: list[Path] = []
        if isinstance(default, (str, os.PathLike)) and str(default):
            raw = Path(default)
            candidates.append(raw)
            if not raw.is_absolute():
                candidates.append(package_root / raw)
        local = next((candidate for candidate in candidates if candidate.is_file()), None)
        if local is None:
            discover()
            matches = discovered[name]
            if matches:
                local = sorted(matches, key=lambda item: (len(item.parts), str(item)))[0]
        try:
            is_local_model = local is not None and local.is_file() and local.stat().st_size > 0
        except OSError:
            is_local_model = False
        if not is_local_model:
            raise RuntimeUnavailableError(
                "RapidOCR ONNX Runtime",
                f"local {name} is missing; no models are downloaded",
            )
        resolved[name] = str(local)
    return resolved


@dataclass(frozen=True)
class _OCRBoxItem:
    x_min: float
    y_min: float
    x_max: float
    y_max: float
    y_center: float
    height: float
    text: str


def _parse_ocr_quad(box: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return None
    xs: list[float] = []
    ys: list[float] = []
    for point in box[:4]:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            return None
        try:
            x = float(point[0])
            y = float(point[1])
        except (TypeError, ValueError):
            return None
        if not math.isfinite(x) or not math.isfinite(y):
            return None
        xs.append(x)
        ys.append(y)
    return min(xs), min(ys), max(xs), max(ys)


def _assemble_ocr_layout(records: Sequence[Any]) -> str:
    """Reconstruct natural top-to-bottom, left-to-right reading order from OCR boxes."""
    boxed_items: list[_OCRBoxItem] = []
    unboxed_texts: list[str] = []

    for record in records:
        text: Any = None
        quad: tuple[float, float, float, float] | None = None
        if isinstance(record, str):
            text = record
        elif isinstance(record, Mapping):
            text = record.get("text") or record.get("txt") or record.get("rec_text")
            quad = _parse_ocr_quad(record.get("box") or record.get("boxes"))
        elif isinstance(record, (list, tuple)):
            if len(record) >= 2 and _parse_ocr_quad(record[0]) is not None:
                quad = _parse_ocr_quad(record[0])
                text = record[1]
            elif len(record) >= 1:
                text = record[0] if isinstance(record[0], str) else (record[1] if len(record) >= 2 else None)

        cleaned = _clean_text(text)
        if not cleaned:
            continue
        if quad is None:
            unboxed_texts.append(cleaned)
            continue
        x_min, y_min, x_max, y_max = quad
        height = max(1.0, y_max - y_min)
        boxed_items.append(
            _OCRBoxItem(
                x_min=x_min,
                y_min=y_min,
                x_max=x_max,
                y_max=y_max,
                y_center=(y_min + y_max) * 0.5,
                height=height,
                text=cleaned,
            )
        )

    if not boxed_items:
        return "\n".join(unboxed_texts)

    # Sort primarily by vertical center, then horizontal start
    boxed_items.sort(key=lambda item: (item.y_center, item.x_min))

    lines: list[list[_OCRBoxItem]] = []
    line_centers: list[float] = []
    line_heights: list[float] = []

    for item in boxed_items:
        best_line_idx = -1
        best_distance = float("inf")
        for idx, (center, avg_h) in enumerate(zip(line_centers, line_heights)):
            tolerance = max(item.height, avg_h) * 0.55
            distance = abs(item.y_center - center)
            if distance <= tolerance and distance < best_distance:
                best_distance = distance
                best_line_idx = idx
        if best_line_idx >= 0:
            line = lines[best_line_idx]
            line.append(item)
            count = len(line)
            line_centers[best_line_idx] = (line_centers[best_line_idx] * (count - 1) + item.y_center) / count
            line_heights[best_line_idx] = (line_heights[best_line_idx] * (count - 1) + item.height) / count
        else:
            lines.append([item])
            line_centers.append(item.y_center)
            line_heights.append(item.height)

    # Ensure lines themselves are strictly ordered top-to-bottom
    ordered_lines = [
        line for _, line in sorted(zip(line_centers, lines), key=lambda pair: pair[0])
    ]

    assembled_lines: list[str] = []
    for line in ordered_lines:
        line.sort(key=lambda item: item.x_min)
        pieces: list[str] = [line[0].text]
        for prev, curr in zip(line, line[1:]):
            gap = curr.x_min - prev.x_max
            avg_char_width = max(4.0, (prev.x_max - prev.x_min) / max(1, len(prev.text)))
            if gap > avg_char_width * 2.2:
                pieces.append("\t")
            elif gap > avg_char_width * 0.25:
                pieces.append(" ")
            pieces.append(curr.text)
        assembled_lines.append("".join(pieces))

    if unboxed_texts:
        assembled_lines.extend(unboxed_texts)
    return "\n".join(assembled_lines)


def _prepare_image_for_ocr(image: Any, pillow: Any, limits: ExtractionLimits) -> Any:
    """Normalize EXIF orientation, alpha channels, and scale for reliable OCR."""
    image_ops = getattr(pillow, "ImageOps", None)
    working = image
    owns_working = False
    try:
        if image_ops is not None and hasattr(image_ops, "exif_transpose"):
            transposed = image_ops.exif_transpose(working)
            if transposed is not working:
                working = transposed
                owns_working = True

        # Composite transparent images over white so dark text on alpha doesn't turn black-on-black
        has_alpha = (
            working.mode in {"RGBA", "LA", "PA"}
            or (working.mode == "P" and "transparency" in getattr(working, "info", {}))
        )
        if has_alpha:
            rgba = working.convert("RGBA")
            try:
                background = pillow.Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                try:
                    composited = pillow.Image.alpha_composite(background, rgba)
                finally:
                    background.close()
            finally:
                rgba.close()
            if owns_working:
                working.close()
            working = composited
            owns_working = True

        width, height = working.size
        max_dim = max(width, height)
        min_dim = min(width, height)
        resampling = getattr(getattr(pillow.Image, "Resampling", pillow.Image), "LANCZOS", 1)

        if max_dim > limits.max_ocr_dimension:
            scale = limits.max_ocr_dimension / float(max_dim)
            new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
            resized = working.resize(new_size, resampling)
            if owns_working:
                working.close()
            working = resized
            owns_working = True
        elif min_dim > 0 and min_dim < 48 and max_dim * 2 <= limits.max_ocr_dimension:
            # Upscale tiny UI/chat crops 2x so small glyphs clear detector thresholds
            new_size = (width * 2, height * 2)
            if new_size[0] * new_size[1] <= limits.max_image_pixels:
                resized = working.resize(new_size, resampling)
                if owns_working:
                    working.close()
                working = resized
                owns_working = True

        rgb = working.convert("RGB")
        return rgb
    finally:
        if owns_working:
            working.close()


class _OCRRuntime:
    def __init__(self) -> None:
        rapidocr = _load_optional("rapidocr_onnxruntime", "RapidOCR ONNX Runtime")
        _load_optional("onnxruntime", "ONNX Runtime")
        self.numpy = _load_optional("numpy", "NumPy")
        engine_type = getattr(rapidocr, "RapidOCR", None)
        if not callable(engine_type):
            raise RuntimeUnavailableError("RapidOCR ONNX Runtime", "RapidOCR entry point is missing")
        kwargs: dict[str, Any] = {}
        try:
            parameters = dict(inspect.signature(engine_type).parameters)
        except (TypeError, ValueError) as error:
            raise RuntimeUnavailableError(
                "RapidOCR ONNX Runtime",
                "cannot verify local OCR model paths; no models are downloaded",
            ) from error
        for name in ("intra_op_num_threads", "inter_op_num_threads"):
            parameter = parameters.get(name)
            if parameter is not None or any(
                item.kind == inspect.Parameter.VAR_KEYWORD
                for item in parameters.values()
            ):
                kwargs[name] = 1
        kwargs.update(_local_ocr_model_paths(rapidocr, parameters))
        try:
            self.engine = engine_type(**kwargs)
        except Exception as error:
            raise RuntimeUnavailableError(
                "RapidOCR ONNX Runtime",
                f"local OCR initialization failed ({type(error).__name__}); no models are downloaded",
            ) from error
        self.version = _module_version(rapidocr)
        self.model_key = tuple(sorted(kwargs.items()))
        self._infer_lock = threading.Lock()

    def recognize(self, image: Any) -> str:
        try:
            rgb = image if getattr(image, "mode", None) == "RGB" else image.convert("RGB")
            try:
                array = self.numpy.asarray(rgb)
            finally:
                if rgb is not image:
                    rgb.close()
            with self._infer_lock:
                output = self.engine(array)
        except MediaUnderstandingError:
            raise
        except Exception as error:
            raise RuntimeUnavailableError(
                "RapidOCR ONNX Runtime",
                f"local OCR inference failed ({type(error).__name__})",
            ) from error

        if output is None:
            records: Any = []
        elif hasattr(output, "txts"):
            txts = list(getattr(output, "txts", None) or [])
            boxes = list(getattr(output, "boxes", None) or [])
            if boxes and len(boxes) == len(txts):
                records = [(box, txt) for box, txt in zip(boxes, txts)]
            else:
                records = [
                    text if isinstance(text, str) else {"text": text}
                    for text in txts
                ]
        elif isinstance(output, Mapping):
            records = output.get("txts") or output.get("texts") or output.get("result") or []
            if not records and (output.get("text") or output.get("txt")):
                records = [output]
            if isinstance(records, str):
                records = [records]
        elif isinstance(output, tuple):
            records = output[0] if output else []
        else:
            records = output

        if not isinstance(records, (list, tuple)):
            records = []
        return _assemble_ocr_layout(records)


_OCR_CACHE_LOCK = threading.RLock()
_OCR_RUNTIME_CACHE: dict[str, _OCRRuntime] = {}


def _get_ocr_runtime() -> _OCRRuntime:
    """Return a cached thread-safe _OCRRuntime instance to avoid reloading ONNX weights."""
    with _OCR_CACHE_LOCK:
        cached = _OCR_RUNTIME_CACHE.get("default")
        if cached is not None:
            return cached
        runtime = _OCRRuntime()
        if len(_OCR_RUNTIME_CACHE) >= _MAX_OCR_CACHE_ENTRIES:
            _OCR_RUNTIME_CACHE.clear()
        _OCR_RUNTIME_CACHE["default"] = runtime
        return runtime


def _validate_file(path: Path, limits: ExtractionLimits) -> None:
    try:
        information = path.stat()
    except OSError as error:
        raise CorruptMediaError("Unable to read the input file", code="unreadable_file") from error
    if not stat.S_ISREG(information.st_mode):
        raise UnsafeMediaError("Input must be a regular file", code="not_regular_file")
    if information.st_size > limits.max_bytes:
        raise MediaTooLargeError(
            "Input file exceeds max_bytes",
            code="file_too_large",
            limit=limits.max_bytes,
            actual=information.st_size,
        )


@contextmanager
def _open_regular_file(path: Path, limits: ExtractionLimits) -> Iterator[Any]:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
        try:
            information = os.fstat(descriptor)
            if not stat.S_ISREG(information.st_mode):
                raise UnsafeMediaError("Input must be a regular file", code="not_regular_file")
            if information.st_size > limits.max_bytes:
                raise MediaTooLargeError(
                    "Input file exceeds max_bytes",
                    code="file_too_large",
                    limit=limits.max_bytes,
                    actual=information.st_size,
                )
            handle = os.fdopen(descriptor, "rb")
        except BaseException:
            try:
                os.close(descriptor)
            except OSError:
                pass
            raise
    except MediaUnderstandingError:
        raise
    except OSError as error:
        raise CorruptMediaError("Unable to read the input file", code="unreadable_file") from error
    try:
        yield handle
    finally:
        handle.close()


def _extension_spec(path: Path) -> tuple[str, _Extension]:
    extension = _EXTENSIONS.get(path.suffix.lower())
    if extension is None:
        raise UnsupportedMediaError(
            f"Unsupported media extension: {path.suffix or '<none>'}",
            code="unsupported_type",
        )
    return path.suffix.lower(), extension


def _validate_declared_mime(declared_mime: str | None, spec: _Extension) -> None:
    if declared_mime is None:
        return
    mime = str(declared_mime).split(";", 1)[0].strip().lower()
    if not mime or mime == "application/octet-stream":
        return
    if mime not in {spec.mime, *spec.mime_aliases}:
        raise CorruptMediaError(
            "Declared MIME type does not match the file extension",
            code="mime_extension_mismatch",
        )


def _read_prefix(path: Path, limits: ExtractionLimits, deadline: _Deadline) -> bytes:
    deadline.check()
    try:
        with _open_regular_file(path, limits) as handle:
            return handle.read(4096)
    except MediaUnderstandingError:
        raise
    except OSError as error:
        raise CorruptMediaError("Unable to read the input file", code="unreadable_file") from error


def _magic_kind(prefix: bytes) -> str | None:
    if prefix.startswith(b"%PDF-"):
        return "pdf"
    if prefix.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "office"
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image"
    if prefix.startswith(b"\xff\xd8\xff"):
        return "image"
    if prefix.startswith((b"GIF87a", b"GIF89a")):
        return "image"
    if prefix.startswith(b"BM"):
        return "image"
    if prefix.startswith((b"II*\x00", b"MM\x00*")):
        return "image"
    if len(prefix) >= 12 and prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP":
        return "image"
    if len(prefix) >= 12 and prefix[4:8] == b"ftyp":
        return "image"
    return None


def _validate_magic(prefix: bytes, spec: _Extension) -> None:
    detected = _magic_kind(prefix)
    if detected is None:
        return
    expected = "office" if spec.kind in {"docx", "xlsx", "pptx"} else spec.kind
    if detected != expected:
        raise CorruptMediaError(
            "File content does not match its extension",
            code="content_type_mismatch",
        )


def _detect_text_encodings(prefix: bytes) -> list[str]:
    """Return candidate text encodings ordered by BOM and null-byte signature."""
    if prefix.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return ["utf-32"]
    if prefix.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return ["utf-16"]
    if prefix.startswith(codecs.BOM_UTF8):
        return ["utf-8-sig"]
    # Detect BOM-less UTF-16LE / UTF-16BE by checking regular null-byte cadence on ASCII bytes
    if len(prefix) >= 4:
        even_nulls = sum(1 for idx in range(0, min(len(prefix), 128), 2) if prefix[idx] == 0)
        odd_nulls = sum(1 for idx in range(1, min(len(prefix), 128), 2) if prefix[idx] == 0)
        half = max(1, min(len(prefix), 128) // 2)
        if odd_nulls >= max(2, int(half * 0.7)) and even_nulls == 0:
            return ["utf-16-le"]
        if even_nulls >= max(2, int(half * 0.7)) and odd_nulls == 0:
            return ["utf-16-be"]
    # Try strict UTF-8 first, then Vietnamese/Windows single-byte codepages
    return ["utf-8", "cp1258", "cp1252"]


def _decode_with_encoding(
    handle: Any,
    encoding: str,
    limits: ExtractionLimits,
    deadline: _Deadline,
) -> str:
    handle.seek(0)
    decoder = codecs.getincrementaldecoder(encoding)("strict")
    parts: list[str] = []
    size = 0
    bytes_read = 0
    while True:
        deadline.check()
        chunk = handle.read(_CHUNK_SIZE)
        if not chunk:
            break
        bytes_read += len(chunk)
        _check_count(bytes_read, limits.max_bytes, "file_too_large", "Input bytes")
        decoded = decoder.decode(chunk, final=False)
        if _DISALLOWED_CONTROLS.search(decoded):
            raise CorruptMediaError(
                "Text input contains binary control characters",
                code="binary_text",
            )
        size += len(decoded)
        _check_count(size, limits.max_text_chars, "text_too_large", "Decoded text characters")
        parts.append(decoded)
    decoded = decoder.decode(b"", final=True)
    if _DISALLOWED_CONTROLS.search(decoded):
        raise CorruptMediaError("Text input contains binary control characters", code="binary_text")
    size += len(decoded)
    _check_count(size, limits.max_text_chars, "text_too_large", "Decoded text characters")
    parts.append(decoded)
    return "".join(parts)


def _decode_text_file(path: Path, limits: ExtractionLimits, deadline: _Deadline) -> tuple[str, str]:
    try:
        with _open_regular_file(path, limits) as handle:
            prefix = handle.read(256)
            candidates = _detect_text_encodings(prefix)
            last_decode_error: UnicodeDecodeError | None = None
            for encoding in candidates:
                try:
                    raw_text = _decode_with_encoding(handle, encoding, limits, deadline)
                    return _clean_text(raw_text), encoding
                except UnicodeDecodeError as error:
                    last_decode_error = error
                    continue
            raise CorruptMediaError(
                "Text input must use valid UTF-8, UTF-16, UTF-32, or Windows text encoding",
                code="text_decode_failed",
            ) from last_decode_error
    except MediaUnderstandingError:
        raise
    except OSError as error:
        raise CorruptMediaError("Unable to read the text input", code="unreadable_file") from error


def _extract_txt(path: Path, limits: ExtractionLimits, deadline: _Deadline) -> ExtractionResult:
    text, encoding = _decode_text_file(path, limits, deadline)
    collector = _PageCollector(limits)
    collector.add(1, text)
    return collector.finish("txt", "stdlib-2", metadata={"encoding": encoding})


def _validate_json_depth(raw_text: str, max_depth: int = 128) -> None:
    """Bound JSON nesting depth before json.loads to prevent RecursionError."""
    depth = 0
    in_string = False
    escaped = False
    for ch in raw_text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise CorruptMediaError("JSON nesting exceeds safe limit", code="invalid_json")
        elif ch in "}]":
            depth = max(0, depth - 1)


def _extract_json(path: Path, limits: ExtractionLimits, deadline: _Deadline) -> ExtractionResult:
    text, encoding = _decode_text_file(path, limits, deadline)
    deadline.check()
    if not text:
        raise CorruptMediaError("JSON input is empty", code="invalid_json")
    _validate_json_depth(text)
    try:
        parsed = json.loads(text)
    except Exception as error:
        raise CorruptMediaError("Invalid JSON input", code="invalid_json") from error
    formatted = json.dumps(parsed, ensure_ascii=False, indent=2)
    collector = _PageCollector(limits)
    collector.add(1, formatted)
    return collector.finish("json", "stdlib-2", metadata={"encoding": encoding})


class _SafeHTMLTextExtractor(HTMLParser):
    """Zero-network, non-executing HTML-to-text converter with block awareness."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "math"})
    _BLOCK_TAGS = frozenset(
        {
            "address",
            "article",
            "aside",
            "blockquote",
            "div",
            "dl",
            "dt",
            "dd",
            "fieldset",
            "figcaption",
            "figure",
            "footer",
            "form",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "header",
            "hr",
            "li",
            "main",
            "nav",
            "ol",
            "p",
            "pre",
            "section",
            "table",
            "tr",
            "ul",
        }
    )
    _CELL_TAGS = frozenset({"td", "th"})

    def __init__(self, limits: ExtractionLimits, deadline: _Deadline):
        super().__init__(convert_charrefs=False)
        self.limits = limits
        self.deadline = deadline
        self.parts: list[str] = []
        self.size = 0
        self._skip_depth = 0
        self._in_title = False
        self.title = ""
        self._row_cell_index = 0

    def _append(self, token: str) -> None:
        if not token:
            return
        self.size += len(token)
        _check_count(self.size, self.limits.max_page_chars, "page_text_too_large", "HTML extracted text")
        self.parts.append(token)

    def handle_decl(self, decl: str) -> None:
        if "ENTITY" in decl.upper():
            raise UnsafeMediaError("HTML entity declarations are not allowed", code="unsafe_html")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.deadline.check()
        lowered = tag.lower()
        if lowered in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if lowered == "title":
            self._in_title = True
        elif lowered == "br":
            self._append("\n")
        elif lowered == "tr":
            self._row_cell_index = 0
            self._append("\n")
        elif lowered in self._CELL_TAGS:
            if self._row_cell_index > 0:
                self._append("\t")
            self._row_cell_index += 1
        elif lowered in self._BLOCK_TAGS:
            self._append("\n")

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if lowered == "title":
            self._in_title = False
            self._append("\n")
        elif lowered in self._BLOCK_TAGS:
            self._append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = _DISALLOWED_CONTROLS.sub("", data)
        if self._in_title and not self.title:
            self.title = cleaned.strip()[:256]
        self._append(cleaned)

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth > 0:
            return
        resolved = html.unescape(f"&{name};")
        self._append(_DISALLOWED_CONTROLS.sub("", resolved))

    def handle_charref(self, name: str) -> None:
        if self._skip_depth > 0:
            return
        resolved = html.unescape(f"&#{name};")
        self._append(_DISALLOWED_CONTROLS.sub("", resolved))


def _extract_html(path: Path, limits: ExtractionLimits, deadline: _Deadline) -> ExtractionResult:
    raw_text, encoding = _decode_text_file(path, limits, deadline)
    parser = _SafeHTMLTextExtractor(limits, deadline)
    try:
        parser.feed(raw_text)
        parser.close()
    except MediaUnderstandingError:
        raise
    except Exception as error:
        raise CorruptMediaError("Invalid HTML input", code="invalid_html") from error
    extracted = _clean_text("".join(parser.parts))
    collector = _PageCollector(limits)
    collector.add(1, extracted)
    metadata: dict[str, Any] = {"encoding": encoding}
    if parser.title:
        metadata["title"] = parser.title
    return collector.finish("html", "stdlib-2", metadata=metadata)


def _sniff_csv_delimiter(sample: str) -> str:
    """Detect common CSV delimiters (comma, semicolon, tab, pipe) safely."""
    if not sample.strip():
        return ","
    try:
        dialect = csv.Sniffer().sniff(sample[:8192], delimiters=",;\t|")
        delimiter = getattr(dialect, "delimiter", ",")
        if isinstance(delimiter, str) and len(delimiter) == 1:
            return delimiter
    except csv.Error:
        pass
    first_line = next((line for line in sample.splitlines() if line.strip()), "")
    if first_line.count(";") > first_line.count(",") and first_line.count(";") >= 1:
        return ";"
    if first_line.count("\t") > first_line.count(",") and first_line.count("\t") >= 1:
        return "\t"
    return ","


def _extract_csv(
    path: Path,
    limits: ExtractionLimits,
    deadline: _Deadline,
    *,
    forced_delimiter: str | None = None,
) -> ExtractionResult:
    text, encoding = _decode_text_file(path, limits, deadline)
    delimiter = forced_delimiter or _sniff_csv_delimiter(text)
    buffer = _TextBuffer(limits.max_page_chars)
    rows = 0
    cells = 0
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        for row in reader:
            deadline.check()
            rows += 1
            _check_count(rows, limits.max_rows, "row_limit", "CSV rows")
            _check_count(len(row), limits.max_columns, "column_limit", "CSV columns")
            cells += len(row)
            _check_count(cells, limits.max_cells, "cell_limit", "CSV cells")
            line = "\t".join(str(value) if value is not None else "" for value in row).rstrip("\t")
            if line:
                buffer.add(line)
    except MediaUnderstandingError:
        raise
    except csv.Error as error:
        if "field larger" in str(error).lower():
            raise MediaTooLargeError("CSV field exceeds the parser limit", code="csv_field_too_large") from error
        raise CorruptMediaError("Invalid CSV input", code="invalid_csv") from error
    collector = _PageCollector(limits)
    collector.add(1, buffer)
    extractor_name = "tsv" if forced_delimiter == "\t" else "csv"
    return collector.finish(
        extractor_name,
        "stdlib-2",
        metadata={"encoding": encoding, "delimiter": delimiter, "rows": rows},
    )


def _part_key(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _validate_office_entry_name(info: zipfile.ZipInfo) -> str:
    name = info.filename
    original = getattr(info, "orig_filename", name)
    if not name or "\x00" in original:
        raise UnsafeMediaError("Office archive contains an invalid entry name", code="unsafe_office_path")
    if name != name.strip() or "\\" in name or ":" in name or name.startswith("/"):
        raise UnsafeMediaError("Office archive contains an unsafe entry path", code="unsafe_office_path")
    if any(ord(character) < 32 or ord(character) == 127 for character in name):
        raise UnsafeMediaError("Office archive contains control characters in a path", code="unsafe_office_path")
    stripped = name.rstrip("/")
    segments = stripped.split("/")
    if not stripped or any(segment in {"", ".", ".."} for segment in segments):
        raise UnsafeMediaError("Office archive contains path traversal", code="unsafe_office_path")
    for segment in segments:
        base = segment.split(".", 1)[0].upper()
        if base in _WINDOWS_RESERVED_NAMES or segment.endswith((".", " ")):
            raise UnsafeMediaError("Office archive contains a reserved path", code="unsafe_office_path")
    mode = info.external_attr >> 16
    file_type = stat.S_IFMT(mode)
    if file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
        raise UnsafeMediaError("Office archive contains a link or special file", code="unsafe_office_file")
    return name


def _validate_office_entry(info: zipfile.ZipInfo, limits: ExtractionLimits) -> str:
    name = _validate_office_entry_name(info)
    lowered = name.casefold()
    parts = {part.casefold() for part in PurePosixPath(name).parts}
    if (
        "vba" in lowered
        or parts & _FORBIDDEN_OFFICE_PARTS
        or lowered == "xl/connections.xml"
    ):
        raise UnsafeMediaError(
            "Office archive contains macros, embedded objects, or external data content",
            code="unsupported_office_content",
        )
    if info.flag_bits & 0x1 or info.flag_bits & 0x40:
        raise UnsafeMediaError("Encrypted Office archive entries are not supported", code="encrypted_archive")
    if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
        raise UnsafeMediaError("Unsupported Office archive compression", code="unsupported_zip_compression")
    if info.file_size < 0 or info.compress_size < 0:
        raise CorruptMediaError("Office archive has invalid entry sizes", code="invalid_zip_metadata")
    _check_count(info.file_size, limits.max_office_entry_bytes, "office_entry_too_large", "Office entry bytes")
    if info.file_size > 0:
        if info.compress_size == 0:
            raise CorruptMediaError("Office archive has invalid compressed size", code="invalid_zip_metadata")
        ratio = info.file_size / info.compress_size
        if ratio > limits.max_office_compression_ratio:
            raise MediaTooLargeError(
                "Office archive exceeds max_office_compression_ratio",
                code="office_compression_ratio",
                limit=limits.max_office_compression_ratio,
                actual=ratio,
            )
    is_printer_settings = (
        lowered.startswith(("ppt/printersettings/", "word/printersettings/"))
        and lowered.endswith(".bin")
    )
    if (
        not info.is_dir()
        and not name.lower().endswith(".rels")
        and PurePosixPath(name).suffix.lower() not in {".xml", *_OFFICE_IMAGE_SUFFIXES}
        and not is_printer_settings
    ):
        raise UnsafeMediaError(
            "Office archive contains an unsupported binary or embedded file",
            code="unsupported_office_content",
        )
    return name


def _read_zip_entry(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    limits: ExtractionLimits,
    deadline: _Deadline,
    total_actual: list[int] | None = None,
) -> bytes:
    output = bytearray()
    try:
        with archive.open(info, "r") as source:
            while True:
                deadline.check()
                remaining_entry = limits.max_office_entry_bytes - len(output)
                remaining_total = (
                    limits.max_office_uncompressed_bytes - total_actual[0]
                    if total_actual is not None
                    else limits.max_office_uncompressed_bytes
                )
                chunk = source.read(max(0, min(_CHUNK_SIZE, remaining_entry + 1, remaining_total + 1)))
                if not chunk:
                    break
                if len(output) + len(chunk) > limits.max_office_entry_bytes:
                    raise MediaTooLargeError(
                        "Actual Office entry size exceeds max_office_entry_bytes",
                        code="office_entry_too_large",
                        limit=limits.max_office_entry_bytes,
                        actual=len(output) + len(chunk),
                    )
                if total_actual is not None and total_actual[0] + len(chunk) > limits.max_office_uncompressed_bytes:
                    raise MediaTooLargeError(
                        "Actual uncompressed Office size exceeds max_office_uncompressed_bytes",
                        code="office_uncompressed_too_large",
                        limit=limits.max_office_uncompressed_bytes,
                        actual=total_actual[0] + len(chunk),
                    )
                output.extend(chunk)
                if total_actual is not None:
                    total_actual[0] += len(chunk)
    except MediaUnderstandingError:
        raise
    except Exception as error:
        raise CorruptMediaError(
            f"Unable to safely read Office archive entry ({type(error).__name__})",
            code="invalid_zip_entry",
        ) from error
    if len(output) != info.file_size:
        raise CorruptMediaError("Office entry size does not match its metadata", code="zip_size_mismatch")
    return bytes(output)


def _validate_office_image(name: str, data: bytes, limits: ExtractionLimits) -> None:
    suffix = PurePosixPath(name).suffix.lower()
    expected_formats = _IMAGE_EXTENSIONS[suffix][1]
    pillow = _load_pillow()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", pillow.Image.DecompressionBombWarning)
            with pillow.Image.open(io.BytesIO(data)) as image:
                if image.format not in expected_formats:
                    raise CorruptMediaError(
                        "Office image format does not match its entry extension",
                        code="mime_mismatch",
                    )
                _check_render_pixels(image.width, image.height, limits)
                image.verify()
    except MediaUnderstandingError:
        raise
    except (pillow.Image.DecompressionBombError, pillow.Image.DecompressionBombWarning) as error:
        raise MediaTooLargeError("Office image exceeds max_image_pixels", code="image_pixel_limit") from error
    except Exception as error:
        raise CorruptMediaError(
            f"Invalid Office image ({type(error).__name__})",
            code="invalid_image",
        ) from error


def _scan_xml_safety(data: bytes) -> None:
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        text = data.decode("utf-32", errors="replace")
    elif data.startswith((b"\x00\x00\x00<", b"<\x00\x00\x00")):
        encoding = "utf-32-be" if data.startswith(b"\x00\x00\x00<") else "utf-32-le"
        text = data.decode(encoding, errors="replace")
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", errors="replace")
    elif b"\x00" in data[:256]:
        encoding = "utf-16-be" if data[:1] == b"\x00" else "utf-16-le"
        text = data.decode(encoding, errors="replace")
    else:
        text = data.decode("utf-8-sig", errors="replace")
    upper = text.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise UnsafeMediaError("Office XML document types and entities are not allowed", code="unsafe_xml")


def _parse_office_xml(data: bytes, label: str) -> ElementTree.Element:
    _scan_xml_safety(data)
    try:
        return ElementTree.fromstring(data)
    except (ElementTree.ParseError, ValueError, LookupError) as error:
        raise CorruptMediaError(f"Invalid Office XML: {label}", code="invalid_office_xml") from error


def _spreadsheet_row_number(value: str) -> int:
    if re.fullmatch(r"[1-9][0-9]*", value) is None:
        raise CorruptMediaError("Spreadsheet row reference is invalid", code="invalid_xlsx")
    try:
        return int(value)
    except ValueError as error:
        raise CorruptMediaError("Spreadsheet row reference is invalid", code="invalid_xlsx") from error


def _spreadsheet_reference(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"\$?([A-Za-z]{1,3})\$?([1-9][0-9]*)", value)
    if match is None:
        raise CorruptMediaError("Spreadsheet cell reference is invalid", code="invalid_xlsx")
    column = 0
    for character in match.group(1).upper():
        column = column * 26 + ord(character) - ord("A") + 1
    return _spreadsheet_row_number(match.group(2)), column


def _validate_xlsx_worksheet(
    data: bytes,
    limits: ExtractionLimits,
    deadline: _Deadline,
) -> None:
    """Bound sparse worksheet references before openpyxl allocates rows."""

    _scan_xml_safety(data)
    rows = 0
    cells = 0
    try:
        context = ElementTree.iterparse(io.BytesIO(data), events=("start", "end"))
        stack: list[ElementTree.Element] = []
        for event, element in context:
            deadline.check()
            if event == "start":
                stack.append(element)
                _check_count(len(stack), 256, "xml_depth_limit", "XLSX XML depth")
                tag = element.tag.rsplit("}", 1)[-1]
                if tag == "row":
                    rows += 1
                    _check_count(rows, limits.max_rows, "row_limit", "XLSX rows")
                    reference = element.get("r")
                    if reference:
                        row_number = _spreadsheet_row_number(reference)
                        _check_count(row_number, limits.max_rows, "row_limit", "XLSX rows")
                elif tag == "c":
                    cells += 1
                    _check_count(cells, limits.max_cells, "cell_limit", "XLSX cells")
                    reference = element.get("r")
                    if reference:
                        row_number, column = _spreadsheet_reference(reference)
                        _check_count(row_number, limits.max_rows, "row_limit", "XLSX rows")
                        _check_count(column, limits.max_columns, "column_limit", "XLSX columns")
                continue
            stack.pop()
            element.clear()
            if stack and len(stack[-1]) and stack[-1][-1] is element:
                del stack[-1][-1]
    except MediaUnderstandingError:
        raise
    except (ElementTree.ParseError, ValueError, LookupError) as error:
        raise CorruptMediaError("Invalid XLSX worksheet XML", code="invalid_xlsx") from error


def _validate_office_content_types(
    data: bytes,
    kind: str,
    names: Mapping[str, zipfile.ZipInfo],
) -> None:
    root = _parse_office_xml(data, "[Content_Types].xml")
    main_part = _OFFICE_MAIN_PARTS[kind]
    expected_type = _OFFICE_CONTENT_TYPES[kind]
    found_main = False
    for element in root.iter():
        content_type = str(element.get("ContentType") or "")
        if any(marker in content_type.casefold() for marker in _MACRO_CONTENT_MARKERS):
            raise UnsafeMediaError("Macro-enabled Office content is not supported", code="unsupported_office_content")
        if element.tag.rsplit("}", 1)[-1] != "Override":
            continue
        part_name = unquote(str(element.get("PartName") or "")).lstrip("/")
        if _part_key(part_name) == _part_key(main_part):
            found_main = True
            if content_type != expected_type:
                raise CorruptMediaError(
                    "Office main-part MIME type does not match the file extension",
                    code="mime_mismatch",
                )
    if not found_main or _part_key(main_part) not in names:
        raise CorruptMediaError(
            "Office archive does not contain the expected main document part",
            code="mime_mismatch",
        )


def _relationship_base(relationship_path: str) -> str:
    if relationship_path == "_rels/.rels":
        return ""
    parent = posixpath.dirname(relationship_path)
    if posixpath.basename(parent) != "_rels":
        raise UnsafeMediaError("Office relationship part has an invalid path", code="unsafe_office_path")
    return posixpath.dirname(parent)


def _validate_office_relationships(
    data: bytes,
    relationship_path: str,
    file_names: Mapping[str, zipfile.ZipInfo],
    limits: ExtractionLimits,
) -> None:
    root = _parse_office_xml(data, relationship_path)
    base = _relationship_base(relationship_path)
    count = 0
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "Relationship":
            continue
        count += 1
        _check_count(count, limits.max_items, "relationship_limit", "Office relationships")
        relationship_type = str(element.get("Type") or "").casefold()
        if not relationship_type:
            raise CorruptMediaError("Office relationship has no type", code="invalid_office_relationship")
        if str(element.get("TargetMode") or "").casefold() == "external":
            raise UnsafeMediaError("External Office relationships are not allowed", code="external_relationship")
        if any(relationship_type.endswith(marker) for marker in _FORBIDDEN_RELATIONSHIP_TYPES):
            raise UnsafeMediaError(
                "Office archive contains an embedded-object relationship",
                code="unsupported_office_content",
            )
        target = str(element.get("Target") or "")
        if not target:
            raise CorruptMediaError("Office relationship has no target", code="invalid_office_relationship")
        try:
            decoded = unquote(target)
            parsed = urlsplit(decoded)
        except (UnicodeError, ValueError) as error:
            raise UnsafeMediaError("Office relationship has an invalid target", code="unsafe_office_path") from error
        if parsed.scheme or parsed.netloc or parsed.query or "\\" in decoded or "\ufffd" in decoded:
            raise UnsafeMediaError("Office relationship points outside the package", code="external_relationship")
        if not parsed.path and parsed.fragment:
            continue
        if not parsed.path:
            raise CorruptMediaError("Office relationship has an empty target", code="invalid_office_relationship")
        if parsed.path.startswith("/"):
            resolved = posixpath.normpath(parsed.path.lstrip("/"))
        else:
            resolved = posixpath.normpath(posixpath.join(base, parsed.path))
        _validate_office_entry_name(zipfile.ZipInfo(resolved))
        if _part_key(resolved) not in file_names:
            raise CorruptMediaError(
                "Office relationship target is missing from the archive",
                code="missing_relationship_target",
            )


def _preflight_zip_entry_count(handle: Any, limits: ExtractionLimits, deadline: _Deadline) -> None:
    """Read the bounded ZIP end record before zipfile builds its entry list."""

    try:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        if size < 22:
            raise CorruptMediaError("Invalid Office ZIP container", code="invalid_zip")
        handle.seek(max(0, size - 65_557))
        tail = handle.read(65_557)
        deadline.check()
        position = tail.rfind(b"PK\x05\x06")
        if position < 0 or len(tail) - position < 22:
            raise CorruptMediaError("Invalid Office ZIP container", code="invalid_zip")
        record = struct.unpack_from("<4s4H2LH", tail, position)
        comment_length = record[-1]
        if position + 22 + comment_length != len(tail):
            raise CorruptMediaError("Invalid Office ZIP end record", code="invalid_zip")
        if record[1] or record[2] or record[3] != record[4]:
            raise UnsafeMediaError("Multi-disk Office archives are not supported", code="unsupported_zip")
        count = record[4]
        if count == 0xFFFF:
            locator_position = position - 20
            if locator_position < 0 or tail[locator_position:locator_position + 4] != b"PK\x06\x07":
                raise CorruptMediaError("Invalid ZIP64 locator", code="invalid_zip")
            locator = struct.unpack_from("<4sLQL", tail, locator_position)
            if locator[1] != 0 or locator[3] != 1:
                raise UnsafeMediaError("Multi-disk Office archives are not supported", code="unsupported_zip")
            handle.seek(locator[2])
            zip64 = handle.read(56)
            deadline.check()
            if len(zip64) != 56 or zip64[:4] != b"PK\x06\x06":
                raise CorruptMediaError("Invalid ZIP64 end record", code="invalid_zip")
            values = struct.unpack("<4sQ2H2L4Q", zip64)
            if values[4] or values[5] or values[6] != values[7]:
                raise UnsafeMediaError("Multi-disk Office archives are not supported", code="unsupported_zip")
            count = values[7]
        _check_count(count, limits.max_office_entries, "office_entry_limit", "Office entries")
        handle.seek(0)
    except MediaUnderstandingError:
        raise
    except (OSError, OverflowError, struct.error) as error:
        raise CorruptMediaError("Invalid Office ZIP container", code="invalid_zip") from error


@contextmanager
def _sanitized_office_archive(
    path: Path,
    kind: str,
    limits: ExtractionLimits,
    deadline: _Deadline,
) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="notistalker-extract-") as temporary:
        safe_path = Path(temporary) / f"sanitized.{kind}"
        try:
            with _open_regular_file(path, limits) as source_file:
                _preflight_zip_entry_count(source_file, limits, deadline)
                with zipfile.ZipFile(source_file, "r") as archive:
                    entries = archive.infolist()
                    _check_count(len(entries), limits.max_office_entries, "office_entry_limit", "Office entries")
                    names: dict[str, zipfile.ZipInfo] = {}
                    file_names: dict[str, zipfile.ZipInfo] = {}
                    declared_total = 0
                    for info in entries:
                        deadline.check()
                        name = _validate_office_entry(info, limits)
                        key = _part_key(name)
                        if key in names:
                            raise UnsafeMediaError("Office archive contains duplicate entries", code="ambiguous_zip_entry")
                        names[key] = info
                        if not info.is_dir():
                            file_names[key] = info
                            declared_total += info.file_size
                            _check_count(
                                declared_total,
                                limits.max_office_uncompressed_bytes,
                                "office_uncompressed_too_large",
                                "Office uncompressed bytes",
                            )
                    content_info = names.get("[content_types].xml")
                    if content_info is None:
                        raise CorruptMediaError("Office archive has no content-types part", code="invalid_office_package")
                    content_data = _read_zip_entry(archive, content_info, limits, deadline)
                    _validate_office_content_types(content_data, kind, file_names)
                    for info in entries:
                        if info.filename.lower().endswith(".rels"):
                            _validate_office_relationships(
                                _read_zip_entry(archive, info, limits, deadline),
                                info.filename,
                                file_names,
                                limits,
                            )
                    total_actual = [0]
                    with zipfile.ZipFile(safe_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as safe:
                        for info in entries:
                            deadline.check()
                            if info.is_dir():
                                continue
                            data = _read_zip_entry(archive, info, limits, deadline, total_actual)
                            if info.filename.lower().endswith((".xml", ".rels")):
                                _scan_xml_safety(data)
                                if (
                                    kind == "xlsx"
                                    and info.filename.casefold().startswith("xl/worksheets/")
                                    and info.filename.casefold().endswith(".xml")
                                ):
                                    _validate_xlsx_worksheet(data, limits, deadline)
                            elif PurePosixPath(info.filename).suffix.lower() in _OFFICE_IMAGE_SUFFIXES:
                                _validate_office_image(info.filename, data, limits)
                            safe.writestr(info.filename, data, compress_type=zipfile.ZIP_STORED)
        except MediaUnderstandingError:
            raise
        except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, EOFError) as error:
            raise CorruptMediaError(
                f"Invalid or encrypted Office ZIP container ({type(error).__name__})",
                code="invalid_zip",
            ) from error
        except OSError as error:
            raise CorruptMediaError("Unable to read Office ZIP container", code="unreadable_file") from error
        yield safe_path


def _office_parser_error(kind: str, error: Exception) -> CorruptMediaError:
    return CorruptMediaError(
        f"Unable to parse {kind.upper()} content ({type(error).__name__})",
        code=f"invalid_{kind}",
    )


def _extract_docx_paragraph_xml(element: ElementTree.Element) -> str:
    """Extract paragraph text in run order, including textboxes while ignoring deleted revisions."""
    chunks: list[str] = []

    def walk(node: ElementTree.Element, inside_del: bool = False) -> None:
        tag = node.tag.rsplit("}", 1)[-1]
        if tag == "del":
            inside_del = True
        if inside_del:
            return
        if tag == "t" and node.text:
            chunks.append(node.text)
        elif tag in {"tab", "ptab"}:
            chunks.append("\t")
        elif tag in {"br", "cr"}:
            chunks.append("\n")
        for child in node:
            walk(child, inside_del)

    walk(element)
    return "".join(chunks)


def _extract_docx_notes(safe_path: Path, part_name: str, limits: ExtractionLimits, deadline: _Deadline) -> list[str]:
    """Extract footnotes or endnotes safely from a sanitized DOCX archive."""
    notes: list[str] = []
    with zipfile.ZipFile(safe_path, "r") as archive:
        matching = next(
            (info for info in archive.infolist() if _part_key(info.filename) == _part_key(part_name)),
            None,
        )
        if matching is None:
            return notes
        raw = _read_zip_entry(archive, matching, limits, deadline)
        root = _parse_office_xml(raw, part_name)
        for child in root:
            deadline.check()
            tag = child.tag.rsplit("}", 1)[-1]
            if tag not in {"footnote", "endnote"}:
                continue
            note_type = str(child.get("type") or child.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}type") or "")
            if note_type in {"separator", "continuationSeparator", "continuationNotice"}:
                continue
            note_parts: list[str] = []
            for p in child.iter():
                if p.tag.rsplit("}", 1)[-1] == "p":
                    text = _clean_text(_extract_docx_paragraph_xml(p))
                    if text:
                        note_parts.append(text)
            if note_parts:
                notes.append(" ".join(note_parts))
    return notes


def _extract_docx(path: Path, limits: ExtractionLimits, deadline: _Deadline) -> ExtractionResult:
    with _sanitized_office_archive(path, "docx", limits, deadline) as safe_path:
        docx = _load_optional("docx", "python-docx")
        version = _module_version(docx)
        try:
            document = docx.Document(str(safe_path))
            paragraphs = document.paragraphs
            _check_count(len(paragraphs), limits.max_paragraphs, "paragraph_limit", "DOCX paragraphs")
            buffer = _TextBuffer(limits.max_page_chars)
            items = 0

            # 1. Extract unique headers across sections
            seen_headers: set[str] = set()
            for section in getattr(document, "sections", []):
                deadline.check()
                for header_attr in ("header", "first_page_header", "even_page_header"):
                    header = getattr(section, header_attr, None)
                    if header is None or getattr(header, "is_linked_to_previous", False):
                        continue
                    for p in getattr(header, "paragraphs", []):
                        text = _clean_text(getattr(p, "text", ""))
                        if text and text not in seen_headers:
                            seen_headers.add(text)
                            buffer.add(text)

            # 2. Walk body children in exact document order (paragraphs, tables, content controls)
            def walk_table_xml(tbl_el: ElementTree.Element, depth: int = 0) -> None:
                nonlocal items
                _check_count(depth, 32, "table_nesting_limit", "DOCX table nesting")
                rows = [child for child in tbl_el if child.tag.rsplit("}", 1)[-1] == "tr"]
                _check_count(len(rows), limits.max_items, "item_limit", "DOCX table rows")
                for row_el in rows:
                    deadline.check()
                    items += 1
                    _check_count(items, limits.max_items, "item_limit", "DOCX items")
                    row_cells: list[str] = []
                    for tc_el in row_el:
                        if tc_el.tag.rsplit("}", 1)[-1] != "tc":
                            continue
                        deadline.check()
                        items += 1
                        _check_count(items, limits.max_items, "item_limit", "DOCX items")
                        cell_lines: list[str] = []
                        for child in tc_el:
                            ctag = child.tag.rsplit("}", 1)[-1]
                            if ctag == "p":
                                p_text = _clean_text(_extract_docx_paragraph_xml(child))
                                if p_text:
                                    cell_lines.append(p_text)
                            elif ctag == "tbl":
                                if cell_lines:
                                    buffer.add("\t".join(row_cells + [" ".join(cell_lines)]))
                                    row_cells.clear()
                                    cell_lines.clear()
                                walk_table_xml(child, depth + 1)
                            elif ctag == "sdt":
                                walk_sdt_xml(child, depth)
                        row_cells.append(" ".join(cell_lines))
                    joined = "\t".join(row_cells).rstrip("\t")
                    if joined:
                        buffer.add(joined)

            def walk_sdt_xml(sdt_el: ElementTree.Element, depth: int = 0) -> None:
                nonlocal items
                _check_count(depth, 32, "table_nesting_limit", "DOCX SDT nesting")
                for child in sdt_el:
                    if child.tag.rsplit("}", 1)[-1] != "sdtContent":
                        continue
                    for inner in child:
                        deadline.check()
                        items += 1
                        _check_count(items, limits.max_items, "item_limit", "DOCX items")
                        itag = inner.tag.rsplit("}", 1)[-1]
                        if itag == "p":
                            buffer.add(_extract_docx_paragraph_xml(inner))
                        elif itag == "tbl":
                            walk_table_xml(inner, depth + 1)
                        elif itag == "sdt":
                            walk_sdt_xml(inner, depth + 1)

            body = getattr(getattr(document, "element", None), "body", None)
            if body is not None:
                for child in body:
                    deadline.check()
                    items += 1
                    _check_count(items, limits.max_items, "item_limit", "DOCX items")
                    tag = child.tag.rsplit("}", 1)[-1]
                    if tag == "p":
                        buffer.add(_extract_docx_paragraph_xml(child))
                    elif tag == "tbl":
                        walk_table_xml(child, 0)
                    elif tag == "sdt":
                        walk_sdt_xml(child, 0)
            else:
                for paragraph in paragraphs:
                    deadline.check()
                    items += 1
                    _check_count(items, limits.max_items, "item_limit", "DOCX items")
                    buffer.add(paragraph.text)

            # 3. Extract footnotes and endnotes if present
            footnotes = _extract_docx_notes(safe_path, "word/footnotes.xml", limits, deadline)
            if footnotes:
                buffer.add("Footnotes:")
                for note in footnotes:
                    buffer.add(note)
            endnotes = _extract_docx_notes(safe_path, "word/endnotes.xml", limits, deadline)
            if endnotes:
                buffer.add("Endnotes:")
                for note in endnotes:
                    buffer.add(note)

            # 4. Extract unique footers across sections
            seen_footers: set[str] = set()
            for section in getattr(document, "sections", []):
                deadline.check()
                for footer_attr in ("footer", "first_page_footer", "even_page_footer"):
                    footer = getattr(section, footer_attr, None)
                    if footer is None or getattr(footer, "is_linked_to_previous", False):
                        continue
                    for p in getattr(footer, "paragraphs", []):
                        text = _clean_text(getattr(p, "text", ""))
                        if text and text not in seen_footers and text not in seen_headers:
                            seen_footers.add(text)
                            buffer.add(text)
        except MediaUnderstandingError:
            raise
        except Exception as error:
            raise _office_parser_error("docx", error) from error
    collector = _PageCollector(limits)
    collector.add(1, buffer)
    return collector.finish("docx", f"python-docx/{version}")


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (datetime, date, datetime_time)):
        return value.isoformat()
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        if value.is_integer():
            return str(int(value))
        return f"{value:.12g}"
    return str(value)


def _extract_xlsx_comments(safe_path: Path, limits: ExtractionLimits, deadline: _Deadline) -> list[str]:
    """Extract cell comments from xl/comments*.xml in a sanitized XLSX archive."""
    comments: list[str] = []
    with zipfile.ZipFile(safe_path, "r") as archive:
        for info in archive.infolist():
            lowered = info.filename.casefold()
            if not (lowered.startswith("xl/comments") and lowered.endswith(".xml")):
                continue
            raw = _read_zip_entry(archive, info, limits, deadline)
            root = _parse_office_xml(raw, info.filename)
            for comment_el in root.iter():
                if comment_el.tag.rsplit("}", 1)[-1] != "comment":
                    continue
                deadline.check()
                ref = str(comment_el.get("ref") or "").strip()
                text_parts = [
                    node.text
                    for node in comment_el.iter()
                    if node.tag.rsplit("}", 1)[-1] == "t" and node.text
                ]
                cleaned = _clean_text("".join(text_parts))
                if cleaned:
                    comments.append(f"{ref}: {cleaned}" if ref else cleaned)
    return comments


def _extract_xlsx(path: Path, limits: ExtractionLimits, deadline: _Deadline) -> ExtractionResult:
    with _sanitized_office_archive(path, "xlsx", limits, deadline) as safe_path:
        openpyxl = _load_optional("openpyxl", "openpyxl")
        version = _module_version(openpyxl)
        workbook = None
        try:
            workbook = openpyxl.load_workbook(
                str(safe_path),
                read_only=True,
                data_only=True,
                keep_links=False,
            )
            worksheets = workbook.worksheets
            _check_count(len(worksheets), limits.max_pages, "page_limit", "XLSX worksheets")
            collector = _PageCollector(limits)
            for page_number, worksheet in enumerate(worksheets, 1):
                deadline.check()
                reset_dimensions = getattr(worksheet, "reset_dimensions", None)
                if callable(reset_dimensions):
                    reset_dimensions()
                title = _clean_text(getattr(worksheet, "title", "")) or f"Sheet {page_number}"
                buffer = _TextBuffer(limits.max_page_chars)
                buffer.add(f"[{title}]")
                rows = 0
                cells = 0
                for row in worksheet.iter_rows(values_only=True, max_col=limits.max_columns):
                    deadline.check()
                    rows += 1
                    _check_count(rows, limits.max_rows, "row_limit", "XLSX rows")
                    values = list(row)
                    _check_count(len(values), limits.max_columns, "column_limit", "XLSX columns")
                    cells += len(values)
                    _check_count(cells, limits.max_cells, "cell_limit", "XLSX cells")
                    line = "\t".join(_cell_text(value) for value in values).rstrip("\t")
                    if line:
                        buffer.add(line)
                collector.add(page_number, buffer)

            comments = _extract_xlsx_comments(safe_path, limits, deadline)
            if comments and collector.pages:
                last_page = collector.pages[-1]
                comment_block = "\n".join(["Comments:", *comments])
                merged = f"{last_page.text}\n\n{comment_block}" if last_page.text else comment_block
                if len(merged) <= limits.max_page_chars:
                    collector.pages[-1] = ExtractionPage(
                        page_number=last_page.page_number,
                        text=merged,
                        ocr_used=last_page.ocr_used,
                        source=last_page.source,
                    )
                    collector.text_size += len(merged) - len(last_page.text)
        except MediaUnderstandingError:
            raise
        except Exception as error:
            raise _office_parser_error("xlsx", error) from error
        finally:
            if workbook is not None:
                close = getattr(workbook, "close", None)
                if callable(close):
                    close()
    return collector.finish("xlsx", f"openpyxl/{version}", metadata={"sheets": len(collector.pages)})


def _shape_sort_key(shape: Any) -> tuple[int, int]:
    """Sort slide shapes into natural top-to-bottom, left-to-right reading order."""
    try:
        top = int(getattr(shape, "top", 0) or 0)
        left = int(getattr(shape, "left", 0) or 0)
    except (TypeError, ValueError):
        return (0, 0)
    # 228,600 EMUs = 0.25 inches row tolerance so side-by-side columns read left-to-right
    return (top // 228_600, left)


def _extract_pptx_diagram_texts(slide: Any, limits: ExtractionLimits, deadline: _Deadline) -> list[str]:
    """Recover text from SmartArt / diagram data parts linked to a slide."""
    texts: list[str] = []
    part = getattr(slide, "part", None)
    rels = getattr(part, "rels", None)
    if not isinstance(rels, Mapping):
        return texts
    for rel in rels.values():
        deadline.check()
        reltype = str(getattr(rel, "reltype", "") or "").casefold()
        if "diagramdata" not in reltype:
            continue
        target_part = getattr(rel, "target_part", None)
        blob = getattr(target_part, "blob", None)
        if not isinstance(blob, bytes) or len(blob) > limits.max_office_entry_bytes:
            continue
        root = _parse_office_xml(blob, "diagramData")
        count = 0
        for node in root.iter():
            deadline.check()
            count += 1
            _check_count(count, limits.max_items, "item_limit", "PPTX diagram nodes")
            if node.tag.rsplit("}", 1)[-1] == "t" and node.text:
                cleaned = _clean_text(node.text)
                if cleaned:
                    texts.append(cleaned)
    return texts


def _extract_pptx(path: Path, limits: ExtractionLimits, deadline: _Deadline) -> ExtractionResult:
    with _sanitized_office_archive(path, "pptx", limits, deadline) as safe_path:
        pptx = _load_optional("pptx", "python-pptx")
        version = _module_version(pptx)
        try:
            presentation = pptx.Presentation(str(safe_path))
            slides = presentation.slides
            _check_count(len(slides), limits.max_pages, "page_limit", "PPTX slides")
            collector = _PageCollector(limits)
            items = 0
            shapes_seen = 0

            def visit_shapes(shapes: Any, buffer: _TextBuffer, depth: int = 0) -> None:
                nonlocal items, shapes_seen
                _check_count(depth, 32, "shape_nesting_limit", "PPTX shape nesting")
                ordered_shapes = sorted(list(shapes), key=_shape_sort_key)
                for shape in ordered_shapes:
                    deadline.check()
                    items += 1
                    shapes_seen += 1
                    _check_count(items, limits.max_items, "item_limit", "PPTX items")
                    _check_count(shapes_seen, limits.max_shapes, "shape_limit", "PPTX shapes")
                    if getattr(shape, "has_text_frame", False):
                        buffer.add(shape.text_frame.text)
                    if getattr(shape, "has_table", False):
                        table = shape.table
                        _check_count(len(table.rows), limits.max_items, "item_limit", "PPTX table rows")
                        for row in table.rows:
                            deadline.check()
                            items += 1
                            _check_count(items, limits.max_items, "item_limit", "PPTX items")
                            _check_count(len(row.cells), limits.max_columns, "column_limit", "PPTX columns")
                            values: list[str] = []
                            for cell in row.cells:
                                deadline.check()
                                items += 1
                                _check_count(items, limits.max_items, "item_limit", "PPTX items")
                                values.append(_cell_text(cell.text))
                            buffer.add("\t".join(values))
                    if hasattr(shape, "shapes"):
                        visit_shapes(shape.shapes, buffer, depth + 1)

            for page_number, slide in enumerate(slides, 1):
                buffer = _TextBuffer(limits.max_page_chars)
                visit_shapes(slide.shapes, buffer)
                for diagram_text in _extract_pptx_diagram_texts(slide, limits, deadline):
                    buffer.add(diagram_text)
                if getattr(slide, "has_notes_slide", False):
                    notes_frame = getattr(slide.notes_slide, "notes_text_frame", None)
                    notes = getattr(notes_frame, "text", "") if notes_frame is not None else ""
                    if _clean_text(notes):
                        buffer.add("Notes:")
                        buffer.add(notes)
                collector.add(page_number, buffer)
        except MediaUnderstandingError:
            raise
        except Exception as error:
            raise _office_parser_error("pptx", error) from error
    return collector.finish("pptx", f"python-pptx/{version}", metadata={"slides": len(collector.pages)})


def _pdf_object(value: Any) -> Any:
    get_object = getattr(value, "get_object", None)
    return get_object() if callable(get_object) else value


def _reject_pdf_active_content(reader: Any) -> None:
    try:
        root = _pdf_object(reader.trailer["/Root"])
        if not hasattr(root, "get"):
            raise CorruptMediaError("PDF catalog is invalid", code="invalid_pdf")
        if any(key in root for key in ("/OpenAction", "/AA", "/RichMedia")):
            raise UnsafeMediaError("PDF active content is not supported", code="unsafe_pdf_content")
        names = _pdf_object(root.get("/Names"))
        if hasattr(names, "get") and any(key in names for key in ("/EmbeddedFiles", "/JavaScript")):
            raise UnsafeMediaError("PDF attachments and scripts are not supported", code="unsafe_pdf_content")
        form = _pdf_object(root.get("/AcroForm"))
        if hasattr(form, "get") and "/XFA" in form:
            raise UnsafeMediaError("PDF XFA forms are not supported", code="unsafe_pdf_content")
    except MediaUnderstandingError:
        raise
    except Exception as error:
        raise CorruptMediaError("Unable to inspect PDF catalog", code="invalid_pdf") from error


def _reject_pdf_page_active_content(page: Any) -> None:
    """Reject page-level additional actions or active annotations."""
    try:
        if "/AA" in page:
            raise UnsafeMediaError("PDF page active actions are not supported", code="unsafe_pdf_content")
        annots = _pdf_object(page.get("/Annots"))
        if not isinstance(annots, (list, tuple)):
            return
        for annot_ref in annots[:256]:
            annot = _pdf_object(annot_ref)
            if not hasattr(annot, "get"):
                continue
            subtype = str(annot.get("/Subtype") or "")
            if subtype in {"/RichMedia", "/Movie", "/Sound", "/Screen"}:
                raise UnsafeMediaError("PDF media annotations are not supported", code="unsafe_pdf_content")
            action = _pdf_object(annot.get("/A"))
            if hasattr(action, "get"):
                action_type = str(action.get("/S") or "")
                if action_type in {"/JavaScript", "/Launch", "/SubmitForm", "/ImportData"}:
                    raise UnsafeMediaError("PDF active annotations are not supported", code="unsafe_pdf_content")
    except MediaUnderstandingError:
        raise
    except Exception:
        return


def _preflight_pdf_page_count(reader: Any, limits: ExtractionLimits) -> None:
    """Reject an oversized declared page tree before pypdf expands it."""

    try:
        root = _pdf_object(reader.trailer["/Root"])
        pages = _pdf_object(root.get("/Pages"))
        raw_count = _pdf_object(pages.get("/Count")) if hasattr(pages, "get") else None
        if raw_count is None:
            return
        count = int(raw_count)
    except MediaUnderstandingError:
        raise
    except Exception as error:
        raise CorruptMediaError("PDF page tree is invalid", code="invalid_pdf") from error
    if count < 0:
        raise CorruptMediaError("PDF page count is invalid", code="invalid_pdf")
    _check_count(count, limits.max_pages, "page_limit", "PDF pages")


def _check_render_pixels(width: float, height: float, limits: ExtractionLimits) -> int:
    if not math.isfinite(width) or not math.isfinite(height) or width <= 0 or height <= 0:
        raise CorruptMediaError("PDF page dimensions are invalid", code="invalid_pdf")
    pixels = math.ceil(width) * math.ceil(height)
    _check_count(pixels, limits.max_image_pixels, "image_pixel_limit", "Rendered image pixels")
    return pixels


def _pdf_page_needs_ocr(text: str, page: Any) -> bool:
    """Decide whether a PDF page needs OCR (scanned, watermark-only, or broken CMap)."""
    if not text:
        return True
    cleaned_no_cid = _CID_ARTIFACT_RE.sub("", text).strip()
    if not cleaned_no_cid:
        return True
    # High replacement-character or private-use glyph ratio indicates broken font ToUnicode mapping
    corrupt_glyphs = sum(
        1
        for ch in cleaned_no_cid
        if ch == "\ufffd" or (0xE000 <= ord(ch) <= 0xF8FF)
    )
    if corrupt_glyphs / max(1, len(cleaned_no_cid)) >= 0.25:
        return True
    # Very sparse text (e.g. just a page number or scanner stamp) on a page containing raster images
    meaningful_chars = sum(1 for ch in cleaned_no_cid if ch.isalnum())
    if meaningful_chars < 24:
        try:
            page_images = getattr(page, "images", None)
            if page_images is not None and len(page_images) > 0:
                return True
        except Exception:
            pass
    return False


def _merge_native_and_ocr_text(native_text: str, ocr_text: str) -> str:
    """Merge native PDF text with OCR text without duplicating identical lines."""
    if not native_text:
        return ocr_text
    if not ocr_text:
        return native_text
    native_lines = [line.strip() for line in native_text.splitlines() if line.strip()]
    native_fingerprints = {re.sub(r"\s+", " ", line).casefold() for line in native_lines}
    extra_lines = [
        line.strip()
        for line in ocr_text.splitlines()
        if line.strip() and re.sub(r"\s+", " ", line.strip()).casefold() not in native_fingerprints
    ]
    if not extra_lines:
        return native_text
    return _clean_text(f"{native_text}\n" + "\n".join(extra_lines))


def _extract_pdf(
    path: Path,
    limits: ExtractionLimits,
    deadline: _Deadline,
    enable_ocr: bool,
) -> ExtractionResult:
    pypdf = _load_optional("pypdf", "pypdf")
    version = _module_version(pypdf)
    try:
        reader = pypdf.PdfReader(str(path), strict=True)
        if reader.is_encrypted:
            raise UnsafeMediaError("Encrypted PDFs are not supported", code="encrypted_pdf")
        _reject_pdf_active_content(reader)
        _preflight_pdf_page_count(reader, limits)
        pages = reader.pages
        page_count = len(pages)
        _check_count(page_count, limits.max_pages, "page_limit", "PDF pages")
        if page_count == 0:
            raise CorruptMediaError("PDF contains no pages", code="invalid_pdf")
        texts: list[str] = []
        text_size = 0
        ocr_candidate_pages: list[int] = []
        for index, page in enumerate(pages):
            deadline.check()
            _reject_pdf_page_active_content(page)
            text = _normalize_pdf_text(page.extract_text())
            _check_count(len(text), limits.max_page_chars, "page_text_too_large", "PDF page text")
            separator = 2 if texts else 0
            text_size += separator + len(text)
            _check_count(text_size, limits.max_text_chars, "text_too_large", "Combined PDF text")
            texts.append(text)
            if _pdf_page_needs_ocr(text, page):
                ocr_candidate_pages.append(index)
    except MediaUnderstandingError:
        raise
    except Exception as error:
        raise CorruptMediaError(
            f"Unable to parse PDF content ({type(error).__name__})",
            code="invalid_pdf",
        ) from error

    ocr_used_indices: set[int] = set()
    if ocr_candidate_pages and enable_ocr:
        _check_count(len(ocr_candidate_pages), limits.max_ocr_pages, "ocr_page_limit", "PDF OCR pages")
        fitz = _load_optional("fitz", "PyMuPDF")
        ocr = _get_ocr_runtime()
        pillow = _load_pillow()
        version += f"+PyMuPDF/{_module_version(fitz)}+RapidOCR/{ocr.version}"
        document = None
        try:
            document = fitz.open(str(path))
            if getattr(document, "needs_pass", False):
                raise UnsafeMediaError("Encrypted PDFs are not supported", code="encrypted_pdf")
            if document.page_count != page_count:
                raise CorruptMediaError("PDF renderer and text parser disagree on page count", code="invalid_pdf")
            scale = limits.ocr_dpi / 72.0
            for index in ocr_candidate_pages:
                deadline.check()
                page = document.load_page(index)
                # Skip rendering completely empty pages that have neither images nor vector paths
                has_visuals = True
                try:
                    has_visuals = bool(page.get_images(full=False) or page.get_drawings())
                except Exception:
                    has_visuals = True
                if not has_visuals and not texts[index]:
                    continue
                rectangle = page.rect
                _check_render_pixels(rectangle.width * scale, rectangle.height * scale, limits)
                pixmap = page.get_pixmap(
                    matrix=fitz.Matrix(scale, scale),
                    colorspace=fitz.csRGB,
                    alpha=False,
                    annots=False,
                )
                _check_render_pixels(pixmap.width, pixmap.height, limits)
                image = pillow.Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
                try:
                    prepared = _prepare_image_for_ocr(image, pillow, limits)
                    try:
                        ocr_text = _clean_text(ocr.recognize(prepared))
                    finally:
                        prepared.close()
                finally:
                    image.close()
                ocr_used_indices.add(index)
                merged = _merge_native_and_ocr_text(texts[index], ocr_text)
                _check_count(len(merged), limits.max_page_chars, "page_text_too_large", "PDF page text")
                texts[index] = merged
                deadline.check()
        except MediaUnderstandingError:
            raise
        except Exception as error:
            raise CorruptMediaError(
                f"Unable to render PDF page for OCR ({type(error).__name__})",
                code="pdf_render_failed",
            ) from error
        finally:
            if document is not None:
                close = getattr(document, "close", None)
                if callable(close):
                    close()

    collector = _PageCollector(limits)
    for page_number, text in enumerate(texts, 1):
        idx = page_number - 1
        used_ocr = idx in ocr_used_indices
        source = "hybrid" if (used_ocr and idx in ocr_candidate_pages and bool(text)) else ("ocr" if used_ocr else "native")
        collector.add(page_number, text, ocr_used=used_ocr, source=source)
    return collector.finish("pdf", f"pypdf/{version}", metadata={"pages": page_count})


def _extract_image(
    path: Path,
    extension: str,
    limits: ExtractionLimits,
    deadline: _Deadline,
    *,
    enable_ocr: bool = True,
) -> ExtractionResult:
    pillow = _load_pillow()
    expected_formats = _IMAGE_EXTENSIONS[extension][1]
    deadline.check()
    image_meta: dict[str, Any] = {}
    try:
        with _open_regular_file(path, limits) as handle, warnings.catch_warnings():
            warnings.simplefilter("error", pillow.Image.DecompressionBombWarning)
            with pillow.Image.open(handle) as probe:
                if probe.format not in expected_formats:
                    raise CorruptMediaError(
                        "Image format does not match the file extension",
                        code="mime_mismatch",
                    )
                _check_render_pixels(probe.width, probe.height, limits)
                probe.verify()
            handle.seek(0)
            with pillow.Image.open(handle) as image:
                if image.format not in expected_formats:
                    raise CorruptMediaError(
                        "Image format does not match the file extension",
                        code="mime_mismatch",
                    )
                _check_render_pixels(image.width, image.height, limits)
                image_meta = {
                    "format": str(image.format),
                    "width": int(image.width),
                    "height": int(image.height),
                }
                # Multi-frame images are intentionally bounded to their first frame.
                image.seek(0)
                image.load()
                if not enable_ocr:
                    collector = _PageCollector(limits)
                    collector.add(1, "", ocr_used=False, source="native")
                    return collector.finish(
                        "image",
                        f"Pillow/{_module_version(pillow)}",
                        metadata=image_meta,
                    )
                prepared = _prepare_image_for_ocr(image, pillow, limits)
    except MediaUnderstandingError:
        raise
    except (pillow.Image.DecompressionBombError, pillow.Image.DecompressionBombWarning) as error:
        raise MediaTooLargeError("Image exceeds max_image_pixels", code="image_pixel_limit") from error
    except Exception as error:
        raise CorruptMediaError(
            f"Invalid or unsupported image content ({type(error).__name__})",
            code="invalid_image",
        ) from error
    try:
        ocr = _get_ocr_runtime()
        text = ocr.recognize(prepared)
    finally:
        prepared.close()
    collector = _PageCollector(limits)
    collector.add(1, text, ocr_used=True, source="ocr")
    return collector.finish(
        "image",
        f"Pillow/{_module_version(pillow)}+RapidOCR/{ocr.version}",
        metadata=image_meta,
    )


def extract_text(
    path: str | os.PathLike[str],
    *,
    declared_mime: str | None = None,
    limits: ExtractionLimits | None = None,
    timeout_seconds: float = 120.0,
    enable_ocr: bool = True,
) -> ExtractionResult:
    """Extract searchable text locally from one regular file.

    Path containment and checksum verification are deliberately the caller's
    responsibility. This function validates the file type, extension/declared
    MIME consistency, size, and parser-specific safety limits. It performs no
    network access, model download, macro execution, or embedded-file extraction.

    TXT, LOG, Markdown, JSON, HTML, CSV, and TSV produce one logical page. DOCX
    produces one logical page preserving natural body reading order, headers,
    footers, footnotes, and endnotes. XLSX pages are worksheet ordinals, PPTX
    pages are slide ordinals sorted in reading order with SmartArt/notes, PDF
    pages are physical pages with smart hybrid/scanned OCR fallback, and images
    produce one page. ``language`` is detected offline via deterministic script
    and stopword analysis, falling back to ``und`` when undetermined.
    """
    if not isinstance(enable_ocr, bool):
        raise TypeError("enable_ocr must be a bool")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise TypeError("timeout_seconds must be a positive finite number")
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be a positive finite number")
    if limits is None:
        limits = ExtractionLimits()
    elif not isinstance(limits, ExtractionLimits):
        raise TypeError("limits must be an ExtractionLimits instance")
    deadline = _Deadline(float(timeout_seconds))
    input_path = Path(path)
    _validate_file(input_path, limits)
    extension, spec = _extension_spec(input_path)
    _validate_declared_mime(declared_mime, spec)
    prefix = _read_prefix(input_path, limits, deadline)
    _validate_magic(prefix, spec)
    deadline.check()
    if spec.kind == "text":
        return _extract_txt(input_path, limits, deadline)
    if spec.kind == "json":
        return _extract_json(input_path, limits, deadline)
    if spec.kind == "html":
        return _extract_html(input_path, limits, deadline)
    if spec.kind == "csv":
        return _extract_csv(input_path, limits, deadline)
    if spec.kind == "tsv":
        return _extract_csv(input_path, limits, deadline, forced_delimiter="\t")
    if spec.kind == "docx":
        return _extract_docx(input_path, limits, deadline)
    if spec.kind == "xlsx":
        return _extract_xlsx(input_path, limits, deadline)
    if spec.kind == "pptx":
        return _extract_pptx(input_path, limits, deadline)
    if spec.kind == "pdf":
        return _extract_pdf(input_path, limits, deadline, enable_ocr)
    return _extract_image(input_path, extension, limits, deadline, enable_ocr=enable_ocr)