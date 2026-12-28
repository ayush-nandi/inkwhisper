"""Milestone 10: Multilingual Reading Intelligence, Unified Companion, TTS, and Passage QA tests."""

import io
import time
import wave
import zipfile
from pathlib import Path
from uuid import UUID

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.core.languages import (
    SUPPORTED_LANGUAGES,
    build_response_language_instruction,
    detect_language_from_text,
    normalize_language_code,
    parse_speaker_overrides,
    resolve_tts_speaker,
    validate_tts_speaker_for_language,
)
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.book import Book
from app.models.chat import ChatConversation, ChatMessage
from app.services.epub import parse_and_validate_epub
from app.services.retrieval import _tokenize
from app.services.sarvam import (
    FullBookRecapResult,
    RecapGenerationResult,
    SarvamClient,
    get_sarvam_client,
)
from app.services.sarvam_tts import (
    SarvamTtsClient,
    SarvamTtsError,
    TtsSynthesisResult,
    get_sarvam_tts_client,
    split_text_for_tts,
)
from app.services.storage import (
    LocalStorageBackend,
    compute_recap_audio_cache_hash,
    get_storage_backend,
)

TEST_HS_SECRET = "test-supabase-jwt-secret-milestone-10-00000"
TEST_SUPABASE_URL = "https://m10-project.supabase.co"
TEST_USER_ID = "33333333-3333-4333-8333-333333333333"


def _auth_headers(user_id: str = TEST_USER_ID) -> dict[str, str]:
    token = jwt.encode(
        {
            "sub": user_id,
            "email": "reader@inkwhisper.test",
            "aud": "authenticated",
            "iss": f"{TEST_SUPABASE_URL}/auth/v1",
            "exp": int(time.time()) + 3600,
        },
        TEST_HS_SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _make_wav(frame_count: int = 80) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * frame_count)
    return buf.getvalue()


def _build_epub(
    *,
    title: str,
    language: str,
    chapters: list[tuple[str, str]],
) -> bytes:
    buf = io.BytesIO()
    manifest_items = []
    spine_items = []
    with zipfile.ZipFile(buf, "w") as zf:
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
        for idx, (ch_title, body_text) in enumerate(chapters, start=1):
            href = f"ch{idx}.xhtml"
            manifest_items.append(
                f'<item id="ch{idx}" href="{href}" media-type="application/xhtml+xml"/>'
            )
            spine_items.append(f'<itemref idref="ch{idx}"/>')
            zf.writestr(
                f"OEBPS/{href}",
                f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{language}">
  <head><title>{ch_title}</title></head>
  <body><h1>{ch_title}</h1><p>{body_text}</p></body>
</html>""",
            )
        zf.writestr(
            "OEBPS/content.opf",
            f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">urn:uuid:test-{abs(hash(title))}</dc:identifier>
    <dc:title>{title}</dc:title>
    <dc:creator>Test Author</dc:creator>
    <dc:language>{language}</dc:language>
  </metadata>
  <manifest>
    {''.join(manifest_items)}
  </manifest>
  <spine>
    {''.join(spine_items)}
  </spine>
</package>""",
        )
    return buf.getvalue()


