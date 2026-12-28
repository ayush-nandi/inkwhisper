"""Add format, page_count, content_hash, and extraction status columns to books.

Revision ID: 0009_pdf_support
Revises: 0008_podcast_draft_generation
Create Date: 2026-12-28 23:54:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_pdf_support"
down_revision: str | Sequence[str] | None = "0008_podcast_draft_generation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "books",
        sa.Column(
            "format",
            sa.String(length=16),
            nullable=False,
            server_default="epub",
        ),
    )
    op.add_column(
        "books",
        sa.Column("page_count", sa.Integer(), nullable=True),
    )
    op.add_column(
        "books",
        sa.Column("content_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "books",
        sa.Column(
            "extraction_status",
            sa.String(length=24),
            nullable=False,
            server_default="ready",
        ),
    )
    op.add_column(
        "books",
        sa.Column("extraction_error", sa.String(length=500), nullable=True),
    )
    op.create_index("ix_books_content_hash", "books", ["content_hash"])
    op.create_check_constraint(
        "ck_books_format_valid",
        "books",
        "format IN ('epub', 'pdf')",
    )
    op.create_check_constraint(
        "ck_books_page_count_positive",
        "books",
        "page_count IS NULL OR page_count > 0",
    )
    op.create_check_constraint(
        "ck_books_extraction_status_valid",
        "books",
        "extraction_status IN ('ready', 'no_text', 'failed')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_books_extraction_status_valid", "books", type_="check")
    op.drop_constraint("ck_books_page_count_positive", "books", type_="check")
    op.drop_constraint("ck_books_format_valid", "books", type_="check")
    op.drop_index("ix_books_content_hash", table_name="books")
    op.drop_column("books", "extraction_error")
    op.drop_column("books", "extraction_status")
    op.drop_column("books", "content_hash")
    op.drop_column("books", "page_count")
    op.drop_column("books", "format")
