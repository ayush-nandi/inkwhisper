"""Redesigned multi-act conversational podcast script generation engine.

Inspired by Sarvam's official Podcast Generator workflow (chunked ordered
context -> structured multi-speaker script), adapted to InkWhisper's FastAPI,
PostgreSQL, serverless resumability, and three-preset Podcast Studio:

1. Optional historical duration calibration from completed episodes (never required).
2. Deterministic, cacheable chunk-based full-book context (`notes_cache_key`).
3. Pre-allocated episode & per-act budgets inside a validated multi-act outline
   (each act carries objective, key elements, depth, char budget, and turn budget).
4. Act-by-act dialogue generation with immediate per-act validation (structure,
   roles, language script share, continuity, and budget).
5. Distinct JSON classifier separating valid, fenced, wrapped, repairable-syntax,
   truncated, wrong-schema, and empty responses — syntax-only repair sends the
   full payload (never a 600-char excerpt) and preserves Unicode/Bengali text.
6. Evidence-based bounded reduction when an act/episode runs long (accepts useful
   partial reductions, rejects longer/invalid candidates, recalculates remaining
   reduction — never throws away progress or enters infinite loops).
7. Atomic final script & segment persistence with preserved resumable drafts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Literal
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

# Bounded retry limits (prevents runaway credit usage on serverless hosts).
MAX_OUTLINE_CORRECTION_ATTEMPTS = 2
MAX_DIALOGUE_CORRECTION_ATTEMPTS = 2
MAX_LENGTH_CORRECTION_ATTEMPTS = 2
MAX_SYNTAX_REPAIR_ATTEMPTS = 1
MAX_REDUCTION_ATTEMPTS_PER_ACT = 2

OUTLINE_MAX_TOKENS = 4096
DIALOGUE_MAX_TOKENS = 4096
# Bound full invalid JSON sent to syntax-only repair (never truncating to 600 chars).
MAX_SYNTAX_REPAIR_INPUT_CHARS = 12000

ACT_SUMMARY_SAFE_MAX_CHARS = ACT_SUMMARY_MAX_CHARS - 100
ACT_TITLE_SAFE_MAX_CHARS = 120

_FENCE_BLOCK_RE = re.compile(r"```[^\r\n]*\r?\n?(.*?)\r?\n?```", re.DOTALL)
_ZERO_WIDTH_CHARS = "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff"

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

# PROVISIONAL approximate spoken characters per minute per language.
# Calibrated dynamically via `calibrate_chars_per_minute()` when ready episodes
# exist for the same (language_code, host_pair_key).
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

JsonClassificationKind = Literal[
    "valid",
    "fenced",
    "wrapped",
    "repairable_syntax",
    "truncated",
    "malformed",
    "empty",
]

DRAFT_VERSION = 2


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
    # Guard ratios against (calibrated or provisional) chars/minute.
    min_target_minutes_guard: float
    max_target_minutes_guard: float
    depth_guidance: str
    act_blueprints: tuple[str, ...]
    # Relative weight of each act's character share (sums automatically normalized).
    act_weights: tuple[float, ...]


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
            "Crisp, lively two-host literary conversation. Focus on the central premise, "
            "one defining conflict or relationship, the ending's emotional punch, "
            "and one memorable takeaway."
        ),
        act_blueprints=(
            "Opening hook, premise, and central tension",
            "Key turning point, ending, and final takeaway",
        ),
        act_weights=(1.0, 1.0),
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
            "Balanced three-act literary deep dive. Explore character motivations, "
            "key turning points, differing interpretations between the two hosts, "
            "recurring motifs/symbolism, and how the ending lands."
        ),
        act_blueprints=(
            "World, opening hook, and initial character dynamics",
            "Major turning points, motivations, and conflicting interpretations",
            "Climax, ending, central themes, and lasting impression",
        ),
        act_weights=(0.95, 1.1, 0.95),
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
            "Rich, unhurried five-act literary deep dive. Unpack early vs. late character "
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
        act_weights=(0.9, 1.0, 1.05, 1.1, 0.95),
    ),
}


@dataclass(frozen=True)
class EpisodeOutlineAct:
    act_index: int
    title: str
    summary: str
    objective: str = ""
    key_elements: tuple[str, ...] = field(default_factory=tuple)
    depth: str = ""
    target_chars_min: int = 0
    target_chars_max: int = 0
    target_turns_min: int = 0
    target_turns_max: int = 0


@dataclass(frozen=True)
class EpisodeOutline:
    title: str
    description: str
    acts: list[EpisodeOutlineAct]


@dataclass(frozen=True)
class ParsedJsonClassification:
    kind: JsonClassificationKind
    data: Any | None = None
    reason: str = ""


def get_duration_preset_spec(preset: str) -> DurationPresetSpec:
    normalized = (preset or "").strip().lower()
    if normalized not in DURATION_PRESETS:
        valid = ", ".join(DURATION_PRESETS.keys())
        raise PodcastScriptValidationError(
            f"Invalid duration preset '{preset}'. Expected one of: {valid}."
        )
    return DURATION_PRESETS[normalized]  # type: ignore[index]


def calibrate_chars_per_minute(
    db: Session | None,
    *,
    language_code: str,
    host_pair_key: str | None = None,
) -> float:
    """Estimate spoken chars/min, optionally calibrated from ready episodes.

    Uses bounded historical ratios (`0.7x–1.35x` baseline) and never blocks
    generation if no completed episodes exist yet.
    """
    baseline = _ESTIMATED_CHARS_PER_MINUTE.get(language_code, 640.0)
    if db is None:
        return baseline

    stmt = select(PodcastEpisode).where(
        PodcastEpisode.status == "ready",
        PodcastEpisode.language_code == language_code,
        PodcastEpisode.duration_seconds.is_not(None),
        PodcastEpisode.duration_seconds > 30.0,
        PodcastEpisode.script_json.is_not(None),
    )
    if host_pair_key:
        stmt = stmt.where(PodcastEpisode.host_pair_key == host_pair_key)

    ratios: list[float] = []
    for ep in db.scalars(stmt.limit(12)).all():
        try:
            parsed = json.loads(ep.script_json or "{}")
            total_chars = int(parsed.get("total_chars") or 0)
        except (TypeError, ValueError):
            continue
        actual_minutes = float(ep.duration_seconds or 0.0) / 60.0
        if total_chars > 0 and actual_minutes > 0.5:
            measured_cpm = total_chars / actual_minutes
            # Ignore extreme outliers.
            if baseline * 0.5 <= measured_cpm <= baseline * 1.8:
                ratios.append(measured_cpm)

    if not ratios:
        return baseline

    avg_cpm = sum(ratios) / len(ratios)
    return round(min(baseline * 1.35, max(baseline * 0.7, avg_cpm)), 1)


def get_target_char_bounds(
    preset_spec: DurationPresetSpec,
    language_code: str,
    *,
    chars_per_minute: float | None = None,
) -> tuple[int, int]:
    """Return `(min_chars, max_chars)` adjusted for the target language's speaking speed."""
    cpm = chars_per_minute or _ESTIMATED_CHARS_PER_MINUTE.get(language_code, 640.0)
    return (
        int(round(cpm * preset_spec.min_target_minutes_guard)),
        int(round(cpm * preset_spec.max_target_minutes_guard)),
    )


