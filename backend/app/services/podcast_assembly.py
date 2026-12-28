"""Phase 11.3B: Podcast Episode Assembly & Finalization Service.

Selected architecture: Ordered private segment playlist manifest
(`podcast-episode-manifest-v1`) rather than raw physical MP3 concatenation.

Why playlist assembly instead of raw concatenation without FFmpeg:
- Local experiments confirmed naive concatenation stops parsing at embedded
  ID3v1/ID3v2 boundaries.
- Live Bulbul v4 Flash MP3 segments include encoder delay/padding bytes and
  lack Xing/Info seek headers, so raw frame concatenation risks clicks across
  bit-reservoir boundaries and imprecise scrubbing across browsers.
- Serving an ordered manifest of verified private MP3 objects avoids FFmpeg,
  preserves exact per-segment durations and instant act/turn seeking, stays
  tiny inside Vercel serverless functions, and lets the Phase 11.4 player
  insert natural speaker pauses cleanly without synthetic MP3 silence frames.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.languages import resolve_podcast_hosts
from app.models.podcast import PodcastEpisode, PodcastSegment
from app.schemas.podcast import PodcastScriptSchema
from app.services.podcast_audio import (
    DEFAULT_LEASE_SECONDS,
    PODCAST_AUDIO_MANIFEST_VERSION,
    PodcastAudioError,
    inspect_mp3_bytes,
)
from app.services.storage import (
    JSON_MEDIA_TYPE,
    StorageBackend,
    StorageError,
    StorageNotFoundError,
    _sanitize_error_text,
    build_podcast_episode_manifest_key,
    compute_podcast_episode_manifest_hash,
)

logger = logging.getLogger(__name__)

PODCAST_EPISODE_MANIFEST_VERSION = "podcast-episode-manifest-v1"
_FINALIZABLE_STATUSES = ("finalizing", "failed")


class PodcastAssemblyError(Exception):
    """Base error for episode assembly / finalization failures."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class PodcastAssemblyNotFoundError(PodcastAssemblyError):
    def __init__(self, message: str = "Podcast episode not found.") -> None:
        super().__init__(message, status_code=404)


class PodcastAssemblyLockedError(PodcastAssemblyError):
    def __init__(
        self,
        message: str = "Podcast episode processing is already running.",
    ) -> None:
        super().__init__(message, status_code=409)


class PodcastAssemblyStateError(PodcastAssemblyError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=409)


@dataclass(frozen=True)
class PodcastFinalizationResult:
    episode_id: UUID
    status: str
    manifest_key: str
    duration_seconds: float
    size_bytes: int
    segment_count: int
    part_count: int
    already_ready: bool = False


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _safe_error_message(exc: Exception) -> str:
    raw = getattr(exc, "message", None) or str(exc) or type(exc).__name__
    return _sanitize_error_text(str(raw))[:480]


