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
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.services.epub_text import CfiResolutionError, extract_text_up_to_cfi
from app.services.sarvam import (
    RecapGenerationResult,
    SarvamClient,
    SarvamServiceError,
    get_sarvam_client,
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


def build_multi_chapter_epub() -> bytes:
    """Create a synthetic EPUB with ZIP order intentionally reversed from spine order.

    Package children:
      /2 -> <metadata>
      /4 -> <manifest>
      /6 -> <spine>
    Spine itemrefs:
      /6/2 -> nav (properties="nav", excluded)
      /6/4 -> front (linear="no", excluded)
      /6/6 -> ch1 (id="itemref-ch1")
      /6/8 -> ch2 (id="itemref-ch2")
      /6/10 -> ch3 (id="itemref-ch3")
    """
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

        # Intentionally write chapters in reverse order relative to the spine.
        zf.writestr(
            "OEBPS/ch3.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch 3</title></head><body><p>LATER_CH3_SPOILER_OMEGA final twist revealed.</p></body></html>""",
        )
        zf.writestr(
            "OEBPS/ch2.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch 2</title></head><body><p>Chapter two begins. AMBER_LANTERN_BEFORE marks the clue. CRIMSON_VAULT_SPOILER reveals the traitor.</p><p>MID_PARAGRAPH_TWO_SPOILER hidden secret.</p></body></html>""",
        )
        zf.writestr(
            "OEBPS/ch1.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch 1</title></head><body><p id="p1">FIRST_CHAPTER_MARKER Mira boarded the night train.</p><p id="p2">SECOND_PARAGRAPH_CH1 She carried an iron compass.</p></body></html>""",
        )
        zf.writestr(
            "OEBPS/nav.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Nav</title></head><body><nav><p>NAV_DOC_SHOULD_NOT_APPEAR</p></nav></body></html>""",
        )
        zf.writestr(
            "OEBPS/front.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Front</title></head><body><p>NONLINEAR_FRONT_SHOULD_NOT_APPEAR</p></body></html>""",
        )

        opf = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>The Amber Lantern</dc:title>
    <dc:creator>Ada Vance</dc:creator>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="front" href="front.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch3" href="ch3.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="nav"/>
    <itemref idref="front" linear="no"/>
    <itemref id="itemref-ch1" idref="ch1"/>
    <itemref id="itemref-ch2" idref="ch2"/>
    <itemref id="itemref-ch3" idref="ch3"/>
  </spine>
</package>"""
        zf.writestr("OEBPS/content.opf", opf)

    return buffer.getvalue()


def build_inline_markup_epub() -> bytes:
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
            "OEBPS/ch1.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch 1</title></head><body><p>Before <em>italic clue</em> middle tail. AFTER_TAIL_SPOILER</p></body></html>""",
        )
        zf.writestr(
            "OEBPS/content.opf",
            """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Inline Test</dc:title></metadata>
  <manifest><item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="ch1"/></spine>
</package>""",
        )
    return buffer.getvalue()


