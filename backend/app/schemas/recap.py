from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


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
