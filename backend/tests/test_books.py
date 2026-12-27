import io
import time
import uuid
import zipfile
from pathlib import Path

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
from app.models.book import Book

# Minimal valid 1x1 PNG image bytes
SAMPLE_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)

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


def build_test_epub(
    *,
    title: str | None = "Dune",
    authors: list[str] | None = None,
    cover_bytes: bytes | None = None,
    cover_mode: str = "epub3",
    cover_media_type: str = "image/png",
    cover_filename: str = "images/cover.png",
    mimetype: str | None = "application/epub+zip",
    include_container: bool = True,
    rootfile_path: str = "OEBPS/content.opf",
) -> bytes:
    """Create a minimal EPUB archive in memory for testing."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if mimetype is not None:
            zf.writestr("mimetype", mimetype, compress_type=zipfile.ZIP_STORED)

        if include_container:
            container_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="{rootfile_path}" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""
            zf.writestr("META-INF/container.xml", container_xml)

        metadata_parts: list[str] = []
        if title is not None:
            metadata_parts.append(f"<dc:title>{title}</dc:title>")
        for author in authors or []:
            metadata_parts.append(f"<dc:creator>{author}</dc:creator>")

        manifest_parts: list[str] = []
        if cover_bytes is not None:
            if cover_mode == "epub3":
                manifest_parts.append(
                    f'<item id="cover-img" href="{cover_filename}" '
                    f'media-type="{cover_media_type}" properties="cover-image"/>'
                )
            elif cover_mode == "epub2":
                metadata_parts.append('<meta name="cover" content="cover-img"/>')
                manifest_parts.append(
                    f'<item id="cover-img" href="{cover_filename}" '
                    f'media-type="{cover_media_type}"/>'
                )
            zf.writestr(f"OEBPS/{cover_filename}", cover_bytes)

        opf_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    {"".join(metadata_parts)}
  </metadata>
  <manifest>
    {"".join(manifest_parts)}
  </manifest>
  <spine/>
</package>"""
        zf.writestr("OEBPS/content.opf", opf_xml)

    return buffer.getvalue()


@pytest.fixture
def books_env(tmp_path: Path):
    """Provide a TestClient backed by in-memory SQLite and a temporary storage dir."""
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

    def override_get_settings():
        return test_settings

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = override_get_settings

    client = TestClient(app)
    try:
        yield client, tmp_path, session_factory, test_settings
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_list_books_returns_empty_list_initially(books_env) -> None:
    client, _, _, _ = books_env

    response = client.get("/api/v1/books")

    assert response.status_code == 200
    assert response.json() == []


def test_upload_valid_epub_with_epub3_cover_and_retrieve(books_env) -> None:
    client, tmp_path, session_factory, _ = books_env
    epub_bytes = build_test_epub(
        title="The Left Hand of Darkness",
        authors=["Ursula K. Le Guin"],
        cover_bytes=SAMPLE_PNG,
        cover_mode="epub3",
    )

    upload_resp = client.post(
        "/api/v1/books",
        files={"file": ("left-hand.epub", epub_bytes, "application/epub+zip")},
        headers=_make_auth_headers(),
    )

    assert upload_resp.status_code == 201
    payload = upload_resp.json()
    assert payload["title"] == "The Left Hand of Darkness"
    assert payload["author"] == "Ursula K. Le Guin"
    assert payload["original_filename"] == "left-hand.epub"
    assert payload["cover_url"] == f"/api/v1/books/{payload['id']}/cover"
    assert "stored_file_path" not in payload
    assert "cover_path" not in payload
    assert str(tmp_path) not in str(payload)

    # Confirm generated filenames are stored relative to storage_dir
    with session_factory() as db:
        stored_book = db.get(Book, uuid.UUID(payload["id"]))
        assert stored_book is not None
        assert stored_book.stored_file_path == f"books/{payload['id']}/book.epub"
        assert "left-hand" not in stored_book.stored_file_path
        assert stored_book.cover_path == f"books/{payload['id']}/cover.png"
        assert (tmp_path / stored_book.stored_file_path).is_file()
        assert (tmp_path / stored_book.cover_path).is_file()

    # Cover endpoint serves the extracted image
    cover_resp = client.get(payload["cover_url"], headers=_make_auth_headers())
    assert cover_resp.status_code == 200
    assert cover_resp.headers["content-type"] == "image/png"
    assert cover_resp.content == SAMPLE_PNG

    # Retrieve single book endpoint
    get_resp = client.get(f"/api/v1/books/{payload['id']}", headers=_make_auth_headers())
    assert get_resp.status_code == 200
    assert get_resp.json() == payload

    # List endpoint includes the uploaded book
    list_resp = client.get("/api/v1/books", headers=_make_auth_headers())
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1
    assert list_resp.json()[0] == payload


