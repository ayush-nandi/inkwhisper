"""Phase 11.3A: Podcast Audio Synthesis Engine.

Converts validated, persisted PodcastSegment turns into private, cached,
verified native MP3 audio units using Sarvam Bulbul v4 Flash and each segment's
stored speaker_id.

Strictly scoped to segment synthesis:
- Oversized turns are split at natural paragraph / sentence / phrase / word
  boundaries and persisted as independently retryable MP3 subchunks plus a
  private JSON manifest (no extra DB table or migration required).
- Uses PostgreSQL/SQLite row-level conditional lease updates on
  `PodcastEpisode.locked_until` (no in-memory locks) so concurrent serverless
  invocations cannot synthesize the same episode simultaneously.
- Processes a bounded number of segments/subchunks per invocation and commits
  each completed unit immediately for resumable execution.
- Transitions completed synthesis jobs to `finalizing` (NOT `ready`). Final
  episode assembly belongs to Phase 11.3B.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.languages import (
    get_language_spec,
    resolve_podcast_hosts,
    validate_tts_speaker_for_language,
)
from app.models.podcast import PodcastEpisode, PodcastSegment
from app.services.sarvam_tts import SarvamTtsClient, SarvamTtsError
from app.services.storage import (
    JSON_MEDIA_TYPE,
    MP3_MEDIA_TYPE,
    StorageBackend,
    StorageError,
    StorageNotFoundError,
    _sanitize_error_text,
    build_podcast_segment_audio_key,
    build_podcast_segment_manifest_key,
    build_podcast_segment_part_key,
    compute_podcast_segment_cache_hash,
)

logger = logging.getLogger(__name__)

# Support Latin sentence terminators and Indic danda / double-danda.
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।॥])\s+|(?<=[.!?।॥][\"'”’)\]])\s+")
# Natural phrase pause separators for oversized sentences before falling back to words.
_PHRASE_SPLIT_RE = re.compile(r"(?<=[,;:—–])\s+")

# MPEG Layer III bitrate tables (kbps) indexed by (version_group, bitrate_index).
# Version group: "v1" = MPEG-1; "v2" = MPEG-2 / MPEG-2.5.
_MP3_BITRATES_KBPS: dict[str, tuple[int, ...]] = {
    "v1": (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0),
    "v2": (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0),
}
# Sample rate table (Hz) indexed by MPEG version ID bits (0=2.5, 2=2, 3=1).
_MP3_SAMPLE_RATES_HZ: dict[int, tuple[int, ...]] = {
    0: (11025, 12000, 8000, 0),
    2: (22050, 24000, 16000, 0),
    3: (44100, 48000, 32000, 0),
}

PODCAST_AUDIO_MANIFEST_VERSION = "podcast-segment-manifest-v1"
DEFAULT_LEASE_SECONDS = 120
DEFAULT_MAX_SEGMENTS_PER_BATCH = 3
DEFAULT_MAX_SUBCHUNKS_PER_BATCH = 6
_SYNTHESIZABLE_EPISODE_STATUSES = ("synthesizing", "failed")


class PodcastAudioError(Exception):
    """Base error for podcast segment synthesis failures."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class PodcastAudioNotFoundError(PodcastAudioError):
    def __init__(self, message: str = "Podcast episode not found.") -> None:
        super().__init__(message, status_code=404)


class PodcastAudioLockedError(PodcastAudioError):
    def __init__(
        self,
        message: str = "Podcast episode audio synthesis is already running.",
    ) -> None:
        super().__init__(message, status_code=409)


class PodcastAudioStateError(PodcastAudioError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=409)


class PodcastAudioValidationError(PodcastAudioError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=422)


@dataclass(frozen=True)
class Mp3Inspection:
    """Validated metadata parsed directly from MPEG Layer III frame headers."""

    duration_seconds: float
    frame_count: int
    sample_rate_hz: int
    bitrate_kbps: int
    size_bytes: int


