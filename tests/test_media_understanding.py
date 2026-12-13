from __future__ import annotations

import os
import stat
import struct
import subprocess
import sys
import types
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from notistalker import media_understanding as media


DOCX_CONTENT_TYPES = b"""<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
DOCX_RELS = b"""<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""
DOCX_DOCUMENT = b"""<?xml version="1.0" encoding="UTF-8"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body><w:p><w:r><w:t>Hello document</w:t></w:r></w:p></w:body>
</w:document>"""

XLSX_CONTENT_TYPES = b"""<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
</Types>"""
XLSX_RELS = b"""<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""
XLSX_WORKBOOK = b"<workbook xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'/>"

PPTX_CONTENT_TYPES = b"""<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>
</Types>"""
PPTX_RELS = b"""<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>
</Relationships>"""
PPTX_PRESENTATION = b"<presentation xmlns='http://schemas.openxmlformats.org/presentationml/2006/main'/>"


def _office_bytes(
    kind: str = "docx",
    extra: dict[str, bytes] | None = None,
    replace: dict[str, bytes] | None = None,
) -> bytes:
    from io import BytesIO

    main_parts = {
        "docx": ("word/document.xml", DOCX_CONTENT_TYPES, DOCX_RELS, DOCX_DOCUMENT),
        "xlsx": ("xl/workbook.xml", XLSX_CONTENT_TYPES, XLSX_RELS, XLSX_WORKBOOK),
        "pptx": ("ppt/presentation.xml", PPTX_CONTENT_TYPES, PPTX_RELS, PPTX_PRESENTATION),
    }
    main, content_types, relationships, document = main_parts[kind]
    entries = {
        "[Content_Types].xml": content_types,
        "_rels/.rels": relationships,
        main: document,
    }
    entries.update(replace or {})
    entries.update(extra or {})
    output = BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return output.getvalue()


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _mock_docx(monkeypatch: pytest.MonkeyPatch) -> None:
    module = types.ModuleType("docx")
    module.__version__ = "mock-1"

    class Document:
        def __init__(self, path: str):
            assert Path(path).name == "sanitized.docx"
            self.paragraphs = [SimpleNamespace(text="Hello document"), SimpleNamespace(text="Second paragraph")]
            self.tables = [
                SimpleNamespace(
                    rows=[
                        SimpleNamespace(
                            cells=[SimpleNamespace(paragraphs=[SimpleNamespace(text="Cell A")], tables=[])],
                        )
                    ]
                )
            ]

    module.Document = Document
    monkeypatch.setitem(sys.modules, "docx", module)


def _mock_openpyxl(monkeypatch: pytest.MonkeyPatch, sheet_rows=None) -> dict:
    module = types.ModuleType("openpyxl")
    module.__version__ = "mock-1"
    calls = {}

    class Worksheet:
        def __init__(self, title, rows):
            self.title = title
            self.rows = rows
            self.reset = False

        def reset_dimensions(self):
            self.reset = True

        def iter_rows(self, *, values_only, max_col):
            assert values_only is True
            assert max_col > 0
            return iter(self.rows)

    class Workbook:
        def __init__(self):
            self.worksheets = [
                Worksheet("Data", sheet_rows if sheet_rows is not None else [("Name", "Value"), ("Alice", 42)]),
                Worksheet("Empty", []),
            ]
            self.closed = False

        def close(self):
            self.closed = True

    def load_workbook(path, **kwargs):
        calls["path"] = path
        calls["kwargs"] = kwargs
        calls["workbook"] = Workbook()
        return calls["workbook"]

    module.load_workbook = load_workbook
    monkeypatch.setitem(sys.modules, "openpyxl", module)
    return calls


def _mock_pptx(monkeypatch: pytest.MonkeyPatch, slide_count: int = 1) -> None:
    module = types.ModuleType("pptx")
    module.__version__ = "mock-1"
    text_shape = SimpleNamespace(
        has_text_frame=True,
        text_frame=SimpleNamespace(text="Slide title"),
        has_table=False,
    )
    table_shape = SimpleNamespace(
        has_text_frame=False,
        has_table=True,
        table=SimpleNamespace(rows=[SimpleNamespace(cells=[SimpleNamespace(text="A1"), SimpleNamespace(text="B1")])]),
    )
    group = SimpleNamespace(
        has_text_frame=False,
        has_table=False,
        shapes=[SimpleNamespace(
            has_text_frame=True,
            text_frame=SimpleNamespace(text="Grouped text"),
            has_table=False,
        )],
    )
    slides = [
        SimpleNamespace(
            shapes=[text_shape, table_shape, group],
            has_notes_slide=False,
        )
        for _ in range(slide_count)
    ]
    module.Presentation = lambda path: SimpleNamespace(slides=slides)
    monkeypatch.setitem(sys.modules, "pptx", module)


def _mock_pypdf(monkeypatch: pytest.MonkeyPatch, texts: list[str]) -> None:
    module = types.ModuleType("pypdf")
    module.__version__ = "mock-1"
    pages = [SimpleNamespace(extract_text=lambda text=text: text) for text in texts]
    reader = SimpleNamespace(
        is_encrypted=False,
        trailer={"/Root": {}},
        pages=pages,
    )

    def pdf_reader(path, *, strict):
        assert strict is True
        return reader

    module.PdfReader = pdf_reader
    monkeypatch.setitem(sys.modules, "pypdf", module)


def _mock_ocr(monkeypatch: pytest.MonkeyPatch, text: str = "OCR text"):
    calls = []

    class OCR:
        version = "mock-1"

        def recognize(self, image):
            calls.append(image.copy())
            return text

    monkeypatch.setattr(media, "_OCRRuntime", lambda: OCR())
    return calls


def test_txt_extracts_utf8_and_bom_utf16(tmp_path):
    utf8 = _write(tmp_path, "notes.txt", "Xin chào\nĐa dòng".encode())
    result = media.extract_text(utf8)
    assert result.extractor == "txt"
    assert result.language == "und"
    assert result.page_count == 1
    assert result.pages[0].page_number == 1
    assert result.pages[0].text == "Xin chào\nĐa dòng"
    assert result.combined_text == result.pages[0].text

    utf16 = _write(tmp_path, "utf16.txt", "Tiếng Việt".encode("utf-16"))
    assert media.extract_text(utf16).combined_text == "Tiếng Việt"


def test_txt_rejects_binary_and_invalid_encoding(tmp_path):
    binary = _write(tmp_path, "binary.txt", b"hello\x00world")
    with pytest.raises(media.CorruptMediaError) as caught:
        media.extract_text(binary)
    assert caught.value.code == "binary_text"

    invalid = _write(tmp_path, "invalid.txt", b"\xff\xfe\xfd")
    with pytest.raises(media.CorruptMediaError) as caught:
        media.extract_text(invalid)
    assert caught.value.code == "text_decode_failed"


def test_csv_extracts_quoted_multiline_values(tmp_path):
    path = _write(tmp_path, "data.csv", 'name,note\nAlice,"hello, world"\nBob,"line 1\nline 2"\n'.encode())
    result = media.extract_text(path)
    assert result.extractor == "csv"
    assert "Alice\thello, world" in result.combined_text
    assert "Bob\tline 1\nline 2" in result.combined_text
    assert result.page_count == 1


def test_csv_rejects_malformed_input_and_enforces_limits(tmp_path):
    malformed = _write(tmp_path, "bad.csv", b'a,b\n"unterminated,b\n')
    with pytest.raises(media.CorruptMediaError) as caught:
        media.extract_text(malformed)
    assert caught.value.code == "invalid_csv"

    valid = _write(tmp_path, "rows.csv", b"a,b\n1,2\n3,4\n")
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(valid, limits=media.ExtractionLimits(max_rows=2))
    assert caught.value.code == "row_limit"


def test_unsupported_and_non_regular_inputs(tmp_path):
    unsupported = _write(tmp_path, "program.exe", b"MZ")
    with pytest.raises(media.UnsupportedMediaError) as caught:
        media.extract_text(unsupported)
    assert caught.value.code == "unsupported_type"

    with pytest.raises(media.UnsafeMediaError) as caught:
        media.extract_text(tmp_path)
    assert caught.value.code == "not_regular_file"


def test_file_size_declared_mime_and_content_type_are_validated(tmp_path):
    path = _write(tmp_path, "small.txt", b"hello")
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_bytes=4))
    assert caught.value.code == "file_too_large"
    assert caught.value.limit == 4
    assert caught.value.actual == 5

    with pytest.raises(media.CorruptMediaError) as caught:
        media.extract_text(path, declared_mime="image/png")
    assert caught.value.code == "mime_extension_mismatch"

    disguised = _write(tmp_path, "disguised.txt", b"%PDF-1.7\n")
    with pytest.raises(media.CorruptMediaError) as caught:
        media.extract_text(disguised)
    assert caught.value.code == "content_type_mismatch"


def test_docx_uses_lazy_parser_and_sanitized_container(tmp_path, monkeypatch):
    _mock_docx(monkeypatch)
    path = _write(tmp_path, "document.docx", _office_bytes())
    result = media.extract_text(path)
    assert result.extractor == "docx"
    assert result.version == "python-docx/mock-1"
    assert result.page_count == 1
    assert "Hello document" in result.combined_text
    assert "Second paragraph" in result.combined_text
    assert "Cell A" in result.combined_text


def test_missing_docx_runtime_is_explicit(tmp_path, monkeypatch):
    path = _write(tmp_path, "document.docx", _office_bytes())
    monkeypatch.setitem(sys.modules, "docx", None)
    with pytest.raises(media.RuntimeUnavailableError) as caught:
        media.extract_text(path)
    assert caught.value.code == "runtime_unavailable"
    assert caught.value.runtime == "python-docx"


def test_xlsx_is_read_only_data_only_and_worksheet_pages(tmp_path, monkeypatch):
    calls = _mock_openpyxl(monkeypatch)
    path = _write(tmp_path, "book.xlsx", _office_bytes("xlsx"))
    result = media.extract_text(path)
    assert calls["kwargs"] == {"read_only": True, "data_only": True, "keep_links": False}
    assert Path(calls["path"]).name == "sanitized.xlsx"
    assert calls["workbook"].closed is True
    assert result.extractor == "xlsx"
    assert result.page_count == 2
    assert result.pages[0].page_number == 1
    assert result.pages[0].text == "[Data]\nName\tValue\nAlice\t42"
    assert result.pages[1].text == "[Empty]"


def test_xlsx_missing_runtime_is_explicit(tmp_path, monkeypatch):
    path = _write(tmp_path, "book.xlsx", _office_bytes("xlsx"))
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    with pytest.raises(media.RuntimeUnavailableError) as caught:
        media.extract_text(path)
    assert caught.value.runtime == "openpyxl"


def test_pptx_extracts_shapes_tables_groups_and_slides(tmp_path, monkeypatch):
    _mock_pptx(monkeypatch, slide_count=2)
    path = _write(tmp_path, "deck.pptx", _office_bytes("pptx"))
    result = media.extract_text(path)
    assert result.extractor == "pptx"
    assert result.page_count == 2
    assert "Slide title" in result.pages[0].text
    assert "A1\tB1" in result.pages[0].text
    assert "Grouped text" in result.pages[0].text
    assert result.pages[1].text == result.pages[0].text


def test_pptx_missing_runtime_is_explicit(tmp_path, monkeypatch):
    path = _write(tmp_path, "deck.pptx", _office_bytes("pptx"))
    monkeypatch.setitem(sys.modules, "pptx", None)
    with pytest.raises(media.RuntimeUnavailableError) as caught:
        media.extract_text(path)
    assert caught.value.runtime == "python-pptx"


def test_pdf_text_and_page_limit(tmp_path, monkeypatch):
    _mock_pypdf(monkeypatch, ["First page", "Second page"])
    path = _write(tmp_path, "document.pdf", b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n")
    result = media.extract_text(path)
    assert result.extractor == "pdf"
    assert result.page_count == 2
    assert result.combined_text == "First page\n\nSecond page"

    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_pages=1))
    assert caught.value.code == "page_limit"


def test_pdf_missing_runtime_is_explicit(tmp_path, monkeypatch):
    path = _write(tmp_path, "document.pdf", b"%PDF-1.7\n%%EOF\n")
    monkeypatch.setitem(sys.modules, "pypdf", None)
    with pytest.raises(media.RuntimeUnavailableError) as caught:
        media.extract_text(path)
    assert caught.value.runtime == "pypdf"


def test_scanned_pdf_requires_renderer_and_ocr(tmp_path, monkeypatch):
    _mock_pypdf(monkeypatch, [""])
    path = _write(tmp_path, "scan.pdf", b"%PDF-1.7\n%%EOF\n")
    monkeypatch.setitem(sys.modules, "fitz", None)
    with pytest.raises(media.RuntimeUnavailableError) as caught:
        media.extract_text(path)
    assert caught.value.runtime == "PyMuPDF"

    result = media.extract_text(path, enable_ocr=False)
    assert result.page_count == 1
    assert result.combined_text == ""


def test_scanned_pdf_renders_and_ocrs_missing_text_page(tmp_path, monkeypatch):
    _mock_pypdf(monkeypatch, ["Existing text", ""])
    calls = _mock_ocr(monkeypatch, "Scanned words")

    class Page:
        rect = SimpleNamespace(width=612, height=792)

        def get_pixmap(self, **kwargs):
            assert kwargs["alpha"] is False
            assert kwargs["annots"] is False
            return SimpleNamespace(width=2, height=2, samples=b"\xff\x00\x00" * 4)

    class Document:
        needs_pass = False
        page_count = 2

        def load_page(self, index):
            assert index == 1
            return Page()

        def close(self):
            calls.append("closed")

    fitz = types.ModuleType("fitz")
    fitz.version = "mock-1"
    fitz.Matrix = lambda scale, scale2: (scale, scale2)
    fitz.csRGB = "rgb"
    fitz.open = lambda path: Document()
    monkeypatch.setitem(sys.modules, "fitz", fitz)
    path = _write(tmp_path, "scan.pdf", b"%PDF-1.7\n%%EOF\n")
    result = media.extract_text(path)
    assert result.pages[0].text == "Existing text"
    assert result.pages[1].text == "Scanned words"
    assert "PyMuPDF/mock-1" in result.version
    assert "RapidOCR/mock-1" in result.version
    assert calls[-1] == "closed"


def test_pdf_render_pixel_limit(tmp_path, monkeypatch):
    _mock_pypdf(monkeypatch, [""])
    _mock_ocr(monkeypatch)

    class Page:
        rect = SimpleNamespace(width=612, height=792)

    class Document:
        needs_pass = False
        page_count = 1
        page = Page()

        def load_page(self, index):
            return self.page

        def close(self):
            pass

    fitz = types.ModuleType("fitz")
    fitz.Matrix = lambda scale, scale2: (scale, scale2)
    fitz.csRGB = "rgb"
    fitz.open = lambda path: Document()
    monkeypatch.setitem(sys.modules, "fitz", fitz)
    path = _write(tmp_path, "scan.pdf", b"%PDF-1.7\n%%EOF\n")
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_image_pixels=1000))
    assert caught.value.code == "image_pixel_limit"


def test_image_ocr_and_gif_first_frame(tmp_path, monkeypatch):
    calls = _mock_ocr(monkeypatch, "Image words")
    path = tmp_path / "picture.png"
    Image.new("RGB", (8, 8), "white").save(path)
    result = media.extract_text(path, declared_mime="image/png; charset=binary")
    assert result.extractor == "image"
    assert result.page_count == 1
    assert result.combined_text == "Image words"
    assert len(calls) == 1

    gif = tmp_path / "animated.gif"
    first = Image.new("P", (4, 4), 0)
    first.putpalette([255, 0, 0] + [0, 0, 0] * 255)
    second = Image.new("P", (4, 4), 1)
    second.putpalette([255, 0, 0] + [0, 0, 255] + [0, 0, 0] * 254)
    first.save(gif, save_all=True, append_images=[second], duration=50, loop=0)
    media.extract_text(gif)
    assert calls[-1].convert("RGB").getpixel((0, 0)) == (255, 0, 0)


def test_image_missing_ocr_runtime_is_explicit(tmp_path, monkeypatch):
    path = tmp_path / "picture.png"
    Image.new("RGB", (4, 4), "white").save(path)
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", None)
    with pytest.raises(media.RuntimeUnavailableError) as caught:
        media.extract_text(path)
    assert caught.value.code == "runtime_unavailable"
    assert caught.value.runtime == "RapidOCR ONNX Runtime"


def test_image_pixels_format_and_corruption_are_validated(tmp_path, monkeypatch):
    path = tmp_path / "large.png"
    Image.new("RGB", (20, 20), "white").save(path)
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_image_pixels=100))
    assert caught.value.code == "image_pixel_limit"

    wrong_extension = tmp_path / "wrong.jpg"
    wrong_extension.write_bytes(path.read_bytes())
    with pytest.raises(media.CorruptMediaError) as caught:
        media.extract_text(wrong_extension)
    assert caught.value.code == "mime_mismatch"

    corrupt = _write(tmp_path, "corrupt.png", b"\x89PNG\r\n\x1a\nnot-an-image")
    with pytest.raises(media.CorruptMediaError) as caught:
        media.extract_text(corrupt)
    assert caught.value.code == "invalid_image"


def test_corrupt_and_mismatched_office_zip(tmp_path, monkeypatch):
    _mock_docx(monkeypatch)
    corrupt = _write(tmp_path, "corrupt.docx", b"PK\x03\x04broken")
    with pytest.raises(media.CorruptMediaError) as caught:
        media.extract_text(corrupt)
    assert caught.value.code == "invalid_zip"

    mismatched = _write(tmp_path, "mismatched.docx", _office_bytes("xlsx"))
    with pytest.raises(media.CorruptMediaError) as caught:
        media.extract_text(mismatched)
    assert caught.value.code == "mime_mismatch"


def test_office_zip_rejects_traversal_macros_and_embedded_files(tmp_path, monkeypatch):
    _mock_docx(monkeypatch)
    cases = [
        ({"../escape.xml": b"<x/>"}, "unsafe_office_path"),
        ({"word/vbaProject.bin": b"macro"}, "unsupported_office_content"),
        ({"word/embeddings/oleObject1.bin": b"ole"}, "unsupported_office_content"),
        ({"xl/externalLinks/external1.xml": b"<external/>"}, "unsupported_office_content"),
        ({"word/media/unexpected.pdf": b"%PDF-1.7"}, "unsupported_office_content"),
    ]
    for index, (extra, code) in enumerate(cases):
        path = _write(tmp_path, f"unsafe-{index}.docx", _office_bytes(extra=extra))
        with pytest.raises(media.UnsafeMediaError) as caught:
            media.extract_text(path)
        assert caught.value.code == code


def test_office_zip_rejects_external_relationships_and_xml_entities(tmp_path, monkeypatch):
    _mock_docx(monkeypatch)
    external_rels = DOCX_RELS.replace(
        b"Target=\"word/document.xml\"",
        b"Target=\"https://example.invalid/document.xml\" TargetMode=\"External\"",
    )
    path = _write(tmp_path, "external.docx", _office_bytes(replace={"_rels/.rels": external_rels}))
    with pytest.raises(media.UnsafeMediaError) as caught:
        media.extract_text(path)
    assert caught.value.code == "external_relationship"

    entity_xml = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "expanded">]><x>&a;</x>'
    path = _write(tmp_path, "entity.docx", _office_bytes(extra={"word/unsafe.xml": entity_xml}))
    with pytest.raises(media.UnsafeMediaError) as caught:
        media.extract_text(path)
    assert caught.value.code == "unsafe_xml"


def test_office_zip_rejects_encrypted_symlink_and_duplicate_entries(tmp_path, monkeypatch):
    _mock_docx(monkeypatch)
    encrypted = bytearray(_office_bytes())
    local = encrypted.index(b"PK\x03\x04")
    central = encrypted.index(b"PK\x01\x02")
    encrypted[local + 6] |= 1
    encrypted[central + 8] |= 1
    path = _write(tmp_path, "encrypted.docx", bytes(encrypted))
    with pytest.raises(media.UnsafeMediaError) as caught:
        media.extract_text(path)
    assert caught.value.code == "encrypted_archive"

    from io import BytesIO

    output = BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in {
            "[Content_Types].xml": DOCX_CONTENT_TYPES,
            "_rels/.rels": DOCX_RELS,
            "word/document.xml": DOCX_DOCUMENT,
        }.items():
            archive.writestr(name, data)
        link = zipfile.ZipInfo("word/link.xml")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, b"target")
    path = _write(tmp_path, "symlink.docx", output.getvalue())
    with pytest.raises(media.UnsafeMediaError) as caught:
        media.extract_text(path)
    assert caught.value.code == "unsafe_office_file"

    output = BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in {
            "[Content_Types].xml": DOCX_CONTENT_TYPES,
            "_rels/.rels": DOCX_RELS,
            "word/document.xml": DOCX_DOCUMENT,
        }.items():
            archive.writestr(name, data)
        with pytest.warns(UserWarning, match="Duplicate name"):
            archive.writestr("word/document.xml", DOCX_DOCUMENT)
    path = _write(tmp_path, "duplicate.docx", output.getvalue())
    with pytest.raises(media.UnsafeMediaError) as caught:
        media.extract_text(path)
    assert caught.value.code == "ambiguous_zip_entry"


def test_office_zip_resource_limits(tmp_path, monkeypatch):
    _mock_docx(monkeypatch)
    valid = _office_bytes()
    path = _write(tmp_path, "entries.docx", valid)
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_office_entries=2))
    assert caught.value.code == "office_entry_limit"

    path = _write(tmp_path, "uncompressed.docx", valid)
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_office_uncompressed_bytes=100))
    assert caught.value.code == "office_uncompressed_too_large"

    bomb = _office_bytes(replace={"word/document.xml": b"<x>" + b"A" * 20_000 + b"</x>"})
    path = _write(tmp_path, "ratio.docx", bomb)
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_office_compression_ratio=5))
    assert caught.value.code == "office_compression_ratio"


def test_xlsx_sparse_worksheet_references_are_bounded_before_parser(tmp_path, monkeypatch):
    _mock_openpyxl(monkeypatch)
    worksheet = b"""<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<sheetData><row r="1"><c r="XFD1"><v>42</v></c></row></sheetData>
