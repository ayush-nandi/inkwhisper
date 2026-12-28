"""Multi-act conversational podcast script generation engine (Phase 11.2).

Produces structured, grounded, two-host podcast scripts in any of InkWhisper's
11 registered languages for completed books (100% progress required).
Reuses the existing SarvamClient, language registry, EPUB extraction, and
PodcastEpisode / PodcastSegment models without touching TTS or audio storage.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.languages import (
    PODCAST_HOST_A_ARCHETYPE,
    PODCAST_HOST_B_ARCHETYPE,
    PodcastHostSpec,
    build_response_language_instruction,
    get_language_spec,
    get_podcast_host_pair_key,
    resolve_podcast_hosts,
)
from app.models.book import Book
from app.models.podcast import PodcastEpisode, PodcastSegment
from app.models.reading_progress import ReadingProgress
from app.schemas.podcast import (
    ACT_SUMMARY_MAX_CHARS,
    ACT_TITLE_MAX_CHARS,
    DurationPreset,
    HostRole,
    PodcastActSchema,
    PodcastHostSchema,
    PodcastScriptSchema,
    PodcastTurnSchema,
)
from app.services.epub_text import ExtractedFullBookText
from app.services.sarvam import (
    FULL_BOOK_CHUNK_SYSTEM_PROMPT,
    SarvamClient,
    SarvamServiceError,
    _run_ordered_tasks,
    split_text_into_chunks,
)

logger = logging.getLogger(__name__)

_FENCE_BLOCK_RE = re.compile(r"```[^\r\n]*\r?\n?(.*?)\r?\n?```", re.DOTALL)
_ZERO_WIDTH_CHARS = "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff"
# Maximum bounded outline regenerations after the initial attempt.
MAX_OUTLINE_CORRECTION_ATTEMPTS = 2
# Generous output budget for the small outline payload; the previous 2048 cap
# could truncate a verbose response before the closing JSON brace.
OUTLINE_MAX_TOKENS = 4096
_SAFE_EXCERPT_LIMIT = 300
# Maximum targeted single-act shortening/expansion calls when total script
# length falls outside a preset's character bounds.
MAX_LENGTH_CORRECTION_ATTEMPTS = 2
# Maximum bounded outline corrections when one or more act summaries exceed the
# schema limit. Corrections rewrite summaries only and never regenerate dialogue.
MAX_SUMMARY_CORRECTION_ATTEMPTS = 2
# Maximum bounded act-dialogue regenerations after the initial attempt. Each
# correction retries only the failed act; already-valid acts are never re-requested.
MAX_DIALOGUE_CORRECTION_ATTEMPTS = 2
# Per-act output cap before a repair attempt may raise it toward the client ceiling.
DIALOGUE_MAX_TOKENS = 4096

# Prompt target for act summaries: comfortably below the 1000-char schema limit.
ACT_SUMMARY_SAFE_MAX_CHARS = ACT_SUMMARY_MAX_CHARS - 100
# Prompt target for act titles; the hard schema limit remains 255.
ACT_TITLE_SAFE_MAX_CHARS = 120

# Script range checks by language code (mirrors languages.py Unicode blocks).
_EXPECTED_SCRIPT_RANGES: dict[str, tuple[int, int]] = {
    "hi-IN": (0x0900, 0x097F),
    "mr-IN": (0x0900, 0x097F),
    "bn-IN": (0x0980, 0x09FF),
    "pa-IN": (0x0A00, 0x0A7F),
    "gu-IN": (0x0A80, 0x0AFF),
    "od-IN": (0x0B00, 0x0B7F),
    "ta-IN": (0x0B80, 0x0BFF),
    "te-IN": (0x0C00, 0x0C7F),
    "kn-IN": (0x0C80, 0x0CFF),
    "ml-IN": (0x0D00, 0x0D7F),
}

# PROVISIONAL approximate spoken characters per minute for duration estimation
# and coarse length guards only. These are uncalibrated heuristics pending real
# Bulbul v4 Flash synthesized MP3 measurements in Phase 11.3; never expose
# estimated duration as actual audio duration (PodcastEpisode.duration_seconds).
_ESTIMATED_CHARS_PER_MINUTE: dict[str, float] = {
    "en-IN": 820.0,
    "hi-IN": 640.0,
    "bn-IN": 610.0,
    "gu-IN": 610.0,
    "kn-IN": 580.0,
    "ml-IN": 560.0,
    "mr-IN": 630.0,
    "od-IN": 600.0,
    "pa-IN": 620.0,
    "ta-IN": 560.0,
    "te-IN": 580.0,
}


class PodcastScriptError(Exception):
    """Base error for podcast script eligibility, generation, or validation failures."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class PodcastEligibilityError(PodcastScriptError):
    """Raised when ownership or 100% reading completion checks fail."""


class PodcastScriptValidationError(PodcastScriptError):
    """Raised when LLM output cannot be parsed or fails structural/quality validation."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=422)


@dataclass(frozen=True)
class DurationPresetSpec:
    preset: DurationPreset
    label: str
    target_minutes_min: int
    target_minutes_max: int
    act_count: int
    turns_per_act_min: int
    turns_per_act_max: int
    min_total_turns: int
    max_total_turns: int
    # Language-neutral minimum & maximum ratio against estimated chars/min
    # (converted to exact chars per language via spec helper methods).
    min_target_minutes_guard: float
    max_target_minutes_guard: float
    depth_guidance: str
    act_blueprints: tuple[str, ...]


DURATION_PRESETS: dict[DurationPreset, DurationPresetSpec] = {
    "short": DurationPresetSpec(
        preset="short",
        label="5–8 min",
        target_minutes_min=5,
        target_minutes_max=8,
        act_count=2,
        turns_per_act_min=6,
        turns_per_act_max=8,
        min_total_turns=8,
        max_total_turns=20,
        min_target_minutes_guard=3.5,
        max_target_minutes_guard=10.0,
        depth_guidance=(
            "Tight, lively literary conversation. Focus on the central premise, "
            "one defining conflict or relationship, the ending's emotional punch, "
            "and one memorable takeaway."
        ),
        act_blueprints=(
            "Opening hook, premise, and central tension",
            "Key turning point, ending, and final takeaway",
        ),
    ),
    "medium": DurationPresetSpec(
        preset="medium",
        label="10–15 min",
        target_minutes_min=10,
        target_minutes_max=15,
        act_count=3,
        turns_per_act_min=8,
        turns_per_act_max=10,
        min_total_turns=18,
        max_total_turns=36,
        min_target_minutes_guard=7.5,
        max_target_minutes_guard=18.0,
        depth_guidance=(
            "Balanced deep-dive conversation. Explore character motivations, "
            "key turning points, differing interpretations between the two hosts, "
            "recurring motifs/symbolism, and how the ending lands."
        ),
        act_blueprints=(
            "World, opening hook, and initial character dynamics",
            "Major turning points, motivations, and conflicting interpretations",
            "Climax, ending, central themes, and lasting impression",
        ),
    ),
    "long": DurationPresetSpec(
        preset="long",
        label="20–30 min",
        target_minutes_min=20,
        target_minutes_max=30,
        act_count=5,
        turns_per_act_min=8,
        turns_per_act_max=11,
        min_total_turns=34,
        max_total_turns=65,
        min_target_minutes_guard=15.0,
        max_target_minutes_guard=35.0,
        depth_guidance=(
            "Rich, unhurried literary deep dive. Unpack early vs. late character "
            "transformations, subplots, symbolism, narrative craft, moral ambiguities, "
            "alternate readings, respectful host disagreements, and why the book lingers."
        ),
        act_blueprints=(
            "Opening hook, setting, tone, and early expectations",
            "Character web, hidden motivations, and rising stakes",
            "Midpoint reversals, moral dilemmas, and key relationships",
            "Climax, twists, and how the ending resolves the arc",
            "Themes, symbolism, literary craft, critique, and legacy",
        ),
    ),
}


def get_duration_preset_spec(preset: str) -> DurationPresetSpec:
    normalized = (preset or "").strip().lower()
    if normalized not in DURATION_PRESETS:
        valid = ", ".join(DURATION_PRESETS.keys())
        raise PodcastScriptValidationError(
            f"Invalid duration preset '{preset}'. Expected one of: {valid}."
        )
    return DURATION_PRESETS[normalized]  # type: ignore[index]


def get_target_char_bounds(
    preset_spec: DurationPresetSpec,
    language_code: str,
) -> tuple[int, int]:
    """Return `(min_chars, max_chars)` adjusted for the target language's script density."""
    cpm = _ESTIMATED_CHARS_PER_MINUTE.get(language_code, 640.0)
    return (
        int(round(cpm * preset_spec.min_target_minutes_guard)),
        int(round(cpm * preset_spec.max_target_minutes_guard)),
    )


def get_target_chars_per_act(
    preset_spec: DurationPresetSpec,
    language_code: str,
) -> tuple[int, int]:
    """Return prompt target `(low_chars, high_chars)` for a single act."""
    cpm = _ESTIMATED_CHARS_PER_MINUTE.get(language_code, 640.0)
    low = int(round((cpm * preset_spec.target_minutes_min) / preset_spec.act_count))
    high = int(round((cpm * preset_spec.target_minutes_max) / preset_spec.act_count))
    return low, high


def estimate_duration_seconds(total_chars: int, language_code: str) -> float:
    """Return a PROVISIONAL runtime estimate from character count.

    Distinct from actual synthesized audio duration stored on
    `PodcastEpisode.duration_seconds`; calibrate in Phase 11.3 using real MP3 output.
    """
    cpm = _ESTIMATED_CHARS_PER_MINUTE.get(language_code, 640.0)
    if total_chars <= 0 or cpm <= 0:
        return 0.0
    return round((total_chars / cpm) * 60.0, 1)


def _normalize_llm_json_text(raw_text: str) -> str:
    text = (raw_text or "").replace("\ufeff", "")
    text = "".join(char for char in text if char not in _ZERO_WIDTH_CHARS)
    return text.strip()


def _safe_json_loads(candidate: str) -> object:
    try:
        return json.loads(candidate)
    except (TypeError, ValueError):
        return None


def _iter_top_level_container_spans(
    text: str,
    open_char: str,
    close_char: str,
) -> list[tuple[int, int]]:
    """Return spans of balanced top-level containers, ignoring nested ones."""
    spans: list[tuple[int, int]] = []
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for idx, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == open_char:
            if depth == 0:
                start = idx
            depth += 1
        elif char == close_char:
            if depth > 0:
                depth -= 1
                if depth == 0 and start != -1:
                    spans.append((start, idx + 1))
                    start = -1
    return spans