@pytest.fixture()
def m10_env(tmp_path: Path):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    settings = Settings(
        storage_backend="local",
        storage_dir=str(tmp_path / "storage"),
        sarvam_api_key="test-key",
        sarvam_model="sarvam-105b",
        sarvam_tts_model="bulbul:v4-flash",
        sarvam_tts_speaker="shubh_en_audiobook",
        sarvam_tts_speaker_overrides={"bn-IN": "arnab_bn_conversation"},
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
        book_completion_threshold_percent=98.0,
    )
    calls: dict[str, list[dict]] = {"chat": [], "recap": [], "full": [], "tts": []}
    wav = _make_wav()

    class RecordingSarvamClient:
        def generate_chat_answer(self, **kwargs):
            calls["chat"].append(kwargs)
            return f"Reply in {kwargs.get('response_language')}"

        def generate_recap(self, **kwargs):
            calls["recap"].append(kwargs)
            return RecapGenerationResult(
                recap=f"Recap in {kwargs.get('response_language')}",
                chunk_count=1,
            )

        def generate_full_book_recap(self, **kwargs):
            calls["full"].append(kwargs)
            lang = kwargs.get("response_language", "en-IN")
            return FullBookRecapResult(
                overall_story=f"Full overview in {lang}",
                major_events=[f"Major event in {lang}"],
                character_development=f"Arc in {lang}",
                themes=[f"Theme {lang}"],
                ending=f"Ending in {lang}",
                narration_text=f"Narration in {lang}",
                chunk_count=1,
            )

    class RecordingTtsClient:
        def synthesize_text(self, text: str, *, language_code=None, speaker=None):
            calls["tts"].append(
                {"text": text, "language_code": language_code, "speaker": speaker}
            )
            return TtsSynthesisResult(
                audio_bytes=wav,
                content_type="audio/wav",
                chunk_count=1,
                language_code=language_code or "en-IN",
                speaker=speaker,
            )

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_backend] = lambda: LocalStorageBackend(settings)
    app.dependency_overrides[get_sarvam_client] = lambda: RecordingSarvamClient()
    app.dependency_overrides[get_sarvam_tts_client] = lambda: RecordingTtsClient()

    client = TestClient(app)
    try:
        yield client, session_factory, settings, calls
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def test_supported_languages_registry_and_normalization():
    codes = [spec.code for spec in SUPPORTED_LANGUAGES]
    assert codes == [
        "en-IN",
        "hi-IN",
        "bn-IN",
        "gu-IN",
        "kn-IN",
        "ml-IN",
        "mr-IN",
        "od-IN",
        "pa-IN",
        "ta-IN",
        "te-IN",
    ]
    assert normalize_language_code("en-US") == "en-IN"
    assert normalize_language_code("or") == "od-IN"
    assert normalize_language_code("ori-IN") == "od-IN"
    assert normalize_language_code("bn_BD") == "bn-IN"
    assert normalize_language_code("bangla") == "bn-IN"
    assert normalize_language_code("xx-INVALID") is None


def test_language_detection_prefers_real_script_over_wrong_metadata():
    bn_text = "রবীন্দ্রনাথের গল্পে নদীর তীরে সন্ধ্যা নেমে এল এবং নৌকাটি ঘাটে ফিরে এল।" * 5
    res = detect_language_from_text(bn_text, metadata_language="en")
    assert res.language_code == "bn-IN"
    assert res.source == "text"

    mr_text = "तो आज घरी आला आहे आणि त्याने आपल्या मित्रासोबत ही गोष्ट सांगितली नाही." * 4
    mr_res = detect_language_from_text(mr_text, metadata_language="mr")
    assert mr_res.language_code == "mr-IN"
    assert mr_res.source == "metadata+text"

    hi_text = "वह शाम को घर लौटा और उसने अपनी माँ को पूरी कहानी सुनाई थी।" * 4
    hi_res = detect_language_from_text(hi_text, metadata_language="hi")
    assert hi_res.language_code == "hi-IN"

    en_text = "The lantern glowed faintly above the harbor pier as the tide turned inward." * 4
    en_res = detect_language_from_text(en_text, metadata_language="en-US")
    assert en_res.language_code == "en-IN"
    assert en_res.source == "metadata+text"


def test_indic_tokenization_and_danda_sentence_splitting():
    bn_tokens = _tokenize("রবীন্দ্রনাথের নৌকা নদীর ঘাটে থামল।")
    assert "রবীন্দ্রনাথের" in bn_tokens
    assert "নৌকা" in bn_tokens
    assert "নদীর" in bn_tokens

    hindi_text = "पहला वाक्य पूरा हुआ। दूसरा वाक्य भी यहाँ है॥ तीसरा वाक्य!"
    chunks = split_text_for_tts(hindi_text, max_chars=30)
    assert len(chunks) >= 2
    assert "पहला वाक्य पूरा हुआ।" in chunks[0]