@pytest.fixture
def recap_env(tmp_path: Path):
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
        max_epub_size_bytes=2 * 1024 * 1024,
        sarvam_api_key="test-key",
        sarvam_model="sarvam-105b",
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    captured: list[dict] = []

    class FakeSarvamClient:
        def generate_recap(self, *, text: str, title: str, author: str | None = None, **_kwargs: object):
            captured.append({"text": text, "title": title, "author": author})
            return RecapGenerationResult(
                recap="Mira boarded the train and spotted the amber lantern clue.",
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

    client = TestClient(app)
    try:
        yield client, captured, test_settings
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _upload_and_save_progress(
    client: TestClient,
    epub_bytes: bytes,
    cfi: str,
    chapter_href: str = "ch2.xhtml",
    progress_percent: float = 45.0,
) -> str:
    upload = client.post(
        "/api/v1/books",
        files={"file": ("amber-lantern.epub", epub_bytes, "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    assert upload.status_code == 201
    book_id = upload.json()["id"]

    prog = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={
            "cfi": cfi,
            "chapter_href": chapter_href,
            "progress_percent": progress_percent,
        },
        headers=_make_auth_headers(),
    )
    assert prog.status_code == 200
    return book_id


def test_recap_extracts_only_text_before_saved_cfi_and_respects_spine_order(
    recap_env,
) -> None:
    client, captured, _ = recap_env
    epub_bytes = build_multi_chapter_epub()

    # Exact offset inside ch2 <p0> right after "AMBER_LANTERN_BEFORE marks the clue."
    ch2_p0 = "Chapter two begins. AMBER_LANTERN_BEFORE marks the clue."
    cfi = f"epubcfi(/6/8[itemref-ch2]!/4/2/1:{len(ch2_p0)})"
    book_id = _upload_and_save_progress(client, epub_bytes, cfi)

    resp = client.post(
        f"/api/v1/books/{book_id}/recap", headers=_make_auth_headers()
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["book_id"] == book_id
    assert body["title"] == "The Amber Lantern"
    assert body["cfi"] == cfi
    assert body["chapter_href"] == "ch2.xhtml"
    assert body["progress_percent"] == 45.0
    assert body["chunk_count"] == 1
    assert "Mira boarded the train" in body["recap"]

    assert len(captured) == 1
    sent_text = captured[0]["text"]
    assert "FIRST_CHAPTER_MARKER" in sent_text
    assert "SECOND_PARAGRAPH_CH1" in sent_text
    assert "AMBER_LANTERN_BEFORE" in sent_text
    # Ensure spine order (ch1 strictly before ch2), not reversed ZIP order.
    assert sent_text.index("FIRST_CHAPTER_MARKER") < sent_text.index("AMBER_LANTERN_BEFORE")
    # Ensure non-story docs and all spoilers are strictly excluded.
    assert "NAV_DOC_SHOULD_NOT_APPEAR" not in sent_text
    assert "NONLINEAR_FRONT_SHOULD_NOT_APPEAR" not in sent_text
    assert "CRIMSON_VAULT_SPOILER" not in sent_text
    assert "MID_PARAGRAPH_TWO_SPOILER" not in sent_text
    assert "LATER_CH3_SPOILER_OMEGA" not in sent_text


def test_range_cfi_uses_start_bound_without_leaking_later_text() -> None:
    epub_bytes = build_multi_chapter_epub()
    ch2_prefix = "Chapter two begins. AMBER_LANTERN_BEFORE"
    ch2_end = "Chapter two begins. AMBER_LANTERN_BEFORE marks the clue. CRIMSON_VAULT_SPOILER"
    range_cfi = f"epubcfi(/6/8!/4/2/1,{f':{len(ch2_prefix)}'},{f':{len(ch2_end)}'})"

    extracted = extract_text_up_to_cfi(epub_bytes, range_cfi)

    assert "AMBER_LANTERN_BEFORE" in extracted.text
    assert "CRIMSON_VAULT_SPOILER" not in extracted.text


def test_chapter_boundary_excludes_entire_next_chapter() -> None:
    epub_bytes = build_multi_chapter_epub()
    # Start of ch2 (offset 0) -> only ch1 should be included.
    extracted = extract_text_up_to_cfi(epub_bytes, "epubcfi(/6/8!/4/2/1:0)")

    assert "FIRST_CHAPTER_MARKER" in extracted.text
    assert "SECOND_PARAGRAPH_CH1" in extracted.text
    assert "AMBER_LANTERN_BEFORE" not in extracted.text
    assert "CRIMSON_VAULT_SPOILER" not in extracted.text


def test_element_boundary_excludes_target_paragraph_and_after() -> None:
    epub_bytes = build_multi_chapter_epub()
    # Stop strictly before ch1 <p id="p2"> (/4/4).
    extracted = extract_text_up_to_cfi(epub_bytes, "epubcfi(/6/6!/4/4[p2])")

    assert "FIRST_CHAPTER_MARKER" in extracted.text
    assert "SECOND_PARAGRAPH_CH1" not in extracted.text
    assert "AMBER_LANTERN_BEFORE" not in extracted.text


def test_inline_markup_tail_offset_excludes_spoiler() -> None:
    epub_bytes = build_inline_markup_epub()
    # <p> has text="Before ", child <em>italic clue</em>, tail=" middle tail. AFTER_TAIL_SPOILER"
    # Step 3 refers to <em>.tail; offset 13 keeps " middle tail." only.
    extracted = extract_text_up_to_cfi(epub_bytes, "epubcfi(/6/2!/4/2/3:13)")

    assert "Before" in extracted.text
    assert "italic clue" in extracted.text
    assert "middle tail." in extracted.text
    assert "AFTER_TAIL_SPOILER" not in extracted.text


@pytest.mark.parametrize(
    "bad_cfi",
    [
        "not-a-cfi",
        "epubcfi()",
        "epubcfi(/6/99!/4/2/1:0)",
        "epubcfi(/6/8[wrong-id]!/4/2/1:5)",
        "epubcfi(/6/8!/4/2/1:99999)",
        "epubcfi(/6/8!/4/99/1:0)",
        "epubcfi(/6/8!/4/2/1:0!extra)",
        "epubcfi(/6/8!/4/2/1~1.5)",
    ],
)
def test_invalid_cfis_return_422_and_never_call_sarvam(
    recap_env,
    bad_cfi: str,
) -> None:
    client, captured, _ = recap_env
    epub_bytes = build_multi_chapter_epub()
    book_id = _upload_and_save_progress(client, epub_bytes, bad_cfi)

    resp = client.post(
        f"/api/v1/books/{book_id}/recap", headers=_make_auth_headers()
    )

    assert resp.status_code == 422
    assert "resolve saved reading location" in resp.json()["detail"].lower()
    assert captured == []


def test_empty_extracted_text_returns_422_without_calling_sarvam(recap_env) -> None:
    client, captured, _ = recap_env
    epub_bytes = build_multi_chapter_epub()
    # Start of ch1 at offset 0 (preceded only by nav and non-linear front matter).
    book_id = _upload_and_save_progress(
        client, epub_bytes, "epubcfi(/6/6!/4/2/1:0)", chapter_href="ch1.xhtml"
    )

    resp = client.post(
        f"/api/v1/books/{book_id}/recap", headers=_make_auth_headers()
    )

    assert resp.status_code == 422
    assert "no readable story text" in resp.json()["detail"].lower()
    assert captured == []


def test_recap_missing_book_and_missing_progress(recap_env) -> None:
    client, captured, _ = recap_env

    missing_book_resp = client.post(f"/api/v1/books/{uuid.uuid4()}/recap")
    assert missing_book_resp.status_code == 404
    assert missing_book_resp.json() == {"detail": "Book not found."}

    epub_bytes = build_multi_chapter_epub()
    upload = client.post(
        "/api/v1/books",
        files={"file": ("no-progress.epub", epub_bytes, "application/epub+zip")},
        headers=_make_auth_headers(),
    )
    book_id = upload.json()["id"]

    missing_progress_resp = client.post(
        f"/api/v1/books/{book_id}/recap", headers=_make_auth_headers()
    )
    assert missing_progress_resp.status_code == 409
    assert "no saved reading progress" in missing_progress_resp.json()["detail"].lower()
    assert captured == []


def test_recap_propagates_sarvam_api_failure(recap_env) -> None:
    client, _, _ = recap_env
    epub_bytes = build_multi_chapter_epub()
    book_id = _upload_and_save_progress(
        client, epub_bytes, "epubcfi(/6/8!/4/2/1:30)"
    )

    class FailingSarvamClient:
        def generate_recap(self, *, text: str, title: str, author: str | None = None, **_kwargs: object):
            raise SarvamServiceError(
                "Recap generation timed out while contacting Sarvam AI.",
                status_code=504,
            )

    app.dependency_overrides[get_sarvam_client] = lambda: FailingSarvamClient()

    resp = client.post(
        f"/api/v1/books/{book_id}/recap", headers=_make_auth_headers()
    )
    assert resp.status_code == 504
    assert "timed out" in resp.json()["detail"].lower()


def test_sarvam_client_chunks_in_order_and_separates_instructions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_requests: list[dict] = []

    def fake_post(self, url, headers=None, json=None):
        sent_requests.append({"url": url, "headers": headers, "json": json})
        idx = len(sent_requests)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [{"message": {"role": "assistant", "content": f"Summary {idx}"}}]
        }
        return resp

    monkeypatch.setattr(httpx.Client, "post", fake_post)

    settings = Settings(
        sarvam_api_key="unit-test-key",
        sarvam_model="sarvam-105b",
        sarvam_api_url="https://api.sarvam.ai/v2/chat/completions",
        recap_chunk_char_limit=80,
        recap_max_chunks=10,
    )
    client = SarvamClient(settings)
    text = (
        "CHUNK_ONE_ALPHA Mira finds a silver ticket on the platform.\n\n"
        "CHUNK_TWO_BETA The night train departs past the river locks.\n\n"
        "CHUNK_THREE_GAMMA Inside cabin four sits an empty brass cage."
    )

    result = client.generate_recap(text=text, title="Test Book", author="Ada")

    assert result.chunk_count >= 2
    assert len(sent_requests) == result.chunk_count + 1  # ordered chunks + synthesis

    for req in sent_requests:
        assert req["url"] == "https://api.sarvam.ai/v2/chat/completions"
        assert req["headers"]["api-subscription-key"] == "unit-test-key"
        assert req["json"]["model"] == "sarvam-105b"
        system_msg, user_msg = req["json"]["messages"]
        assert system_msg["role"] == "system"
        assert user_msg["role"] == "user"

    # Verify reading order across chunk calls.
    combined_user = "\n".join(
        r["json"]["messages"][1]["content"] for r in sent_requests[:-1]
    )
    assert combined_user.index("CHUNK_ONE_ALPHA") < combined_user.index("CHUNK_TWO_BETA")
    assert combined_user.index("CHUNK_TWO_BETA") < combined_user.index("CHUNK_THREE_GAMMA")
    assert "<book_excerpt>" in sent_requests[0]["json"]["messages"][1]["content"]
    assert "<section_summaries>" in sent_requests[-1]["json"]["messages"][1]["content"]


def test_sarvam_client_rejects_excessive_chunks_instead_of_dropping() -> None:
    settings = Settings(
        sarvam_api_key="unit-test-key",
        recap_chunk_char_limit=20,
        recap_max_chunks=2,
    )
    client = SarvamClient(settings)
    long_text = "\n\n".join(f"Paragraph {i} text content" for i in range(6))

    with pytest.raises(SarvamServiceError) as exc_info:
        client.generate_recap(text=long_text, title="Long Book")

    assert exc_info.value.status_code == 422
    assert "chunk limit" in exc_info.value.message.lower()


def test_sarvam_client_handles_missing_key_timeout_and_empty_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    no_key_client = SarvamClient(Settings(sarvam_api_key=""))
    with pytest.raises(SarvamServiceError) as missing_exc:
        no_key_client.generate_recap(text="Some text", title="Book")
    assert missing_exc.value.status_code == 503

    configured = SarvamClient(Settings(sarvam_api_key="unit-test-key"))

    def raise_timeout(self, url, headers=None, json=None):
        raise httpx.TimeoutException("timeout")

    monkeypatch.setattr(httpx.Client, "post", raise_timeout)
    with pytest.raises(SarvamServiceError) as timeout_exc:
        configured.generate_recap(text="Some text", title="Book")
    assert timeout_exc.value.status_code == 504

    def return_empty(self, url, headers=None, json=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"choices": [{"message": {"content": "   "}}]}
        return resp

    monkeypatch.setattr(httpx.Client, "post", return_empty)
    with pytest.raises(SarvamServiceError) as empty_exc:
        configured.generate_recap(text="Some text", title="Book")
    assert empty_exc.value.status_code == 502

    def return_auth_error(self, url, headers=None, json=None):
        resp = MagicMock()
        resp.status_code = 401
        return resp

    monkeypatch.setattr(httpx.Client, "post", return_auth_error)
    with pytest.raises(SarvamServiceError) as auth_exc:
        configured.generate_recap(text="Some text", title="Book")
    assert auth_exc.value.status_code == 502


def test_sarvam_client_handles_length_truncation_with_reasoning_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured = SarvamClient(
        Settings(
            sarvam_api_key="unit-test-key",
            sarvam_max_tokens=1500,
            sarvam_chunk_max_tokens=900,
        )
    )

    def return_null_content_length(self, url, headers=None, json=None):
        assert json["max_tokens"] == 1500
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [
                {
                    "finish_reason": "length",
                    "message": {"role": "assistant", "content": None},
                }
            ],
            "usage": {"completion_tokens_details": {"reasoning_tokens": 99}},
        }
        return resp

    monkeypatch.setattr(httpx.Client, "post", return_null_content_length)
    with pytest.raises(SarvamServiceError) as null_exc:
        configured.generate_recap(text="Short excerpt", title="Book")
    assert null_exc.value.status_code == 502
    assert "token limit" in null_exc.value.message.lower()
    assert "1500" in null_exc.value.message

    def return_partial_content_length(self, url, headers=None, json=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [
                {
                    "finish_reason": "length",
                    "message": {"role": "assistant", "content": "Cut off mid sent"},
                }
            ]
        }
        return resp

    monkeypatch.setattr(httpx.Client, "post", return_partial_content_length)
    with pytest.raises(SarvamServiceError) as partial_exc:
        configured.generate_recap(text="Short excerpt", title="Book")
    assert partial_exc.value.status_code == 502
    assert "truncated" in partial_exc.value.message.lower()


def test_sarvam_default_token_budgets_are_4096() -> None:
    defaults = Settings(_env_file=None)
    assert defaults.sarvam_max_tokens == 4096
    assert defaults.sarvam_chunk_max_tokens == 4096


def test_sarvam_client_serializes_reasoning_effort_none_over_http(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    raw_bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        raw_bodies.append(request.content)
        return httpx.Response(
            200,
            json={
                "model": "sarvam-105b",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "Concise recap without reasoning.",
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 42,
                    "completion_tokens": 8,
                    "completion_tokens_details": {"reasoning_tokens": 0},
                },
            },
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", mock_client)

    secret_key = "dummy-secret-key-never-log"
    secret_book_phrase = "SECRET_BOOK_TEXT_NEVER_LOG"
    client = SarvamClient(Settings(_env_file=None, sarvam_api_key=secret_key))

    with caplog.at_level("INFO", logger="app.services.sarvam"):
        result = client.generate_recap(
            text=f"Short excerpt with {secret_book_phrase}.",
            title="Book",
        )

    assert result.chunk_count == 1
    assert result.recap == "Concise recap without reasoning."
    assert len(raw_bodies) == 1

    raw_text = raw_bodies[0].decode("utf-8")
    assert '"reasoning_effort":"none"' in raw_text or '"reasoning_effort": "none"' in raw_text
    assert '"reasoning_effort":null' not in raw_text
    assert '"reasoning_effort": null' not in raw_text
    assert '"None"' not in raw_text

    import json as json_lib

    parsed = json_lib.loads(raw_text)
    assert parsed["reasoning_effort"] == "none"
    assert parsed["max_tokens"] == 4096

    log_output = "\n".join(record.getMessage() for record in caplog.records)
    assert "status=200" in log_output
    assert "model=sarvam-105b" in log_output
    assert "finish_reason=stop" in log_output
    assert "prompt_tokens=42" in log_output
    assert "completion_tokens=8" in log_output
    assert "reasoning_tokens=0" in log_output
    assert "has_content=True" in log_output
    assert secret_key not in log_output
    assert secret_book_phrase not in log_output
    assert "Concise recap without reasoning." not in log_output


def test_sarvam_client_all_stages_use_configured_token_budgets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []

    def fake_post(self, url, headers=None, json=None):
        calls.append(json)
        user_msg = json["messages"][1]["content"]
        content = (
            "Short condensed summary."
            if "Condense" in user_msg
            else "Summary text long enough to trigger condensation pass."
        )
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": content,
                    },
                }
            ]
        }
        return resp

    monkeypatch.setattr(httpx.Client, "post", fake_post)

    # 1. Single recap stage -> sarvam_max_tokens
    single_client = SarvamClient(
        Settings(
            _env_file=None,
            sarvam_api_key="unit-test-key",
            sarvam_max_tokens=4096,
            sarvam_chunk_max_tokens=2500,
            recap_chunk_char_limit=200,
        )
    )
    single_result = single_client.generate_recap(text="Short chapter.", title="Book")
    assert single_result.chunk_count == 1
    assert len(calls) == 1
    assert calls[0]["max_tokens"] == 4096
    assert calls[0]["reasoning_effort"] == "none"

    # 2. Multi-chunk: chunk summaries + intermediate condensation + final synthesis
    calls.clear()
    multi_client = SarvamClient(
        Settings(
            _env_file=None,
            sarvam_api_key="unit-test-key",
            sarvam_max_tokens=4096,
            sarvam_chunk_max_tokens=2500,
            recap_chunk_char_limit=70,
            recap_max_chunks=10,
        )
    )
    long_text = (
        "First paragraph has plenty of words to form its own chunk.\n\n"
        "Second paragraph has plenty of words to form another chunk."
    )
    multi_result = multi_client.generate_recap(text=long_text, title="Book")

    assert multi_result.chunk_count == 2
    # Expect: 2 chunk summaries + 2 intermediate condensation calls + 1 final synthesis
    assert len(calls) == 5
    assert [c["max_tokens"] for c in calls] == [2500, 2500, 2500, 2500, 4096]
    assert all(c["reasoning_effort"] == "none" for c in calls)