def _safe_response_excerpt(raw_text: str, limit: int = _SAFE_EXCERPT_LIMIT) -> str:
    collapsed = " ".join((raw_text or "").split())
    if len(collapsed) > limit:
        return f"{collapsed[:limit]}..."
    return collapsed


def _extract_json_object(
    raw_text: str,
    *,
    context_label: str,
    validator: Any | None = None,
) -> dict[str, Any]:
    """Parse a JSON object from LLM text.

    Accepts raw JSON, surrounding whitespace/prose, and Markdown fenced blocks.
    Only complete, syntactically valid JSON objects are returned. A valid JSON
    non-object (e.g. an array) is rejected rather than unwrapped, and truncated
    output is never repaired by blindly slicing braces.
    """

    def accepts(value: object) -> bool:
        return isinstance(value, dict) and (validator is None or validator(value))

    cleaned = _normalize_llm_json_text(raw_text)
    if not cleaned:
        raise PodcastScriptValidationError(
            f"Empty LLM response while generating {context_label}."
        )

    whole = _safe_json_loads(cleaned)
    if accepts(whole):
        return whole  # type: ignore[return-value]

    block_errors: list[str] = []
    for block in _FENCE_BLOCK_RE.findall(cleaned):
        value = _safe_json_loads(block.strip())
        if accepts(value):
            return value  # type: ignore[return-value]
        if isinstance(value, dict):
            block_errors.append("fenced JSON object did not match the expected schema")
        elif value is not None:
            block_errors.append("fenced block is not a JSON object")

    candidate_errors: list[str] = []
    for start, end in _iter_top_level_container_spans(cleaned, "{", "}"):
        value = _safe_json_loads(cleaned[start:end])
        if accepts(value):
            return value  # type: ignore[return-value]
        if isinstance(value, dict):
            candidate_errors.append("JSON object did not match the expected schema")

    if whole is not None and not isinstance(whole, dict):
        raise PodcastScriptValidationError(
            f"Malformed JSON returned while generating {context_label}: "
            f"expected a JSON object, got {type(whole).__name__}."
        )
    if block_errors and not candidate_errors:
        raise PodcastScriptValidationError(
            f"Malformed JSON returned while generating {context_label}: "
            f"{block_errors[0]}."
        )
    if candidate_errors:
        raise PodcastScriptValidationError(
            f"Malformed JSON returned while generating {context_label}: "
            f"{candidate_errors[0]}."
        )
    logger.warning(
        "LLM JSON extraction failed (context=%s, chars=%d, fenced_blocks=%d, "
        "top_level_objects=%d, excerpt=%r)",
        context_label,
        len(cleaned),
        len(_FENCE_BLOCK_RE.findall(cleaned)),
        len(_iter_top_level_container_spans(cleaned, "{", "}")),
        _safe_response_excerpt(cleaned),
    )
    raise PodcastScriptValidationError(
        f"Malformed JSON returned while generating {context_label}: "
        "no complete JSON object found (response may be truncated)."
    )


def _extract_json_array(raw_text: str, *, context_label: str) -> list[Any] | None:
    """Extract a complete JSON array, tolerating fences and surrounding prose."""
    cleaned = _normalize_llm_json_text(raw_text)
    if not cleaned:
        return None
    whole = _safe_json_loads(cleaned)
    if isinstance(whole, list):
        return whole
    for block in _FENCE_BLOCK_RE.findall(cleaned):
        value = _safe_json_loads(block.strip())
        if isinstance(value, list):
            return value
    for start, end in _iter_top_level_container_spans(cleaned, "[", "]"):
        value = _safe_json_loads(cleaned[start:end])
        if isinstance(value, list):
            return value
    return None


def _clean_str(value: object) -> str:
    if isinstance(value, str):
        return " ".join(value.split()).strip()
    return ""


def _script_ratio(text: str, language_code: str) -> float:
    """Return fraction of script/Latin letter chars belonging to `language_code`."""
    expected_range = _EXPECTED_SCRIPT_RANGES.get(language_code)
    if expected_range is None:
        latin = sum(1 for ch in text if ("A" <= ch <= "Z") or ("a" <= ch <= "z"))
        indic = sum(1 for ch in text if 0x0900 <= ord(ch) <= 0x0D7F)
        total = latin + indic
        return (latin / total) if total else 0.0

    start, end = expected_range
    target = sum(1 for ch in text if start <= ord(ch) <= end)
    latin = sum(1 for ch in text if ("A" <= ch <= "Z") or ("a" <= ch <= "z"))
    total = target + latin
    return (target / total) if total else 0.0


def assert_podcast_eligible(
    db: Session,
    *,
    book_id: UUID,
    owner_id: UUID,
    settings: Settings,
) -> tuple[Book, ReadingProgress]:
    """Verify book ownership and exact podcast completion threshold (default 100%).

    Never weakens or modifies `book_completion_threshold_percent` (98% recaps/chat).
    """
    book = db.get(Book, book_id)
    if book is None or book.owner_id != owner_id:
        raise PodcastEligibilityError("Book not found.", status_code=404)

    progress = db.scalar(
        select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    )
    threshold = settings.podcast_completion_threshold_percent
    if progress is None or not progress.cfi.strip():
        raise PodcastEligibilityError(
            "Complete the book (100%) before generating a podcast episode.",
            status_code=409,
        )
    if progress.progress_percent < threshold:
        raise PodcastEligibilityError(
            f"Podcast Studio requires {threshold:.0f}% reading completion "
            f"(currently at {progress.progress_percent:.1f}%).",
            status_code=409,
        )
    return book, progress


def _extract_book_text_str(raw: str | ExtractedFullBookText) -> str:
    """Normalize plain text or ExtractedFullBookText to a validated string."""
    if isinstance(raw, ExtractedFullBookText):
        candidate = raw.text
    elif isinstance(raw, str):
        candidate = raw
    else:
        raise PodcastScriptValidationError(
            "Invalid extracted book content; expected readable text."
        )
    if not isinstance(candidate, str) or not candidate.strip():
        raise PodcastScriptValidationError("No readable text found in this book.")
    return candidate


def generate_book_brief(
    sarvam_client: SarvamClient,
    *,
    text: str | ExtractedFullBookText,
    title: str,
    author: str | None = None,
    response_language: str = "en-IN",
) -> str:
    """Summarize full-book text into ordered, grounded podcast source notes."""
    source_text = _extract_book_text_str(text)
    chunks = split_text_into_chunks(source_text, sarvam_client.chunk_char_limit)
    if not chunks:
        raise PodcastScriptValidationError("No readable text found in this book.")

    if len(chunks) > sarvam_client.full_book_max_chunks:
        raise PodcastScriptValidationError(
            f"Book exceeds chunk limit ({len(chunks)} needed, max {sarvam_client.full_book_max_chunks})."
        )

    spec = get_language_spec(response_language)
    lang_directive = build_response_language_instruction(spec.code)
    author_line = f"\nAuthor: {author}" if author else ""
    metadata_header = f"Book Title: {title}{author_line}"

    if len(chunks) == 1:
        return chunks[0]

    chunk_prompt = f"{FULL_BOOK_CHUNK_SYSTEM_PROMPT}\n\n{lang_directive}"
    total_chunks = len(chunks)

    def summarize_chunk(zero_index: int) -> str:
        index = zero_index + 1
        user_content = (
            f"{metadata_header}\n"
            f"Section: {index} of {total_chunks}\n\n"
            "<book_excerpt>\n"
            f"{chunks[zero_index]}\n"
            "</book_excerpt>\n\n"
            "Extract key plot events, character arcs, relationships, symbols/motifs, "
            "and ending details strictly present in this section."
        )
        summary = sarvam_client.run_text_completion(
            system_prompt=chunk_prompt,
            user_content=user_content,
            max_tokens=sarvam_client.chunk_max_tokens,
        )
        return f"Section {index}: {summary}"

    summaries = _run_ordered_tasks(
        total_chunks,
        summarize_chunk,
        max_concurrency=sarvam_client.llm_max_concurrency,
    )

    combined = "\n\n".join(summaries)
    reduction_guard = 0
    while len(combined) > sarvam_client.chunk_char_limit and reduction_guard < 4:
        reduction_guard += 1
        groups = split_text_into_chunks(combined, sarvam_client.chunk_char_limit)
        if len(groups) <= 1:
            break
        total_groups = len(groups)

        def condense_group(zero_index: int) -> str:
            idx = zero_index + 1
            user_content = (
                f"{metadata_header}\n"
                f"Summary Group: {idx} of {total_groups}\n\n"
                "<section_summaries>\n"
                f"{groups[zero_index]}\n"
                "</section_summaries>\n\n"
                "Condense these ordered notes without losing major twists, character motivations, "
                "recurring symbols, or ending details."
            )
            return sarvam_client.run_text_completion(
                system_prompt=chunk_prompt,
                user_content=user_content,
                max_tokens=sarvam_client.chunk_max_tokens,
            )

        next_summaries = _run_ordered_tasks(
            total_groups,
            condense_group,
            max_concurrency=sarvam_client.llm_max_concurrency,
        )
        combined = "\n\n".join(next_summaries)

    return combined


@dataclass(frozen=True)
class EpisodeOutlineAct:
    act_index: int
    title: str
    summary: str


@dataclass(frozen=True)
class EpisodeOutline:
    title: str
    description: str
    acts: list[EpisodeOutlineAct]


def _parse_outline_json(
    raw_text: str,
    preset_spec: DurationPresetSpec,
    *,
    context_label: str = "episode outline",
) -> EpisodeOutline:
    cleaned = _normalize_llm_json_text(raw_text)
    if not cleaned:
        raise PodcastScriptValidationError(
            f"Empty LLM response while generating {context_label}."
        )

    schema_errors: list[str] = []

    def consider(candidate: object) -> EpisodeOutline | None:
        if not isinstance(candidate, dict):
            schema_errors.append(f"expected a JSON object, got {type(candidate).__name__}")
            return None
        try:
            return _validate_outline_payload(candidate, preset_spec)
        except PodcastScriptValidationError as exc:
            schema_errors.append(str(exc))
            return None

    try:
        whole = json.loads(cleaned)
        whole_is_json = True
    except (TypeError, ValueError):
        whole = None
        whole_is_json = False

    if whole_is_json:
        # Valid JSON with the wrong shape: do not unwrap nested objects.
        outline = consider(whole)
        if outline is not None:
            return outline
        raise PodcastScriptValidationError(
            f"Malformed JSON returned while generating {context_label}: {schema_errors[0]}"
        )

    for block in _FENCE_BLOCK_RE.findall(cleaned):
        outline = consider(_safe_json_loads(block.strip()))
        if outline is not None:
            return outline

    for start, end in _iter_top_level_container_spans(cleaned, "{", "}"):
        outline = consider(_safe_json_loads(cleaned[start:end]))
        if outline is not None:
            return outline

    if schema_errors:
        raise PodcastScriptValidationError(
            f"Malformed JSON returned while generating {context_label}: {schema_errors[0]}"
        )
    logger.warning(
        "LLM JSON extraction failed (context=%s, chars=%d, fenced_blocks=%d, "
        "top_level_objects=%d, excerpt=%r)",
        context_label,
        len(cleaned),
        len(_FENCE_BLOCK_RE.findall(cleaned)),
        len(_iter_top_level_container_spans(cleaned, "{", "}")),
        _safe_response_excerpt(cleaned),
    )
    raise PodcastScriptValidationError(
        f"Malformed JSON returned while generating {context_label}: "
        "no complete JSON object found (response may be truncated)."
    )


