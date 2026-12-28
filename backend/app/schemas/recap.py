from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.core.languages import DEFAULT_LANGUAGE_CODE, normalize_language_code


def _validate_optional_lang(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    normalized = normalize_language_code(value)
    if not normalized:
        raise ValueError(f"Unsupported language code: {value!r}")
    return normalized


class RecapRequest(BaseModel):
    """Optional request body for recap generation specifying target response language."""

    language_code: str | None = Field(default=None, max_length=16)

    @field_validator("language_code")
    @classmethod
    def validate_language_code(cls, value: str | None) -> str | None:
        return _validate_optional_lang(value)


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
    language_code: str = DEFAULT_LANGUAGE_CODE
    message_id: UUID | None = None
    generated_at: datetime


class RecapAudioRequest(BaseModel):
    """Request payload for synthesizing an already-generated recap into audio."""

    text: str = Field(..., min_length=1, max_length=20000)
    cfi: str | None = Field(default=None, max_length=2048)
    language_code: str | None = Field(default=None, max_length=16)
    message_id: UUID | None = None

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

    @field_validator("language_code")
    @classmethod
    def validate_language_code(cls, value: str | None) -> str | None:
        return _validate_optional_lang(value)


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
    language_code: str = DEFAULT_LANGUAGE_CODE
    message_id: UUID | None = None
    generated_at: datetime


class FullBookRecapAudioResponse(BaseModel):
    """Short-lived playback URL for a cached or freshly synthesized full-book WAV recap."""

    book_id: UUID
    audio_url: str
    content_type: str = "audio/wav"
    language_code: str = DEFAULT_LANGUAGE_CODE
    speaker: str | None = None
    expires_in: int | None = None
    expires_at: datetime | None = None
    cached: bool
    size_bytes: int | None = None
