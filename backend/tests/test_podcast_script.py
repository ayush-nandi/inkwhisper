"""Phase 11.2: Multi-act conversational podcast script engine tests.

All external Sarvam LLM requests are mocked — no paid API calls are made.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.languages import (
    PODCAST_HOST_A_ARCHETYPE,
    PODCAST_HOST_A_PERSONALITY,
    PODCAST_HOST_B_ARCHETYPE,
    PODCAST_HOST_B_PERSONALITY,
    SUPPORTED_LANGUAGES,
    get_podcast_host_pair_key,
    resolve_podcast_hosts,
)
from app.db.base import Base
from app.models.book import Book
from app.models.podcast import PodcastEpisode, PodcastSegment
from app.models.reading_progress import ReadingProgress
from app.schemas.podcast import DurationPreset, PodcastScriptSchema
from app.services.epub_text import ExtractedFullBookText
from app.services.podcast_script import (
    DURATION_PRESETS,
    MAX_LENGTH_CORRECTION_ATTEMPTS,
    MAX_SUMMARY_CORRECTION_ATTEMPTS,
    ACT_SUMMARY_SAFE_MAX_CHARS,
    EpisodeOutline,
    EpisodeOutlineAct,
    PodcastEligibilityError,
    PodcastScriptValidationError,
    assemble_and_validate_script,
    assert_podcast_eligible,
    estimate_duration_seconds,
    generate_and_persist_podcast_script,
    generate_book_brief,
    generate_episode_outline,
    get_duration_preset_spec,
    get_target_char_bounds,
    get_target_chars_per_act,
    persist_validated_script,
    _generate_outline_with_repair,
    _generate_act_dialogue_with_repair,
    MAX_DIALOGUE_CORRECTION_ATTEMPTS,
)
from app.services.sarvam import SarvamClient, SarvamServiceError

# Short natural-script sample sentences per supported language (used to build
# deterministic mocked dialogue that matches each language's Unicode block).
LANGUAGE_SAMPLE_SENTENCES: dict[str, str] = {
    "en-IN": "This chapter reveals how deeply the protagonist struggles with memory, loyalty, and the cost of silence across the ending.",
    "hi-IN": "यह अध्याय दिखाता है कि मुख्य पात्र अपनी स्मृति, निष्ठा और अंतिम निर्णयों के बीच कितनी गहराई से संघर्ष करता है।",
    "bn-IN": "এই অধ্যায়টি দেখায় কীভাবে প্রধান চরিত্রটি স্মৃতি, বিশ্বস্ততা এবং শেষ পরিণতির মধ্যে গভীরভাবে দ্বন্দ্বে জড়িয়ে পড়ে।",
    "gu-IN": "આ પ્રકરણ દર્શાવે છે કે મુખ્ય પાત્ર સ્મૃતિ, વફાદારી અને અંતિમ નિર્ણયો વચ્ચે કેટલી ઊંડાઈથી સંઘર્ષ કરે છે.",
    "kn-IN": "ಈ ಅಧ್ಯಾಯವು ಮುಖ್ಯ ಪಾತ್ರವು ನೆನಪು, ನಿಷ್ಠೆ ಮತ್ತು ಅಂತಿಮ ತೀರ್ಮಾನಗಳ ನಡುವೆ ಎಷ್ಟು ಆಳವಾಗಿ ಹೋರಾಡುತ್ತದೆ ಎಂಬುದನ್ನು ತೋರಿಸುತ್ತದೆ.",
    "ml-IN": "ഈ അധ്യായം പ്രധാന കഥാപാത്രം ഓർമ്മ, വിശ്വസ്തത, അവസാന തീരുമാനങ്ങൾ എന്നിവയ്ക്കിടയിൽ എത്രത്തോളം പോരാടുന്നുവെന്ന് കാണിക്കുന്നു.",
    "mr-IN": "हा अध्याय दाखवतो की मुख्य पात्र स्मृती, निष्ठा आणि अंतिम निर्णयांमध्ये किती खोलवर संघर्ष करतो आणि बदलतो.",
    "od-IN": "ଏହି ଅଧ୍ୟାୟ ଦେଖାଏ ଯେ ମୁଖ୍ୟ ଚରିତ୍ର ସ୍ମୃତି, ବିଶ୍ୱସ୍ତତା ଏବଂ ଶେଷ ନିଷ୍ପତ୍ତି ମଧ୍ୟରେ କେତେ ଗଭୀର ଭାବରେ ସଂଘର୍ଷ କରେ।",
    "pa-IN": "ਇਹ ਅਧਿਆਇ ਦਿਖਾਉਂਦਾ ਹੈ ਕਿ ਮੁੱਖ ਪਾਤਰ ਯਾਦਾਂ, ਵਫ਼ਾਦਾਰੀ ਅਤੇ ਆਖ਼ਰੀ ਫ਼ੈਸਲਿਆਂ ਵਿਚਕਾਰ ਕਿੰਨੀ ਡੂੰਘਾਈ ਨਾਲ ਸੰਘਰਸ਼ ਕਰਦਾ ਹੈ।",
    "ta-IN": "இந்த அத்தியாயம் முதன்மைக் கதாபாத்திரம் நினைவு, விசுவாசம் மற்றும் இறுதி முடிவுகளுக்கு இடையே எவ்வளவு ஆழமாகப் போராடுகிறது என்பதைக் காட்டுகிறது.",
    "te-IN": "ఈ అధ్యాయం ప్రధాన పాత్ర జ్ఞాపకాలు, నిబద్ధత మరియు తుది నిర్ణయాల మధ్య ఎంత లోతుగా పోరాడుతుందో స్పష్టంగా చూపిస్తుంది.",
}


@dataclass
class FakeSarvamCall:
    system_prompt: str
    user_content: str
    max_tokens: int | None


class FakeSarvamClient:
    """In-memory mock matching the SarvamClient surface used by podcast_script.py."""

    def __init__(
        self,
        responses: list[str | Exception] | None = None,
        *,
        chunk_char_limit: int = 1200,
        full_book_max_chunks: int = 20,
        llm_max_concurrency: int = 2,
        max_tokens: int = 4096,
        chunk_max_tokens: int = 1024,
    ) -> None:
        self._responses = list(responses or [])
        self.calls: list[FakeSarvamCall] = []
        self.chunk_char_limit = chunk_char_limit
        self.full_book_max_chunks = full_book_max_chunks
        self.llm_max_concurrency = llm_max_concurrency
        self.max_tokens = max_tokens
        self.chunk_max_tokens = chunk_max_tokens

    def run_text_completion(
        self,
        *,
        system_prompt: str,
        user_content: str,
        max_tokens: int | None = None,
    ) -> str:
        self.calls.append(
            FakeSarvamCall(
                system_prompt=system_prompt,
                user_content=user_content,
                max_tokens=max_tokens,
            )
        )
        if not self._responses:
            raise AssertionError("FakeSarvamClient ran out of scripted responses.")
        next_item = self._responses.pop(0)
        if isinstance(next_item, Exception):
            raise next_item
        return next_item


def _repeat_to_length(sentence: str, target_len: int) -> str:
    parts: list[str] = []
    cur = 0
    while cur < target_len:
        parts.append(sentence)
        cur += len(sentence) + 1
    return " ".join(parts)


def _build_mock_llm_responses(
    preset: DurationPreset,
    language_code: str,
    *,
    fence_json: bool = False,
) -> list[str]:
    """Build valid outline + per-act dialogue JSON payloads inside length/turn bounds."""
    spec = DURATION_PRESETS[preset]
    sample = LANGUAGE_SAMPLE_SENTENCES[language_code]
    min_chars, max_chars = get_target_char_bounds(spec, language_code)
    target_total = (min_chars + max_chars) // 2
    turns_per_act = spec.turns_per_act_min
    total_turns = spec.act_count * turns_per_act
    chars_per_turn = max(len(sample), target_total // total_turns)

    outline_payload = {
        "title": f"Episode ({preset}) - {language_code}",
        "description": "A grounded two-host conversation unpacking the full novel.",
        "acts": [
            {
                "title": f"Act {idx + 1} Title",
                "summary": f"Focused exploration of act {idx + 1} themes and choices.",
            }
            for idx in range(spec.act_count)
        ],
    }

    def format_payload(obj: dict[str, Any]) -> str:
        dumped = json.dumps(obj, ensure_ascii=False)
        if fence_json:
            return f"```json\n{dumped}\n```"
        return dumped

    responses = [format_payload(outline_payload)]
    for act_idx in range(spec.act_count):
        turns = []
        for t_idx in range(turns_per_act):
            role = "host_a" if (t_idx % 2 == 0) else "host_b"
            turns.append(
                {
                    "host": role,
                    "text": _repeat_to_length(sample, chars_per_turn),
                    "delivery": "warm, reflective" if role == "host_a" else "curious",
                }
            )
        responses.append(format_payload({"turns": turns}))
    return responses


@pytest.fixture()
def db_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(engine)


def _seed_book_with_progress(
    db,
    *,
    progress_percent: float | None = 100.0,
    cfi: str = "epubcfi(/6/14!/4/2/1:0)",
    language: str = "en-IN",
    owner_id: uuid.UUID | None = None,
) -> Book:
    book = Book(
        id=uuid.uuid4(),
        owner_id=owner_id or uuid.uuid4(),
        title="The Archivist's Shadow",
        author="A. Writer",
        original_filename="archivist.epub",
        stored_file_path="books/archivist/book.epub",
        cover_path=None,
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
                chapter_href="ch10.xhtml",
                progress_percent=progress_percent,
            )
        )
    db.commit()
    db.refresh(book)
    return book


# ---------------------------------------------------------------------------
# 1. Duration presets & targets
# ---------------------------------------------------------------------------


def test_all_11_languages_host_personalities_match_canonical_archetypes():
    assert "themes" in PODCAST_HOST_A_PERSONALITY.lower()
    assert "symbolism" in PODCAST_HOST_A_PERSONALITY.lower()
    assert "character development" in PODCAST_HOST_A_PERSONALITY.lower()
    assert "motivations" in PODCAST_HOST_A_PERSONALITY.lower()
    assert "conversational" in PODCAST_HOST_B_PERSONALITY.lower()
    assert "curious" in PODCAST_HOST_B_PERSONALITY.lower()
    assert "follow-up" in PODCAST_HOST_B_PERSONALITY.lower()
    assert "challenges" in PODCAST_HOST_B_PERSONALITY.lower()
    assert "alternative perspectives" in PODCAST_HOST_B_PERSONALITY.lower()
    assert "analytical" not in PODCAST_HOST_B_PERSONALITY.lower()

    for spec in SUPPORTED_LANGUAGES:
        host_a, host_b = resolve_podcast_hosts(spec.code)
        assert host_a.personality == PODCAST_HOST_A_PERSONALITY
        assert host_b.personality == PODCAST_HOST_B_PERSONALITY

    # Confirm BOTH outline and act dialogue prompts inject the exact registered
    # archetype labels and personality strings (no prompt drift).
    hosts = resolve_podcast_hosts("en-IN")
    client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
    from app.services.podcast_script import generate_act_dialogue

    outline = generate_episode_outline(
        client,  # type: ignore[arg-type]
        book_brief="Notes",
        book_title="Title",
        book_author="Author",
        duration_preset="short",
        language_code="en-IN",
        hosts=hosts,
    )
    outline_prompt = client.calls[0].system_prompt
    assert f"({hosts[0].name}, {PODCAST_HOST_A_ARCHETYPE}): {hosts[0].personality}" in outline_prompt
    assert f"({hosts[1].name}, {PODCAST_HOST_B_ARCHETYPE}): {hosts[1].personality}" in outline_prompt

    generate_act_dialogue(
        client,  # type: ignore[arg-type]
        book_brief="Notes",
        book_title="Title",
        outline=outline,
        act=outline.acts[0],
        duration_preset="short",
        language_code="en-IN",
        hosts=hosts,
    )
    dialogue_prompt = client.calls[1].system_prompt
    assert f"({hosts[0].name}, {PODCAST_HOST_A_ARCHETYPE}): {hosts[0].personality}" in dialogue_prompt
    assert f"({hosts[1].name}, {PODCAST_HOST_B_ARCHETYPE}): {hosts[1].personality}" in dialogue_prompt


def test_long_preset_rejects_short_episode_length_and_no_short_long_overlap():
    short = DURATION_PRESETS["short"]
    medium = DURATION_PRESETS["medium"]
    long_ = DURATION_PRESETS["long"]

    for spec in SUPPORTED_LANGUAGES:
        _, s_max = get_target_char_bounds(short, spec.code)
        l_min, _ = get_target_char_bounds(long_, spec.code)
        assert s_max < l_min, f"short max must stay strictly below long min for {spec.code}"

    # ~2 minutes in English (~1640 chars) must be rejected for 'short' (5-8 min target).
    sample = LANGUAGE_SAMPLE_SENTENCES["en-IN"]
    short_outline = _make_short_outline()
    two_min_turns = [
        [{"host": "host_a" if i % 2 == 0 else "host_b", "text": _repeat_to_length(sample, 300)[:205], "delivery": None} for i in range(4)]
        for _ in range(2)
    ]
    with pytest.raises(PodcastScriptValidationError, match="Script length"):
        assemble_and_validate_script(
            outline=short_outline,
            raw_acts_turns=two_min_turns,
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )

    # ~5 minutes in English (~4100 chars) must be rejected for 'medium' (10-15 min target).
    medium_outline = EpisodeOutline(
        title="Medium Show",
        description="Desc",
        acts=[EpisodeOutlineAct(act_index=i, title=f"Act {i + 1}", summary="S") for i in range(medium.act_count)],
    )
    five_min_turns = [
        [{"host": "host_a" if i % 2 == 0 else "host_b", "text": _repeat_to_length(sample, 300)[:228], "delivery": None} for i in range(6)]
        for _ in range(medium.act_count)
    ]
    with pytest.raises(PodcastScriptValidationError, match="Script length"):
        assemble_and_validate_script(
            outline=medium_outline,
            raw_acts_turns=five_min_turns,
            duration_preset="medium",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )

    # ~11 minutes in English (~9020 chars) must be rejected for 'long' (20-30 min target).
    long_outline = EpisodeOutline(
        title="Long Show",
        description="Desc",
        acts=[EpisodeOutlineAct(act_index=i, title=f"Act {i + 1}", summary="S") for i in range(long_.act_count)],
    )
    eleven_min_turns = [
        [{"host": "host_a" if i % 2 == 0 else "host_b", "text": _repeat_to_length(sample, 300)[:257], "delivery": None} for i in range(7)]
        for _ in range(long_.act_count)
    ]
    with pytest.raises(PodcastScriptValidationError, match="Script length"):
        assemble_and_validate_script(
            outline=long_outline,
            raw_acts_turns=eleven_min_turns,
            duration_preset="long",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )


def test_sarvam_run_text_completion_delegates_to_chat_completion():
    client = SarvamClient(Settings(sarvam_max_tokens=3072))
    captured: list[dict[str, Any]] = []

    def fake_call(*, system_prompt: str, user_content: str, max_tokens: int) -> str:
        captured.append(
            {
                "system_prompt": system_prompt,
                "user_content": user_content,
                "max_tokens": max_tokens,
            }
        )
        return "ok"

    client._call_chat_completion = fake_call  # type: ignore[method-assign]
    assert client.run_text_completion(system_prompt="sys", user_content="usr") == "ok"
    assert client.run_text_completion(system_prompt="sys2", user_content="usr2", max_tokens=512) == "ok"
    assert captured == [
        {"system_prompt": "sys", "user_content": "usr", "max_tokens": 3072},
        {"system_prompt": "sys2", "user_content": "usr2", "max_tokens": 512},
    ]


def test_duration_presets_have_genuinely_different_targets():
    short = DURATION_PRESETS["short"]
    medium = DURATION_PRESETS["medium"]
    long_ = DURATION_PRESETS["long"]

    assert short.act_count < medium.act_count < long_.act_count
    assert (short.act_count, medium.act_count, long_.act_count) == (2, 3, 5)
    assert short.min_total_turns < medium.min_total_turns < long_.min_total_turns
    assert short.max_total_turns < medium.max_total_turns < long_.max_total_turns
    assert short.target_minutes_max < medium.target_minutes_min
    assert medium.target_minutes_max < long_.target_minutes_min

    for lang in ("en-IN", "bn-IN", "hi-IN", "ta-IN"):
        s_min, s_max = get_target_char_bounds(short, lang)
        m_min, m_max = get_target_char_bounds(medium, lang)
        l_min, l_max = get_target_char_bounds(long_, lang)
        assert s_min < m_min < l_min
        assert s_max < m_max < l_max
        low_act, high_act = get_target_chars_per_act(medium, lang)
        assert 0 < low_act < high_act

    # Indic languages use lower chars/minute than English to avoid naive English word rules.
    en_min, _ = get_target_char_bounds(medium, "en-IN")
    bn_min, _ = get_target_char_bounds(medium, "bn-IN")
    ta_min, _ = get_target_char_bounds(medium, "ta-IN")
    assert bn_min < en_min
    assert ta_min < en_min

    assert estimate_duration_seconds(0, "en-IN") == 0.0
    assert estimate_duration_seconds(820, "en-IN") == pytest.approx(60.0)


@pytest.mark.parametrize("preset", ["short", "medium", "long"])
def test_all_three_duration_presets_generate_and_persist(db_session_factory, preset: DurationPreset):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        client = FakeSarvamClient(_build_mock_llm_responses(preset, "en-IN"))

        episode, script, segments = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset=preset,
            language_code="en-IN",
            full_book_text="Full book content about memory and redemption.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )

        spec = DURATION_PRESETS[preset]
        assert episode.status == "synthesizing"
        assert episode.duration_preset == preset
        assert episode.script_json is not None
        assert len(script.acts) == spec.act_count
        assert script.total_turns == len(segments)
        assert script.estimated_duration_seconds > 0
        assert episode.duration_seconds is None  # actual audio runtime not populated yet
        assert episode.progress_total == len(segments)

        # Verify persisted JSON round-trips through PodcastScriptSchema.
        reloaded = PodcastScriptSchema.model_validate_json(episode.script_json)
        assert reloaded.title == script.title
        assert reloaded.duration_preset == preset
        assert reloaded.schema_version == "podcast-script-v1"

        # 1 outline call + 1 dialogue call per act (single chunk skipped LLM brief call).
        assert len(client.calls) == 1 + spec.act_count


# ---------------------------------------------------------------------------
# 2. All 11 supported languages & dual-host resolution
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lang_code", [spec.code for spec in SUPPORTED_LANGUAGES])
def test_all_11_languages_resolve_hosts_and_validate_scripts(db_session_factory, lang_code: str):
    settings = Settings()
    hosts = resolve_podcast_hosts(lang_code, model=settings.sarvam_tts_model)
    host_a, host_b = hosts
    expected_pair_key = get_podcast_host_pair_key(hosts)

    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0, language=lang_code)
        client = FakeSarvamClient(
            _build_mock_llm_responses("short", lang_code, fence_json=(lang_code == "bn-IN"))
        )

        episode, script, segments = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code=lang_code,
            full_book_text=LANGUAGE_SAMPLE_SENTENCES[lang_code] * 5,
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )

        assert episode.language_code == lang_code
        assert episode.host_pair_key == expected_pair_key
        assert script.language_code == lang_code
        assert script.hosts["host_a"].name == host_a.name
        assert script.hosts["host_a"].speaker == host_a.speaker
        assert script.hosts["host_b"].name == host_b.name
        assert script.hosts["host_b"].speaker == host_b.speaker

        roles_seen = {seg.host_role for seg in segments}
        assert roles_seen == {"host_a", "host_b"}
        for seg in segments:
            expected_host = host_a if seg.host_role == "host_a" else host_b
            assert seg.host_name == expected_host.name
            assert seg.speaker_id == expected_host.speaker
            assert seg.status == "pending"

        # Every LLM call must include explicit response-language instructions.
        assert all(lang_code in call.system_prompt or spec_name_present(lang_code, call.system_prompt) for call in client.calls)


def spec_name_present(lang_code: str, prompt: str) -> bool:
    for spec in SUPPORTED_LANGUAGES:
        if spec.code == lang_code:
            return spec.english_name in prompt
    return False


# ---------------------------------------------------------------------------
# 3. JSON parsing & structural validation errors
# ---------------------------------------------------------------------------


def test_invalid_duration_preset_rejected():
    with pytest.raises(PodcastScriptValidationError, match="Invalid duration preset"):
        get_duration_preset_spec("epic")


@pytest.mark.parametrize(
    "bad_raw,match",
    [
        ("", "Empty LLM response"),
        ("   ", "Empty LLM response"),
        ("not json at all", "Malformed JSON"),
        ('["a", "list"]', "Malformed JSON"),
        ('{"title": "Only Title"}', "missing title or description"),
        ('{"title": "T", "description": "D", "acts": [{"title": "Only 1", "summary": "S"}]}', "Expected exactly 2 acts"),
    ],
)
def test_outline_malformed_or_incomplete_json_rejected(bad_raw: str, match: str):
    client = FakeSarvamClient([bad_raw])
    hosts = resolve_podcast_hosts("en-IN")
    with pytest.raises(PodcastScriptValidationError, match=match):
        generate_episode_outline(
            client,  # type: ignore[arg-type]
            book_brief="Notes",
            book_title="Title",
            book_author="Author",
            duration_preset="short",
            language_code="en-IN",
            hosts=hosts,
        )


def _outline_payload(title: str = "Repair Episode") -> dict[str, Any]:
    return {
        "title": title,
        "description": "Valid JSON used for outline parsing and repair regressions.",
        "acts": [
            {"title": "Act One", "summary": "Opening beat."},
            {"title": "Act Two", "summary": "Closing beat."},
        ],
    }


def _outline_kwargs() -> dict[str, Any]:
    return {
        "book_brief": "Notes about memory, loyalty, and silence.",
        "book_title": "The Archivist's Shadow",
        "book_author": "A. Writer",
        "duration_preset": "short",
        "language_code": "en-IN",
        "hosts": resolve_podcast_hosts("en-IN"),
    }


def test_outline_truncated_json_reports_truncation_hint():
    valid = json.dumps(_outline_payload())
    client = FakeSarvamClient([valid[:-1]])
    with pytest.raises(PodcastScriptValidationError, match="truncated"):
        generate_episode_outline(client, **_outline_kwargs())  # type: ignore[arg-type]


def test_outline_accepts_fenced_json_with_prose():
    payload = _outline_payload("Fenced Episode")
    raw = f"Here is the plan:\n```json\n{json.dumps(payload, ensure_ascii=False)}\n```\nDone!"
    client = FakeSarvamClient([raw])
    outline = generate_episode_outline(client, **_outline_kwargs())  # type: ignore[arg-type]
    assert outline.title == "Fenced Episode"
    assert len(outline.acts) == 2


def test_outline_repair_recovers_from_truncated_json():
    valid = json.dumps(_outline_payload("Recovered Episode"))
    truncated = valid[:-1]  # drop the closing brace, mimicking a length-limited response
    client = FakeSarvamClient([truncated, valid], max_tokens=16384)
    outline = _generate_outline_with_repair(  # type: ignore[arg-type]
        client,
        book_brief="Notes",
        book_title="Title",
        book_author=None,
        duration_preset="short",
        language_code="en-IN",
        hosts=resolve_podcast_hosts("en-IN"),
    )
    assert outline.title == "Recovered Episode"
    assert len(client.calls) == 2
    assert client.calls[0].max_tokens == 4096
    assert client.calls[1].max_tokens == 8192
    assert "CORRECTION ATTEMPT" in client.calls[1].system_prompt
    assert "complete JSON object" in client.calls[1].system_prompt


def test_outline_repair_exhaustion_preserves_specific_schema_error():
    bad = {
        "title": "Bad Episode",
        "description": "Only one act.",
        "acts": [{"title": "Only Act", "summary": "Incomplete."}],
    }
    client = FakeSarvamClient([json.dumps(bad)] * 3, max_tokens=16384)
    with pytest.raises(PodcastScriptValidationError, match="Expected exactly 2 acts"):
        _generate_outline_with_repair(  # type: ignore[arg-type]
            client,
            book_brief="Notes",
            book_title="Title",
            book_author=None,
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )
    assert len(client.calls) == 3
    assert "CORRECTION ATTEMPT" in client.calls[1].system_prompt
    assert "CORRECTION ATTEMPT" in client.calls[2].system_prompt
    assert client.calls[1].max_tokens > client.calls[0].max_tokens
    assert client.calls[2].max_tokens == 16384  # bounded by client ceiling


def _act_dialogue_payload(*texts: str) -> str:
    turns = [
        {"host": "host_a" if idx % 2 == 0 else "host_b", "text": text, "delivery": "warm"}
        for idx, text in enumerate(texts)
    ]
    return json.dumps({"turns": turns})


def _dialogue_repair_kwargs(
    outline: EpisodeOutline, act: EpisodeOutlineAct
) -> dict[str, Any]:
    return {
        "book_brief": "Notes about memory, loyalty, and silence.",
        "book_title": "The Archivist's Shadow",
        "outline": outline,
        "act": act,
        "duration_preset": "short",
        "language_code": "en-IN",
        "hosts": resolve_podcast_hosts("en-IN"),
    }


@pytest.mark.parametrize("fence", [False, True])
def test_generate_act_dialogue_accepts_raw_and_fenced_json(fence: bool):
    outline = _make_short_outline()
    act = outline.acts[0]
    payload = _act_dialogue_payload("Welcome to the archive.", "The archive remembers everything.")
    raw = f"```json\n{payload}\n```" if fence else payload
    client = FakeSarvamClient([raw])
    turns = _generate_act_dialogue_with_repair(  # type: ignore[arg-type]
        client, **_dialogue_repair_kwargs(outline, act)
    )
    assert [turn["text"] for turn in turns] == [
        "Welcome to the archive.",
        "The archive remembers everything.",
    ]
    assert len(client.calls) == 1


def test_generate_act_dialogue_recovers_from_leading_prose_brace_in_single_call():
    outline = _make_short_outline()
    act = outline.acts[0]
    valid = _act_dialogue_payload("One.", "Two.")
    # Unmatched prose brace makes the single top-level span invalid; the nested
    # complete object is still recoverable without an extra model call.
    raw = "Here is the {plan: " + valid
    client = FakeSarvamClient([raw])
    turns = _generate_act_dialogue_with_repair(  # type: ignore[arg-type]
        client, **_dialogue_repair_kwargs(outline, act)
    )
    assert [turn["text"] for turn in turns] == ["One.", "Two."]
    assert len(client.calls) == 1


def test_generate_act_dialogue_repairs_truncated_response_and_raises_tokens():
    outline = _make_short_outline()
    act = outline.acts[0]
    valid = _act_dialogue_payload("One.", "Two.")
    client = FakeSarvamClient([valid[:-1], valid], max_tokens=16384)
    turns = _generate_act_dialogue_with_repair(  # type: ignore[arg-type]
        client, **_dialogue_repair_kwargs(outline, act)
    )
    assert [turn["text"] for turn in turns] == ["One.", "Two."]
    assert len(client.calls) == 2
    assert client.calls[0].max_tokens == 4096
    assert client.calls[1].max_tokens == 8192
    assert "CORRECTION ATTEMPT" in client.calls[1].system_prompt
    assert "Act 1 of 2" in client.calls[1].system_prompt
    assert "both hosts" in client.calls[1].system_prompt.lower()


def test_generate_act_dialogue_schema_error_does_not_increase_tokens():
    outline = _make_short_outline()
    act = outline.acts[0]
    invalid_schema = json.dumps({"turns": [{"host": "host_c", "text": "Wrong host."}]})
    valid = _act_dialogue_payload("One.", "Two.")
    client = FakeSarvamClient([invalid_schema, valid], max_tokens=16384)
    turns = _generate_act_dialogue_with_repair(  # type: ignore[arg-type]
        client, **_dialogue_repair_kwargs(outline, act)
    )
    assert [turn["text"] for turn in turns] == ["One.", "Two."]
    assert len(client.calls) == 2
    assert client.calls[0].max_tokens == client.calls[1].max_tokens == 4096
    assert "Invalid host role" in client.calls[1].system_prompt


def test_generate_act_dialogue_repair_exhaustion_is_bounded_and_capped():
    outline = _make_short_outline()
    act = outline.acts[0]
    truncated = _act_dialogue_payload("One.", "Two.")[:-1]
    client = FakeSarvamClient([truncated, truncated, truncated], max_tokens=8192)
    with pytest.raises(PodcastScriptValidationError, match="no complete JSON object"):
        _generate_act_dialogue_with_repair(  # type: ignore[arg-type]
            client, **_dialogue_repair_kwargs(outline, act)
        )
    assert len(client.calls) == MAX_DIALOGUE_CORRECTION_ATTEMPTS + 1
    assert [call.max_tokens for call in client.calls] == [4096, 8192, 8192]
    assert "CORRECTION ATTEMPT" in client.calls[1].system_prompt
    assert "CORRECTION ATTEMPT" in client.calls[2].system_prompt


def test_generate_act_dialogue_invalid_json_syntax_recovers_without_extra_tokens():
    outline = _make_short_outline()
    act = outline.acts[0]
    invalid_syntax = (
        '{"turns": [{"host": "host_a", "text": "One."}, '
        '{"host": "host_b", "text": "Two."},],}'
    )
    valid = _act_dialogue_payload("One.", "Two.")
    client = FakeSarvamClient([invalid_syntax, valid], max_tokens=16384)
    turns = _generate_act_dialogue_with_repair(  # type: ignore[arg-type]
        client, **_dialogue_repair_kwargs(outline, act)
    )
    assert [turn["text"] for turn in turns] == ["One.", "Two."]
    assert len(client.calls) == 2
    assert client.calls[0].max_tokens == client.calls[1].max_tokens == 4096


def test_pipeline_act2_truncated_dialogue_recovers_and_persists(db_session_factory):
    settings = Settings()
    base = _build_mock_llm_responses("short", "en-IN")
    act2_valid = base[2]
    client = FakeSarvamClient([base[0], base[1], act2_valid[:-1], act2_valid])

    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        episode, script, segments = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Full novel text about memory and loyalty.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        assert episode.status == "synthesizing"
        assert len(script.acts) == 2
        assert len(segments) == script.total_turns

    # outline + act 1 + act 2 truncated + act 2 corrected; act 1 is not regenerated.
    assert len(client.calls) == 4
    act1_calls = [
        call
        for call in client.calls
        if "Act 1 of 2" in call.system_prompt or "Act 1 of 2" in call.user_content
    ]
    assert len(act1_calls) == 1
    correction = client.calls[3]
    assert "CORRECTION ATTEMPT" in correction.system_prompt
    assert "Act 2 of 2" in correction.system_prompt
    assert "both hosts" in correction.system_prompt.lower()


def test_pipeline_act2_invalid_schema_recovers(db_session_factory):
    settings = Settings()
    base = _build_mock_llm_responses("short", "en-IN")
    invalid_schema = json.dumps({"turns": [{"host": "host_c", "text": "Bad role."}]})
    client = FakeSarvamClient([base[0], base[1], invalid_schema, base[2]])

    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        episode, script, _ = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Full novel text about memory and loyalty.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        assert episode.status == "synthesizing"
        assert len(script.acts) == 2

    assert len(client.calls) == 4
    assert "Invalid host role" in client.calls[3].system_prompt


def test_pipeline_act2_exhaustion_preserves_data_and_retry_recovers(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        book_id = book.id
        owner_id = book.owner_id
        ok_client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
        episode, script, segments = generate_and_persist_podcast_script(
            db,
            book_id=book_id,
            owner_id=owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Full novel text about memory and loyalty.",
            settings=settings,
            sarvam_client=ok_client,  # type: ignore[arg-type]
        )
        saved_script_json = episode.script_json
        segments[0].status = "ready"
        segments[0].audio_storage_key = "podcasts/ready/seg_0.mp3"
        db.commit()
        ep_id = episode.id

    base = _build_mock_llm_responses("short", "en-IN")
    truncated = base[2][:-1]
    failing = FakeSarvamClient([base[0], base[1], truncated, truncated, truncated])
    with db_session_factory() as db:
        with pytest.raises(PodcastScriptValidationError, match="no complete JSON object"):
            generate_and_persist_podcast_script(
                db,
                book_id=book_id,
                owner_id=owner_id,
                duration_preset="short",
                language_code="en-IN",
                full_book_text="Full novel text about memory and loyalty.",
                settings=settings,
                sarvam_client=failing,  # type: ignore[arg-type]
            )
        episode_after = db.get(PodcastEpisode, ep_id)
        assert episode_after is not None
        assert episode_after.script_json == saved_script_json
        assert episode_after.status == "failed"
        assert episode_after.failed_stage == "scripting"
        seg0 = db.scalars(
            select(PodcastSegment).where(PodcastSegment.episode_id == ep_id)
        ).first()
        assert seg0 is not None
        assert seg0.status == "ready"
        assert seg0.audio_storage_key == "podcasts/ready/seg_0.mp3"

    retry = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
    with db_session_factory() as db:
        retried_episode, retried_script, retried_segments = generate_and_persist_podcast_script(
            db,
            book_id=book_id,
            owner_id=owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Full novel text about memory and loyalty.",
            settings=settings,
            sarvam_client=retry,  # type: ignore[arg-type]
        )
        assert retried_episode.id == ep_id
        assert retried_episode.status == "synthesizing"
        assert len(retried_segments) == retried_script.total_turns
        rows = db.scalars(
            select(PodcastSegment).where(PodcastSegment.episode_id == ep_id)
        ).all()
        assert len(rows) == retried_script.total_turns


def test_pipeline_act2_exhaustion_retry_resumes_from_completed_act(db_session_factory):
    settings = Settings()
    base = _build_mock_llm_responses("short", "en-IN")
    truncated = base[2][:-1]

    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        book_id = book.id
        owner_id = book.owner_id
        failing = FakeSarvamClient([base[0], base[1], truncated, truncated, truncated])
        with pytest.raises(PodcastScriptValidationError, match="no complete JSON object"):
            generate_and_persist_podcast_script(
                db,
                book_id=book_id,
                owner_id=owner_id,
                duration_preset="short",
                language_code="en-IN",
                full_book_text="Full novel text about memory and loyalty.",
                settings=settings,
                sarvam_client=failing,  # type: ignore[arg-type]
            )
        episode = db.scalar(select(PodcastEpisode).where(PodcastEpisode.book_id == book_id))
        assert episode is not None
        assert episode.script_json is None
        assert (
            db.scalars(
                select(PodcastSegment).where(PodcastSegment.episode_id == episode.id)
            ).all()
            == []
        )
        ep_id = episode.id

    # Retry supplies only the missing act 2; outline and act 1 come from the draft.
    retry = FakeSarvamClient([base[2]])
    with db_session_factory() as db:
        retried_episode, retried_script, retried_segments = generate_and_persist_podcast_script(
            db,
            book_id=book_id,
            owner_id=owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Full novel text about memory and loyalty.",
            settings=settings,
            sarvam_client=retry,  # type: ignore[arg-type]
        )
        assert retried_episode.id == ep_id
        assert retried_episode.status == "synthesizing"
        assert len(retried_script.acts) == 2
        assert len(retried_segments) == retried_script.total_turns

    assert len(retry.calls) == 1
    retry_prompt = retry.calls[0].system_prompt + retry.calls[0].user_content
    assert "Act 2 of 2" in retry_prompt
    assert "Act 1 of 2" not in retry_prompt


def test_outline_skips_example_object_and_returns_real_outline():
    example = {"title": "Example Only", "description": "Not the real outline.", "acts": []}
    real = _outline_payload("Real Outline After Example")
    raw = (
        "Here is an example shape:\n"
        f"{json.dumps(example)}\n"
        "And here is the actual outline:\n"
        f"{json.dumps(real)}"
    )
    client = FakeSarvamClient([raw])
    outline = generate_episode_outline(client, **_outline_kwargs())  # type: ignore[arg-type]
    assert outline.title == "Real Outline After Example"


def test_outline_repair_recovers_from_fenced_truncated_json():
    valid = json.dumps(_outline_payload("Fenced Recovery"))
    truncated = "```json\n" + valid[:-1] + "\n```"
    client = FakeSarvamClient([truncated, valid], max_tokens=16384)
    outline = _generate_outline_with_repair(  # type: ignore[arg-type]
        client,
        book_brief="Notes",
        book_title="Title",
        book_author=None,
        duration_preset="short",
        language_code="en-IN",
        hosts=resolve_podcast_hosts("en-IN"),
    )
    assert outline.title == "Fenced Recovery"
    assert len(client.calls) == 2
    assert "CORRECTION ATTEMPT" in client.calls[1].system_prompt


def test_outline_accepts_prose_wrapped_json():
    payload = {
        "title": "Wrapped Episode",
        "description": "Valid JSON surrounded by prose.",
        "acts": [
            {"title": "Act One", "summary": "Opening"},
            {"title": "Act Two", "summary": "Ending"},
        ],
    }
    client = FakeSarvamClient([f"Here is the outline:\n{json.dumps(payload)}\nHope this helps!"])
    outline = generate_episode_outline(
        client,  # type: ignore[arg-type]
        book_brief="Notes",
        book_title="Title",
        book_author=None,
        duration_preset="short",
        language_code="en-IN",
        hosts=resolve_podcast_hosts("en-IN"),
    )
    assert outline.title == "Wrapped Episode"
    assert len(outline.acts) == 2


def _make_short_outline() -> EpisodeOutline:
    return EpisodeOutline(
        title="Test Show",
        description="Test description.",
        acts=[
            EpisodeOutlineAct(act_index=0, title="Act 1", summary="Start"),
            EpisodeOutlineAct(act_index=1, title="Act 2", summary="End"),
        ],
    )


def _valid_short_turns(lang_code: str = "en-IN") -> list[list[dict[str, str | None]]]:
    spec = DURATION_PRESETS["short"]
    sample = LANGUAGE_SAMPLE_SENTENCES[lang_code]
    min_chars, _ = get_target_char_bounds(spec, lang_code)
    per_turn = max(len(sample), (min_chars + 400) // 8)
    return [
        [
            {"host": "host_a" if i % 2 == 0 else "host_b", "text": _repeat_to_length(sample, per_turn), "delivery": None}
            for i in range(4)
        ]
        for _ in range(2)
    ]


def test_assemble_rejects_empty_act():
    outline = _make_short_outline()
    turns = _valid_short_turns()
    turns[1] = []
    with pytest.raises(PodcastScriptValidationError, match="has no dialogue"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=turns,
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )


def test_assemble_rejects_empty_dialogue_text():
    outline = _make_short_outline()
    turns = _valid_short_turns()
    turns[0][1]["text"] = "   "
    with pytest.raises(PodcastScriptValidationError, match="Empty dialogue turn"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=turns,
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )


def test_assemble_rejects_invalid_host_role():
    outline = _make_short_outline()
    turns = _valid_short_turns()
    turns[0][0]["host"] = "narrator"
    with pytest.raises(PodcastScriptValidationError, match="Invalid host role"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=turns,
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )


@pytest.mark.parametrize("only_role", ["host_a", "host_b"])
def test_assemble_rejects_single_host_script(only_role: str):
    outline = _make_short_outline()
    turns = _valid_short_turns()
    for act_turns in turns:
        for t in act_turns:
            t["host"] = only_role
    with pytest.raises(PodcastScriptValidationError, match="Both hosts"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=turns,
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )


def test_assemble_rejects_wrong_act_count():
    outline = _make_short_outline()
    turns = _valid_short_turns()[:1]
    with pytest.raises(PodcastScriptValidationError, match="requires exactly 2 acts"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=turns,
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )


def test_assemble_rejects_turn_count_out_of_bounds():
    outline = _make_short_outline()
    sample = LANGUAGE_SAMPLE_SENTENCES["en-IN"]
    too_few = [
        [{"host": "host_a", "text": sample * 6, "delivery": None}],
        [{"host": "host_b", "text": sample * 6, "delivery": None}],
    ]
    with pytest.raises(PodcastScriptValidationError, match="Turn count"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=too_few,
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )


def test_assemble_rejects_length_out_of_bounds():
    outline = _make_short_outline()
    too_short = [
        [{"host": "host_a" if i % 2 == 0 else "host_b", "text": "Hi there.", "delivery": None} for i in range(4)]
        for _ in range(2)
    ]
    with pytest.raises(PodcastScriptValidationError, match="Script length"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=too_short,
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )

    huge_turns = [
        [
            {"host": "host_a" if i % 2 == 0 else "host_b", "text": "Word " * 500, "delivery": None}
            for i in range(4)
        ]
        for _ in range(2)
    ]
    with pytest.raises(PodcastScriptValidationError, match="Script length"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=huge_turns,
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )


def test_assemble_rejects_wrong_output_language_script():
    outline = _make_short_outline()
    english_turns = _valid_short_turns("en-IN")
    with pytest.raises(PodcastScriptValidationError, match="does not appear to be written in Bengali"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=english_turns,
            duration_preset="short",
            language_code="bn-IN",
            hosts=resolve_podcast_hosts("bn-IN"),
        )


# ---------------------------------------------------------------------------
# 4. Eligibility (100% threshold) & ownership enforcement
# ---------------------------------------------------------------------------


def test_eligibility_enforces_exact_100_percent_and_ownership(db_session_factory):
    settings = Settings()
    assert settings.book_completion_threshold_percent == 98.0
    assert settings.podcast_completion_threshold_percent == 100.0

    with db_session_factory() as db:
        owner = uuid.uuid4()
        other_user = uuid.uuid4()

        book_99 = _seed_book_with_progress(db, progress_percent=99.9, owner_id=owner)
        with pytest.raises(PodcastEligibilityError) as exc_99:
            assert_podcast_eligible(db, book_id=book_99.id, owner_id=owner, settings=settings)
        assert exc_99.value.status_code == 409

        book_none = _seed_book_with_progress(db, progress_percent=None, owner_id=owner)
        with pytest.raises(PodcastEligibilityError) as exc_none:
            assert_podcast_eligible(db, book_id=book_none.id, owner_id=owner, settings=settings)
        assert exc_none.value.status_code == 409

        book_blank_cfi = _seed_book_with_progress(db, progress_percent=100.0, cfi="   ", owner_id=owner)
        with pytest.raises(PodcastEligibilityError) as exc_blank:
            assert_podcast_eligible(db, book_id=book_blank_cfi.id, owner_id=owner, settings=settings)
        assert exc_blank.value.status_code == 409

        book_100 = _seed_book_with_progress(db, progress_percent=100.0, owner_id=owner)
        found_book, found_progress = assert_podcast_eligible(
            db, book_id=book_100.id, owner_id=owner, settings=settings
        )
        assert found_book.id == book_100.id
        assert found_progress.progress_percent == 100.0

        # Ownership check returns 404 for another user.
        with pytest.raises(PodcastEligibilityError) as exc_other:
            assert_podcast_eligible(db, book_id=book_100.id, owner_id=other_user, settings=settings)
        assert exc_other.value.status_code == 404


# ---------------------------------------------------------------------------
# 5. Full-book grounding & precomputed brief
# ---------------------------------------------------------------------------


def test_generate_book_brief_handles_extracted_full_book_text_and_passes_str(monkeypatch):
    import app.services.podcast_script as ps

    received_args: list[tuple[Any, int]] = []
    real_split = ps.split_text_into_chunks

    def spy_split(value: Any, max_chars: int) -> list[str]:
        received_args.append((value, max_chars))
        return real_split(value, max_chars)

    monkeypatch.setattr(ps, "split_text_into_chunks", spy_split)

    client = FakeSarvamClient([], chunk_char_limit=500, full_book_max_chunks=10)
    extracted = ExtractedFullBookText(
        text="A grounded chapter about memory and redemption.",
        chapters_included=4,
        characters_extracted=47,
    )
    brief = generate_book_brief(
        client,  # type: ignore[arg-type]
        text=extracted,
        title="Grounded Novel",
        author="Author",
        response_language="en-IN",
    )
    assert brief == extracted.text
    assert len(received_args) == 1
    assert type(received_args[0][0]) is str
    assert received_args[0][0] == extracted.text


def test_generate_book_brief_plain_string_behavior_unchanged():
    client = FakeSarvamClient([], chunk_char_limit=500, full_book_max_chunks=10)
    brief = generate_book_brief(
        client,  # type: ignore[arg-type]
        text="  Plain text story.  ",
        title="Plain Novel",
        response_language="en-IN",
    )
    assert brief == "Plain text story."


@pytest.mark.parametrize(
    "bad_input,match",
    [
        ("", "No readable text found"),
        ("   \n\t  ", "No readable text found"),
        (ExtractedFullBookText(text="", chapters_included=0, characters_extracted=0), "No readable text found"),
        (ExtractedFullBookText(text="   ", chapters_included=1, characters_extracted=3), "No readable text found"),
        (None, "Invalid extracted book content"),
        (12345, "Invalid extracted book content"),
        ({"text": "wrong shape"}, "Invalid extracted book content"),
    ],
)
def test_generate_book_brief_rejects_empty_or_invalid_extracted_content(bad_input: Any, match: str):
    client = FakeSarvamClient([], chunk_char_limit=500, full_book_max_chunks=10)
    with pytest.raises(PodcastScriptValidationError, match=match):
        generate_book_brief(
            client,  # type: ignore[arg-type]
            text=bad_input,
            title="Bad Input Novel",
            response_language="en-IN",
        )


def test_generate_book_brief_multi_chunk_and_reduction():
    # Build text forcing 4 chunks at chunk_char_limit=200.
    text = ("Paragraph one about the hero. " * 10) + "\n\n" + ("Paragraph two about betrayal. " * 10)

    class OrderedBriefClient(FakeSarvamClient):
        def run_text_completion(self, *, system_prompt: str, user_content: str, max_tokens: int | None = None) -> str:
            self.calls.append(
                FakeSarvamCall(
                    system_prompt=system_prompt,
                    user_content=user_content,
                    max_tokens=max_tokens,
                )
            )
            if "Section:" in user_content:
                # Force reduction pass by returning >100 chars per summary.
                return "Key event and character motivation. " * 4
            return "Condensed beat."

    client = OrderedBriefClient(
        [],
        chunk_char_limit=200,
        full_book_max_chunks=10,
        llm_max_concurrency=2,
    )
    brief = generate_book_brief(
        client,  # type: ignore[arg-type]
        text=text,
        title="Grounded Novel",
        author="Author",
        response_language="en-IN",
    )
    assert "Condensed beat." in brief
    section_calls = [c for c in client.calls if "Section:" in c.user_content]
    reduce_calls = [c for c in client.calls if "Summary Group:" in c.user_content]
    assert len(section_calls) == 4
    assert len(reduce_calls) >= 2
    assert any("Section: 1 of 4" in c.user_content for c in section_calls)
    assert any("Section: 4 of 4" in c.user_content for c in section_calls)


def test_generate_book_brief_rejects_oversized_book():
    client = FakeSarvamClient([], chunk_char_limit=50, full_book_max_chunks=2)
    with pytest.raises(PodcastScriptValidationError, match="chunk limit"):
        generate_book_brief(
            client,  # type: ignore[arg-type]
            text="This is a sentence. " * 30,
            title="Huge Book",
            response_language="en-IN",
        )


def test_precomputed_brief_skips_chunk_summarization(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))

        generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Would otherwise be chunked " * 5000,
            precomputed_brief="Precomputed grounded notes about the ending.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        # Only outline + 2 act dialogue calls; no chunk summarization calls.
        assert len(client.calls) == 3
        assert "Precomputed grounded notes about the ending." in client.calls[0].user_content


# ---------------------------------------------------------------------------
# 6. Idempotent segment persistence
# ---------------------------------------------------------------------------


def test_persist_validated_script_is_idempotent_and_prunes_stale_segments(db_session_factory):
    hosts = resolve_podcast_hosts("en-IN")
    outline = _make_short_outline()
    turns_v1 = _valid_short_turns("en-IN")
    script_v1 = assemble_and_validate_script(
        outline=outline,
        raw_acts_turns=turns_v1,
        duration_preset="short",
        language_code="en-IN",
        hosts=hosts,
    )

    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        episode = PodcastEpisode(
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            host_pair_key=get_podcast_host_pair_key(hosts),
            status="scripting",
        )
        db.add(episode)
        db.commit()

        segs_v1 = persist_validated_script(db, episode=episode, script=script_v1)
        assert len(segs_v1) == 8
        original_ids = [s.id for s in segs_v1]

        # Simulate prior TTS completion on segments 0 and 1.
        segs_v1[0].status = "ready"
        segs_v1[0].audio_storage_key = "podcasts/ep/seg_0.mp3"
        segs_v1[0].duration_seconds = 12.5
        segs_v1[1].status = "ready"
        segs_v1[1].audio_storage_key = "podcasts/ep/seg_1.mp3"
        segs_v1[1].duration_seconds = 9.0
        db.commit()

        # Re-persisting identical script preserves IDs and ready audio metadata.
        segs_same = persist_validated_script(db, episode=episode, script=script_v1)
        assert [s.id for s in segs_same] == original_ids
        assert segs_same[0].status == "ready"
        assert segs_same[0].audio_storage_key == "podcasts/ep/seg_0.mp3"
        assert segs_same[1].status == "ready"

        # Editing only turn 1 resets only turn 1 to pending; turn 0 stays ready.
        turns_v2 = _valid_short_turns("en-IN")
        turns_v2[0][1]["text"] = (turns_v2[0][1]["text"] or "") + " Revised thought."
        script_v2 = assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=turns_v2,
            duration_preset="short",
            language_code="en-IN",
            hosts=hosts,
        )
        segs_v2 = persist_validated_script(
            db,
            episode=episode,
            script=script_v2,
            next_status="synthesizing",
        )
        assert len(segs_v2) == 8
        assert episode.status == "synthesizing"
        assert episode.progress_current == 1
        assert episode.progress_total == 8
        assert segs_v2[0].status == "ready"
        assert segs_v2[0].audio_storage_key == "podcasts/ep/seg_0.mp3"
        assert segs_v2[1].status == "pending"
        assert segs_v2[1].audio_storage_key is None
        assert segs_v2[1].duration_seconds is None

        # Adding a stale trailing segment at index 9 gets pruned on re-persist.
        stale = PodcastSegment(
            episode_id=episode.id,
            segment_index=9,
            act_index=1,
            section_title="Old",
            host_role="host_b",
            host_name=hosts[1].name,
            speaker_id=hosts[1].speaker,
            text="Stale turn",
            status="pending",
        )
        db.add(stale)
        db.commit()

        segs_pruned = persist_validated_script(db, episode=episode, script=script_v2)
        assert len(segs_pruned) == 8
        db_rows = db.scalars(
            select(PodcastSegment).where(PodcastSegment.episode_id == episode.id)
        ).all()
        assert len(db_rows) == 8
        assert max(r.segment_index for r in db_rows) == 7


# ---------------------------------------------------------------------------
# 7. Failure handling & retry safety
# ---------------------------------------------------------------------------


def test_failure_marks_episode_failed_and_retry_succeeds_without_duplicates(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)

        # First attempt fails on SarvamServiceError mid-generation.
        failing_client = FakeSarvamClient(
            [
                _build_mock_llm_responses("short", "en-IN")[0],
                SarvamServiceError("Upstream timeout", status_code=504),
            ]
        )
        with pytest.raises(SarvamServiceError):
            generate_and_persist_podcast_script(
                db,
                book_id=book.id,
                owner_id=book.owner_id,
                duration_preset="short",
                language_code="en-IN",
                full_book_text="Full novel text.",
                settings=settings,
                sarvam_client=failing_client,  # type: ignore[arg-type]
            )

        episodes = db.scalars(select(PodcastEpisode)).all()
        assert len(episodes) == 1
        ep = episodes[0]
        assert ep.status == "failed"
        assert ep.failed_stage == "scripting"
        assert "Upstream timeout" in (ep.error_message or "")
        assert ep.script_json is None
        assert db.scalars(select(PodcastSegment)).all() == []

        # Second attempt fails validation (wrong language script); still no partial script.
        invalid_client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
        with pytest.raises(PodcastScriptValidationError):
            generate_and_persist_podcast_script(
                db,
                book_id=book.id,
                owner_id=book.owner_id,
                duration_preset="short",
                language_code="hi-IN",
                full_book_text="Hindi book text.",
                settings=settings,
                sarvam_client=invalid_client,  # type: ignore[arg-type]
            )
        hi_ep = db.scalar(
            select(PodcastEpisode).where(PodcastEpisode.language_code == "hi-IN")
        )
        assert hi_ep is not None
        assert hi_ep.status == "failed"
        assert hi_ep.failed_stage == "scripting"
        assert hi_ep.script_json is None

        # Retry original English episode succeeds, reuses same row, increments attempt_count.
        retry_client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
        retried_ep, retried_script, retried_segs = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Full novel text.",
            settings=settings,
            sarvam_client=retry_client,  # type: ignore[arg-type]
        )
        assert retried_ep.id == ep.id
        assert retried_ep.attempt_count == 1
        assert retried_ep.status == "synthesizing"
        assert retried_ep.failed_stage is None
        assert retried_ep.error_message is None
        assert retried_script.total_turns == len(retried_segs)
        en_episodes = db.scalars(
            select(PodcastEpisode).where(PodcastEpisode.language_code == "en-IN")
        ).all()
        assert len(en_episodes) == 1


def test_failed_retry_preserves_previously_valid_script_and_segments(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        ok_client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
        ep, script, segs = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Full novel text.",
            settings=settings,
            sarvam_client=ok_client,  # type: ignore[arg-type]
        )
        saved_script_json = ep.script_json
        segs[0].status = "ready"
        segs[0].audio_storage_key = "podcasts/ep/seg_0.mp3"
        db.commit()

        # Subsequent failed retry must NOT wipe existing valid script or ready segments.
        failing_client = FakeSarvamClient([SarvamServiceError("Temporary outage", status_code=503)])
        with pytest.raises(SarvamServiceError):
            generate_and_persist_podcast_script(
                db,
                book_id=book.id,
                owner_id=book.owner_id,
                duration_preset="short",
                language_code="en-IN",
                full_book_text="Full novel text.",
                settings=settings,
                sarvam_client=failing_client,  # type: ignore[arg-type]
            )

        db.refresh(ep)
        assert ep.status == "failed"
        assert ep.failed_stage == "scripting"
        assert ep.script_json == saved_script_json
        persisted_segs = db.scalars(
            select(PodcastSegment).where(PodcastSegment.episode_id == ep.id).order_by(PodcastSegment.segment_index)
        ).all()
        assert len(persisted_segs) == script.total_turns
        assert persisted_segs[0].status == "ready"
        assert persisted_segs[0].audio_storage_key == "podcasts/ep/seg_0.mp3"


# ---------------------------------------------------------------------------
# 8. Character budget prompts & bounded length-correction recovery
# ---------------------------------------------------------------------------


def _make_short_outline_json() -> str:
    return json.dumps(
        {
            "title": "Budgeted Short Episode",
            "description": "Concise two-host discussion.",
            "acts": [
                {"title": "Act 1", "summary": "Premise and conflict."},
                {"title": "Act 2", "summary": "Ending and takeaway."},
            ],
        }
    )


def _make_turns_json_exact(total_chars: int, turn_count: int = 6) -> str:
    """Create valid alternating host_a/host_b turns whose joined length == total_chars."""
    assert turn_count >= 2
    usable = total_chars - (turn_count - 1)  # spaces between turns
    base = usable // turn_count
    rem = usable % turn_count
    turns = []
    for i in range(turn_count):
        length = base + (1 if i < rem else 0)
        turns.append(
            {
                "host": "host_a" if i % 2 == 0 else "host_b",
                "text": "a" * length,
                "delivery": "warm",
            }
        )
    return json.dumps({"turns": turns})


def test_budget_prompts_show_episode_and_remaining_char_limits(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        # Short en-IN bounds: [2870, 8200]. Act 1 = 3500, Act 2 = 3000 -> total 6501 (in bounds).
        client = FakeSarvamClient(
            [
                _make_short_outline_json(),
                _make_turns_json_exact(3500, turn_count=6),
                _make_turns_json_exact(3000, turn_count=6),
            ]
        )
        ep, script, _ = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        assert ep.status == "synthesizing"
        assert 2870 <= script.total_chars <= 8200
        # 1 outline + 2 acts = 3 calls (0 correction calls needed).
        assert len(client.calls) == 3

        # Outline & dialogue prompts explicitly state whole-episode bounds & running usage.
        assert "2870 to 8200" in client.calls[0].user_content
        assert "2870 to 8200" in client.calls[1].user_content
        assert "ALL 2 acts COMBINED" in client.calls[1].user_content
        assert "Characters already used by prior acts: 0." in client.calls[1].user_content
        assert "Characters already used by prior acts: 3500." in client.calls[2].user_content


def test_oversized_short_script_triggers_bounded_shorten_correction_and_succeeds(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        # Reproduce real failure: 4437 + 1 + 4000 = 8438 chars (238 over max 8200).
        # Correction trims act 1 (the longest) down to 3600 -> 7601 chars (in bounds).
        client = FakeSarvamClient(
            [
                _make_short_outline_json(),
                _make_turns_json_exact(4437, turn_count=6),
                _make_turns_json_exact(4000, turn_count=6),
                _make_turns_json_exact(3600, turn_count=6),
            ]
        )
        ep, script, segs = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        assert ep.status == "synthesizing"
        assert 2870 <= script.total_chars <= 8200
        assert len(script.acts) == 2
        assert len(segs) == 12
        assert len(client.calls) == 4
        assert "SHORTEN" in client.calls[3].system_prompt
        assert "2870 to 8200" in client.calls[3].user_content
        assert "4437" in client.calls[3].user_content


def test_unsuccessful_correction_stops_at_max_attempts_and_preserves_valid_script(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)

        # First save a valid script + ready segment on the episode.
        ok_client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
        ep, _, segs = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=ok_client,  # type: ignore[arg-type]
        )
        saved_json = ep.script_json
        segs[0].status = "ready"
        segs[0].audio_storage_key = "podcasts/ep/seg_0.mp3"
        db.commit()

        # Retry returns oversized acts AND every correction stays oversized.
        bad_client = FakeSarvamClient(
            [
                _make_short_outline_json(),
                _make_turns_json_exact(4600, turn_count=6),
                _make_turns_json_exact(4500, turn_count=6),
                _make_turns_json_exact(4500, turn_count=6),
                _make_turns_json_exact(4400, turn_count=6),
            ]
        )
        with pytest.raises(PodcastScriptValidationError, match="Script length"):
            generate_and_persist_podcast_script(
                db,
                book_id=book.id,
                owner_id=book.owner_id,
                duration_preset="short",
                language_code="en-IN",
                full_book_text="Short novel text.",
                settings=settings,
                sarvam_client=bad_client,  # type: ignore[arg-type]
            )

        # Strictly bounded: 1 outline + 2 acts + MAX_LENGTH_CORRECTION_ATTEMPTS (2).
        assert len(bad_client.calls) == 1 + 2 + MAX_LENGTH_CORRECTION_ATTEMPTS
        db.refresh(ep)
        assert ep.status == "failed"
        assert ep.failed_stage == "scripting"
        assert ep.script_json == saved_json
        db.refresh(segs[0])
        assert segs[0].status == "ready"
        assert segs[0].audio_storage_key == "podcasts/ep/seg_0.mp3"


def test_correction_still_enforces_both_hosts(db_session_factory):
    settings = Settings()
    all_host_a_turns = json.dumps(
        {"turns": [{"host": "host_a", "text": "a" * 580} for _ in range(6)]}
    )
    # Act 1 is host_a-only (4500 chars), Act 2 is host_a-only (4100 chars):
    # assemble_and_validate_script rejects missing host_b immediately (0 correction calls).
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        client = FakeSarvamClient(
            [
                _make_short_outline_json(),
                json.dumps({"turns": [{"host": "host_a", "text": "a" * 749} for _ in range(6)]}),
                json.dumps({"turns": [{"host": "host_a", "text": "a" * 682} for _ in range(6)]}),
            ]
        )
        with pytest.raises(PodcastScriptValidationError, match="Both hosts"):
            generate_and_persist_podcast_script(
                db,
                book_id=book.id,
                owner_id=book.owner_id,
                duration_preset="short",
                language_code="en-IN",
                full_book_text="Short novel text.",
                settings=settings,
                sarvam_client=client,  # type: ignore[arg-type]
            )
        # Non-length errors must NOT trigger correction retries.
        assert len(client.calls) == 3

    # When correction drops the only host_b speaker, revalidation rejects immediately.
    with db_session_factory() as db:
        book2 = _seed_book_with_progress(db, progress_percent=100.0)
        client2 = FakeSarvamClient(
            [
                _make_short_outline_json(),
                json.dumps(
                    {
                        "turns": [
                            {"host": "host_a" if i < 5 else "host_b", "text": "a" * 750}
                            for i in range(6)
                        ]
                    }
                ),
                json.dumps({"turns": [{"host": "host_a", "text": "a" * 680} for _ in range(6)]}),
                all_host_a_turns,
            ]
        )
        with pytest.raises(PodcastScriptValidationError, match="Both hosts"):
            generate_and_persist_podcast_script(
                db,
                book_id=book2.id,
                owner_id=book2.owner_id,
                duration_preset="short",
                language_code="en-IN",
                full_book_text="Short novel text.",
                settings=settings,
                sarvam_client=client2,  # type: ignore[arg-type]
            )
        assert len(client2.calls) == 4


def test_undersized_short_script_triggers_bounded_expand_correction(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        # 1200 + 1 + 1000 = 2201 chars (below short min 2870).
        # Expand shortest act (1000) to 2200 -> 3401 chars (in bounds).
        client = FakeSarvamClient(
            [
                _make_short_outline_json(),
                _make_turns_json_exact(1200, turn_count=6),
                _make_turns_json_exact(1000, turn_count=6),
                _make_turns_json_exact(2200, turn_count=6),
            ]
        )
        ep, script, _ = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        assert ep.status == "synthesizing"
        assert 2870 <= script.total_chars <= 8200
        assert len(client.calls) == 4
        assert "EXPAND" in client.calls[3].system_prompt


def test_medium_and_long_presets_retain_distinct_bounds_in_prompts():
    medium_min, medium_max = get_target_char_bounds(DURATION_PRESETS["medium"], "en-IN")
    long_min, long_max = get_target_char_bounds(DURATION_PRESETS["long"], "en-IN")
    assert (medium_min, medium_max) == (6150, 14760)
    assert (long_min, long_max) == (12300, 28700)

    for preset, bounds in (("medium", (medium_min, medium_max)), ("long", (long_min, long_max))):
        client = FakeSarvamClient(_build_mock_llm_responses(preset, "en-IN")[:1])
        generate_episode_outline(
            client,  # type: ignore[arg-type]
            book_brief="Notes",
            book_title="Title",
            book_author="Author",
            duration_preset=preset,
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )
        assert f"{bounds[0]} to {bounds[1]}" in client.calls[0].user_content


# ---------------------------------------------------------------------------
# 9. Act-summary length validation and bounded correction
# ---------------------------------------------------------------------------


def _make_short_outline_json_with_summaries(
    summaries: list[str],
    titles: list[str] | None = None,
) -> str:
    assert len(summaries) == 2
    titles = titles or [f"Act {idx + 1}" for idx in range(2)]
    return json.dumps(
        {
            "title": "Budgeted Short Episode",
            "description": "Concise two-host discussion.",
            "acts": [
                {"title": titles[idx], "summary": summaries[idx]}
                for idx in range(2)
            ],
        }
    )


def _flatten_turn_texts(raw_acts_turns: list[list[dict[str, str | None]]]) -> list[str]:
    return [
        str(turn.get("text") or "")
        for act_turns in raw_acts_turns
        for turn in act_turns
    ]


def test_outline_prompt_separates_dialogue_budget_from_summary_limit():
    client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN")[:1])
    generate_episode_outline(
        client,  # type: ignore[arg-type]
        book_brief="Notes",
        book_title="Title",
        book_author="Author",
        duration_preset="short",
        language_code="en-IN",
        hosts=resolve_podcast_hosts("en-IN"),
    )
    prompt = client.calls[0].system_prompt + "\n" + client.calls[0].user_content
    assert "apply to ACT DIALOGUE, not to summaries" in prompt
    assert f"at most {ACT_SUMMARY_SAFE_MAX_CHARS} characters" in prompt
    assert "hard schema limit 1000" in prompt
    assert "Size act summaries for a COMPLETE episode" not in prompt


def test_summary_within_limit_does_not_trigger_correction(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        near_limit = "x" * 999
        client = FakeSarvamClient(
            [
                _make_short_outline_json_with_summaries([near_limit, "Second summary."]),
                _make_turns_json_exact(3500, turn_count=6),
                _make_turns_json_exact(3000, turn_count=6),
            ]
        )
        ep, script, _ = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        assert ep.status == "synthesizing"
        assert len(script.acts[0].summary) == 999
        assert len(client.calls) == 3


def test_oversized_summary_is_corrected_and_dialogue_preserved(db_session_factory):
    settings = Settings()
    oversized = "Opening act beats about memory and loyalty. " * 40
    assert len(oversized) > 1000
    act1_json = _make_turns_json_exact(3500, turn_count=6)
    act2_json = _make_turns_json_exact(3000, turn_count=6)
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        client = FakeSarvamClient(
            [
                _make_short_outline_json_with_summaries([oversized, "Second summary."]),
                act1_json,
                act2_json,
                json.dumps({"summaries": ["Concise opening summary.", "Second summary."]}),
            ]
        )
        ep, script, segs = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        assert ep.status == "synthesizing"
        assert len(client.calls) == 4
        assert script.acts[0].summary == "Concise opening summary."
        assert len(script.acts[0].summary) <= 1000

        expected_texts = _flatten_turn_texts(
            [json.loads(act1_json)["turns"], json.loads(act2_json)["turns"]]
        )
        assert [turn.text for act in script.acts for turn in act.turns] == expected_texts
        assert script.total_chars == len(" ".join(expected_texts))
        assert len(segs) == script.total_turns


def test_correction_accepts_bare_summary_list(db_session_factory):
    settings = Settings()
    oversized = "Opening act beats about memory and loyalty. " * 40
    act1_json = _make_turns_json_exact(3500, turn_count=6)
    act2_json = _make_turns_json_exact(3000, turn_count=6)
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        client = FakeSarvamClient(
            [
                _make_short_outline_json_with_summaries([oversized, "Second summary."]),
                act1_json,
                act2_json,
                json.dumps(["Corrected opening.", "Corrected ending."]),
            ]
        )
        ep, script, _ = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        assert ep.status == "synthesizing"
        assert len(client.calls) == 4
        assert [act.summary for act in script.acts] == [
            "Corrected opening.",
            "Corrected ending.",
        ]


def test_multiple_oversized_summaries_all_corrected(db_session_factory):
    settings = Settings()
    first = "Opening act beats about memory and loyalty. " * 40
    second = "Turning point beats about sacrifice and regret. " * 40
    assert len(first) > 1000 and len(second) > 1000
    act1_json = _make_turns_json_exact(3500, turn_count=6)
    act2_json = _make_turns_json_exact(3000, turn_count=6)
    correction_payload = json.dumps(
        {
            "acts": [
                {"title": "Act 1", "summary": "Corrected opening."},
                {"title": "Act 2", "summary": "Corrected ending."},
            ]
        }
    )
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        client = FakeSarvamClient(
            [
                _make_short_outline_json_with_summaries([first, second]),
                act1_json,
                act2_json,
                correction_payload,
            ]
        )
        ep, script, _ = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        assert ep.status == "synthesizing"
        assert len(client.calls) == 4
        assert [act.summary for act in script.acts] == [
            "Corrected opening.",
            "Corrected ending.",
        ]
        assert all(len(act.summary) <= 1000 for act in script.acts)


def test_oversized_act_title_is_corrected(db_session_factory):
    settings = Settings()
    long_title = "A very long act title " * 20
    assert len(long_title) > 255
    act1_json = _make_turns_json_exact(3500, turn_count=6)
    act2_json = _make_turns_json_exact(3000, turn_count=6)
    correction_payload = json.dumps(
        {
            "summaries": ["Fine opening.", "Fine ending."],
            "titles": ["Act One", "Act Two"],
        }
    )
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)
        client = FakeSarvamClient(
            [
                _make_short_outline_json_with_summaries(
                    ["Opening summary.", "Ending summary."],
                    titles=[long_title, "Act Two"],
                ),
                act1_json,
                act2_json,
                correction_payload,
            ]
        )
        ep, script, _ = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=client,  # type: ignore[arg-type]
        )
        assert ep.status == "synthesizing"
        assert len(client.calls) == 4
        assert [act.title for act in script.acts] == ["Act One", "Act Two"]
        assert all(len(act.title) <= 255 for act in script.acts)


def test_assemble_rejects_oversized_summary_with_controlled_error():
    outline = _make_short_outline()
    outline.acts[0] = EpisodeOutlineAct(
        act_index=0,
        title="Act 1",
        summary="x" * 1500,
    )
    with pytest.raises(PodcastScriptValidationError, match="summary is 1500 characters"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=_valid_short_turns(),
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )


def test_assemble_rejects_oversized_act_title_with_controlled_error():
    outline = _make_short_outline()
    outline.acts[0] = EpisodeOutlineAct(
        act_index=0,
        title="x" * 300,
        summary="Start",
    )
    with pytest.raises(PodcastScriptValidationError, match="title is 300 characters"):
        assemble_and_validate_script(
            outline=outline,
            raw_acts_turns=_valid_short_turns(),
            duration_preset="short",
            language_code="en-IN",
            hosts=resolve_podcast_hosts("en-IN"),
        )


def test_failed_summary_correction_preserves_valid_script_and_audio(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)

        # First generate a valid script and mark one segment ready with audio.
        ok_client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
        ep, script, segs = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=ok_client,  # type: ignore[arg-type]
        )
        saved_json = ep.script_json
        segs[0].status = "ready"
        segs[0].audio_storage_key = "podcasts/ep/seg_0.mp3"
        segs[0].duration_seconds = 12.5
        db.commit()

        oversized_first = "Opening act beats about memory and loyalty. " * 40
        oversized_second = "Turning point beats about sacrifice and regret. " * 40
        bad_client = FakeSarvamClient(
            [
                _make_short_outline_json_with_summaries([oversized_first, oversized_second]),
                _make_turns_json_exact(3500, turn_count=6),
                _make_turns_json_exact(3000, turn_count=6),
                json.dumps({"summaries": [oversized_first, oversized_second]}),
                json.dumps({"summaries": [oversized_first, oversized_second]}),
            ]
        )
        with pytest.raises(PodcastScriptValidationError, match="summary is"):
            generate_and_persist_podcast_script(
                db,
                book_id=book.id,
                owner_id=book.owner_id,
                duration_preset="short",
                language_code="en-IN",
                full_book_text="Short novel text.",
                settings=settings,
                sarvam_client=bad_client,  # type: ignore[arg-type]
            )

        # Bounded: outline + 2 acts + MAX_SUMMARY_CORRECTION_ATTEMPTS corrections.
        assert len(bad_client.calls) == 1 + 2 + MAX_SUMMARY_CORRECTION_ATTEMPTS

        db.refresh(ep)
        assert ep.status == "failed"
        assert ep.failed_stage == "scripting"
        assert ep.script_json == saved_json
        assert "summary" in (ep.error_message or "").lower()
        assert "1000" in (ep.error_message or "")

        persisted_segs = db.scalars(
            select(PodcastSegment)
            .where(PodcastSegment.episode_id == ep.id)
            .order_by(PodcastSegment.segment_index)
        ).all()
        assert len(persisted_segs) == script.total_turns
        assert persisted_segs[0].status == "ready"
        assert persisted_segs[0].audio_storage_key == "podcasts/ep/seg_0.mp3"
        assert persisted_segs[0].duration_seconds == 12.5
        # Failure did not create a duplicate episode.
        assert len(db.scalars(select(PodcastEpisode)).all()) == 1


def test_retry_after_failed_summary_correction_reuses_episode_and_audio(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)

        ok_client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
        ep, script, segs = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=ok_client,  # type: ignore[arg-type]
        )
        saved_json = ep.script_json
        segs[0].status = "ready"
        segs[0].audio_storage_key = "podcasts/ep/seg_0.mp3"
        db.commit()

        oversized_first = "Opening act beats about memory and loyalty. " * 40
        oversized_second = "Turning point beats about sacrifice and regret. " * 40
        bad_client = FakeSarvamClient(
            [
                _make_short_outline_json_with_summaries([oversized_first, oversized_second]),
                _make_turns_json_exact(3500, turn_count=6),
                _make_turns_json_exact(3000, turn_count=6),
                json.dumps({"summaries": [oversized_first, oversized_second]}),
                json.dumps({"summaries": [oversized_first, oversized_second]}),
            ]
        )
        with pytest.raises(PodcastScriptValidationError):
            generate_and_persist_podcast_script(
                db,
                book_id=book.id,
                owner_id=book.owner_id,
                duration_preset="short",
                language_code="en-IN",
                full_book_text="Short novel text.",
                settings=settings,
                sarvam_client=bad_client,  # type: ignore[arg-type]
            )
        db.refresh(ep)
        assert ep.status == "failed"
        assert ep.script_json == saved_json

        # Retry with a valid outline reuses the same episode and preserves ready audio.
        good_client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
        retried_ep, retried_script, retried_segs = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=good_client,  # type: ignore[arg-type]
        )
        assert retried_ep.id == ep.id
        assert retried_ep.status == "synthesizing"
        assert retried_ep.script_json == saved_json
        assert retried_script.total_turns == script.total_turns
        db.refresh(segs[0])
        assert segs[0].status == "ready"
        assert segs[0].audio_storage_key == "podcasts/ep/seg_0.mp3"
        assert len(retried_segs) == script.total_turns


def test_malformed_summary_correction_fails_cleanly_and_preserves_data(db_session_factory):
    settings = Settings()
    with db_session_factory() as db:
        book = _seed_book_with_progress(db, progress_percent=100.0)

        ok_client = FakeSarvamClient(_build_mock_llm_responses("short", "en-IN"))
        ep, script, segs = generate_and_persist_podcast_script(
            db,
            book_id=book.id,
            owner_id=book.owner_id,
            duration_preset="short",
            language_code="en-IN",
            full_book_text="Short novel text.",
            settings=settings,
            sarvam_client=ok_client,  # type: ignore[arg-type]
        )
        saved_json = ep.script_json
        segs[0].status = "ready"
        segs[0].audio_storage_key = "podcasts/ep/seg_0.mp3"
        db.commit()

        oversized = "Opening act beats about memory and loyalty. " * 40
        bad_client = FakeSarvamClient(
            [
                _make_short_outline_json_with_summaries([oversized, "Fine summary."]),
                _make_turns_json_exact(3500, turn_count=6),
                _make_turns_json_exact(3000, turn_count=6),
                "this is not JSON at all",
                "still not JSON either",
            ]
        )
        with pytest.raises(PodcastScriptValidationError, match="summary is"):
            generate_and_persist_podcast_script(
                db,
                book_id=book.id,
                owner_id=book.owner_id,
                duration_preset="short",
                language_code="en-IN",
                full_book_text="Short novel text.",
                settings=settings,
                sarvam_client=bad_client,  # type: ignore[arg-type]
            )

        assert len(bad_client.calls) == 1 + 2 + MAX_SUMMARY_CORRECTION_ATTEMPTS
        db.refresh(ep)
        assert ep.status == "failed"
        assert ep.failed_stage == "scripting"
        assert ep.script_json == saved_json
        assert "summary" in (ep.error_message or "").lower()
        persisted_segs = db.scalars(
            select(PodcastSegment)
            .where(PodcastSegment.episode_id == ep.id)
            .order_by(PodcastSegment.segment_index)
        ).all()
        assert len(persisted_segs) == script.total_turns
        assert persisted_segs[0].status == "ready"
        assert persisted_segs[0].audio_storage_key == "podcasts/ep/seg_0.mp3"
