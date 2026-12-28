"""Milestone: Native PDF Reading + Shared AI Intelligence backend tests.

Generates minimal valid real PDF 1.4 documents in memory (zero external API calls
and zero copyrighted content) and exercises pypdf extraction, upload validation,
duplicate detection, deletion cleanup, page-aware spoiler protection, recap,
Book Companion retrieval, and Podcast Studio eligibility.
"""

from __future__ import annotations

import importlib.util
import io
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, NumberObject, StreamObject
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import AuthenticatedUser, get_current_user, require_auth_when_enabled
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.book import Book
from app.models.chat import BookChunk, BookIndexStatus
from app.models.reading_progress import ReadingProgress
from app.services.epub_text import CfiResolutionError
from app.services.pdf import (
    NO_TEXT_PDF_MESSAGE,
    InvalidPdfError,
    PdfNoTextError,
    extract_pdf_full_text,
    extract_pdf_pages,
    extract_pdf_text_up_to_page,
    parse_and_validate_pdf,
    resolve_pdf_reading_boundary,
)
from app.services.retrieval import ensure_book_indexed, retrieve_spoiler_safe_passages
from app.services.sarvam import get_sarvam_client
from app.services.storage import LocalStorageBackend, get_storage_backend


def _escape_pdf_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_synthetic_pdf(
    pages: list[str | None],
    *,
    title: str | None = None,
    author: str | None = None,
    password: str | None = None,
) -> bytes:
    """Create a real valid PDF 1.4 byte payload using pypdf (Helvetica text pages)."""
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)

    for page_text in pages:
        page = writer.add_blank_page(width=612, height=792)
        if page_text:
            lines = page_text.split("\n")
            ops = ["BT", "/F1 12 Tf", "72 720 Td", "16 TL"]
            for idx, line in enumerate(lines):
                escaped = _escape_pdf_text(line)
                ops.append(f"({escaped}) Tj" if idx == 0 else f"T* ({escaped}) Tj")
            ops.append("ET")
            stream = StreamObject()
            stream._data = "\n".join(ops).encode("latin-1")
            stream_ref = writer._add_object(stream)
            page[NameObject("/Contents")] = stream_ref
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
            )
        else:
            # Empty / image-only placeholder page with no text operators.
            page[NameObject("/MediaBox")] = page.mediabox
            page[NameObject("/Rotate")] = NumberObject(0)

    metadata: dict[str, str] = {}
    if title is not None:
        metadata["/Title"] = title
    if author is not None:
        metadata["/Author"] = author
    if metadata:
        writer.add_metadata(metadata)

    if password:
        writer.encrypt(user_password=password, owner_password=password)

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class FakeRecapSarvamClient:
    def __init__(self) -> None:
        self.last_text: str | None = None

    def generate_recap(self, *, text: str, **_kwargs: Any) -> Any:
        self.last_text = text

        class _Res:
            recap = "Spoiler-safe PDF summary."
            chunk_count = 1
            characters_processed = len(text)

        return _Res()

    def generate_full_book_recap(self, *, text: str, **_kwargs: Any) -> Any:
        self.last_text = text

        class _Res:
            overall_story = "Complete PDF story."
            major_events = ["Event A"]
            character_development = "Growth."
            themes = ["Memory"]
            ending = "Resolved."
            narration_text = "Complete PDF story."
            chunk_count = 1
            characters_processed = len(text)

        return _Res()


# ---------------------------------------------------------------------------
# 1. Pure PDF extraction & validation unit tests
# ---------------------------------------------------------------------------


def test_pdf_metadata_multipage_empty_pages_and_reading_order():
    pdf_bytes = build_synthetic_pdf(
        [
            "Page one introduces Clara arriving at the silent harbor town.",
            None,  # empty / image-only page
            "Page three reveals the hidden ledger inside the lighthouse.",
            "Page four contains the secret ending twist never revealed early.",
        ],
        title="Harbor Notes",
        author="A. Author",
    )
    meta = parse_and_validate_pdf(pdf_bytes, "harbor.pdf")
    assert meta.title == "Harbor Notes"
    assert meta.author == "A. Author"
    assert meta.page_count == 4
    assert meta.extraction_status == "ready"
    assert meta.extraction_error is None
    assert meta.detected_language == "en-IN"
    assert len(meta.content_hash) == 64

    pages, total = extract_pdf_pages(pdf_bytes)
    assert total == 4
    # Empty page 2 skipped while original 1-based page numbers are preserved!
    assert [p.spine_index for p in pages] == [0, 2, 3]
    assert [p.chapter_href for p in pages] == ["pdf:page:1", "pdf:page:3", "pdf:page:4"]
    assert [p.chapter_title for p in pages] == ["Page 1", "Page 3", "Page 4"]

    full = extract_pdf_full_text(pdf_bytes)
    assert full.chapters_included == 3
    assert full.text.index("Page one") < full.text.index("Page three") < full.text.index("Page four")