def test_tts_speaker_resolution_all_11_languages_and_validation():
    expected = {
        "en-IN": "shubh_en_audiobook",
        "hi-IN": "kavya_hi_conversational",
        "bn-IN": "roopa_bn_conversational",
        "gu-IN": "pooja_gu_conversational",
        "kn-IN": "chaitra_kn_narration",
        "ml-IN": "anagha_ml_companion",
        "mr-IN": "mrunal_mr_narration",
        "od-IN": "debasish_or_narration",
        "pa-IN": "harpreet_pa_narration",
        "ta-IN": "meenakshi_ta_narration",
        "te-IN": "lavanya_te_narration",
    }
    for code, speaker in expected.items():
        assert (
            resolve_tts_speaker(code, english_default_speaker="shubh_en_audiobook")
            == speaker
        )
        assert validate_tts_speaker_for_language(speaker, code) == speaker

    # Valid language-matched override works (including Odia tag 'or' for 'od-IN').
    assert (
        resolve_tts_speaker("bn-IN", overrides={"bn-IN": "arnab_bn_conversation"})
        == "arnab_bn_conversation"
    )
    assert (
        parse_speaker_overrides('{"od-IN": "barsha_or_stories", "ta-IN": "gokul_ta_narration"}')
        == {"od-IN": "barsha_or_stories", "ta-IN": "gokul_ta_narration"}
    )

    # Mismatched language tag fails loudly with actionable message.
    with pytest.raises(ValueError, match="does not match"):
        resolve_tts_speaker("bn-IN", overrides={"bn-IN": "kavya_hi_conversational"})

    # Bare Bulbul v3 short name rejected for bulbul:v4-flash.
    with pytest.raises(ValueError, match="Bulbul v4 Flash"):
        validate_tts_speaker_for_language("shubh", "en-IN", model="bulbul:v4-flash")

    # Unsupported language key or blank override rejected.
    with pytest.raises(ValueError, match="Unsupported language"):
        parse_speaker_overrides('{"xx-IN": "foo_xx_narration"}')
    with pytest.raises(ValueError, match="Blank speaker"):
        parse_speaker_overrides('{"bn-IN": "   "}')


def test_tts_client_sends_verified_language_and_speaker_payload(monkeypatch):
    import base64
    import httpx

    sent_payloads: list[dict] = []
    sample_b64 = base64.b64encode(_make_wav()).decode("ascii")

    class FakeResponse:
        status_code = 200
        headers = {}

        def json(self):
            return {"audios": [sample_b64]}

    class FakeHttpClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def post(self, _url, *, headers, json):
            assert "api-subscription-key" in headers
            sent_payloads.append(json)
            return FakeResponse()

    monkeypatch.setattr(httpx, "Client", FakeHttpClient)

    settings = Settings(
        sarvam_api_key="dummy-key",
        sarvam_tts_model="bulbul:v4-flash",
        sarvam_tts_speaker="shubh_en_audiobook",
    )
    client = SarvamTtsClient(settings)

    res_od = client.synthesize_text("ଏହା ଏକ ପରୀକ୍ଷା।", language_code="od-IN")
    assert res_od.language_code == "od-IN"
    assert res_od.speaker == "debasish_or_narration"
    assert sent_payloads[-1]["language_code"] == "od-IN"
    assert sent_payloads[-1]["speaker"] == "debasish_or_narration"
    assert sent_payloads[-1]["model"] == "bulbul:v4-flash"

    # Invalid speaker override raises clean 422 SarvamTtsError without hitting HTTP.
    with pytest.raises(SarvamTtsError) as exc_info:
        client.synthesize_text(
            "Hello world.",
            language_code="ta-IN",
            speaker="kavya_hi_conversational",
        )
    assert exc_info.value.status_code == 422


def test_audio_cache_hash_distinguishes_language_and_speaker():
    base = compute_recap_audio_cache_hash(
        text="Same text",
        model="bulbul:v4-flash",
        speaker="roopa_bn_conversational",
        language_code="bn-IN",
        output_format="wav",
    )
    diff_lang = compute_recap_audio_cache_hash(
        text="Same text",
        model="bulbul:v4-flash",
        speaker="kavya_hi_conversational",
        language_code="hi-IN",
        output_format="wav",
    )
    diff_speaker = compute_recap_audio_cache_hash(
        text="Same text",
        model="bulbul:v4-flash",
        speaker="arnab_bn_conversation",
        language_code="bn-IN",
        output_format="wav",
    )
    assert base != diff_lang
    assert base != diff_speaker


def test_languages_endpoint_returns_all_11_languages(m10_env):
    client, *_ = m10_env
    resp = client.get("/api/v1/languages")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 11
    assert any(item["code"] == "bn-IN" and item["native_name"] == "বাংলা" for item in data)
    assert any(item["code"] == "od-IN" and item["english_name"] == "Odia" for item in data)