def acquire_episode_stage_lease(
    db: Session,
    *,
    episode_id: UUID,
    owner_id: UUID,
    allowed_statuses: tuple[str, ...],
    allowed_failed_stages: tuple[str | None, ...],
    next_status: str,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> PodcastEpisode:
    """Atomically claim `PodcastEpisode.locked_until` for serverless concurrency safety."""
    episode = db.get(PodcastEpisode, episode_id)
    if episode is None or episode.owner_id != owner_id:
        raise PodcastAssemblyNotFoundError()

    if episode.status not in allowed_statuses:
        raise PodcastAssemblyStateError(
            f"Episode is in state '{episode.status}' and cannot enter '{next_status}'."
        )
    if episode.status == "failed" and episode.failed_stage not in allowed_failed_stages:
        raise PodcastAssemblyStateError(
            f"Episode failed during '{episode.failed_stage}', cannot enter '{next_status}'."
        )

    now = _utcnow()
    lease_until = now + timedelta(seconds=lease_seconds)

    result = db.execute(
        update(PodcastEpisode)
        .where(
            and_(
                PodcastEpisode.id == episode_id,
                PodcastEpisode.owner_id == owner_id,
                PodcastEpisode.status.in_(allowed_statuses),
                or_(
                    PodcastEpisode.locked_until.is_(None),
                    PodcastEpisode.locked_until < now,
                ),
            )
        )
        .values(
            locked_until=lease_until,
            status=next_status,
            failed_stage=None,
            error_message=None,
            attempt_count=PodcastEpisode.attempt_count + 1,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        raise PodcastAssemblyLockedError()

    db.commit()
    db.refresh(episode)
    return episode


def release_episode_stage_lease(db: Session, *, episode_id: UUID) -> None:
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


def _load_verified_episode_manifest(
    storage: StorageBackend,
    manifest_key: str,
) -> dict[str, object] | None:
    try:
        raw = storage.read_object(manifest_key)
    except (StorageNotFoundError, StorageError):
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if (
        isinstance(data, dict)
        and data.get("schema_version") == PODCAST_EPISODE_MANIFEST_VERSION
        and isinstance(data.get("segments"), list)
        and len(data["segments"]) > 0
    ):
        return data
    return None


def _resolve_and_verify_segment_parts(
    storage: StorageBackend,
    segment: PodcastSegment,
) -> tuple[list[dict[str, object]], float, int]:
    """Resolve a single MP3 or multi-part segment manifest and verify every object."""
    key = (segment.audio_storage_key or "").strip()
    if not key:
        raise PodcastAssemblyError(
            f"Segment {segment.segment_index} is missing its audio storage key.",
            status_code=422,
        )

    if key.lower().endswith(".json"):
        try:
            raw_manifest = storage.read_object(key)
        except StorageNotFoundError as exc:
            raise PodcastAssemblyError(
                f"Segment {segment.segment_index} manifest is missing from storage.",
                status_code=502,
            ) from exc
        try:
            manifest = json.loads(raw_manifest.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise PodcastAssemblyError(
                f"Segment {segment.segment_index} manifest is corrupt or unreadable.",
                status_code=502,
            ) from exc

        if (
            not isinstance(manifest, dict)
            or manifest.get("schema_version") != PODCAST_AUDIO_MANIFEST_VERSION
        ):
            raise PodcastAssemblyError(
                f"Segment {segment.segment_index} has an unsupported manifest schema.",
                status_code=502,
            )
        raw_parts = manifest.get("parts")
        if not isinstance(raw_parts, list) or not raw_parts:
            raise PodcastAssemblyError(
                f"Segment {segment.segment_index} manifest contains no audio parts.",
                status_code=502,
            )

        verified_parts: list[dict[str, object]] = []
        seg_duration = 0.0
        seg_size = 0
        for expected_idx, item in enumerate(raw_parts):
            if not isinstance(item, dict):
                raise PodcastAssemblyError(
                    f"Segment {segment.segment_index} part {expected_idx} is invalid.",
                    status_code=502,
                )
            part_key = str(item.get("key") or "").strip()
            part_idx = item.get("index")
            if part_idx != expected_idx or not part_key:
                raise PodcastAssemblyError(
                    f"Segment {segment.segment_index} manifest part ordering is invalid.",
                    status_code=502,
                )
            try:
                part_bytes = storage.read_object(part_key)
            except StorageNotFoundError as exc:
                raise PodcastAssemblyError(
                    f"Segment {segment.segment_index} part {expected_idx} is missing from storage.",
                    status_code=502,
                ) from exc
            try:
                inspection = inspect_mp3_bytes(part_bytes)
            except PodcastAudioError as exc:
                raise PodcastAssemblyError(
                    f"Segment {segment.segment_index} part {expected_idx} audio is corrupt.",
                    status_code=502,
                ) from exc
            seg_duration += inspection.duration_seconds
            seg_size += inspection.size_bytes
            verified_parts.append(
                {
                    "index": expected_idx,
                    "storage_key": part_key,
                    "duration_seconds": inspection.duration_seconds,
                    "size_bytes": inspection.size_bytes,
                    "sample_rate_hz": inspection.sample_rate_hz,
                    "bitrate_kbps": inspection.bitrate_kbps,
                    "frame_count": inspection.frame_count,
                }
            )
        return verified_parts, round(seg_duration, 3), seg_size

    # Single MP3 object.
    try:
        audio_bytes = storage.read_object(key)
    except StorageNotFoundError as exc:
        raise PodcastAssemblyError(
            f"Segment {segment.segment_index} audio object is missing from storage.",
            status_code=502,
        ) from exc
    try:
        inspection = inspect_mp3_bytes(audio_bytes)
    except PodcastAudioError as exc:
        raise PodcastAssemblyError(
            f"Segment {segment.segment_index} audio object is corrupt.",
            status_code=502,
        ) from exc

    return (
        [
            {
                "index": 0,
                "storage_key": key,
                "duration_seconds": inspection.duration_seconds,
                "size_bytes": inspection.size_bytes,
                "sample_rate_hz": inspection.sample_rate_hz,
                "bitrate_kbps": inspection.bitrate_kbps,
                "frame_count": inspection.frame_count,
            }
        ],
        inspection.duration_seconds,
        inspection.size_bytes,
    )


def _extract_script_metadata(
    episode: PodcastEpisode,
) -> tuple[str | None, float | None, dict[int, str]]:
    """Read optional episode description, estimated duration, and act summaries."""
    if not episode.script_json:
        return None, None, {}
    try:
        parsed = PodcastScriptSchema.model_validate_json(episode.script_json)
    except Exception:
        return None, None, {}
    act_summaries = {act.act_index: act.summary for act in parsed.acts}
    return parsed.description, parsed.estimated_duration_seconds, act_summaries


def assemble_and_finalize_episode(
    db: Session,
    *,
    episode_id: UUID,
    owner_id: UUID,
    settings: Settings,
    storage: StorageBackend,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> PodcastFinalizationResult:
    """Verify all synthesized MP3 segments and finalize a private episode manifest.

    Idempotent: if the episode is already `ready` with a valid verified manifest,
    returns immediately without modifying DB or rewriting storage.
    """
    existing_ep = db.get(PodcastEpisode, episode_id)
    if existing_ep is None or existing_ep.owner_id != owner_id:
        raise PodcastAssemblyNotFoundError()

    if existing_ep.status == "ready" and existing_ep.audio_storage_key:
        verified = _load_verified_episode_manifest(storage, existing_ep.audio_storage_key)
        if verified is not None:
            return PodcastFinalizationResult(
                episode_id=existing_ep.id,
                status="ready",
                manifest_key=existing_ep.audio_storage_key,
                duration_seconds=float(existing_ep.duration_seconds or verified.get("duration_seconds") or 0.0),
                size_bytes=int(existing_ep.size_bytes or verified.get("size_bytes") or 0),
                segment_count=len(verified["segments"]),  # type: ignore[arg-type]
                part_count=int(verified.get("part_count") or len(verified["segments"])),  # type: ignore[arg-type]
                already_ready=True,
            )

    episode = acquire_episode_stage_lease(
        db,
        episode_id=episode_id,
        owner_id=owner_id,
        allowed_statuses=_FINALIZABLE_STATUSES if existing_ep.status != "ready" else ("ready",),
        allowed_failed_stages=(None, "finalizing"),
        next_status="finalizing",
        lease_seconds=lease_seconds,
    )

    try:
        segments = db.scalars(
            select(PodcastSegment)
            .where(PodcastSegment.episode_id == episode.id)
            .order_by(PodcastSegment.segment_index.asc())
        ).all()

        if not segments:
            raise PodcastAssemblyError(
                "Episode has no dialogue segments to assemble.",
                status_code=422,
            )

        not_ready = [s.segment_index for s in segments if s.status != "ready"]
        if not_ready:
            raise PodcastAssemblyError(
                f"Cannot finalize episode while segments are not ready: {not_ready[:5]}.",
                status_code=409,
            )

        host_a, host_b = resolve_podcast_hosts(
            episode.language_code,
            model=settings.sarvam_tts_model,
        )
        description, estimated_duration, act_summaries = _extract_script_metadata(episode)

        manifest_segments: list[dict[str, object]] = []
        acts_map: dict[int, dict[str, object]] = {}
        signature_rows: list[dict[str, object]] = []
        total_duration = 0.0
        total_size = 0
        total_parts = 0

        for seg in segments:
            verified_parts, seg_duration, seg_size = _resolve_and_verify_segment_parts(
                storage,
                seg,
            )
            start_offset = round(total_duration, 3)
            total_duration += seg_duration
            total_size += seg_size
            total_parts += len(verified_parts)

            seg_entry: dict[str, object] = {
                "segment_index": seg.segment_index,
                "act_index": seg.act_index,
                "section_title": seg.section_title or f"Act {seg.act_index + 1}",
                "host_role": seg.host_role,
                "host_name": seg.host_name,
                "speaker_id": seg.speaker_id,
                "text": seg.text,
                "source_storage_key": seg.audio_storage_key,
                "start_offset_seconds": start_offset,
                "duration_seconds": seg_duration,
                "size_bytes": seg_size,
                "parts": verified_parts,
            }
            manifest_segments.append(seg_entry)
            signature_rows.append(
                {
                    "segment_index": seg.segment_index,
                    "source_storage_key": seg.audio_storage_key,
                    "duration_seconds": seg_duration,
                    "size_bytes": seg_size,
                }
            )

            act_bucket = acts_map.get(seg.act_index)
            if act_bucket is None:
                act_bucket = {
                    "act_index": seg.act_index,
                    "title": seg.section_title or f"Act {seg.act_index + 1}",
                    "summary": act_summaries.get(seg.act_index),
                    "start_offset_seconds": start_offset,
                    "duration_seconds": 0.0,
                    "segment_indices": [],
                }
                acts_map[seg.act_index] = act_bucket
            act_bucket["duration_seconds"] = round(
                float(act_bucket["duration_seconds"]) + seg_duration,  # type: ignore[arg-type]
                3,
            )
            act_bucket["segment_indices"].append(seg.segment_index)  # type: ignore[union-attr]

        total_duration = round(total_duration, 3)
        ordered_acts = [acts_map[idx] for idx in sorted(acts_map.keys())]

        manifest_hash = compute_podcast_episode_manifest_hash(
            episode_id=episode.id,
            language_code=episode.language_code,
            host_pair_key=episode.host_pair_key,
            segments_signature=signature_rows,
            manifest_version=PODCAST_EPISODE_MANIFEST_VERSION,
        )
        manifest_key = build_podcast_episode_manifest_key(
            episode.book_id,
            episode.id,
            manifest_hash,
        )

        # Ensure uniform MPEG info is surfaced cleanly in metadata without failing
        # playlist playback if future models vary bitrate/sample-rate.
        sample_rates = sorted(
            {
                int(p["sample_rate_hz"])
                for seg in manifest_segments
                for p in seg["parts"]  # type: ignore[union-attr]
            }
        )
        bitrates = sorted(
            {
                int(p["bitrate_kbps"])
                for seg in manifest_segments
                for p in seg["parts"]  # type: ignore[union-attr]
            }
        )

        manifest_payload: dict[str, object] = {
            "schema_version": PODCAST_EPISODE_MANIFEST_VERSION,
            "assembly_mode": "ordered_playlist",
            "episode_id": str(episode.id),
            "book_id": str(episode.book_id),
            "title": episode.title,
            "description": description,
            "duration_preset": episode.duration_preset,
            "language_code": episode.language_code,
            "host_pair_key": episode.host_pair_key,
            "hosts": [
                {"role": host_a.role, "name": host_a.name, "speaker": host_a.speaker},
                {"role": host_b.role, "name": host_b.name, "speaker": host_b.speaker},
            ],
            "audio_format": "mp3",
            "sample_rates_hz": sample_rates,
            "bitrates_kbps": bitrates,
            "estimated_duration_seconds": estimated_duration,
            "duration_seconds": total_duration,
            "size_bytes": total_size,
            "segment_count": len(manifest_segments),
            "part_count": total_parts,
            "acts": ordered_acts,
            "segments": manifest_segments,
        }
        raw_manifest = json.dumps(manifest_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")

        storage.put_object(manifest_key, raw_manifest, JSON_MEDIA_TYPE, upsert=True)
        readback = storage.read_object(manifest_key)
        if readback != raw_manifest:
            raise StorageError(
                "Final episode manifest failed read-back integrity verification.",
                status_code=502,
            )

        episode.audio_storage_key = manifest_key
        episode.audio_format = "mp3"
        episode.duration_seconds = total_duration
        episode.size_bytes = total_size
        episode.progress_current = len(segments)
        episode.progress_total = len(segments)
        episode.status = "ready"
        episode.failed_stage = None
        episode.error_message = None
        episode.completed_at = _utcnow()
        db.commit()
        db.refresh(episode)

        return PodcastFinalizationResult(
            episode_id=episode.id,
            status=episode.status,
            manifest_key=manifest_key,
            duration_seconds=total_duration,
            size_bytes=total_size,
            segment_count=len(manifest_segments),
            part_count=total_parts,
            already_ready=False,
        )
    except (PodcastAssemblyError, PodcastAudioError, StorageError, StorageNotFoundError, ValueError) as exc:
        db.rollback()
        safe_msg = _safe_error_message(exc)
        episode.status = "failed"
        episode.failed_stage = "finalizing"
        episode.error_message = safe_msg[:950]
        db.commit()
        raise PodcastAssemblyError(
            safe_msg,
            status_code=getattr(exc, "status_code", 502),
        ) from exc
    finally:
        release_episode_stage_lease(db, episode_id=episode.id)


def cleanup_unreferenced_segment_objects(
    db: Session,
    *,
    episode: PodcastEpisode,
    storage: StorageBackend,
    candidate_keys: list[str],
) -> list[str]:
    """Delete ONLY explicit abandoned keys under this episode's segment prefix.

    Never performs broad bucket listing and never deletes any object currently
    referenced by DB `PodcastSegment` rows or the verified episode manifest.
    """
    allowed_prefix = f"books/{episode.book_id}/podcasts/{episode.id}/segments/"
    referenced: set[str] = set()

    segments = db.scalars(
        select(PodcastSegment).where(PodcastSegment.episode_id == episode.id)
    ).all()
    for seg in segments:
        if seg.audio_storage_key:
            referenced.add(seg.audio_storage_key)
            if seg.audio_storage_key.endswith(".json"):
                try:
                    raw = storage.read_object(seg.audio_storage_key)
                    data = json.loads(raw.decode("utf-8"))
                    for part in data.get("parts", []):
                        if isinstance(part, dict) and part.get("key"):
                            referenced.add(str(part["key"]))
                except Exception:
                    # Err on the side of keeping objects if manifest cannot be parsed.
                    return []

    if episode.audio_storage_key and episode.audio_storage_key.endswith(".json"):
        manifest = _load_verified_episode_manifest(storage, episode.audio_storage_key)
        if manifest is None:
            return []
        for seg in manifest.get("segments", []):  # type: ignore[union-attr]
            if isinstance(seg, dict):
                if seg.get("source_storage_key"):
                    referenced.add(str(seg["source_storage_key"]))
                for part in seg.get("parts", []):
                    if isinstance(part, dict) and part.get("storage_key"):
                        referenced.add(str(part["storage_key"]))

    to_delete = [
        key
        for key in candidate_keys
        if isinstance(key, str)
        and key.startswith(allowed_prefix)
        and key not in referenced
    ]
    if to_delete:
        storage.delete_objects(to_delete)
    return to_delete
