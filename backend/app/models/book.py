import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Integer, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Book(Base):
    """Stored EPUB or PDF book metadata and relative private storage paths."""

    __tablename__ = "books"
    __table_args__ = (
        CheckConstraint("format IN ('epub', 'pdf')", name="ck_books_format_valid"),
        CheckConstraint(
            "page_count IS NULL OR page_count > 0",
            name="ck_books_page_count_positive",
        ),
        CheckConstraint(
            "extraction_status IN ('ready', 'no_text', 'failed')",
            name="ck_books_extraction_status_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    author: Mapped[str | None] = mapped_column(String(500), nullable=True)
    format: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="epub",
        server_default="epub",
    )
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        index=True,
    )
    extraction_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="ready",
        server_default="ready",
    )
    extraction_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_file_path: Mapped[str] = mapped_column(String(500), nullable=False)
    cover_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    detected_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    language_detection_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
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
