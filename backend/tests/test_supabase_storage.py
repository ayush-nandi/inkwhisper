import json
import time
import uuid
from pathlib import Path

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints.books import clear_full_book_recap_cache
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.book import Book
from app.services.sarvam import (
    FullBookRecapResult,
    RecapGenerationResult,
    get_sarvam_client,
)
from app.services.sarvam_tts import TtsSynthesisResult, get_sarvam_tts_client
from app.services.storage import (
    StorageError,
    StorageNotFoundError,
    SupabaseStorageBackend,
)
from tests.test_books import SAMPLE_PNG, build_test_epub
from tests.test_recap import build_multi_chapter_epub
from tests.test_tts import make_wav_bytes

TEST_SUPABASE_URL = "https://example-project.supabase.co"
TEST_SECRET_KEY = "sb_secret_dummy_test_key_never_log"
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


class InMemorySupabaseTransport:
    """MockTransport emulating private Supabase Storage REST endpoints."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.requests: list[httpx.Request] = []
        self.fail_on_upload_suffix: str | None = None
        self.fail_status: int = 500
        self.raise_timeout: bool = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)

        if self.raise_timeout:
            raise httpx.TimeoutException("storage timeout")

        path = request.url.path
        upload_prefix = f"/storage/v1/object/{TEST_BUCKET}/"
        sign_prefix = f"/storage/v1/object/sign/{TEST_BUCKET}/"
        auth_prefix = f"/storage/v1/object/authenticated/{TEST_BUCKET}/"
        bucket_url = f"/storage/v1/object/{TEST_BUCKET}"

        if request.method == "POST" and path.startswith(sign_prefix):
            key = path[len(sign_prefix) :]
            if key not in self.objects:
                return httpx.Response(
                    400,
                    json={"statusCode": "404", "error": "not_found", "message": "Object not found"},
                )
            return httpx.Response(
                200,
                json={"signedURL": f"/object/sign/{TEST_BUCKET}/{key}?token=signed-cover-tok"},
            )

        if request.method == "POST" and path.startswith(upload_prefix):
            key = path[len(upload_prefix) :]
            if self.fail_on_upload_suffix and key.endswith(self.fail_on_upload_suffix):
                return httpx.Response(self.fail_status, json={"error": "upload failed"})
            self.objects[key] = (
                request.content,
                request.headers.get("content-type", "application/octet-stream"),
            )
            return httpx.Response(200, json={"Key": f"{TEST_BUCKET}/{key}"})

        if request.method == "GET" and path.startswith(auth_prefix):
            key = path[len(auth_prefix) :]
            entry = self.objects.get(key)
            if entry is None:
                return httpx.Response(
                    400,
                    json={"statusCode": "404", "error": "not_found", "message": "Object not found"},
                )
            data, content_type = entry
            return httpx.Response(200, content=data, headers={"content-type": content_type})

        if request.method == "DELETE" and path == bucket_url:
            body = json.loads(request.content.decode("utf-8"))
            removed = []
            for key in body.get("prefixes", []):
                if key in self.objects:
                    del self.objects[key]
                    removed.append({"name": key})
            return httpx.Response(200, json=removed)

        return httpx.Response(404, json={"error": "unexpected route"})


@pytest.fixture
def supabase_env(monkeypatch: pytest.MonkeyPatch):
    clear_full_book_recap_cache()
    transport = InMemorySupabaseTransport()
    real_client = httpx.Client

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(transport), **kwargs
        ),
    )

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
        storage_backend="supabase",
        supabase_url=TEST_SUPABASE_URL,
        supabase_secret_key=TEST_SECRET_KEY,
        supabase_storage_bucket=TEST_BUCKET,
        sarvam_api_key="dummy-sarvam-key",
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    captured_recap_texts: list[str] = []
    captured_full_texts: list[str] = []
    sample_wav = make_wav_bytes(frame_count=80)

    class FakeSarvamClient:
        def generate_recap(self, *, text: str, title: str, author: str | None = None, **_kwargs: object):
            captured_recap_texts.append(text)
            return RecapGenerationResult(recap="Spoiler-free recap.", chunk_count=1)

        def generate_full_book_recap(
            self, *, text: str, title: str, author: str | None = None, **_kwargs: object
        ):
            captured_full_texts.append(text)
            return FullBookRecapResult(
                overall_story="Full overview.",
                major_events=["Event one"],
                character_development="Hero grows.",
                themes=["Trust"],
                ending="Resolution.",
                narration_text="Full book recap narration.",
                chunk_count=1,
            )

    class FakeTtsClient:
        def synthesize_text(self, text: str, **_kwargs: object) -> TtsSynthesisResult:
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
        yield client, transport, session_factory, captured_recap_texts, captured_full_texts, sample_wav
    finally:
        clear_full_book_recap_cache()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_supabase_upload_with_cover_and_end_to_end_reader_recaps(supabase_env) -> None:
    client, transport, session_factory, recap_texts, full_texts, sample_wav = supabase_env
    epub_bytes = build_multi_chapter_epub()
    # Add cover test via separate EPUB with PNG cover.
    cover_epub = build_test_epub(
        title="Cloud Novel",
        authors=["Ada Lovelace"],
        cover_bytes=SAMPLE_PNG,
        cover_mode="epub3",
    )

    upload_resp = client.post(
        "/api/v1/books",
        files={"file": ("cloud.epub", cover_epub, "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert upload_resp.status_code == 201
    payload = upload_resp.json()
    book_id = payload["id"]
    assert payload["cover_url"].startswith(
        f"{TEST_SUPABASE_URL}/storage/v1/object/sign/{TEST_BUCKET}/books/{book_id}/cover.png"
    )
    assert "token=" in payload["cover_url"]
    assert "stored_file_path" not in payload
    assert "cover_path" not in payload
    assert TEST_SECRET_KEY not in str(payload)

    epub_key = f"books/{book_id}/book.epub"
    cover_key = f"books/{book_id}/cover.png"
    assert epub_key in transport.objects
    assert cover_key in transport.objects
    assert transport.objects[epub_key][1] == "application/epub+zip"
    assert transport.objects[cover_key][1] == "image/png"

    # Secret key must be sent in apikey header, NOT Authorization Bearer.
    post_reqs = [
        r for r in transport.requests if r.method == "POST" and "/sign/" not in r.url.path
    ]
    assert len(post_reqs) == 2
    for req in post_reqs:
        assert req.headers["apikey"] == TEST_SECRET_KEY
        assert "authorization" not in req.headers
        assert req.headers["x-upsert"] == "false"

    # DB stores persistent object keys, never signed URLs.
    with session_factory() as db:
        book = db.get(Book, uuid.UUID(book_id))
        assert book is not None
        assert book.stored_file_path == epub_key
        assert book.cover_path == cover_key

    # Cover and EPUB stream back cleanly from the private authenticated endpoint.
    cover_resp = client.get(
        f"/api/v1/books/{book_id}/cover", headers=_make_auth_headers()
    )
    assert cover_resp.status_code == 200
    assert cover_resp.headers["content-type"] == "image/png"
    assert cover_resp.content == SAMPLE_PNG

    file_resp = client.get(
        f"/api/v1/books/{book_id}/file", headers=_make_auth_headers()
    )
    assert file_resp.status_code == 200
    assert file_resp.headers["content-type"] == "application/epub+zip"
    assert file_resp.content == cover_epub

    # Replace stored EPUB with multi-chapter fixture to verify reader + recaps end to end.
    transport.objects[epub_key] = (epub_bytes, "application/epub+zip")
    ch2_prefix = "Chapter two begins. AMBER_LANTERN_BEFORE"
    cfi = f"epubcfi(/6/8!/4/2/1:{len(ch2_prefix)})"
    prog = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": cfi, "chapter_href": "ch2.xhtml", "progress_percent": 50.0},
        headers=_make_auth_headers(),
    )
    assert prog.status_code == 200

    recap_resp = client.post(
        f"/api/v1/books/{book_id}/recap", headers=_make_auth_headers()
    )
    assert recap_resp.status_code == 200
    assert "AMBER_LANTERN_BEFORE" in recap_texts[0]
    assert "CRIMSON_VAULT_SPOILER" not in recap_texts[0]

    audio_resp = client.post(
        f"/api/v1/books/{book_id}/recap/audio",
        json={"text": recap_resp.json()["recap"], "cfi": cfi},
        headers=_make_auth_headers(),
    )
    assert audio_resp.status_code == 200
    assert audio_resp.content == sample_wav

    # Complete book -> full-book recap reads full EPUB from Supabase Storage.
    client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": "epubcfi(/6/10!/4/2/1:5)", "chapter_href": "ch3.xhtml", "progress_percent": 100.0},
        headers=_make_auth_headers(),
    )
    full_resp = client.post(
        f"/api/v1/books/{book_id}/recap/full", headers=_make_auth_headers()
    )
    assert full_resp.status_code == 200
    assert "LATER_CH3_SPOILER_OMEGA" in full_texts[0]


def test_supabase_upload_without_cover(supabase_env) -> None:
    client, transport, session_factory, _, _, _ = supabase_env
    epub_bytes = build_test_epub(title="No Cover Book", cover_bytes=None)

    resp = client.post(
        "/api/v1/books",
        files={"file": ("nocover.epub", epub_bytes, "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert resp.status_code == 201
    book_id = resp.json()["id"]
    assert resp.json()["cover_url"] is None
    assert list(transport.objects.keys()) == [f"books/{book_id}/book.epub"]

    with session_factory() as db:
        book = db.get(Book, uuid.UUID(book_id))
        assert book is not None
        assert book.cover_path is None

    cover_resp = client.get(f"/api/v1/books/{book_id}/cover")
    assert cover_resp.status_code == 404


def test_supabase_cover_upload_failure_cleans_up_epub(
    supabase_env,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, transport, session_factory, _, _, _ = supabase_env
    transport.fail_on_upload_suffix = "cover.png"
    transport.fail_status = 500

    cover_epub = build_test_epub(title="Fail Cover", cover_bytes=SAMPLE_PNG)
    with caplog.at_level("WARNING", logger="app.services.storage"):
        resp = client.post(
            "/api/v1/books",
            files={"file": ("fail-cover.epub", cover_epub, "application/epub+zip")},
            headers=_make_auth_headers(),
        )

    assert resp.status_code == 502
    assert TEST_SECRET_KEY not in resp.text
    assert transport.objects == {}  # EPUB was cleaned up after cover upload failed
    assert any(r.method == "DELETE" for r in transport.requests)

    with session_factory() as db:
        assert db.scalars(select(Book)).all() == []

    log_output = "\n".join(r.getMessage() for r in caplog.records)
    assert TEST_SECRET_KEY not in log_output


def test_supabase_db_failure_after_upload_cleans_up_all_objects(supabase_env) -> None:
    client, transport, _, _, _, _ = supabase_env
    cover_epub = build_test_epub(title="DB Fail", cover_bytes=SAMPLE_PNG)

    class FailingSession:
        def add(self, obj) -> None:
            pass

        def commit(self) -> None:
            raise OperationalError("INSERT", {}, Exception("db down"))

        def rollback(self) -> None:
            pass

        def refresh(self, obj) -> None:
            pass

        def close(self) -> None:
            pass

    app.dependency_overrides[get_db] = lambda: FailingSession()
    resp = client.post(
        "/api/v1/books",
        files={"file": ("db-fail.epub", cover_epub, "application/epub+zip")},
        headers=_make_auth_headers(),
    )

    assert resp.status_code == 500
    assert transport.objects == {}  # Both EPUB and cover deleted
    delete_reqs = [r for r in transport.requests if r.method == "DELETE"]
    assert len(delete_reqs) == 1
    prefixes = json.loads(delete_reqs[0].content.decode("utf-8"))["prefixes"]
    assert len(prefixes) == 2
    assert any(k.endswith("/book.epub") for k in prefixes)
    assert any(k.endswith("/cover.png") for k in prefixes)


def test_supabase_legacy_jwt_sends_bearer_and_handles_missing_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.sig"
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.method == "GET" and "missing.epub" in request.url.path:
            return httpx.Response(404, json={"message": "not found"})
        if request.method == "GET" and "auth.epub" in request.url.path:
            return httpx.Response(401, json={"message": "unauthorized"})
        return httpx.Response(200, json={"Key": "ok"})

    real_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
    )

    backend = SupabaseStorageBackend(
        Settings(
            _env_file=None,
            storage_backend="supabase",
            supabase_url=TEST_SUPABASE_URL,
            supabase_secret_key=legacy_jwt,
            supabase_storage_bucket=TEST_BUCKET,
        )
    )
    backend.put_object("books/test/book.epub", b"abc", "application/epub+zip")
    assert seen_headers[0]["apikey"] == legacy_jwt
    assert seen_headers[0]["authorization"] == f"Bearer {legacy_jwt}"

    with pytest.raises(StorageNotFoundError):
        backend.read_object("books/test/missing.epub")

    with pytest.raises(StorageError) as auth_exc:
        backend.read_object("books/test/auth.epub")
    assert auth_exc.value.status_code == 502

    unconfigured = SupabaseStorageBackend(
        Settings(_env_file=None, storage_backend="supabase")
    )
    with pytest.raises(StorageError) as unconf_exc:
        unconfigured.put_object("books/x/book.epub", b"abc", "application/epub+zip")
    assert unconf_exc.value.status_code == 503