def get_target_chars_per_act(
    preset_spec: DurationPresetSpec,
    language_code: str,
    *,
    chars_per_minute: float | None = None,
) -> tuple[int, int]:
    """Return prompt target `(low_chars, high_chars)` for a single act."""
    cpm = chars_per_minute or _ESTIMATED_CHARS_PER_MINUTE.get(language_code, 640.0)
    low = int(round((cpm * preset_spec.target_minutes_min) / preset_spec.act_count))
    high = int(round((cpm * preset_spec.target_minutes_max) / preset_spec.act_count))
    return low, high


def allocate_act_budgets(
    preset_spec: DurationPresetSpec,
    language_code: str,
    *,
    chars_per_minute: float | None = None,
) -> list[tuple[int, int]]:
    """Pre-allocate weighted `(target_min, target_max)` budgets per act.

    Target maxima intentionally sum to ~92% of the episode hard maximum so
    naturally written acts land inside bounds on the first pass instead of
    requiring post-generation shortening.
    """
    min_total, max_total = get_target_char_bounds(
        preset_spec,
        language_code,
        chars_per_minute=chars_per_minute,
    )
    safe_target_min = int(round(min_total * 1.12))
    safe_target_max = int(round(max_total * 0.90))
    if safe_target_max <= safe_target_min:
        safe_target_min, safe_target_max = min_total, max_total

    weights = preset_spec.act_weights
    if len(weights) != preset_spec.act_count:
        weights = tuple(1.0 for _ in range(preset_spec.act_count))
    total_w = sum(weights)

    allocations: list[tuple[int, int]] = []
    for w in weights:
        share = w / total_w
        allocations.append(
            (
                max(100, int(round(safe_target_min * share))),
                max(200, int(round(safe_target_max * share))),
            )
        )
    return allocations


def estimate_duration_seconds(
    total_chars: int,
    language_code: str,
    *,
    chars_per_minute: float | None = None,
) -> float:
    """Return a runtime estimate from character count (distinct from real audio duration)."""
    cpm = chars_per_minute or _ESTIMATED_CHARS_PER_MINUTE.get(language_code, 640.0)
    if total_chars <= 0 or cpm <= 0:
        return 0.0
    return round((total_chars / cpm) * 60.0, 1)


# ---------------------------------------------------------------------------
# Robust JSON classification & syntax-only repair (Unicode/Bengali safe)
# ---------------------------------------------------------------------------


def _normalize_llm_json_text(raw_text: str) -> str:
    text = (raw_text or "").replace("\ufeff", "")
    return "".join(ch for ch in text if ch not in _ZERO_WIDTH_CHARS).strip()


def _safe_json_loads(candidate: str) -> Any | None:
    try:
        return json.loads(candidate)
    except (TypeError, ValueError):
        return None


def _iter_balanced_spans(text: str, open_ch: str = "{", close_ch: str = "}") -> list[tuple[int, int]]:
    """Find top-level balanced `{...}` or `[...]` spans ignoring chars inside JSON strings."""
    spans: list[tuple[int, int]] = []
    depth = 0
    in_string = False
    escaped = False
    start_idx = -1

    for idx, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            continue
        if ch == open_ch:
            if depth == 0:
                start_idx = idx
            depth += 1
        elif ch == close_ch and depth > 0:
            depth -= 1
            if depth == 0 and start_idx != -1:
                spans.append((start_idx, idx + 1))
                start_idx = -1
    return spans


def _has_unclosed_json_container(text: str) -> bool:
    """Detect truncated JSON where braces/brackets/strings were never closed."""
    depth = 0
    in_string = False
    escaped = False
    saw_open = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            continue
        if ch in "{[":
            saw_open = True
            depth += 1
        elif ch in "}]":
            depth = max(0, depth - 1)
    return saw_open and (depth > 0 or in_string)


def classify_json_response(raw_text: str) -> ParsedJsonClassification:
    """Classify an LLM response cleanly without destructive regex rewrites."""
    cleaned = _normalize_llm_json_text(raw_text)
    if not cleaned:
        return ParsedJsonClassification(kind="empty", reason="Empty LLM response.")

    # 1. Valid direct JSON.
    direct = _safe_json_loads(cleaned)
    if direct is not None:
        return ParsedJsonClassification(kind="valid", data=direct)

    # 2. Markdown code fence(s).
    for block in _FENCE_BLOCK_RE.findall(cleaned):
        inner = block.strip()
        parsed_block = _safe_json_loads(inner)
        if parsed_block is not None:
            return ParsedJsonClassification(kind="fenced", data=parsed_block)

    # 3. Balanced top-level JSON object surrounded by prose (pick largest valid dict).
    object_spans = _iter_balanced_spans(cleaned, "{", "}")
    valid_objects: list[tuple[int, dict[str, Any]]] = []
    for start, end in object_spans:
        parsed_obj = _safe_json_loads(cleaned[start:end])
        if isinstance(parsed_obj, dict):
            valid_objects.append((end - start, parsed_obj))
    if valid_objects:
        # Prefer the largest valid object so tiny example objects in prose are skipped.
        valid_objects.sort(key=lambda pair: pair[0], reverse=True)
        return ParsedJsonClassification(kind="wrapped", data=valid_objects[0][1])

    # 3b. Only when the response starts with prose (not a JSON root object) and
    # contains a stray unmatched prose brace (e.g. `Here is the {plan: {"turns": [...]}`),
    # recover a valid complete object that looks like a real payload (not an inner turn).
    if "{" in cleaned and not cleaned.startswith("{") and not cleaned.startswith("["):
        _ROOT_KEYS = {"turns", "acts", "title", "description", "summaries"}
        nested_valid: list[tuple[int, dict[str, Any]]] = []
        decoder = json.JSONDecoder()
        for pos, ch in enumerate(cleaned):
            if ch != "{":
                continue
            try:
                obj, end_pos = decoder.raw_decode(cleaned, pos)
            except ValueError:
                continue
            if isinstance(obj, dict) and (_ROOT_KEYS & set(obj.keys())):
                nested_valid.append((end_pos - pos, obj))
        if nested_valid:
            nested_valid.sort(key=lambda pair: pair[0], reverse=True)
            return ParsedJsonClassification(kind="wrapped", data=nested_valid[0][1])

    # 4. Balanced span exists, but JSON syntax inside it is invalid -> repairable.
    if object_spans:
        return ParsedJsonClassification(
            kind="repairable_syntax",
            reason="Balanced JSON object contains syntax errors (e.g., quotes, newlines, or trailing commas).",
        )

    # 5. Unclosed container or string -> truncated (never treat as syntax-repairable!).
    if _has_unclosed_json_container(cleaned):
        return ParsedJsonClassification(
            kind="truncated",
            reason="LLM response appears truncated before closing JSON delimiters.",
        )

    # 6. Non-empty response with no JSON structure at all.
    return ParsedJsonClassification(
        kind="malformed",
        reason="Malformed JSON response with no complete JSON object.",
    )


