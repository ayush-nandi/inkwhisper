import io
import json
import time
import uuid
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints.books import clear_full_book_recap_cache
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.services.epub_text import extract_full_book_text
from app.services.sarvam import (
    FullBookRecapResult,
    SarvamClient,
    SarvamServiceError,
    get_sarvam_client,
)
from app.services.sarvam_tts import TtsSynthesisResult, get_sarvam_tts_client
from tests.test_recap import build_multi_chapter_epub
from tests.test_tts import make_wav_bytes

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


def build_empty_readable_epub() -> bytes:
    """Create an EPUB containing only a navigation document (no readable story)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>""",
        )
        zf.writestr(
            "OEBPS/nav.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body><nav><p>TOC only</p></nav></body></html>""",
        )
        zf.writestr(
            "OEBPS/content.opf",
            """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Empty Book</dc:title></metadata>
  <manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/></manifest>
  <spine><itemref idref="nav"/></spine>
</package>""",
        )
    return buffer.getvalue()


@pytest.fixture
def full_recap_env(tmp_path: Path):
    clear_full_book_recap_cache()
    db_file = tmp_path / "dedup.db"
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
    test_settings = Settings(
        _env_file=None,
        storage_dir=str(tmp_path),
        sarvam_api_key="dummy-key",
        book_completion_threshold_percent=98.0,
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    captured_llm: list[dict] = []
    captured_tts: list[str] = []
    sample_wav = make_wav_bytes(frame_count=128)

    class FakeSarvamClient:
        def generate_full_book_recap(
            self,
            *,
            text: str,
            title: str,
            author: str | None = None,
            **_kwargs: object,
        ) -> FullBookRecapResult:
            captured_llm.append({"text": text, "title": title, "author": author})
            return FullBookRecapResult(
                overall_story="Mira uncovers the secret behind the amber lantern.",
                major_events=[
                    "Mira boards the night train.",
                    "She discovers the amber lantern clue.",
                    "The final twist reveals the traitor.",
                ],
                character_development="Mira grows from cautious traveler to decisive investigator.",
                themes=["Trust", "Identity"],
                ending="The crimson vault is exposed and Mira departs at dawn.",
                narration_text=(
                    "Full book recap of The Amber Lantern. "
                    "Mira uncovers the secret behind the amber lantern."
                ),
                chunk_count=2,
            )

    class FakeTtsClient:
        def synthesize_text(self, text: str, **_kwargs: object) -> TtsSynthesisResult:
            captured_tts.append(text)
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
    app.dependency_overrides[get_sarvam_client] = lambda: FakeSarvamClient()
    app.dependency_overrides[get_sarvam_tts_client] = lambda: FakeTtsClient()

    client = TestClient(app)
    try:
        yield client, captured_llm, captured_tts, sample_wav
    finally:
        clear_full_book_recap_cache()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _upload_book(client: TestClient, epub_bytes: bytes | None = None) -> str:
    payload = epub_bytes if epub_bytes is not None else build_multi_chapter_epub()
    resp = client.post(
        "/api/v1/books",
        files={"file": ("amber.epub", payload, "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert resp.status_code == 201
    return resp.json()["id"]


def _save_progress(client: TestClient, book_id: str, percent: float) -> str:
    cfi = "epubcfi(/6/10!/4/2/1:10)"
    resp = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": cfi, "chapter_href": "ch3.xhtml", "progress_percent": percent},
        headers=_make_auth_headers(),
    )
    assert resp.status_code == 200
    return cfi


def test_extract_full_book_text_respects_spine_order_and_skips_non_content() -> None:
    extracted = extract_full_book_text(build_multi_chapter_epub())

    assert extracted.chapters_included == 3
    assert "NAV_DOC_SHOULD_NOT_APPEAR" not in extracted.text
    assert "NONLINEAR_FRONT_SHOULD_NOT_APPEAR" not in extracted.text
    idx1 = extracted.text.index("FIRST_CHAPTER_MARKER")
    idx2 = extracted.text.index("AMBER_LANTERN_BEFORE")
    idx3 = extracted.text.index("LATER_CH3_SPOILER_OMEGA")
    assert idx1 < idx2 < idx3


@pytest.mark.parametrize("percent", [0.0, 50.0, 97.9])
def test_full_book_recap_rejects_incomplete_book(
    full_recap_env,
    percent: float,
) -> None:
    client, captured_llm, _, _ = full_recap_env
    book_id = _upload_book(client)
    _save_progress(client, book_id, percent)

    resp = client.post(
        f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
    )

    assert resp.status_code == 409
    assert "complete the book" in resp.json()["detail"].lower()
    assert captured_llm == []


def test_full_book_recap_missing_book_and_missing_progress(full_recap_env) -> None:
    client, captured_llm, _, _ = full_recap_env

    missing = client.post(f"/api/v1/books/{uuid.uuid4()}/recap/full")
    assert missing.status_code == 404

    book_id = _upload_book(client)
    no_prog = client.post(
        f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
    )
    assert no_prog.status_code == 409
    assert captured_llm == []


@pytest.mark.parametrize("percent", [98.0, 100.0])
def test_full_book_recap_succeeds_caches_and_integrates_with_tts(
    full_recap_env,
    percent: float,
) -> None:
    client, captured_llm, captured_tts, sample_wav = full_recap_env
    book_id = _upload_book(client)
    cfi = _save_progress(client, book_id, percent)

    first = client.post(
        f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
    )
    assert first.status_code == 200
    body = first.json()
    assert body["book_id"] == book_id
    assert body["title"] == "The Amber Lantern"
    assert body["chapters_included"] == 3
    assert body["chunk_count"] == 2
    assert body["cached"] is False
    assert body["overall_story"]
    assert len(body["major_events"]) == 3
    assert body["character_development"]
    assert body["themes"] == ["Trust", "Identity"]
    assert body["ending"]
    assert "LATER_CH3_SPOILER_OMEGA" in captured_llm[0]["text"]
    assert len(captured_llm) == 1

    # Second call reuses the cache without calling Sarvam LLM again.
    second = client.post(
        f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
    )
    assert second.status_code == 200
    assert second.json()["cached"] is True
    assert len(captured_llm) == 1

    # Full recap narration flows cleanly into the existing TTS endpoint.
    audio_resp = client.post(
        f"/api/v1/books/{book_id}/recap/audio",
        json={"text": body["narration_text"], "cfi": cfi},
        headers=_make_auth_headers(),
    )
    assert audio_resp.status_code == 200
    assert audio_resp.headers["content-type"] == "audio/wav"
    assert audio_resp.content == sample_wav
    assert captured_tts == [body["narration_text"]]
    assert len(captured_llm) == 1


def test_full_book_recap_handles_empty_epub_and_sarvam_failure(full_recap_env) -> None:
    client, captured_llm, _, _ = full_recap_env

    empty_book_id = _upload_book(client, build_empty_readable_epub())
    _save_progress(client, empty_book_id, 100.0)
    empty_resp = client.post(
        f"/api/v1/books/{empty_book_id}/recap/full", headers=_make_auth_headers()
    )
    assert empty_resp.status_code == 422
    assert "no readable story text" in empty_resp.json()["detail"].lower()
    assert captured_llm == []

    book_id = _upload_book(client)
    _save_progress(client, book_id, 100.0)

    class FailingSarvamClient:
        def generate_full_book_recap(self, *, text: str, title: str, author: str | None = None, **_kwargs: object):
            raise SarvamServiceError("Sarvam timed out.", status_code=504)

    app.dependency_overrides[get_sarvam_client] = lambda: FailingSarvamClient()
    fail_resp = client.post(
        f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
    )
    assert fail_resp.status_code == 504
    assert "timed out" in fail_resp.json()["detail"].lower()


def test_sarvam_full_book_chunking_aggregation_and_json_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []
    structured_json = json.dumps(
        {
            "overall_story": "A sweeping tale across three chapters.",
            "major_events": ["Departure", "Discovery", "Resolution"],
            "character_development": "The hero learns to trust allies.",
            "themes": ["Courage", "Memory"],
            "ending": "Peace returns to the valley.",
        }
    )

    def fake_post(self, url, headers=None, json=None):
        calls.append(json)
        user_msg = json["messages"][1]["content"]
        if "structured JSON" in user_msg:
            content = f"```json\n{structured_json}\n```"
        elif "Condense" in user_msg:
            content = "Condensed arc summary."
        else:
            content = "Detailed chapter summary exceeding chunk limit."
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ]
        }
        return resp

    monkeypatch.setattr(httpx.Client, "post", fake_post)

    client = SarvamClient(
        Settings(
            _env_file=None,
            sarvam_api_key="unit-test-key",
            sarvam_max_tokens=4096,
            sarvam_chunk_max_tokens=3000,
            recap_chunk_char_limit=65,
            full_book_max_chunks=10,
        )
    )
    text = (
        "CH1_START Mira leaves home with a rusted compass.\n\n"
        "CH2_MID Deep in the tunnel she finds the lantern.\n\n"
        "CH3_END The vault opens and the valley is saved."
    )

    result = client.generate_full_book_recap(text=text, title="Valley Book")

    assert result.chunk_count == 3
    assert result.overall_story == "A sweeping tale across three chapters."
    assert result.major_events == ["Departure", "Discovery", "Resolution"]
    assert result.themes == ["Courage", "Memory"]
    assert result.ending == "Peace returns to the valley."
    assert "Full book recap of Valley Book." in result.narration_text
    assert all(call["reasoning_effort"] == "none" for call in calls)
    assert calls[-1]["max_tokens"] == 4096
    assert all(call["max_tokens"] == 3000 for call in calls[:-1])

    # Confirm all three sections were summarized and passed in exact reading order.
    chunk_calls = [
        c["messages"][1]["content"]
        for c in calls
        if "Section:" in c["messages"][1]["content"]
    ]
    assert len(chunk_calls) == 3
    by_section = {
        int(msg.split("Section: ")[1].split(" of ")[0]): msg for msg in chunk_calls
    }
    assert "CH1_START" in by_section[1]
    assert "CH2_MID" in by_section[2]
    assert "CH3_END" in by_section[3]


def test_sarvam_full_book_rejects_excessive_chunks_and_falls_back_on_plain_prose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    over_limit_client = SarvamClient(
        Settings(
            _env_file=None,
            sarvam_api_key="unit-test-key",
            recap_chunk_char_limit=20,
            full_book_max_chunks=2,
        )
    )
    with pytest.raises(SarvamServiceError) as exc_info:
        over_limit_client.generate_full_book_recap(
            text="\n\n".join(f"Paragraph number {i} content" for i in range(6)),
            title="Huge Novel",
        )
    assert exc_info.value.status_code == 422

    def fake_plain_post(self, url, headers=None, json=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": "A plain prose recap of the entire story.",
                    },
                }
            ]
        }
        return resp

    monkeypatch.setattr(httpx.Client, "post", fake_plain_post)
    single_client = SarvamClient(
        Settings(_env_file=None, sarvam_api_key="unit-test-key")
    )
    fallback = single_client.generate_full_book_recap(
        text="Short complete story.",
        title="Short Tale",
    )
    assert fallback.overall_story == "A plain prose recap of the entire story."
    assert fallback.narration_text == "A plain prose recap of the entire story."
    assert fallback.chunk_count == 1


