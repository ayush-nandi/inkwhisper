import json
import time
import uuid
from pathlib import Path

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.services.sarvam_tts import TtsSynthesisResult, get_sarvam_tts_client
from app.services.storage import compute_recap_audio_cache_hash
from tests.test_recap import build_multi_chapter_epub
from tests.test_tts import make_wav_bytes

TEST_SUPABASE_URL = "https://example-project.supabase.co"
TEST_SECRET_KEY = "sb_secret_dummy_audio_key_never_log"
TEST_BUCKET = "inkwhisper-books"
TEST_HS_SECRET = "dummy-hs256-jwt-secret-never-log-this-value-123456"
TEST_ISSUER = f"{TEST_SUPABASE_URL}/auth/v1"


def _make_auth_headers() -> dict:
    token = jwt.encode(
        {
            "sub": "11111111-1111-1111-1111-111111111111",
            "email": "reader@example.com",
            "role": "authenticated",
            "aud": "authenticated",
            "iss": TEST_ISSUER,
            "exp": int(time.time()) + 3600,
        },
        TEST_HS_SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


class SignedSupabaseTransport:
    """MockTransport supporting Supabase upload, authenticated read, and signed URLs."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.requests: list[httpx.Request] = []
        self.sign_counter = 0
        self.fail_upload = False
        self.fail_sign_after_upload = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        upload_prefix = f"/storage/v1/object/{TEST_BUCKET}/"
        sign_prefix = f"/storage/v1/object/sign/{TEST_BUCKET}/"
        auth_prefix = f"/storage/v1/object/authenticated/{TEST_BUCKET}/"

        if request.method == "POST" and path.startswith(sign_prefix):
            key = path[len(sign_prefix) :]
            if key not in self.objects:
                return httpx.Response(
                    400,
                    json={"statusCode": "404", "error": "not_found"},
                )
            if self.fail_sign_after_upload:
                return httpx.Response(500, json={"error": "sign failed"})
            self.sign_counter += 1
            return httpx.Response(
                200,
                json={"signedURL": f"/object/sign/{TEST_BUCKET}/{key}?token=tok-{self.sign_counter}"},
            )

        if request.method == "POST" and path.startswith(upload_prefix):
            if self.fail_upload:
                return httpx.Response(500, json={"error": "upload failed"})
            key = path[len(upload_prefix) :]
            self.objects[key] = (
                request.content,
                request.headers.get("content-type", "application/octet-stream"),
            )
            return httpx.Response(200, json={"Key": f"{TEST_BUCKET}/{key}"})

        if request.method == "GET" and path.startswith(auth_prefix):
            key = path[len(auth_prefix) :]
            entry = self.objects.get(key)
            if entry is None:
                return httpx.Response(404, json={"error": "not_found"})
            return httpx.Response(200, content=entry[0], headers={"content-type": entry[1]})

        return httpx.Response(404, json={"error": "unexpected"})


def _make_sqlite_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(
        bind=engine,
        class_=Session,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    return engine, factory


def _upload_and_complete(client: TestClient, percent: float = 100.0) -> tuple[str, str]:
    upload = client.post(
        "/api/v1/books",
        files={"file": ("complete.epub", build_multi_chapter_epub(), "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert upload.status_code == 201
    book_id = upload.json()["id"]
    cfi = "epubcfi(/6/10!/4/2/1:10)"
    prog = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": cfi, "chapter_href": "ch3.xhtml", "progress_percent": percent},
        headers=_make_auth_headers(),
    )
    assert prog.status_code == 200
    return book_id, cfi


@pytest.fixture
def supabase_audio_env(monkeypatch: pytest.MonkeyPatch):
    transport = SignedSupabaseTransport()
    real_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(transport), **kwargs
        ),
    )

    engine, session_factory = _make_sqlite_session_factory()
    settings = Settings(
        _env_file=None,
        storage_backend="supabase",
        supabase_url=TEST_SUPABASE_URL,
        supabase_secret_key=TEST_SECRET_KEY,
        supabase_storage_bucket=TEST_BUCKET,
        supabase_signed_url_expires_seconds=900,
        sarvam_api_key="dummy-sarvam-key",
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    tts_calls: list[str] = []
    sample_wav = make_wav_bytes(frame_count=200)

    class FakeTtsClient:
        def synthesize_text(self, text: str, **_kwargs: object) -> TtsSynthesisResult:
            tts_calls.append(text)
            return TtsSynthesisResult(
                audio_bytes=sample_wav,
                content_type="audio/wav",
                chunk_count=3,
            )

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_sarvam_tts_client] = lambda: FakeTtsClient()

    client = TestClient(app)
    try:
        yield client, transport, tts_calls, sample_wav, settings
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_full_recap_audio_cache_miss_uploads_and_cache_hit_skips_tts(
    supabase_audio_env,
) -> None:
    client, transport, tts_calls, sample_wav, _ = supabase_audio_env
    book_id, cfi = _upload_and_complete(client, 100.0)
    narration = "Full book recap of The Amber Lantern."

    # 1. Cache miss: synthesizes, uploads WAV with upsert=true, returns signed URL JSON.
    first = client.post(
        f"/api/v1/books/{book_id}/recap/full/audio",
        json={"text": narration, "cfi": cfi},
        headers=_make_auth_headers(),
    )
    assert first.status_code == 200
    body1 = first.json()
    assert body1["book_id"] == book_id
    assert body1["cached"] is False
    assert body1["content_type"] == "audio/wav"
    assert body1["expires_in"] == 900
    assert body1["expires_at"] is not None
    assert body1["size_bytes"] == len(sample_wav)
    assert body1["audio_url"].startswith(
        f"{TEST_SUPABASE_URL}/storage/v1/object/sign/{TEST_BUCKET}/books/{book_id}/recap-audio/"
    )
    assert "token=tok-1" in body1["audio_url"]
    assert TEST_SECRET_KEY not in first.text
    assert len(tts_calls) == 1

    # Verify upload headers (upsert=true, audio/wav, apikey only for sb_secret_).
    upload_reqs = [
        r for r in transport.requests if r.method == "POST" and "/recap-audio/" in r.url.path and "/sign/" not in r.url.path
    ]
    assert len(upload_reqs) == 1
    assert upload_reqs[0].headers["x-upsert"] == "true"
    assert upload_reqs[0].headers["content-type"] == "audio/wav"
    assert upload_reqs[0].headers["apikey"] == TEST_SECRET_KEY
    assert "authorization" not in upload_reqs[0].headers
    assert upload_reqs[0].content == sample_wav

    # 2. Cache hit: returns fresh signed URL without calling Sarvam TTS or uploading again.
    second = client.post(
        f"/api/v1/books/{book_id}/recap/full/audio",
        json={"text": narration, "cfi": cfi},
        headers=_make_auth_headers(),
    )
    assert second.status_code == 200
    body2 = second.json()
    assert body2["cached"] is True
    assert "token=tok-2" in body2["audio_url"]
    assert len(tts_calls) == 1
    upload_reqs_after = [
        r for r in transport.requests if r.method == "POST" and "/recap-audio/" in r.url.path and "/sign/" not in r.url.path
    ]
    assert len(upload_reqs_after) == 1


def test_cache_hash_changes_with_text_or_tts_settings() -> None:
    base = compute_recap_audio_cache_hash(
        text="Same recap text.",
        model="bulbul:v4-flash",
        speaker="shubh_en_audiobook",
        language_code="en-IN",
        output_format="wav",
    )
    diff_text = compute_recap_audio_cache_hash(
        text="Different recap text.",
        model="bulbul:v4-flash",
        speaker="shubh_en_audiobook",
        language_code="en-IN",
        output_format="wav",
    )
    diff_speaker = compute_recap_audio_cache_hash(
        text="Same recap text.",
        model="bulbul:v4-flash",
        speaker="other_speaker",
        language_code="en-IN",
        output_format="wav",
    )
    diff_model = compute_recap_audio_cache_hash(
        text="Same recap text.",
        model="bulbul:v3",
        speaker="shubh_en_audiobook",
        language_code="en-IN",
        output_format="wav",
    )
    assert len(base) == 32
    assert len({base, diff_text, diff_speaker, diff_model}) == 4


def test_full_recap_audio_upload_and_sign_failures(supabase_audio_env) -> None:
    client, transport, tts_calls, _, _ = supabase_audio_env
    book_id, cfi = _upload_and_complete(client, 100.0)

    transport.fail_upload = True
    upload_fail = client.post(
        f"/api/v1/books/{book_id}/recap/full/audio",
        json={"text": "Narration that fails upload.", "cfi": cfi},
        headers=_make_auth_headers(),
    )
    assert upload_fail.status_code == 502
    assert TEST_SECRET_KEY not in upload_fail.text
    assert len(tts_calls) == 1

    transport.fail_upload = False
    transport.fail_sign_after_upload = True
    sign_fail = client.post(
        f"/api/v1/books/{book_id}/recap/full/audio",
        json={"text": "Narration that fails sign.", "cfi": cfi},
        headers=_make_auth_headers(),
    )
    assert sign_fail.status_code == 502
    assert TEST_SECRET_KEY not in sign_fail.text


def test_full_recap_audio_rejects_incomplete_or_missing_books(supabase_audio_env) -> None:
    client, _, tts_calls, _, _ = supabase_audio_env

    missing = client.post(
        f"/api/v1/books/{uuid.uuid4()}/recap/full/audio",
        json={"text": "Hello."},
    )
    assert missing.status_code == 404

    book_id, cfi = _upload_and_complete(client, 50.0)
    incomplete = client.post(
        f"/api/v1/books/{book_id}/recap/full/audio",
        json={"text": "Hello.", "cfi": cfi},
        headers=_make_auth_headers(),
    )
    assert incomplete.status_code == 409
    assert tts_calls == []


def test_short_recap_audio_endpoint_remains_inline_wav(supabase_audio_env) -> None:
    client, transport, tts_calls, sample_wav, _ = supabase_audio_env
    book_id, cfi = _upload_and_complete(client, 100.0)

    resp = client.post(
        f"/api/v1/books/{book_id}/recap/audio",
        json={"text": "Short spoiler-free recap.", "cfi": cfi},
        headers=_make_auth_headers(),
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "audio/wav"
    assert resp.content == sample_wav
    assert len(tts_calls) == 1
    assert not any("/recap-audio/" in r.url.path for r in transport.requests)


def test_local_mode_caches_and_streams_full_recap_audio(tmp_path: Path) -> None:
    engine, session_factory = _make_sqlite_session_factory()
    settings = Settings(
        _env_file=None,
        storage_backend="local",
        storage_dir=str(tmp_path),
        sarvam_api_key="dummy-key",
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    tts_calls: list[str] = []
    sample_wav = make_wav_bytes(frame_count=150)

    class FakeTtsClient:
        def synthesize_text(self, text: str, **_kwargs: object) -> TtsSynthesisResult:
            tts_calls.append(text)
            return TtsSynthesisResult(
                audio_bytes=sample_wav,
                content_type="audio/wav",
                chunk_count=1,
            )

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_sarvam_tts_client] = lambda: FakeTtsClient()

    client = TestClient(app)
    try:
        book_id, cfi = _upload_and_complete(client, 100.0)
        first = client.post(
            f"/api/v1/books/{book_id}/recap/full/audio",
            json={"text": "Local full recap.", "cfi": cfi},
            headers=_make_auth_headers(),
        )
        assert first.status_code == 200
        data1 = first.json()
        assert data1["cached"] is False
        assert data1["expires_in"] is None
        assert data1["audio_url"].startswith(f"/api/v1/books/{book_id}/recap/full/audio/")

        stream = client.get(data1["audio_url"], headers=_make_auth_headers())
        assert stream.status_code == 200
        assert stream.headers["content-type"] == "audio/wav"
        assert stream.content == sample_wav

        second = client.post(
            f"/api/v1/books/{book_id}/recap/full/audio",
            json={"text": "Local full recap.", "cfi": cfi},
            headers=_make_auth_headers(),
        )
        assert second.status_code == 200
        assert second.json()["cached"] is True
        assert len(tts_calls) == 1

        bad_hash = client.get(f"/api/v1/books/{book_id}/recap/full/audio/not-a-valid-hash")
        assert bad_hash.status_code == 404
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_concurrent_tts_preserves_exact_wav_order_and_retries_transient_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64
    import io
    import struct
    import time
    import wave

    from app.services.sarvam_tts import SarvamTtsClient

    wav_chunk_1 = make_wav_bytes(frame_count=10, sample_value=111)
    wav_chunk_2 = make_wav_bytes(frame_count=10, sample_value=222)
    wav_chunk_3 = make_wav_bytes(frame_count=10, sample_value=333)
    attempts = {"1": 0, "2": 0, "3": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        text = body["text"]
        if "First sentence" in text:
            attempts["1"] += 1
            time.sleep(0.06)  # Finish LAST
            wav = wav_chunk_1
        elif "Second sentence" in text:
            attempts["2"] += 1
            if attempts["2"] == 1:
                return httpx.Response(429, headers={"retry-after": "0.01"}, json={"error": "rate"})
            time.sleep(0.02)
            wav = wav_chunk_2
        else:
            attempts["3"] += 1
            wav = wav_chunk_3  # Finish FIRST

        return httpx.Response(
            200,
            json={"audios": [base64.b64encode(wav).decode("ascii")]},
        )

    real_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
    )

    tts = SarvamTtsClient(
        Settings(
            _env_file=None,
            sarvam_api_key="unit-test-key",
            sarvam_tts_max_chars_per_chunk=45,
            sarvam_tts_max_chunks=5,
            sarvam_tts_max_concurrency=3,
            sarvam_max_retries=2,
            sarvam_retry_backoff_seconds=0.01,
        )
    )
    text = (
        "First sentence stays in chunk one.\n\n"
        "Second sentence stays in chunk two.\n\n"
        "Third sentence stays in chunk three."
    )
    result = tts.synthesize_text(text)

    assert result.chunk_count == 3
    assert attempts["2"] == 2
    with wave.open(io.BytesIO(result.audio_bytes), "rb") as wav_in:
        raw_frames = wav_in.readframes(wav_in.getnframes())
    assert len(raw_frames) == 60  # 30 frames * 2 bytes per sample
    assert raw_frames[0:20] == bytes([111]) * 20
    assert raw_frames[20:40] == bytes([222]) * 20
    assert raw_frames[40:60] == bytes([333 % 256]) * 20


def test_full_recap_audio_single_flight_deduplicates_concurrent_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    from concurrent.futures import ThreadPoolExecutor

    transport = SignedSupabaseTransport()
    real_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(transport), **kwargs
        ),
    )

    # Use a file-backed SQLite DB so concurrent threads do not share one connection.
    db_file = tmp_path / "concurrent_audio.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine,
        class_=Session,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    settings = Settings(
        _env_file=None,
        storage_backend="supabase",
        supabase_url=TEST_SUPABASE_URL,
        supabase_secret_key=TEST_SECRET_KEY,
        supabase_storage_bucket=TEST_BUCKET,
        supabase_signed_url_expires_seconds=900,
        sarvam_api_key="dummy-sarvam-key",
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    tts_calls: list[str] = []

    class SlowFakeTts:
        def synthesize_text(self, text: str, **_kwargs: object) -> TtsSynthesisResult:
            tts_calls.append(text)
            time.sleep(0.08)
            return TtsSynthesisResult(
                audio_bytes=make_wav_bytes(frame_count=120),
                content_type="audio/wav",
                chunk_count=2,
            )

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_sarvam_tts_client] = lambda: SlowFakeTts()

    client = TestClient(app)
    try:
        book_id, cfi = _upload_and_complete(client, 100.0)
        narration = "Concurrent deduplication full-book narration."

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(
                client.post,
                f"/api/v1/books/{book_id}/recap/full/audio",
                json={"text": narration, "cfi": cfi},
                headers=_make_auth_headers(),
            )
            f2 = pool.submit(
                client.post,
                f"/api/v1/books/{book_id}/recap/full/audio",
                json={"text": narration, "cfi": cfi},
                headers=_make_auth_headers(),
            )
            r1, r2 = f1.result(), f2.result()

        assert r1.status_code == 200
        assert r2.status_code == 200
        assert len(tts_calls) == 1
        assert {r1.json()["cached"], r2.json()["cached"]} == {False, True}
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_full_recap_audio_rejects_stale_text_when_saved_recap_exists(
    tmp_path: Path,
) -> None:
    from app.api.v1.endpoints.books import clear_full_book_recap_cache
    from app.services.sarvam import FullBookRecapResult, get_sarvam_client

    clear_full_book_recap_cache()
    engine, session_factory = _make_sqlite_session_factory()
    settings = Settings(
        _env_file=None,
        storage_backend="local",
        storage_dir=str(tmp_path),
        sarvam_api_key="dummy-key",
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    tts_calls: list[str] = []

    class FakeSarvamClient:
        def generate_full_book_recap(self, *, text: str, title: str, author: str | None = None, **_kwargs: object):
            return FullBookRecapResult(
                overall_story="Canonical overview.",
                major_events=["Event one."],
                character_development="Hero grows.",
                themes=["Trust"],
                ending="Peaceful ending.",
                narration_text="Canonical full-book narration text.",
                chunk_count=1,
            )

    class FakeTtsClient:
        def synthesize_text(self, text: str, **_kwargs: object) -> TtsSynthesisResult:
            tts_calls.append(text)
            return TtsSynthesisResult(
                audio_bytes=make_wav_bytes(frame_count=100),
                content_type="audio/wav",
                chunk_count=1,
            )

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_sarvam_client] = lambda: FakeSarvamClient()
    app.dependency_overrides[get_sarvam_tts_client] = lambda: FakeTtsClient()

    client = TestClient(app)
    try:
        book_id, cfi = _upload_and_complete(client, 100.0)
        recap_resp = client.post(
            f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
        )
        assert recap_resp.status_code == 200
        canonical = recap_resp.json()["narration_text"]

        # Stale/different text must be rejected before calling TTS.
        stale_resp = client.post(
            f"/api/v1/books/{book_id}/recap/full/audio",
            json={"text": "Outdated recap narration from an old tab.", "cfi": cfi},
            headers=_make_auth_headers(),
        )
        assert stale_resp.status_code == 409
        assert tts_calls == []

        # Exact matching saved narration succeeds even after in-memory cache clear.
        clear_full_book_recap_cache()
        ok_resp = client.post(
            f"/api/v1/books/{book_id}/recap/full/audio",
            json={"text": canonical, "cfi": cfi},
            headers=_make_auth_headers(),
        )
        assert ok_resp.status_code == 200
        assert tts_calls == [canonical]
    finally:
        clear_full_book_recap_cache()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_app_logger_enables_info_without_verbose_httpx_logs() -> None:
    import logging

    from app.main import _configure_app_logging

    _configure_app_logging()
    app_logger = logging.getLogger("app")
    assert app_logger.level == logging.INFO
    assert logging.getLogger("httpx").level != logging.INFO
    assert logging.getLogger("httpcore").level != logging.INFO
