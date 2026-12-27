"""Add non-nullable owner_id column to books table.

Revision ID: 0005_add_books_owner_id
Revises: 0004_chat_and_index
Create Date: 2026-12-27 20:38:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_add_books_owner_id"
down_revision: str | Sequence[str] | None = "0004_chat_and_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "books",
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
    )
    op.create_index(
        op.f("ix_books_owner_id"),
        "books",
        ["owner_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_books_owner_id"), table_name="books")
    op.drop_column("books", "owner_id")