def test_pdf_missing_metadata_falls_back_to_filename():
    pdf_bytes = build_synthetic_pdf(
        ["Readable English content with enough characters for language detection."]
    )
    meta = parse_and_validate_pdf(pdf_bytes, "my-research-notes.pdf")
    assert meta.title == "my-research-notes"
    assert meta.author is None
    assert meta.extraction_status == "ready"


def test_pdf_page_aware_spoiler_protection_strictly_excludes_future_pages():
    pdf_bytes = build_synthetic_pdf(
        [
            "Chapter one: Alice discovers an old brass compass.",
            "Chapter two: The compass points toward the northern island.",
            "Chapter three SECRET SPOILER: The captain was her brother all along.",
        ]
    )
    up_to_2 = extract_pdf_text_up_to_page(pdf_bytes, "pdf:page:2")
    assert "brass compass" in up_to_2.text
    assert "northern island" in up_to_2.text
    assert "SECRET SPOILER" not in up_to_2.text

    boundary = resolve_pdf_reading_boundary(pdf_bytes, "pdf:page:2")
    assert boundary.spine_index == 1
    assert boundary.chapter_href == "pdf:page:2"

    with pytest.raises(CfiResolutionError, match="out of range"):
        extract_pdf_text_up_to_page(pdf_bytes, "pdf:page:99")

    with pytest.raises(CfiResolutionError, match="invalid"):
        extract_pdf_text_up_to_page(pdf_bytes, "epubcfi(/6/2!/4/2/1:0)")


def test_pdf_rejects_corrupt_encrypted_and_flags_no_text_scanned():
    with pytest.raises(InvalidPdfError, match="not a valid PDF"):
        parse_and_validate_pdf(b"not a pdf at all", "fake.pdf")

    with pytest.raises(InvalidPdfError, match="corrupted"):
        parse_and_validate_pdf(b"%PDF-1.4\n<< broken garbage", "corrupt.pdf")

    encrypted = build_synthetic_pdf(["Secret content."], password="topsecret")
    with pytest.raises(InvalidPdfError, match="Password-protected") as exc_enc:
        parse_and_validate_pdf(encrypted, "locked.pdf")
    assert exc_enc.value.status_code == 422

    # Scanned / image-only PDF: upload metadata succeeds with no_text flag,
    # while AI text extraction raises controlled PdfNoTextError (no OCR!).
    blank_pdf = build_synthetic_pdf([None, None])
    meta = parse_and_validate_pdf(blank_pdf, "scan.pdf")
    assert meta.extraction_status == "no_text"
    assert meta.extraction_error == NO_TEXT_PDF_MESSAGE
    assert meta.page_count == 2

    with pytest.raises(PdfNoTextError, match="OCR is not supported"):
        extract_pdf_full_text(blank_pdf)

    # Page limit enforced.
    with pytest.raises(InvalidPdfError, match="page limit") as exc_lim:
        parse_and_validate_pdf(
            build_synthetic_pdf(["p1", "p2", "p3"]),
            "too-big.pdf",
            max_pages=2,
        )
    assert exc_lim.value.status_code == 413


# ---------------------------------------------------------------------------
# 2. End-to-end API, retrieval, ownership, duplicate, delete & AI integration
# ---------------------------------------------------------------------------


