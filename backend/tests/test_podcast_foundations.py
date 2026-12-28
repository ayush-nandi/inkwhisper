"""Phase 11.1: Podcast Studio foundations, dual-host voices, thresholds, models, and migration tests."""

import importlib.util
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.languages import (
    SUPPORTED_LANGUAGES,
    get_podcast_host_pair_key,
    resolve_podcast_hosts,
    validate_tts_speaker_for_language,
)
from app.db.base import Base
from app.models.book import Book
from app.models.podcast import PodcastEpisode, PodcastSegment

EXPECTED_HOST_PAIRS = {
    "en-IN": ("shubh_en_audiobook", "aditi_en_stories"),
    "hi-IN": ("kavya_hi_conversational", "manan_hi_conversational"),
    "bn-IN": ("roopa_bn_conversational", "arnab_bn_conversation"),
    "gu-IN": ("pooja_gu_conversational", "bhavik_gu_conversation"),
    "kn-IN": ("chaitra_kn_narration", "prajwal_kn_narration"),
    "ml-IN": ("anagha_ml_companion", "midhun_ml_companion"),
    "mr-IN": ("mrunal_mr_narration", "soham_mr_narration"),
    "od-IN": ("debasish_or_narration", "barsha_or_stories"),
    "pa-IN": ("harpreet_pa_narration", "anand_pa_conversation"),
    "ta-IN": ("meenakshi_ta_narration", "gokul_ta_narration"),
    "te-IN": ("lavanya_te_narration", "raviteja_te_narration"),
}


def test_all_11_languages_have_distinct_verified_host_pairs():
    assert len(SUPPORTED_LANGUAGES) == 11
    for spec in SUPPORTED_LANGUAGES:
        host_a, host_b = resolve_podcast_hosts(spec.code)
        assert (host_a.speaker, host_b.speaker) == EXPECTED_HOST_PAIRS[spec.code]
        assert host_a.role == "host_a"
        assert host_b.role == "host_b"
        assert host_a.speaker != host_b.speaker
        assert host_a.name != host_b.name
        assert host_a.personality.strip()
        assert host_b.personality.strip()
        # Both voices must pass strict Bulbul v4 Flash format & language-tag checks.
        validate_tts_speaker_for_language(host_a.speaker, spec.code)
        validate_tts_speaker_for_language(host_b.speaker, spec.code)
        pair_key = get_podcast_host_pair_key((host_a, host_b))
        assert pair_key == f"{host_a.speaker}+{host_b.speaker}"


def test_podcast_completion_threshold_is_strictly_100_by_default():
    settings = Settings()
    assert settings.book_completion_threshold_percent == 98.0
    assert settings.podcast_completion_threshold_percent == 100.0

    with pytest.raises(ValidationError):
        Settings(podcast_completion_threshold_percent=0.0)
    with pytest.raises(ValidationError):
        Settings(podcast_completion_threshold_percent=101.0)


@pytest.fixture()
def podcast_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    # Enable SQLite FK enforcement for cascade delete testing.
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(engine)


def _create_book(db) -> Book:
    book = Book(
        id=uuid.uuid4(),
        owner_id=uuid.uuid4(),
        title="Test Novel",
        author="Author",
        original_filename="test.epub",
        stored_file_path="books/test/book.epub",
        cover_path=None,
        detected_language="en-IN",
        language="en-IN",
    )
    db.add(book)
    db.commit()
    return book


def test_podcast_episode_and_segment_constraints_and_cascades(podcast_db):
    with podcast_db() as db:
        book = _create_book(db)
        hosts = resolve_podcast_hosts("bn-IN")
        pair_key = get_podcast_host_pair_key(hosts)

        ep = PodcastEpisode(
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="medium",
            language_code="bn-IN",
            host_pair_key=pair_key,
        )
        db.add(ep)
        db.commit()
        db.refresh(ep)

        assert ep.status == "queued"
        assert ep.audio_format == "mp3"
        assert ep.progress_current == 0
        assert ep.progress_total == 0
        assert ep.attempt_count == 0

        # Duplicate identity (book, duration, language, host pair) must fail.
        dup = PodcastEpisode(
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="medium",
            language_code="bn-IN",
            host_pair_key=pair_key,
        )
        db.add(dup)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Different duration or language is allowed for the same book.
        ep_en = PodcastEpisode(
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="long",
            language_code="en-IN",
            host_pair_key=get_podcast_host_pair_key(resolve_podcast_hosts("en-IN")),
        )
        db.add(ep_en)
        db.commit()

        # Invalid status or duration preset rejected by CHECK constraint.
        bad = PodcastEpisode(
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="huge",
            language_code="en-IN",
            host_pair_key="bad",
        )
        db.add(bad)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Segments enforce unique (episode_id, segment_index) and valid host_role.
        seg0 = PodcastSegment(
            episode_id=ep.id,
            segment_index=0,
            act_index=0,
            section_title="Opening",
            host_role="host_a",
            host_name=hosts[0].name,
            speaker_id=hosts[0].speaker,
            text="স্বাগতম!",
        )
        seg1 = PodcastSegment(
            episode_id=ep.id,
            segment_index=1,
            act_index=0,
            section_title="Opening",
            host_role="host_b",
            host_name=hosts[1].name,
            speaker_id=hosts[1].speaker,
            text="ধন্যবাদ!",
        )
        db.add_all([seg0, seg1])
        db.commit()
        assert seg0.status == "pending"

        bad_seg = PodcastSegment(
            episode_id=ep.id,
            segment_index=1,
            host_role="host_b",
            host_name=hosts[1].name,
            speaker_id=hosts[1].speaker,
            text="dup",
        )
        db.add(bad_seg)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Deleting the book cascades to podcast episodes and segments.
        db.delete(book)
        db.commit()
        assert db.scalars(select(PodcastEpisode)).all() == []
        assert db.scalars(select(PodcastSegment)).all() == []


def test_alembic_migration_0007_revision_chain():
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0007_podcast_studio.py"
    )
    assert migration_path.is_file()
    spec = importlib.util.spec_from_file_location("m0007", migration_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "0007_podcast_studio"
    assert module.down_revision == "0006_multilingual_companion"
    assert callable(module.upgrade)
    assert callable(module.downgrade)
