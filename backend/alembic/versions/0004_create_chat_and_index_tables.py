"""Create book indexing and interactive chat tables.

Revision ID: 0004_create_chat_and_index_tables
Revises: 0003_reading_progress
Create Date: 2026-12-27 17:45:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_chat_and_index"
down_revision: str | Sequence[str] | None = "0003_reading_progress"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "book_index_status",
        sa.Column("book_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("retrieval_mode", sa.String(length=32), nullable=False),
        sa.Column("embedding_model", sa.String(length=128), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'ready', 'failed')",
            name="ck_book_index_status_valid",
        ),
        sa.CheckConstraint(
            "chunk_count >= 0",
            name="ck_book_index_chunk_count_non_negative",
        ),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("book_id"),
    )

    op.create_table(
        "book_chunks",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("book_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("spine_index", sa.Integer(), nullable=False),
        sa.Column("chapter_href", sa.String(length=1024), nullable=False),
        sa.Column("chapter_title", sa.String(length=500), nullable=True),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("chunk_index >= 0", name="ck_book_chunks_chunk_index_nn"),
        sa.CheckConstraint("spine_index >= 0", name="ck_book_chunks_spine_index_nn"),
        sa.CheckConstraint("char_start >= 0", name="ck_book_chunks_char_start_nn"),
        sa.CheckConstraint("char_end >= char_start", name="ck_book_chunks_char_range"),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "book_id",
            "chunk_index",
            name="uq_book_chunks_book_chunk_idx",
        ),
    )
    op.create_index(
        op.f("ix_book_chunks_book_id"),
        "book_chunks",
        ["book_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_book_chunks_spine_index"),
        "book_chunks",
        ["spine_index"],
        unique=False,
    )

    op.create_table(
        "chat_conversations",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("book_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("book_id"),
    )
    op.create_index(
        op.f("ix_chat_conversations_book_id"),
        "chat_conversations",
        ["book_id"],
        unique=True,
    )

    op.create_table(
        "chat_messages",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("conversation_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("book_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sources_json", sa.Text(), nullable=True),
        sa.Column("boundary_cfi", sa.String(length=2048), nullable=True),
        sa.Column("boundary_spine_index", sa.Integer(), nullable=True),
        sa.Column("boundary_char_offset", sa.Integer(), nullable=True),
        sa.Column("boundary_progress_percent", sa.Float(), nullable=True),
        sa.Column(
            "boundary_is_completed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('user', 'assistant')",
            name="ck_chat_messages_role_valid",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["chat_conversations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_chat_messages_conversation_id"),
        "chat_messages",
        ["conversation_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_chat_messages_book_id"),
        "chat_messages",
        ["book_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_chat_messages_created_at"),
        "chat_messages",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_chat_messages_created_at"), table_name="chat_messages")
    op.drop_index(op.f("ix_chat_messages_book_id"), table_name="chat_messages")
    op.drop_index(op.f("ix_chat_messages_conversation_id"), table_name="chat_messages")
    op.drop_table("chat_messages")
    op.drop_index(
        op.f("ix_chat_conversations_book_id"),
        table_name="chat_conversations",
    )
    op.drop_table("chat_conversations")
    op.drop_index(op.f("ix_book_chunks_spine_index"), table_name="book_chunks")
    op.drop_index(op.f("ix_book_chunks_book_id"), table_name="book_chunks")
    op.drop_table("book_chunks")
    op.drop_table("book_index_status")
