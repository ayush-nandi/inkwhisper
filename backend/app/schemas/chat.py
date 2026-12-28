from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.core.languages import DEFAULT_LANGUAGE_CODE, normalize_language_code

ChatMessageType = Literal["chat", "recap_partial", "recap_full", "passage_question"]
PassageAction = Literal["explain", "translate", "clarify", "custom"]


class SupportedLanguageResponse(BaseModel):
    """Metadata describing a supported conversation/TTS language."""

    code: str
    english_name: str
    native_name: str
    default_tts_speaker: str | None = None
    tts_supported: bool = True
    llm_supported: bool = True


class ChatSourceReference(BaseModel):
    """Source passage reference backing an assistant response."""

    chapter_title: str | None = None
    chapter_href: str
    excerpt: str
    spine_index: int
    chunk_index: int


class PassageContextRequest(BaseModel):
    """Optional selected EPUB passage attached to a chat question."""

    text: str = Field(..., min_length=1, max_length=6000)
    action: PassageAction = "custom"
    chapter_href: str | None = Field(default=None, max_length=1024)
    cfi: str | None = Field(default=None, max_length=2048)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Selected passage must not be blank.")
        return stripped


class ChatRequest(BaseModel):
    """Reader question payload for spoiler-aware book chat & passage questions."""

    question: str = Field(..., min_length=1, max_length=2000)
    language_code: str | None = Field(default=None, max_length=16)
    passage: PassageContextRequest | None = None

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Question must not be blank.")
        return stripped

    @field_validator("language_code")
    @classmethod
    def validate_language_code(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        normalized = normalize_language_code(value)
        if not normalized:
            raise ValueError(f"Unsupported language code: {value!r}")
        return normalized


class ChatPreferencesUpdate(BaseModel):
    """Persist per-book companion response language preference."""

    response_language: str

    @field_validator("response_language")
    @classmethod
    def validate_response_language(cls, value: str) -> str:
        normalized = normalize_language_code(value)
        if not normalized:
            raise ValueError(f"Unsupported language code: {value!r}")
        return normalized


class ChatPreferencesResponse(BaseModel):
    """Persisted per-book companion language preferences."""

    book_id: UUID
    conversation_id: UUID
    book_language: str
    response_language: str


class ChatMessageResponse(BaseModel):
    """Single persisted message returned in unified companion history or replies."""

    id: UUID
    role: Literal["user", "assistant"]
    message_type: ChatMessageType = "chat"
    language_code: str | None = None
    content: str
    metadata: dict[str, Any] | None = None
    sources: list[ChatSourceReference] = Field(default_factory=list)
    boundary_chapter_href: str | None = None
    boundary_progress_percent: float | None = None
    boundary_is_completed: bool = False
    created_at: datetime


class ChatResponse(BaseModel):
    """Response returned by POST /api/v1/books/{book_id}/chat."""

    book_id: UUID
    conversation_id: UUID
    user_message: ChatMessageResponse
    assistant_message: ChatMessageResponse
    is_completed: bool
    boundary_cfi: str
    boundary_chapter_href: str | None = None
    boundary_progress_percent: float
    response_language: str = DEFAULT_LANGUAGE_CODE
    retrieval_mode: str
    passages_used: int
    history_messages_used: int


class ChatHistoryResponse(BaseModel):
    """Persisted conversation history and current companion status for a book."""

    book_id: UUID
    conversation_id: UUID | None = None
    messages: list[ChatMessageResponse] = Field(default_factory=list)
    is_completed: bool
    has_progress: bool
    book_language: str = DEFAULT_LANGUAGE_CODE
    response_language: str = DEFAULT_LANGUAGE_CODE
    retrieval_mode: str
    index_status: str
    chunk_count: int


class ChatClearResponse(BaseModel):
    """Result of clearing persisted chat history for a book."""

    book_id: UUID
    deleted_messages: int


class BookIndexResponse(BaseModel):
    """Status returned by explicit book indexing endpoint."""

    book_id: UUID
    status: str
    retrieval_mode: str
    embedding_model: str | None = None
    chunk_count: int
    error_message: str | None = None
    indexed_at: datetime | None = None