</worksheet>"""
    path = _write(
        tmp_path,
        "sparse.xlsx",
        _office_bytes("xlsx", extra={"xl/worksheets/sheet1.xml": worksheet}),
    )
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_columns=10))
    assert caught.value.code == "column_limit"

    row_only = b"""<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<sheetData><row r="101"/></sheetData>
</worksheet>"""
    path = _write(
        tmp_path,
        "rows.xlsx",
        _office_bytes("xlsx", extra={"xl/worksheets/sheet1.xml": row_only}),
    )
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_rows=100))
    assert caught.value.code == "row_limit"


def test_office_page_limits(tmp_path, monkeypatch):
    _mock_openpyxl(monkeypatch)
    xlsx = _write(tmp_path, "pages.xlsx", _office_bytes("xlsx"))
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(xlsx, limits=media.ExtractionLimits(max_pages=1))
    assert caught.value.code == "page_limit"

    _mock_pptx(monkeypatch, slide_count=2)
    pptx = _write(tmp_path, "pages.pptx", _office_bytes("pptx"))
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(pptx, limits=media.ExtractionLimits(max_pages=1))
    assert caught.value.code == "page_limit"


def test_optional_imports_are_lazy():
    script = """
import builtins
import sys
optional = {'PIL', 'docx', 'openpyxl', 'pptx', 'pypdf', 'fitz', 'rapidocr_onnxruntime', 'onnxruntime', 'numpy'}
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in optional:
        raise AssertionError('eager optional import: ' + name)
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
import notistalker.media_understanding
assert not optional.intersection(sys.modules)
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_ocr_uses_only_explicit_local_model_files(tmp_path, monkeypatch):
    package = tmp_path / "rapidocr_onnxruntime"
    package.mkdir()
    module_file = package / "__init__.py"
    module_file.write_text("", encoding="utf-8")
    models = package / "models"
    models.mkdir()
    for name in ("det", "cls", "rec"):
        (models / f"{name}.onnx").write_bytes(b"local-model")

    rapidocr = types.ModuleType("rapidocr_onnxruntime")
    rapidocr.__file__ = str(module_file)
    rapidocr.__version__ = "mock-1"
    calls = []

    class RapidOCR:
        def __init__(
            self,
            det_model_path=None,
            cls_model_path=None,
            rec_model_path=None,
            intra_op_num_threads=None,
            inter_op_num_threads=None,
        ):
            calls.append((det_model_path, cls_model_path, rec_model_path))
            assert intra_op_num_threads == 1
            assert inter_op_num_threads == 1
            for value in calls[-1]:
                assert Path(value).is_file()

        def __call__(self, array):
            return [([[0, 0], [1, 0], [1, 1], [0, 1]], "Local OCR", 0.99)]

    rapidocr.RapidOCR = RapidOCR
    onnxruntime = types.ModuleType("onnxruntime")
    numpy = types.ModuleType("numpy")
    numpy.asarray = lambda image: image
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", rapidocr)
    monkeypatch.setitem(sys.modules, "onnxruntime", onnxruntime)
    monkeypatch.setitem(sys.modules, "numpy", numpy)
    runtime = media._OCRRuntime()
    image = Image.new("RGB", (2, 2), "white")
    try:
        assert runtime.recognize(image) == "Local OCR"
    finally:
        image.close()
    assert len(calls) == 1
    assert all("http" not in value for value in calls[0])