@pytest.fixture()
def pdf_env(tmp_path: Path):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    settings = Settings(
        storage_backend="local",
        storage_dir=str(tmp_path),
        auth_required=False,
    )
    storage = LocalStorageBackend(settings)
    sarvam = FakeRecapSarvamClient()
    owner = AuthenticatedUser(user_id=uuid.uuid4(), email="owner@example.com")

    def override_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_backend] = lambda: storage
    app.dependency_overrides[get_sarvam_client] = lambda: sarvam
    app.dependency_overrides[get_current_user] = lambda: owner
    app.dependency_overrides[require_auth_when_enabled] = lambda: owner
    try:
        yield TestClient(app), factory, storage, sarvam, owner, settings
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def test_pdf_upload_duplicate_stream_progress_recap_podcast_gate_and_delete(pdf_env):
    client, factory, storage, sarvam, owner, settings = pdf_env
    pdf_bytes = build_synthetic_pdf(
        [
            "Page one introduces Maya entering the winter archive.",
            "Page two describes the bronze key hidden in the clock.",
            "Page three SECRET ENDING: The archive belongs to Maya.",
        ],
        title="The Winter Archive",
        author="M. Writer",
    )

    # Upload PDF -> 201 with format='pdf', page_count=3, extraction_status='ready'.
    resp = client.post(
        "/api/v1/books",
        files={"file": ("archive.pdf", pdf_bytes, "application/pdf")},
    )
    assert resp.status_code == 201
    book = resp.json()
    book_id = book["id"]
    assert book["format"] == "pdf"
    assert book["page_count"] == 3
    assert book["extraction_status"] == "ready"
    assert book["title"] == "The Winter Archive"
    assert book["author"] == "M. Writer"

    # Duplicate upload for same owner rejected (409).
    dup = client.post(
        "/api/v1/books",
        files={"file": ("archive-copy.pdf", pdf_bytes, "application/pdf")},
    )
    assert dup.status_code == 409

    # Streaming returns exact PDF bytes with application/pdf.
    file_resp = client.get(f"/api/v1/books/{book_id}/file")
    assert file_resp.status_code == 200
    assert file_resp.headers["content-type"] == "application/pdf"
    assert file_resp.content == pdf_bytes

    # Save progress at page 2 of 3 (~66.67%).
    prog = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": "pdf:page:2", "chapter_href": "pdf:page:2", "progress_percent": 66.67},
    )
    assert prog.status_code == 200
    assert prog.json()["cfi"] == "pdf:page:2"

    # Spoiler-safe recap at page 2 MUST NOT include page 3 text!
    recap = client.post(f"/api/v1/books/{book_id}/recap")
    assert recap.status_code == 200
    assert sarvam.last_text is not None
    assert "bronze key" in sarvam.last_text
    assert "SECRET ENDING" not in sarvam.last_text

    # Retrieval spoiler boundary strictly excludes page 3 chunk!
    with factory() as db:
        book_row = db.get(Book, uuid.UUID(book_id))
        boundary = resolve_pdf_reading_boundary(pdf_bytes, "pdf:page:2")
        passages = retrieve_spoiler_safe_passages(
            db,
            book_id=book_row.id,
            question="Who owns the archive SECRET ENDING?",
            boundary=boundary,
            is_completed=False,
        )
        assert all("SECRET ENDING" not in p.content for p in passages)

    # Podcast Studio locked before 100% completion.
    pod_locked = client.post(
        f"/api/v1/books/{book_id}/podcasts",
        json={"duration_preset": "short"},
    )
    assert pod_locked.status_code == 409

    # Reaching 100% (page 3 of 3) unlocks full-book recap & Podcast Studio!
    client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": "pdf:page:3", "chapter_href": "pdf:page:3", "progress_percent": 100.0},
    )
    full_recap = client.post(f"/api/v1/books/{book_id}/recap/full")
    assert full_recap.status_code == 200
    assert "SECRET ENDING" in (sarvam.last_text or "")

    pod_ok = client.post(
        f"/api/v1/books/{book_id}/podcasts",
        json={"duration_preset": "short"},
    )
    assert pod_ok.status_code == 201

    # Wrong owner cannot access or delete the PDF book.
    other = AuthenticatedUser(user_id=uuid.uuid4(), email="other@example.com")
    app.dependency_overrides[get_current_user] = lambda: other
    app.dependency_overrides[require_auth_when_enabled] = lambda: other
    assert client.get(f"/api/v1/books/{book_id}").status_code == 404
    assert client.delete(f"/api/v1/books/{book_id}").status_code == 404

    # Owner delete removes DB rows (cascaded) and stored PDF file.
    app.dependency_overrides[get_current_user] = lambda: owner
    app.dependency_overrides[require_auth_when_enabled] = lambda: owner
    del_resp = client.delete(f"/api/v1/books/{book_id}")
    assert del_resp.status_code == 204
    assert client.get(f"/api/v1/books/{book_id}").status_code == 404
    with factory() as db:
        assert db.scalars(select(BookChunk)).all() == []
        assert db.scalars(select(ReadingProgress)).all() == []
        assert db.scalars(select(BookIndexStatus)).all() == []
    assert not (Path(settings.storage_dir) / f"books/{book_id}/book.pdf").exists()


def test_scanned_pdf_uploads_for_viewing_but_ai_returns_controlled_422(pdf_env):
    client, _, _, _, _, _ = pdf_env
    blank_pdf = build_synthetic_pdf([None, None], title="Scanned Scan")
    up = client.post(
        "/api/v1/books",
        files={"file": ("scan.pdf", blank_pdf, "application/pdf")},
    )
    assert up.status_code == 201
    book = up.json()
    assert book["extraction_status"] == "no_text"
    book_id = book["id"]

    # Native viewing & progress still work.
    assert client.get(f"/api/v1/books/{book_id}/file").status_code == 200
    client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": "pdf:page:1", "chapter_href": "pdf:page:1", "progress_percent": 50.0},
    )

    # AI endpoints return clear controlled 422 explaining OCR isn't supported yet.
    recap_resp = client.post(f"/api/v1/books/{book_id}/recap")
    assert recap_resp.status_code == 422
    assert "OCR is not supported" in recap_resp.json()["detail"]

    chat_resp = client.post(
        f"/api/v1/books/{book_id}/chat",
        json={"question": "What happens?"},
    )
    assert chat_resp.status_code == 422
    assert "OCR is not supported" in chat_resp.json()["detail"]


def test_alembic_migration_0009_revision_chain():
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0009_pdf_support.py"
    assert path.is_file()
    spec = importlib.util.spec_from_file_location("m0009", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "0009_pdf_support"
    assert module.down_revision == "0008_podcast_draft_generation"
    assert callable(module.upgrade)
    assert callable(module.downgrade)
