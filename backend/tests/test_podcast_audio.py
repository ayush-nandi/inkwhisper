"""Phase 11.3A: Podcast MP3 audio synthesis engine tests.

All Sarvam Bulbul v4 Flash and storage calls in this suite are mocked or local;
no paid API calls are made.
"""

from __future__ import annotations

import base64
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.languages import (
    SUPPORTED_LANGUAGES,
    get_podcast_host_pair_key,
    resolve_podcast_hosts,
)
from app.db.base import Base
from app.models.book import Book
from app.models.podcast import PodcastEpisode, PodcastSegment
from app.services.podcast_audio import (
    PODCAST_AUDIO_MANIFEST_VERSION,
    PodcastAudioError,
    PodcastAudioLockedError,
    PodcastAudioStateError,
    PodcastAudioValidationError,
    inspect_mp3_bytes,
    split_dialogue_for_mp3,
    synthesize_episode_audio_batch,
    synthesize_podcast_segment,
    validate_segment_speaker,
)
from app.services.sarvam_tts import SarvamTtsClient, SarvamTtsError
from app.services.storage import (
    MP3_MEDIA_TYPE,
    LocalStorageBackend,
    StorageError,
    StorageNotFoundError,
    build_podcast_segment_audio_key,
    compute_podcast_segment_cache_hash,
)


def _make_fake_mp3(frame_count: int = 12, *, with_id3: bool = False) -> bytes:
    """Build valid MPEG-2 Layer III CBR frames (22.05 kHz, 128 kbps, mono).

    Header bytes `0xFF 0xF3 0xC0 0xC4`:
    - sync=0x7FF, version_id=2 (MPEG-2), layer=1 (Layer III), no CRC
    - bitrate_idx=12 (128 kbps), sample_rate_idx=0 (22050 Hz), padding=0
    Frame length = (72000 * 128) // 22050 = 417 bytes; 576 samples / 22050 Hz ≈ 26.12 ms/frame.
    """
    frame_header = bytes([0xFF, 0xF3, 0xC0, 0xC4])
    frame_len = (72000 * 128) // 22050  # 417 bytes
    frame = frame_header + (b"\x55" * (frame_len - 4))
    audio = frame * frame_count
    if with_id3:
        # Minimal 10-byte ID3v2.3 header with synchsafe size 0.
        audio = b"ID3\x03\x00\x00\x00\x00\x00\x00" + audio
    return audio


@dataclass
class RecordedTtsCall:
    text: str
    language_code: str
    speaker: str
    chunk_index: int
    total_chunks: int


class FakeTtsClient:
    def __init__(
        self,
        *,
        model: str = "bulbul:v4-flash",
        max_chars_per_chunk: int = 2400,
        failures: dict[int, Exception] | None = None,
        response_bytes: bytes | None = None,
    ) -> None:
        self.model = model
        self.max_chars_per_chunk = max_chars_per_chunk
        self.calls: list[RecordedTtsCall] = []
        self._failures = dict(failures or {})
        self._response_bytes = response_bytes if response_bytes is not None else _make_fake_mp3()

    def synthesize_mp3_chunk(
        self,
        text: str,
        *,
        language_code: str,
        speaker: str,
        chunk_index: int = 1,
        total_chunks: int = 1,
    ) -> bytes:
        call_num = len(self.calls)
        self.calls.append(
            RecordedTtsCall(
                text=text,
                language_code=language_code,
                speaker=speaker,
                chunk_index=chunk_index,
                total_chunks=total_chunks,
            )
        )
        if call_num in self._failures:
            raise self._failures.pop(call_num)
        return self._response_bytes