@dataclass(frozen=True)
class SegmentSynthesisResult:
    segment_id: UUID
    segment_index: int
    storage_key: str
    duration_seconds: float
    part_count: int
    reused_cached_parts: int
    synthesized_parts: int


@dataclass(frozen=True)
class PodcastAudioBatchResult:
    episode_id: UUID
    status: str
    processed_segments: int
    reused_cached_parts: int
    synthesized_parts: int
    progress_current: int
    progress_total: int
    has_more: bool
    all_segments_ready: bool
    failed_segment_index: int | None = None
    error_message: str | None = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _skip_id3v2_tag(data: bytes) -> int:
    """Return byte offset immediately after an ID3v2 header, if present."""
    if len(data) >= 10 and data[:3] == b"ID3":
        # Synchsafe 28-bit integer size stored in bytes 6..9.
        size = (
            ((data[6] & 0x7F) << 21)
            | ((data[7] & 0x7F) << 14)
            | ((data[8] & 0x7F) << 7)
            | (data[9] & 0x7F)
        )
        offset = 10 + size
        if data[5] & 0x10:  # optional 10-byte footer flag
            offset += 10
        return min(offset, len(data))
    return 0


def inspect_mp3_bytes(data: bytes) -> Mp3Inspection:
    """Validate native MP3 bytes and compute duration without FFmpeg.

    Walks MPEG Layer III frame headers (supports MPEG-1, MPEG-2, MPEG-2.5,
    CBR and VBR) and rejects empty or non-MP3 payloads.
    """
    if not data or len(data) < 4:
        raise PodcastAudioError("MP3 audio payload is empty or truncated.", status_code=502)

    offset = _skip_id3v2_tag(data)
    data_len = len(data)
    frame_count = 0
    total_duration = 0.0
    first_sample_rate = 0
    first_bitrate = 0

    # Allow skipping a tiny amount of leading padding before the first sync word.
    while offset + 4 <= data_len:
        if data[offset] != 0xFF or (data[offset + 1] & 0xE0) != 0xE0:
            if frame_count == 0:
                offset += 1
                if offset > 4096:
                    break
                continue
            # Ignore trailing ID3v1 tag (`TAG`) or padding after valid frames.
            if data[offset : offset + 3] == b"TAG":
                break
            offset += 1
            continue

        b1 = data[offset + 1]
        b2 = data[offset + 2]
        version_id = (b1 >> 3) & 0x03
        layer_bits = (b1 >> 1) & 0x03
        bitrate_idx = (b2 >> 4) & 0x0F
        sample_rate_idx = (b2 >> 2) & 0x03
        padding = (b2 >> 1) & 0x01

        # layer_bits == 1 means Layer III; version_id == 1 is reserved.
        if (
            version_id == 1
            or layer_bits != 1
            or bitrate_idx in (0, 15)
            or sample_rate_idx == 3
        ):
            if frame_count == 0:
                offset += 1
                continue
            break

        version_group = "v1" if version_id == 3 else "v2"
        bitrate_kbps = _MP3_BITRATES_KBPS[version_group][bitrate_idx]
        sample_rate_hz = _MP3_SAMPLE_RATES_HZ[version_id][sample_rate_idx]
        if bitrate_kbps <= 0 or sample_rate_hz <= 0:
            break

        samples_per_frame = 1152 if version_id == 3 else 576
        coeff = 144000 if version_id == 3 else 72000
        frame_length = (coeff * bitrate_kbps) // sample_rate_hz + padding
        if frame_length <= 0 or offset + frame_length > data_len:
            if frame_count == 0:
                raise PodcastAudioError(
                    "MP3 audio stream contains an incomplete frame.",
                    status_code=502,
                )
            break

        if frame_count == 0:
            first_sample_rate = sample_rate_hz
            first_bitrate = bitrate_kbps

        total_duration += samples_per_frame / sample_rate_hz
        frame_count += 1
        offset += frame_length

    if frame_count == 0:
        raise PodcastAudioError(
            "Audio payload does not contain valid MPEG Layer III (MP3) frames.",
            status_code=502,
        )

    return Mp3Inspection(
        duration_seconds=round(total_duration, 3),
        frame_count=frame_count,
        sample_rate_hz=first_sample_rate,
        bitrate_kbps=first_bitrate,
        size_bytes=data_len,
    )


