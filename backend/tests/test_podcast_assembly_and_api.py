"""Phase 11.3B: Episode playlist assembly & authenticated Podcast API tests.

All external Sarvam LLM/TTS calls and storage operations are mocked or local.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import AuthenticatedUser, require_auth_when_enabled
from app.core.config import Settings, get_settings
from app.core.languages import get_podcast_host_pair_key, resolve_podcast_hosts
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.book import Book
from app.models.podcast import PodcastEpisode, PodcastSegment
from app.models.reading_progress import ReadingProgress
from app.services.epub_text import ExtractedFullBookText
from app.services.podcast_assembly import (
    PODCAST_EPISODE_MANIFEST_VERSION,
    PodcastAssemblyError,
    PodcastAssemblyLockedError,
    assemble_and_finalize_episode,
    cleanup_unreferenced_segment_objects,
)
from app.services.podcast_audio import (
    PODCAST_AUDIO_MANIFEST_VERSION,
    inspect_mp3_bytes,
    synthesize_episode_audio_batch,
)
from app.services.sarvam import get_sarvam_client
from app.services.sarvam_tts import get_sarvam_tts_client
from app.services.storage import (
    JSON_MEDIA_TYPE,
    MP3_MEDIA_TYPE,
    LocalStorageBackend,
    StorageError,
    get_storage_backend,
)
from tests.test_podcast_audio import FakeTtsClient, _make_fake_mp3
from tests.test_podcast_script import FakeSarvamClient, _build_mock_llm_responses


class FaultyStorage(LocalStorageBackend):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.fail_next_put: Exception | None = None
        self.corrupt_next_manifest_readback: bool = False
        self.put_count: int = 0
        self.deleted_keys: list[str] = []

    def put_object(self, object_key: str, data: bytes, content_type: str, *, upsert: bool = False) -> None:
        if self.fail_next_put is not None:
            exc = self.fail_next_put
            self.fail_next_put = None
            raise exc
        self.put_count += 1
        if self.corrupt_next_manifest_readback and object_key.endswith(".json"):
            self.corrupt_next_manifest_readback = False
            super().put_object(object_key, b"{}", content_type, upsert=upsert)
            return
        super().put_object(object_key, data, content_type, upsert=upsert)

    def delete_objects(self, object_keys: list[str]) -> None:
        self.deleted_keys.extend(object_keys)
        super().delete_objects(object_keys)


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


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    params: dict[str, Any] = {
        "storage_backend": "local",
        "storage_dir": str(tmp_path),
        "auth_required": False,
        "sarvam_tts_model": "bulbul:v4-flash",
        "sarvam_tts_output_format": "wav",
    }
    params.update(overrides)
    return Settings(**params)


def _seed_ready_for_finalizing(
    db,
    storage: LocalStorageBackend,
    settings: Settings,
    *,
    include_multipart: bool = True,
) -> tuple[PodcastEpisode, list[PodcastSegment], float, int]:
    owner_id = uuid.uuid4()
    book = Book(
        id=uuid.uuid4(),
        owner_id=owner_id,
        title="Assembly Novel",
        author="Author",
        original_filename="novel.epub",
        stored_file_path="books/novel/book.epub",
        cover_path=None,
        detected_language="en-IN",
        language="en-IN",
    )
    db.add(book)
    db.flush()
    host_a, host_b = resolve_podcast_hosts("en-IN")
    ep = PodcastEpisode(
        id=uuid.uuid4(),
        book_id=book.id,
        owner_id=owner_id,
        duration_preset="short",
        language_code="en-IN",
        host_pair_key=get_podcast_host_pair_key((host_a, host_b)),
        title="Assembly Episode",
        status="finalizing",
    )
    db.add(ep)
    db.flush()

    mp3_a = _make_fake_mp3(frame_count=10)
    mp3_b0 = _make_fake_mp3(frame_count=8)
    mp3_b1 = _make_fake_mp3(frame_count=12)
    mp3_c = _make_fake_mp3(frame_count=15)

    key_a = f"books/{book.id}/podcasts/{ep.id}/segments/0000/a.mp3"
    storage.put_object(key_a, mp3_a, MP3_MEDIA_TYPE, upsert=True)

    segs: list[PodcastSegment] = []
    segs.append(
        PodcastSegment(
            id=uuid.uuid4(),
            episode_id=ep.id,
            segment_index=0,
            act_index=0,
            section_title="Act 1",
            host_role="host_a",
            host_name=host_a.name,
            speaker_id=host_a.speaker,
            text="Opening turn.",
            audio_storage_key=key_a,
            duration_seconds=inspect_mp3_bytes(mp3_a).duration_seconds,
            status="ready",
        )
    )

    total_dur = inspect_mp3_bytes(mp3_a).duration_seconds
    total_size = len(mp3_a)

    if include_multipart:
        key_b0 = f"books/{book.id}/podcasts/{ep.id}/segments/0001/p/part_000.mp3"
        key_b1 = f"books/{book.id}/podcasts/{ep.id}/segments/0001/p/part_001.mp3"
        storage.put_object(key_b0, mp3_b0, MP3_MEDIA_TYPE, upsert=True)
        storage.put_object(key_b1, mp3_b1, MP3_MEDIA_TYPE, upsert=True)
        b_dur = round(
            inspect_mp3_bytes(mp3_b0).duration_seconds
            + inspect_mp3_bytes(mp3_b1).duration_seconds,
            3,
        )
        seg_manifest = {
            "schema_version": PODCAST_AUDIO_MANIFEST_VERSION,
            "parts": [
                {"index": 0, "key": key_b0, "size_bytes": len(mp3_b0)},
                {"index": 1, "key": key_b1, "size_bytes": len(mp3_b1)},
            ],
            "total_duration_seconds": b_dur,
        }
        key_b_manifest = f"books/{book.id}/podcasts/{ep.id}/segments/0001/p/manifest.json"
        storage.put_object(key_b_manifest, json.dumps(seg_manifest).encode("utf-8"), JSON_MEDIA_TYPE, upsert=True)
        segs.append(
            PodcastSegment(
                id=uuid.uuid4(),
                episode_id=ep.id,
                segment_index=1,
                act_index=0,
                section_title="Act 1",
                host_role="host_b",
                host_name=host_b.name,
                speaker_id=host_b.speaker,
                text="Long multi-part turn.",
                audio_storage_key=key_b_manifest,
                duration_seconds=b_dur,
                status="ready",
            )
        )
        total_dur += b_dur
        total_size += len(mp3_b0) + len(mp3_b1)

    key_c = f"books/{book.id}/podcasts/{ep.id}/segments/0002/c.mp3"
    storage.put_object(key_c, mp3_c, MP3_MEDIA_TYPE, upsert=True)
    c_dur = inspect_mp3_bytes(mp3_c).duration_seconds
    segs.append(
        PodcastSegment(
            id=uuid.uuid4(),
            episode_id=ep.id,
            segment_index=2 if include_multipart else 1,
            act_index=1,
            section_title="Act 2",
            host_role="host_a",
            host_name=host_a.name,
            speaker_id=host_a.speaker,
            text="Closing turn.",
            audio_storage_key=key_c,
            duration_seconds=c_dur,
            status="ready",
        )
    )
    total_dur = round(total_dur + c_dur, 3)
    total_size += len(mp3_c)

    db.add_all(segs)
    ep.progress_current = len(segs)
    ep.progress_total = len(segs)
    db.commit()
    db.refresh(ep)
    for seg in segs:
        db.refresh(seg)
    return ep, segs, total_dur, total_size


# ---------------------------------------------------------------------------
# 1. Assembly service: ordering, manifests, durations, idempotency, cleanup
# ---------------------------------------------------------------------------


def test_assemble_orders_acts_resolves_multipart_and_is_idempotent(db_factory, tmp_path: Path):
    settings = _settings(tmp_path)
    storage = FaultyStorage(settings)

    with db_factory() as db:
        ep, segs, expected_dur, expected_size = _seed_ready_for_finalizing(
            db, storage, settings, include_multipart=True
        )
        res = assemble_and_finalize_episode(
            db, episode_id=ep.id, owner_id=ep.owner_id, settings=settings, storage=storage
        )
        assert res.status == "ready"
        assert res.already_ready is False
        assert res.segment_count == 3
        assert res.part_count == 4  # 1 + 2 (multipart) + 1
        assert res.duration_seconds == pytest.approx(expected_dur, abs=0.01)
        assert res.size_bytes == expected_size

        raw_manifest = storage.read_object(res.manifest_key).decode("utf-8")
        manifest = json.loads(raw_manifest)
        assert manifest["schema_version"] == PODCAST_EPISODE_MANIFEST_VERSION
        assert manifest["assembly_mode"] == "ordered_playlist"
        assert "http://" not in raw_manifest and "https://" not in raw_manifest
        assert [s["segment_index"] for s in manifest["segments"]] == [0, 1, 2]
        assert [a["act_index"] for a in manifest["acts"]] == [0, 1]
        assert manifest["acts"][0]["segment_indices"] == [0, 1]
        assert manifest["acts"][1]["segment_indices"] == [2]
        assert len(manifest["segments"][1]["parts"]) == 2
        assert manifest["duration_seconds"] == pytest.approx(expected_dur, abs=0.01)

        db.refresh(ep)
        assert ep.status == "ready"
        assert ep.audio_storage_key == res.manifest_key
        assert ep.audio_format == "mp3"
        assert ep.duration_seconds == pytest.approx(expected_dur, abs=0.01)
        assert ep.size_bytes == expected_size
        assert ep.completed_at is not None

        # Idempotent retry does not rewrite storage.
        puts_before = storage.put_count
        res2 = assemble_and_finalize_episode(
            db, episode_id=ep.id, owner_id=ep.owner_id, settings=settings, storage=storage
        )
        assert res2.already_ready is True
        assert res2.manifest_key == res.manifest_key
        assert storage.put_count == puts_before


def test_assembly_missing_corrupt_and_upload_failure_preserve_ready_segments(db_factory, tmp_path: Path):
    settings = _settings(tmp_path)
    storage = FaultyStorage(settings)

    with db_factory() as db:
        ep, segs, _, _ = _seed_ready_for_finalizing(db, storage, settings, include_multipart=True)
        seg0_key = segs[0].audio_storage_key

        # Corrupt segment 0 bytes.
        saved_good = storage.read_object(seg0_key)
        storage.put_object(seg0_key, b"corrupt-audio", MP3_MEDIA_TYPE, upsert=True)
        with pytest.raises(PodcastAssemblyError, match="corrupt"):
            assemble_and_finalize_episode(
                db, episode_id=ep.id, owner_id=ep.owner_id, settings=settings, storage=storage
            )
        db.refresh(ep)
        assert ep.status == "failed"
        assert ep.failed_stage == "finalizing"
        assert ep.audio_storage_key is None
        db.refresh(segs[0])
        assert segs[0].status == "ready"
        assert segs[0].audio_storage_key == seg0_key

        # Restore valid audio, inject missing object for segment 2.
        storage.put_object(seg0_key, saved_good, MP3_MEDIA_TYPE, upsert=True)
        seg2_key = segs[2].audio_storage_key
        saved_seg2 = storage.read_object(seg2_key)
        storage.delete_objects([seg2_key])
        with pytest.raises(PodcastAssemblyError, match="missing from storage"):
            assemble_and_finalize_episode(
                db, episode_id=ep.id, owner_id=ep.owner_id, settings=settings, storage=storage
            )
        db.refresh(ep)
        assert ep.status == "failed"
        assert ep.failed_stage == "finalizing"

        # Restore segment 2, inject manifest upload failure then read-back mismatch.
        storage.put_object(seg2_key, saved_seg2, MP3_MEDIA_TYPE, upsert=True)
        storage.fail_next_put = StorageError("Upload failed", status_code=503)
        with pytest.raises(PodcastAssemblyError, match="Upload failed"):
            assemble_and_finalize_episode(
                db, episode_id=ep.id, owner_id=ep.owner_id, settings=settings, storage=storage
            )
        storage.corrupt_next_manifest_readback = True
        with pytest.raises(PodcastAssemblyError, match="integrity verification"):
            assemble_and_finalize_episode(
                db, episode_id=ep.id, owner_id=ep.owner_id, settings=settings, storage=storage
            )

        # Retry succeeds cleanly without re-synthesizing any segment!
        final = assemble_and_finalize_episode(
            db, episode_id=ep.id, owner_id=ep.owner_id, settings=settings, storage=storage
        )
        assert final.status == "ready"


def test_cleanup_unreferenced_segment_objects_is_strictly_scoped(db_factory, tmp_path: Path):
    settings = _settings(tmp_path)
    storage = FaultyStorage(settings)

    with db_factory() as db:
        ep, segs, _, _ = _seed_ready_for_finalizing(db, storage, settings, include_multipart=True)
        assemble_and_finalize_episode(
            db, episode_id=ep.id, owner_id=ep.owner_id, settings=settings, storage=storage
        )
        db.refresh(ep)

        orphan_key = f"books/{ep.book_id}/podcasts/{ep.id}/segments/0099/abandoned.mp3"
        outside_key = f"books/{ep.book_id}/book.epub"
        referenced_key = segs[0].audio_storage_key
        storage.put_object(orphan_key, b"old", MP3_MEDIA_TYPE, upsert=True)
        storage.put_object(outside_key, b"epub", "application/epub+zip", upsert=True)

        deleted = cleanup_unreferenced_segment_objects(
            db,
            episode=ep,
            storage=storage,
            candidate_keys=[orphan_key, outside_key, referenced_key],
        )
        assert deleted == [orphan_key]
        assert storage.read_object(outside_key) == b"epub"
        assert storage.read_object(referenced_key)


def test_assembly_lease_blocks_concurrent_and_reclaims_expired(db_factory, tmp_path: Path):
    settings = _settings(tmp_path)
    storage = FaultyStorage(settings)

    with db_factory() as db:
        ep, _, _, _ = _seed_ready_for_finalizing(db, storage, settings, include_multipart=False)
        ep.locked_until = datetime.now(timezone.utc) + timedelta(seconds=90)
        db.commit()

        with pytest.raises(PodcastAssemblyLockedError):
            assemble_and_finalize_episode(
                db, episode_id=ep.id, owner_id=ep.owner_id, settings=settings, storage=storage
            )

        ep.locked_until = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()
        res = assemble_and_finalize_episode(
            db, episode_id=ep.id, owner_id=ep.owner_id, settings=settings, storage=storage
        )
        assert res.status == "ready"


# ---------------------------------------------------------------------------
# 2. Backend API: auth, ownership, 100% gate, idempotency, bounded advance
# ---------------------------------------------------------------------------


def _make_api_client(
    db_factory,
    settings: Settings,
    storage: LocalStorageBackend,
    sarvam: FakeSarvamClient,
    tts: FakeTtsClient,
    user: AuthenticatedUser | None,
):
    def override_db():
        with db_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_backend] = lambda: storage
    app.dependency_overrides[get_sarvam_client] = lambda: sarvam
    app.dependency_overrides[get_sarvam_tts_client] = lambda: tts
    app.dependency_overrides[require_auth_when_enabled] = lambda: user
    return TestClient(app)


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


def test_api_enforces_auth_ownership_completion_and_no_duplicates(db_factory, tmp_path: Path):
    settings = _settings(tmp_path)
    storage = FaultyStorage(settings)
    owner_id = uuid.uuid4()
    other_id = uuid.uuid4()

    with db_factory() as db:
        book = Book(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title="API Book",
            author="Author",
            original_filename="api.epub",
            stored_file_path="books/api/book.epub",
            cover_path=None,
            detected_language="en-IN",
            language="en-IN",
        )
        db.add(book)
        db.flush()
        db.add(
            ReadingProgress(
                book_id=book.id,
                cfi="epubcfi(/6/14!/4/2/1:0)",
                chapter_href="ch9.xhtml",
                progress_percent=99.9,
            )
        )
        db.commit()
        book_id = book.id

    client_owner = _make_api_client(
        db_factory, settings, storage, FakeSarvamClient(), FakeTtsClient(),
        AuthenticatedUser(user_id=owner_id, email="owner@example.com"),
    )
    # 99.9% rejected (409).
    resp_99 = client_owner.post(f"/api/v1/books/{book_id}/podcasts", json={"duration_preset": "short"})
    assert resp_99.status_code == 409

    # Advance progress to exactly 100%.
    with db_factory() as db:
        prog = db.scalar(select(ReadingProgress).where(ReadingProgress.book_id == book_id))
        prog.progress_percent = 100.0
        db.commit()

    # First create -> 201.
    r1 = client_owner.post(
        f"/api/v1/books/{book_id}/podcasts",
        json={"duration_preset": "short", "language_code": "en-IN"},
    )
    assert r1.status_code == 201
    ep_id = r1.json()["episode_id"]
    assert r1.json()["status"] == "queued"
    assert r1.json()["reused_existing"] is False
    assert r1.json()["needs_more_processing"] is True
    assert r1.json()["duration_seconds"] is None

    # Duplicate create -> 200 reusing exact same episode.
    r2 = client_owner.post(
        f"/api/v1/books/{book_id}/podcasts",
        json={"duration_preset": "short", "language_code": "en-IN"},
    )
    assert r2.status_code == 200
    assert r2.json()["episode_id"] == ep_id
    assert r2.json()["reused_existing"] is True

    # Other user cannot view or advance.
    client_other = _make_api_client(
        db_factory, settings, storage, FakeSarvamClient(), FakeTtsClient(),
        AuthenticatedUser(user_id=other_id, email="other@example.com"),
    )
    assert client_other.get(f"/api/v1/books/{book_id}/podcasts/{ep_id}").status_code == 404
    assert client_other.post(f"/api/v1/books/{book_id}/podcasts/{ep_id}/advance").status_code == 404

    # Real auth check returns 401 when auth_required=True and no token provided.
    app.dependency_overrides.pop(require_auth_when_enabled, None)
    auth_settings = _settings(tmp_path, auth_required=True)
    app.dependency_overrides[get_settings] = lambda: auth_settings
    unauth = TestClient(app)
    assert unauth.get(f"/api/v1/books/{book_id}/podcasts/{ep_id}").status_code == 401


def test_api_bounded_advance_end_to_end_lifecycle(db_factory, tmp_path: Path, monkeypatch):
    settings = _settings(tmp_path)
    storage = FaultyStorage(settings)
    owner_id = uuid.uuid4()
    sarvam = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
    tts = FakeTtsClient()

    # Patch EPUB text extraction cleanly for the route unit test.
    import app.api.v1.endpoints.podcasts as podcasts_ep

    monkeypatch.setattr(
        podcasts_ep,
        "extract_full_book_text",
        lambda _bytes: ExtractedFullBookText(
            text="A complete story about choices.",
            chapters_included=10,
            characters_extracted=31,
        ),
    )

    with db_factory() as db:
        book = Book(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title="Lifecycle Novel",
            author="Author",
            original_filename="life.epub",
            stored_file_path="books/life/book.epub",
            cover_path=None,
            detected_language="en-IN",
            language="en-IN",
        )
        db.add(book)
        db.flush()
        db.add(
            ReadingProgress(
                book_id=book.id,
                cfi="epubcfi(/6/14!/4/2/1:0)",
                chapter_href="ch10.xhtml",
                progress_percent=100.0,
            )
        )
        storage.put_object(book.stored_file_path, b"fake-epub", "application/epub+zip", upsert=True)
        db.commit()
        book_id = book.id

    client = _make_api_client(
        db_factory, settings, storage, sarvam, tts,
        AuthenticatedUser(user_id=owner_id, email="owner@example.com"),
    )

    create_resp = client.post(
        f"/api/v1/books/{book_id}/podcasts",
        json={"duration_preset": "short", "language_code": "en-IN"},
    )
    assert create_resp.status_code == 201
    ep_id = create_resp.json()["episode_id"]

    # Step 1: scripting only (regression: attempt_count must increment ONCE, not twice).
    s1 = client.post(f"/api/v1/books/{book_id}/podcasts/{ep_id}/advance")
    assert s1.status_code == 200
    assert s1.json()["stage_executed"] == "scripting"
    assert s1.json()["episode"]["attempt_count"] == 1
    assert s1.json()["episode"]["status"] == "synthesizing"
    assert s1.json()["needs_more_processing"] is True
    assert s1.json()["episode"]["estimated_duration_seconds"] > 0
    assert s1.json()["episode"]["duration_seconds"] is None  # not ready yet!

    # Step 2..N: bounded synthesis batches (max_segments=4).
    synth_calls = 0
    while True:
        step = client.post(
            f"/api/v1/books/{book_id}/podcasts/{ep_id}/advance",
            json={"max_segments": 4, "max_subchunks": 6},
        )
        assert step.status_code == 200
        body = step.json()
        assert body["stage_executed"] == "synthesizing"
        synth_calls += 1
        assert body["episode"]["status"] != "ready"  # NEVER ready before finalizing!
        if body["episode"]["status"] == "finalizing":
            break
    assert synth_calls >= 2

    # Final step: finalizing -> ready.
    fin = client.post(f"/api/v1/books/{book_id}/podcasts/{ep_id}/advance")
    assert fin.status_code == 200
    assert fin.json()["stage_executed"] == "finalizing"
    assert fin.json()["episode"]["status"] == "ready"
    assert fin.json()["needs_more_processing"] is False
    assert fin.json()["episode"]["duration_seconds"] > 0
    assert fin.json()["episode"]["size_bytes"] > 0

    # Advancing a ready episode is a safe no-op.
    noop = client.post(f"/api/v1/books/{book_id}/podcasts/{ep_id}/advance")
    assert noop.status_code == 200
    assert noop.json()["stage_executed"] == "none"
    assert noop.json()["needs_more_processing"] is False

    # Episode history returns the ready episode.
    hist = client.get(f"/api/v1/books/{book_id}/podcasts")
    assert hist.status_code == 200
    assert len(hist.json()) == 1
    assert hist.json()[0]["episode_id"] == ep_id
    assert hist.json()[0]["status"] == "ready"

    # Playback manifest returns ordered acts, segments, real durations & local stream URLs.
    playback = client.get(f"/api/v1/books/{book_id}/podcasts/{ep_id}/playback")
    assert playback.status_code == 200
    pb = playback.json()
    assert pb["storage_mode"] == "authenticated_stream"
    assert pb["expires_in"] is None
    assert pb["duration_seconds"] == pytest.approx(fin.json()["episode"]["duration_seconds"])
    assert len(pb["acts"]) == 2
    assert [s["segment_index"] for s in pb["segments"]] == list(range(pb["segment_count"]))
    first_part_url = pb["segments"][0]["parts"][0]["audio_url"]
    assert first_part_url.endswith("/segments/0/parts/0/stream")
    assert "http://" not in first_part_url and "https://" not in first_part_url

    # Streaming endpoint returns valid private MP3 audio bytes.
    stream_resp = client.get(first_part_url)
    assert stream_resp.status_code == 200
    assert stream_resp.headers["content-type"] == "audio/mpeg"
    assert "private" in stream_resp.headers["cache-control"]
    assert inspect_mp3_bytes(stream_resp.content).frame_count > 0

    # Non-existent part -> 404.
    assert client.get(f"/api/v1/books/{book_id}/podcasts/{ep_id}/segments/0/parts/99/stream").status_code == 404


def _truncated_outline_response() -> str:
    payload = {
        "title": "Truncated Outline",
        "description": "This outline is missing its closing brace.",
        "acts": [
            {"title": "Act One", "summary": "Opening."},
            {"title": "Act Two", "summary": "Closing."},
        ],
    }
    return json.dumps(payload)[:-1]


def test_api_outline_repair_exhaustion_releases_lease_and_retry_recovers(
    db_factory, tmp_path: Path, monkeypatch
):
    settings = _settings(tmp_path)
    storage = FaultyStorage(settings)
    owner_id = uuid.uuid4()

    # Three truncated outline responses exhaust the bounded repair, then a valid
    # full script sequence allows the retried advance to succeed.
    sarvam = FakeSarvamClient(
        [_truncated_outline_response() for _ in range(3)]
        + _build_mock_llm_responses("short", "en-IN")
    )
    tts = FakeTtsClient()

    import app.api.v1.endpoints.podcasts as podcasts_ep

    monkeypatch.setattr(
        podcasts_ep,
        "extract_full_book_text",
        lambda _bytes: ExtractedFullBookText(
            text="A complete story about choices.",
            chapters_included=10,
            characters_extracted=31,
        ),
    )

    with db_factory() as db:
        book = Book(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title="Lease Recovery Novel",
            author="Author",
            original_filename="lease.epub",
            stored_file_path="books/lease/book.epub",
            cover_path=None,
            detected_language="en-IN",
            language="en-IN",
        )
        db.add(book)
        db.flush()
        db.add(
            ReadingProgress(
                book_id=book.id,
                cfi="epubcfi(/6/14!/4/2/1:0)",
                chapter_href="ch10.xhtml",
                progress_percent=100.0,
            )
        )
        storage.put_object(book.stored_file_path, b"fake-epub", "application/epub+zip", upsert=True)
        db.commit()
        book_id = book.id

    client = _make_api_client(
        db_factory, settings, storage, sarvam, tts,
        AuthenticatedUser(user_id=owner_id, email="owner@example.com"),
    )
    create_resp = client.post(
        f"/api/v1/books/{book_id}/podcasts",
        json={"duration_preset": "short", "language_code": "en-IN"},
    )
    assert create_resp.status_code == 201
    ep_id = create_resp.json()["episode_id"]

    advanced = client.post(f"/api/v1/books/{book_id}/podcasts/{ep_id}/advance")
    assert advanced.status_code == 422
    assert "Malformed JSON" in advanced.json()["detail"]

    with db_factory() as db:
        ep = db.get(PodcastEpisode, uuid.UUID(ep_id))
        assert ep is not None
        assert ep.status == "failed"
        assert ep.failed_stage == "scripting"  # retryable, not poisoned into a terminal state
        assert "Malformed JSON" in (ep.error_message or "")
        assert ep.locked_until is None  # lease released even though scripting failed
        assert ep.script_json is None
        segments = db.scalars(
            select(PodcastSegment).where(PodcastSegment.episode_id == uuid.UUID(ep_id))
        ).all()
        assert segments == []

    # Retrying the scripting stage reclaims the lease and completes successfully.
    retry = client.post(f"/api/v1/books/{book_id}/podcasts/{ep_id}/advance")
    assert retry.status_code == 200
    assert retry.json()["stage_executed"] == "scripting"
    assert retry.json()["episode"]["status"] == "synthesizing"


def test_api_act2_truncated_dialogue_recovers_and_persists(
    db_factory, tmp_path: Path, monkeypatch
):
    settings = _settings(tmp_path)
    storage = FaultyStorage(settings)
    owner_id = uuid.uuid4()

    # The first attempt truncates act 2; the bounded repair returns the valid
    # act 2, so the full script persists in the same attempt.
    responses = _build_mock_llm_responses("short", "en-IN")
    truncated_act2 = responses[2][:-60]
    sarvam = FakeSarvamClient(
        [responses[0], responses[1], truncated_act2, responses[2]]
    )
    tts = FakeTtsClient()

    import app.api.v1.endpoints.podcasts as podcasts_ep

    monkeypatch.setattr(
        podcasts_ep,
        "extract_full_book_text",
        lambda _bytes: ExtractedFullBookText(
            text="A complete story about choices.",
            chapters_included=10,
            characters_extracted=31,
        ),
    )

    with db_factory() as db:
        book = Book(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title="Dialogue Recovery Novel",
            author="Author",
            original_filename="dialogue.epub",
            stored_file_path="books/dialogue/book.epub",
            cover_path=None,
            detected_language="en-IN",
            language="en-IN",
        )
        db.add(book)
        db.flush()
        db.add(
            ReadingProgress(
                book_id=book.id,
                cfi="epubcfi(/6/14!/4/2/1:0)",
                chapter_href="ch10.xhtml",
                progress_percent=100.0,
            )
        )
        storage.put_object(book.stored_file_path, b"fake-epub", "application/epub+zip", upsert=True)
        db.commit()
        book_id = book.id

    client = _make_api_client(
        db_factory, settings, storage, sarvam, tts,
        AuthenticatedUser(user_id=owner_id, email="owner@example.com"),
    )
    create_resp = client.post(
        f"/api/v1/books/{book_id}/podcasts",
        json={"duration_preset": "short", "language_code": "en-IN"},
    )
    assert create_resp.status_code == 201
    ep_id = create_resp.json()["episode_id"]

    advanced = client.post(f"/api/v1/books/{book_id}/podcasts/{ep_id}/advance")
    assert advanced.status_code == 200
    assert advanced.json()["stage_executed"] == "scripting"
    assert advanced.json()["episode"]["status"] == "synthesizing"

    with db_factory() as db:
        ep = db.get(PodcastEpisode, uuid.UUID(ep_id))
        assert ep is not None
        assert ep.status == "synthesizing"
        assert ep.error_message is None
        assert ep.script_json is not None
        acts = json.loads(ep.script_json)["acts"]
        assert len(acts) == 2
        segments = db.scalars(
            select(PodcastSegment).where(PodcastSegment.episode_id == uuid.UUID(ep_id))
        ).all()
        assert len(segments) == sum(len(act["turns"]) for act in acts)


def test_playback_options_default_language_signed_urls_and_restrictions(db_factory, tmp_path: Path):
    from app.models.chat import ChatConversation

    settings = _settings(tmp_path)
    storage = FaultyStorage(settings)

    with db_factory() as db:
        ep, segs, expected_dur, _ = _seed_ready_for_finalizing(db, storage, settings, include_multipart=True)
        # While still 'finalizing', playback must reject with 409.
        owner_user = AuthenticatedUser(user_id=ep.owner_id, email="owner@example.com")
        client = _make_api_client(db_factory, settings, storage, FakeSarvamClient(), FakeTtsClient(), owner_user)
        assert client.get(f"/api/v1/books/{ep.book_id}/podcasts/{ep.id}/playback").status_code == 409

        # Options before 100% progress -> eligible=False, default follows Book Companion response_language.
        db.add(ChatConversation(book_id=ep.book_id, response_language="bn-IN"))
        db.add(
            ReadingProgress(
                book_id=ep.book_id,
                cfi="epubcfi(/6/14!/4/2/1:0)",
                chapter_href="ch9.xhtml",
                progress_percent=98.5,
            )
        )
        db.commit()
        book_id, ep_id, owner_id = ep.book_id, ep.id, ep.owner_id

    opts = client.get(f"/api/v1/books/{book_id}/podcasts/options")
    assert opts.status_code == 200
    body = opts.json()
    assert body["eligible"] is False
    assert body["required_percent"] == 100.0
    assert body["default_language_code"] == "bn-IN"
    assert len(body["languages"]) == 11

    # Finalize episode and test Supabase signed URL playback mode.
    with db_factory() as db:
        assemble_and_finalize_episode(db, episode_id=ep_id, owner_id=owner_id, settings=settings, storage=storage)

    class SignedUrlStorage(FaultyStorage):
        def create_signed_url(self, object_key: str, expires_in: int) -> str:
            return f"https://example.supabase.co/storage/v1/object/sign/bucket/{object_key}?token=short&exp={expires_in}"

    sb_settings = _settings(tmp_path, storage_backend="supabase", supabase_signed_url_expires_seconds=600)
    sb_storage = SignedUrlStorage(sb_settings)
    sb_client = _make_api_client(db_factory, sb_settings, sb_storage, FakeSarvamClient(), FakeTtsClient(), owner_user)

    pb_sb = sb_client.get(f"/api/v1/books/{book_id}/podcasts/{ep_id}/playback")
    assert pb_sb.status_code == 200
    data = pb_sb.json()
    assert data["storage_mode"] == "signed_url"
    assert data["expires_in"] == 600
    assert data["expires_at"] is not None
    assert data["duration_seconds"] == pytest.approx(expected_dur, abs=0.01)
    assert len(data["segments"][1]["parts"]) == 2
    assert "token=short&exp=600" in data["segments"][1]["parts"][1]["audio_url"]

    # Wrong owner rejected with 404.
    other_client = _make_api_client(
        db_factory, sb_settings, sb_storage, FakeSarvamClient(), FakeTtsClient(),
        AuthenticatedUser(user_id=uuid.uuid4(), email="other@example.com"),
    )
    assert other_client.get(f"/api/v1/books/{book_id}/podcasts/{ep_id}/playback").status_code == 404
    assert other_client.get(f"/api/v1/books/{book_id}/podcasts").status_code == 404
    assert other_client.get(f"/api/v1/books/{book_id}/podcasts/options").status_code == 404

    # Unauthenticated request returns 401 when auth_required=True.
    app.dependency_overrides.pop(require_auth_when_enabled, None)
    app.dependency_overrides[get_settings] = lambda: _settings(tmp_path, auth_required=True)
    assert TestClient(app).get(f"/api/v1/books/{book_id}/podcasts/{ep_id}/playback").status_code == 401


def test_api_active_scripting_lease_returns_409_and_expired_reclaims(db_factory, tmp_path: Path, monkeypatch):
    settings = _settings(tmp_path)
    storage = FaultyStorage(settings)
    owner_id = uuid.uuid4()
    import app.api.v1.endpoints.podcasts as podcasts_ep

    monkeypatch.setattr(
        podcasts_ep,
        "extract_full_book_text",
        lambda _bytes: ExtractedFullBookText(
            text="Story text.",
            chapters_included=3,
            characters_extracted=11,
        ),
    )

    with db_factory() as db:
        book = Book(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title="Lease Novel",
            author="Author",
            original_filename="lease.epub",
            stored_file_path="books/lease/book.epub",
            cover_path=None,
            detected_language="en-IN",
            language="en-IN",
        )
        db.add(book)
        db.flush()
        db.add(
            ReadingProgress(
                book_id=book.id,
                cfi="epubcfi(/6/14!/4/2/1:0)",
                chapter_href="ch10.xhtml",
                progress_percent=100.0,
            )
        )
        host_a, host_b = resolve_podcast_hosts("en-IN")
        ep = PodcastEpisode(
            id=uuid.uuid4(),
            book_id=book.id,
            owner_id=owner_id,
            duration_preset="short",
            language_code="en-IN",
            host_pair_key=get_podcast_host_pair_key((host_a, host_b)),
            status="scripting",
            locked_until=datetime.now(timezone.utc) + timedelta(seconds=90),
        )
        db.add(ep)
        storage.put_object(book.stored_file_path, b"epub", "application/epub+zip", upsert=True)
        db.commit()
        book_id, ep_id = book.id, ep.id

    client = _make_api_client(
        db_factory, settings, storage,
        FakeSarvamClient(_build_mock_llm_responses("short", "en-IN")),
        FakeTtsClient(),
        AuthenticatedUser(user_id=owner_id, email="owner@example.com"),
    )
    assert client.post(f"/api/v1/books/{book_id}/podcasts/{ep_id}/advance").status_code == 409

    # Expire lease (simulating interrupted serverless invocation) -> reclaims cleanly.
    with db_factory() as db:
        ep_row = db.get(PodcastEpisode, ep_id)
        ep_row.locked_until = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

    ok = client.post(f"/api/v1/books/{book_id}/podcasts/{ep_id}/advance")
    assert ok.status_code == 200
    assert ok.json()["stage_executed"] == "scripting"
    assert ok.json()["episode"]["status"] == "synthesizing"