def _extract_json_object(raw_text: str, *, context_label: str) -> dict[str, Any]:
    classified = classify_json_response(raw_text)
    if classified.kind == "empty":
        raise PodcastScriptValidationError(f"Empty LLM response while generating {context_label}.")
    if classified.kind == "truncated":
        raise PodcastScriptValidationError(
            f"Malformed JSON (truncated response) while generating {context_label}."
        )
    if classified.kind == "repairable_syntax":
        raise PodcastScriptValidationError(
            f"Malformed JSON syntax while generating {context_label}."
        )
    if classified.kind == "malformed":
        raise PodcastScriptValidationError(
            f"Malformed JSON response (no complete JSON object) while generating {context_label}."
        )
    if not isinstance(classified.data, dict):
        raise PodcastScriptValidationError(
            f"Malformed JSON returned while generating {context_label}."
        )
    return classified.data


def _repair_json_syntax(
    sarvam_client: SarvamClient,
    *,
    raw_invalid: str,
    context_label: str,
    schema_hint: str,
) -> dict[str, Any]:
    """Ask Sarvam to fix JSON syntax only, sending the full payload (up to 12k chars)."""
    bounded_raw = _normalize_llm_json_text(raw_invalid)
    if len(bounded_raw) > MAX_SYNTAX_REPAIR_INPUT_CHARS:
        raise PodcastScriptValidationError(
            f"Invalid JSON for {context_label} exceeds safe syntax-repair limit."
        )
    system_prompt = (
        "You are a strict JSON syntax fixer.\n"
        "Fix ONLY JSON syntax errors (unescaped quotes, literal newlines inside strings, "
        "trailing commas, or missing commas).\n"
        "Do NOT rewrite, shorten, delete, translate, or alter ANY wording or Unicode characters.\n"
        f"Return ONLY valid JSON matching:\n{schema_hint}\n"
        "No prose, no Markdown fences, no comments."
    )
    user_content = f"<invalid_json>\n{bounded_raw}\n</invalid_json>"
    repaired_raw = sarvam_client.run_text_completion(
        system_prompt=system_prompt,
        user_content=user_content,
        max_tokens=min(sarvam_client.max_tokens, DIALOGUE_MAX_TOKENS),
    )
    return _extract_json_object(repaired_raw, context_label=f"{context_label} (syntax repair)")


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


def _act_dialogue_char_count(turns: list[dict[str, str | None]]) -> int:
    return len(" ".join((t.get("text") or "").strip() for t in turns))


# ---------------------------------------------------------------------------
# Eligibility & full-book chunked context preparation (cacheable)
# ---------------------------------------------------------------------------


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


def _compute_notes_cache_key(
    *,
    book_id: UUID,
    source_text: str,
    response_language: str,
    model_hint: str = "sarvam-105b",
) -> str:
    h = hashlib.sha256()
    h.update(str(book_id).encode("utf-8"))
    h.update(b"\0")
    h.update(response_language.encode("utf-8"))
    h.update(b"\0")
    h.update(model_hint.encode("utf-8"))
    h.update(b"\0")
    h.update(source_text.encode("utf-8"))
    return f"brief-v2:{h.hexdigest()[:40]}"


def generate_book_brief(
    sarvam_client: SarvamClient,
    *,
    text: str | ExtractedFullBookText,
    title: str,
    author: str | None = None,
    response_language: str = "en-IN",
) -> str:
    """Summarize full-book text in order into a grounded, structured context brief."""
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
            "Extract ordered notes strictly present in this section: "
            "key plot events, chronology, characters & relationships, turning points, "
            "recurring themes/symbols, and ending details."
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
                "Condense these ordered notes without losing chronology, major twists, "
                "character relationships, motivations, recurring symbols, or ending details."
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


# ---------------------------------------------------------------------------
# Structured multi-act outline generation (pre-allocated budgets)
# ---------------------------------------------------------------------------


