import base64
import io
import json
import time
import uuid
import wave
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
from app.services.sarvam import get_sarvam_client
from app.services.sarvam_tts import (
    SarvamTtsClient,
    SarvamTtsError,
    TtsSynthesisResult,
    combine_wav_audio,
    get_sarvam_tts_client,
    split_text_for_tts,
)
from tests.test_recap import build_multi_chapter_epub

TEST_SUPABASE_URL = "https://auth-test.supabase.co"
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


def make_wav_bytes(
    *,
    frame_count: int = 220,
    framerate: int = 22050,
    nchannels: int = 1,
    sampwidth: int = 2,
    sample_value: int = 1,
) -> bytes:
    """Create a minimal valid PCM WAV byte sequence."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_out:
        wav_out.setnchannels(nchannels)
        wav_out.setsampwidth(sampwidth)
        wav_out.setframerate(framerate)
        unit = bytes([sample_value % 256]) * (nchannels * sampwidth)
        wav_out.writeframes(unit * frame_count)
    return buf.getvalue()


def read_wav_info(wav_bytes: bytes) -> tuple[int, int, int, int]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav_in:
        return (
            wav_in.getnchannels(),
            wav_in.getsampwidth(),
            wav_in.getframerate(),
            wav_in.getnframes(),
        )


@pytest.fixture
def tts_env(tmp_path: Path):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine,
        class_=Session,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    test_settings = Settings(
        _env_file=None,
        storage_dir=str(tmp_path),
        sarvam_api_key="dummy-tts-key",
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    llm_calls: list[str] = []
    tts_calls: list[str] = []
    sample_wav = make_wav_bytes(frame_count=160)

    class SpyLlmClient:
        def generate_recap(self, *, text: str, title: str, author: str | None = None, **_kwargs: object):
            llm_calls.append(text)
            raise AssertionError("LLM must not be called when generating audio!")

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
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_sarvam_client] = lambda: SpyLlmClient()
    app.dependency_overrides[get_sarvam_tts_client] = lambda: FakeTtsClient()

    client = TestClient(app)
    try:
        yield client, llm_calls, tts_calls, sample_wav
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _create_book_with_progress(client: TestClient, cfi: str = "epubcfi(/6/8!/4/2/1:20)") -> str:
    epub_bytes = build_multi_chapter_epub()
    upload = client.post(
        "/api/v1/books",
        files={"file": ("amber.epub", epub_bytes, "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert upload.status_code == 201
    book_id = upload.json()["id"]

    prog = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": cfi, "chapter_href": "ch2.xhtml", "progress_percent": 35.0},
        headers=_make_auth_headers(),
    )
    assert prog.status_code == 200
    return book_id


def test_recap_audio_endpoint_returns_wav_without_calling_llm(tts_env) -> None:
    client, llm_calls, tts_calls, sample_wav = tts_env
    cfi = "epubcfi(/6/8!/4/2/1:20)"
    book_id = _create_book_with_progress(client, cfi)
    recap_text = "Mira boarded the night train carrying an iron compass."

    resp = client.post(
        f"/api/v1/books/{book_id}/recap/audio",
        json={"text": recap_text, "cfi": cfi},
        headers=_make_auth_headers(),
    )

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "audio/wav"
    assert "inline" in resp.headers.get("content-disposition", "")
    assert resp.content == sample_wav
    assert tts_calls == [recap_text]
    assert llm_calls == []


def test_recap_audio_validates_book_progress_stale_cfi_and_blank_text(tts_env) -> None:
    client, llm_calls, tts_calls, _ = tts_env

    missing_book = client.post(
        f"/api/v1/books/{uuid.uuid4()}/recap/audio",
        json={"text": "Hello world.", "cfi": "epubcfi(/6/8!/4/2/1:5)"},
    )
    assert missing_book.status_code == 404

    upload = client.post(
        "/api/v1/books",
        files={"file": ("no-prog.epub", build_multi_chapter_epub(), "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    no_prog_book_id = upload.json()["id"]
    no_prog = client.post(
        f"/api/v1/books/{no_prog_book_id}/recap/audio",
        json={"text": "Some recap.", "cfi": "epubcfi(/6/8!/4/2/1:5)"},
        headers=_make_auth_headers(),
    )
    assert no_prog.status_code == 409

    book_id = _create_book_with_progress(client, "epubcfi(/6/8!/4/2/1:20)")
    stale_cfi = client.post(
        f"/api/v1/books/{book_id}/recap/audio",
        json={"text": "Old recap.", "cfi": "epubcfi(/6/6!/4/2/1:5)"},
        headers=_make_auth_headers(),
    )
    assert stale_cfi.status_code == 409
    assert "changed" in stale_cfi.json()["detail"].lower()

    blank_text = client.post(
        f"/api/v1/books/{book_id}/recap/audio",
        json={"text": "   \n\t  ", "cfi": "epubcfi(/6/8!/4/2/1:20)"},
        headers=_make_auth_headers(),
    )
    assert blank_text.status_code == 422

    assert tts_calls == []
    assert llm_calls == []


def test_sarvam_tts_client_sends_exact_payload_decodes_base64_and_logs_safely(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    wav_bytes = make_wav_bytes(frame_count=100)
    encoded = base64.b64encode(wav_bytes).decode("ascii")
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json={"request_id": "req-123", "audios": [encoded]},
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", mock_client)

    secret_key = "dummy-secret-tts-key-never-log"
    recap_secret_text = "UNIQUE_RECAP_SENTENCE_NEVER_LOG Mira unlocked the door."
    client = SarvamTtsClient(
        Settings(_env_file=None, sarvam_api_key=secret_key)
    )

    with caplog.at_level("INFO", logger="app.services.sarvam_tts"):
        result = client.synthesize_text(recap_secret_text)

    assert result.chunk_count == 1
    assert result.content_type == "audio/wav"
    assert result.audio_bytes == wav_bytes

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert str(req.url) == "https://api.sarvam.ai/text-to-speech"
    assert req.headers["api-subscription-key"] == secret_key
    body = json.loads(req.content.decode("utf-8"))
    assert body == {
        "text": recap_secret_text,
        "language_code": "en-IN",
        "model": "bulbul:v4-flash",
        "speaker": "shubh_en_audiobook",
        "output_audio_codec": "wav",
    }

    log_output = "\n".join(r.getMessage() for r in caplog.records)
    assert "status=200" in log_output
    assert "model=bulbul:v4-flash" in log_output
    assert "speaker=shubh_en_audiobook" in log_output
    assert "language=en-IN" in log_output
    assert secret_key not in log_output
    assert recap_secret_text not in log_output
    assert encoded[:24] not in log_output


def test_split_text_for_tts_preserves_order_and_limits_without_data_loss() -> None:
    text = (
        "Sentence one starts the journey. Sentence two continues down the road. "
        "Sentence three reveals the harbor.\n\n"
        "Paragraph two brings rain. The beacon flickers softly in the mist."
    )
    chunks = split_text_for_tts(text, max_chars=75)

    assert len(chunks) >= 2
    assert all(0 < len(c) <= 75 for c in chunks)

    # Every word must survive in exact original order with no loss or duplication.
    assert " ".join(chunks).split() == text.split()


def test_split_text_for_tts_handles_oversized_single_word() -> None:
    long_word = "A" * 130
    chunks = split_text_for_tts(long_word, max_chars=50)
    assert [len(c) for c in chunks] == [50, 50, 30]
    assert "".join(chunks) == long_word


def test_sarvam_tts_combines_multiple_wav_chunks_properly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunk_wavs = [
        make_wav_bytes(frame_count=120, sample_value=1),
        make_wav_bytes(frame_count=180, sample_value=2),
    ]
    sent_texts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sent_texts.append(body["text"])
        idx = len(sent_texts) - 1
        encoded = base64.b64encode(chunk_wavs[idx]).decode("ascii")
        return httpx.Response(200, json={"audios": [encoded]})

    real_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
    )

    client = SarvamTtsClient(
        Settings(
            _env_file=None,
            sarvam_api_key="unit-test-key",
            sarvam_tts_max_chars_per_chunk=50,
            sarvam_tts_max_chunks=5,
        )
    )
    text = (
        "First sentence stays inside chunk one.\n\n"
        "Second sentence lives inside chunk two."
    )
    result = client.synthesize_text(text)

    assert result.chunk_count == 2
    assert len(sent_texts) == 2
    assert "First sentence" in sent_texts[0]
    assert "Second sentence" in sent_texts[1]

    channels, sampwidth, framerate, total_frames = read_wav_info(result.audio_bytes)
    assert (channels, sampwidth, framerate) == (1, 2, 22050)
    assert total_frames == 300  # 120 + 180 frames combined properly (no duplicate headers)


def test_combine_wav_audio_rejects_incompatible_formats_and_corrupt_data() -> None:
    wav_22k = make_wav_bytes(frame_count=50, framerate=22050)
    wav_16k = make_wav_bytes(frame_count=50, framerate=16000)

    with pytest.raises(SarvamTtsError, match="incompatible"):
        combine_wav_audio([wav_22k, wav_16k])

    with pytest.raises(SarvamTtsError, match="invalid"):
        combine_wav_audio([b"not a wav file"])


def test_sarvam_tts_partial_failure_does_not_return_incomplete_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    first_wav = base64.b64encode(make_wav_bytes(frame_count=80)).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"audios": [first_wav]})
        return httpx.Response(500, json={"error": "upstream failure"})

    real_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
    )

    client = SarvamTtsClient(
        Settings(
            _env_file=None,
            sarvam_api_key="unit-test-key",
            sarvam_tts_max_chars_per_chunk=45,
            sarvam_tts_max_chunks=5,
        )
    )
    text = (
        "Chunk one works fine right here.\n\n"
        "Chunk two triggers an upstream failure."
    )
    with pytest.raises(SarvamTtsError) as exc_info:
        client.synthesize_text(text)

    assert calls == 2
    assert exc_info.value.status_code == 502


def test_sarvam_tts_handles_empty_invalid_base64_auth_timeout_and_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    no_key = SarvamTtsClient(Settings(_env_file=None, sarvam_api_key=""))
    with pytest.raises(SarvamTtsError) as no_key_exc:
        no_key.synthesize_text("Hello.")
    assert no_key_exc.value.status_code == 503

    client = SarvamTtsClient(
        Settings(
            _env_file=None,
            sarvam_api_key="unit-test-key",
            sarvam_tts_max_chars_per_chunk=20,
            sarvam_tts_max_chunks=2,
        )
    )
    with pytest.raises(SarvamTtsError) as empty_exc:
        client.synthesize_text("   ")
    assert empty_exc.value.status_code == 422

    with pytest.raises(SarvamTtsError) as limit_exc:
        client.synthesize_text("Word " * 20)
    assert limit_exc.value.status_code == 422

    real_client = httpx.Client

    def make_mock(handler):
        return lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(handler), **kwargs
        )

    # Empty audios list
    monkeypatch.setattr(httpx, "Client", make_mock(lambda r: httpx.Response(200, json={"audios": []})))
    with pytest.raises(SarvamTtsError) as exc:
        client.synthesize_text("Hello.")
    assert exc.value.status_code == 502

    # Invalid base64
    monkeypatch.setattr(httpx, "Client", make_mock(lambda r: httpx.Response(200, json={"audios": ["!!!not-base64!!!"]})))
    with pytest.raises(SarvamTtsError) as exc:
        client.synthesize_text("Hello.")
    assert exc.value.status_code == 502

    # Decoded bytes are not valid WAV
    bad_wav = base64.b64encode(b"plain text not wav").decode("ascii")
    monkeypatch.setattr(httpx, "Client", make_mock(lambda r: httpx.Response(200, json={"audios": [bad_wav]})))
    with pytest.raises(SarvamTtsError) as exc:
        client.synthesize_text("Hello.")
    assert exc.value.status_code == 502

    # Auth error
    monkeypatch.setattr(httpx, "Client", make_mock(lambda r: httpx.Response(401, json={"error": "unauthorized"})))
    with pytest.raises(SarvamTtsError) as exc:
        client.synthesize_text("Hello.")
    assert exc.value.status_code == 502

    # Timeout
    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("timed out")

    monkeypatch.setattr(httpx, "Client", make_mock(raise_timeout))
    with pytest.raises(SarvamTtsError) as exc:
        client.synthesize_text("Hello.")
    assert exc.value.status_code == 504


def test_tts_default_settings_and_2500_limit_validation() -> None:
    defaults = Settings(_env_file=None)
    assert defaults.sarvam_tts_api_url == "https://api.sarvam.ai/text-to-speech"
    assert defaults.sarvam_tts_model == "bulbul:v4-flash"
    assert defaults.sarvam_tts_speaker == "shubh_en_audiobook"
    assert defaults.sarvam_tts_language_code == "en-IN"
    assert defaults.sarvam_tts_output_format == "wav"
    assert defaults.sarvam_tts_max_chars_per_chunk <= 2500

    with pytest.raises(ValueError, match="2500"):
        Settings(_env_file=None, sarvam_tts_max_chars_per_chunk=2501)


def test_partial_recap_audio_replay_reuses_cache_regenerates_on_miss_and_handles_changes(
    tmp_path: Path,
) -> None:
    """Partial recap Listen checks cache first, skips TTS on hit, regenerates if evicted
    or text changes, and recovers cleanly after a TTS failure without touching text recaps."""
    import concurrent.futures

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, class_=Session, autocommit=False, autoflush=False)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    test_settings = Settings(
        _env_file=None,
        storage_backend="local",
        storage_dir=str(tmp_path),
        auth_required=True,
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
        sarvam_api_key="dummy-key",
    )

    wav_a = make_wav_bytes(frame_count=120, sample_value=3)
    wav_b = make_wav_bytes(frame_count=140, sample_value=7)
    calls: list[str] = []
    fail_next = {"flag": False}

    class CountingTts:
        def synthesize_text(self, text: str, *, language_code: str = "en-IN", speaker: str | None = None):
            calls.append(text)
            if fail_next["flag"]:
                fail_next["flag"] = False
                raise SarvamTtsError("Temporary TTS failure", status_code=502)
            # Slow briefly so concurrent requests exercise the inflight lock.
            time.sleep(0.05)
            data = wav_a if "version one" in text else wav_b
            return TtsSynthesisResult(
                audio_bytes=data,
                content_type="audio/wav",
                chunk_count=1,
                language_code=language_code,
                speaker=speaker,
            )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_sarvam_tts_client] = lambda: CountingTts()

    try:
        client = TestClient(app)
        headers = _make_auth_headers()
        epub_bytes = build_multi_chapter_epub()
        upload_resp = client.post(
            "/api/v1/books",
            headers=headers,
            files={"file": ("story.epub", epub_bytes, "application/epub+zip")},
        )
        assert upload_resp.status_code == 201
        book_id = upload_resp.json()["id"]
        cfi = "epubcfi(/6/2!/4/2/1:0)"
        prog_resp = client.put(
            f"/api/v1/books/{book_id}/progress",
            headers=headers,
            json={"cfi": cfi, "chapter_href": "ch1.xhtml", "progress_percent": 25.0},
        )
        assert prog_resp.status_code == 200

        msg_id = str(uuid.uuid4())

        # 1. TTS failure returns 502 and leaves retry possible.
        fail_next["flag"] = True
        r_fail = client.post(
            f"/api/v1/books/{book_id}/recap/audio",
            headers=headers,
            json={"text": "Recap version one.", "cfi": cfi, "message_id": msg_id},
        )
        assert r_fail.status_code == 502
        assert len(calls) == 1

        # 2. First successful Listen (including concurrent duplicate) calls TTS only once.
        def call_audio():
            return client.post(
                f"/api/v1/books/{book_id}/recap/audio",
                headers=headers,
                json={"text": "Recap version one.", "cfi": cfi, "message_id": msg_id},
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1, f2 = pool.submit(call_audio), pool.submit(call_audio)
            r1, r2 = f1.result(), f2.result()

        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.content == wav_a and r2.content == wav_a
        assert len(calls) == 2  # 1 failed + 1 successful coalesced
        assert {r1.headers.get("X-Audio-Cache-Hit"), r2.headers.get("X-Audio-Cache-Hit")} == {
            "false",
            "true",
        }
        hash_v1 = r1.headers["X-Audio-Cache-Hash"]

        # 3. Returning user clicks Listen again -> pure cache hit, zero new TTS calls.
        r_hit = call_audio()
        assert r_hit.status_code == 200
        assert r_hit.content == wav_a
        assert r_hit.headers.get("X-Audio-Cache-Hit") == "true"
        assert len(calls) == 2

        # 4. Changed recap text does NOT reuse stale audio.
        r_changed = client.post(
            f"/api/v1/books/{book_id}/recap/audio",
            headers=headers,
            json={"text": "Recap version two with new details.", "cfi": cfi, "message_id": msg_id},
        )
        assert r_changed.status_code == 200
        assert r_changed.content == wav_b
        assert r_changed.headers.get("X-Audio-Cache-Hit") == "false"
        assert r_changed.headers["X-Audio-Cache-Hash"] != hash_v1
        assert len(calls) == 3

        # 5. Cache eviction -> regenerates cleanly on demand without touching text recap.
        cached_file = tmp_path / "books" / book_id / "recap-audio" / f"{hash_v1}.wav"
        assert cached_file.exists()
        cached_file.unlink()
        r_regen = call_audio()
        assert r_regen.status_code == 200
        assert r_regen.content == wav_a
        assert r_regen.headers.get("X-Audio-Cache-Hit") == "false"
        assert len(calls) == 4
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
