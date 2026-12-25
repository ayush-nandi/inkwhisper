from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.models.book import Book


class BookResponse(BaseModel):
    """Public book representation without filesystem paths."""

    id: UUID
    title: str
    author: str | None
    original_filename: str
    cover_url: str | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_book(cls, book: Book, api_v1_prefix: str) -> "BookResponse":
        cover_url = (
            f"{api_v1_prefix}/books/{book.id}/cover" if book.cover_path else None
        )
        return cls(
            id=book.id,
            title=book.title,
            author=book.author,
            original_filename=book.original_filename,
            cover_url=cover_url,
            created_at=book.created_at,
            updated_at=book.updated_at,
        )
