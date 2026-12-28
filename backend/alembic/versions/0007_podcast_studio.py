"""Create podcast_episodes and podcast_segments tables for Podcast Studio.

Revision ID: 0007_podcast_studio
Revises: 0006_multilingual_companion
Create Date: 2026-12-28 17:02:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007_podcast_studio"
down_revision: str | Sequence[str] | None = "0006_multilingual_companion"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "podcast_episodes",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("book_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("duration_preset", sa.String(length=16), nullable=False),
        sa.Column("language_code", sa.String(length=16), nullable=False),
        sa.Column("host_pair_key", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="queued"),
        sa.Column("failed_stage", sa.String(length=24), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("script_json", sa.Text(), nullable=True),
        sa.Column("notes_cache_key", sa.String(length=255), nullable=True),
        sa.Column("progress_current", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("progress_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("audio_storage_key", sa.String(length=500), nullable=True),
        sa.Column("audio_format", sa.String(length=16), nullable=False, server_default="mp3"),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.String(length=1000), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "duration_preset IN ('short', 'medium', 'long')",
            name="ck_podcast_episodes_duration_valid",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'summarizing', 'scripting', 'synthesizing', 'finalizing', 'ready', 'failed')",
            name="ck_podcast_episodes_status_valid",
        ),
        sa.CheckConstraint(
            "failed_stage IS NULL OR failed_stage IN ('summarizing', 'scripting', 'synthesizing', 'finalizing')",
            name="ck_podcast_episodes_failed_stage_valid",
        ),
        sa.CheckConstraint(
            "audio_format IN ('mp3', 'wav')",
            name="ck_podcast_episodes_audio_format_valid",
        ),
        sa.CheckConstraint("progress_current >= 0", name="ck_podcast_episodes_progress_cur_nn"),
        sa.CheckConstraint("progress_total >= 0", name="ck_podcast_episodes_progress_tot_nn"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_podcast_episodes_attempt_nn"),
        sa.CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name="ck_podcast_episodes_duration_nn",
        ),
        sa.CheckConstraint(
            "size_bytes IS NULL OR size_bytes >= 0",
            name="ck_podcast_episodes_size_nn",
        ),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "book_id",
            "duration_preset",
            "language_code",
            "host_pair_key",
            name="uq_podcast_episodes_identity",
        ),
    )
    op.create_index(
        op.f("ix_podcast_episodes_book_id"),
        "podcast_episodes",
        ["book_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_podcast_episodes_owner_id"),
        "podcast_episodes",
        ["owner_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_podcast_episodes_status"),
        "podcast_episodes",
        ["status"],
        unique=False,
    )

    op.create_table(
        "podcast_segments",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("episode_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("segment_index", sa.Integer(), nullable=False),
        sa.Column("act_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("section_title", sa.String(length=255), nullable=True),
        sa.Column("host_role", sa.String(length=16), nullable=False),
        sa.Column("host_name", sa.String(length=64), nullable=False),
        sa.Column("speaker_id", sa.String(length=128), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("audio_storage_key", sa.String(length=500), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("segment_index >= 0", name="ck_podcast_segments_index_nn"),
        sa.CheckConstraint("act_index >= 0", name="ck_podcast_segments_act_nn"),
        sa.CheckConstraint(
            "host_role IN ('host_a', 'host_b')",
            name="ck_podcast_segments_host_role_valid",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'ready', 'failed')",
            name="ck_podcast_segments_status_valid",
        ),
        sa.CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name="ck_podcast_segments_duration_nn",
        ),
        sa.ForeignKeyConstraint(["episode_id"], ["podcast_episodes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "episode_id",
            "segment_index",
            name="uq_podcast_segments_episode_idx",
        ),
    )
    op.create_index(
        op.f("ix_podcast_segments_episode_id"),
        "podcast_segments",
        ["episode_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_podcast_segments_episode_id"), table_name="podcast_segments")
    op.drop_table("podcast_segments")
    op.drop_index(op.f("ix_podcast_episodes_status"), table_name="podcast_episodes")
    op.drop_index(op.f("ix_podcast_episodes_owner_id"), table_name="podcast_episodes")
    op.drop_index(op.f("ix_podcast_episodes_book_id"), table_name="podcast_episodes")
    op.drop_table("podcast_episodes")
