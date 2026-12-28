"""Centralized multilingual configuration, detection, and verified TTS voice mapping.

Verified against official Sarvam AI documentation:
https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/voices
Model: bulbul:v4-flash (persona ID format: <name>_<language_tag>_<style>)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

DEFAULT_LANGUAGE_CODE = "en-IN"
_V4_SPEAKER_ID_RE = re.compile(r"^[a-z][a-z0-9]*_([a-z]+)_[a-z][a-z0-9]*$")

# Canonical dual-host archetypes and personalities shared across all 11 languages
# so the language registry, outline prompts, and dialogue prompts never drift.
PODCAST_HOST_A_ARCHETYPE = "The Analyst"
PODCAST_HOST_B_ARCHETYPE = "The Curious Reader"
PODCAST_HOST_A_PERSONALITY = (
    "Thoughtful and analytical. Explores themes, symbolism, character development, "
    "motivations, and relationships. Offers deeper interpretations."
)
PODCAST_HOST_B_PERSONALITY = (
    "Conversational and curious. Asks natural follow-up questions, respectfully "
    "challenges interpretations, raises observations, and offers alternative perspectives."
)


@dataclass(frozen=True)
class PodcastHostSpec:
    role: str  # "host_a" | "host_b"
    name: str
    personality: str
    speaker: str


@dataclass(frozen=True)
class LanguageSpec:
    code: str
    english_name: str
    native_name: str
    iso_tags: tuple[str, ...]
    # Verified Bulbul v4 Flash speaker ID from official docs.
    default_tts_speaker: str
    # Valid language tag token(s) in <name>_<tag>_<style> for this language.
    speaker_lang_tags: tuple[str, ...]
    # Two distinct, live-verified Bulbul v4 Flash host personas for Podcast Studio.
    podcast_hosts: tuple[PodcastHostSpec, PodcastHostSpec]
    tts_supported: bool = True
    llm_supported: bool = True


SUPPORTED_LANGUAGES: tuple[LanguageSpec, ...] = (
    LanguageSpec(
        code="en-IN",
        english_name="English",
        native_name="English",
        iso_tags=("en", "eng", "en-in", "en-us", "en-gb", "en-au", "en-ca"),
        default_tts_speaker="shubh_en_audiobook",
        speaker_lang_tags=("en", "enhi"),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Shubh",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="shubh_en_audiobook",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Aditi",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="aditi_en_stories",
            ),
        ),
    ),
    LanguageSpec(
        code="hi-IN",
        english_name="Hindi",
        native_name="हिन्दी",
        iso_tags=("hi", "hin", "hi-in"),
        default_tts_speaker="kavya_hi_conversational",
        speaker_lang_tags=("hi", "enhi"),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Kavya",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="kavya_hi_conversational",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Manan",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="manan_hi_conversational",
            ),
        ),
    ),
    LanguageSpec(
        code="bn-IN",
        english_name="Bengali",
        native_name="বাংলা",
        iso_tags=("bn", "ben", "bn-in", "bn-bd", "bangla"),
        default_tts_speaker="roopa_bn_conversational",
        speaker_lang_tags=("bn",),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Roopa",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="roopa_bn_conversational",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Arnab",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="arnab_bn_conversation",
            ),
        ),
    ),
    LanguageSpec(
        code="gu-IN",
        english_name="Gujarati",
        native_name="ગુજરાતી",
        iso_tags=("gu", "guj", "gu-in"),
        default_tts_speaker="pooja_gu_conversational",
        speaker_lang_tags=("gu",),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Pooja",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="pooja_gu_conversational",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Bhavik",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="bhavik_gu_conversation",
            ),
        ),
    ),
    LanguageSpec(
        code="kn-IN",
        english_name="Kannada",
        native_name="ಕನ್ನಡ",
        iso_tags=("kn", "kan", "kn-in"),
        default_tts_speaker="chaitra_kn_narration",
        speaker_lang_tags=("kn",),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Chaitra",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="chaitra_kn_narration",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Prajwal",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="prajwal_kn_narration",
            ),
        ),
    ),
    LanguageSpec(
        code="ml-IN",
        english_name="Malayalam",
        native_name="മലയാളം",
        iso_tags=("ml", "mal", "ml-in"),
        default_tts_speaker="anagha_ml_companion",
        speaker_lang_tags=("ml",),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Anagha",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="anagha_ml_companion",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Midhun",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="midhun_ml_companion",
            ),
        ),
    ),
    LanguageSpec(
        code="mr-IN",
        english_name="Marathi",
        native_name="मराठी",
        iso_tags=("mr", "mar", "mr-in"),
        default_tts_speaker="mrunal_mr_narration",
        speaker_lang_tags=("mr",),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Mrunal",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="mrunal_mr_narration",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Soham",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="soham_mr_narration",
            ),
        ),
    ),
    LanguageSpec(
        code="od-IN",
        english_name="Odia",
        native_name="ଓଡ଼ିଆ",
        iso_tags=("od", "or", "ori", "ory", "od-in", "or-in", "odia", "oriya"),
        default_tts_speaker="debasish_or_narration",
        # Bulbul v4 Flash Odia speaker IDs use 'or' while API language_code is 'od-IN'.
        speaker_lang_tags=("or",),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Debasish",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="debasish_or_narration",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Barsha",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="barsha_or_stories",
            ),
        ),
    ),
    LanguageSpec(
        code="pa-IN",
        english_name="Punjabi",
        native_name="ਪੰਜਾਬੀ",
        iso_tags=("pa", "pan", "pa-in", "pa-pk", "punjabi"),
        default_tts_speaker="harpreet_pa_narration",
        speaker_lang_tags=("pa",),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Harpreet",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="harpreet_pa_narration",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Anand",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="anand_pa_conversation",
            ),
        ),
    ),
    LanguageSpec(
        code="ta-IN",
        english_name="Tamil",
        native_name="தமிழ்",
        iso_tags=("ta", "tam", "ta-in", "ta-lk", "ta-sg"),
        default_tts_speaker="meenakshi_ta_narration",
        speaker_lang_tags=("ta",),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Meenakshi",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="meenakshi_ta_narration",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Gokul",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="gokul_ta_narration",
            ),
        ),
    ),
    LanguageSpec(
        code="te-IN",
        english_name="Telugu",
        native_name="తెలుగు",
        iso_tags=("te", "tel", "te-in"),
        default_tts_speaker="lavanya_te_narration",
        speaker_lang_tags=("te",),
        podcast_hosts=(
            PodcastHostSpec(
                role="host_a",
                name="Lavanya",
                personality=PODCAST_HOST_A_PERSONALITY,
                speaker="lavanya_te_narration",
            ),
            PodcastHostSpec(
                role="host_b",
                name="Raviteja",
                personality=PODCAST_HOST_B_PERSONALITY,
                speaker="raviteja_te_narration",
            ),
        ),
    ),
)

LANGUAGE_BY_CODE: dict[str, LanguageSpec] = {
    spec.code: spec for spec in SUPPORTED_LANGUAGES
}

SUPPORTED_LANGUAGE_CODES: frozenset[str] = frozenset(LANGUAGE_BY_CODE.keys())

_TAG_TO_CODE: dict[str, str] = {}
for _spec in SUPPORTED_LANGUAGES:
    _TAG_TO_CODE[_spec.code.lower()] = _spec.code
    for _tag in _spec.iso_tags:
        _TAG_TO_CODE[_tag.lower()] = _spec.code


# Unicode script blocks for Indian languages + Latin
_SCRIPT_RANGES: tuple[tuple[str, int, int], ...] = (
    ("bengali", 0x0980, 0x09FF),
    ("devanagari", 0x0900, 0x097F),
    ("gurmukhi", 0x0A00, 0x0A7F),
    ("gujarati", 0x0A80, 0x0AFF),
    ("oriya", 0x0B00, 0x0B7F),
    ("tamil", 0x0B80, 0x0BFF),
    ("telugu", 0x0C00, 0x0C7F),
    ("kannada", 0x0C80, 0x0CFF),
    ("malayalam", 0x0D00, 0x0D7F),
)

_UNIQUE_SCRIPT_TO_CODE: dict[str, str] = {
    "bengali": "bn-IN",
    "gujarati": "gu-IN",
    "kannada": "kn-IN",
    "malayalam": "ml-IN",
    "oriya": "od-IN",
    "gurmukhi": "pa-IN",
    "tamil": "ta-IN",
    "telugu": "te-IN",
}

# Common lexical markers to distinguish Marathi vs Hindi in Devanagari text.
_MARATHI_MARKERS = frozenset(
    {
        "आहे",
        "आहेत",
        "नाही",
        "नाहीत",
        "होता",
        "होती",
        "होते",
        "झाला",
        "झाली",
        "झाले",
        "आणि",
        "पण",
        "किंवा",
        "मध्ये",
        "त्याने",
        "तिने",
        "त्यांनी",
        "माझे",
        "माझ्या",
        "तुमचे",
        "कसे",
        "काय",
    }
)
_HINDI_MARKERS = frozenset(
    {
        "है",
        "हैं",
        "नहीं",
        "था",
        "थी",
        "थे",
        "और",
        "लेकिन",
        "किंतु",
        "में",
        "ने",
        "को",
        "के",
        "की",
        "का",
        "यह",
        "वह",
        "उसने",
        "उन्होंने",
        "किया",
        "हुआ",
        "हुई",
        "हुए",
    }
)
_DEVANAGARI_TOKEN_RE = re.compile(r"[\u0900-\u097f]+")


def normalize_language_code(raw: str | None) -> str | None:
    """Normalize an ISO/BCP-47 language tag to a supported InkWhisper code."""
    if not raw:
        return None
    cleaned = raw.strip().replace("_", "-").lower()
    if not cleaned:
        return None
    if cleaned in _TAG_TO_CODE:
        return _TAG_TO_CODE[cleaned]
    primary = cleaned.split("-", 1)[0]
    return _TAG_TO_CODE.get(primary)


def get_language_spec(code: str | None) -> LanguageSpec:
    """Return the LanguageSpec for `code`, falling back to en-IN."""
    normalized = normalize_language_code(code)
    if normalized and normalized in LANGUAGE_BY_CODE:
        return LANGUAGE_BY_CODE[normalized]
    return LANGUAGE_BY_CODE[DEFAULT_LANGUAGE_CODE]


def is_supported_language_code(code: str | None) -> bool:
    return normalize_language_code(code) is not None


def language_display_label(code: str | None) -> str:
    """Return human-readable label suitable for LLM prompts (e.g. 'Bengali (বাংলা)')."""
    spec = get_language_spec(code)
    if spec.native_name == spec.english_name:
        return spec.english_name
    return f"{spec.english_name} ({spec.native_name})"


def build_response_language_instruction(code: str | None) -> str:
    """Return a clear, explicit response-language directive for Sarvam prompts."""
    spec = get_language_spec(code)
    if spec.code == "en-IN":
        return (
            "RESPONSE LANGUAGE: Write your entire response in clear, natural English. "
            "If the book passages are in another language, understand them accurately and "
            "preserve character names, place names, and important literary terms naturally."
        )
    return (
        f"RESPONSE LANGUAGE: Write your entire response in natural, fluent "
        f"{spec.english_name} ({spec.native_name}, {spec.code}) using its native script. "
        "Understand the source book passages in their original language and express the meaning naturally "
        "— avoid awkward word-for-word translation. Preserve character names, place names, and key "
        "literary terms appropriately, and keep the tone faithful to the original work."
    )


@dataclass(frozen=True)
class LanguageDetectionResult:
    language_code: str
    source: str  # "metadata+text", "text", "metadata", "default"
    confidence: float


def _detect_devanagari_language(text: str, metadata_code: str | None) -> str:
    """Distinguish Marathi (`mr-IN`) vs Hindi (`hi-IN`) in Devanagari text."""
    if metadata_code in ("mr-IN", "hi-IN"):
        marathi_lla_count = text.count("ळ")
        tokens = _DEVANAGARI_TOKEN_RE.findall(text[:25000])
        mr_hits = sum(1 for t in tokens if t in _MARATHI_MARKERS) + (marathi_lla_count * 2)
        hi_hits = sum(1 for t in tokens if t in _HINDI_MARKERS)
        if metadata_code == "hi-IN" and mr_hits >= 10 and mr_hits > hi_hits * 2:
            return "mr-IN"
        if metadata_code == "mr-IN" and hi_hits >= 10 and hi_hits > mr_hits * 2:
            return "hi-IN"
        return metadata_code

    tokens = _DEVANAGARI_TOKEN_RE.findall(text[:25000])
    mr_hits = sum(1 for t in tokens if t in _MARATHI_MARKERS) + (text.count("ळ") * 2)
    hi_hits = sum(1 for t in tokens if t in _HINDI_MARKERS)
    if mr_hits > hi_hits and mr_hits >= 3:
        return "mr-IN"
    return "hi-IN"


def detect_language_from_text(
    text: str,
    *,
    metadata_language: str | None = None,
) -> LanguageDetectionResult:
    """Detect the primary language of a book using extracted text and OPF metadata."""
    metadata_code = normalize_language_code(metadata_language)
    sample = (text or "")[:30000]

    script_counts: dict[str, int] = {name: 0 for name, _, _ in _SCRIPT_RANGES}
    latin_count = 0

    for ch in sample:
        cp = ord(ch)
        if (0x0041 <= cp <= 0x005A) or (0x0061 <= cp <= 0x007A):
            latin_count += 1
            continue
        for name, start, end in _SCRIPT_RANGES:
            if start <= cp <= end:
                script_counts[name] += 1
                break

    indic_total = sum(script_counts.values())
    total_letters = indic_total + latin_count

    if total_letters < 20:
        if metadata_code:
            return LanguageDetectionResult(
                language_code=metadata_code,
                source="metadata",
                confidence=0.6,
            )
        return LanguageDetectionResult(
            language_code=DEFAULT_LANGUAGE_CODE,
            source="default",
            confidence=0.1,
        )

    dominant_script, dominant_count = max(
        script_counts.items(),
        key=lambda item: item[1],
    )
    indic_share = dominant_count / total_letters
    latin_share = latin_count / total_letters

    detected_code: str | None = None
    confidence = 0.0

    if dominant_count >= 15 and indic_share >= 0.25:
        if dominant_script == "devanagari":
            detected_code = _detect_devanagari_language(sample, metadata_code)
            confidence = round(min(0.98, 0.55 + indic_share * 0.45), 2)
        else:
            detected_code = _UNIQUE_SCRIPT_TO_CODE[dominant_script]
            confidence = round(min(0.99, 0.6 + indic_share * 0.4), 2)
    elif latin_count >= 20 and latin_share >= 0.6:
        detected_code = "en-IN"
        confidence = round(min(0.98, 0.55 + latin_share * 0.4), 2)

    if detected_code and metadata_code:
        if detected_code == metadata_code:
            return LanguageDetectionResult(
                language_code=detected_code,
                source="metadata+text",
                confidence=min(0.99, round(confidence + 0.05, 2)),
            )
        return LanguageDetectionResult(
            language_code=detected_code,
            source="text",
            confidence=confidence,
        )

    if detected_code:
        return LanguageDetectionResult(
            language_code=detected_code,
            source="text",
            confidence=confidence,
        )

    if metadata_code:
        return LanguageDetectionResult(
            language_code=metadata_code,
            source="metadata",
            confidence=0.65,
        )

    return LanguageDetectionResult(
        language_code=DEFAULT_LANGUAGE_CODE,
        source="default",
        confidence=0.25,
    )


def validate_tts_speaker_for_language(
    speaker: str,
    language_code: str,
    *,
    model: str = "bulbul:v4-flash",
) -> str:
    """Validate that a speaker ID is compatible with `model` and `language_code`.

    Raises ValueError with an actionable message if the ID format or language tag
    does not match.
    """
    cleaned = speaker.strip()
    if not cleaned:
        raise ValueError(
            f"TTS speaker for language '{language_code}' must not be blank."
        )

    spec = get_language_spec(language_code)
    normalized_model = model.strip().lower()

    if normalized_model.startswith("bulbul:v4"):
        match = _V4_SPEAKER_ID_RE.match(cleaned)
        if not match:
            raise ValueError(
                f"Invalid speaker '{cleaned}' for model '{model}' and language '{spec.code}'. "
                "Bulbul v4 Flash requires a persona ID matching '<name>_<language>_<style>' "
                f"(for example '{spec.default_tts_speaker}')."
            )
        tag = match.group(1)
        if tag not in spec.speaker_lang_tags:
            expected = ", ".join(f"'{t}'" for t in spec.speaker_lang_tags)
            raise ValueError(
                f"Speaker '{cleaned}' has language tag '{tag}', which does not match "
                f"language '{spec.code}' (expected tag {expected}, e.g. '{spec.default_tts_speaker}')."
            )

    return cleaned


def resolve_tts_speaker(
    language_code: str | None,
    *,
    english_default_speaker: str | None = None,
    overrides: dict[str, str] | None = None,
    model: str = "bulbul:v4-flash",
) -> str:
    """Resolve a verified, language-compatible TTS speaker for `language_code`.

    Selection order:
    1. Validated override from `overrides` for the normalized language code.
    2. `english_default_speaker` (preserving `shubh_en_audiobook`) for `en-IN`.
    3. Verified `LanguageSpec.default_tts_speaker`.
    """
    spec = get_language_spec(language_code)

    if overrides:
        override = overrides.get(spec.code) or overrides.get(spec.code.lower())
        if isinstance(override, str) and override.strip():
            return validate_tts_speaker_for_language(
                override,
                spec.code,
                model=model,
            )

    if spec.code == "en-IN" and english_default_speaker and english_default_speaker.strip():
        return validate_tts_speaker_for_language(
            english_default_speaker,
            spec.code,
            model=model,
        )

    return spec.default_tts_speaker


def parse_speaker_overrides(raw: str | dict[str, str] | None) -> dict[str, str]:
    """Parse and validate optional JSON speaker override mapping from env config."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        parsed = raw
    else:
        stripped = raw.strip()
        if not stripped:
            return {}
        data = json.loads(stripped)
        if not isinstance(data, dict):
            raise ValueError("SARVAM_TTS_SPEAKER_OVERRIDES must be a JSON object.")
        parsed = data

    normalized: dict[str, str] = {}
    for key, value in parsed.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError(
                "SARVAM_TTS_SPEAKER_OVERRIDES keys and values must both be strings."
            )
        code = normalize_language_code(key)
        if not code:
            raise ValueError(
                f"Unsupported language code '{key}' in SARVAM_TTS_SPEAKER_OVERRIDES."
            )
        speaker = value.strip()
        if not speaker:
            raise ValueError(
                f"Blank speaker override for language '{code}' in SARVAM_TTS_SPEAKER_OVERRIDES."
            )
        normalized[code] = validate_tts_speaker_for_language(speaker, code)
    return normalized


