"""Native PDF validation, metadata parsing, and page-aware text extraction.

Supports normal text-based PDFs using `pypdf` (no OCR, no paid APIs).
Scanned/image-only PDFs are detected cleanly and raise `PdfNoTextError` so the
file can still be viewed natively in PDF.js while AI features report a clear,
controlled message.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError, PdfStreamError

from app.core.languages import detect_language_from_text
from app.services.epub_text import (
    CfiResolutionError,
    ExtractedEpubText,
    ExtractedFullBookText,
    IndexedChapter,
    ReadingBoundary,
)

logger = logging.getLogger(__name__)

MAX_PDF_TEXT_LENGTH = 500
_PDF_MAGIC_PREFIX = b"%PDF-"
_PDF_LOCATION_RE = re.compile(r"^pdf:page:([1-9][0-9]*)$")

NO_TEXT_PDF_MESSAGE = (
    "This PDF appears to be scanned or image-only and contains no extractable text. "
    "You can read it natively, but AI features (recaps, chat, and podcasts) require "
    "text-based PDFs — OCR is not supported yet."
)


class InvalidPdfError(Exception):
    """Raised when an uploaded PDF is empty, corrupt, encrypted, or exceeds limits."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class PdfNoTextError(CfiResolutionError):
    """Raised when a valid PDF contains no extractable text (scanned/image-only)."""

    def __init__(self, message: str = NO_TEXT_PDF_MESSAGE) -> None:
        super().__init__(message)


@dataclass(frozen=True)
class PdfMetadata:
    title: str
    author: str | None
    page_count: int
    content_hash: str
    detected_language: str
    language_detection_source: str
    extraction_status: str  # "ready" | "no_text"
    extraction_error: str | None = None


def sanitize_pdf_filename(filename: str | None) -> str:
    if not filename:
        raise InvalidPdfError("Missing filename for uploaded PDF.")
    cleaned = Path(filename.replace("\\", "/")).name.strip()
    if not cleaned or not cleaned.lower().endswith(".pdf"):
        raise InvalidPdfError("Only .epub and .pdf files are supported.")
    if len(cleaned) > 255:
        cleaned = f"{cleaned[:-4][:251]}.pdf"
    return cleaned


def format_pdf_location_ref(page_number: int) -> str:
    if page_number < 1:
        raise ValueError("page_number must be >= 1")
    return f"pdf:page:{page_number}"


def parse_pdf_location_ref(raw_ref: str) -> int:
    """Parse `pdf:page:{N}` into a validated 1-based page number."""
    match = _PDF_LOCATION_RE.match((raw_ref or "").strip())
    if not match:
        raise CfiResolutionError(
            "Saved PDF reading location is invalid. Expected 'pdf:page:<number>'."
        )
    return int(match.group(1))


def compute_pdf_content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _clean_meta_text(value: object) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    collapsed = " ".join(raw.split())
    return collapsed[:MAX_PDF_TEXT_LENGTH] if collapsed else None


def normalize_pdf_page_text(raw: str) -> str:
    """Normalize PDF page whitespace while keeping meaningful paragraph breaks."""
    if not raw:
        return ""
    text = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    # Merge soft line-break hyphenation common in typeset PDFs (`exam-\nple` -> `example`).
    text = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", text)
    # Collapse single wrapped lines inside paragraphs while keeping blank-line paragraph splits.
    paragraphs: list[str] = []
    for block in re.split(r"\n{2,}", text):
        cleaned = " ".join(block.split())
        if cleaned:
            paragraphs.append(cleaned)
    return "\n\n".join(paragraphs)


