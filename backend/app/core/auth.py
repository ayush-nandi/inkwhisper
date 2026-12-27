import logging
from dataclasses import dataclass
from functools import lru_cache
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_ASYMMETRIC_ALGORITHMS = frozenset({"RS256", "ES256"})
_LEGACY_HS_ALGORITHM = "HS256"

_bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedUser:
    """Verified Supabase Auth user extracted from an access JWT."""

    user_id: UUID
    email: str | None = None
    role: str | None = None


@lru_cache(maxsize=4)
def _get_jwks_client(jwks_url: str) -> PyJWKClient:
    """Cache JWKS client per Supabase issuer URL so public keys are reused."""
    return PyJWKClient(jwks_url, timeout=5)


def clear_jwks_cache() -> None:
    """Clear cached JWKS clients (used by tests)."""
    _get_jwks_client.cache_clear()


def _extract_issuer(settings: Settings) -> str | None:
    base = (settings.supabase_url or "").strip().rstrip("/")
    if not base:
        return None
    return f"{base}/auth/v1"


def _verify_access_token(token: str, settings: Settings) -> AuthenticatedUser:
    """Verify a Supabase Auth JWT via legacy HS256 secret or asymmetric JWKS.

    Never logs raw tokens, JWT secrets, or full decoded claim payloads.
    """
    try:
        unverified_header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        logger.warning("Rejected malformed auth token header")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    alg = str(unverified_header.get("alg") or "").upper()
    issuer = _extract_issuer(settings)
    audience = settings.supabase_jwt_audience.strip() or "authenticated"

    decode_options = {
        "require": ["sub", "exp"],
        "verify_signature": True,
        "verify_exp": True,
        "verify_aud": True,
        "verify_iss": issuer is not None,
    }

    try:
        if alg == _LEGACY_HS_ALGORITHM:
            secret = (settings.supabase_jwt_secret or "").strip()
            if not secret:
                logger.warning("HS256 auth token received but SUPABASE_JWT_SECRET is unset")
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Authentication verification is not configured on the server.",
                )
            claims = jwt.decode(
                token,
                secret,
                algorithms=[_LEGACY_HS_ALGORITHM],
                audience=audience,
                issuer=issuer,
                options=decode_options,
            )
        elif alg in _ASYMMETRIC_ALGORITHMS:
            if not issuer:
                logger.warning("Asymmetric auth token received but SUPABASE_URL is unset")
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Authentication verification is not configured on the server.",
                )
            jwks_url = f"{issuer}/.well-known/jwks.json"
            jwks_client = _get_jwks_client(jwks_url)
            signing_key = jwks_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=sorted(_ASYMMETRIC_ALGORITHMS),
                audience=audience,
                issuer=issuer,
                options=decode_options,
            )
        else:
            logger.warning("Rejected auth token with unsupported algorithm (alg=%s)", alg or "none")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unsupported authentication token algorithm.",
                headers={"WWW-Authenticate": "Bearer"},
            )
    except HTTPException:
        raise
    except jwt.ExpiredSignatureError as exc:
        logger.info("Rejected expired auth token")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.PyJWKClientConnectionError as exc:
        logger.warning("Failed to reach Supabase JWKS endpoint")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not verify authentication credentials right now.",
        ) from exc
    except jwt.PyJWTError as exc:
        logger.warning("Rejected invalid auth token (reason=%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    raw_sub = claims.get("sub")
    try:
        user_id = UUID(str(raw_sub))
    except (ValueError, TypeError) as exc:
        logger.warning("Rejected auth token with invalid subject claim")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    raw_email = claims.get("email")
    email = raw_email.strip() if isinstance(raw_email, str) and raw_email.strip() else None
    raw_role = claims.get("role")
    role = raw_role.strip() if isinstance(raw_role, str) and raw_role.strip() else None

    return AuthenticatedUser(user_id=user_id, email=email, role=role)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser:
    """Strict FastAPI dependency requiring a valid Supabase Bearer access token."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _verify_access_token(credentials.credentials, settings)


def get_optional_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser | None:
    """Optional FastAPI dependency: returns verified user when a valid Bearer token is present."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        return None
    try:
        return _verify_access_token(credentials.credentials, settings)
    except HTTPException as exc:
        logger.warning(
            "Optional auth verification failed during staged rollout (status=%d)",
            exc.status_code,
        )
        return None


def require_auth_when_enabled(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser | None:
    """Staged-rollout dependency attached to protected routers.

    - When `AUTH_REQUIRED=true`: strictly enforces a valid Bearer token (401 otherwise).
    - When `AUTH_REQUIRED=false`: allows unauthenticated requests while still verifying
      and logging any Bearer token that is sent.
    """
    if settings.auth_required:
        return get_current_user(credentials=credentials, settings=settings)
    return get_optional_current_user(credentials=credentials, settings=settings)