class RecordingStorage(LocalStorageBackend):
    """Local storage wrapper recording MIME types and optionally injecting failures."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.uploads: list[tuple[str, str, int]] = []
        self.fail_next_put: Exception | None = None
        self.corrupt_next_readback: bool = False

    def put_object(self, object_key: str, data: bytes, content_type: str, *, upsert: bool = False) -> None:
        if self.fail_next_put is not None:
            exc = self.fail_next_put
            self.fail_next_put = None
            raise exc
        self.uploads.append((object_key, content_type, len(data)))
        if self.corrupt_next_readback:
            self.corrupt_next_readback = False
            super().put_object(object_key, data[:-5], content_type, upsert=upsert)
            return
        super().put_object(object_key, data, content_type, upsert=upsert)


@pytest.fixture()
def db_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(engine)


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(
        storage_backend="local",
        storage_dir=str(tmp_path),
        sarvam_tts_model="bulbul:v4-flash",
        sarvam_tts_output_format="wav",  # keep default WAV for existing recap TTS
        **overrides,
    )


def _seed_episode(
    db,
    *,
    language_code: str = "en-IN",
    texts: list[tuple[str, str]] | None = None,
    status: str = "synthesizing",
    failed_stage: str | None = None,
    locked_until: datetime | None = None,
) -> tuple[PodcastEpisode, list[PodcastSegment]]:
    owner_id = uuid.uuid4()
    book = Book(
        id=uuid.uuid4(),
        owner_id=owner_id,
        title="Mock Novel",
        author="Author",
        original_filename="mock.epub",
        stored_file_path="books/mock/book.epub",
        cover_path=None,
        detected_language=language_code,
        language=language_code,
    )
    db.add(book)
    db.flush()

    host_a, host_b = resolve_podcast_hosts(language_code)
    episode = PodcastEpisode(
        id=uuid.uuid4(),
        book_id=book.id,
        owner_id=owner_id,
        duration_preset="short",
        language_code=language_code,
        host_pair_key=get_podcast_host_pair_key((host_a, host_b)),
        status=status,
        failed_stage=failed_stage,
        locked_until=locked_until,
    )
    db.add(episode)
    db.flush()

    items = texts or [
        ("host_a", "Welcome back to our deep dive into the novel."),
        ("host_b", "Thanks! That opening twist completely reframed the ending for me."),
    ]
    segments: list[PodcastSegment] = []
    for idx, (role, text) in enumerate(items):
        host = host_a if role == "host_a" else host_b
        seg = PodcastSegment(
            id=uuid.uuid4(),
            episode_id=episode.id,
            segment_index=idx,
            act_index=0,
            section_title="Act 1",
            host_role=role,
            host_name=host.name,
            speaker_id=host.speaker,
            text=text,
            status="pending",
        )
        db.add(seg)
        segments.append(seg)

    episode.progress_total = len(segments)
    db.commit()
    db.refresh(episode)
    for seg in segments:
        db.refresh(seg)
    return episode, segments


# ---------------------------------------------------------------------------
# 1. MP3 inspection & SarvamTtsClient.synthesize_mp3_chunk
# ---------------------------------------------------------------------------


def test_inspect_mp3_bytes_valid_and_invalid():
    raw = _make_fake_mp3(frame_count=20)
    info = inspect_mp3_bytes(raw)
    assert info.frame_count == 20
    assert info.sample_rate_hz == 22050
    assert info.bitrate_kbps == 128
    assert info.duration_seconds == pytest.approx(20 * 576 / 22050, abs=0.01)
    assert info.size_bytes == len(raw)

    with_id3 = inspect_mp3_bytes(_make_fake_mp3(frame_count=10, with_id3=True))
    assert with_id3.frame_count == 10

    for bad in (b"", b"\x00\x01", b"RIFFxxxxWAVEfmt ", b"not-an-mp3-stream" * 20):
        with pytest.raises(PodcastAudioError):
            inspect_mp3_bytes(bad)


def test_sarvam_tts_mp3_request_payload_and_wav_unchanged(monkeypatch):
    fake_mp3 = _make_fake_mp3(frame_count=8)
    captured_payloads: list[dict[str, Any]] = []

    class DummyClient:
        def __init__(self, timeout):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def post(self, url, *, headers, json):
            captured_payloads.append(dict(json))
            return httpx.Response(
                200,
                json={"audios": [base64.b64encode(fake_mp3).decode("ascii")]},
            )

    monkeypatch.setattr(httpx, "Client", DummyClient)
    settings = Settings(
        sarvam_api_key="test-key-never-logged",
        sarvam_tts_model="bulbul:v4-flash",
        sarvam_tts_output_format="wav",
        sarvam_tts_max_chars_per_chunk=100,
    )
    client = SarvamTtsClient(settings)

    out = client.synthesize_mp3_chunk(
        "Hello literary listeners.",
        language_code="en-IN",
        speaker="aditi_en_stories",
    )
    assert out == fake_mp3
    assert captured_payloads == [
        {
            "text": "Hello literary listeners.",
            "language_code": "en-IN",
            "model": "bulbul:v4-flash",
            "output_audio_codec": "mp3",
            "speaker": "aditi_en_stories",
        }
    ]

    # Oversized chunk must be rejected (never silently truncated).
    with pytest.raises(SarvamTtsError, match="exceeds limit"):
        client.synthesize_mp3_chunk(
            "A" * 101,
            language_code="en-IN",
            speaker="shubh_en_audiobook",
        )

    # Wrong speaker language tag must be rejected.
    with pytest.raises(SarvamTtsError, match="does not match"):
        client.synthesize_mp3_chunk(
            "Valid text.",
            language_code="bn-IN",
            speaker="shubh_en_audiobook",
        )

    # Existing WAV recap guard remains untouched.
    wav_bad_settings = Settings(sarvam_tts_output_format="mp3")
    with pytest.raises(SarvamTtsError, match="Only 'wav' is supported"):
        SarvamTtsClient(wav_bad_settings).synthesize_text("Recap text")


# ---------------------------------------------------------------------------
# 2. All 11 languages, both hosts & strict speaker validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lang_code", [spec.code for spec in SUPPORTED_LANGUAGES])
def test_all_11_languages_synthesize_both_host_voices(db_factory, tmp_path: Path, lang_code: str):
    settings = _make_settings(tmp_path)
    storage = RecordingStorage(settings)
    tts = FakeTtsClient()
    host_a, host_b = resolve_podcast_hosts(lang_code)

    with db_factory() as db:
        ep, segs = _seed_episode(db, language_code=lang_code)
        res = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
            max_segments=5,
            max_subchunks=10,
        )
        assert res.all_segments_ready is True
        assert res.status == "finalizing"  # NEVER 'ready' before Phase 11.3B assembly!
        assert res.progress_current == 2
        assert res.progress_total == 2
        assert len(tts.calls) == 2
        assert tts.calls[0].language_code == lang_code
        assert tts.calls[0].speaker == host_a.speaker
        assert tts.calls[1].language_code == lang_code
        assert tts.calls[1].speaker == host_b.speaker
        assert all(ct == MP3_MEDIA_TYPE for _, ct, _ in storage.uploads)

        db.refresh(ep)
        assert ep.status == "finalizing"
        assert ep.locked_until is None
        db.refresh(segs[0])
        assert segs[0].status == "ready"
        assert segs[0].duration_seconds and segs[0].duration_seconds > 0


def test_invalid_or_mismatched_speaker_rejected(db_factory, tmp_path: Path):
    with db_factory() as db:
        ep, segs = _seed_episode(db, language_code="bn-IN")
        # Swap host_a's stored speaker to host_b's speaker (must NOT silently infer).
        _, host_b = resolve_podcast_hosts("bn-IN")
        segs[0].speaker_id = host_b.speaker
        db.commit()
        with pytest.raises(PodcastAudioValidationError, match="does not match registered host_a"):
            validate_segment_speaker(episode=ep, segment=segs[0], model="bulbul:v4-flash")

        # Wrong language tag.
        segs[0].speaker_id = "shubh_en_audiobook"
        with pytest.raises(PodcastAudioValidationError, match="does not match"):
            validate_segment_speaker(episode=ep, segment=segs[0], model="bulbul:v4-flash")

        # Blank speaker.
        segs[0].speaker_id = "   "
        with pytest.raises(PodcastAudioValidationError, match="must not be blank"):
            validate_segment_speaker(episode=ep, segment=segs[0], model="bulbul:v4-flash")

        # Invalid host role.
        segs[0].host_role = "guest"
        segs[0].speaker_id = resolve_podcast_hosts("bn-IN")[0].speaker
        with pytest.raises(PodcastAudioValidationError, match="invalid host role"):
            validate_segment_speaker(episode=ep, segment=segs[0], model="bulbul:v4-flash")


# ---------------------------------------------------------------------------
# 3. Splitting & oversized multi-part dialogue turns
# ---------------------------------------------------------------------------


def test_split_dialogue_preserves_content_and_respects_boundaries():
    english = (
        "First paragraph opens the scene. It sets the stakes clearly!\n\n"
        "Second paragraph has a long sentence, with clear phrase pauses; "
        "it continues thoughtfully — preserving every single word and mark."
    )
    chunks = split_dialogue_for_mp3(english, max_chars=75)
    assert all(len(c) <= 75 for c in chunks)
    # Exact non-whitespace reconstruction with zero loss or duplication.
    assert "".join(english.split()) == "".join("".join(chunks).split())

    # Indic danda sentence boundary splitting.
    hindi = "यह पहला वाक्य है। यह दूसरा वाक्य है। यह तीसरा वाक्य है जो थोड़ा लंबा है।"
    hi_chunks = split_dialogue_for_mp3(hindi, max_chars=40)
    assert all(len(c) <= 40 for c in hi_chunks)
    assert "".join(hindi.split()) == "".join("".join(hi_chunks).split())


def test_oversized_segment_creates_subchunks_manifest_and_resumes_budget(db_factory, tmp_path: Path):
    settings = _make_settings(tmp_path, sarvam_tts_max_chars_per_chunk=120)
    storage = RecordingStorage(settings)
    tts = FakeTtsClient(max_chars_per_chunk=120)
    long_turn = " ".join(f"Sentence number {i} explores a key theme clearly." for i in range(1, 9))
    assert len(long_turn) > 300

    with db_factory() as db:
        ep, segs = _seed_episode(db, language_code="en-IN", texts=[("host_a", long_turn)])

        # Invocation 1: cap at 2 new TTS calls -> pauses mid-segment with parts cached.
        res1 = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
            max_segments=2,
            max_subchunks=2,
        )
        assert res1.status == "synthesizing"
        assert res1.has_more is True
        assert res1.all_segments_ready is False
        assert res1.synthesized_parts == 2
        assert res1.progress_current == 0
        db.refresh(segs[0])
        assert segs[0].status == "pending"

        # Invocation 2: reuses the first 2 cached parts (0 duplicate TTS calls!) and finishes.
        res2 = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
            max_segments=2,
            max_subchunks=10,
        )
        assert res2.all_segments_ready is True
        assert res2.status == "finalizing"
        assert res2.reused_cached_parts == 2
        assert res2.synthesized_parts >= 1
        assert all(c.speaker == segs[0].speaker_id for c in tts.calls)

        db.refresh(segs[0])
        assert segs[0].status == "ready"
        assert segs[0].audio_storage_key and segs[0].audio_storage_key.endswith("manifest.json")
        manifest = json.loads(storage.read_object(segs[0].audio_storage_key).decode("utf-8"))
        assert manifest["schema_version"] == PODCAST_AUDIO_MANIFEST_VERSION
        assert manifest["part_count"] == res2.reused_cached_parts + res2.synthesized_parts
        assert [p["index"] for p in manifest["parts"]] == list(range(manifest["part_count"]))
        assert segs[0].duration_seconds == pytest.approx(manifest["total_duration_seconds"])


# ---------------------------------------------------------------------------
# 4. Deterministic cache keys & existing audio reuse
# ---------------------------------------------------------------------------


def test_deterministic_cache_keys_distinguish_all_inputs():
    ep_id = uuid.uuid4()
    seg_id = uuid.uuid4()
    base = compute_podcast_segment_cache_hash(
        episode_id=ep_id,
        segment_id=seg_id,
        text="Hello world",
        language_code="en-IN",
        speaker_id="shubh_en_audiobook",
        model="bulbul:v4-flash",
    )
    same = compute_podcast_segment_cache_hash(
        episode_id=ep_id,
        segment_id=seg_id,
        text="  Hello world  ",
        language_code="en-IN",
        speaker_id="shubh_en_audiobook",
        model="bulbul:v4-flash",
    )
    assert base == same

    for kwargs in (
        {"episode_id": uuid.uuid4()},
        {"segment_id": uuid.uuid4()},
        {"text": "Hello world!"},
        {"language_code": "hi-IN"},
        {"speaker_id": "aditi_en_stories"},
        {"model": "bulbul:v4-other"},
        {"part_index": 0},
    ):
        alt_params: dict[str, Any] = {
            "episode_id": ep_id,
            "segment_id": seg_id,
            "text": "Hello world",
            "language_code": "en-IN",
            "speaker_id": "shubh_en_audiobook",
            "model": "bulbul:v4-flash",
        }
        alt_params.update(kwargs)
        assert compute_podcast_segment_cache_hash(**alt_params) != base


def test_cached_valid_audio_reused_and_corrupt_cache_regenerated(db_factory, tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = RecordingStorage(settings)
    tts = FakeTtsClient()

    with db_factory() as db:
        ep, segs = _seed_episode(db, language_code="en-IN")
        # Pre-seed valid cached MP3 for segment 0.
        h0 = compute_podcast_segment_cache_hash(
            episode_id=ep.id,
            segment_id=segs[0].id,
            text=segs[0].text,
            language_code=ep.language_code,
            speaker_id=segs[0].speaker_id,
            model=settings.sarvam_tts_model,
        )
        k0 = build_podcast_segment_audio_key(ep.book_id, ep.id, 0, h0)
        storage.put_object(k0, _make_fake_mp3(frame_count=10), MP3_MEDIA_TYPE, upsert=True)

        # Pre-seed CORRUPT cached bytes for segment 1 (must be ignored & re-synthesized).
        h1 = compute_podcast_segment_cache_hash(
            episode_id=ep.id,
            segment_id=segs[1].id,
            text=segs[1].text,
            language_code=ep.language_code,
            speaker_id=segs[1].speaker_id,
            model=settings.sarvam_tts_model,
        )
        k1 = build_podcast_segment_audio_key(ep.book_id, ep.id, 1, h1)
        storage.put_object(k1, b"not-valid-mp3-junk", MP3_MEDIA_TYPE, upsert=True)

        res = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
        )
        assert res.reused_cached_parts == 1
        assert res.synthesized_parts == 1
        assert len(tts.calls) == 1
        assert tts.calls[0].speaker == segs[1].speaker_id
        assert inspect_mp3_bytes(storage.read_object(k1)).frame_count == 12


# ---------------------------------------------------------------------------
# 5. Storage failures, partial failures, retry safety & secret redaction
# ---------------------------------------------------------------------------


def test_storage_upload_and_readback_failure_never_marks_segment_ready(db_factory, tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = RecordingStorage(settings)
    tts = FakeTtsClient()

    with db_factory() as db:
        ep, segs = _seed_episode(db, language_code="en-IN")
        storage.fail_next_put = StorageError("Bucket temporarily unavailable", status_code=503)

        res1 = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
        )
        assert res1.status == "failed"
        assert res1.failed_segment_index == 0
        db.refresh(segs[0])
        assert segs[0].status == "failed"
        assert segs[0].audio_storage_key is None

        # Next attempt: upload succeeds, read-back verification fails.
        storage.corrupt_next_readback = True
        res2 = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
        )
        assert res2.status == "failed"
        assert "integrity verification" in (res2.error_message or "")
        db.refresh(segs[0])
        assert segs[0].status == "failed"


def test_partial_failure_preserves_ready_segments_and_retries_only_missing(db_factory, tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = RecordingStorage(settings)
    tts = FakeTtsClient(
        failures={1: SarvamTtsError("Rate limit token=sb_secret_abc123456", status_code=429)}
    )

    with db_factory() as db:
        ep, segs = _seed_episode(
            db,
            language_code="en-IN",
            texts=[
                ("host_a", "Turn zero succeeds."),
                ("host_b", "Turn one fails transiently."),
                ("host_a", "Turn two runs after retry."),
            ],
        )

        res1 = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
            max_segments=5,
        )
        assert res1.status == "failed"
        assert res1.failed_segment_index == 1
        assert res1.progress_current == 1
        assert res1.progress_total == 3
        assert "sb_secret_" not in (res1.error_message or "")
        db.refresh(ep)
        assert ep.failed_stage == "synthesizing"
        assert ep.attempt_count == 1
        db.refresh(segs[0])
        db.refresh(segs[1])
        assert segs[0].status == "ready"
        assert segs[1].status == "failed"

        # Retry resumes directly from segment 1; segment 0 is NOT re-synthesized.
        tts.calls.clear()
        res2 = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
            max_segments=5,
        )
        assert res2.all_segments_ready is True
        assert res2.status == "finalizing"
        assert res2.progress_current == 3
        assert res2.progress_total == 3
        assert len(tts.calls) == 2
        assert tts.calls[0].text == "Turn one fails transiently."
        assert tts.calls[1].text == "Turn two runs after retry."
        db.refresh(ep)
        assert ep.attempt_count == 2
        assert ep.failed_stage is None
        assert ep.error_message is None


# ---------------------------------------------------------------------------
# 6. Serverless concurrency lease protection & bounded batch resumption
# ---------------------------------------------------------------------------


def test_active_lease_blocks_concurrent_synthesis_and_expired_lease_recovers(db_factory, tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = RecordingStorage(settings)
    tts = FakeTtsClient()

    with db_factory() as db:
        future_lease = datetime.now(timezone.utc) + timedelta(seconds=90)
        ep, _ = _seed_episode(db, locked_until=future_lease)

        with pytest.raises(PodcastAudioLockedError):
            synthesize_episode_audio_batch(
                db,
                episode_id=ep.id,
                owner_id=ep.owner_id,
                settings=settings,
                tts_client=tts,  # type: ignore[arg-type]
                storage=storage,
            )
        assert tts.calls == []

        # Simulate expired lease after an interrupted Vercel invocation.
        ep.locked_until = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

        res = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
        )
        assert res.all_segments_ready is True
        assert res.status == "finalizing"


def test_bounded_batch_resumes_across_multiple_invocations_and_rejects_bad_state(db_factory, tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = RecordingStorage(settings)
    tts = FakeTtsClient()

    with db_factory() as db:
        ep, _ = _seed_episode(
            db,
            texts=[
                ("host_a", "Segment 0."),
                ("host_b", "Segment 1."),
                ("host_a", "Segment 2."),
            ],
        )

        r1 = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
            max_segments=1,
        )
        assert r1.status == "synthesizing"
        assert r1.has_more is True
        assert r1.progress_current == 1

        r2 = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
            max_segments=1,
        )
        assert r2.status == "synthesizing"
        assert r2.has_more is True
        assert r2.progress_current == 2

        r3 = synthesize_episode_audio_batch(
            db,
            episode_id=ep.id,
            owner_id=ep.owner_id,
            settings=settings,
            tts_client=tts,  # type: ignore[arg-type]
            storage=storage,
            max_segments=1,
        )
        assert r3.status == "finalizing"
        assert r3.has_more is False
        assert r3.all_segments_ready is True
        assert r3.progress_current == 3

        # Once in 'finalizing', calling synthesis again must reject cleanly.
        with pytest.raises(PodcastAudioStateError):
            synthesize_episode_audio_batch(
                db,
                episode_id=ep.id,
                owner_id=ep.owner_id,
                settings=settings,
                tts_client=tts,  # type: ignore[arg-type]
                storage=storage,
            )


def test_wrong_owner_and_empty_segments_rejected(db_factory, tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = RecordingStorage(settings)
    tts = FakeTtsClient()

    with db_factory() as db:
        ep, segs = _seed_episode(db)
        with pytest.raises(PodcastAudioError) as exc_nf:
            synthesize_episode_audio_batch(
                db,
                episode_id=ep.id,
                owner_id=uuid.uuid4(),
                settings=settings,
                tts_client=tts,  # type: ignore[arg-type]
                storage=storage,
            )
        assert exc_nf.value.status_code == 404

        for seg in segs:
            db.delete(seg)
        db.commit()
        with pytest.raises(PodcastAudioStateError, match="no persisted dialogue segments"):
            synthesize_episode_audio_batch(
                db,
                episode_id=ep.id,
                owner_id=ep.owner_id,
                settings=settings,
                tts_client=tts,  # type: ignore[arg-type]
                storage=storage,
            )
        db.refresh(ep)
        assert ep.status == "failed"
        assert ep.failed_stage == "synthesizing"
        assert ep.locked_until is None
