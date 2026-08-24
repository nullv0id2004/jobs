"""Local résumé text extraction (blueprint §10). No OCR, no network, no LLM:
PDF via pdfplumber, DOCX via python-docx, txt/md passthrough. Raw bytes are
never persisted (§18.1) — this module only ever sees them in memory."""

from __future__ import annotations

import io

import docx
import pdfplumber

MAX_FILE_BYTES = 10 * 1024 * 1024  # 10MB
MAX_PDF_PAGES = 10
MIN_TEXT_CHARS = 400  # below this the file is almost certainly a scanned image

SCANNED_IMAGE_MESSAGE = (
    "We couldn't find readable text in this file — it looks like a scanned image "
    "— please upload a text-based PDF or DOCX."
)

SUPPORTED_EXTENSIONS = (".pdf", ".docx", ".txt", ".md")


class ExtractionError(Exception):
    """Extraction failure with a message safe to show the candidate."""

    def __init__(self, user_message: str):
        super().__init__(user_message)
        self.user_message = user_message


def _extension(filename: str) -> str:
    dot = filename.rfind(".")
    return filename[dot:].lower() if dot != -1 else ""


def _extract_pdf(data: bytes) -> str:
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PDF_PAGES:
                raise ExtractionError(
                    f"This PDF has {len(pdf.pages)} pages; résumés up to "
                    f"{MAX_PDF_PAGES} pages are accepted. Please upload a shorter document."
                )
            # Belt-and-braces: even if the page-count guard changes, never read past page 10.
            parts = [page.extract_text() or "" for page in pdf.pages[:MAX_PDF_PAGES]]
        return "\n".join(parts)
    except ExtractionError:
        raise
    except Exception:
        raise ExtractionError(
            "This PDF could not be read. Please upload a valid, text-based PDF or DOCX."
        )


def _extract_docx(data: bytes) -> str:
    try:
        document = docx.Document(io.BytesIO(data))
        parts = [p.text for p in document.paragraphs]
        # Tables are common in résumé layouts (skills grids, date columns).
        for table in document.tables:
            for row in table.rows:
                for cell in row.cells:
                    parts.append(cell.text)
        return "\n".join(parts)
    except Exception:
        raise ExtractionError(
            "This DOCX could not be read. Please upload a valid PDF or DOCX file."
        )


def _extract_plain(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        # Legacy exports; latin-1 never fails, so passthrough always yields text.
        return data.decode("latin-1")


def extract_text(filename: str, data: bytes) -> str:
    """Extract plain text from an uploaded résumé, entirely in memory.

    Raises ExtractionError (with .user_message) on: oversize file, PDF beyond
    10 pages, unsupported type, unreadable file, or under-400-chars output
    (the scanned-image case).
    """
    if len(data) > MAX_FILE_BYTES:
        raise ExtractionError(
            "This file is too large — the limit is 10MB. Please upload a smaller file."
        )

    ext = _extension(filename)
    if ext == ".pdf":
        text = _extract_pdf(data)
    elif ext == ".docx":
        text = _extract_docx(data)
    elif ext in (".txt", ".md"):
        text = _extract_plain(data)
    else:
        raise ExtractionError(
            f"Unsupported file type '{ext or filename}'. "
            "Please upload a PDF, DOCX, TXT or MD file."
        )

    text = text.strip()
    if len(text) < MIN_TEXT_CHARS:
        raise ExtractionError(SCANNED_IMAGE_MESSAGE)
    return text
