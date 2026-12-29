"""Phase 1 Live Voice Mode backend tests (auth, security, spoiler safety, idempotency).

All LiveKit/Sarvam network interactions are mocked or local — no live rooms or
paid API calls are made.
"""

from __future__ import annotations

import io
import json
import time
import uuid
import zipfile
from dataclasses import dataclass

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints.voice import to_spoken_text
from app.core.auth import AuthenticatedUser, get_current_user
from app.core.config import Settings, get_settings
from app.core.voice_auth import (
    VOICE_TOKEN_ALGORITHM,
    VOICE_TOKEN_AUDIENCE,
    VOICE_TOKEN_ISSUER,
    mint_voice_session_token,
    verify_voice_session_token,
)
from app.db.base import Base
from app.db.session import get_db
from app.main import create_app
from app.models.book import Book
from app.models.chat import ChatConversation, ChatMessage
from app.models.reading_progress import ReadingProgress
from app.services.sarvam import SarvamServiceError, get_sarvam_client
from app.services.storage import get_storage_backend

TEST_VOICE_SECRET = "test-voice-signing-secret-0123456789abcdef"
TEST_LK_KEY = "APItestkey12345"
TEST_LK_SECRET = "test-livekit-api-secret-0123456789abcdef"
TEST_LK_URL = "wss://test.livekit.cloud"


