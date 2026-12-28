import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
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


class PodcastEpisode(Base):
    """Persistent dual-host podcast episode and resumable generation job state."""

    __tablename__ = "podcast_episodes"
    __table_args__ = (
        UniqueConstraint(
            "book_id",
            "duration_preset",
            "language_code",
            "host_pair_key",
            name="uq_podcast_episodes_identity",
        ),
        CheckConstraint(
            "duration_preset IN ('short', 'medium', 'long')",
            name="ck_podcast_episodes_duration_valid",
        ),
        CheckConstraint(
            "status IN ('queued', 'summarizing', 'scripting', 'synthesizing', 'finalizing', 'ready', 'failed')",
            name="ck_podcast_episodes_status_valid",
        ),
        CheckConstraint(
            "failed_stage IS NULL OR failed_stage IN ('summarizing', 'scripting', 'synthesizing', 'finalizing')",
            name="ck_podcast_episodes_failed_stage_valid",
        ),
        CheckConstraint(
            "audio_format IN ('mp3', 'wav')",
            name="ck_podcast_episodes_audio_format_valid",
        ),
        CheckConstraint("progress_current >= 0", name="ck_podcast_episodes_progress_cur_nn"),
        CheckConstraint("progress_total >= 0", name="ck_podcast_episodes_progress_tot_nn"),
        CheckConstraint("attempt_count >= 0", name="ck_podcast_episodes_attempt_nn"),
        CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name="ck_podcast_episodes_duration_nn",
        ),
        CheckConstraint(
            "size_bytes IS NULL OR size_bytes >= 0",
            name="ck_podcast_episodes_size_nn",
        ),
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
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        index=True,
    )
    duration_preset: Mapped[str] = mapped_column(String(16), nullable=False)
    language_code: Mapped[str] = mapped_column(String(16), nullable=False)
    host_pair_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="queued",
        server_default="queued",
        index=True,
    )
    failed_stage: Mapped[str | None] = mapped_column(String(24), nullable=True)
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    script_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    draft_generation_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes_cache_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    progress_current: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    progress_total: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    audio_storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    audio_format: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="mp3",
        server_default="mp3",
    )
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    locked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    error_message: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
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
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class PodcastSegment(Base):
    """Single ordered speaker turn inside a podcast episode with cached audio reference."""

    __tablename__ = "podcast_segments"
    __table_args__ = (
        UniqueConstraint(
            "episode_id",
            "segment_index",
            name="uq_podcast_segments_episode_idx",
        ),
        CheckConstraint("segment_index >= 0", name="ck_podcast_segments_index_nn"),
        CheckConstraint("act_index >= 0", name="ck_podcast_segments_act_nn"),
        CheckConstraint(
            "host_role IN ('host_a', 'host_b')",
            name="ck_podcast_segments_host_role_valid",
        ),
        CheckConstraint(
            "status IN ('pending', 'ready', 'failed')",
            name="ck_podcast_segments_status_valid",
        ),
        CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name="ck_podcast_segments_duration_nn",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    episode_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("podcast_episodes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    segment_index: Mapped[int] = mapped_column(Integer, nullable=False)
    act_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    section_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    host_role: Mapped[str] = mapped_column(String(16), nullable=False)
    host_name: Mapped[str] = mapped_column(String(64), nullable=False)
    speaker_id: Mapped[str] = mapped_column(String(128), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    audio_storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default="pending",
    )
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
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
