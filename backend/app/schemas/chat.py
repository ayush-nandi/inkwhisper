from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class ChatSourceReference(BaseModel):
    """Source passage reference backing an assistant response."""

    chapter_title: str | None = None
    chapter_href: str
    excerpt: str
    spine_index: int
    chunk_index: int


class ChatRequest(BaseModel):
    """Reader question payload for spoiler-aware book chat."""

    question: str = Field(..., min_length=1, max_length=2000)

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Question must not be blank.")
        return stripped


class ChatMessageResponse(BaseModel):
    """Single persisted message returned in chat history or chat replies."""

    id: UUID
    role: Literal["user", "assistant"]
    content: str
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
    retrieval_mode: str
    passages_used: int
    history_messages_used: int


class ChatHistoryResponse(BaseModel):
    """Persisted conversation history and current chat status for a book."""

    book_id: UUID
    conversation_id: UUID | None = None
    messages: list[ChatMessageResponse] = Field(default_factory=list)
    is_completed: bool
    has_progress: bool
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