def test_ocr_missing_local_models_never_falls_back_to_download(tmp_path, monkeypatch):
    package = tmp_path / "rapidocr_onnxruntime"
    package.mkdir()
    module_file = package / "__init__.py"
    module_file.write_text("", encoding="utf-8")
    rapidocr = types.ModuleType("rapidocr_onnxruntime")
    rapidocr.__file__ = str(module_file)
    rapidocr.RapidOCR = lambda **kwargs: pytest.fail("OCR engine must not initialize without local models")
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", rapidocr)
    monkeypatch.setitem(sys.modules, "onnxruntime", types.ModuleType("onnxruntime"))
    monkeypatch.setitem(sys.modules, "numpy", types.ModuleType("numpy"))
    with pytest.raises(media.RuntimeUnavailableError) as caught:
        media._OCRRuntime()
    assert "no models are downloaded" in str(caught.value)


def test_pdf_rejects_encrypted_active_and_corrupt_inputs(tmp_path, monkeypatch):
    path = _write(tmp_path, "unsafe.pdf", b"%PDF-1.7\n%%EOF\n")
    module = types.ModuleType("pypdf")
    module.__version__ = "mock-1"

    encrypted = SimpleNamespace(is_encrypted=True, trailer={"/Root": {}}, pages=[])
    module.PdfReader = lambda *args, **kwargs: encrypted
    monkeypatch.setitem(sys.modules, "pypdf", module)
    with pytest.raises(media.UnsafeMediaError) as caught:
        media.extract_text(path)
    assert caught.value.code == "encrypted_pdf"

    active = SimpleNamespace(is_encrypted=False, trailer={"/Root": {"/OpenAction": {}}}, pages=[])
    module.PdfReader = lambda *args, **kwargs: active
    with pytest.raises(media.UnsafeMediaError) as caught:
        media.extract_text(path)
    assert caught.value.code == "unsafe_pdf_content"

    def broken_reader(*args, **kwargs):
        raise ValueError("bad xref")

    module.PdfReader = broken_reader
    with pytest.raises(media.CorruptMediaError) as caught:
        media.extract_text(path)
    assert caught.value.code == "invalid_pdf"


