from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class RecapResponse(BaseModel):
    """Generated spoiler-free recap and the reading position it covers."""

    book_id: UUID
    title: str
    recap: str
    cfi: str
    chapter_href: str
    progress_percent: float
    chunk_count: int
    characters_processed: int
    generated_at: datetime


class RecapAudioRequest(BaseModel):
    """Request payload for synthesizing an already-generated recap into audio."""

    text: str = Field(..., min_length=1, max_length=20000)
    cfi: str | None = Field(default=None, max_length=2048)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Recap text must not be blank.")
        return stripped

    @field_validator("cfi")
    @classmethod
    def normalize_cfi(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class FullBookRecapResponse(BaseModel):
    """Structured full-book recap generated after completing a book."""

    book_id: UUID
    title: str
    overall_story: str
    major_events: list[str]
    character_development: str
    themes: list[str]
    ending: str
    narration_text: str
    chapters_included: int
    chunk_count: int
    characters_processed: int
    cached: bool
    generated_at: datetime


class FullBookRecapAudioResponse(BaseModel):
    """Short-lived playback URL for a cached or freshly synthesized full-book WAV recap."""

    book_id: UUID
    audio_url: str
    content_type: str = "audio/wav"
    expires_in: int | None = None
    expires_at: datetime | None = None
    cached: bool
    size_bytes: int | None = None