def test_bengali_book_upload_preferences_multilingual_chat_recap_tts_and_passage(m10_env):
    client, session_factory, _, calls = m10_env

    bn_ch1 = (
        "অমল ভোরবেলা নদীর ঘাটে পৌঁছাল এবং বৃদ্ধ মাঝির কাছ থেকে একটি পুরনো চিঠি পেল।"
        " SAFE_BN_MARKER চিঠিটিতে শহরের কথা লেখা ছিল।"
    )
    bn_ch2 = "FUTURE_SPOILER_BN_TOKEN শেষ অধ্যায়ে অমল চিঠিটি আগুনে পুড়িয়ে দিল।"
    epub_bytes = _build_epub(
        title="নদীর চিঠি",
        language="en",  # deliberately wrong metadata; script detection must win
        chapters=[("অধ্যায় ১", bn_ch1), ("অধ্যায় ২", bn_ch2)],
    )

    # Confirm parser detects bn-IN directly from text.
    meta = parse_and_validate_epub(epub_bytes, "nodir-chithi.epub")
    assert meta.detected_language == "bn-IN"

    # 1. Upload Bengali book.
    upload = client.post(
        "/api/v1/books",
        files={"file": ("nodir-chithi.epub", epub_bytes, "application/epub+zip")},
        headers=_auth_headers(),
    )
    assert upload.status_code == 201
    book = upload.json()
    book_id = book["id"]
    assert book["detected_language"] == "bn-IN"
    assert book["language"] == "bn-IN"

    # 2. Save reading progress strictly in chapter 1 (before chapter 2 spoiler).
    prog = client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": "epubcfi(/6/2!/4/4/1:40)", "chapter_href": "ch1.xhtml", "progress_percent": 40.0},
        headers=_auth_headers(),
    )
    assert prog.status_code == 200

    # 3. Default conversation language matches book's detected Bengali.
    history0 = client.get(f"/api/v1/books/{book_id}/chat/history", headers=_auth_headers())
    assert history0.status_code == 200
    assert history0.json()["book_language"] == "bn-IN"
    assert history0.json()["response_language"] == "bn-IN"

    # 4. Change response language to English (book's original language stays bn-IN).
    pref = client.patch(
        f"/api/v1/books/{book_id}/chat/preferences",
        json={"response_language": "en-IN"},
        headers=_auth_headers(),
    )
    assert pref.status_code == 200
    assert pref.json()["book_language"] == "bn-IN"
    assert pref.json()["response_language"] == "en-IN"

    # 5. Ask a Bengali passage question in English; verify spoiler boundary holds!
    passage_resp = client.post(
        f"/api/v1/books/{book_id}/chat",
        json={
            "question": "Explain what happens here in plain English.",
            "language_code": "en-IN",
            "passage": {
                "text": "অমল ভোরবেলা নদীর ঘাটে পৌঁছাল এবং বৃদ্ধ মাঝির কাছ থেকে একটি পুরনো চিঠি পেল।",
                "action": "explain",
                "chapter_href": "ch1.xhtml",
            },
        },
        headers=_auth_headers(),
    )
    assert passage_resp.status_code == 200
    pdata = passage_resp.json()
    assert pdata["user_message"]["message_type"] == "passage_question"
    assert pdata["user_message"]["metadata"]["passage"]["action"] == "explain"
    assert pdata["response_language"] == "en-IN"
    chat_call = calls["chat"][-1]
    assert chat_call["response_language"] == "en-IN"
    assert chat_call["book_language"] == "bn-IN"
    assert chat_call["passage_action"] == "explain"
    combined_passages = "\n".join(content for _, content in chat_call["passages"])
    assert "FUTURE_SPOILER_BN_TOKEN" not in combined_passages

    # 6. Switch response language to Hindi and generate a spoiler-aware recap card.
    client.patch(
        f"/api/v1/books/{book_id}/chat/preferences",
        json={"response_language": "hi-IN"},
        headers=_auth_headers(),
    )
    recap_resp = client.post(
        f"/api/v1/books/{book_id}/recap",
        json={"language_code": "hi-IN"},
        headers=_auth_headers(),
    )
    assert recap_resp.status_code == 200
    rdata = recap_resp.json()
    assert rdata["language_code"] == "hi-IN"
    assert rdata["message_id"] is not None
    assert "FUTURE_SPOILER_BN_TOKEN" not in calls["recap"][-1]["text"]

    # 7. Generate Hindi voice recap attached to the persisted recap message.
    audio_resp = client.post(
        f"/api/v1/books/{book_id}/recap/audio",
        json={
            "text": rdata["recap"],
            "cfi": rdata["cfi"],
            "language_code": "hi-IN",
            "message_id": rdata["message_id"],
        },
        headers=_auth_headers(),
    )
    assert audio_resp.status_code == 200
    assert audio_resp.headers["x-audio-language"] == "hi-IN"
    assert audio_resp.headers["x-audio-speaker"] == "kavya_hi_conversational"
    assert calls["tts"][-1]["language_code"] == "hi-IN"
    assert calls["tts"][-1]["speaker"] == "kavya_hi_conversational"

    # 8. Unified conversation history contains passage Q&A + recap card with audio metadata!
    hist = client.get(f"/api/v1/books/{book_id}/chat/history", headers=_auth_headers())
    assert hist.status_code == 200
    messages = hist.json()["messages"]
    assert [m["message_type"] for m in messages] == [
        "passage_question",
        "passage_question",
        "recap_partial",
    ]
    recap_card = messages[-1]
    assert recap_card["language_code"] == "hi-IN"
    assert recap_card["metadata"]["audio"]["language_code"] == "hi-IN"
    assert recap_card["metadata"]["audio"]["cache_hash"]

    # 9. Full-book recap remains locked at 40% completion!
    locked = client.post(
        f"/api/v1/books/{book_id}/recap/full",
        json={"language_code": "bn-IN"},
        headers=_auth_headers(),
    )
    assert locked.status_code == 409

    # 10. Completing the book unlocks full-book recap AND caches separately by language.
    client.put(
        f"/api/v1/books/{book_id}/progress",
        json={"cfi": "epubcfi(/6/4!/4/4/1:10)", "chapter_href": "ch2.xhtml", "progress_percent": 100.0},
        headers=_auth_headers(),
    )
    full_bn = client.post(
        f"/api/v1/books/{book_id}/recap/full",
        json={"language_code": "bn-IN"},
        headers=_auth_headers(),
    )
    assert full_bn.status_code == 200
    assert full_bn.json()["language_code"] == "bn-IN"

    full_hi = client.post(
        f"/api/v1/books/{book_id}/recap/full",
        json={"language_code": "hi-IN"},
        headers=_auth_headers(),
    )
    assert full_hi.status_code == 200
    assert full_hi.json()["language_code"] == "hi-IN"
    assert len(calls["full"]) == 2  # separate caches per language!

    # 11. User-configured speaker override for Bengali is used for full-book Bengali audio.
    full_audio_bn = client.post(
        f"/api/v1/books/{book_id}/recap/full/audio",
        json={
            "text": full_bn.json()["narration_text"],
            "language_code": "bn-IN",
            "message_id": full_bn.json()["message_id"],
        },
        headers=_auth_headers(),
    )
    assert full_audio_bn.status_code == 200
    assert full_audio_bn.json()["language_code"] == "bn-IN"
    assert full_audio_bn.json()["speaker"] == "arnab_bn_conversation"

    # 12. Editing original book language updates metadata without losing conversation history.
    edit_lang = client.patch(
        f"/api/v1/books/{book_id}/language",
        json={"language": "hi-IN"},
        headers=_auth_headers(),
    )
    assert edit_lang.status_code == 200
    assert edit_lang.json()["language"] == "hi-IN"
    assert edit_lang.json()["language_detection_source"] == "user"

    # Verify DB rows intact in single conversation.
    with session_factory() as db:
        convs = db.scalars(
            select(ChatConversation).where(ChatConversation.book_id == UUID(book_id))
        ).all()
        assert len(convs) == 1
        msgs = db.scalars(
            select(ChatMessage).where(ChatMessage.conversation_id == convs[0].id)
        ).all()
        assert len(msgs) == 5  # 2 passage Q&A + 1 partial recap + 2 full recaps


def test_language_prompt_directive_explicitly_names_target_language():
    bn_dir = build_response_language_instruction("bn-IN")
    assert "Bengali" in bn_dir
    assert "বাংলা" in bn_dir
    assert "bn-IN" in bn_dir

    en_dir = build_response_language_instruction("en-IN")
    assert "English" in en_dir