def _make_two_chapter_epub() -> bytes:
    """Minimal valid EPUB with Chapter 1 (safe) and Chapter 2 (secret spoiler)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?><package version="3.0" xmlns="http://www.idpf.org/2007/opf">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:title>Harbor Mystery</dc:title><dc:language>en</dc:language></metadata>'
            '<manifest>'
            '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>'
            '</manifest>'
            '<spine><itemref idref="ch1"/><itemref idref="ch2"/></spine></package>',
        )
        zf.writestr(
            "OEBPS/ch1.xhtml",
            "<html><head><title>Chapter One</title></head><body><h1>Chapter One</h1>"
            "<p>Mira arrives at the fog-covered harbor carrying a sealed brass compass from her aunt.</p>"
            "</body></html>",
        )
        zf.writestr(
            "OEBPS/ch2.xhtml",
            "<html><head><title>Chapter Two</title></head><body><h1>Chapter Two</h1>"
            "<p>SECRET_TWIST_ALPHA: The harbor master secretly stole the compass ten years ago.</p>"
            "</body></html>",
        )
    return buf.getvalue()


class FakeStorage:
    def __init__(self, data: dict[str, bytes]) -> None:
        self._data = data

    def read_object(self, key: str) -> bytes:
        return self._data[key]


@dataclass
class FakeVoiceSarvamCall:
    question: str
    passages: list[tuple[str, str]]
    mode: str
    max_tokens_override: int | None
    response_language: str
    is_completed: bool


class FakeSarvamChat:
    def __init__(self, reply: str | Exception = "## Summary\n- **Mira** arrives at the harbor with a brass compass.") -> None:
        self.reply = reply
        self.calls: list[FakeVoiceSarvamCall] = []

    def generate_chat_answer(
        self,
        *,
        question: str,
        title: str,
        author: str | None,
        passages: list[tuple[str, str]],
        history: list[tuple[str, str]],
        is_completed: bool,
        response_language: str = "en-IN",
        book_language: str | None = None,
        selected_passage: str | None = None,
        passage_action: str | None = None,
        mode: str = "text",
        max_tokens_override: int | None = None,
    ) -> str:
        self.calls.append(
            FakeVoiceSarvamCall(
                question=question,
                passages=passages,
                mode=mode,
                max_tokens_override=max_tokens_override,
                response_language=response_language,
                is_completed=is_completed,
            )
        )
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def _make_settings(**overrides) -> Settings:
    defaults = dict(
        auth_required=False,  # Deliberately false to verify /voice/token stays STRICT!
        livekit_url=TEST_LK_URL,
        livekit_api_key=TEST_LK_KEY,
        livekit_api_secret=TEST_LK_SECRET,
        voice_session_signing_secret=TEST_VOICE_SECRET,
        voice_session_ttl_seconds=900,
        voice_token_ttl_seconds=600,
        voice_idle_timeout_seconds=120,
        voice_chat_max_tokens=450,
    )
    defaults.update(overrides)
    return Settings(**defaults)


@pytest.fixture()
def voice_env():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    epub_bytes = _make_two_chapter_epub()
    storage = FakeStorage({"books/harbor.epub": epub_bytes})
    sarvam = FakeSarvamChat()
    settings = _make_settings()
    app = create_app()

    def _override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_backend] = lambda: storage
    app.dependency_overrides[get_sarvam_client] = lambda: sarvam

    try:
        yield app, session_factory, sarvam, settings
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def _seed_book(
    db,
    *,
    owner_id: uuid.UUID,
    format: str = "epub",
    extraction_status: str = "ready",
    language: str = "en-IN",
    progress_percent: float | None = 30.0,
    cfi: str = "epubcfi(/6/2!/4/4/1:85)",
    response_language: str | None = None,
) -> Book:
    book = Book(
        id=uuid.uuid4(),
        owner_id=owner_id,
        title="Harbor Mystery",
        author="A. Tester",
        format=format,
        extraction_status=extraction_status,
        original_filename="harbor.epub" if format == "epub" else "scan.pdf",
        stored_file_path="books/harbor.epub",
        detected_language=language,
        language=language,
    )
    db.add(book)
    db.flush()
    if progress_percent is not None:
        db.add(
            ReadingProgress(
                book_id=book.id,
                cfi=cfi,
                chapter_href="ch1.xhtml",
                progress_percent=progress_percent,
            )
        )
    if response_language:
        db.add(ChatConversation(book_id=book.id, response_language=response_language))
    db.commit()
    db.refresh(book)
    return book


# ---------------------------------------------------------------------------
# Voice token unit tests
# ---------------------------------------------------------------------------


def test_voice_session_token_roundtrip_and_invalid_cases():
    settings = _make_settings()
    uid, bid, sid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    token, exp = mint_voice_session_token(
        user_id=uid,
        book_id=bid,
        session_id=sid,
        response_language="bn-IN",
        speaker="roopa_bn_conversational",
        settings=settings,
    )
    claims = verify_voice_session_token(token, settings)
    assert claims.user_id == uid
    assert claims.book_id == bid
    assert claims.session_id == sid
    assert claims.response_language == "bn-IN"
    assert claims.speaker == "roopa_bn_conversational"
    assert claims.exp == exp

    # Expired token -> 401
    expired = jwt.encode(
        {
            "iss": VOICE_TOKEN_ISSUER,
            "aud": VOICE_TOKEN_AUDIENCE,
            "sub": str(uid),
            "book_id": str(bid),
            "sid": str(sid),
            "lang": "en-IN",
            "speaker": "shubh_en_audiobook",
            "iat": int(time.time()) - 100,
            "exp": int(time.time()) - 10,
        },
        TEST_VOICE_SECRET,
        algorithm=VOICE_TOKEN_ALGORITHM,
    )
    with pytest.raises(Exception) as exc_info:
        verify_voice_session_token(expired, settings)
    assert getattr(exc_info.value, "status_code", None) == 401

    # Wrong signing secret -> 401
    wrong_secret = _make_settings(voice_session_signing_secret="another-wrong-secret-0123456789abcdef")
    with pytest.raises(Exception) as exc_info2:
        verify_voice_session_token(token, wrong_secret)
    assert getattr(exc_info2.value, "status_code", None) == 401

    # Wrong audience -> 401
    wrong_aud = jwt.encode(
        {
            "iss": VOICE_TOKEN_ISSUER,
            "aud": "other-service",
            "sub": str(uid),
            "book_id": str(bid),
            "sid": str(sid),
            "lang": "en-IN",
            "speaker": "shubh_en_audiobook",
            "iat": int(time.time()),
            "exp": int(time.time()) + 300,
        },
        TEST_VOICE_SECRET,
        algorithm=VOICE_TOKEN_ALGORITHM,
    )
    with pytest.raises(Exception) as exc_info3:
        verify_voice_session_token(wrong_aud, settings)
    assert getattr(exc_info3.value, "status_code", None) == 401


def test_to_spoken_text_strips_markdown_preserving_unicode():
    raw = "## Overview\n- **Mira** arrives — `মীরা` বন্দরে পৌঁছায়! [Read more](https://x.test)"
    spoken = to_spoken_text(raw)
    assert "#" not in spoken
    assert "**" not in spoken
    assert "`" not in spoken
    assert "মীরা বন্দরে পৌঁছায়!" in spoken
    assert "Read more" in spoken
    assert "https://" not in spoken


# ---------------------------------------------------------------------------
# /voice/token authorization & dispatch security tests
# ---------------------------------------------------------------------------


def test_voice_token_requires_strict_auth_even_when_auth_required_false(voice_env):
    app, session_factory, _, _ = voice_env
    owner = uuid.uuid4()
    with session_factory() as db:
        book = _seed_book(db, owner_id=owner)
    client = TestClient(app)
    resp = client.post(f"/api/v1/books/{book.id}/voice/token")
    assert resp.status_code == 401


def test_voice_token_rejects_cross_user_missing_progress_and_scanned_pdf(voice_env):
    app, session_factory, _, _ = voice_env
    owner = uuid.uuid4()
    other = uuid.uuid4()
    with session_factory() as db:
        book_ok = _seed_book(db, owner_id=owner)
        book_no_prog = _seed_book(db, owner_id=owner, progress_percent=None)
        book_scanned = _seed_book(db, owner_id=owner, format="pdf", extraction_status="no_text")

    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(user_id=other)
    client = TestClient(app)
    assert client.post(f"/api/v1/books/{book_ok.id}/voice/token").status_code == 404

    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(user_id=owner)
    assert client.post(f"/api/v1/books/{book_no_prog.id}/voice/token").status_code == 409
    assert client.post(f"/api/v1/books/{book_scanned.id}/voice/token").status_code == 422


def test_voice_token_mints_dispatch_metadata_without_leaking_internal_secret(voice_env):
    app, session_factory, _, _ = voice_env
    owner = uuid.uuid4()
    with session_factory() as db:
        book = _seed_book(db, owner_id=owner, language="en-IN", response_language="bn-IN")

    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        user_id=owner, email="reader@example.com"
    )
    client = TestClient(app)
    resp = client.post(
        f"/api/v1/books/{book.id}/voice/token",
        # Client attempts to spoof language/speaker — server must ignore!
        json={"response_language": "en-IN", "speaker": "evil_override"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["livekit_url"] == TEST_LK_URL
    assert body["response_language"] == "bn-IN"
    assert body["speaker"] == "roopa_bn_conversational"
    assert "voice_session_token" not in body
    assert TEST_LK_SECRET not in json.dumps(body)

    # Verify browser LiveKit AccessToken contains NO internal voice_session_token in participant metadata!
    decoded = jwt.decode(
        body["access_token"],
        TEST_LK_SECRET,
        algorithms=["HS256"],
        options={"verify_aud": False},
    )
    assert "metadata" not in decoded or "voice_session_token" not in str(decoded.get("metadata"))
    assert "attributes" not in decoded or "voice_session_token" not in str(decoded.get("attributes"))
    room_cfg = decoded.get("roomConfig") or {}
    assert room_cfg.get("maxParticipants") == 2
    agents = room_cfg.get("agents") or []
    assert len(agents) == 1
    dispatch_meta = json.loads(agents[0]["metadata"])
    assert dispatch_meta["book_id"] == str(book.id)
    assert dispatch_meta["response_language"] == "bn-IN"
    assert dispatch_meta["speaker"] == "roopa_bn_conversational"
    assert "voice_session_token" in dispatch_meta


# ---------------------------------------------------------------------------
# /voice/turn spoiler safety, persistence, idempotency, failure handling
# ---------------------------------------------------------------------------


def test_voice_turn_enforces_spoiler_boundary_persists_and_deduplicates(voice_env):
    app, session_factory, sarvam, settings = voice_env
    owner = uuid.uuid4()
    other = uuid.uuid4()
    with session_factory() as db:
        book = _seed_book(db, owner_id=owner, progress_percent=30.0)
        other_book = _seed_book(db, owner_id=other, progress_percent=30.0)

    session_id = uuid.uuid4()
    token, _ = mint_voice_session_token(
        user_id=owner,
        book_id=book.id,
        session_id=session_id,
        response_language="en-IN",
        speaker="shubh_en_audiobook",
        settings=settings,
    )
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}

    # Mismatched book_id rejected with 403
    mismatch = client.post(
        f"/api/v1/books/{other_book.id}/voice/turn",
        headers=headers,
        json={"question": "Who stole it?", "turn_id": "turn-x"},
    )
    assert mismatch.status_code == 403

    # Valid turn succeeds, enforces Chapter 1 boundary (NO SECRET_TWIST_ALPHA!)
    resp1 = client.post(
        f"/api/v1/books/{book.id}/voice/turn",
        headers=headers,
        json={"question": "What happens to Mira?", "turn_id": "turn-1"},
    )
    assert resp1.status_code == 200
    data1 = resp1.json()
    assert data1["duplicate"] is False
    assert data1["spoken_text"] == "Summary Mira arrives at the harbor with a brass compass."
    assert len(sarvam.calls) == 1
    assert sarvam.calls[0].mode == "voice"
    assert sarvam.calls[0].max_tokens_override == settings.voice_chat_max_tokens
    all_passage_text = " ".join(c for _, c in sarvam.calls[0].passages)
    assert "SECRET_TWIST_ALPHA" not in all_passage_text
    assert "brass compass" in all_passage_text

    # Re-sending same (session_id, turn_id) returns duplicate=True with ZERO extra LLM calls or rows!
    resp2 = client.post(
        f"/api/v1/books/{book.id}/voice/turn",
        headers=headers,
        json={"question": "What happens to Mira?", "turn_id": "turn-1"},
    )
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["duplicate"] is True
    assert data2["assistant_message"]["id"] == data1["assistant_message"]["id"]
    assert len(sarvam.calls) == 1

    with session_factory() as db:
        rows = db.scalars(
            select(ChatMessage).where(ChatMessage.book_id == book.id)
        ).all()
        assert len(rows) == 2
        assert all(json.loads(r.metadata_json or "{}").get("input_mode") == "voice" for r in rows)


def test_voice_turn_failure_leaves_no_partial_history(voice_env):
    app, session_factory, sarvam, settings = voice_env
    owner = uuid.uuid4()
    with session_factory() as db:
        book = _seed_book(db, owner_id=owner, progress_percent=30.0)

    sarvam.reply = SarvamServiceError("Upstream timeout", status_code=504)
    token, _ = mint_voice_session_token(
        user_id=owner,
        book_id=book.id,
        session_id=uuid.uuid4(),
        response_language="en-IN",
        speaker="shubh_en_audiobook",
        settings=settings,
    )
    client = TestClient(app)
    resp = client.post(
        f"/api/v1/books/{book.id}/voice/turn",
        headers={"Authorization": f"Bearer {token}"},
        json={"question": "What happened?", "turn_id": "turn-fail"},
    )
    assert resp.status_code == 504
    with session_factory() as db:
        assert db.scalars(select(ChatMessage).where(ChatMessage.book_id == book.id)).all() == []


def test_voice_turn_rejects_if_ownership_changed_after_mint(voice_env):
    app, session_factory, _, settings = voice_env
    original_owner = uuid.uuid4()
    new_owner = uuid.uuid4()
    with session_factory() as db:
        book = _seed_book(db, owner_id=original_owner, progress_percent=30.0)
        token, _ = mint_voice_session_token(
            user_id=original_owner,
            book_id=book.id,
            session_id=uuid.uuid4(),
            response_language="en-IN",
            speaker="shubh_en_audiobook",
            settings=settings,
        )
        book.owner_id = new_owner
        db.commit()

    client = TestClient(app)
    resp = client.post(
        f"/api/v1/books/{book.id}/voice/turn",
        headers={"Authorization": f"Bearer {token}"},
        json={"question": "Test", "turn_id": "turn-stolen"},
    )
    assert resp.status_code == 404
