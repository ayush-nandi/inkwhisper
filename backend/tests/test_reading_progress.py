import time
import uuid
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.book import Book
from app.models.reading_progress import ReadingProgress
from tests.test_books import build_test_epub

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


@pytest.fixture
def reader_env(tmp_path: Path):
    """Provide a TestClient with in-memory SQLite and temporary storage."""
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
        storage_backend="local",
        storage_dir=str(tmp_path),
        max_epub_size_bytes=1024 * 1024,
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
    )

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings

    client = TestClient(app)
    try:
        yield client, tmp_path, session_factory
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _upload_sample_book(client: TestClient) -> tuple[str, bytes]:
    epub_bytes = build_test_epub(
        title="Neuromancer",
        authors=["William Gibson"],
    )
    resp = client.post(
        "/api/v1/books",
        files={"file": ("neuromancer.epub", epub_bytes, "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert resp.status_code == 201
    return resp.json()["id"], epub_bytes


def test_get_book_file_serves_stored_epub(reader_env) -> None:
    client, tmp_path, _ = reader_env
    book_id, epub_bytes = _upload_sample_book(client)

    resp = client.get(f"/api/v1/books/{book_id}/file", headers=_make_auth_headers())

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/epub+zip"
    assert resp.content == epub_bytes
    assert str(tmp_path) not in str(resp.headers)


def test_get_book_file_returns_404_for_missing_book_or_file(reader_env) -> None:
    client, tmp_path, session_factory = reader_env

    missing_resp = client.get(f"/api/v1/books/{uuid.uuid4()}/file")
    assert missing_resp.status_code == 404
    assert missing_resp.json() == {"detail": "Book not found."}

    book_id, _ = _upload_sample_book(client)
    with session_factory() as db:
        book = db.get(Book, uuid.UUID(book_id))
        assert book is not None
        (tmp_path / book.stored_file_path).unlink()

    gone_resp = client.get(f"/api/v1/books/{book_id}/file", headers=_make_auth_headers())
    assert gone_resp.status_code == 404
    assert gone_resp.json() == {"detail": "Book file not found."}


def test_get_book_file_blocks_path_traversal(reader_env) -> None:
    client, _, session_factory = reader_env
    book_id, _ = _upload_sample_book(client)

    with session_factory() as db:
        book = db.get(Book, uuid.UUID(book_id))
        assert book is not None
        book.stored_file_path = "../../etc/passwd"
        db.commit()

    resp = client.get(f"/api/v1/books/{book_id}/file", headers=_make_auth_headers())
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Book file not found."}


def test_get_progress_returns_empty_state_when_none_saved(reader_env) -> None:
    client, _, _ = reader_env
    book_id, _ = _upload_sample_book(client)

    resp = client.get(
        f"/api/v1/books/{book_id}/progress", headers=_make_auth_headers()
    )

    assert resp.status_code == 200
    assert resp.json() == {
        "book_id": book_id,
        "has_progress": False,
        "cfi": None,
        "chapter_href": None,
        "progress_percent": 0.0,
        "updated_at": None,
    }


def test_put_progress_creates_and_updates_single_row(reader_env) -> None:
    client, _, session_factory = reader_env
    book_id, _ = _upload_sample_book(client)

    create_resp = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={
            "cfi": "epubcfi(/6/4!/4/2/1:0)",
            "chapter_href": "chapter1.xhtml",
            "progress_percent": 12.5,
        },
        headers=_make_auth_headers(),
    )
    assert create_resp.status_code == 200
    created = create_resp.json()
    assert created["book_id"] == book_id
    assert created["has_progress"] is True
    assert created["cfi"] == "epubcfi(/6/4!/4/2/1:0)"
    assert created["chapter_href"] == "chapter1.xhtml"
    assert created["progress_percent"] == 12.5
    assert created["updated_at"] is not None

    get_resp = client.get(
        f"/api/v1/books/{book_id}/progress", headers=_make_auth_headers()
    )
    assert get_resp.status_code == 200
    assert get_resp.json() == created

    update_resp = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={
            "cfi": "  epubcfi(/6/8!/4/10/1:14)  ",
            "chapter_href": "chapter3.xhtml",
            "progress_percent": 68.75,
        },
        headers=_make_auth_headers(),
    )
    assert update_resp.status_code == 200
    updated = update_resp.json()
    assert updated["has_progress"] is True
    assert updated["cfi"] == "epubcfi(/6/8!/4/10/1:14)"
    assert updated["chapter_href"] == "chapter3.xhtml"
    assert updated["progress_percent"] == 68.75
    assert updated["updated_at"] is not None

    with session_factory() as db:
        rows = db.scalars(
            select(ReadingProgress).where(
                ReadingProgress.book_id == uuid.UUID(book_id)
            )
        ).all()
        assert len(rows) == 1


@pytest.mark.parametrize("percent", [0.0, 100.0])
def test_put_progress_accepts_boundary_percentages(reader_env, percent: float) -> None:
    client, _, _ = reader_env
    book_id, _ = _upload_sample_book(client)

    resp = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={
            "cfi": "epubcfi(/6/2!/4/2:0)",
            "chapter_href": None,
            "progress_percent": percent,
        },
        headers=_make_auth_headers(),
    )

    assert resp.status_code == 200
    assert resp.json()["progress_percent"] == percent


@pytest.mark.parametrize(
    "payload",
    [
        {"cfi": "epubcfi(/6/2!/4/2:0)", "progress_percent": -0.1},
        {"cfi": "epubcfi(/6/2!/4/2:0)", "progress_percent": 100.1},
        {"cfi": "", "progress_percent": 10.0},
        {"cfi": "   ", "progress_percent": 10.0},
    ],
)
def test_put_progress_rejects_invalid_values(reader_env, payload: dict) -> None:
    client, _, _ = reader_env
    book_id, _ = _upload_sample_book(client)

    resp = client.put(
        f"/api/v1/books/{book_id}/progress", json=payload,
        headers=_make_auth_headers(),
    )

    assert resp.status_code == 422


def test_progress_endpoints_return_404_for_missing_book(reader_env) -> None:
    client, _, _ = reader_env
    missing_id = uuid.uuid4()

    get_resp = client.get(f"/api/v1/books/{missing_id}/progress")
    assert get_resp.status_code == 404
    assert get_resp.json() == {"detail": "Book not found."}

    put_resp = client.put(
        f"/api/v1/books/{missing_id}/progress",
        json={
            "cfi": "epubcfi(/6/2!/4/2:0)",
            "chapter_href": "ch1.xhtml",
            "progress_percent": 5.0,
        },
        headers=_make_auth_headers(),
    )
    assert put_resp.status_code == 404
    assert put_resp.json() == {"detail": "Book not found."}