def test_upload_valid_epub_with_epub2_cover_and_multiple_authors(books_env) -> None:
    client, _, _, _ = books_env
    epub_bytes = build_test_epub(
        title="Good Omens",
        authors=["Terry Pratchett", "Neil Gaiman"],
        cover_bytes=SAMPLE_PNG,
        cover_mode="epub2",
    )

    response = client.post(
        "/api/v1/books",
        files={"file": ("good-omens.epub", epub_bytes, "application/epub+zip")},
        headers=_make_auth_headers(),
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["title"] == "Good Omens"
    assert payload["author"] == "Terry Pratchett, Neil Gaiman"
    assert payload["cover_url"] == f"/api/v1/books/{payload['id']}/cover"


def test_upload_epub_with_missing_metadata_falls_back_gracefully(books_env) -> None:
    client, _, _, _ = books_env
    epub_bytes = build_test_epub(title=None, authors=[], cover_bytes=None)

    response = client.post(
        "/api/v1/books",
        files={"file": ("mystery-novel.epub", epub_bytes, "application/epub+zip")},
        headers=_make_auth_headers(),
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["title"] == "mystery-novel"
    assert payload["author"] is None
    assert payload["cover_url"] is None

    cover_resp = client.get(f"/api/v1/books/{payload['id']}/cover")
    assert cover_resp.status_code == 404


def test_get_missing_book_returns_404(books_env) -> None:
    client, _, _, _ = books_env

    response = client.get(f"/api/v1/books/{uuid.uuid4()}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Book not found."}


def test_upload_rejects_non_epub_extension(books_env) -> None:
    client, _, _, _ = books_env

    response = client.post(
        "/api/v1/books",
        files={"file": ("notes.txt", b"hello world", "text/plain")},
        headers=_make_auth_headers(),
    )
    assert response.status_code == 400
    assert "epub" in response.json()["detail"].lower()


def test_upload_rejects_empty_file(books_env) -> None:
    client, _, _, _ = books_env

    response = client.post(
        "/api/v1/books",
        files={"file": ("empty.epub", b"", "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert response.status_code == 400
    assert "empty" in response.json()["detail"].lower()


def test_upload_rejects_corrupt_zip(books_env) -> None:
    client, _, _, _ = books_env

    response = client.post(
        "/api/v1/books",
        files={"file": ("broken.epub", b"not a zip file", "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert response.status_code == 400
    assert "valid epub" in response.json()["detail"].lower()


def test_upload_rejects_wrong_mimetype_or_missing_container(books_env) -> None:
    client, _, _, _ = books_env

    wrong_mime = build_test_epub(mimetype="application/zip")
    resp_mime = client.post(
        "/api/v1/books",
        files={"file": ("wrong-mime.epub", wrong_mime, "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert resp_mime.status_code == 400

    missing_container = build_test_epub(include_container=False)
    resp_container = client.post(
        "/api/v1/books",
        files={"file": ("no-container.epub", missing_container, "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert resp_container.status_code == 400


def test_upload_rejects_path_traversal_rootfile(books_env) -> None:
    client, _, _, _ = books_env
    traversal_epub = build_test_epub(rootfile_path="../etc/passwd")

    response = client.post(
        "/api/v1/books",
        files={"file": ("traversal.epub", traversal_epub, "application/epub+zip")},
        headers=_make_auth_headers(),
    )

    assert response.status_code == 400


def test_upload_rejects_oversize_file(tmp_path: Path) -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, class_=Session)
    tiny_settings = Settings(
        storage_dir=str(tmp_path),
        max_epub_size_bytes=64,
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
    app.dependency_overrides[get_settings] = lambda: tiny_settings
    client = TestClient(app)

    try:
        epub_bytes = build_test_epub(title="Too Big")
        response = client.post(
            "/api/v1/books",
            files={"file": ("big.epub", epub_bytes, "application/epub+zip")},
            headers=_make_auth_headers(),
        )
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()

    assert response.status_code == 413
    assert "maximum allowed size" in response.json()["detail"].lower()