def test_full_book_recap_persistent_cache_survives_restart(tmp_path: Path) -> None:
    clear_full_book_recap_cache()
    db_file = tmp_path / "dedup.db"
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
        storage_backend="local",
        storage_dir=str(tmp_path),
        sarvam_api_key="dummy-key",
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    llm_calls = 0

    class CountingSarvamClient:
        def generate_full_book_recap(
            self, *, text: str, title: str, author: str | None = None, **_kwargs: object
        ) -> FullBookRecapResult:
            nonlocal llm_calls
            llm_calls += 1
            return FullBookRecapResult(
                overall_story="Saved across restarts.",
                major_events=["Event A", "Event B"],
                character_development="Clear growth.",
                themes=["Persistence"],
                ending="Satisfying finale.",
                narration_text="Saved across restarts narration.",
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
    app.dependency_overrides[get_sarvam_client] = lambda: CountingSarvamClient()

    client = TestClient(app)
    try:
        upload = client.post(
            "/api/v1/books",
            files={
                "file": (
                    "persist.epub",
                    build_multi_chapter_epub(),
                    "application/epub+zip",
                )
            },
            headers=_make_auth_headers(),
        )
        book_id = upload.json()["id"]
        client.put(
            f"/api/v1/books/{book_id}/progress",
            json={
                "cfi": "epubcfi(/6/10!/4/2/1:10)",
                "chapter_href": "ch3.xhtml",
                "progress_percent": 100.0,
            },
            headers=_make_auth_headers(),
        )

        # Before generation, GET returns 404 without calling LLM.
        before = client.get(
            f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
        )
        assert before.status_code == 404
        assert llm_calls == 0

        # First POST generates and persists JSON cache.
        first = client.post(
            f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
        )
        assert first.status_code == 200
        assert first.json()["cached"] is False
        assert llm_calls == 1

        # Simulate backend restart / Vercel cold start by clearing in-memory cache.
        clear_full_book_recap_cache()

        # GET loads from persistent storage cache with zero LLM calls.
        reopened = client.get(
            f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
        )
        assert reopened.status_code == 200
        assert reopened.json()["cached"] is True
        assert reopened.json()["overall_story"] == "Saved across restarts."
        assert llm_calls == 1

        # POST after cold start also hits persistent cache with zero LLM calls.
        clear_full_book_recap_cache()
        second = client.post(
            f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
        )
        assert second.status_code == 200
        assert second.json()["cached"] is True
        assert second.json()["narration_text"] == "Saved across restarts narration."
        assert llm_calls == 1
    finally:
        clear_full_book_recap_cache()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_full_book_concurrent_chunks_preserve_exact_order_and_retry_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    synthesis_input_holder: list[str] = []
    attempts_by_section: dict[str, int] = {}

    def fake_post(self, url, headers=None, json=None):
        user_msg = json["messages"][1]["content"]
        if "structured JSON" in user_msg:
            synthesis_input_holder.append(user_msg)
            content = '{"overall_story":"Ordered.","major_events":["One"],"character_development":"Steady.","themes":["Order"],"ending":"Done."}'
        elif "Condense" in user_msg:
            content = "CONDENSED"
        else:
            section_marker = user_msg.split("Section: ")[1].split(" of ")[0]
            attempts_by_section[section_marker] = attempts_by_section.get(section_marker, 0) + 1
            # Simulate out-of-order completion AND one transient 429 on section 2.
            if section_marker == "2" and attempts_by_section["2"] == 1:
                resp_429 = MagicMock()
                resp_429.status_code = 429
                resp_429.headers = {"retry-after": "0.01"}
                return resp_429
            if section_marker == "1":
                time.sleep(0.06)
            elif section_marker == "2":
                time.sleep(0.03)
            content = f"SUMMARY_{section_marker}"

        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ]
        }
        return resp

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    client = SarvamClient(
        Settings(
            _env_file=None,
            sarvam_api_key="unit-test-key",
            recap_chunk_char_limit=80,
            recap_llm_max_concurrency=3,
            sarvam_max_retries=2,
            sarvam_retry_backoff_seconds=0.01,
            full_book_max_chunks=10,
        )
    )
    text = (
        "CHUNK_ONE alpha beta gamma delta epsilon zeta eta theta iota.\n\n"
        "CHUNK_TWO kappa lambda mu nu xi omicron pi rho sigma tau upsilon.\n\n"
        "CHUNK_THREE phi chi psi omega alpha beta gamma delta epsilon zeta."
    )
    result = client.generate_full_book_recap(text=text, title="Ordered Book")
    assert result.chunk_count == 3
    assert attempts_by_section["2"] == 2
    assert len(synthesis_input_holder) == 1
    combined = synthesis_input_holder[0]
    assert combined.index("Section 1: SUMMARY_1") < combined.index("Section 2: SUMMARY_2")
    assert combined.index("Section 2: SUMMARY_2") < combined.index("Section 3: SUMMARY_3")


