"""Add multilingual fields and unified companion message types.

Revision ID: 0006_multilingual_companion
Revises: 0005_add_books_owner_id
Create Date: 2026-12-28 12:15:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006_multilingual_companion"
down_revision: str | Sequence[str] | None = "0005_add_books_owner_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("books", sa.Column("detected_language", sa.String(length=16), nullable=True))
    op.add_column("books", sa.Column("language", sa.String(length=16), nullable=True))
    op.add_column(
        "books",
        sa.Column("language_detection_source", sa.String(length=32), nullable=True),
    )

    op.add_column(
        "chat_conversations",
        sa.Column("response_language", sa.String(length=16), nullable=True),
    )

    op.add_column(
        "chat_messages",
        sa.Column(
            "message_type",
            sa.String(length=32),
            nullable=False,
            server_default="chat",
        ),
    )
    op.add_column(
        "chat_messages",
        sa.Column("language_code", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "chat_messages",
        sa.Column("metadata_json", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "ck_chat_messages_type_valid",
        "chat_messages",
        "message_type IN ('chat', 'recap_partial', 'recap_full', 'passage_question')",
    )
    op.create_index(
        op.f("ix_chat_messages_message_type"),
        "chat_messages",
        ["message_type"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_chat_messages_message_type"), table_name="chat_messages")
    op.drop_constraint("ck_chat_messages_type_valid", "chat_messages", type_="check")
    op.drop_column("chat_messages", "metadata_json")
    op.drop_column("chat_messages", "language_code")
    op.drop_column("chat_messages", "message_type")
    op.drop_column("chat_conversations", "response_language")
    op.drop_column("books", "language_detection_source")
    op.drop_column("books", "language")
    op.drop_column("books", "detected_language")