def _validate_outline_payload(
    parsed: dict[str, Any],
    preset_spec: DurationPresetSpec,
    language_code: str,
    *,
    chars_per_minute: float | None = None,
) -> EpisodeOutline:
    ep_title = _clean_str(parsed.get("title"))
    ep_desc = _clean_str(parsed.get("description"))
    raw_acts = parsed.get("acts")
    if not ep_title or not ep_desc:
        raise PodcastScriptValidationError("Episode outline is missing title or description.")
    if len(ep_title) > 500:
        raise PodcastScriptValidationError(f"Episode title exceeds 500 chars ({len(ep_title)}).")
    if len(ep_desc) > 1500:
        raise PodcastScriptValidationError(
            f"Episode description exceeds 1500 chars ({len(ep_desc)})."
        )
    if not isinstance(raw_acts, list) or len(raw_acts) != preset_spec.act_count:
        raise PodcastScriptValidationError(
            f"Expected exactly {preset_spec.act_count} acts for '{preset_spec.preset}' preset, "
            f"got {len(raw_acts) if isinstance(raw_acts, list) else 0}."
        )

    budgets = allocate_act_budgets(
        preset_spec,
        language_code,
        chars_per_minute=chars_per_minute,
    )
    acts: list[EpisodeOutlineAct] = []
    for idx, item in enumerate(raw_acts):
        if not isinstance(item, dict):
            raise PodcastScriptValidationError(f"Act {idx + 1} in outline is not an object.")
        act_title = _clean_str(item.get("title"))
        act_summary = _clean_str(item.get("summary"))
        if not act_title or not act_summary:
            raise PodcastScriptValidationError(
                f"Act {idx + 1} in outline is missing title or summary."
            )
        if len(act_title) > ACT_TITLE_MAX_CHARS:
            raise PodcastScriptValidationError(
                f"Act {idx + 1} title exceeds {ACT_TITLE_MAX_CHARS} chars ({len(act_title)})."
            )
        if len(act_summary) > ACT_SUMMARY_MAX_CHARS:
            raise PodcastScriptValidationError(
                f"Act {idx + 1} summary exceeds {ACT_SUMMARY_MAX_CHARS} chars ({len(act_summary)})."
            )
        raw_elements = item.get("key_elements")
        elements = (
            tuple(_clean_str(el)[:120] for el in raw_elements if _clean_str(el))[:8]
            if isinstance(raw_elements, list)
            else ()
        )
        objective = _clean_str(item.get("objective"))[:400]
        depth = _clean_str(item.get("depth"))[:200] or preset_spec.depth_guidance[:200]
        c_min, c_max = budgets[idx]
        acts.append(
            EpisodeOutlineAct(
                act_index=idx,
                title=act_title,
                summary=act_summary,
                objective=objective,
                key_elements=elements,
                depth=depth,
                target_chars_min=c_min,
                target_chars_max=c_max,
                target_turns_min=preset_spec.turns_per_act_min,
                target_turns_max=preset_spec.turns_per_act_max,
            )
        )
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
    chars_per_minute: float | None = None,
    correction_feedback: str | None = None,
    max_tokens_override: int | None = None,
) -> EpisodeOutline:
    """Generate episode metadata and a preset-matched outline with per-act budgets."""
    preset_spec = get_duration_preset_spec(duration_preset)
    spec = get_language_spec(language_code)
    lang_directive = build_response_language_instruction(spec.code)
    host_a, host_b = hosts
    min_total, max_total = get_target_char_bounds(
        preset_spec,
        spec.code,
        chars_per_minute=chars_per_minute,
    )
    budgets = allocate_act_budgets(
        preset_spec,
        spec.code,
        chars_per_minute=chars_per_minute,
    )

    blueprint_lines = "\n".join(
        f"  {idx + 1}. {desc} (dialogue budget: ~{budgets[idx][0]}–{budgets[idx][1]} chars, "
        f"{preset_spec.turns_per_act_min}–{preset_spec.turns_per_act_max} turns)"
        for idx, desc in enumerate(preset_spec.act_blueprints)
    )
    author_line = f"\nAuthor: {book_author}" if book_author else ""
    feedback_block = (
        f"\nCORRECTION REQUIRED FROM PREVIOUS ATTEMPT:\n{correction_feedback}\n"
        if correction_feedback
        else ""
    )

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
        f"- Produce EXACTLY {preset_spec.act_count} distinct acts with evocative titles "
        f"(each title under {ACT_TITLE_SAFE_MAX_CHARS} chars).\n"
        f"- Keep each act `summary` concise (under {ACT_SUMMARY_SAFE_MAX_CHARS} chars — "
        "summary metadata is separate from the spoken dialogue budget).\n"
        f"- Size the plan for a COMPLETE episode of {min_total}–{max_total} spoken characters "
        f"across ALL {preset_spec.act_count} acts combined.\n"
        "- Return ONLY valid JSON with this exact shape:\n"
        "{\n"
        '  "title": "Compelling episode title",\n'
        '  "description": "1-2 sentence episode description.",\n'
        '  "acts": [\n'
        "    {\n"
        '      "title": "Act title",\n'
        '      "summary": "Concise narrative beats for this act.",\n'
        '      "objective": "What the hosts should uncover or debate.",\n'
        '      "key_elements": ["Character or theme 1", "Key event 2"]\n'
        "    }\n"
        "  ]\n"
        "}"
    )
    user_content = (
        f"Book Title: {book_title}{author_line}\n"
        f"Duration Preset: {preset_spec.preset} ({preset_spec.label})\n"
        f"Total Episode Character Budget (all acts combined): {min_total} to {max_total} chars\n"
        f"Depth Guidance: {preset_spec.depth_guidance}\n"
        f"Required {preset_spec.act_count}-Act Structure & Pre-allocated Budgets:\n{blueprint_lines}\n"
        f"{feedback_block}\n"
        "<book_notes>\n"
        f"{book_brief}\n"
        "</book_notes>\n\n"
        "Return the episode outline JSON."
    )

    raw = sarvam_client.run_text_completion(
        system_prompt=system_prompt,
        user_content=user_content,
        max_tokens=max_tokens_override or min(sarvam_client.max_tokens, OUTLINE_MAX_TOKENS),
    )
    classified = classify_json_response(raw)
    if classified.kind == "repairable_syntax":
        parsed = _repair_json_syntax(
            sarvam_client,
            raw_invalid=raw,
            context_label="episode outline",
            schema_hint='{"title": "...", "description": "...", "acts": [{"title": "...", "summary": "...", "objective": "...", "key_elements": ["..."]}]}',
        )
    else:
        parsed = _extract_json_object(raw, context_label="episode outline")

    return _validate_outline_payload(
        parsed,
        preset_spec,
        spec.code,
        chars_per_minute=chars_per_minute,
    )


def _generate_outline_with_repair(
    sarvam_client: SarvamClient,
    *,
    book_brief: str,
    book_title: str,
    book_author: str | None,
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
    chars_per_minute: float | None = None,
) -> EpisodeOutline:
    feedback: str | None = None
    last_error: PodcastScriptValidationError | None = None
    current_max_tokens = min(sarvam_client.max_tokens, OUTLINE_MAX_TOKENS)
    for attempt in range(MAX_OUTLINE_CORRECTION_ATTEMPTS + 1):
        try:
            return generate_episode_outline(
                sarvam_client,
                book_brief=book_brief,
                book_title=book_title,
                book_author=book_author,
                duration_preset=duration_preset,
                language_code=language_code,
                hosts=hosts,
                chars_per_minute=chars_per_minute,
                correction_feedback=feedback,
                max_tokens_override=current_max_tokens,
            )
        except PodcastScriptValidationError as exc:
            last_error = exc
            if attempt >= MAX_OUTLINE_CORRECTION_ATTEMPTS:
                break
            if "truncated" in exc.message.lower():
                current_max_tokens = min(sarvam_client.max_tokens, current_max_tokens * 2)
            feedback = (
                f"CORRECTION ATTEMPT {attempt + 1}: Previous attempt failed validation: {exc.message} "
                f"Keep titles under {ACT_TITLE_SAFE_MAX_CHARS} chars, "
                f"summaries under {ACT_SUMMARY_SAFE_MAX_CHARS} chars, "
                "and return a single complete JSON object."
            )
    assert last_error is not None
    raise last_error


# ---------------------------------------------------------------------------
# Act-by-act dialogue parsing, generation, and evidence-based reduction
# ---------------------------------------------------------------------------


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
            {"host": role, "text": dialogue_text, "delivery": delivery or None}
        )
    return cleaned_turns


def _parse_act_turns_json(
    raw: str,
    *,
    act_index: int,
    act_title: str,
) -> list[dict[str, str | None]]:
    parsed = _extract_json_object(raw, context_label=f"act {act_index + 1} dialogue")
    return _parse_act_turns_value(parsed, act_index=act_index, act_title=act_title)