def test_sarvam_client_uses_configured_chunk_and_final_token_budgets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    budgets: list[int] = []

    def fake_post(self, url, headers=None, json=None):
        budgets.append(json["max_tokens"])
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "Valid summary."},
                }
            ]
        }
        return resp

    monkeypatch.setattr(httpx.Client, "post", fake_post)

    client = SarvamClient(
        Settings(
            sarvam_api_key="unit-test-key",
            sarvam_max_tokens=2400,
            sarvam_chunk_max_tokens=1100,
            recap_chunk_char_limit=60,
            recap_max_chunks=10,
        )
    )
    text = (
        "First paragraph has enough words to fill its own chunk.\n\n"
        "Second paragraph also fills its own chunk completely."
    )
    result = client.generate_recap(text=text, title="Book")

    assert result.chunk_count == 2
    assert budgets == [1100, 1100, 2400]


def test_settings_loads_sarvam_key_from_explicit_env_file_regardless_of_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        'SARVAM_API_KEY="dummy-test-key-value"\n'
        'SARVAM_MODEL="sarvam-105b"\n'
        "SARVAM_MAX_TOKENS=2200\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("SARVAM_MODEL", raising=False)
    monkeypatch.delenv("SARVAM_MAX_TOKENS", raising=False)
    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    loaded = Settings(_env_file=env_file)
    assert loaded.sarvam_api_key == "dummy-test-key-value"
    assert loaded.sarvam_model == "sarvam-105b"
    assert loaded.sarvam_max_tokens == 2200
