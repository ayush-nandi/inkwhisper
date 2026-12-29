"""Short-lived HMAC-SHA256 authentication tokens for internal Live Voice turns.

Tokens bind a verified Supabase user ID, book ID, session ID, resolved language,
and single Bulbul TTS speaker ID. They are delivered ONLY inside LiveKit's
server-issued RoomAgentDispatch metadata (never to browser participant metadata
or frontend responses) and verified on every internal voice-turn request.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings
from app.core.languages import normalize_language_code

logger = logging.getLogger(__name__)

VOICE_TOKEN_ISSUER = "inkwhisper-api"
VOICE_TOKEN_AUDIENCE = "inkwhisper-voice"
VOICE_TOKEN_ALGORITHM = "HS256"
_MIN_SECRET_LENGTH = 32

_voice_bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class VoiceSessionClaims:
    """Verified internal voice-session claims."""

    user_id: UUID
    book_id: UUID
    session_id: UUID
    response_language: str
    speaker: str
    iat: int
    exp: int


def _require_signing_secret(settings: Settings) -> str:
    secret = (settings.voice_session_signing_secret or "").strip()
    if len(secret) < _MIN_SECRET_LENGTH:
        logger.warning(
            "VOICE_SESSION_SIGNING_SECRET is missing or shorter than %d chars",
            _MIN_SECRET_LENGTH,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Live Voice Mode is not configured on the server.",
        )
    return secret


def mint_voice_session_token(
    *,
    user_id: UUID,
    book_id: UUID,
    session_id: UUID,
    response_language: str,
    speaker: str,
    settings: Settings,
    ttl_seconds: int | None = None,
) -> tuple[str, int]:
    """Mint a short-lived HS256 voice-session token; returns `(token, expires_at_unix)`."""
    secret = _require_signing_secret(settings)
    normalized_lang = normalize_language_code(response_language)
    if not normalized_lang:
        raise ValueError(f"Unsupported voice response language: {response_language!r}")
    clean_speaker = speaker.strip()
    if not clean_speaker:
        raise ValueError("Voice speaker must not be blank.")

    effective_ttl = ttl_seconds if ttl_seconds is not None else settings.voice_session_ttl_seconds
    if effective_ttl <= 0:
        raise ValueError("Voice session TTL must be positive.")

    now = int(time.time())
    exp = now + effective_ttl
    claims = {
        "iss": VOICE_TOKEN_ISSUER,
        "aud": VOICE_TOKEN_AUDIENCE,
        "sub": str(user_id),
        "book_id": str(book_id),
        "sid": str(session_id),
        "lang": normalized_lang,
        "speaker": clean_speaker,
        "iat": now,
        "exp": exp,
    }
    token = jwt.encode(claims, secret, algorithm=VOICE_TOKEN_ALGORITHM)
    return token, exp


def verify_voice_session_token(token: str, settings: Settings) -> VoiceSessionClaims:
    """Strictly verify an internal voice-session HS256 token.

    Never logs raw tokens, secrets, or decoded payloads.
    """
    secret = _require_signing_secret(settings)
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[VOICE_TOKEN_ALGORITHM],
            audience=VOICE_TOKEN_AUDIENCE,
            issuer=VOICE_TOKEN_ISSUER,
            options={
                "require": ["iss", "aud", "sub", "book_id", "sid", "lang", "speaker", "iat", "exp"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_aud": True,
                "verify_iss": True,
            },
        )
    except jwt.ExpiredSignatureError as exc:
        logger.info("Rejected expired voice session token")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Voice session has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.PyJWTError as exc:
        logger.warning("Rejected invalid voice session token (reason=%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid voice session token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    try:
        user_id = UUID(str(claims["sub"]))
        book_id = UUID(str(claims["book_id"]))
        session_id = UUID(str(claims["sid"]))
        iat = int(claims["iat"])
        exp = int(claims["exp"])
    except (KeyError, ValueError, TypeError) as exc:
        logger.warning("Rejected voice session token with malformed claim types")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid voice session token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    lang = normalize_language_code(str(claims.get("lang") or ""))
    speaker = str(claims.get("speaker") or "").strip()
    if not lang or not speaker:
        logger.warning("Rejected voice session token with invalid language or speaker")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid voice session token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return VoiceSessionClaims(
        user_id=user_id,
        book_id=book_id,
        session_id=session_id,
        response_language=lang,
        speaker=speaker,
        iat=iat,
        exp=exp,
    )


def require_voice_session(
    credentials: HTTPAuthorizationCredentials | None = Depends(_voice_bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> VoiceSessionClaims:
    """FastAPI dependency enforcing a valid internal voice-session Bearer token."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Voice session authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return verify_voice_session_token(credentials.credentials, settings)
