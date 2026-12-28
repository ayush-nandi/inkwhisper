from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, field_validator

from app.core.languages import DEFAULT_LANGUAGE_CODE, normalize_language_code
from app.models.book import Book

BookFormat = Literal["epub", "pdf"]
ExtractionStatus = Literal["ready", "no_text", "failed"]


class BookLanguageUpdate(BaseModel):
    """Update the original language stored for a book."""

    language: str

    @field_validator("language")
    @classmethod
    def validate_language(cls, value: str) -> str:
        normalized = normalize_language_code(value)
        if not normalized:
            raise ValueError(f"Unsupported language code: {value!r}")
        return normalized


class BookResponse(BaseModel):
    """Public book representation without filesystem paths."""

    id: UUID
    title: str
    author: str | None
    format: BookFormat = "epub"
    page_count: int | None = None
    extraction_status: ExtractionStatus = "ready"
    extraction_error: str | None = None
    original_filename: str
    cover_url: str | None
    detected_language: str | None = None
    language: str = DEFAULT_LANGUAGE_CODE
    language_detection_source: str | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_book(
        cls,
        book: Book,
        api_v1_prefix: str,
        *,
        cover_url_override: str | None = None,
        use_override: bool = False,
    ) -> "BookResponse":
        if use_override:
            cover_url = cover_url_override
        else:
            cover_url = (
                f"{api_v1_prefix}/books/{book.id}/cover" if book.cover_path else None
            )
        effective_language = book.language or book.detected_language or DEFAULT_LANGUAGE_CODE
        book_format = book.format if book.format in ("epub", "pdf") else "epub"
        ext_status = (
            book.extraction_status
            if book.extraction_status in ("ready", "no_text", "failed")
            else "ready"
        )
        return cls(
            id=book.id,
            title=book.title,
            author=book.author,
            format=book_format,  # type: ignore[arg-type]
            page_count=book.page_count,
            extraction_status=ext_status,  # type: ignore[arg-type]
            extraction_error=book.extraction_error,
            original_filename=book.original_filename,
            cover_url=cover_url,
            detected_language=book.detected_language,
            language=effective_language,
            language_detection_source=book.language_detection_source,
            created_at=book.created_at,
            updated_at=book.updated_at,
        )