def test_full_book_rate_limit_exhausted_returns_429_and_never_caches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_full_book_recap_cache()
    db_file = tmp_path / "dedup.db"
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
        storage_backend="local",
        storage_dir=str(tmp_path),
        sarvam_api_key="dummy-key",
        sarvam_max_retries=1,
        sarvam_retry_backoff_seconds=0.01,
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
    )

    real_post = httpx.Client.post

    def always_429(self, url, *args, **kwargs):
        if "sarvam.ai" not in str(url):
            return real_post(self, url, *args, **kwargs)
        resp = MagicMock()
        resp.status_code = 429
        resp.headers = {"retry-after": "0.01"}
        return resp

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: settings

    client = TestClient(app)
    try:
        upload = client.post(
            "/api/v1/books",
            files={
                "file": (
                    "ratelimit.epub",
                    build_multi_chapter_epub(),
                    "application/epub+zip",
                )
            },
            headers=_make_auth_headers(),
        )
        book_id = upload.json()["id"]
        client.put(
            f"/api/v1/books/{book_id}/progress",
            json={
                "cfi": "epubcfi(/6/10!/4/2/1:10)",
                "chapter_href": "ch3.xhtml",
                "progress_percent": 100.0,
            },
            headers=_make_auth_headers(),
        )

        # Patch only Sarvam POST calls after TestClient setup requests finish.
        monkeypatch.setattr(httpx.Client, "post", always_429)
        resp = client.post(
            f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
        )
        assert resp.status_code == 429
        assert "rate limit" in resp.json()["detail"].lower()

        # Verify nothing was cached in memory or on disk.
        assert client.get(
            f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers(),
        ).status_code == 404
    finally:
        clear_full_book_recap_cache()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_full_book_recap_single_flight_deduplicates_concurrent_requests(
    tmp_path: Path,
) -> None:
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    clear_full_book_recap_cache()
    db_file = tmp_path / "dedup.db"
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
        storage_backend="local",
        storage_dir=str(tmp_path),
        sarvam_api_key="dummy-key",
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    call_count = 0
    count_lock = threading.Lock()

    class SlowSarvamClient:
        def generate_full_book_recap(
            self, *, text: str, title: str, author: str | None = None, **_kwargs: object
        ) -> FullBookRecapResult:
            nonlocal call_count
            with count_lock:
                call_count += 1
            time.sleep(0.08)
            return FullBookRecapResult(
                overall_story="Deduplicated result.",
                major_events=["Once"],
                character_development="Consistent.",
                themes=["Efficiency"],
                ending="Done.",
                narration_text="Deduplicated narration.",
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
    app.dependency_overrides[get_sarvam_client] = lambda: SlowSarvamClient()

    client = TestClient(app)
    try:
        upload = client.post(
            "/api/v1/books",
            files={
                "file": (
                    "dedup.epub",
                    build_multi_chapter_epub(),
                    "application/epub+zip",
                )
            },
            headers=_make_auth_headers(),
        )
        book_id = upload.json()["id"]
        client.put(
            f"/api/v1/books/{book_id}/progress",
            json={
                "cfi": "epubcfi(/6/10!/4/2/1:10)",
                "chapter_href": "ch3.xhtml",
                "progress_percent": 100.0,
            },
            headers=_make_auth_headers(),
        )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(
                client.post,
                f"/api/v1/books/{book_id}/recap/full",
                headers=_make_auth_headers(),
            )
            f2 = pool.submit(
                client.post,
                f"/api/v1/books/{book_id}/recap/full",
                headers=_make_auth_headers(),
            )
            r1, r2 = f1.result(), f2.result()

        assert r1.status_code == 200
        assert r2.status_code == 200
        assert call_count == 1
        assert {r1.json()["cached"], r2.json()["cached"]} == {False, True}
    finally:
        clear_full_book_recap_cache()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()