def _open_pdf_reader(data: bytes, *, max_pages: int | None = None) -> PdfReader:
    if not data:
        raise InvalidPdfError("Uploaded PDF file is empty.")
    if not data.lstrip()[:1024].startswith(_PDF_MAGIC_PREFIX):
        raise InvalidPdfError("Uploaded file is not a valid PDF document.")
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
    except (PdfReadError, PdfStreamError, ValueError, TypeError, OSError) as exc:
        raise InvalidPdfError("Could not read PDF file — it may be corrupted.") from exc

    if reader.is_encrypted:
        # Attempt empty-password decryption (some PDFs set owner restrictions only).
        try:
            decrypted = reader.decrypt("")
        except Exception as exc:
            raise InvalidPdfError(
                "Password-protected PDFs are not supported yet.",
                status_code=422,
            ) from exc
        if not decrypted:
            raise InvalidPdfError(
                "Password-protected PDFs are not supported yet.",
                status_code=422,
            )

    try:
        num_pages = len(reader.pages)
    except Exception as exc:
        raise InvalidPdfError("Could not inspect PDF pages — file may be corrupted.") from exc

    if num_pages <= 0:
        raise InvalidPdfError("Uploaded PDF contains no pages.")
    if max_pages is not None and num_pages > max_pages:
        raise InvalidPdfError(
            f"PDF exceeds the maximum allowed page limit ({num_pages} pages, limit is {max_pages}).",
            status_code=413,
        )
    return reader


def parse_and_validate_pdf(
    data: bytes,
    original_filename: str,
    *,
    max_pages: int = 1200,
) -> PdfMetadata:
    """Validate PDF bytes, extract metadata, detect language, and probe extractable text."""
    reader = _open_pdf_reader(data, max_pages=max_pages)
    page_count = len(reader.pages)
    content_hash = compute_pdf_content_hash(data)

    meta = reader.metadata
    raw_title = _clean_meta_text(getattr(meta, "title", None)) if meta else None
    raw_author = _clean_meta_text(getattr(meta, "author", None)) if meta else None
    fallback_title = _clean_meta_text(Path(original_filename).stem) or "Untitled PDF"
    resolved_title = raw_title or fallback_title

    # Sample early pages for language detection and fast text-presence check.
    sample_parts: list[str] = []
    collected = 0
    found_any_text = False
    for idx in range(page_count):
        if collected >= 12000 and found_any_text:
            break
        try:
            page_raw = reader.pages[idx].extract_text() or ""
        except Exception as exc:
            logger.warning(
                "PDF text extraction failed on page %d during validation (%s)",
                idx + 1,
                type(exc).__name__,
            )
            continue
        cleaned = normalize_pdf_page_text(page_raw)
        if not cleaned:
            continue
        found_any_text = True
        if collected < 12000:
            snippet = cleaned[: 12000 - collected]
            sample_parts.append(snippet)
            collected += len(snippet)

    detection = detect_language_from_text(
        f"{resolved_title}\n" + "\n".join(sample_parts),
        metadata_language=None,
    )

    if not found_any_text:
        logger.info(
            "Uploaded PDF contains no extractable text (pages=%d)",
            page_count,
        )
        return PdfMetadata(
            title=resolved_title,
            author=raw_author,
            page_count=page_count,
            content_hash=content_hash,
            detected_language=detection.language_code,
            language_detection_source=detection.source,
            extraction_status="no_text",
            extraction_error=NO_TEXT_PDF_MESSAGE,
        )

    return PdfMetadata(
        title=resolved_title,
        author=raw_author,
        page_count=page_count,
        content_hash=content_hash,
        detected_language=detection.language_code,
        language_detection_source=detection.source,
        extraction_status="ready",
        extraction_error=None,
    )