def _compute_act_budget(
    *,
    preset_spec: DurationPresetSpec,
    language_code: str,
    act_index: int,
    total_acts: int,
    chars_used_so_far: int,
    act_override: EpisodeOutlineAct | None = None,
    chars_per_minute: float | None = None,
) -> tuple[int, int, int, int, int, int]:
    """Return `(min_total, max_total, remaining_min, remaining_max, act_low, act_cap)`."""
    min_total, max_total = get_target_char_bounds(
        preset_spec,
        language_code,
        chars_per_minute=chars_per_minute,
    )
    remaining_acts = max(1, total_acts - act_index)
    remaining_min = max(0, min_total - chars_used_so_far)
    remaining_max = max(0, max_total - chars_used_so_far)

    if act_override and act_override.target_chars_max > 0:
        target_low = act_override.target_chars_min
        target_high = act_override.target_chars_max
    else:
        allocs = allocate_act_budgets(
            preset_spec,
            language_code,
            chars_per_minute=chars_per_minute,
        )
        target_low, target_high = allocs[min(act_index, len(allocs) - 1)]

    if remaining_acts == 1:
        # Leave small headroom so final act stays cleanly inside episode max.
        safe_remaining_max = max(0, int(round(remaining_max * 0.96)))
        act_cap = min(target_high, safe_remaining_max) if safe_remaining_max > 0 else remaining_max
        act_low = min(remaining_min, act_cap)
    else:
        fair_max_share = remaining_max // remaining_acts
        fair_min_share = max(0, remaining_min // remaining_acts)
        act_cap = min(target_high, fair_max_share)
        act_low = min(max(target_low, fair_min_share), act_cap)

    return min_total, max_total, remaining_min, remaining_max, act_low, act_cap


def _validate_single_act(
    turns: list[dict[str, str | None]],
    *,
    act_index: int,
    language_code: str,
    act_cap: int | None = None,
) -> tuple[int, str | None]:
    """Validate an act's roles, language, and optional cap; returns `(char_count, budget_error)`."""
    if not turns:
        raise PodcastScriptValidationError(f"Act {act_index + 1} has no dialogue turns.")
    roles = {t.get("host") for t in turns}
    if not roles.issubset({"host_a", "host_b"}):
        raise PodcastScriptValidationError(f"Act {act_index + 1} contains invalid host role.")
    if roles != {"host_a", "host_b"}:
        raise PodcastScriptValidationError(
            f"Act {act_index + 1} must include both host_a and host_b."
        )

    spec = get_language_spec(language_code)
    joined = " ".join((t.get("text") or "").strip() for t in turns)
    if spec.code != "en-IN" and _script_ratio(joined, spec.code) < 0.35:
        raise PodcastScriptValidationError(
            f"Act {act_index + 1} dialogue does not appear to be written in {spec.english_name} ({spec.code})."
        )

    char_count = len(joined)
    if act_cap is not None and act_cap > 0 and char_count > act_cap:
        return char_count, f"Act {act_index + 1} length {char_count} exceeds act budget {act_cap}."
    return char_count, None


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
    previous_act_summary: str | None = None,
    chars_used_so_far: int = 0,
    chars_per_minute: float | None = None,
    override_target_range: tuple[int, int] | None = None,
    correction_feedback: str | None = None,
    max_tokens_override: int | None = None,
) -> list[dict[str, str | None]]:
    """Generate natural two-host dialogue for a single act within pre-allocated budget."""
    preset_spec = get_duration_preset_spec(duration_preset)
    spec = get_language_spec(language_code)
    lang_directive = build_response_language_instruction(spec.code)
    host_a, host_b = hosts
    (
        min_total,
        max_total,
        remaining_min,
        remaining_max,
        computed_low,
        computed_cap,
    ) = _compute_act_budget(
        preset_spec=preset_spec,
        language_code=spec.code,
        act_index=act.act_index,
        total_acts=len(outline.acts),
        chars_used_so_far=chars_used_so_far,
        act_override=act,
        chars_per_minute=chars_per_minute,
    )
    act_low, act_cap = override_target_range or (computed_low, computed_cap)
    # Aim slightly below hard cap so natural phrasing lands inside bounds on pass 1.
    aim_low = max(1, min(act_low, int(round(act_cap * 0.65))))
    aim_high = max(aim_low, int(round(act_cap * 0.90)))

    is_first = act.act_index == 0
    is_last = act.act_index == len(outline.acts) - 1
    flow_note = (
        "OPENING act: welcome listeners briefly and hook them into the book."
        if is_first
        else (
            "FINAL act: synthesize the ending, lingering themes, and close warmly."
            if is_last
            else "MIDDLE act: continue seamlessly without re-introducing the show or repeating greetings."
        )
    )

    continuity_parts: list[str] = []
    if previous_act_summary:
        continuity_parts.append(f"Previous act covered: {previous_act_summary}")
    if previous_act_tail:
        tail_lines = "\n".join(
            f"{t.host_name} ({t.host}): {t.text}" for t in previous_act_tail[-2:]
        )
        continuity_parts.append(f"<previous_act_ending>\n{tail_lines}\n</previous_act_ending>")
    continuity_block = ("\n\n" + "\n".join(continuity_parts)) if continuity_parts else ""

    elements_line = (
        f"Key Characters/Events/Themes: {', '.join(act.key_elements)}\n"
        if act.key_elements
        else ""
    )
    objective_line = f"Discussion Objective: {act.objective}\n" if act.objective else ""
    feedback_block = (
        f"\nCORRECTION FROM PREVIOUS ATTEMPT:\n{correction_feedback}\n"
        if correction_feedback
        else ""
    )

    turns_min = act.target_turns_min or preset_spec.turns_per_act_min
    turns_max = act.target_turns_max or preset_spec.turns_per_act_max
    per_turn_hint = max(60, aim_high // max(1, turns_max))

    system_prompt = (
        "You are writing a natural, engaging, two-host literary podcast conversation.\n"
        f"{lang_directive}\n"
        "Hosts:\n"
        f"- host_a ({host_a.name}, {PODCAST_HOST_A_ARCHETYPE}): {host_a.personality}\n"
        f"- host_b ({host_b.name}, {PODCAST_HOST_B_ARCHETYPE}): {host_b.personality}\n"
        "RULES:\n"
        "- Sound like a REAL spoken conversation with reactions, follow-up questions, "
        "and respectful pushback — NOT alternating monologue summaries.\n"
        "- Both host_a and host_b MUST speak.\n"
        "- Write idiomatic spoken dialogue directly in the requested language (never awkward translations).\n"
        "- Ground every claim strictly in <book_notes>. Never invent events, names, or fake quotes.\n"
        "- Full spoilers are allowed because listeners have finished the book.\n"
        "- Stay STRICTLY inside this act's character budget — the episode budget covers ALL acts combined.\n"
        "- Keep turns crisp and free of filler. Do not pad or repeat points.\n"
        "- Keep JSON keys strictly in English. Return ONLY one complete, valid JSON object:\n"
        '{"turns": [{"host": "host_a", "text": "Spoken dialogue turn.", "delivery": "warm"}]}'
    )

    user_content = (
        f"Episode Title: {outline.title} ({preset_spec.preset}, {preset_spec.label})\n"
        f"Book Title: {book_title}\n"
        f"Act {act.act_index + 1} of {len(outline.acts)}: {act.title}\n"
        f"Act Summary: {act.summary}\n"
        f"{objective_line}"
        f"{elements_line}"
        f"Depth: {act.depth or preset_spec.depth_guidance}\n"
        f"EPISODE Total Budget (ALL {len(outline.acts)} acts COMBINED): {min_total}–{max_total} chars.\n"
        f"Already used by prior acts: {chars_used_so_far} chars (remaining: {remaining_min}–{remaining_max}).\n"
        f"THIS ACT Target: {turns_min}–{turns_max} turns (~{per_turn_hint} chars/turn avg), "
        f"aim for {aim_low}–{aim_high} chars (HARD MAX: {act_cap} chars).\n"
        f"Flow: {flow_note}"
        f"{continuity_block}"
        f"{feedback_block}\n\n"
        "<book_notes>\n"
        f"{book_brief}\n"
        "</book_notes>\n\n"
        "Return ONLY the act dialogue JSON now."
    )

    raw = sarvam_client.run_text_completion(
        system_prompt=system_prompt,
        user_content=user_content,
        max_tokens=max_tokens_override or min(sarvam_client.max_tokens, DIALOGUE_MAX_TOKENS),
    )
    classified = classify_json_response(raw)
    if classified.kind == "repairable_syntax":
        parsed = _repair_json_syntax(
            sarvam_client,
            raw_invalid=raw,
            context_label=f"act {act.act_index + 1} dialogue",
            schema_hint='{"turns": [{"host": "host_a", "text": "...", "delivery": "..."}]}',
        )
        return _parse_act_turns_value(parsed, act_index=act.act_index, act_title=act.title)
    return _parse_act_turns_json(raw, act_index=act.act_index, act_title=act.title)


def _generate_act_with_budget_guard(
    sarvam_client: SarvamClient,
    *,
    book_brief: str,
    book_title: str,
    outline: EpisodeOutline,
    act: EpisodeOutlineAct,
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
    previous_act_tail: list[PodcastTurnSchema] | None,
    previous_act_summary: str | None,
    chars_used_so_far: int,
    chars_per_minute: float | None = None,
) -> list[dict[str, str | None]]:
    """Generate one act with bounded syntax/schema retry and evidence-based budget reduction."""
    preset_spec = get_duration_preset_spec(duration_preset)
    _, _, _, remaining_max, act_low, act_cap = _compute_act_budget(
        preset_spec=preset_spec,
        language_code=language_code,
        act_index=act.act_index,
        total_acts=len(outline.acts),
        chars_used_so_far=chars_used_so_far,
        act_override=act,
        chars_per_minute=chars_per_minute,
    )
    remaining_acts = max(1, len(outline.acts) - act.act_index)
    # Prompt aims tightly (~90% weighted share via `act_cap`), while the hard
    # rejection guard uses the fair remaining episode share so acts slightly
    # above 90% don't trigger unnecessary paid regenerations.
    if remaining_acts == 1:
        guard_cap = remaining_max
    else:
        fair_max_share = remaining_max // remaining_acts
        guard_cap = min(remaining_max, max(act_cap, fair_max_share))

    best_turns: list[dict[str, str | None]] | None = None
    best_chars = 0
    feedback: str | None = None
    current_max_tokens = min(sarvam_client.max_tokens, DIALOGUE_MAX_TOKENS)
    last_error: PodcastScriptValidationError | None = None
    max_attempts = 1 + MAX_DIALOGUE_CORRECTION_ATTEMPTS

    for attempt in range(max_attempts):
        # Tighten the requested range explicitly after an oversized attempt.
        override_range: tuple[int, int] | None = None
        if best_turns is not None and act_cap > 0:
            shrink_target = max(act_low, int(round(act_cap * 0.85)))
            override_range = (max(1, int(round(shrink_target * 0.65))), shrink_target)

        try:
            candidate = generate_act_dialogue(
                sarvam_client,
                book_brief=book_brief,
                book_title=book_title,
                outline=outline,
                act=act,
                duration_preset=duration_preset,
                language_code=language_code,
                hosts=hosts,
                previous_act_tail=previous_act_tail,
                previous_act_summary=previous_act_summary,
                chars_used_so_far=chars_used_so_far,
                chars_per_minute=chars_per_minute,
                override_target_range=override_range,
                correction_feedback=feedback,
                max_tokens_override=current_max_tokens,
            )
            char_count, budget_error = _validate_single_act(
                candidate,
                act_index=act.act_index,
                language_code=language_code,
                act_cap=guard_cap if attempt == 0 else None,
            )
        except PodcastScriptValidationError as exc:
            last_error = exc
            if "truncated" in exc.message.lower():
                current_max_tokens = min(sarvam_client.max_tokens, current_max_tokens * 2)
            feedback = f"CORRECTION ATTEMPT {attempt + 1}: Previous attempt failed validation: {exc.message}"
            if attempt + 1 >= max_attempts:
                break
            continue

        # Accept immediately when within allocated guard cap.
        if guard_cap <= 0 or char_count <= guard_cap:
            return candidate

        # Evidence-based tracking: keep strictly shorter valid reductions even if partial!
        if best_turns is None or char_count < best_chars:
            best_turns = candidate
            best_chars = char_count

        if attempt + 1 >= max_attempts:
            break

        excess = best_chars - guard_cap
        logger.info(
            "Act %d exceeded budget guard (%d > %d chars, excess=%d); regenerating more concisely (attempt=%d/%d).",
            act.act_index + 1,
            best_chars,
            guard_cap,
            excess,
            attempt + 1,
            MAX_DIALOGUE_CORRECTION_ATTEMPTS,
        )
        feedback = (
            f"CORRECTION ATTEMPT {attempt + 1}: Previous draft was {best_chars} chars, "
            f"exceeding this act's {guard_cap}-char cap by {excess} chars. Keep both hosts, "
            "the plot beats, and the discussion objective, but tighten every turn so the total "
            f"stays under {int(round(guard_cap * 0.92))} chars."
        )
        last_error = PodcastScriptValidationError(budget_error or "Act exceeded budget.")

    # If we got a valid (non-truncated, both-hosts, right-language) best candidate,
    # return it so the episode-level check can judge whether total episode fits!
    if best_turns is not None:
        return best_turns
    assert last_error is not None
    raise last_error


def _tighten_act_once(
    sarvam_client: SarvamClient,
    *,
    book_brief: str,
    outline: EpisodeOutline,
    act: EpisodeOutlineAct,
    current_turns: list[dict[str, str | None]],
    direction: Literal["shorten", "expand"],
    target_min_chars: int,
    target_max_chars: int,
    episode_min_chars: int,
    episode_max_chars: int,
    other_acts_chars: int,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
) -> list[dict[str, str | None]] | None:
    """Single bounded evidence-based edit for one act; returns None if invalid."""
    spec = get_language_spec(language_code)
    lang_directive = build_response_language_instruction(spec.code)
    host_a, host_b = hosts
    current_chars = _act_dialogue_char_count(current_turns)
    action = "SHORTEN" if direction == "shorten" else "EXPAND"
    guidance = (
        "Tighten phrasing and cut repetition while keeping ALL key story beats, themes, "
        "character analysis, and natural two-host back-and-forth. Do NOT end abruptly."
        if direction == "shorten"
        else "Deepen literary analysis, follow-up questions, and character/theme exploration "
        "grounded strictly in <book_notes>. Keep both hosts conversing naturally."
    )
    system_prompt = (
        "You are editing one act of a two-host literary podcast script to match its target budget.\n"
        f"{lang_directive}\n"
        f"- host_a ({host_a.name}, {PODCAST_HOST_A_ARCHETYPE}): {host_a.personality}\n"
        f"- host_b ({host_b.name}, {PODCAST_HOST_B_ARCHETYPE}): {host_b.personality}\n"
        f"TASK: {action} this act.\n{guidance}\n"
        "- Both host_a and host_b MUST speak.\n"
        "- Keep JSON keys strictly in English. Return ONLY valid JSON:\n"
        '{"turns": [{"host": "host_a", "text": "...", "delivery": "warm"}]}'
    )
    user_content = (
        f"Episode: {outline.title} | Act {act.act_index + 1} of {len(outline.acts)}: {act.title}\n"
        f"COMPLETE EPISODE Budget: {episode_min_chars}–{episode_max_chars} chars.\n"
        f"Other acts total: {other_acts_chars} chars.\n"
        f"Current act length: {current_chars} chars.\n"
        f"TARGET new length for THIS act: {target_min_chars}–{target_max_chars} chars.\n\n"
        "<current_act_turns>\n"
        f"{json.dumps({'turns': current_turns}, ensure_ascii=False)}\n"
        "</current_act_turns>\n\n"
        "<book_notes>\n"
        f"{book_brief}\n"
        "</book_notes>\n\n"
        "Return ONLY the adjusted act dialogue JSON."
    )
    try:
        raw = sarvam_client.run_text_completion(
            system_prompt=system_prompt,
            user_content=user_content,
            max_tokens=min(sarvam_client.max_tokens, DIALOGUE_MAX_TOKENS),
        )
        classified = classify_json_response(raw)
        if classified.kind == "repairable_syntax":
            parsed = _repair_json_syntax(
                sarvam_client,
                raw_invalid=raw,
                context_label=f"act {act.act_index + 1} length edit",
                schema_hint='{"turns": [{"host": "host_a", "text": "...", "delivery": "..."}]}',
            )
            candidate = _parse_act_turns_value(parsed, act_index=act.act_index, act_title=act.title)
        else:
            candidate = _parse_act_turns_json(raw, act_index=act.act_index, act_title=act.title)
        _validate_single_act(candidate, act_index=act.act_index, language_code=language_code)
        return candidate
    except (PodcastScriptValidationError, SarvamServiceError):
        return None


# ---------------------------------------------------------------------------
# Final assembly, validation & atomic persistence
# ---------------------------------------------------------------------------


def assemble_and_validate_script(
    *,
    outline: EpisodeOutline,
    raw_acts_turns: list[list[dict[str, str | None]]],
    duration_preset: DurationPreset,
    language_code: str,
    hosts: tuple[PodcastHostSpec, PodcastHostSpec],
    chars_per_minute: float | None = None,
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

    acts: list[PodcastActSchema] = []
    all_turns: list[PodcastTurnSchema] = []
    seen_roles: set[str] = set()
    global_idx = 0

    for act_outline, raw_turns in zip(outline.acts, raw_acts_turns, strict=True):
        if not act_outline.title.strip():
            raise PodcastScriptValidationError(f"Act {act_outline.act_index + 1} is missing a title.")
        if len(act_outline.title) > ACT_TITLE_MAX_CHARS:
            raise PodcastScriptValidationError(
                f"Act {act_outline.act_index + 1} title exceeds {ACT_TITLE_MAX_CHARS} chars."
            )
        if len(act_outline.summary) > ACT_SUMMARY_MAX_CHARS:
            raise PodcastScriptValidationError(
                f"Act {act_outline.act_index + 1} summary exceeds {ACT_SUMMARY_MAX_CHARS} chars."
            )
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

    min_chars, max_chars = get_target_char_bounds(
        preset_spec,
        spec.code,
        chars_per_minute=chars_per_minute,
    )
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

    estimated_seconds = estimate_duration_seconds(
        total_chars,
        spec.code,
        chars_per_minute=chars_per_minute,
    )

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
    """Atomically persist validated script JSON and upsert ordered PodcastSegment rows."""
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


# ---------------------------------------------------------------------------
# Draft caching & resumable high-level orchestration
# ---------------------------------------------------------------------------


def _draft_fingerprint(
    *,
    notes_cache_key: str,
    preset: DurationPreset,
    language_code: str,
    host_pair_key: str,
    brief_seed: str,
) -> str:
    payload = json.dumps(
        [notes_cache_key, preset, language_code, host_pair_key, brief_seed],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _outline_to_dict(outline: EpisodeOutline) -> dict[str, Any]:
    return {
        "title": outline.title,
        "description": outline.description,
        "acts": [
            {
                "act_index": act.act_index,
                "title": act.title,
                "summary": act.summary,
                "objective": act.objective,
                "key_elements": list(act.key_elements),
                "depth": act.depth,
                "target_chars_min": act.target_chars_min,
                "target_chars_max": act.target_chars_max,
                "target_turns_min": act.target_turns_min,
                "target_turns_max": act.target_turns_max,
            }
            for act in outline.acts
        ],
    }


def _load_script_draft(
    *,
    episode: PodcastEpisode,
    fingerprint: str,
    preset_spec: DurationPresetSpec,
    language_code: str,
    chars_per_minute: float | None = None,
) -> tuple[str, EpisodeOutline, list[list[dict[str, str | None]]]] | None:
    raw = episode.draft_generation_json
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") not in (1, DRAFT_VERSION):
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
        outline = _validate_outline_payload(
            outline_raw,
            preset_spec,
            language_code,
            chars_per_minute=chars_per_minute,
        )
    except PodcastScriptValidationError:
        return None
    if len(acts_raw) > len(outline.acts):
        return None
    acts: list[list[dict[str, str | None]]] = []
    for idx, act_turns in enumerate(acts_raw):
        if not isinstance(act_turns, list):
            return None
        try:
            acts.append(
                _parse_act_turns_value(
                    {"turns": act_turns},
                    act_index=idx,
                    act_title=outline.acts[idx].title,
                )
            )
        except PodcastScriptValidationError:
            return None
    return brief, outline, acts


def _save_script_draft(
    db: Session,
    *,
    episode: PodcastEpisode,
    fingerprint: str,
    notes_cache_key: str,
    brief: str,
    outline: EpisodeOutline,
    acts: list[list[dict[str, str | None]]],
) -> None:
    episode.notes_cache_key = notes_cache_key
    episode.draft_generation_json = json.dumps(
        {
            "version": DRAFT_VERSION,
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
    """Orchestrate budget-first, act-by-act, resumable podcast script generation."""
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
    source_text = _extract_book_text_str(full_book_text)
    cpm = calibrate_chars_per_minute(
        db,
        language_code=spec.code,
        host_pair_key=pair_key,
    )
    notes_cache_key = _compute_notes_cache_key(
        book_id=book.id,
        source_text=source_text,
        response_language=spec.code,
        model_hint=settings.sarvam_model,
    )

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
            notes_cache_key=notes_cache_key,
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
            notes_cache_key=notes_cache_key,
            preset=preset_spec.preset,
            language_code=spec.code,
            host_pair_key=pair_key,
            brief_seed=precomputed_brief or "",
        )
        draft = (
            _load_script_draft(
                episode=episode,
                fingerprint=fingerprint,
                preset_spec=preset_spec,
                language_code=spec.code,
                chars_per_minute=cpm,
            )
            if draft_enabled
            else None
        )

        if draft is not None:
            brief, outline, raw_acts_turns = draft
            logger.info(
                "Resuming podcast script draft (episode_id=%s, completed_acts=%d/%d)",
                episode.id,
                len(raw_acts_turns),
                len(outline.acts),
            )
        else:
            brief = (
                precomputed_brief.strip()
                if precomputed_brief and precomputed_brief.strip()
                else generate_book_brief(
                    sarvam_client,
                    text=source_text,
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
                chars_per_minute=cpm,
            )
            raw_acts_turns = []
            if draft_enabled:
                _save_script_draft(
                    db,
                    episode=episode,
                    fingerprint=fingerprint,
                    notes_cache_key=notes_cache_key,
                    brief=brief,
                    outline=outline,
                    acts=[],
                )

        # Generate any remaining acts one by one, saving each valid act immediately.
        prior_tail: list[PodcastTurnSchema] = []
        prior_summary: str | None = None
        chars_used_so_far = 0
        for act_index, act in enumerate(outline.acts):
            if act_index < len(raw_acts_turns):
                turns = raw_acts_turns[act_index]
            else:
                turns = _generate_act_with_budget_guard(
                    sarvam_client,
                    book_brief=brief,
                    book_title=book.title,
                    outline=outline,
                    act=act,
                    duration_preset=preset_spec.preset,
                    language_code=spec.code,
                    hosts=hosts,
                    previous_act_tail=prior_tail,
                    previous_act_summary=prior_summary,
                    chars_used_so_far=chars_used_so_far,
                    chars_per_minute=cpm,
                )
                raw_acts_turns.append(turns)
                if draft_enabled:
                    _save_script_draft(
                        db,
                        episode=episode,
                        fingerprint=fingerprint,
                        notes_cache_key=notes_cache_key,
                        brief=brief,
                        outline=outline,
                        acts=raw_acts_turns,
                    )

            chars_used_so_far += _act_dialogue_char_count(turns) + (1 if act_index > 0 else 0)
            prior_summary = act.summary
            prior_tail = [
                PodcastTurnSchema(
                    index=0,
                    act_index=act.act_index,
                    section_title=act.title[:ACT_TITLE_MAX_CHARS],
                    host=t["host"],  # type: ignore[arg-type]
                    host_name=hosts[0].name if t["host"] == "host_a" else hosts[1].name,
                    speaker_id=hosts[0].speaker if t["host"] == "host_a" else hosts[1].speaker,
                    text=t["text"] or "",
                )
                for t in turns[-2:]
            ]

        # Validate complete episode; if slightly outside bounds, run bounded
        # evidence-based single-act edits (accepting useful partial reductions).
        min_chars, max_chars = get_target_char_bounds(
            preset_spec,
            spec.code,
            chars_per_minute=cpm,
        )
        script: PodcastScriptSchema | None = None
        for adjust_attempt in range(MAX_LENGTH_CORRECTION_ATTEMPTS + 1):
            try:
                script = assemble_and_validate_script(
                    outline=outline,
                    raw_acts_turns=raw_acts_turns,
                    duration_preset=preset_spec.preset,
                    language_code=spec.code,
                    hosts=hosts,
                    chars_per_minute=cpm,
                )
                break
            except PodcastScriptValidationError as val_exc:
                is_length_error = "Script length (" in val_exc.message
                if not is_length_error or adjust_attempt >= MAX_LENGTH_CORRECTION_ATTEMPTS:
                    raise

                act_lengths = [_act_dialogue_char_count(at) for at in raw_acts_turns]
                total_chars = sum(act_lengths) + max(0, len(act_lengths) - 1)
                direction: Literal["shorten", "expand"] = (
                    "shorten" if total_chars > max_chars else "expand"
                )
                # Pick act with largest excess over its pre-allocated target (or shortest when expanding).
                target_idx = (
                    max(
                        range(len(act_lengths)),
                        key=lambda i: act_lengths[i] - (outline.acts[i].target_chars_max or 0),
                    )
                    if direction == "shorten"
                    else min(range(len(act_lengths)), key=lambda i: act_lengths[i])
                )
                other_chars = sum(
                    length for idx, length in enumerate(act_lengths) if idx != target_idx
                ) + max(0, len(act_lengths) - 1)
                margin = max(20, int((max_chars - min_chars) * 0.04))
                if direction == "shorten":
                    safe_min = max(1, min_chars - other_chars)
                    safe_max = max(safe_min, max_chars - other_chars - margin)
                else:
                    safe_min = max(1, min_chars - other_chars + margin)
                    safe_max = max(safe_min, max_chars - other_chars)

                candidate = _tighten_act_once(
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
                    language_code=spec.code,
                    hosts=hosts,
                )
                if candidate is None:
                    logger.warning(
                        "Episode %s adjustment returned invalid output; keeping original act %d",
                        direction,
                        target_idx + 1,
                    )
                    continue

                before_len = act_lengths[target_idx]
                after_len = _act_dialogue_char_count(candidate)
                # Evidence-based gate: accept ANY strictly improved valid replacement
                # (never discard a helpful partial reduction like 4544 -> 3600!).
                improved = (
                    after_len < before_len
                    if direction == "shorten"
                    else after_len > before_len
                )
                if improved:
                    logger.info(
                        "Accepted evidence-based %s edit on act %d (%d -> %d chars, delta=%d)",
                        direction,
                        target_idx + 1,
                        before_len,
                        after_len,
                        after_len - before_len,
                    )
                    raw_acts_turns[target_idx] = candidate
                    if draft_enabled:
                        _save_script_draft(
                            db,
                            episode=episode,
                            fingerprint=fingerprint,
                            notes_cache_key=notes_cache_key,
                            brief=brief,
                            outline=outline,
                            acts=raw_acts_turns,
                        )
                else:
                    logger.info(
                        "Rejected non-improving %s edit on act %d (%d -> %d chars)",
                        direction,
                        target_idx + 1,
                        before_len,
                        after_len,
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