def _validate_outline_payload(
    parsed: dict[str, Any],
    preset_spec: DurationPresetSpec,
) -> EpisodeOutline:
    ep_title = _clean_str(parsed.get("title"))
    ep_desc = _clean_str(parsed.get("description"))
    if not ep_title or not ep_desc:
        raise PodcastScriptValidationError("Episode outline is missing title or description.")
    if len(ep_title) > 500:
        raise PodcastScriptValidationError(
            f"Episode outline title is {len(ep_title)} characters; the schema limit is 500."
        )
    if len(ep_desc) > 1500:
        raise PodcastScriptValidationError(
            f"Episode outline description is {len(ep_desc)} characters; "
            f"the schema limit is 1500."
        )

    raw_acts = parsed.get("acts")
    if not isinstance(raw_acts, list) or len(raw_acts) != preset_spec.act_count:
        raise PodcastScriptValidationError(
            f"Expected exactly {preset_spec.act_count} acts for '{preset_spec.preset}' preset, "
            f"got {len(raw_acts) if isinstance(raw_acts, list) else 0}."
        )

    acts: list[EpisodeOutlineAct] = []
    for idx, item in enumerate(raw_acts):
        if not isinstance(item, dict):
            raise PodcastScriptValidationError(f"Act {idx + 1} in outline is not an object.")
        raw_title = item.get("title")
        raw_summary = item.get("summary")
        if not isinstance(raw_title, str) or not isinstance(raw_summary, str):
            raise PodcastScriptValidationError(
                f"Act {idx + 1} in outline must have string 'title' and 'summary' values."
            )
        act_title = _clean_str(raw_title)
        act_summary = _clean_str(raw_summary)
        if not act_title or not act_summary:
            raise PodcastScriptValidationError(
                f"Act {idx + 1} in outline is missing title or summary."
            )
        acts.append(EpisodeOutlineAct(act_index=idx, title=act_title, summary=act_summary))

    return EpisodeOutline(title=ep_title, description=ep_desc, acts=acts)


def generate_episode_outline(
    sarvam_client: SarvamClient,
    *,
    book_brief: str,
    book_title: str,
    book_author: str | None,
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
    correction_feedback: str | None = None,
    max_tokens: int | None = None,
) -> EpisodeOutline:
    """Generate episode metadata and a preset-matched multi-act outline."""
    preset_spec = get_duration_preset_spec(duration_preset)
    spec = get_language_spec(language_code)
    lang_directive = build_response_language_instruction(spec.code)
    host_a, host_b = hosts
    min_total_chars, max_total_chars = get_target_char_bounds(preset_spec, spec.code)

    blueprint_lines = "\n".join(
        f"  {idx + 1}. {desc}" for idx, desc in enumerate(preset_spec.act_blueprints)
    )
    author_line = f"\nAuthor: {book_author}" if book_author else ""

    system_prompt = (
        "You are InkWhisper Podcast Studio's showrunner planning a full-book, spoiler-permitted "
        "two-host literary podcast episode for a reader who has FINISHED the book.\n"
        f"{lang_directive}\n"
        "Hosts:\n"
        f"- host_a ({host_a.name}, {PODCAST_HOST_A_ARCHETYPE}): {host_a.personality}\n"
        f"- host_b ({host_b.name}, {PODCAST_HOST_B_ARCHETYPE}): {host_b.personality}\n"
        "RULES:\n"
        "- Base everything strictly on <book_notes>. Never invent events, quotes, or characters.\n"
        "- Keep JSON keys strictly in English. Write all string VALUES naturally in the requested language.\n"
        f"- Produce EXACTLY {preset_spec.act_count} distinct acts with meaningful, evocative titles "
        f"of at most {ACT_TITLE_SAFE_MAX_CHARS} characters (hard limit {ACT_TITLE_MAX_CHARS}).\n"
        f"- The {min_total_chars}–{max_total_chars} spoken-character budget and the per-act "
        "targets apply to ACT DIALOGUE, not to summaries.\n"
        "- Act summaries are metadata, not dialogue: write 1-3 short sentences describing the "
        "specific beats and questions the hosts discuss. Each summary MUST be at most "
        f"{ACT_SUMMARY_SAFE_MAX_CHARS} characters (hard schema limit {ACT_SUMMARY_MAX_CHARS}); "
        "never exceed the hard limit and do not transcribe or summarize the full dialogue.\n"
        "- Return ONLY valid JSON with this exact shape:\n"
        "{\n"
        '  "title": "Compelling episode title",\n'
        '  "description": "1-2 sentence episode description.",\n'
        '  "acts": [\n'
        '    {"title": "Act title", "summary": "Specific beats and questions the hosts discuss."}\n'
        "  ]\n"
        "}"
    )
    if correction_feedback:
        system_prompt += (
            "\nCORRECTION ATTEMPT:\n"
            f"{correction_feedback}\n"
            "Return only the complete JSON object, with no prose and no Markdown fences."
        )
    user_content = (
        f"Book Title: {book_title}{author_line}\n"
        f"Duration Preset: {preset_spec.preset} ({preset_spec.label})\n"
        f"Total Episode Character Budget (all acts combined): {min_total_chars} to {max_total_chars} chars\n"
        f"Depth Guidance: {preset_spec.depth_guidance}\n"
        f"Suggested {preset_spec.act_count}-Act Arc:\n{blueprint_lines}\n\n"
        "<book_notes>\n"
        f"{book_brief}\n"
        "</book_notes>\n\n"
        "Return the episode outline JSON."
    )

    raw = sarvam_client.run_text_completion(
        system_prompt=system_prompt,
        user_content=user_content,
        max_tokens=max_tokens or min(sarvam_client.max_tokens, OUTLINE_MAX_TOKENS),
    )
    try:
        return _parse_outline_json(raw, preset_spec)
    except PodcastScriptValidationError:
        logger.warning(
            "Episode outline rejected (chars=%d, excerpt=%r)",
            len(raw),
            _safe_response_excerpt(raw),
        )
        raise


def _build_outline_correction_feedback(
    error: Exception,
    preset_spec: DurationPresetSpec,
) -> str:
    reason = " ".join((getattr(error, "message", None) or str(error)).split())[:500]
    return (
        f"The previous outline response could not be used: {reason}\n"
        "Return ONLY one complete JSON object with this exact shape, with no prose, "
        "no Markdown code fences, no comments, and no trailing commas:\n"
        "{\n"
        '  "title": "Compelling episode title",\n'
        '  "description": "1-2 sentence episode description.",\n'
        '  "acts": [\n'
        '    {"title": "Act title", "summary": "Specific beats and questions the hosts discuss."}\n'
        "  ]\n"
        "}\n"
        f"Return exactly {preset_spec.act_count} acts. Close every brace and bracket. "
        f"Keep titles under {ACT_TITLE_SAFE_MAX_CHARS} characters and summaries under "
        f"{ACT_SUMMARY_SAFE_MAX_CHARS} characters. If the previous response was truncated, "
        "finish the complete JSON object rather than returning a fragment."
    )


def _next_outline_max_tokens(sarvam_client: SarvamClient, current: int | None) -> int:
    ceiling = sarvam_client.max_tokens
    base = OUTLINE_MAX_TOKENS if current is None else current
    return min(ceiling, max(base, base * 2))


def _generate_outline_with_repair(
    sarvam_client: SarvamClient,
    *,
    book_brief: str,
    book_title: str,
    book_author: str | None,
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
) -> EpisodeOutline:
    preset_spec = get_duration_preset_spec(duration_preset)
    feedback: str | None = None
    max_tokens: int | None = None
    last_error: Exception | None = None
    max_attempts = MAX_OUTLINE_CORRECTION_ATTEMPTS + 1

    for attempt in range(max_attempts):
        try:
            return generate_episode_outline(
                sarvam_client,
                book_brief=book_brief,
                book_title=book_title,
                book_author=book_author,
                duration_preset=duration_preset,
                language_code=language_code,
                hosts=hosts,
                correction_feedback=feedback,
                max_tokens=max_tokens,
            )
        except PodcastScriptValidationError as exc:
            last_error = exc
            if attempt + 1 >= max_attempts:
                break
            feedback = _build_outline_correction_feedback(exc, preset_spec)
            max_tokens = _next_outline_max_tokens(sarvam_client, max_tokens)
            logger.warning(
                "Outline regeneration required (attempt=%d/%d, reason=%s)",
                attempt + 1,
                max_attempts,
                (getattr(exc, "message", None) or str(exc))[:300],
            )
        except SarvamServiceError as exc:
            message = str(exc).lower()
            if not any(
                token in message
                for token in ("truncat", "empty completion", "output token limit")
            ):
                raise
            last_error = exc
            if attempt + 1 >= max_attempts:
                break
            feedback = _build_outline_correction_feedback(exc, preset_spec)
            max_tokens = _next_outline_max_tokens(sarvam_client, max_tokens)
            logger.warning(
                "Outline regeneration required after truncation/empty response "
                "(attempt=%d/%d, next_max_tokens=%d)",
                attempt + 1,
                max_attempts,
                max_tokens,
            )

    assert last_error is not None
    raise last_error


def _outline_metadata_problems(outline: EpisodeOutline) -> list[str]:
    """Return schema-limit violations for LLM-generated act metadata.

    Act summaries and titles are descriptive metadata, so oversized values are a
    generation defect to correct upstream rather than content to truncate silently.
    """
    problems: list[str] = []
    for act in outline.acts:
        if len(act.summary) > ACT_SUMMARY_MAX_CHARS:
            problems.append(
                f"Act {act.act_index + 1} ('{act.title}') summary is {len(act.summary)} "
                f"characters; the schema limit is {ACT_SUMMARY_MAX_CHARS}."
            )
        if len(act.title) > ACT_TITLE_MAX_CHARS:
            problems.append(
                f"Act {act.act_index + 1} title is {len(act.title)} characters; "
                f"the schema limit is {ACT_TITLE_MAX_CHARS}."
            )
    return problems


