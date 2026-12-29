"""Authenticated LiveKit token minting and internal voice-turn endpoints.

Security model:
- `POST /books/{book_id}/voice/token` ALWAYS requires a valid Supabase Auth JWT
  (`get_current_user`), verifies book ownership, text availability, and persisted
  reading progress, resolves language/speaker server-side, and puts the scoped
  internal HS256 voice-session token ONLY inside `RoomAgentDispatch.metadata`
  (never in participant metadata/attributes or the HTTP response body).
- `POST /books/{book_id}/voice/turn` authenticates via the internal HMAC voice
  token (`require_voice_session`), verifies `claims.book_id == book_id`,
  re-verifies book ownership in PostgreSQL, and delegates to the single shared
  `execute_book_chat_turn()` Book Companion pipeline.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from livekit import api as lk_api
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.endpoints.books import _get_book_or_404, _resolve_response_language
from app.api.v1.endpoints.chat import execute_book_chat_turn
from app.core.auth import AuthenticatedUser, get_current_user
from app.core.config import Settings, get_settings
from app.core.languages import resolve_tts_speaker
from app.core.voice_auth import (
    VoiceSessionClaims,
    mint_voice_session_token,
    require_voice_session,
)
from app.db.session import get_db
from app.models.book import Book
from app.models.reading_progress import ReadingProgress
from app.schemas.voice import VoiceTokenResponse, VoiceTurnRequest, VoiceTurnResponse
from app.services.pdf import NO_TEXT_PDF_MESSAGE
from app.services.sarvam import SarvamClient, get_sarvam_client
from app.services.storage import StorageBackend, get_storage_backend

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/books", tags=["voice"])

_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
_MD_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.MULTILINE)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_EMPHASIS_RE = re.compile(r"[*_`~]+")
_MULTI_SPACE_RE = re.compile(r"\s+")


def to_spoken_text(text: str) -> str:
    """Strip stray Markdown syntax so Bulbul TTS reads natural spoken prose."""
    cleaned = _MD_LINK_RE.sub(r"\1", text or "")
    cleaned = _MD_HEADING_RE.sub("", cleaned)
    cleaned = _MD_BULLET_RE.sub("", cleaned)
    cleaned = _MD_EMPHASIS_RE.sub("", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def _require_livekit_config(settings: Settings) -> tuple[str, str, str]:
    lk_url = (settings.livekit_url or "").strip()
    lk_key = (settings.livekit_api_key or "").strip()
    lk_secret = (settings.livekit_api_secret or "").strip()
    if not lk_url or not lk_key or not lk_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LiveKit is not configured on the server.",
        )
    return lk_url, lk_key, lk_secret


def _mint_livekit_room_token(
    *,
    lk_api_key: str,
    lk_api_secret: str,
    room_name: str,
    participant_identity: str,
    participant_name: str,
    token_ttl_seconds: int,
    idle_timeout_seconds: int,
    agent_name: str,
    dispatch_metadata: dict[str, object],
) -> str:
    """Mint a single-room LiveKit user AccessToken with explicit agent dispatch."""
    room_cfg = lk_api.RoomConfiguration(
        name=room_name,
        empty_timeout=max(30, min(idle_timeout_seconds, 300)),
        departure_timeout=20,
        max_participants=2,
        agents=[
            lk_api.RoomAgentDispatch(
                agent_name=agent_name,
                metadata=json.dumps(dispatch_metadata),
            )
        ],
    )
    grants = lk_api.VideoGrants(
        room_join=True,
        room=room_name,
        can_publish=True,
        can_subscribe=True,
        can_publish_data=True,
        can_update_own_metadata=False,
    )
    token = (
        lk_api.AccessToken(lk_api_key, lk_api_secret)
        .with_identity(participant_identity)
        .with_name(participant_name)
        .with_ttl(timedelta(seconds=token_ttl_seconds))
        .with_grants(grants)
        .with_room_config(room_cfg)
    )
    return token.to_jwt()


@router.post("/{book_id}/voice/token", response_model=VoiceTokenResponse)
def create_voice_session_token(
    book_id: UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> VoiceTokenResponse:
    """Authorize a Live Voice session and mint a short-lived LiveKit room token."""
    lk_url, lk_key, lk_secret = _require_livekit_config(settings)

    # 1. Verify strict book ownership.
    book = _get_book_or_404(db, book_id, current_user)

    # 2. Reject scanned / image-only PDFs with no extractable text.
    if book.extraction_status == "no_text":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=book.extraction_error or NO_TEXT_PDF_MESSAGE,
        )

    # 3. Require persisted reading progress (never trust client progress).
    progress = db.scalar(
        select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    )
    if progress is None or not progress.cfi.strip():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No saved reading progress found for this book. Open a page first.",
        )

    # 4. Resolve language & single-voice speaker strictly server-side.
    response_language = _resolve_response_language(db, book, None)
    try:
        speaker = resolve_tts_speaker(
            response_language,
            english_default_speaker=settings.sarvam_tts_speaker,
            overrides=settings.sarvam_tts_speaker_overrides,
            model=settings.sarvam_tts_model,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    # 5. Mint scoped internal HMAC voice-session token (for agent dispatch ONLY).
    session_id = uuid4()
    voice_token, _ = mint_voice_session_token(
        user_id=current_user.user_id,
        book_id=book.id,
        session_id=session_id,
        response_language=response_language,
        speaker=speaker,
        settings=settings,
    )

    room_name = f"iw-voice-{session_id}"
    participant_identity = f"reader-{current_user.user_id}"
    participant_name = current_user.email.split("@")[0] if current_user.email else "Reader"

    dispatch_metadata: dict[str, object] = {
        "session_id": str(session_id),
        "book_id": str(book.id),
        "book_title": book.title[:160],
        "response_language": response_language,
        "speaker": speaker,
        "max_session_seconds": settings.voice_session_ttl_seconds,
        "idle_timeout_seconds": settings.voice_idle_timeout_seconds,
        "voice_session_token": voice_token,
    }

    access_token = _mint_livekit_room_token(
        lk_api_key=lk_key,
        lk_api_secret=lk_secret,
        room_name=room_name,
        participant_identity=participant_identity,
        participant_name=participant_name,
        token_ttl_seconds=settings.voice_token_ttl_seconds,
        idle_timeout_seconds=settings.voice_idle_timeout_seconds,
        agent_name=settings.livekit_agent_name,
        dispatch_metadata=dispatch_metadata,
    )

    logger.info(
        "Voice session minted (book_id=%s, session_id=%s, lang=%s, speaker=%s, ttl=%ds)",
        book.id,
        session_id,
        response_language,
        speaker,
        settings.voice_session_ttl_seconds,
    )

    return VoiceTokenResponse(
        livekit_url=lk_url,
        access_token=access_token,
        room_name=room_name,
        session_id=session_id,
        book_id=book.id,
        response_language=response_language,
        speaker=speaker,
        expires_in_seconds=settings.voice_token_ttl_seconds,
        max_session_seconds=settings.voice_session_ttl_seconds,
        idle_timeout_seconds=settings.voice_idle_timeout_seconds,
    )


@router.post("/{book_id}/voice/turn", response_model=VoiceTurnResponse)
def handle_voice_turn(
    book_id: UUID,
    payload: VoiceTurnRequest,
    claims: VoiceSessionClaims = Depends(require_voice_session),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
    sarvam_client: SarvamClient = Depends(get_sarvam_client),
) -> VoiceTurnResponse:
    """Process one finalized spoken utterance using InkWhisper's Book Companion."""
    if claims.book_id != book_id:
        logger.warning(
            "Rejected voice turn with mismatched book_id (session_id=%s)",
            claims.session_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Voice session is not authorized for this book.",
        )

    # Re-verify book ownership on every voice turn.
    book = db.get(Book, book_id)
    if book is None or book.owner_id != claims.user_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )

    chat_response, is_duplicate = execute_book_chat_turn(
        db=db,
        book=book,
        question=payload.question,
        settings=settings,
        storage=storage,
        sarvam_client=sarvam_client,
        requested_language=claims.response_language,
        passage=None,
        mode="voice",
        voice_session_id=str(claims.session_id),
        turn_id=payload.turn_id,
    )

    return VoiceTurnResponse(
        session_id=claims.session_id,
        turn_id=payload.turn_id,
        duplicate=is_duplicate,
        spoken_text=to_spoken_text(chat_response.assistant_message.content),
        user_message=chat_response.user_message,
        assistant_message=chat_response.assistant_message,
        is_completed=chat_response.is_completed,
        response_language=chat_response.response_language,
        speaker=claims.speaker,
        passages_used=chat_response.passages_used,
        history_messages_used=chat_response.history_messages_used,
    )
