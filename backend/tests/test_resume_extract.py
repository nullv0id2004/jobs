"""Unit tests for app.resume.extract — real tiny PDFs/DOCX built in-test,
no network, no DB."""

from __future__ import annotations

import io

import docx as docx_lib
import pytest
from fpdf import FPDF

from app.resume.extract import (
    MAX_FILE_BYTES,
    ExtractionError,
    extract_text,
)

# ASCII-only body (fpdf2 core fonts are latin-1); comfortably over 400 chars.
RESUME_BODY = (
    "Senior Machine Learning Engineer with nine years of experience building "
    "and deploying computer vision and NLP systems at scale. Led a team of "
    "five engineers delivering real-time inference services in Python and "
    "PyTorch, with model distillation cutting serving cost by forty percent. "
    "Designed feature stores and evaluation harnesses used across the "
    "organisation. Comfortable across the stack: data pipelines, training "
    "infrastructure, deployment, monitoring, and incident response. Based in "
    "Bengaluru, India, and open to remote roles across APAC time zones."
)


def _pdf_bytes(pages: list[str]) -> bytes:
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    for page_text in pages:
        pdf.add_page()
        if page_text:
            pdf.multi_cell(0, 8, page_text)
    return bytes(pdf.output())


def _docx_bytes(paragraphs: list[str], table_cells: list[list[str]] | None = None) -> bytes:
    document = docx_lib.Document()
    for para in paragraphs:
        document.add_paragraph(para)
    if table_cells:
        table = document.add_table(rows=len(table_cells), cols=len(table_cells[0]))
        for r, row in enumerate(table_cells):
            for c, value in enumerate(row):
                table.rows[r].cells[c].text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


class TestPdfExtraction:
    def test_real_pdf_roundtrip(self):
        data = _pdf_bytes([RESUME_BODY])
        text = extract_text("resume.pdf", data)
        assert "Machine Learning Engineer" in text
        assert "Bengaluru" in text
        assert len(text) >= 400

    def test_near_empty_pdf_triggers_scanned_guidance(self):
        # A page with almost no extractable text: the scanned-image case.
        data = _pdf_bytes(["scan"])
        with pytest.raises(ExtractionError) as exc:
            extract_text("scan.pdf", data)
        assert "looks like a scanned image" in exc.value.user_message
        assert "text-based PDF or DOCX" in exc.value.user_message

    def test_pdf_over_ten_pages_rejected(self):
        data = _pdf_bytes([RESUME_BODY] * 11)
        with pytest.raises(ExtractionError) as exc:
            extract_text("long.pdf", data)
        assert "10" in exc.value.user_message
        assert "page" in exc.value.user_message.lower()

    def test_pdf_exactly_ten_pages_accepted(self):
        data = _pdf_bytes([RESUME_BODY] * 10)
        text = extract_text("ten.pdf", data)
        assert "Machine Learning Engineer" in text

    def test_corrupt_pdf_is_user_facing_error(self):
        with pytest.raises(ExtractionError) as exc:
            extract_text("bad.pdf", b"%PDF-1.4 not really a pdf at all")
        assert exc.value.user_message  # readable message, not a raw traceback


class TestDocxExtraction:
    def test_docx_paragraphs_and_tables(self):
        data = _docx_bytes(
            paragraphs=[RESUME_BODY, "Additional summary paragraph."],
            table_cells=[["Skills", "Python, PyTorch"], ["Location", "Bengaluru"]],
        )
        text = extract_text("resume.docx", data)
        assert "Machine Learning Engineer" in text  # from paragraphs
        assert "Python, PyTorch" in text  # from table cells
        assert "Location" in text

    def test_corrupt_docx_is_user_facing_error(self):
        with pytest.raises(ExtractionError) as exc:
            extract_text("bad.docx", b"not a zip archive")
        assert exc.value.user_message


class TestPlainTextExtraction:
    def test_txt_passthrough(self):
        text = extract_text("resume.txt", RESUME_BODY.encode("utf-8"))
        assert text == RESUME_BODY

    def test_md_passthrough(self):
        body = "# Resume\n\n" + RESUME_BODY
        assert extract_text("resume.md", body.encode("utf-8")) == body

    def test_short_txt_triggers_scanned_guidance(self):
        with pytest.raises(ExtractionError) as exc:
            extract_text("tiny.txt", b"too short to be a resume")
        assert "looks like a scanned image" in exc.value.user_message

    def test_non_utf8_txt_still_decodes(self):
        body = (RESUME_BODY + " Caf\xe9 experience.").encode("latin-1")
        assert "Caf\xe9" in extract_text("resume.txt", body)


class TestGuards:
    def test_oversize_file_rejected_before_parsing(self):
        data = b"x" * (MAX_FILE_BYTES + 1)
        with pytest.raises(ExtractionError) as exc:
            extract_text("huge.pdf", data)
        assert "too large" in exc.value.user_message
        assert "10MB" in exc.value.user_message

    def test_unsupported_extension_rejected(self):
        with pytest.raises(ExtractionError) as exc:
            extract_text("resume.png", b"\x89PNG....")
        assert ".png" in exc.value.user_message
        assert "PDF" in exc.value.user_message

    def test_no_extension_rejected(self):
        with pytest.raises(ExtractionError):
            extract_text("resume", RESUME_BODY.encode())

    def test_error_message_attribute_matches_str(self):
        with pytest.raises(ExtractionError) as exc:
            extract_text("resume.png", b"")
        assert str(exc.value) == exc.value.user_message