def _correct_outline_metadata(
    sarvam_client: SarvamClient,
    *,
    outline: EpisodeOutline,
    book_brief: str,
    book_title: str,
    book_author: str | None,
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
) -> EpisodeOutline | None:
    """Run one bounded LLM correction that rewrites oversized summaries/titles.

    Act count, order, and all previously generated dialogue remain untouched.
    Returns None when the correction is malformed or still exceeds a schema limit
    so the caller can retry within its bounded budget or fail cleanly.
    """
    spec = get_language_spec(language_code)
    lang_directive = build_response_language_instruction(spec.code)
    host_a, host_b = hosts
    author_line = f"\nAuthor: {book_author}" if book_author else ""

    oversized_lines = "\n".join(
        f"Act {act.act_index + 1} — title {len(act.title)} chars, summary {len(act.summary)} chars:\n"
        f"Title: {act.title}\nSummary: {act.summary}\n"
        for act in outline.acts
        if len(act.title) > ACT_TITLE_MAX_CHARS or len(act.summary) > ACT_SUMMARY_MAX_CHARS
    )

    system_prompt = (
        "You are correcting act metadata for a two-host literary podcast outline.\n"
        f"{lang_directive}\n"
        "Hosts:\n"
        f"- host_a ({host_a.name}, {PODCAST_HOST_A_ARCHETYPE}): {host_a.personality}\n"
        f"- host_b ({host_b.name}, {PODCAST_HOST_B_ARCHETYPE}): {host_b.personality}\n"
        "TASK: Return corrected act summaries and, only when needed, shortened act titles. "
        "Keep the same number of acts and the same order. Summaries are metadata, not "
        "dialogue: 1-3 short sentences covering the specific beats and questions the hosts "
        "discuss. Do not transcribe dialogue or write full plot prose.\n"
        f"Each summary MUST be at most {ACT_SUMMARY_MAX_CHARS} characters (hard schema limit); "
        f"aim for at most {ACT_SUMMARY_SAFE_MAX_CHARS} characters.\n"
        f"Each title MUST be at most {ACT_TITLE_MAX_CHARS} characters (hard schema limit); "
        f"aim for at most {ACT_TITLE_SAFE_MAX_CHARS} characters. Keep existing titles unless "
        "one exceeds its hard limit.\n"
        "Return ONLY valid JSON with this exact shape:\n"
        '{"summaries": ["Act 1 summary", "Act 2 summary"], "titles": ["Act 1 title", "Act 2 title"]}\n'
        "`titles` is optional; if omitted, keep the original titles."
    )

    user_content = (
        f"Episode Title: {outline.title}\n"
        f"Book Title: {book_title}{author_line}\n"
        f"Duration Preset: {duration_preset}\n"
        f"Language: {language_code}\n"
        f"HARD LIMIT: {ACT_SUMMARY_MAX_CHARS} characters per summary. "
        f"SAFE TARGET: {ACT_SUMMARY_SAFE_MAX_CHARS} characters.\n\n"
        "<oversized_summaries>\n"
        f"{oversized_lines}\n"
        "</oversized_summaries>\n\n"
        "<outline_acts>\n"
        f"{json.dumps([{'title': act.title, 'summary': act.summary} for act in outline.acts], ensure_ascii=False, indent=2)}\n"
        "</outline_acts>\n\n"
        "<book_notes>\n"
        f"{book_brief}\n"
        "</book_notes>\n\n"
        "Return the corrected summaries JSON now."
    )

    raw = sarvam_client.run_text_completion(
        system_prompt=system_prompt,
        user_content=user_content,
        max_tokens=min(sarvam_client.max_tokens, 2048),
    )
    try:
        parsed = _extract_json_object(raw, context_label="corrected act summaries")
    except PodcastScriptValidationError:
        # Also accept a bare JSON array of summaries, which some clients emit.
        decoded_list = _extract_json_array(raw, context_label="corrected act summaries")
        if decoded_list is None:
            return None
        parsed = {"summaries": decoded_list}

    corrected: list[str] | None = None
    corrected_titles: list[str] | None = None
    raw_summaries = parsed.get("summaries")
    if isinstance(raw_summaries, list):
        corrected = [_clean_str(item) for item in raw_summaries]
        raw_titles = parsed.get("titles")
        if isinstance(raw_titles, list):
            corrected_titles = [_clean_str(item) for item in raw_titles]
    else:
        raw_acts = parsed.get("acts")
        if isinstance(raw_acts, list):
            corrected = []
            extracted_titles: list[str] = []
            titles_complete = True
            for item in raw_acts:
                if not isinstance(item, dict):
                    corrected = None
                    break
                summary = _clean_str(item.get("summary"))
                if not summary:
                    corrected = None
                    break
                corrected.append(summary)
                item_title = item.get("title")
                if isinstance(item_title, str) and item_title.strip():
                    extracted_titles.append(_clean_str(item_title))
                else:
                    titles_complete = False
                    extracted_titles.append("")
            if corrected is not None and titles_complete:
                corrected_titles = extracted_titles

    if corrected is None or len(corrected) != len(outline.acts):
        return None
    if any(not summary for summary in corrected):
        return None
    if corrected_titles is not None:
        if len(corrected_titles) != len(outline.acts) or any(
            not title for title in corrected_titles
        ):
            return None
        for act, title in zip(outline.acts, corrected_titles, strict=True):
            if len(title) > ACT_TITLE_MAX_CHARS:
                return None

    for act, summary in zip(outline.acts, corrected, strict=True):
        if len(summary) > ACT_SUMMARY_MAX_CHARS:
            return None

    return EpisodeOutline(
        title=outline.title,
        description=outline.description,
        acts=[
            EpisodeOutlineAct(
                act_index=act.act_index,
                title=(
                    corrected_titles[idx]
                    if corrected_titles is not None
                    else act.title
                ),
                summary=summary,
            )
            for idx, (act, summary) in enumerate(zip(outline.acts, corrected, strict=True))
        ],
    )


def _iter_balanced_object_spans(text: str) -> list[tuple[int, int]]:
    """Return every balanced ``{...}`` span, outermost-first, including nested objects.

    Unlike top-level-only scanning, this recovers a complete JSON object when prose
    (or an illustrative snippet) contains an unmatched brace before the real payload.
    """
    stack: list[tuple[int, int]] = []
    spans: list[tuple[int, int]] = []
    in_string = False
    escaped = False
    for idx, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            stack.append((idx, idx))
        elif char == "}" and stack:
            start, _ = stack.pop()
            spans.append((start, idx + 1))
    spans.sort(key=lambda span: (span[0], -(span[1] - span[0])))
    return spans


def _parse_act_turns_value(
    parsed: dict[str, Any],
    *,
    act_index: int,
    act_title: str,
) -> list[dict[str, str | None]]:
    turns = parsed.get("turns")
    if not isinstance(turns, list) or not turns:
        raise PodcastScriptValidationError(
            f"Act {act_index + 1} ('{act_title}') returned no dialogue turns."
        )

    cleaned_turns: list[dict[str, str | None]] = []
    for t_idx, item in enumerate(turns):
        if not isinstance(item, dict):
            raise PodcastScriptValidationError(
                f"Turn {t_idx + 1} in act {act_index + 1} is not an object."
            )
        role = _clean_str(item.get("host")).lower()
        if role not in ("host_a", "host_b"):
            raise PodcastScriptValidationError(
                f"Invalid host role '{role}' in act {act_index + 1} turn {t_idx + 1}."
            )
        dialogue_text = _clean_str(item.get("text"))
        if not dialogue_text:
            raise PodcastScriptValidationError(
                f"Empty dialogue text in act {act_index + 1} turn {t_idx + 1}."
            )
        delivery_raw = item.get("delivery")
        delivery = _clean_str(delivery_raw)[:120] if isinstance(delivery_raw, str) else None
        cleaned_turns.append(
            {
                "host": role,
                "text": dialogue_text,
                "delivery": delivery or None,
            }
        )
    return cleaned_turns


def _parse_act_turns_json(
    raw: str,
    *,
    act_index: int,
    act_title: str,
) -> list[dict[str, str | None]]:
    """Parse and validate a single act's JSON ``turns`` array.

    The standard extractor is tried first. If it fails (for example because prose
    before the payload contributed an unmatched brace), every balanced object span
    is retried and the first one that fully validates is used. Partial or
    syntactically incomplete payloads are never sliced or repaired into turns.
    """
    context_label = f"act {act_index + 1} dialogue"
    try:
        parsed = _extract_json_object(raw, context_label=context_label)
    except PodcastScriptValidationError as exc:
        original_error = exc
        cleaned = _normalize_llm_json_text(raw)
        for start, end in _iter_balanced_object_spans(cleaned):
            candidate = _safe_json_loads(cleaned[start:end])
            if not isinstance(candidate, dict):
                continue
            try:
                return _parse_act_turns_value(
                    candidate,
                    act_index=act_index,
                    act_title=act_title,
                )
            except PodcastScriptValidationError:
                continue
            logger.debug(
                "Recovered act dialogue from a nested JSON object span "
                "(act_index=%d, span_chars=%d).",
                act_index,
                end - start,
            )
        raise original_error
    return _parse_act_turns_value(parsed, act_index=act_index, act_title=act_title)


class _DialogueAttemptError(PodcastScriptValidationError):
    """A single act-dialogue attempt that failed, carrying the raw response."""

    def __init__(self, message: str, raw: str) -> None:
        super().__init__(message)
        self.raw = raw


def _json_container_depth(text: str) -> int:
    """Return the net open brace/bracket depth, ignoring string contents."""
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth = max(0, depth - 1)
    return depth


def _has_complete_json_value(text: str) -> bool:
    """Return whether any complete JSON object/array exists in the response."""
    if _safe_json_loads(text) is not None:
        return True
    for block in _FENCE_BLOCK_RE.findall(text):
        if _safe_json_loads(block.strip()) is not None:
            return True
    for open_char, close_char in (("{", "}"), ("[", "]")):
        for start, end in _iter_top_level_container_spans(text, open_char, close_char):
            if _safe_json_loads(text[start:end]) is not None:
                return True
    return False


def _classify_dialogue_response(raw: str) -> tuple[bool, str]:
    """Classify a failed dialogue response as truncated/incomplete vs invalid.

    Returns ``(truncated_like, reason)``. Only genuinely unclosed containers or a
    response that ends mid-structure are treated as truncation; a balanced but
    syntactically invalid payload is reported separately so token growth is not
    used as a substitute for a formatting correction.
    """
    cleaned = _normalize_llm_json_text(raw)
    if not cleaned:
        return True, "empty response"
    if _json_container_depth(cleaned) > 0:
        return True, "unclosed JSON container(s)"
    if _has_complete_json_value(cleaned):
        return False, "complete JSON value present but rejected by schema validation"
    if cleaned.rstrip().endswith(("}", "]")):
        return False, "balanced response with no parsable JSON value (invalid JSON syntax)"
    return True, "response does not end with a closing brace/bracket"