def extract_pdf_pages(
    pdf_bytes: bytes,
    *,
    up_to_page: int | None = None,
    max_pages: int | None = None,
) -> tuple[list[IndexedChapter], int]:
    """Extract normalized text page-by-page preserving original 1-based page numbers.

    Returns `(readable_pages_as_indexed_chapters, total_page_count)`.
    Empty or image-only pages are skipped safely without crashing.
    """
    try:
        reader = _open_pdf_reader(pdf_bytes, max_pages=max_pages)
    except InvalidPdfError as exc:
        raise CfiResolutionError(exc.message) from exc

    total_pages = len(reader.pages)
    if up_to_page is not None:
        if up_to_page < 1 or up_to_page > total_pages:
            raise CfiResolutionError(
                f"Saved PDF page {up_to_page} is out of range (1–{total_pages})."
            )
        end_idx = up_to_page
    else:
        end_idx = total_pages

    pages: list[IndexedChapter] = []
    skipped_empty = 0
    for idx in range(end_idx):
        page_num = idx + 1
        try:
            raw_text = reader.pages[idx].extract_text() or ""
        except Exception as exc:
            logger.warning(
                "Skipping unreadable PDF page %d (%s)",
                page_num,
                type(exc).__name__,
            )
            skipped_empty += 1
            continue
        normalized = normalize_pdf_page_text(raw_text)
        if not normalized:
            skipped_empty += 1
            continue
        pages.append(
            IndexedChapter(
                spine_index=idx,
                chapter_href=format_pdf_location_ref(page_num),
                chapter_title=f"Page {page_num}",
                text=normalized,
            )
        )

    logger.info(
        "PDF extraction complete (pages_scanned=%d, total_pages=%d, readable=%d, empty_or_skipped=%d)",
        end_idx,
        total_pages,
        len(pages),
        skipped_empty,
    )
    return pages, total_pages


def extract_pdf_full_text(pdf_bytes: bytes, *, max_pages: int | None = None) -> ExtractedFullBookText:
    """Extract all readable text across every PDF page in reading order."""
    pages, total_pages = extract_pdf_pages(pdf_bytes, max_pages=max_pages)
    if not pages:
        raise PdfNoTextError()
    combined = "\n\n".join(f"[Page {p.spine_index + 1}]\n{p.text}" for p in pages)
    return ExtractedFullBookText(
        text=combined,
        chapters_included=len(pages),
        characters_extracted=len(combined),
    )


def extract_pdf_text_up_to_page(
    pdf_bytes: bytes,
    location_ref: str,
    *,
    max_pages: int | None = None,
) -> ExtractedEpubText:
    """Strictly extract readable PDF text from pages 1..N (spoiler-safe)."""
    page_number = parse_pdf_location_ref(location_ref)
    pages, _ = extract_pdf_pages(
        pdf_bytes,
        up_to_page=page_number,
        max_pages=max_pages,
    )
    combined = "\n\n".join(f"[Page {p.spine_index + 1}]\n{p.text}" for p in pages)
    return ExtractedEpubText(
        text=combined,
        chapter_href=format_pdf_location_ref(page_number),
        cfi=format_pdf_location_ref(page_number),
        chapters_included=len(pages),
        characters_extracted=len(combined),
    )


def resolve_pdf_reading_boundary(
    pdf_bytes: bytes,
    location_ref: str,
    *,
    max_pages: int | None = None,
) -> ReadingBoundary:
    """Resolve `pdf:page:{N}` into a ReadingBoundary compatible with `retrieval.py`."""
    page_number = parse_pdf_location_ref(location_ref)
    try:
        reader = _open_pdf_reader(pdf_bytes, max_pages=max_pages)
    except InvalidPdfError as exc:
        raise CfiResolutionError(exc.message) from exc

    total_pages = len(reader.pages)
    if page_number < 1 or page_number > total_pages:
        raise CfiResolutionError(
            f"Saved PDF page {page_number} is out of range (1–{total_pages})."
        )

    try:
        raw_page = reader.pages[page_number - 1].extract_text() or ""
    except Exception as exc:
        logger.warning(
            "PDF boundary page %d extraction failed (%s)",
            page_number,
            type(exc).__name__,
        )
        raw_page = ""
    page_text = normalize_pdf_page_text(raw_page)
    ref = format_pdf_location_ref(page_number)
    return ReadingBoundary(
        cfi=ref,
        spine_index=page_number - 1,
        chapter_href=ref,
        char_offset=len(page_text),
        prefix_text=page_text,
    )