def _split_words_exact(text: str, max_chars: int) -> list[str]:
    pieces: list[str] = []
    current_words: list[str] = []
    current_len = 0

    for word in text.split():
        if len(word) > max_chars:
            if current_words:
                pieces.append(" ".join(current_words))
                current_words = []
                current_len = 0
            for start in range(0, len(word), max_chars):
                pieces.append(word[start : start + max_chars])
            continue
        sep = 1 if current_words else 0
        if current_len + sep + len(word) <= max_chars:
            current_words.append(word)
            current_len += sep + len(word)
        else:
            pieces.append(" ".join(current_words))
            current_words = [word]
            current_len = len(word)

    if current_words:
        pieces.append(" ".join(current_words))
    return pieces


def _pack_units(units: list[str], max_chars: int, separator: str = " ") -> list[str]:
    packed: list[str] = []
    current: list[str] = []
    current_len = 0
    sep_len = len(separator)

    def flush() -> None:
        nonlocal current, current_len
        if current:
            packed.append(separator.join(current))
            current = []
            current_len = 0

    for unit in units:
        if len(unit) <= max_chars:
            extra = sep_len if current else 0
            if current_len + extra + len(unit) <= max_chars:
                current.append(unit)
                current_len += extra + len(unit)
            else:
                flush()
                current.append(unit)
                current_len = len(unit)
        else:
            flush()
            packed.append(unit)
    flush()
    return packed


def _split_oversized_sentence(sentence: str, max_chars: int) -> list[str]:
    """Split a long sentence at phrase boundaries (`,;:—–`) before words."""
    phrases = [p.strip() for p in _PHRASE_SPLIT_RE.split(sentence) if p.strip()]
    if len(phrases) <= 1:
        return _split_words_exact(sentence, max_chars)

    packed = _pack_units(phrases, max_chars, separator=" ")
    result: list[str] = []
    for piece in packed:
        if len(piece) <= max_chars:
            result.append(piece)
        else:
            result.extend(_split_words_exact(piece, max_chars))
    return result


