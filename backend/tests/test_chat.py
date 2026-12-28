import io
import time
import uuid
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.chat import BookChunk, BookIndexStatus
from app.services.retrieval import ensure_book_indexed
from app.services.sarvam import (
    SarvamClient,
    SarvamServiceError,
    get_sarvam_client,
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


def build_chat_test_epub() -> bytes:
    """Create a multi-chapter EPUB with distinctive tokens across chapters and mid-chapter."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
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
            "OEBPS/content.opf",
            """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">urn:uuid:chat-test-book</dc:identifier>
    <dc:title>Harbor of Echoes</dc:title>
    <dc:creator>Clara Vance</dc:creator>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch3" href="ch3.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="nav"/>
    <itemref idref="ch1"/>
    <itemref idref="ch2"/>
    <itemref idref="ch3"/>
  </spine>
</package>""",
        )
        zf.writestr(
            "OEBPS/nav.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
  <head><title>Contents</title></head>
  <body>
    <nav epub:type="toc">
      <ol>
        <li><a href="ch1.xhtml">The Brass Compass</a></li>
        <li><a href="ch2.xhtml">The Foggy Pier</a></li>
        <li><a href="ch3.xhtml">The Sunken Bell</a></li>
      </ol>
    </nav>
  </body>
</html>""",
        )
        zf.writestr(
            "OEBPS/ch1.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Chapter 1</title></head>
  <body>
    <p>ELENA_CH1_ORIGIN inherited a brass compass from her missing brother Tomas near the old harbor.</p>
    <p>The harbor keeper Jonah warned Elena that the northern lantern had not burned since winter.</p>
  </body>
</html>""",
        )
        zf.writestr(
            "OEBPS/ch2.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Chapter 2</title></head>
  <body>
    <p>SAFE_CH2_PREFIX Elena met Jonah at the foggy pier and handed him the brass compass.</p>
    <p>UNREAD_CH2_SPOILER Jonah confessed that he betrayed Tomas beneath the lighthouse.</p>
  </body>
</html>""",
        )
        zf.writestr(
            "OEBPS/ch3.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Chapter 3</title></head>
  <body>
    <p>FUTURE_CH3_ENDING Elena raised the sunken bell and Tomas returned safely home.</p>
  </body>
</html>""",
        )
    return buf.getvalue()


@pytest.fixture
def chat_env(tmp_path: Path):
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
    settings = Settings(
        _env_file=None,
        storage_backend="local",
        storage_dir=str(tmp_path),
        sarvam_api_key="dummy-chat-key",
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
        chat_chunk_target_chars=120,
        chat_chunk_max_chars=160,
        chat_max_passages=6,
        chat_max_context_chars=8000,
        chat_max_history_messages=6,
        chat_max_question_chars=500,
    )
    captured_calls: list[dict] = []

    class FakeSarvamClient:
        def __init__(self) -> None:
            self.fail_with: SarvamServiceError | None = None
            self.reply_text = "Based on what you've read so far, Elena carries her brother's brass compass."

        def generate_chat_answer(
            self,
            *,
            question: str,
            title: str,
            author: str | None,
            passages: list[tuple[str, str]],
            history: list[tuple[str, str]],
            is_completed: bool,
            **kwargs: object,
        ) -> str:
            captured_calls.append(
                {
                    "question": question,
                    "title": title,
                    "author": author,
                    "passages": passages,
                    "history": history,
                    "is_completed": is_completed,
                }
            )
            if self.fail_with is not None:
                raise self.fail_with
            return self.reply_text

    fake_sarvam = FakeSarvamClient()

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_sarvam_client] = lambda: fake_sarvam

    client = TestClient(app)
    try:
        yield client, session_factory, captured_calls, fake_sarvam, settings
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _upload_book(client: TestClient, filename: str, epub_bytes: bytes) -> str:
    resp = client.post(
        "/api/v1/books",
        files={"file": (filename, epub_bytes, "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert resp.status_code == 201
    return resp.json()["id"]


def test_chat_success_sources_persistence_and_history_clear(chat_env) -> None:
    client, _, captured, fake_sarvam, _ = chat_env
    book_id = _upload_book(client, "harbor.epub", build_chat_test_epub())

    # Progress ends right after paragraph 1 of Chapter 2 (spine index 2: nav=0, ch1=1, ch2=2, ch3=3).
    ch2_safe = "SAFE_CH2_PREFIX Elena met Jonah at the foggy pier and handed him the brass compass."
    safe_cfi = f"epubcfi(/6/6!/4/2/1:{len(ch2_safe)})"
    prog = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": safe_cfi, "chapter_href": "ch2.xhtml", "progress_percent": 55.0},
        headers=_make_auth_headers(),
    )
    assert prog.status_code == 200

    # Ask first question.
    reply1 = client.post(
        f"/api/v1/books/{book_id}/chat",
        json={"question": "Who gave Elena the brass compass?"},
        headers=_make_auth_headers(),
    )
    assert reply1.status_code == 200
    body1 = reply1.json()
    assert body1["is_completed"] is False
    assert body1["retrieval_mode"] == "lexical"
    assert body1["passages_used"] >= 1
    assert body1["user_message"]["role"] == "user"
    assert body1["assistant_message"]["role"] == "assistant"
    assert len(body1["assistant_message"]["sources"]) >= 1
    assert any(
        s["chapter_title"] in {"The Brass Compass", "The Foggy Pier"}
        for s in body1["assistant_message"]["sources"]
    )

    # Strict spoiler check: NO unread text from ch2 paragraph 2 or ch3 reached the model.
    all_passage_text = "\n".join(text for _, text in captured[0]["passages"])
    assert "ELENA_CH1_ORIGIN" in all_passage_text
    assert "SAFE_CH2_PREFIX" in all_passage_text
    assert "UNREAD_CH2_SPOILER" not in all_passage_text
    assert "FUTURE_CH3_ENDING" not in all_passage_text
    assert captured[0]["is_completed"] is False
    assert captured[0]["history"] == []

    # Follow-up question receives the safe prior turn as conversation context.
    fake_sarvam.reply_text = "Jonah is the harbor keeper who warned her about the northern lantern."
    reply2 = client.post(
        f"/api/v1/books/{book_id}/chat",
        json={"question": "Why did she meet Jonah?"},
        headers=_make_auth_headers(),
    )
    assert reply2.status_code == 200
    assert reply2.json()["history_messages_used"] == 2
    assert captured[1]["history"][0][0] == "user"
    assert captured[1]["history"][1][0] == "assistant"

    # Persisted history returns all 4 messages in exact order.
    hist = client.get(
        f"/api/v1/books/{book_id}/chat/history", headers=_make_auth_headers()
    )
    assert hist.status_code == 200
    hbody = hist.json()
    assert hbody["index_status"] == "ready"
    assert hbody["chunk_count"] >= 3
    assert [m["role"] for m in hbody["messages"]] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]

    # Clear history.
    cleared = client.delete(
        f"/api/v1/books/{book_id}/chat/history", headers=_make_auth_headers()
    )
    assert cleared.status_code == 200
    assert cleared.json()["deleted_messages"] == 4

    after_clear = client.get(
        f"/api/v1/books/{book_id}/chat/history", headers=_make_auth_headers()
    )
    assert after_clear.status_code == 200
    assert after_clear.json()["messages"] == []


def test_partial_chunk_truncation_never_leaks_unread_tail(chat_env) -> None:
    client, _, captured, _, _ = chat_env
    book_id = _upload_book(client, "harbor.epub", build_chat_test_epub())

    # Cut right inside the word boundary before "betrayed Tomas".
    p2_safe_prefix = "UNREAD_CH2_SPOILER Jonah confessed that"
    mid_cfi = f"epubcfi(/6/6!/4/4/1:{len(p2_safe_prefix)})"
    client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": mid_cfi, "chapter_href": "ch2.xhtml", "progress_percent": 60.0},
        headers=_make_auth_headers(),
    )

    resp = client.post(
        f"/api/v1/books/{book_id}/chat",
        json={"question": "What did Jonah confess?"},
        headers=_make_auth_headers(),
    )
    assert resp.status_code == 200
    combined = "\n".join(text for _, text in captured[0]["passages"])
    assert "confessed" in combined
    assert "betrayed Tomas" not in combined
    assert "FUTURE_CH3_ENDING" not in combined


def test_completed_book_allows_full_book_discussion_and_backward_move_filters_unsafe_history(
    chat_env,
) -> None:
    client, _, captured, fake_sarvam, _ = chat_env
    book_id = _upload_book(client, "harbor.epub", build_chat_test_epub())

    # 1. Start at 100% completed -> full-book discussion allowed.
    ch3_cfi = "epubcfi(/6/8!/4/2/1:20)"
    client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": ch3_cfi, "chapter_href": "ch3.xhtml", "progress_percent": 100.0},
        headers=_make_auth_headers(),
    )
    fake_sarvam.reply_text = "In the ending, Elena raises the sunken bell and Tomas returns."
    full_reply = client.post(
        f"/api/v1/books/{book_id}/chat",
        json={"question": "What happens to the sunken bell at the ending?"},
        headers=_make_auth_headers(),
    )
    assert full_reply.status_code == 200
    assert full_reply.json()["is_completed"] is True
    assert any("FUTURE_CH3_ENDING" in text for _, text in captured[0]["passages"])

    # 2. Move backward to Chapter 1 -> later completed message MUST NOT enter LLM history.
    ch1_cfi = "epubcfi(/6/4!/4/2/1:50)"
    client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": ch1_cfi, "chapter_href": "ch1.xhtml", "progress_percent": 20.0},
        headers=_make_auth_headers(),
    )
    back_reply = client.post(
        f"/api/v1/books/{book_id}/chat",
        json={"question": "Who is Elena?"},
        headers=_make_auth_headers(),
    )
    assert back_reply.status_code == 200
    assert back_reply.json()["is_completed"] is False
    assert back_reply.json()["history_messages_used"] == 0
    assert captured[1]["history"] == []
    combined = "\n".join(text for _, text in captured[1]["passages"])
    assert "ELENA_CH1_ORIGIN" in combined
    assert "SAFE_CH2_PREFIX" not in combined
    assert "FUTURE_CH3_ENDING" not in combined


def test_cross_book_isolation(chat_env) -> None:
    client, _, captured, _, _ = chat_env
    book_a = _upload_book(client, "harbor.epub", build_chat_test_epub())
    book_b = _upload_book(client, "other.epub", build_multi_chapter_epub())

    client.put(
        f"/api/v1/books/{book_a}/progress",
        json={"cfi": "epubcfi(/6/8!/4/2/1:10)", "chapter_href": "ch3.xhtml", "progress_percent": 100.0},
        headers=_make_auth_headers(),
    )
    client.put(
        f"/api/v1/books/{book_b}/progress",
        json={"cfi": "epubcfi(/6/10!/4/2/1:10)", "chapter_href": "ch3.xhtml", "progress_percent": 100.0},
        headers=_make_auth_headers(),
    )

    resp_b = client.post(
        f"/api/v1/books/{book_b}/chat",
        json={"question": "Tell me about ELENA_CH1_ORIGIN and AMBER_LANTERN_BEFORE."},
        headers=_make_auth_headers(),
    )
    assert resp_b.status_code == 200
    combined_b = "\n".join(text for _, text in captured[0]["passages"])
    assert "ELENA_CH1_ORIGIN" not in combined_b
    assert "FUTURE_CH3_ENDING" not in combined_b
    assert "AMBER_LANTERN_BEFORE" in combined_b


def test_validation_errors_missing_book_progress_and_provider_failure(chat_env) -> None:
    client, _, _, fake_sarvam, _ = chat_env

    # Missing book.
    missing = client.post(
        f"/api/v1/books/{uuid.uuid4()}/chat",
        json={"question": "Hello?"},
    )
    assert missing.status_code == 404
    assert client.get(f"/api/v1/books/{uuid.uuid4()}/chat/history").status_code == 404
    assert client.delete(f"/api/v1/books/{uuid.uuid4()}/chat/history").status_code == 404

    book_id = _upload_book(client, "harbor.epub", build_chat_test_epub())

    # Blank / oversized question.
    assert client.post(
        f"/api/v1/books/{book_id}/chat", json={"question": "   "},
        headers=_make_auth_headers(),
    ).status_code == 422
    assert (
        client.post(
            f"/api/v1/books/{book_id}/chat", json={"question": "x" * 501},
            headers=_make_auth_headers(),
        ).status_code
        == 422
    )

    # Missing reading progress.
    assert (
        client.post(
            f"/api/v1/books/{book_id}/chat",
            json={"question": "Who is Elena?"},
            headers=_make_auth_headers(),
        ).status_code
        == 409
    )

    # Provider failure propagates cleanly without persisting broken turn.
    client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": "epubcfi(/6/4!/4/2/1:40)", "chapter_href": "ch1.xhtml", "progress_percent": 15.0},
        headers=_make_auth_headers(),
    )
    fake_sarvam.fail_with = SarvamServiceError("Provider timeout", status_code=504)
    err = client.post(
        f"/api/v1/books/{book_id}/chat",
        json={"question": "Who is Elena?"},
        headers=_make_auth_headers(),
    )
    assert err.status_code == 504
    assert client.get(
        f"/api/v1/books/{book_id}/chat/history", headers=_make_auth_headers(),
    ).json()["messages"] == []


def test_unindexed_existing_book_and_duplicate_indexing_prevention(chat_env) -> None:
    client, session_factory, _, _, settings = chat_env
    book_id = uuid.UUID(_upload_book(client, "harbor.epub", build_chat_test_epub()))

    # Simulate a book uploaded before Milestone 8 by deleting its index & chunks.
    with session_factory() as db:
        db.execute(delete(BookChunk).where(BookChunk.book_id == book_id))
        db.execute(delete(BookIndexStatus).where(BookIndexStatus.book_id == book_id))
        db.commit()

    client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": "epubcfi(/6/4!/4/2/1:40)", "chapter_href": "ch1.xhtml", "progress_percent": 15.0},
        headers=_make_auth_headers(),
    )

    # Chat lazily indexes the existing book.
    resp = client.post(
        f"/api/v1/books/{book_id}/chat",
        json={"question": "What about Elena?"},
        headers=_make_auth_headers(),
    )
    assert resp.status_code == 200

    with session_factory() as db:
        first_count = len(
            db.scalars(select(BookChunk).where(BookChunk.book_id == book_id)).all()
        )
        assert first_count > 0

        # Calling index endpoint again does NOT duplicate chunks.
        idx_resp = client.post(
            f"/api/v1/books/{book_id}/index", headers=_make_auth_headers()
        )
        assert idx_resp.status_code == 200
        assert idx_resp.json()["status"] == "ready"
        assert idx_resp.json()["chunk_count"] == first_count

        # Forcing re-index replaces cleanly without duplicate chunk_index errors.
        from app.models.book import Book

        book = db.get(Book, book_id)
        assert book is not None
        ensure_book_indexed(db, book, build_chat_test_epub(), settings, force=True)
        after_force = len(
            db.scalars(select(BookChunk).where(BookChunk.book_id == book_id)).all()
        )
        assert after_force == first_count


def test_sarvam_chat_completion_keeps_reasoning_effort_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_payloads: list[dict] = []

    def fake_post(self, url, headers=None, json=None):
        captured_payloads.append(json)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "Grounded answer."},
                }
            ]
        }
        return resp

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    sarvam = SarvamClient(
        Settings(_env_file=None, sarvam_api_key="unit-test-key", chat_max_tokens=1536)
    )
    answer = sarvam.generate_chat_answer(
        question="Does Elena survive the ending?",
        title="Harbor of Echoes",
        author="Clara Vance",
        passages=[("Chapter: The Brass Compass", "Elena inherited a brass compass.")],
        history=[("user", "Who is Elena?"), ("assistant", "She inherited a compass.")],
        is_completed=False,
    )
    assert answer == "Grounded answer."
    assert len(captured_payloads) == 1
    payload = captured_payloads[0]
    assert payload["reasoning_effort"] == "none"
    assert payload["max_tokens"] == 1536
    assert "<book_passages>" in payload["messages"][1]["content"]
    assert "<conversation_history>" in payload["messages"][1]["content"]
    assert "<reader_question>" in payload["messages"][1]["content"]