def resolve_podcast_hosts(
    language_code: str | None,
    *,
    model: str = "bulbul:v4-flash",
) -> tuple[PodcastHostSpec, PodcastHostSpec]:
    """Return two distinct, validated native host personas for `language_code`."""
    spec = get_language_spec(language_code)
    host_a, host_b = spec.podcast_hosts
    validated_a = validate_tts_speaker_for_language(
        host_a.speaker,
        spec.code,
        model=model,
    )
    validated_b = validate_tts_speaker_for_language(
        host_b.speaker,
        spec.code,
        model=model,
    )
    if validated_a == validated_b:
        raise ValueError(
            f"Podcast hosts for '{spec.code}' must use two distinct voices (got '{validated_a}')."
        )
    return (
        PodcastHostSpec(
            role=host_a.role,
            name=host_a.name,
            personality=host_a.personality,
            speaker=validated_a,
        ),
        PodcastHostSpec(
            role=host_b.role,
            name=host_b.name,
            personality=host_b.personality,
            speaker=validated_b,
        ),
    )


def get_podcast_host_pair_key(hosts: tuple[PodcastHostSpec, PodcastHostSpec]) -> str:
    """Stable deterministic identifier for a two-host voice pairing."""
    return f"{hosts[0].speaker}+{hosts[1].speaker}"


def list_supported_languages_payload() -> list[dict[str, object]]:
    """Serializable language registry returned to the frontend."""
    return [
        {
            "code": spec.code,
            "english_name": spec.english_name,
            "native_name": spec.native_name,
            "default_tts_speaker": spec.default_tts_speaker,
            "tts_supported": spec.tts_supported,
            "llm_supported": spec.llm_supported,
        }
        for spec in SUPPORTED_LANGUAGES
    ]