def split_dialogue_for_mp3(text: str, max_chars: int) -> list[str]:
    """Split dialogue text into ordered chunks <= `max_chars` without truncation.

    Priority order:
    1. Paragraph boundaries (`\\n\\n`)
    2. Sentence boundaries (Latin `.!?` and Indic `।॥`)
    3. Phrase boundaries (`,;:—–`)
    4. Word boundaries (hard slice only for single tokens longer than `max_chars`)
    Preserves punctuation, spoken meaning, and exact non-whitespace content.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")

    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    chunks: list[str] = []
    current_paras: list[str] = []
    current_len = 0

    def flush_paras() -> None:
        nonlocal current_paras, current_len
        if current_paras:
            chunks.append("\n\n".join(current_paras))
            current_paras = []
            current_len = 0

    for para in paragraphs:
        if len(para) <= max_chars:
            sep = 2 if current_paras else 0
            if current_len + sep + len(para) <= max_chars:
                current_paras.append(para)
                current_len += sep + len(para)
            else:
                flush_paras()
                current_paras.append(para)
                current_len = len(para)
            continue

        flush_paras()
        sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(para) if s.strip()]
        packed_sentences = _pack_units(sentences, max_chars, separator=" ")
        for piece in packed_sentences:
            if len(piece) <= max_chars:
                chunks.append(piece)
            else:
                chunks.extend(_split_oversized_sentence(piece, max_chars))

    flush_paras()
    return chunks


def validate_segment_speaker(
    *,
    episode: PodcastEpisode,
    segment: PodcastSegment,
    model: str,
) -> tuple[str, str]:
    """Validate stored `segment.speaker_id` against `episode.language_code`'s host pair.

    Never infers or silently substitutes a different speaker from `host_role`.
    """
    try:
        spec = get_language_spec(episode.language_code)
        host_a, host_b = resolve_podcast_hosts(spec.code, model=model)
        expected_speaker = (
            host_a.speaker
            if segment.host_role == "host_a"
            else host_b.speaker
            if segment.host_role == "host_b"
            else None
        )
        if expected_speaker is None:
            raise PodcastAudioValidationError(
                f"Segment {segment.segment_index} has invalid host role '{segment.host_role}'."
            )
        stored_speaker = (segment.speaker_id or "").strip()
        validated_speaker = validate_tts_speaker_for_language(
            stored_speaker,
            spec.code,
            model=model,
        )
    except ValueError as exc:
        raise PodcastAudioValidationError(str(exc)) from exc

    if validated_speaker != expected_speaker:
        raise PodcastAudioValidationError(
            f"Segment {segment.segment_index} speaker '{validated_speaker}' does not match "
            f"registered {segment.host_role} voice '{expected_speaker}' for {spec.code}."
        )
    return spec.code, validated_speaker


def _read_cached_valid_mp3(storage: StorageBackend, object_key: str) -> Mp3Inspection | None:
    try:
        existing = storage.read_object(object_key)
    except StorageNotFoundError:
        return None
    try:
        return inspect_mp3_bytes(existing)
    except PodcastAudioError:
        logger.warning("Ignoring corrupt cached MP3 object (key=%s)", object_key)
        return None


def _upload_and_verify_mp3(
    storage: StorageBackend,
    *,
    object_key: str,
    audio_bytes: bytes,
) -> Mp3Inspection:
    inspection = inspect_mp3_bytes(audio_bytes)
    storage.put_object(object_key, audio_bytes, MP3_MEDIA_TYPE, upsert=True)
    readback = storage.read_object(object_key)
    if len(readback) != len(audio_bytes) or readback != audio_bytes:
        raise StorageError(
            "Stored MP3 object failed read-back integrity verification.",
            status_code=502,
        )
    return inspection


def _upload_and_verify_manifest(
    storage: StorageBackend,
    *,
    object_key: str,
    manifest: dict[str, object],
) -> None:
    raw = json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode("utf-8")
    storage.put_object(object_key, raw, JSON_MEDIA_TYPE, upsert=True)
    readback = storage.read_object(object_key)
    if readback != raw:
        raise StorageError(
            "Stored segment manifest failed read-back integrity verification.",
            status_code=502,
        )


def _acquire_episode_lease(
    db: Session,
    *,
    episode_id: UUID,
    owner_id: UUID,
    lease_seconds: int,
) -> PodcastEpisode:
    """Atomically acquire a DB-backed lease (safe across concurrent serverless requests)."""
    episode = db.get(PodcastEpisode, episode_id)
    if episode is None or episode.owner_id != owner_id:
        raise PodcastAudioNotFoundError()

    if episode.status not in _SYNTHESIZABLE_EPISODE_STATUSES:
        raise PodcastAudioStateError(
            f"Episode is in state '{episode.status}' and cannot run audio synthesis."
        )
    if episode.status == "failed" and episode.failed_stage not in (None, "synthesizing"):
        raise PodcastAudioStateError(
            f"Episode failed during '{episode.failed_stage}', not audio synthesis."
        )

    now = _utcnow()
    lease_until = now + timedelta(seconds=lease_seconds)

    result = db.execute(
        update(PodcastEpisode)
        .where(
            and_(
                PodcastEpisode.id == episode_id,
                PodcastEpisode.owner_id == owner_id,
                PodcastEpisode.status.in_(_SYNTHESIZABLE_EPISODE_STATUSES),
                or_(
                    PodcastEpisode.locked_until.is_(None),
                    PodcastEpisode.locked_until < now,
                ),
            )
        )
        .values(
            locked_until=lease_until,
            status="synthesizing",
            failed_stage=None,
            error_message=None,
            attempt_count=PodcastEpisode.attempt_count + 1,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        raise PodcastAudioLockedError()

    db.commit()
    db.refresh(episode)
    return episode


def _renew_episode_lease(db: Session, *, episode_id: UUID, lease_seconds: int) -> None:
    db.execute(
        update(PodcastEpisode)
        .where(PodcastEpisode.id == episode_id)
        .values(locked_until=_utcnow() + timedelta(seconds=lease_seconds))
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _release_episode_lease(db: Session, *, episode_id: UUID) -> None:
    try:
        db.execute(
            update(PodcastEpisode)
            .where(PodcastEpisode.id == episode_id)
            .values(locked_until=None)
            .execution_options(synchronize_session=False)
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("Failed to release podcast episode lease (episode_id=%s)", episode_id)


def _safe_error_message(exc: Exception) -> str:
    raw = getattr(exc, "message", None) or str(exc) or type(exc).__name__
    return _sanitize_error_text(str(raw))[:480]


def synthesize_podcast_segment(
    *,
    episode: PodcastEpisode,
    segment: PodcastSegment,
    settings: Settings,
    tts_client: SarvamTtsClient,
    storage: StorageBackend,
    max_new_tts_calls: int | None = None,
) -> tuple[SegmentSynthesisResult | None, int, int]:
    """Synthesize or reuse cached MP3 audio for one PodcastSegment.

    Returns `(result_or_none_if_budget_paused, reused_parts, synthesized_parts)`.
    If `max_new_tts_calls` is reached mid-turn on an oversized multi-part segment,
    already-uploaded subchunks stay cached privately so the next invocation
    resumes without regenerating them.
    """
    model = settings.sarvam_tts_model.strip()
    language_code, speaker_id = validate_segment_speaker(
        episode=episode,
        segment=segment,
        model=model,
    )
    max_chars = min(settings.sarvam_tts_max_chars_per_chunk, tts_client.max_chars_per_chunk)
    parts = split_dialogue_for_mp3(segment.text, max_chars)
    if not parts:
        raise PodcastAudioValidationError(
            f"Segment {segment.segment_index} has empty dialogue text."
        )

    parent_hash = compute_podcast_segment_cache_hash(
        episode_id=episode.id,
        segment_id=segment.id,
        text=segment.text,
        language_code=language_code,
        speaker_id=speaker_id,
        model=model,
        output_format="mp3",
    )

    # Single-chunk segment (normal case).
    if len(parts) == 1:
        object_key = build_podcast_segment_audio_key(
            episode.book_id,
            episode.id,
            segment.segment_index,
            parent_hash,
        )
        cached = _read_cached_valid_mp3(storage, object_key)
        if cached is not None:
            return (
                SegmentSynthesisResult(
                    segment_id=segment.id,
                    segment_index=segment.segment_index,
                    storage_key=object_key,
                    duration_seconds=cached.duration_seconds,
                    part_count=1,
                    reused_cached_parts=1,
                    synthesized_parts=0,
                ),
                1,
                0,
            )

        if max_new_tts_calls is not None and max_new_tts_calls <= 0:
            return None, 0, 0

        mp3_bytes = tts_client.synthesize_mp3_chunk(
            parts[0],
            language_code=language_code,
            speaker=speaker_id,
            chunk_index=1,
            total_chunks=1,
        )
        inspection = _upload_and_verify_mp3(
            storage,
            object_key=object_key,
            audio_bytes=mp3_bytes,
        )
        return (
            SegmentSynthesisResult(
                segment_id=segment.id,
                segment_index=segment.segment_index,
                storage_key=object_key,
                duration_seconds=inspection.duration_seconds,
                part_count=1,
                reused_cached_parts=0,
                synthesized_parts=1,
            ),
            0,
            1,
        )

    # Oversized segment: cache & verify each subchunk independently + manifest.
    manifest_key = build_podcast_segment_manifest_key(
        episode.book_id,
        episode.id,
        segment.segment_index,
        parent_hash,
    )
    part_entries: list[dict[str, object]] = []
    reused_count = 0
    synthesized_count = 0
    total_duration = 0.0

    for part_idx, part_text in enumerate(parts):
        part_hash = compute_podcast_segment_cache_hash(
            episode_id=episode.id,
            segment_id=segment.id,
            text=part_text,
            language_code=language_code,
            speaker_id=speaker_id,
            model=model,
            output_format="mp3",
            part_index=part_idx,
        )
        part_key = build_podcast_segment_part_key(
            episode.book_id,
            episode.id,
            segment.segment_index,
            parent_hash,
            part_idx,
            part_hash,
        )
        cached = _read_cached_valid_mp3(storage, part_key)
        if cached is not None:
            inspection = cached
            reused_count += 1
        else:
            if max_new_tts_calls is not None and synthesized_count >= max_new_tts_calls:
                return None, reused_count, synthesized_count
            mp3_bytes = tts_client.synthesize_mp3_chunk(
                part_text,
                language_code=language_code,
                speaker=speaker_id,
                chunk_index=part_idx + 1,
                total_chunks=len(parts),
            )
            inspection = _upload_and_verify_mp3(
                storage,
                object_key=part_key,
                audio_bytes=mp3_bytes,
            )
            synthesized_count += 1

        total_duration += inspection.duration_seconds
        part_entries.append(
            {
                "index": part_idx,
                "hash": part_hash,
                "key": part_key,
                "size_bytes": inspection.size_bytes,
                "duration_seconds": inspection.duration_seconds,
            }
        )

    total_duration = round(total_duration, 3)
    manifest: dict[str, object] = {
        "schema_version": PODCAST_AUDIO_MANIFEST_VERSION,
        "episode_id": str(episode.id),
        "segment_id": str(segment.id),
        "segment_index": segment.segment_index,
        "language_code": language_code,
        "speaker_id": speaker_id,
        "model": model,
        "output_format": "mp3",
        "parent_hash": parent_hash,
        "part_count": len(part_entries),
        "total_duration_seconds": total_duration,
        "parts": part_entries,
    }
    _upload_and_verify_manifest(storage, object_key=manifest_key, manifest=manifest)

    return (
        SegmentSynthesisResult(
            segment_id=segment.id,
            segment_index=segment.segment_index,
            storage_key=manifest_key,
            duration_seconds=total_duration,
            part_count=len(part_entries),
            reused_cached_parts=reused_count,
            synthesized_parts=synthesized_count,
        ),
        reused_count,
        synthesized_count,
    )


def synthesize_episode_audio_batch(
    db: Session,
    *,
    episode_id: UUID,
    owner_id: UUID,
    settings: Settings,
    tts_client: SarvamTtsClient,
    storage: StorageBackend,
    max_segments: int = DEFAULT_MAX_SEGMENTS_PER_BATCH,
    max_subchunks: int = DEFAULT_MAX_SUBCHUNKS_PER_BATCH,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> PodcastAudioBatchResult:
    """Run one bounded, resumable, lease-protected MP3 synthesis batch.

    - Reuses any valid cached segment/subchunk audio before calling Sarvam.
    - Commits progress after every completed segment.
    - Never marks the episode `ready`; advances to `finalizing` once every
      segment has verified private MP3 audio so Phase 11.3B can assemble it.
    """
    if max_segments <= 0 or max_subchunks <= 0 or lease_seconds <= 0:
        raise PodcastAudioValidationError(
            "Batch limits and lease duration must be positive integers."
        )

    episode = _acquire_episode_lease(
        db,
        episode_id=episode_id,
        owner_id=owner_id,
        lease_seconds=lease_seconds,
    )

    try:
        segments = db.scalars(
            select(PodcastSegment)
            .where(PodcastSegment.episode_id == episode.id)
            .order_by(PodcastSegment.segment_index.asc())
        ).all()

        if not segments:
            raise PodcastAudioStateError(
                "Episode has no persisted dialogue segments to synthesize."
            )

        episode.progress_total = len(segments)
        ready_count = sum(1 for seg in segments if seg.status == "ready")
        episode.progress_current = ready_count
        db.commit()

        pending = [seg for seg in segments if seg.status != "ready"]
        if not pending:
            episode.status = "finalizing"
            episode.failed_stage = None
            episode.error_message = None
            db.commit()
            return PodcastAudioBatchResult(
                episode_id=episode.id,
                status=episode.status,
                processed_segments=0,
                reused_cached_parts=0,
                synthesized_parts=0,
                progress_current=ready_count,
                progress_total=len(segments),
                has_more=False,
                all_segments_ready=True,
            )

        processed = 0
        total_reused = 0
        total_synthesized = 0
        remaining_tts_budget = max_subchunks

        for segment in pending:
            if processed >= max_segments:
                break

            try:
                result, reused, synthesized = synthesize_podcast_segment(
                    episode=episode,
                    segment=segment,
                    settings=settings,
                    tts_client=tts_client,
                    storage=storage,
                    max_new_tts_calls=remaining_tts_budget,
                )
            except (PodcastAudioError, SarvamTtsError, StorageError) as exc:
                safe_msg = _safe_error_message(exc)
                db.rollback()
                segment.status = "failed"
                segment.error_message = safe_msg
                episode.status = "failed"
                episode.failed_stage = "synthesizing"
                episode.error_message = f"Segment {segment.segment_index}: {safe_msg}"[:950]
                episode.progress_current = ready_count
                episode.progress_total = len(segments)
                db.commit()
                return PodcastAudioBatchResult(
                    episode_id=episode.id,
                    status=episode.status,
                    processed_segments=processed,
                    reused_cached_parts=total_reused,
                    synthesized_parts=total_synthesized,
                    progress_current=ready_count,
                    progress_total=len(segments),
                    has_more=True,
                    all_segments_ready=False,
                    failed_segment_index=segment.segment_index,
                    error_message=safe_msg,
                )

            total_reused += reused
            total_synthesized += synthesized
            remaining_tts_budget = max(0, remaining_tts_budget - synthesized)

            if result is None:
                # Hit per-invocation TTS call budget mid-segment; subchunks already
                # uploaded stay cached privately for the next resumed invocation.
                break

            segment.status = "ready"
            segment.audio_storage_key = result.storage_key
            segment.duration_seconds = result.duration_seconds
            segment.error_message = None
            ready_count += 1
            processed += 1
            episode.progress_current = ready_count
            episode.progress_total = len(segments)
            db.commit()
            _renew_episode_lease(db, episode_id=episode.id, lease_seconds=lease_seconds)

            if remaining_tts_budget <= 0 and processed < len(pending):
                break

        all_ready = ready_count >= len(segments)
        if all_ready:
            episode.status = "finalizing"
            episode.failed_stage = None
            episode.error_message = None
        else:
            episode.status = "synthesizing"
        db.commit()

        return PodcastAudioBatchResult(
            episode_id=episode.id,
            status=episode.status,
            processed_segments=processed,
            reused_cached_parts=total_reused,
            synthesized_parts=total_synthesized,
            progress_current=ready_count,
            progress_total=len(segments),
            has_more=not all_ready,
            all_segments_ready=all_ready,
        )
    except (PodcastAudioError, SarvamTtsError, StorageError) as exc:
        db.rollback()
        safe_msg = _safe_error_message(exc)
        episode.status = "failed"
        episode.failed_stage = "synthesizing"
        episode.error_message = safe_msg[:950]
        db.commit()
        raise
    finally:
        _release_episode_lease(db, episode_id=episode.id)
