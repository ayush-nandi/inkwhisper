from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.models.reading_progress import ReadingProgress


class ReadingProgressUpdate(BaseModel):
    """Payload for saving or updating a book's reading position."""

    cfi: str = Field(..., min_length=1, max_length=2048)
    chapter_href: str | None = Field(default=None, max_length=1024)
    progress_percent: float = Field(..., ge=0.0, le=100.0, allow_inf_nan=False)

    @field_validator("cfi")
    @classmethod
    def validate_cfi(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("cfi must not be blank.")
        return stripped

    @field_validator("chapter_href")
    @classmethod
    def normalize_chapter_href(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class ReadingProgressResponse(BaseModel):
    """Reading progress response; has_progress is False when nothing is saved yet."""

    book_id: UUID
    has_progress: bool
    cfi: str | None
    chapter_href: str | None
    progress_percent: float
    updated_at: datetime | None

    @classmethod
    def empty(cls, book_id: UUID) -> "ReadingProgressResponse":
        return cls(
            book_id=book_id,
            has_progress=False,
            cfi=None,
            chapter_href=None,
            progress_percent=0.0,
            updated_at=None,
        )

    @classmethod
    def from_model(cls, progress: ReadingProgress) -> "ReadingProgressResponse":
        return cls(
            book_id=progress.book_id,
            has_progress=True,
            cfi=progress.cfi,
            chapter_href=progress.chapter_href,
            progress_percent=progress.progress_percent,
            updated_at=progress.updated_at,
        )