def test_office_media_is_bounded_by_pixel_and_entry_limits(tmp_path, monkeypatch):
    _mock_docx(monkeypatch)

    def png(width: int, height: int) -> bytes:
        def chunk(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00" + b"\xff\xff\xff" * width))
            + chunk(b"IEND", b"")
        )

    path = _write(tmp_path, "media.docx", _office_bytes(extra={"word/media/image.png": png(40, 40)}))
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_image_pixels=100))
    assert caught.value.code == "image_pixel_limit"

    path = _write(
        tmp_path,
        "entry.docx",
        _office_bytes(extra={"word/media/image.png": b"x" * 200}),
    )
    with pytest.raises(media.MediaTooLargeError) as caught:
        media.extract_text(path, limits=media.ExtractionLimits(max_office_entry_bytes=100))
    assert caught.value.code == "office_entry_too_large"


def test_timeout_and_invalid_options(tmp_path, monkeypatch):
    path = _write(tmp_path, "notes.txt", b"hello")
    ticks = iter([0.0, 2.0])
    monkeypatch.setattr(media.time, "monotonic", lambda: next(ticks))
    with pytest.raises(media.ExtractionTimeoutError) as caught:
        media.extract_text(path, timeout_seconds=1)
    assert caught.value.code == "extraction_timeout"

    with pytest.raises(ValueError):
        media.extract_text(path, timeout_seconds=0)
    with pytest.raises(TypeError):
        media.extract_text(path, enable_ocr="yes")
    with pytest.raises(ValueError):
        media.ExtractionLimits(max_pages=0)


def test_real_docx_runtime_accepts_standard_package_relationships(tmp_path):
    docx = pytest.importorskip("docx")
    path = tmp_path / "real.docx"
    document = docx.Document()
    document.add_paragraph("Deadline du an la 18:00 hom nay.")
    document.save(path)
    result = media.extract_text(path)
    assert "Deadline du an la 18:00 hom nay." in result.combined_text


def test_real_pptx_runtime_accepts_standard_printer_settings(tmp_path):
    pptx = pytest.importorskip("pptx")
    path = tmp_path / "real.pptx"
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[0])
    slide.shapes.title.text = "Deadline du an 18:00"
    presentation.save(path)
    result = media.extract_text(path)
    assert "Deadline du an 18:00" in result.combined_text
