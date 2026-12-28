"""Shared format-aware document extraction adapter for EPUB and PDF books.

Allows recaps, Book Companion chat, retrieval indexing, and Podcast Studio to
share a single AI pipeline without duplicating generation logic or weakening
EPUB CFI / PDF page spoiler boundaries.
"""

from __future__ import annotations

from app.models.book import Book
from app.services.epub_text import (
    ExtractedEpubText,
    ExtractedFullBookText,
    IndexedChapter,
    ReadingBoundary,
    extract_full_book_text,
    extract_indexed_chapters,
    extract_text_up_to_cfi,
    resolve_reading_boundary,
)
from app.services.pdf import (
    PdfNoTextError,
    extract_pdf_full_text,
    extract_pdf_pages,
    extract_pdf_text_up_to_page,
    resolve_pdf_reading_boundary,
)


def is_pdf_book(book: Book) -> bool:
    return (book.format or "epub").strip().lower() == "pdf"


def extract_document_indexed_chapters(
    book: Book,
    file_bytes: bytes,
) -> list[IndexedChapter]:
    if is_pdf_book(book):
        pages, _ = extract_pdf_pages(file_bytes)
        if not pages:
            raise PdfNoTextError()
        return pages
    return extract_indexed_chapters(file_bytes)


def extract_document_full_text(
    book: Book,
    file_bytes: bytes,
) -> ExtractedFullBookText:
    if is_pdf_book(book):
        return extract_pdf_full_text(file_bytes)
    return extract_full_book_text(file_bytes)


def extract_document_text_up_to_location(
    book: Book,
    file_bytes: bytes,
    location_ref: str,
) -> ExtractedEpubText:
    if is_pdf_book(book):
        return extract_pdf_text_up_to_page(file_bytes, location_ref)
    return extract_text_up_to_cfi(file_bytes, location_ref)


def resolve_document_reading_boundary(
    book: Book,
    file_bytes: bytes,
    location_ref: str,
) -> ReadingBoundary:
    if is_pdf_book(book):
        return resolve_pdf_reading_boundary(file_bytes, location_ref)
    return resolve_reading_boundary(file_bytes, location_ref)