def _next_dialogue_max_tokens(
    sarvam_client: SarvamClient,
    current: int | None,
    *,
    truncated_like: bool,
) -> int:
    """Raise the act token allowance on truncation, capped by the client ceiling."""
    ceiling = sarvam_client.max_tokens
    base = min(ceiling, DIALOGUE_MAX_TOKENS)
    if current is not None:
        base = current
    if not truncated_like:
        return base
    return min(ceiling, max(base, base * 2))


def _build_act_dialogue_correction_feedback(
    error: Exception,
    *,
    act: EpisodeOutlineAct,
    outline: EpisodeOutline,
    duration_preset: DurationPreset,
    language_code: str,
    chars_used_so_far: int,
    truncated_like: bool,
) -> str:
    preset_spec = get_duration_preset_spec(duration_preset)
    (
        min_total,
        max_total,
        remaining_min,
        remaining_max,
        act_low,
        act_cap,
    ) = _compute_act_budget(
        preset_spec=preset_spec,
        language_code=language_code,
        act_index=act.act_index,
        total_acts=len(outline.acts),
        chars_used_so_far=chars_used_so_far,
    )
    reason_text = " ".join((getattr(error, "message", None) or str(error)).split())[:500]
    truncation_note = (
        "The previous response appears to have been truncated or left unclosed; "
        "finish the complete JSON object instead of returning a fragment."
        if truncated_like
        else "The previous response was complete JSON but failed dialogue validation."
    )
    return (
        f"The previous act {act.act_index + 1} response could not be used: {reason_text}\n"
        f"{truncation_note}\n"
        "Return ONLY one complete JSON object for this act with this exact shape:\n"
        "{\n"
        '  "turns": [\n'
        '    {"host": "host_a", "text": "Spoken dialogue turn.", "delivery": "warm, reflective"}\n'
        "  ]\n"
        "}\n"
        "Requirements:\n"
        f"- Act {act.act_index + 1} of {len(outline.acts)}: \"{act.title}\". "
        f"Focus: {act.summary}\n"
        "- Write natural spoken dialogue for BOTH hosts; host_a and host_b must both appear.\n"
        f"- Target {preset_spec.turns_per_act_min}-{preset_spec.turns_per_act_max} turns for "
        f"this act, aiming for {act_low}-{act_cap} characters (do not exceed {act_cap}).\n"
        f"- Complete episode budget across all {len(outline.acts)} acts: {min_total}-{max_total} "
        f"characters; already used by prior acts: {chars_used_so_far}; "
        f"remaining: {remaining_min}-{remaining_max}.\n"
        "- Ground every claim strictly in <book_notes>; never invent plot events, names, or quotes.\n"
        "- Include every turn and do not stop early. If the previous response was truncated, "
        "finish the complete JSON object rather than returning a fragment.\n"
        "- No prose, no Markdown fences, no comments, no trailing commas; close every brace "
        "and bracket."
    )


def _log_dialogue_repair_exhausted(
    *,
    context_label: str,
    raw: str,
    max_tokens: int,
    truncated_like: bool,
    reason: str,
) -> None:
    logger.warning(
        "Act dialogue repair exhausted (context=%s, chars=%d, max_tokens=%d, "
        "truncated_like=%s, reason=%s, excerpt=%r)",
        context_label,
        len(raw),
        max_tokens,
        truncated_like,
        reason,
        _safe_response_excerpt(raw),
    )


def _act_dialogue_char_count(turns: list[dict[str, str | None]]) -> int:
    return len(" ".join((t.get("text") or "").strip() for t in turns))


