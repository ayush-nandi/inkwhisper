"""Create reading_progress table.

Revision ID: 0003_create_reading_progress_table
Revises: 0002_create_books_table
Create Date: 2026-12-25 14:54:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_reading_progress"
down_revision: str | Sequence[str] | None = "0002_create_books_table"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reading_progress",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("book_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("cfi", sa.String(length=2048), nullable=False),
        sa.Column("chapter_href", sa.String(length=1024), nullable=True),
        sa.Column("progress_percent", sa.Float(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "progress_percent >= 0 AND progress_percent <= 100",
            name="ck_reading_progress_percent_range",
        ),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("book_id"),
    )
    op.create_index(
        op.f("ix_reading_progress_book_id"),
        "reading_progress",
        ["book_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_reading_progress_book_id"), table_name="reading_progress")
    op.drop_table("reading_progress")
