import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class BookIndexStatus(Base):
    """Tracks indexing state and retrieval configuration for a stored EPUB book."""

    __tablename__ = "book_index_status"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'ready', 'failed')",
            name="ck_book_index_status_valid",
        ),
        CheckConstraint(
            "chunk_count >= 0",
            name="ck_book_index_chunk_count_non_negative",
        ),
    )

    book_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("books.id", ondelete="CASCADE"),
        primary_key=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retrieval_mode: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="lexical",
    )
    embedding_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    indexed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class BookChunk(Base):
    """Ordered readable text chunk from an EPUB spine item with chapter char boundaries."""

    __tablename__ = "book_chunks"
    __table_args__ = (
        UniqueConstraint("book_id", "chunk_index", name="uq_book_chunks_book_chunk_idx"),
        CheckConstraint("chunk_index >= 0", name="ck_book_chunks_chunk_index_nn"),
        CheckConstraint("spine_index >= 0", name="ck_book_chunks_spine_index_nn"),
        CheckConstraint("char_start >= 0", name="ck_book_chunks_char_start_nn"),
        CheckConstraint("char_end >= char_start", name="ck_book_chunks_char_range"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    book_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("books.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    spine_index: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    chapter_href: Mapped[str] = mapped_column(String(1024), nullable=False)
    chapter_title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class ChatConversation(Base):
    """Persistent chat thread for a book (single-user milestone: unique per book)."""

    __tablename__ = "chat_conversations"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    book_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("books.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    response_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ChatMessage(Base):
    """Single persisted chat turn with exact reading-boundary metadata for spoiler safety."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        CheckConstraint(
            "role IN ('user', 'assistant')",
            name="ck_chat_messages_role_valid",
        ),
        CheckConstraint(
            "message_type IN ('chat', 'recap_partial', 'recap_full', 'passage_question')",
            name="ck_chat_messages_type_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    book_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("books.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    message_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="chat",
        server_default="chat",
    )
    language_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    sources_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    boundary_cfi: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    boundary_spine_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    boundary_char_offset: Mapped[int | None] = mapped_column(Integer, nullable=True)
    boundary_progress_percent: Mapped[float | None] = mapped_column(Float, nullable=True)
    boundary_is_completed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )
