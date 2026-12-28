"""Phase 11.3B: Authenticated Podcast Studio backend API endpoints.

Follows existing InkWhisper router conventions (`/api/v1/books/{book_id}/podcasts...`)
with strict per-user ownership checks, exact 100% reading completion gating,
idempotent episode creation, and bounded resumable advancement suitable for
serverless execution.

Note on execution model: persistent job state survives browser closure in
PostgreSQL, and each `POST .../advance` call performs one bounded stage or batch
(scripting OR a limited TTS segment batch OR final manifest assembly). Without
a separate background worker, clients trigger subsequent `advance` calls while
`needs_more_processing` is `true`.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import Response as RawResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.endpoints.books import _effective_book_language, _get_book_or_404
from app.core.auth import AuthenticatedUser, require_auth_when_enabled
from app.core.config import Settings, get_settings
from app.core.languages import (
    DEFAULT_LANGUAGE_CODE,
    SUPPORTED_LANGUAGES,
    get_language_spec,
    get_podcast_host_pair_key,
    normalize_language_code,
    resolve_podcast_hosts,
)
from app.db.session import get_db
from app.models.chat import ChatConversation
from app.models.podcast import PodcastEpisode
from app.models.reading_progress import ReadingProgress
from app.schemas.podcast import (
    PodcastEpisodeAdvanceRequest,
    PodcastEpisodeAdvanceResponse,
    PodcastEpisodeCreateRequest,
    PodcastEpisodeStatusResponse,
    PodcastHostOption,
    PodcastHostSummary,
    PodcastLanguageOption,
    PodcastOptionsResponse,
    PodcastPlaybackActResponse,
    PodcastPlaybackPartResponse,
    PodcastPlaybackResponse,
    PodcastPlaybackSegmentResponse,
    PodcastScriptSchema,
)
from app.services.document_text import is_pdf_book
from app.services.epub_text import CfiResolutionError, extract_full_book_text
from app.services.pdf import NO_TEXT_PDF_MESSAGE, extract_pdf_full_text
from app.services.podcast_assembly import (
    PODCAST_EPISODE_MANIFEST_VERSION,
    PodcastAssemblyError,
    PodcastAssemblyLockedError,
    acquire_episode_stage_lease,
    assemble_and_finalize_episode,
    release_episode_stage_lease,
)
from app.services.podcast_audio import (
    PodcastAudioError,
    synthesize_episode_audio_batch,
)
from app.services.podcast_script import (
    PodcastEligibilityError,
    PodcastScriptError,
    assert_podcast_eligible,
    generate_and_persist_podcast_script,
)
from app.services.sarvam import SarvamClient, SarvamServiceError, get_sarvam_client
from app.services.sarvam_tts import SarvamTtsClient, SarvamTtsError, get_sarvam_tts_client
from app.services.storage import (
    MP3_MEDIA_TYPE,
    StorageBackend,
    StorageError,
    StorageNotFoundError,
    get_storage_backend,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/books",
    tags=["podcasts"],
    dependencies=[Depends(require_auth_when_enabled)],
)

_ACTIVE_PROCESSING_STATUSES = frozenset(
    {"queued", "summarizing", "scripting", "synthesizing", "finalizing"}
)


def _extract_estimated_duration(episode: PodcastEpisode) -> float | None:
    if not episode.script_json:
        return None
    try:
        return PodcastScriptSchema.model_validate_json(episode.script_json).estimated_duration_seconds
    except Exception:
        return None


def _to_status_response(
    episode: PodcastEpisode,
    settings: Settings,
    *,
    reused_existing: bool = False,
) -> PodcastEpisodeStatusResponse:
    host_a, host_b = resolve_podcast_hosts(
        episode.language_code,
        model=settings.sarvam_tts_model,
    )
    needs_more = episode.status in _ACTIVE_PROCESSING_STATUSES
    return PodcastEpisodeStatusResponse(
        episode_id=episode.id,
        book_id=episode.book_id,
        status=episode.status,
        failed_stage=episode.failed_stage,
        title=episode.title,
        duration_preset=episode.duration_preset,  # type: ignore[arg-type]
        language_code=episode.language_code,
        host_pair_key=episode.host_pair_key,
        hosts=[
            PodcastHostSummary(role="host_a", name=host_a.name, speaker=host_a.speaker),
            PodcastHostSummary(role="host_b", name=host_b.name, speaker=host_b.speaker),
        ],
        audio_format=episode.audio_format,
        progress_current=episode.progress_current,
        progress_total=episode.progress_total,
        estimated_duration_seconds=_extract_estimated_duration(episode),
        duration_seconds=episode.duration_seconds,
        size_bytes=episode.size_bytes,
        error_message=episode.error_message,
        attempt_count=episode.attempt_count,
        needs_more_processing=needs_more,
        reused_existing=reused_existing,
        created_at=episode.created_at,
        updated_at=episode.updated_at,
        completed_at=episode.completed_at,
    )


def _get_episode_or_404(
    db: Session,
    *,
    book_id: UUID,
    episode_id: UUID,
    owner_id: UUID,
) -> PodcastEpisode:
    episode = db.get(PodcastEpisode, episode_id)
    if episode is None or episode.book_id != book_id or episode.owner_id != owner_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Podcast episode not found.",
        )
    return episode


def _load_ready_manifest(
    *,
    episode: PodcastEpisode,
    storage: StorageBackend,
) -> dict[str, object]:
    if episode.status != "ready" or not episode.audio_storage_key:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Podcast episode is not ready for playback yet.",
        )
    try:
        raw = storage.read_object(episode.audio_storage_key)
    except StorageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Finalized podcast manifest was not found in storage.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Finalized podcast manifest is unreadable.",
        ) from exc

    if (
        not isinstance(data, dict)
        or data.get("schema_version") != PODCAST_EPISODE_MANIFEST_VERSION
        or not isinstance(data.get("segments"), list)
    ):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Finalized podcast manifest has an unsupported format.",
        )
    return data


def _resolve_default_podcast_language(db: Session, book) -> str:
    """Book Companion response language -> book language -> English."""
    convo = db.scalar(
        select(ChatConversation).where(ChatConversation.book_id == book.id)
    )
    if convo and convo.response_language:
        norm = normalize_language_code(convo.response_language)
        if norm:
            return norm
    return normalize_language_code(_effective_book_language(book)) or DEFAULT_LANGUAGE_CODE


@router.get(
    "/{book_id}/podcasts/options",
    response_model=PodcastOptionsResponse,
)
def get_podcast_options(
    book_id: UUID,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
) -> PodcastOptionsResponse:
    """Return eligibility, default language, and all 11 languages' registered host pairs."""
    book = _get_book_or_404(db, book_id, current_user)
    progress = db.scalar(
        select(ReadingProgress).where(ReadingProgress.book_id == book.id)
    )
    pct = float(progress.progress_percent) if progress is not None else 0.0
    required = float(settings.podcast_completion_threshold_percent)
    eligible = bool(progress is not None and progress.cfi.strip() and pct >= required)

    language_options: list[PodcastLanguageOption] = []
    for spec in SUPPORTED_LANGUAGES:
        host_a, host_b = resolve_podcast_hosts(spec.code, model=settings.sarvam_tts_model)
        language_options.append(
            PodcastLanguageOption(
                code=spec.code,
                english_name=spec.english_name,
                native_name=spec.native_name,
                host_pair_key=get_podcast_host_pair_key((host_a, host_b)),
                hosts=[
                    PodcastHostOption(
                        role="host_a",
                        name=host_a.name,
                        personality=host_a.personality,
                        speaker=host_a.speaker,
                    ),
                    PodcastHostOption(
                        role="host_b",
                        name=host_b.name,
                        personality=host_b.personality,
                        speaker=host_b.speaker,
                    ),
                ],
            )
        )

    return PodcastOptionsResponse(
        book_id=book.id,
        book_title=book.title,
        book_author=book.author,
        book_format="pdf" if is_pdf_book(book) else "epub",
        eligible=eligible,
        progress_percent=pct,
        required_percent=required,
        default_language_code=_resolve_default_podcast_language(db, book),
        languages=language_options,
    )


@router.get(
    "/{book_id}/podcasts",
    response_model=list[PodcastEpisodeStatusResponse],
)
def list_podcast_episodes(
    book_id: UUID,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
) -> list[PodcastEpisodeStatusResponse]:
    """List existing podcast episodes for a book (newest first), owner-scoped."""
    book = _get_book_or_404(db, book_id, current_user)
    episodes = db.scalars(
        select(PodcastEpisode)
        .where(
            PodcastEpisode.book_id == book.id,
            PodcastEpisode.owner_id == book.owner_id,
        )
        .order_by(PodcastEpisode.created_at.desc())
    ).all()
    return [_to_status_response(ep, settings) for ep in episodes]


@router.post(
    "/{book_id}/podcasts",
    response_model=PodcastEpisodeStatusResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_or_get_podcast_episode(
    book_id: UUID,
    payload: PodcastEpisodeCreateRequest,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
) -> PodcastEpisodeStatusResponse:
    """Create or retrieve an idempotent podcast episode for a 100%-completed book."""
    book = _get_book_or_404(db, book_id, current_user)
    owner_id = book.owner_id

    try:
        assert_podcast_eligible(
            db,
            book_id=book.id,
            owner_id=owner_id,
            settings=settings,
        )
    except PodcastEligibilityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    requested_lang = payload.language_code or _resolve_default_podcast_language(db, book)
    try:
        lang_spec = get_language_spec(requested_lang)
        hosts = resolve_podcast_hosts(lang_spec.code, model=settings.sarvam_tts_model)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    pair_key = get_podcast_host_pair_key(hosts)
    existing = db.scalar(
        select(PodcastEpisode).where(
            PodcastEpisode.book_id == book.id,
            PodcastEpisode.duration_preset == payload.duration_preset,
            PodcastEpisode.language_code == lang_spec.code,
            PodcastEpisode.host_pair_key == pair_key,
        )
    )
    if existing is not None:
        response.status_code = status.HTTP_200_OK
        return _to_status_response(existing, settings, reused_existing=True)

    episode = PodcastEpisode(
        book_id=book.id,
        owner_id=owner_id,
        duration_preset=payload.duration_preset,
        language_code=lang_spec.code,
        host_pair_key=pair_key,
        status="queued",
    )
    db.add(episode)
    db.commit()
    db.refresh(episode)
    return _to_status_response(episode, settings, reused_existing=False)


@router.get(
    "/{book_id}/podcasts/{episode_id}",
    response_model=PodcastEpisodeStatusResponse,
)
def get_podcast_episode_status(
    book_id: UUID,
    episode_id: UUID,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
) -> PodcastEpisodeStatusResponse:
    """Return current progress, status, host info, and duration metadata."""
    book = _get_book_or_404(db, book_id, current_user)
    episode = _get_episode_or_404(
        db,
        book_id=book.id,
        episode_id=episode_id,
        owner_id=book.owner_id,
    )
    return _to_status_response(episode, settings)


@router.post(
    "/{book_id}/podcasts/{episode_id}/advance",
    response_model=PodcastEpisodeAdvanceResponse,
)
def advance_podcast_episode(
    book_id: UUID,
    episode_id: UUID,
    payload: PodcastEpisodeAdvanceRequest | None = None,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
    sarvam_client: SarvamClient = Depends(get_sarvam_client),
    tts_client: SarvamTtsClient = Depends(get_sarvam_tts_client),
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
) -> PodcastEpisodeAdvanceResponse:
    """Run one bounded, lease-protected advancement step on a podcast episode."""
    effective_payload = payload or PodcastEpisodeAdvanceRequest()
    book = _get_book_or_404(db, book_id, current_user)
    episode = _get_episode_or_404(
        db,
        book_id=book.id,
        episode_id=episode_id,
        owner_id=book.owner_id,
    )

    if episode.status == "ready":
        status_resp = _to_status_response(episode, settings)
        return PodcastEpisodeAdvanceResponse(
            episode=status_resp,
            stage_executed="none",
            needs_more_processing=False,
        )

    # Stage 1: Scripting (queued, expired scripting lease, or retrying a scripting failure).
    if episode.status in ("queued", "scripting") or (
        episode.status == "failed" and episode.failed_stage in (None, "summarizing", "scripting")
    ):
        try:
            leased = acquire_episode_stage_lease(
                db,
                episode_id=episode.id,
                owner_id=book.owner_id,
                allowed_statuses=("queued", "scripting", "failed"),
                allowed_failed_stages=(None, "summarizing", "scripting"),
                next_status="scripting",
            )
        except PodcastAssemblyLockedError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        except PodcastAssemblyError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        try:
            if book.extraction_status == "no_text":
                raise CfiResolutionError(book.extraction_error or NO_TEXT_PDF_MESSAGE)
            file_bytes = storage.read_object(book.stored_file_path)
            extracted = (
                extract_pdf_full_text(file_bytes)
                if is_pdf_book(book)
                else extract_full_book_text(file_bytes)
            )
            if not extracted.text.strip():
                raise CfiResolutionError("No readable story text found in this book.")
            logger.info(
                "Podcast script extraction ready (book_id=%s, episode_id=%s, chapters=%d, chars=%d)",
                book.id,
                leased.id,
                extracted.chapters_included,
                extracted.characters_extracted,
            )
            updated_ep, _, _ = generate_and_persist_podcast_script(
                db,
                book_id=book.id,
                owner_id=book.owner_id,
                duration_preset=leased.duration_preset,  # type: ignore[arg-type]
                language_code=leased.language_code,
                full_book_text=extracted.text,
                settings=settings,
                sarvam_client=sarvam_client,
                episode=leased,
                increment_attempt=False,
            )
        except CfiResolutionError as exc:
            db.rollback()
            leased.status = "failed"
            leased.failed_stage = "scripting"
            leased.error_message = str(exc.message)[:480]
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Could not extract book content: {exc.message}",
            ) from exc
        except (PodcastScriptError, SarvamServiceError) as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        except (StorageNotFoundError, StorageError) as exc:
            leased.status = "failed"
            leased.failed_stage = "scripting"
            leased.error_message = str(getattr(exc, "message", exc))[:480]
            db.commit()
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        finally:
            release_episode_stage_lease(db, episode_id=leased.id)

        status_resp = _to_status_response(updated_ep, settings)
        return PodcastEpisodeAdvanceResponse(
            episode=status_resp,
            stage_executed="scripting",
            needs_more_processing=status_resp.needs_more_processing,
        )

    # Stage 2: Bounded MP3 segment synthesis.
    if episode.status == "synthesizing" or (
        episode.status == "failed" and episode.failed_stage == "synthesizing"
    ):
        try:
            batch = synthesize_episode_audio_batch(
                db,
                episode_id=episode.id,
                owner_id=book.owner_id,
                settings=settings,
                tts_client=tts_client,
                storage=storage,
                max_segments=effective_payload.max_segments,
                max_subchunks=effective_payload.max_subchunks,
            )
        except (PodcastAudioError, SarvamTtsError, StorageError) as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        db.refresh(episode)
        status_resp = _to_status_response(episode, settings)
        return PodcastEpisodeAdvanceResponse(
            episode=status_resp,
            stage_executed="synthesizing",
            needs_more_processing=status_resp.needs_more_processing,
            processed_segments=batch.processed_segments,
            reused_cached_parts=batch.reused_cached_parts,
            synthesized_parts=batch.synthesized_parts,
        )

    # Stage 3: Final episode manifest assembly & verification.
    if episode.status == "finalizing" or (
        episode.status == "failed" and episode.failed_stage == "finalizing"
    ):
        try:
            assemble_and_finalize_episode(
                db,
                episode_id=episode.id,
                owner_id=book.owner_id,
                settings=settings,
                storage=storage,
            )
        except PodcastAssemblyError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        db.refresh(episode)
        status_resp = _to_status_response(episode, settings)
        return PodcastEpisodeAdvanceResponse(
            episode=status_resp,
            stage_executed="finalizing",
            needs_more_processing=status_resp.needs_more_processing,
        )

    # Active `scripting` or `summarizing` state held by another caller.
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"Podcast episode is currently '{episode.status}'. Retry shortly.",
    )


@router.get(
    "/{book_id}/podcasts/{episode_id}/playback",
    response_model=PodcastPlaybackResponse,
)
def get_podcast_playback_manifest(
    book_id: UUID,
    episode_id: UUID,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
) -> PodcastPlaybackResponse:
    """Return a ready episode's ordered playback manifest with short-lived URLs."""
    book = _get_book_or_404(db, book_id, current_user)
    episode = _get_episode_or_404(
        db,
        book_id=book.id,
        episode_id=episode_id,
        owner_id=book.owner_id,
    )
    manifest = _load_ready_manifest(episode=episode, storage=storage)
    host_a, host_b = resolve_podcast_hosts(
        episode.language_code,
        model=settings.sarvam_tts_model,
    )

    expires_in: int | None = None
    expires_at: datetime | None = None
    storage_mode = "authenticated_stream"
    if settings.storage_backend == "supabase":
        expires_in = int(settings.supabase_signed_url_expires_seconds)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        storage_mode = "signed_url"

    segments_out: list[PodcastPlaybackSegmentResponse] = []
    part_count = 0
    for seg in manifest.get("segments", []):  # type: ignore[union-attr]
        if not isinstance(seg, dict):
            continue
        seg_idx = int(seg["segment_index"])
        parts_out: list[PodcastPlaybackPartResponse] = []
        for part in seg.get("parts", []):
            if not isinstance(part, dict):
                continue
            part_idx = int(part["index"])
            part_key = str(part["storage_key"])
            if storage_mode == "signed_url":
                try:
                    signed_url = storage.create_signed_url(part_key, expires_in or 900)
                except StorageNotFoundError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Audio segment {seg_idx} part {part_idx} is missing from storage.",
                    ) from exc
                except StorageError as exc:
                    raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
                if not signed_url:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail="Storage backend did not return a signed playback URL.",
                    )
                audio_url = signed_url
                part_exp_in = expires_in
                part_exp_at = expires_at
            else:
                audio_url = (
                    f"{settings.api_v1_prefix}/books/{book.id}/podcasts/{episode.id}"
                    f"/segments/{seg_idx}/parts/{part_idx}/stream"
                )
                part_exp_in = None
                part_exp_at = None

            parts_out.append(
                PodcastPlaybackPartResponse(
                    index=part_idx,
                    audio_url=audio_url,
                    duration_seconds=float(part["duration_seconds"]),
                    size_bytes=int(part["size_bytes"]),
                    expires_in=part_exp_in,
                    expires_at=part_exp_at,
                )
            )
            part_count += 1

        segments_out.append(
            PodcastPlaybackSegmentResponse(
                segment_index=seg_idx,
                act_index=int(seg["act_index"]),
                section_title=str(seg["section_title"]),
                host_role=seg["host_role"],  # type: ignore[arg-type]
                host_name=str(seg["host_name"]),
                speaker_id=str(seg["speaker_id"]),
                text=str(seg["text"]),
                start_offset_seconds=float(seg["start_offset_seconds"]),
                duration_seconds=float(seg["duration_seconds"]),
                size_bytes=int(seg["size_bytes"]),
                parts=parts_out,
            )
        )

    acts_out = [
        PodcastPlaybackActResponse(
            act_index=int(act["act_index"]),
            title=str(act["title"]),
            summary=act.get("summary") if isinstance(act.get("summary"), str) else None,
            start_offset_seconds=float(act["start_offset_seconds"]),
            duration_seconds=float(act["duration_seconds"]),
            segment_indices=[int(i) for i in act.get("segment_indices", [])],
        )
        for act in manifest.get("acts", [])  # type: ignore[union-attr]
        if isinstance(act, dict)
    ]

    return PodcastPlaybackResponse(
        episode_id=episode.id,
        book_id=episode.book_id,
        title=episode.title,
        description=manifest.get("description") if isinstance(manifest.get("description"), str) else None,
        duration_preset=episode.duration_preset,  # type: ignore[arg-type]
        language_code=episode.language_code,
        host_pair_key=episode.host_pair_key,
        hosts=[
            PodcastHostSummary(role="host_a", name=host_a.name, speaker=host_a.speaker),
            PodcastHostSummary(role="host_b", name=host_b.name, speaker=host_b.speaker),
        ],
        audio_format=episode.audio_format,
        estimated_duration_seconds=_extract_estimated_duration(episode),
        duration_seconds=float(episode.duration_seconds or manifest.get("duration_seconds") or 0.0),
        size_bytes=int(episode.size_bytes or manifest.get("size_bytes") or 0),
        segment_count=len(segments_out),
        part_count=part_count,
        acts=acts_out,
        segments=segments_out,
        storage_mode=storage_mode,  # type: ignore[arg-type]
        expires_in=expires_in,
        expires_at=expires_at,
    )


@router.get(
    "/{book_id}/podcasts/{episode_id}/segments/{segment_index}/parts/{part_index}/stream",
)
def stream_podcast_audio_part(
    book_id: UUID,
    episode_id: UUID,
    segment_index: int,
    part_index: int,
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
) -> RawResponse:
    """Stream one private MP3 part for authenticated local-storage playback."""
    book = _get_book_or_404(db, book_id, current_user)
    episode = _get_episode_or_404(
        db,
        book_id=book.id,
        episode_id=episode_id,
        owner_id=book.owner_id,
    )
    manifest = _load_ready_manifest(episode=episode, storage=storage)

    target_key: str | None = None
    for seg in manifest.get("segments", []):  # type: ignore[union-attr]
        if isinstance(seg, dict) and int(seg.get("segment_index", -1)) == segment_index:
            for part in seg.get("parts", []):
                if isinstance(part, dict) and int(part.get("index", -1)) == part_index:
                    target_key = str(part["storage_key"])
                    break
            break

    if not target_key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Requested audio segment part not found.",
        )

    try:
        audio_bytes = storage.read_object(target_key)
    except StorageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Audio file not found in storage.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    return RawResponse(
        content=audio_bytes,
        media_type=MP3_MEDIA_TYPE,
        headers={
            "Cache-Control": "private, max-age=300",
            "Accept-Ranges": "none",
        },
    )