def _compute_act_budget(
    *,
    preset_spec: DurationPresetSpec,
    language_code: str,
    act_index: int,
    total_acts: int,
    chars_used_so_far: int,
) -> tuple[int, int, int, int, int, int]:
    """Return `(min_total, max_total, remaining_min, remaining_max, act_low, act_cap)`."""
    min_total, max_total = get_target_char_bounds(preset_spec, language_code)
    target_low, target_high = get_target_chars_per_act(preset_spec, language_code)
    remaining_acts = max(1, total_acts - act_index)
    remaining_min = max(0, min_total - chars_used_so_far)
    remaining_max = max(0, max_total - chars_used_so_far)

    if remaining_acts == 1:
        # Final act must keep the whole episode inside [min_total, max_total].
        act_low = remaining_min
        act_cap = remaining_max
    else:
        # Leave fair budget for every remaining act so earlier acts never consume too much.
        fair_max_share = remaining_max // remaining_acts
        fair_min_share = max(0, remaining_min // remaining_acts)
        act_cap = min(target_high, fair_max_share)
        act_low = min(max(target_low, fair_min_share), act_cap)

    return min_total, max_total, remaining_min, remaining_max, act_low, act_cap


def generate_act_dialogue(
    sarvam_client: SarvamClient,
    *,
    book_brief: str,
    book_title: str,
    outline: EpisodeOutline,
    act: EpisodeOutlineAct,
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
    previous_act_tail: list[PodcastTurnSchema] | None = None,
    chars_used_so_far: int = 0,
    correction_feedback: str | None = None,
    max_tokens: int | None = None,
) -> list[dict[str, str | None]]:
    """Generate natural back-and-forth dialogue turns for a single act."""
    preset_spec = get_duration_preset_spec(duration_preset)
    spec = get_language_spec(language_code)
    lang_directive = build_response_language_instruction(spec.code)
    host_a, host_b = hosts
    (
        min_total,
        max_total,
        remaining_min,
        remaining_max,
        act_low,
        act_cap,
    ) = _compute_act_budget(
        preset_spec=preset_spec,
        language_code=spec.code,
        act_index=act.act_index,
        total_acts=len(outline.acts),
        chars_used_so_far=chars_used_so_far,
    )
    is_first = act.act_index == 0
    is_last = act.act_index == len(outline.acts) - 1

    flow_note = (
        "This is the OPENING act: welcome listeners briefly and hook them into the book."
        if is_first
        else (
            "This is the FINAL act: synthesize the ending, lingering themes, and close the episode warmly."
            if is_last
            else "This is a MIDDLE act: continue smoothly from the previous act without re-introducing the podcast or repeating greetings."
        )
    )

    prev_context = ""
    if previous_act_tail:
        tail_lines = "\n".join(
            f"{t.host_name} ({t.host}): {t.text}" for t in previous_act_tail[-2:]
        )
        prev_context = f"\n\n<previous_act_ending>\n{tail_lines}\n</previous_act_ending>"

    system_prompt = (
        "You are writing a natural, engaging, two-host literary podcast conversation.\n"
        f"{lang_directive}\n"
        "Hosts:\n"
        f"- host_a ({host_a.name}, {PODCAST_HOST_A_ARCHETYPE}): {host_a.personality}\n"
        f"- host_b ({host_b.name}, {PODCAST_HOST_B_ARCHETYPE}): {host_b.personality}\n"
        "STYLE & BUDGET RULES:\n"
        "- Make it sound like a REAL spoken conversation — NOT two hosts alternating blocks of summary.\n"
        "- Vary turn length naturally: quick reactions, follow-up questions, pushback, and thoughtful insights.\n"
        "- Write idiomatic spoken dialogue directly in the requested language (never translated-sounding prose).\n"
        "- Ground every claim in <book_notes>. Never invent plot events, names, or fake quotes.\n"
        "- Full spoilers are allowed because listeners have finished the book.\n"
        "- Strictly honor the character budget in the prompt: the episode budget covers ALL acts combined, "
        "not each act independently. Stay concise and do not exceed this act's upper character limit.\n"
        "- Keep JSON keys strictly in English. Return ONLY valid JSON with this shape:\n"
        "{\n"
        '  "turns": [\n'
        '    {"host": "host_a", "text": "Spoken dialogue turn.", "delivery": "warm, reflective"}\n'
        "  ]\n"
        "}\n"
        "Allowed `host` values: \"host_a\" or \"host_b\". `delivery` is optional."
    )
    if correction_feedback:
        system_prompt += (
            "\nCORRECTION ATTEMPT:\n"
            f"{correction_feedback}\n"
            "Return ONLY the complete JSON object for this act, with no prose and no "
            "Markdown fences. Close every brace and bracket, include every turn, and "
            "do not stop early."
        )

    user_content = (
        f"Episode Title: {outline.title}\n"
        f"Book Title: {book_title}\n"
        f"Act {act.act_index + 1} of {len(outline.acts)}: {act.title}\n"
        f"Act Focus: {act.summary}\n"
        f"Preset Depth: {preset_spec.depth_guidance}\n"
        f"COMPLETE EPISODE Character Budget (ALL {len(outline.acts)} acts COMBINED, not per act): "
        f"{min_total} to {max_total} spoken characters.\n"
        f"Characters already used by prior acts: {chars_used_so_far}.\n"
        f"Remaining episode budget: {remaining_min} to {remaining_max} spoken characters.\n"
        f"Target for THIS act ONLY: {preset_spec.turns_per_act_min} to {preset_spec.turns_per_act_max} turns, "
        f"aiming for {act_low} to {act_cap} spoken characters (DO NOT exceed {act_cap} characters for this act).\n"
        f"Flow: {flow_note}"
        f"{prev_context}\n\n"
        "<book_notes>\n"
        f"{book_brief}\n"
        "</book_notes>\n\n"
        "Generate the act dialogue JSON now."
    )

    raw = sarvam_client.run_text_completion(
        system_prompt=system_prompt,
        user_content=user_content,
        max_tokens=max_tokens or min(sarvam_client.max_tokens, DIALOGUE_MAX_TOKENS),
    )
    try:
        return _parse_act_turns_json(raw, act_index=act.act_index, act_title=act.title)
    except PodcastScriptValidationError as exc:
        raise _DialogueAttemptError(str(exc), raw) from exc


def _generate_act_dialogue_with_repair(
    sarvam_client: SarvamClient,
    *,
    book_brief: str,
    book_title: str,
    outline: EpisodeOutline,
    act: EpisodeOutlineAct,
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
    previous_act_tail: list[PodcastTurnSchema] | None = None,
    chars_used_so_far: int = 0,
) -> list[dict[str, str | None]]:
    """Generate one act with bounded, act-specific repair on malformed/truncated JSON.

    The initial attempt plus up to ``MAX_DIALOGUE_CORRECTION_ATTEMPTS`` corrections
    retry only this act. Already-valid acts are never regenerated. Token budgets
    increase only for genuinely truncated/empty responses and never exceed the
    Sarvam client's configured ceiling.
    """
    feedback: str | None = None
    max_tokens: int | None = None
    last_error: Exception | None = None
    last_raw = ""
    last_truncated = False
    last_reason = ""
    max_attempts = MAX_DIALOGUE_CORRECTION_ATTEMPTS + 1
    context_label = f"act {act.act_index + 1} dialogue"
    initial_max_tokens = min(sarvam_client.max_tokens, DIALOGUE_MAX_TOKENS)

    for attempt in range(max_attempts):
        try:
            return generate_act_dialogue(
                sarvam_client,
                book_brief=book_brief,
                book_title=book_title,
                outline=outline,
                act=act,
                duration_preset=duration_preset,
                language_code=language_code,
                hosts=hosts,
                previous_act_tail=previous_act_tail,
                chars_used_so_far=chars_used_so_far,
                correction_feedback=feedback,
                max_tokens=max_tokens,
            )
        except _DialogueAttemptError as exc:
            last_error = exc
            last_raw = exc.raw
            last_truncated, last_reason = _classify_dialogue_response(exc.raw)
            effective_max = max_tokens if max_tokens is not None else initial_max_tokens
            if attempt + 1 >= max_attempts:
                _log_dialogue_repair_exhausted(
                    context_label=context_label,
                    raw=last_raw,
                    max_tokens=effective_max,
                    truncated_like=last_truncated,
                    reason=last_reason,
                )
                break
            feedback = _build_act_dialogue_correction_feedback(
                exc,
                act=act,
                outline=outline,
                duration_preset=duration_preset,
                language_code=language_code,
                chars_used_so_far=chars_used_so_far,
                truncated_like=last_truncated,
            )
            max_tokens = _next_dialogue_max_tokens(
                sarvam_client, max_tokens, truncated_like=last_truncated
            )
            logger.warning(
                "Act dialogue regeneration required (attempt=%d/%d, act=%d, chars=%d, "
                "truncated_like=%s, reason=%s, next_max_tokens=%d)",
                attempt + 1,
                max_attempts,
                act.act_index + 1,
                len(last_raw),
                last_truncated,
                last_reason,
                max_tokens,
            )
        except SarvamServiceError as exc:
            message = str(exc).lower()
            if not any(
                token in message
                for token in ("truncat", "empty completion", "output token limit")
            ):
                raise
            last_error = exc
            last_truncated, last_reason = True, str(exc)
            effective_max = max_tokens if max_tokens is not None else initial_max_tokens
            if attempt + 1 >= max_attempts:
                _log_dialogue_repair_exhausted(
                    context_label=context_label,
                    raw="",
                    max_tokens=effective_max,
                    truncated_like=True,
                    reason=last_reason,
                )
                break
            feedback = _build_act_dialogue_correction_feedback(
                exc,
                act=act,
                outline=outline,
                duration_preset=duration_preset,
                language_code=language_code,
                chars_used_so_far=chars_used_so_far,
                truncated_like=True,
                reason=last_reason,
            )
            max_tokens = _next_dialogue_max_tokens(
                sarvam_client, max_tokens, truncated_like=True
            )
            logger.warning(
                "Act dialogue regeneration required after truncation/empty response "
                "(attempt=%d/%d, act=%d, next_max_tokens=%d)",
                attempt + 1,
                max_attempts,
                act.act_index + 1,
                max_tokens,
            )

    assert last_error is not None
    raise last_error


def adjust_act_dialogue_length(
    sarvam_client: SarvamClient,    *,
    book_brief: str,
    outline: EpisodeOutline,
    act: EpisodeOutlineAct,
    current_turns: list[dict[str, str | None]],
    direction: str,
    target_min_chars: int,
    target_max_chars: int,
    episode_min_chars: int,
    episode_max_chars: int,
    other_acts_chars: int,
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
    correction_feedback: str | None = None,
    max_tokens: int | None = None,
) -> list[dict[str, str | None]]:
    """Ask Sarvam to tighten or deepen one act without losing plot, themes, or banter."""
    preset_spec = get_duration_preset_spec(duration_preset)
    spec = get_language_spec(language_code)
    lang_directive = build_response_language_instruction(spec.code)
    host_a, host_b = hosts
    current_chars = _act_dialogue_char_count(current_turns)
    action_label = "SHORTEN" if direction == "shorten" else "EXPAND"
    instruction = (
        "Tighten phrasing and trim repetition while preserving ALL key plot events, themes, "
        "character analysis, natural two-host back-and-forth, and the act's arc. "
        "Do NOT delete the act or end abruptly."
        if direction == "shorten"
        else "Deepen the hosts' literary analysis, follow-up questions, and character/theme "
        "discussion strictly grounded in <book_notes>. Keep natural two-host banter without fluff."
    )

    system_prompt = (
        "You are editing one act of a two-host literary podcast script so the complete episode "
        "fits its exact duration character budget.\n"
        f"{lang_directive}\n"
        "Hosts:\n"
        f"- host_a ({host_a.name}, {PODCAST_HOST_A_ARCHETYPE}): {host_a.personality}\n"
        f"- host_b ({host_b.name}, {PODCAST_HOST_B_ARCHETYPE}): {host_b.personality}\n"
        f"TASK: {action_label} this act's dialogue.\n"
        f"{instruction}\n"
        "- Both host_a and host_b MUST keep speaking.\n"
        "- Keep JSON keys strictly in English. Return ONLY valid JSON:\n"
        '{"turns": [{"host": "host_a", "text": "Spoken dialogue turn.", "delivery": "warm"}]}'
    )
    if correction_feedback:
        system_prompt += (
            "\nCORRECTION ATTEMPT:\n"
            f"{correction_feedback}\n"
            "Return ONLY the complete adjusted JSON object, with no prose and no Markdown "
            "fences. Preserve every turn's host and the required length; close every brace "
            "and bracket and do not stop early."
        )

    user_content = (
        f"Episode Title: {outline.title} ({preset_spec.preset}, {preset_spec.label})\n"
        f"Act {act.act_index + 1} of {len(outline.acts)}: {act.title}\n"
        f"COMPLETE EPISODE Character Budget (all acts combined): {episode_min_chars} to {episode_max_chars} chars.\n"
        f"Other acts already total: {other_acts_chars} chars.\n"
        f"Current length of THIS act: {current_chars} chars.\n"
        f"REQUIRED new length for THIS act: strictly between {target_min_chars} and {target_max_chars} spoken chars.\n\n"
        "<current_act_turns>\n"
        f"{json.dumps({'turns': current_turns}, ensure_ascii=False)}\n"
        "</current_act_turns>\n\n"
        "<book_notes>\n"
        f"{book_brief}\n"
        "</book_notes>\n\n"
        "Return the adjusted act dialogue JSON now."
    )

    raw = sarvam_client.run_text_completion(
        system_prompt=system_prompt,
        user_content=user_content,
        max_tokens=max_tokens or min(sarvam_client.max_tokens, DIALOGUE_MAX_TOKENS),
    )
    try:
        return _parse_act_turns_json(raw, act_index=act.act_index, act_title=act.title)
    except PodcastScriptValidationError as exc:
        raise _DialogueAttemptError(str(exc), raw) from exc


def _build_adjust_correction_feedback(
    error: Exception,
    *,
    act: EpisodeOutlineAct,
    direction: str,
    current_turns: list[dict[str, str | None]],
    target_min_chars: int,
    target_max_chars: int,
    episode_min_chars: int,
    episode_max_chars: int,
    other_acts_chars: int,
    truncated_like: bool,
) -> str:
    reason_text = " ".join((getattr(error, "message", None) or str(error)).split())[:500]
    truncation_note = (
        "The previous response appears to have been truncated or left unclosed; "
        "finish the complete JSON object instead of returning a fragment."
        if truncated_like
        else "The previous response was complete JSON but failed dialogue validation."
    )
    return (
        f"The previous length-adjustment response for act {act.act_index + 1} could not be "
        f"used: {reason_text}\n"
        f"{truncation_note}\n"
        "Return ONLY one complete JSON object for this act with this exact shape:\n"
        '{"turns": [{"host": "host_a", "text": "Spoken dialogue turn.", "delivery": "warm"}]}\n'
        "Requirements:\n"
        f"- Adjust the same act ({act.title}) to the required length; do not change its scope.\n"
        f"- Direction: {direction.upper()}. Required length for this act: strictly between "
        f"{target_min_chars} and {target_max_chars} characters.\n"
        f"- Other acts already total: {other_acts_chars} characters; complete episode budget: "
        f"{episode_min_chars}-{episode_max_chars} characters.\n"
        f"- Current length of this act: {_act_dialogue_char_count(current_turns)} characters.\n"
        "- Keep both hosts speaking and preserve plot, themes, and natural two-host banter.\n"
        "- Do not delete the act or end abruptly. Include every turn and do not stop early.\n"
        "- If the previous response was truncated, finish the complete JSON object.\n"
        "- No prose, no Markdown fences, no comments, no trailing commas; close every brace "
        "and bracket."
    )


def _adjust_act_dialogue_with_repair(
    sarvam_client: SarvamClient,
    *,
    book_brief: str,
    outline: EpisodeOutline,
    act: EpisodeOutlineAct,
    current_turns: list[dict[str, str | None]],
    direction: str,
    target_min_chars: int,
    target_max_chars: int,
    episode_min_chars: int,
    episode_max_chars: int,
    other_acts_chars: int,
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
) -> list[dict[str, str | None]]:
    """Length-adjust one act with the same bounded repair guarantees."""
    feedback: str | None = None
    max_tokens: int | None = None
    last_error: Exception | None = None
    last_raw = ""
    last_truncated = False
    last_reason = ""
    max_attempts = MAX_DIALOGUE_CORRECTION_ATTEMPTS + 1
    context_label = f"act {act.act_index + 1} length adjustment"
    initial_max_tokens = min(sarvam_client.max_tokens, DIALOGUE_MAX_TOKENS)

    for attempt in range(max_attempts):
        try:
            return adjust_act_dialogue_length(
                sarvam_client,
                book_brief=book_brief,
                outline=outline,
                act=act,
                current_turns=current_turns,
                direction=direction,
                target_min_chars=target_min_chars,
                target_max_chars=target_max_chars,
                episode_min_chars=episode_min_chars,
                episode_max_chars=episode_max_chars,
                other_acts_chars=other_acts_chars,
                duration_preset=duration_preset,
                language_code=language_code,
                hosts=hosts,
                correction_feedback=feedback,
                max_tokens=max_tokens,
            )
        except _DialogueAttemptError as exc:
            last_error = exc
            last_raw = exc.raw
            last_truncated, last_reason = _classify_dialogue_response(exc.raw)
            effective_max = max_tokens if max_tokens is not None else initial_max_tokens
            if attempt + 1 >= max_attempts:
                _log_dialogue_repair_exhausted(
                    context_label=context_label,
                    raw=last_raw,
                    max_tokens=effective_max,
                    truncated_like=last_truncated,
                    reason=last_reason,
                )
                break
            feedback = _build_adjust_correction_feedback(
                exc,
                act=act,
                direction=direction,
                current_turns=current_turns,
                target_min_chars=target_min_chars,
                target_max_chars=target_max_chars,
                episode_min_chars=episode_min_chars,
                episode_max_chars=episode_max_chars,
                other_acts_chars=other_acts_chars,
                truncated_like=last_truncated,
            )
            max_tokens = _next_dialogue_max_tokens(
                sarvam_client, max_tokens, truncated_like=last_truncated
            )
            logger.warning(
                "Act length-adjustment regeneration required (attempt=%d/%d, act=%d, "
                "truncated_like=%s, reason=%s, next_max_tokens=%d)",
                attempt + 1,
                max_attempts,
                act.act_index + 1,
                last_truncated,
                last_reason,
                max_tokens,
            )
        except SarvamServiceError as exc:
            message = str(exc).lower()
            if not any(
                token in message
                for token in ("truncat", "empty completion", "output token limit")
            ):
                raise
            last_error = exc
            last_truncated, last_reason = True, str(exc)
            effective_max = max_tokens if max_tokens is not None else initial_max_tokens
            if attempt + 1 >= max_attempts:
                _log_dialogue_repair_exhausted(
                    context_label=context_label,
                    raw="",
                    max_tokens=effective_max,
                    truncated_like=True,
                    reason=last_reason,
                )
                break
            feedback = _build_adjust_correction_feedback(
                exc,
                act=act,
                direction=direction,
                current_turns=current_turns,
                target_min_chars=target_min_chars,
                target_max_chars=target_max_chars,
                episode_min_chars=episode_min_chars,
                episode_max_chars=episode_max_chars,
                other_acts_chars=other_acts_chars,
                truncated_like=True,
                reason=last_reason,
            )
            max_tokens = _next_dialogue_max_tokens(
                sarvam_client, max_tokens, truncated_like=True
            )
            logger.warning(
                "Act length-adjustment regeneration required after truncation/empty "
                "(attempt=%d/%d, act=%d, next_max_tokens=%d)",
                attempt + 1,
                max_attempts,
                act.act_index + 1,
                max_tokens,
            )

    assert last_error is not None
    raise last_error


def assemble_and_validate_script(
    *,
    outline: EpisodeOutline,
    raw_acts_turns: list[list[dict[str, str | None]]],
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
) -> PodcastScriptSchema:
    """Assemble and strictly validate a complete canonical PodcastScriptSchema."""
    preset_spec = get_duration_preset_spec(duration_preset)
    spec = get_language_spec(language_code)
    host_map: dict[HostRole, PodcastHostSpec] = {
        "host_a": hosts[0],
        "host_b": hosts[1],
    }

    if len(outline.acts) != preset_spec.act_count or len(raw_acts_turns) != preset_spec.act_count:
        raise PodcastScriptValidationError(
            f"Preset '{preset_spec.preset}' requires exactly {preset_spec.act_count} acts."
        )

    metadata_problems = _outline_metadata_problems(outline)
    if len(outline.title) > 500:
        metadata_problems.append(
            f"Episode title is {len(outline.title)} characters; the schema limit is 500."
        )
    if len(outline.description) > 1500:
        metadata_problems.append(
            f"Episode description is {len(outline.description)} characters; "
            f"the schema limit is 1500."
        )
    if metadata_problems:
        raise PodcastScriptValidationError(
            "Episode outline metadata exceeds schema limits: " + " ".join(metadata_problems)
        )

    acts: list[PodcastActSchema] = []
    all_turns: list[PodcastTurnSchema] = []
    seen_roles: set[str] = set()
    global_idx = 0

    for act_outline, raw_turns in zip(outline.acts, raw_acts_turns, strict=True):
        if not act_outline.title.strip():
            raise PodcastScriptValidationError(f"Act {act_outline.act_index + 1} is missing a title.")
        if not raw_turns:
            raise PodcastScriptValidationError(
                f"Act {act_outline.act_index + 1} ('{act_outline.title}') has no dialogue."
            )
        act_turns: list[PodcastTurnSchema] = []
        for turn_data in raw_turns:
            role_raw = (turn_data.get("host") or "").strip().lower()
            if role_raw not in ("host_a", "host_b"):
                raise PodcastScriptValidationError(f"Invalid host role '{role_raw}'.")
            role: HostRole = role_raw  # type: ignore[assignment]
            text = (turn_data.get("text") or "").strip()
            if not text:
                raise PodcastScriptValidationError(
                    f"Empty dialogue turn found at index {global_idx}."
                )
            host_spec = host_map[role]
            seen_roles.add(role)
            turn = PodcastTurnSchema(
                index=global_idx,
                act_index=act_outline.act_index,
                section_title=act_outline.title,
                host=role,
                host_name=host_spec.name,
                speaker_id=host_spec.speaker,
                text=text,
                delivery=(turn_data.get("delivery") or None),
            )
            act_turns.append(turn)
            all_turns.append(turn)
            global_idx += 1

        acts.append(
            PodcastActSchema(
                act_index=act_outline.act_index,
                title=act_outline.title,
                summary=act_outline.summary,
                turns=act_turns,
            )
        )

    if seen_roles != {"host_a", "host_b"}:
        raise PodcastScriptValidationError(
            "Both hosts (host_a and host_b) must participate in the podcast script."
        )

    total_turns = len(all_turns)
    if total_turns < preset_spec.min_total_turns or total_turns > preset_spec.max_total_turns:
        raise PodcastScriptValidationError(
            f"Turn count {total_turns} is outside valid bounds "
            f"[{preset_spec.min_total_turns}, {preset_spec.max_total_turns}] "
            f"for '{preset_spec.preset}' preset."
        )

    full_dialogue = " ".join(t.text for t in all_turns)
    total_chars = len(full_dialogue)
    total_words = len(full_dialogue.split())

    min_chars, max_chars = get_target_char_bounds(preset_spec, spec.code)
    if total_chars < min_chars or total_chars > max_chars:
        raise PodcastScriptValidationError(
            f"Script length ({total_chars} chars) is outside valid bounds "
            f"[{min_chars}, {max_chars}] for '{preset_spec.preset}' preset in {spec.code}."
        )

    script_share = _script_ratio(full_dialogue, spec.code)
    if spec.code != "en-IN" and script_share < 0.35:
        raise PodcastScriptValidationError(
            f"Generated script does not appear to be written in {spec.english_name} "
            f"({spec.code}); target script share was {script_share:.2f}."
        )

    estimated_seconds = estimate_duration_seconds(total_chars, spec.code)

    return PodcastScriptSchema(
        title=outline.title,
        description=outline.description,
        language_code=spec.code,
        duration_preset=preset_spec.preset,
        target_duration_label=preset_spec.label,
        estimated_duration_seconds=estimated_seconds,
        hosts={
            "host_a": PodcastHostSchema(
                role="host_a",
                name=host_map["host_a"].name,
                personality=host_map["host_a"].personality,
                speaker=host_map["host_a"].speaker,
            ),
            "host_b": PodcastHostSchema(
                role="host_b",
                name=host_map["host_b"].name,
                personality=host_map["host_b"].personality,
                speaker=host_map["host_b"].speaker,
            ),
        },
        acts=acts,
        total_turns=total_turns,
        total_chars=total_chars,
        total_words=total_words,
    )


def persist_validated_script(
    db: Session,
    *,
    episode: PodcastEpisode,
    script: PodcastScriptSchema,
    next_status: str | None = None,
) -> list[PodcastSegment]:
    """Atomically persist validated script JSON and upsert ordered PodcastSegment rows.

    Preserves existing segment rows (and ready audio keys) when text & speaker match,
    resets changed segments to pending, removes stale trailing segments on shorter
    regenerations, syncs `progress_current` / `progress_total`, optionally advances
    `episode.status` in the same transaction, and prevents duplicates via the unique
    `(episode_id, segment_index)` constraint.
    """
    flattened_turns = [turn for act in script.acts for turn in act.turns]
    existing_segments = {
        seg.segment_index: seg
        for seg in db.scalars(
            select(PodcastSegment).where(PodcastSegment.episode_id == episode.id)
        ).all()
    }

    try:
        episode.title = script.title
        episode.script_json = script.model_dump_json()
        episode.progress_total = len(flattened_turns)
        episode.error_message = None
        episode.failed_stage = None

        persisted: list[PodcastSegment] = []
        active_indices: set[int] = set()

        for turn in flattened_turns:
            active_indices.add(turn.index)
            seg = existing_segments.get(turn.index)
            if seg is None:
                seg = PodcastSegment(
                    episode_id=episode.id,
                    segment_index=turn.index,
                    act_index=turn.act_index,
                    section_title=turn.section_title,
                    host_role=turn.host,
                    host_name=turn.host_name,
                    speaker_id=turn.speaker_id,
                    text=turn.text,
                    status="pending",
                )
                db.add(seg)
            else:
                changed = (
                    seg.text != turn.text
                    or seg.speaker_id != turn.speaker_id
                    or seg.host_role != turn.host
                )
                seg.act_index = turn.act_index
                seg.section_title = turn.section_title
                seg.host_role = turn.host
                seg.host_name = turn.host_name
                seg.speaker_id = turn.speaker_id
                seg.text = turn.text
                if changed:
                    seg.status = "pending"
                    seg.audio_storage_key = None
                    seg.duration_seconds = None
                    seg.error_message = None
            persisted.append(seg)

        for idx, stale_seg in existing_segments.items():
            if idx not in active_indices:
                db.delete(stale_seg)

        episode.progress_current = sum(1 for seg in persisted if seg.status == "ready")
        if next_status is not None:
            episode.status = next_status

        db.commit()
        for seg in persisted:
            db.refresh(seg)
        db.refresh(episode)
        return persisted
    except SQLAlchemyError:
        db.rollback()
        raise


def _draft_fingerprint(
    *,
    full_book_text: str,
    preset: DurationPreset,
    language_code: str,
    host_pair_key: str,
    brief_seed: str,
) -> str:
    payload = json.dumps(
        [full_book_text, preset, language_code, host_pair_key, brief_seed],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _outline_to_dict(outline: EpisodeOutline) -> dict[str, Any]:
    return {
        "title": outline.title,
        "description": outline.description,
        "acts": [
            {"act_index": act.act_index, "title": act.title, "summary": act.summary}
            for act in outline.acts
        ],
    }


def _load_script_draft(
    db: Session,
    *,
    episode: PodcastEpisode,
    fingerprint: str,
    preset_spec: DurationPresetSpec,
) -> tuple[str, EpisodeOutline, list[list[dict[str, str | None]]]] | None:
    """Load a validated scripting draft, or return None if it is unusable."""
    raw = episode.draft_generation_json
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != 1:
        return None
    if data.get("fingerprint") != fingerprint:
        return None
    brief = data.get("brief")
    outline_raw = data.get("outline")
    acts_raw = data.get("acts")
    if not isinstance(brief, str) or not brief.strip():
        return None
    if not isinstance(outline_raw, dict) or not isinstance(acts_raw, list):
        return None
    try:
        outline = _validate_outline_payload(outline_raw, preset_spec)
    except PodcastScriptValidationError:
        return None
    if not acts_raw or len(acts_raw) > len(outline.acts):
        return None
    acts: list[list[dict[str, str | None]]] = []
    for idx, act_turns in enumerate(acts_raw):
        if not isinstance(act_turns, list):
            return None
        try:
            cleaned = _parse_act_turns_value(
                {"turns": act_turns},
                act_index=idx,
                act_title=outline.acts[idx].title,
            )
        except PodcastScriptValidationError:
            return None
        acts.append(cleaned)
    return brief, outline, acts


def _save_script_draft(
    db: Session,
    *,
    episode: PodcastEpisode,
    fingerprint: str,
    brief: str,
    outline: EpisodeOutline,
    acts: list[list[dict[str, str | None]]],
) -> None:
    episode.draft_generation_json = json.dumps(
        {
            "version": 1,
            "fingerprint": fingerprint,
            "brief": brief,
            "outline": _outline_to_dict(outline),
            "acts": acts,
        },
        ensure_ascii=False,
    )
    db.commit()


def generate_and_persist_podcast_script(
    db: Session,
    *,
    book_id: UUID,
    owner_id: UUID,
    duration_preset: DurationPreset,
    language_code: str,
    full_book_text: str | ExtractedFullBookText,
    settings: Settings,
    sarvam_client: SarvamClient,
    precomputed_brief: str | None = None,
    episode: PodcastEpisode | None = None,
    increment_attempt: bool = True,
) -> tuple[PodcastEpisode, PodcastScriptSchema, list[PodcastSegment]]:
    """High-level entry point combining eligibility, generation, validation, and persistence."""
    book, _ = assert_podcast_eligible(
        db,
        book_id=book_id,
        owner_id=owner_id,
        settings=settings,
    )
    preset_spec = get_duration_preset_spec(duration_preset)
    spec = get_language_spec(language_code)
    hosts = resolve_podcast_hosts(spec.code, model=settings.sarvam_tts_model)
    pair_key = get_podcast_host_pair_key(hosts)

    if episode is None:
        episode = db.scalar(
            select(PodcastEpisode).where(
                PodcastEpisode.book_id == book.id,
                PodcastEpisode.duration_preset == preset_spec.preset,
                PodcastEpisode.language_code == spec.code,
                PodcastEpisode.host_pair_key == pair_key,
            )
        )
    if episode is None:
        episode = PodcastEpisode(
            book_id=book.id,
            owner_id=owner_id,
            duration_preset=preset_spec.preset,
            language_code=spec.code,
            host_pair_key=pair_key,
            status="scripting",
        )
        db.add(episode)
        db.commit()
        db.refresh(episode)
    else:
        episode.status = "scripting"
        episode.error_message = None
        episode.failed_stage = None
        if increment_attempt:
            episode.attempt_count = (episode.attempt_count or 0) + 1
        db.commit()

    try:
        draft_enabled = episode.script_json is None
        fingerprint = _draft_fingerprint(
            full_book_text=full_book_text,
            preset=preset_spec.preset,
            language_code=spec.code,
            host_pair_key=pair_key,
            brief_seed=precomputed_brief or "",
        )
        draft: tuple[str, EpisodeOutline, list[list[dict[str, str | None]]]] | None = None
        if draft_enabled:
            draft = _load_script_draft(
                db,
                episode=episode,
                fingerprint=fingerprint,
                preset_spec=preset_spec,
            )
        if draft is not None:
            brief, outline, raw_acts_turns = draft
            logger.info(
                "Resuming podcast scripting from %d completed act(s).",
                len(raw_acts_turns),
            )
        else:
            brief = (
                precomputed_brief.strip()
                if precomputed_brief and precomputed_brief.strip()
                else generate_book_brief(
                    sarvam_client,
                    text=full_book_text,
                    title=book.title,
                    author=book.author,
                    response_language=spec.code,
                )
            )
            outline = _generate_outline_with_repair(
                sarvam_client,
                book_brief=brief,
                book_title=book.title,
                book_author=book.author,
                duration_preset=preset_spec.preset,
                language_code=spec.code,
                hosts=hosts,
            )
            raw_acts_turns = []
            if draft_enabled:
                _save_script_draft(
                    db,
                    episode=episode,
                    fingerprint=fingerprint,
                    brief=brief,
                    outline=outline,
                    acts=[],
                )

        draft_brief = brief
        draft_outline = outline
        draft_acts = list(raw_acts_turns)
        prior_tail: list[PodcastTurnSchema] = []
        chars_used_so_far = 0
        for act_index, act in enumerate(outline.acts):
            if act_index < len(raw_acts_turns):
                turns = raw_acts_turns[act_index]
            else:
                turns = _generate_act_dialogue_with_repair(
                    sarvam_client,
                    book_brief=brief,
                    book_title=book.title,
                    outline=outline,
                    act=act,
                    duration_preset=preset_spec.preset,
                    language_code=spec.code,
                    hosts=hosts,
                    previous_act_tail=prior_tail,
                    chars_used_so_far=chars_used_so_far,
                )
                raw_acts_turns.append(turns)
                draft_acts = list(raw_acts_turns)
                if draft_enabled:
                    _save_script_draft(
                        db,
                        episode=episode,
                        fingerprint=fingerprint,
                        brief=draft_brief,
                        outline=draft_outline,
                        acts=draft_acts,
                    )
            chars_used_so_far += _act_dialogue_char_count(turns) + (1 if act_index > 0 else 0)
            prior_tail = [
                PodcastTurnSchema(
                    index=0,
                    act_index=act.act_index,
                    section_title=act.title if len(act.title) <= 255 else f"Act {act.act_index + 1}",
                    host=t["host"],  # type: ignore[arg-type]
                    host_name=hosts[0].name if t["host"] == "host_a" else hosts[1].name,
                    speaker_id=hosts[0].speaker if t["host"] == "host_a" else hosts[1].speaker,
                    text=t["text"] or "",
                )
                for t in turns[-2:]
            ]

        min_chars, max_chars = get_target_char_bounds(preset_spec, spec.code)
        script: PodcastScriptSchema | None = None
        length_correction_attempts = 0
        summary_correction_attempts = 0
        while script is None:
            try:
                script = assemble_and_validate_script(
                    outline=outline,
                    raw_acts_turns=raw_acts_turns,
                    duration_preset=preset_spec.preset,
                    language_code=spec.code,
                    hosts=hosts,
                )
                break
            except PodcastScriptValidationError as val_exc:
                metadata_problems = _outline_metadata_problems(outline)
                if metadata_problems:
                    if summary_correction_attempts >= MAX_SUMMARY_CORRECTION_ATTEMPTS:
                        raise val_exc
                    summary_correction_attempts += 1
                    logger.warning(
                        "Podcast act metadata exceeds schema limits; running bounded summary "
                        "correction (attempt=%d/%d): %s",
                        summary_correction_attempts,
                        MAX_SUMMARY_CORRECTION_ATTEMPTS,
                        " | ".join(metadata_problems),
                    )
                    corrected_outline = _correct_outline_metadata(
                        sarvam_client,
                        outline=outline,
                        book_brief=brief,
                        book_title=book.title,
                        book_author=book.author,
                        duration_preset=preset_spec.preset,
                        language_code=spec.code,
                        hosts=hosts,
                    )
                    if corrected_outline is None:
                        continue
                    outline = corrected_outline
                    continue

                is_length_error = "Script length (" in val_exc.message
                if (
                    not is_length_error
                    or length_correction_attempts >= MAX_LENGTH_CORRECTION_ATTEMPTS
                ):
                    raise

                length_correction_attempts += 1
                total_chars = len(
                    " ".join(
                        (t.get("text") or "").strip()
                        for act_turns in raw_acts_turns
                        for t in act_turns
                    )
                )
                direction = "shorten" if total_chars > max_chars else "expand"
                act_lengths = [_act_dialogue_char_count(at) for at in raw_acts_turns]
                target_idx = (
                    max(range(len(act_lengths)), key=lambda i: act_lengths[i])
                    if direction == "shorten"
                    else min(range(len(act_lengths)), key=lambda i: act_lengths[i])
                )
                other_chars = sum(
                    length for idx, length in enumerate(act_lengths) if idx != target_idx
                ) + max(0, len(act_lengths) - 1)
                safe_min = max(1, min_chars - other_chars)
                safe_max = max(safe_min, max_chars - other_chars)

                logger.info(
                    "Podcast script length outside bounds; running bounded %s pass "
                    "(attempt=%d/%d, total_chars=%d, bounds=[%d,%d], act_index=%d)",
                    direction,
                    length_correction_attempts,
                    MAX_LENGTH_CORRECTION_ATTEMPTS,
                    total_chars,
                    min_chars,
                    max_chars,
                    target_idx,
                )
                raw_acts_turns[target_idx] = _adjust_act_dialogue_with_repair(
                    sarvam_client,
                    book_brief=brief,
                    outline=outline,
                    act=outline.acts[target_idx],
                    current_turns=raw_acts_turns[target_idx],
                    direction=direction,
                    target_min_chars=safe_min,
                    target_max_chars=safe_max,
                    episode_min_chars=min_chars,
                    episode_max_chars=max_chars,
                    other_acts_chars=other_chars,
                    duration_preset=preset_spec.preset,
                    language_code=spec.code,
                    hosts=hosts,
                )
                draft_acts = list(raw_acts_turns)
                if draft_enabled:
                    _save_script_draft(
                        db,
                        episode=episode,
                        fingerprint=fingerprint,
                        brief=draft_brief,
                        outline=draft_outline,
                        acts=draft_acts,
                    )

        assert script is not None
        segments = persist_validated_script(
            db,
            episode=episode,
            script=script,
            next_status="synthesizing",
        )
        episode.draft_generation_json = None
        db.commit()
        return episode, script, segments
    except (PodcastScriptError, SarvamServiceError) as exc:
        db.rollback()
        episode.status = "failed"
        episode.failed_stage = "scripting"
        episode.error_message = (getattr(exc, "message", str(exc)))[:950]
        db.commit()
        raise
