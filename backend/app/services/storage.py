import hashlib
import json
import logging
import posixpath
import re
import time
import urllib.parse
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import httpx
from fastapi import Depends

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

EPUB_MEDIA_TYPE = "application/epub+zip"
PDF_MEDIA_TYPE = "application/pdf"
MP3_MEDIA_TYPE = "audio/mpeg"
JSON_MEDIA_TYPE = "application/json"

COVER_MEDIA_TYPES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class StorageError(Exception):
    """Raised when persistent book file storage operations fail."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class StorageNotFoundError(StorageError):
    """Raised when a requested book file or cover does not exist in storage."""

    def __init__(self, message: str = "Stored file not found.") -> None:
        super().__init__(message, status_code=404)


@dataclass(frozen=True)
class StoredBookFiles:
    """Persistent relative object keys stored in PostgreSQL."""

    stored_file_path: str
    cover_path: str | None


def content_type_for_extension(extension: str) -> str:
    """Return MIME type for a cover or EPUB file extension."""
    normalized = extension.lower().strip()
    if normalized == ".epub":
        return EPUB_MEDIA_TYPE
    return COVER_MEDIA_TYPES.get(normalized, "application/octet-stream")


def build_book_object_key(book_id: UUID) -> str:
    return f"books/{book_id}/book.epub"


def build_pdf_object_key(book_id: UUID) -> str:
    return f"books/{book_id}/book.pdf"


def build_cover_object_key(book_id: UUID, extension: str) -> str:
    ext = extension.lower().strip()
    if not ext.startswith("."):
        ext = f".{ext}"
    return f"books/{book_id}/cover{ext}"


def compute_recap_audio_cache_hash(
    *,
    text: str,
    model: str,
    speaker: str | None,
    language_code: str,
    output_format: str,
) -> str:
    """Compute a deterministic cache hash from recap text and TTS settings."""
    canonical = json.dumps(
        {
            "text": text.strip(),
            "model": model.strip(),
            "speaker": (speaker or "").strip(),
            "language_code": language_code.strip(),
            "output_format": output_format.strip().lower(),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def build_full_recap_audio_object_key(book_id: UUID, cache_hash: str) -> str:
    return f"books/{book_id}/recap-audio/{cache_hash}.wav"


def compute_podcast_segment_cache_hash(
    *,
    episode_id: UUID,
    segment_id: UUID,
    text: str,
    language_code: str,
    speaker_id: str,
    model: str,
    output_format: str = "mp3",
    part_index: int | None = None,
) -> str:
    """Compute a deterministic cache hash for a podcast segment or subchunk."""
    payload: dict[str, object] = {
        "episode_id": str(episode_id),
        "segment_id": str(segment_id),
        "text": text.strip(),
        "language_code": language_code.strip(),
        "speaker_id": speaker_id.strip(),
        "model": model.strip(),
        "output_format": output_format.strip().lower(),
    }
    if part_index is not None:
        payload["part_index"] = part_index
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def build_podcast_segment_audio_key(
    book_id: UUID,
    episode_id: UUID,
    segment_index: int,
    cache_hash: str,
) -> str:
    return (
        f"books/{book_id}/podcasts/{episode_id}/segments/"
        f"{segment_index:04d}/{cache_hash}.mp3"
    )


def build_podcast_segment_part_key(
    book_id: UUID,
    episode_id: UUID,
    segment_index: int,
    parent_hash: str,
    part_index: int,
    part_hash: str,
) -> str:
    return (
        f"books/{book_id}/podcasts/{episode_id}/segments/"
        f"{segment_index:04d}/{parent_hash}/part_{part_index:03d}_{part_hash}.mp3"
    )


def build_podcast_segment_manifest_key(
    book_id: UUID,
    episode_id: UUID,
    segment_index: int,
    parent_hash: str,
) -> str:
    return (
        f"books/{book_id}/podcasts/{episode_id}/segments/"
        f"{segment_index:04d}/{parent_hash}/manifest.json"
    )


def compute_podcast_episode_manifest_hash(
    *,
    episode_id: UUID,
    language_code: str,
    host_pair_key: str,
    segments_signature: list[dict[str, object]],
    manifest_version: str,
) -> str:
    """Compute a deterministic hash for a finalized episode playlist manifest."""
    canonical = json.dumps(
        {
            "episode_id": str(episode_id),
            "language_code": language_code.strip(),
            "host_pair_key": host_pair_key.strip(),
            "manifest_version": manifest_version.strip(),
            "segments": segments_signature,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def build_podcast_episode_manifest_key(
    book_id: UUID,
    episode_id: UUID,
    manifest_hash: str,
) -> str:
    return f"books/{book_id}/podcasts/{episode_id}/final/{manifest_hash}.json"


def compute_full_book_recap_cache_hash(
    *,
    book_id: UUID,
    book_updated_at: str,
    stored_file_path: str,
    model: str,
    max_tokens: int,
    chunk_max_tokens: int,
    chunk_char_limit: int,
    prompt_version: str,
    language_code: str = "en-IN",
) -> str:
    """Compute a deterministic cache hash for a book's full-book text recap."""
    canonical = json.dumps(
        {
            "book_id": str(book_id),
            "book_updated_at": book_updated_at,
            "stored_file_path": stored_file_path,
            "model": model.strip(),
            "max_tokens": max_tokens,
            "chunk_max_tokens": chunk_max_tokens,
            "chunk_char_limit": chunk_char_limit,
            "prompt_version": prompt_version.strip(),
            "language_code": language_code.strip(),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def build_full_recap_text_object_key(book_id: UUID, cache_hash: str) -> str:
    return f"books/{book_id}/recap-text/{cache_hash}.json"


_REDACT_VALUE_RE = re.compile(
    r"(?i)(token|apikey|api_key|authorization|bearer|signedurl|signed_url|secret)\s*[:=]\s*[^\s&\",;}]+"
)
_REDACT_SB_KEY_RE = re.compile(r"sb_(?:secret|publishable)_[A-Za-z0-9._-]+")
_REDACT_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_MAX_DIAG_ERROR_BODY_LEN = 240


def _sanitize_error_text(raw: str) -> str:
    """Redact potential tokens/keys/URLs and truncate error body for safe logging."""
    cleaned = _REDACT_SB_KEY_RE.sub("[REDACTED_KEY]", raw)
    cleaned = _REDACT_JWT_RE.sub("[REDACTED_JWT]", cleaned)
    cleaned = _REDACT_VALUE_RE.sub(lambda m: f"{m.group(1)}=[REDACTED]", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > _MAX_DIAG_ERROR_BODY_LEN:
        return f"{cleaned[:_MAX_DIAG_ERROR_BODY_LEN]}..."
    return cleaned


def _sanitize_supabase_error_body(response: httpx.Response) -> str:
    """Return a compact, secret-safe summary of a Supabase Storage error response."""
    try:
        body = response.json()
    except ValueError:
        text = getattr(response, "text", "") or ""
        return _sanitize_error_text(text) if text else "<empty>"

    if isinstance(body, dict):
        safe_fields: dict[str, str] = {}
        for field in ("statusCode", "error", "message", "code"):
            value = body.get(field)
            if value is not None:
                safe_fields[field] = _sanitize_error_text(str(value))
        if safe_fields:
            return json.dumps(safe_fields, ensure_ascii=False)
        return f"<json keys={sorted(str(k) for k in body.keys())}>"
    return _sanitize_error_text(str(body))


def _elapsed_ms(started_at: float) -> int:
    return int(round((time.perf_counter() - started_at) * 1000))


def _validate_object_key(object_key: str) -> str:
    """Validate and normalize a relative POSIX object key without traversal."""
    if not object_key or "\\" in object_key or object_key.startswith("/"):
        raise StorageNotFoundError("Invalid storage object path.")

    normalized = posixpath.normpath(object_key.strip())
    if (
        not normalized
        or normalized == "."
        or normalized.startswith("/")
        or normalized == ".."
        or normalized.startswith("../")
    ):
        raise StorageNotFoundError("Invalid storage object path.")
    return normalized


def _is_legacy_jwt_key(api_key: str) -> bool:
    """Return True if key looks like a legacy 3-part Supabase service_role JWT."""
    parts = api_key.split(".")
    return len(parts) == 3 and all(parts)


def _build_supabase_auth_headers(api_key: str) -> dict[str, str]:
    """Build auth headers for Supabase secret (`sb_secret_...`) or legacy JWT keys."""
    headers = {"apikey": api_key}
    if _is_legacy_jwt_key(api_key):
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


class StorageBackend(ABC):
    """Abstract storage backend shared by local disk and Supabase Storage."""

    @abstractmethod
    def put_object(
        self,
        object_key: str,
        data: bytes,
        content_type: str,
        *,
        upsert: bool = False,
    ) -> None:
        """Store raw bytes at `object_key`."""

    @abstractmethod
    def read_object(self, object_key: str) -> bytes:
        """Read raw bytes from `object_key`, raising StorageNotFoundError if absent."""

    @abstractmethod
    def delete_objects(self, object_keys: list[str]) -> None:
        """Best-effort deletion of one or more stored object keys."""

    @abstractmethod
    def create_signed_url(self, object_key: str, expires_in: int) -> str | None:
        """Create a short-lived signed URL for an existing object.

        Raises StorageNotFoundError if the object does not exist.
        Returns None when the backend relies on local API streaming instead.
        """

    def save_book_files(
        self,
        *,
        book_id: UUID,
        epub_bytes: bytes,
        cover_bytes: bytes | None,
        cover_extension: str | None,
    ) -> StoredBookFiles:
        """Persist EPUB and optional cover bytes using deterministic per-book keys."""
        epub_key = build_book_object_key(book_id)
        uploaded_keys: list[str] = []

        try:
            self.put_object(epub_key, epub_bytes, EPUB_MEDIA_TYPE)
            uploaded_keys.append(epub_key)

            cover_key: str | None = None
            if cover_bytes and cover_extension:
                cover_key = build_cover_object_key(book_id, cover_extension)
                self.put_object(
                    cover_key,
                    cover_bytes,
                    content_type_for_extension(cover_extension),
                )
                uploaded_keys.append(cover_key)
        except Exception:
            if uploaded_keys:
                self.delete_objects(uploaded_keys)
            raise

        return StoredBookFiles(
            stored_file_path=epub_key,
            cover_path=cover_key,
        )

    def save_pdf_file(
        self,
        *,
        book_id: UUID,
        pdf_bytes: bytes,
    ) -> StoredBookFiles:
        """Persist a PDF book under a deterministic private per-book key."""
        pdf_key = build_pdf_object_key(book_id)
        self.put_object(pdf_key, pdf_bytes, PDF_MEDIA_TYPE)
        return StoredBookFiles(
            stored_file_path=pdf_key,
            cover_path=None,
        )

    def cleanup_book_files(self, stored: StoredBookFiles) -> None:
        """Remove uploaded objects if database persistence fails."""
        keys = [key for key in (stored.stored_file_path, stored.cover_path) if key]
        if keys:
            self.delete_objects(keys)


class LocalStorageBackend(StorageBackend):
    """Local filesystem storage backend for development and automated tests."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _resolve_local_path(self, object_key: str) -> Path:
        validated = _validate_object_key(object_key)
        base_dir = self._settings.storage_path.resolve()
        target = (base_dir / validated).resolve()
        try:
            target.relative_to(base_dir)
        except ValueError as exc:
            raise StorageNotFoundError("Invalid storage object path.") from exc
        return target

    def put_object(
        self,
        object_key: str,
        data: bytes,
        content_type: str,
        *,
        upsert: bool = False,
    ) -> None:
        target = self._resolve_local_path(object_key)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            logger.exception("Failed to write local storage object")
            raise StorageError(
                "Failed to save uploaded book files.",
                status_code=500,
            ) from exc

    def read_object(self, object_key: str) -> bytes:
        target = self._resolve_local_path(object_key)
        if not target.is_file():
            raise StorageNotFoundError("Stored file not found.")
        try:
            return target.read_bytes()
        except OSError as exc:
            logger.exception("Failed to read local storage object")
            raise StorageError(
                "Failed to read stored book file.",
                status_code=500,
            ) from exc

    def delete_objects(self, object_keys: list[str]) -> None:
        for key in object_keys:
            try:
                target = self._resolve_local_path(key)
                target.unlink(missing_ok=True)
            except (StorageNotFoundError, OSError):
                logger.warning("Failed to remove local object during cleanup")

    def create_signed_url(self, object_key: str, expires_in: int) -> str | None:
        target = self._resolve_local_path(object_key)
        if not target.is_file():
            raise StorageNotFoundError("Stored file not found.")
        return None


class SupabaseStorageBackend(StorageBackend):
    """Private Supabase Storage REST API backend using HTTPX."""

    def __init__(self, settings: Settings) -> None:
        self._base_url = (settings.supabase_url or "").strip().rstrip("/")
        self._api_key = (settings.supabase_secret_key or "").strip()
        self._bucket = settings.supabase_storage_bucket.strip()
        self._timeout = settings.supabase_storage_timeout_seconds

    def _require_config(self) -> None:
        if not self._base_url or not self._api_key or not self._bucket:
            raise StorageError(
                "Supabase Storage is not configured. Set SUPABASE_URL, "
                "SUPABASE_SECRET_KEY, and SUPABASE_STORAGE_BUCKET.",
                status_code=503,
            )

    def _encode_object_key(self, object_key: str) -> str:
        validated = _validate_object_key(object_key)
        return urllib.parse.quote(validated, safe="/")

    def _is_not_found_response(self, response: httpx.Response) -> bool:
        if response.status_code == 404:
            return True
        if response.status_code == 400:
            try:
                body = response.json()
            except ValueError:
                return False
            if isinstance(body, dict):
                status_code = str(body.get("statusCode", ""))
                error_code = str(body.get("error", "")).lower()
                if status_code == "404" or "not_found" in error_code or "not found" in error_code:
                    return True
        return False

    def put_object(
        self,
        object_key: str,
        data: bytes,
        content_type: str,
        *,
        upsert: bool = False,
    ) -> None:
        self._require_config()
        started_at = time.perf_counter()
        validated_key = _validate_object_key(object_key)
        encoded_key = urllib.parse.quote(validated_key, safe="/")
        encoded_bucket = urllib.parse.quote(self._bucket, safe="")
        url = f"{self._base_url}/storage/v1/object/{encoded_bucket}/{encoded_key}"
        headers = {
            **_build_supabase_auth_headers(self._api_key),
            "Content-Type": content_type,
            "x-upsert": "true" if upsert else "false",
        }

        logger.info(
            "Supabase Storage upload start (bucket=%s, object_key=%s, content_type=%s, size_bytes=%d, upsert=%s)",
            self._bucket,
            validated_key,
            content_type,
            len(data),
            upsert,
        )

        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.post(url, headers=headers, content=data)
        except httpx.TimeoutException as exc:
            logger.warning(
                "Supabase Storage upload timed out (bucket=%s, object_key=%s, elapsed_ms=%d, size_bytes=%d)",
                self._bucket,
                validated_key,
                _elapsed_ms(started_at),
                len(data),
            )
            raise StorageError(
                "Timed out while uploading book file to storage.",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "Supabase Storage upload transport error (%s, bucket=%s, object_key=%s, elapsed_ms=%d)",
                type(exc).__name__,
                self._bucket,
                validated_key,
                _elapsed_ms(started_at),
            )
            raise StorageError(
                "Failed to reach cloud file storage.",
                status_code=502,
            ) from exc

        if response.status_code in (401, 403):
            logger.warning(
                "Supabase Storage rejected upload credentials (status=%d, bucket=%s, object_key=%s, elapsed_ms=%d, error_body=%s)",
                response.status_code,
                self._bucket,
                validated_key,
                _elapsed_ms(started_at),
                _sanitize_supabase_error_body(response),
            )
            raise StorageError(
                "Cloud storage authentication failed.",
                status_code=502,
            )

        if response.status_code >= 400:
            logger.warning(
                "Supabase Storage upload failed (status=%d, bucket=%s, object_key=%s, elapsed_ms=%d, error_body=%s)",
                response.status_code,
                self._bucket,
                validated_key,
                _elapsed_ms(started_at),
                _sanitize_supabase_error_body(response),
            )
            raise StorageError(
                "Failed to save uploaded book files to cloud storage.",
                status_code=502,
            )

        logger.info(
            "Supabase Storage upload ok (status=%d, bucket=%s, object_key=%s, size_bytes=%d, elapsed_ms=%d)",
            response.status_code,
            self._bucket,
            validated_key,
            len(data),
            _elapsed_ms(started_at),
        )

    def read_object(self, object_key: str) -> bytes:
        self._require_config()
        encoded_key = self._encode_object_key(object_key)
        encoded_bucket = urllib.parse.quote(self._bucket, safe="")
        url = f"{self._base_url}/storage/v1/object/authenticated/{encoded_bucket}/{encoded_key}"
        headers = _build_supabase_auth_headers(self._api_key)

        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.get(url, headers=headers)
        except httpx.TimeoutException as exc:
            logger.warning("Supabase Storage download timed out (bucket=%s)", self._bucket)
            raise StorageError(
                "Timed out while reading book file from storage.",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "Supabase Storage download transport error (%s)",
                type(exc).__name__,
            )
            raise StorageError(
                "Failed to reach cloud file storage.",
                status_code=502,
            ) from exc

        if self._is_not_found_response(response):
            raise StorageNotFoundError("Stored file not found.")

        if response.status_code in (401, 403):
            logger.warning(
                "Supabase Storage rejected download credentials (status=%d, bucket=%s)",
                response.status_code,
                self._bucket,
            )
            raise StorageError(
                "Cloud storage authentication failed.",
                status_code=502,
            )

        if response.status_code >= 400:
            logger.warning(
                "Supabase Storage download failed (status=%d, bucket=%s)",
                response.status_code,
                self._bucket,
            )
            raise StorageError(
                "Failed to read stored book file from cloud storage.",
                status_code=502,
            )

        return response.content

    def delete_objects(self, object_keys: list[str]) -> None:
        if not object_keys:
            return
        if not self._base_url or not self._api_key or not self._bucket:
            logger.warning("Skipping Supabase Storage cleanup: missing configuration")
            return

        valid_keys: list[str] = []
        for key in object_keys:
            try:
                valid_keys.append(_validate_object_key(key))
            except StorageNotFoundError:
                logger.warning("Skipping invalid object key during cleanup")

        if not valid_keys:
            return

        encoded_bucket = urllib.parse.quote(self._bucket, safe="")
        url = f"{self._base_url}/storage/v1/object/{encoded_bucket}"
        headers = {
            **_build_supabase_auth_headers(self._api_key),
            "Content-Type": "application/json",
        }

        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.request(
                    "DELETE",
                    url,
                    headers=headers,
                    json={"prefixes": valid_keys},
                )
            if response.status_code >= 400:
                logger.warning(
                    "Supabase Storage cleanup returned status=%d (count=%d)",
                    response.status_code,
                    len(valid_keys),
                )
        except httpx.HTTPError as exc:
            logger.warning(
                "Supabase Storage cleanup transport error (%s, count=%d)",
                type(exc).__name__,
                len(valid_keys),
            )

    def create_signed_url(self, object_key: str, expires_in: int) -> str:
        self._require_config()
        started_at = time.perf_counter()
        validated_key = _validate_object_key(object_key)
        encoded_key = urllib.parse.quote(validated_key, safe="/")
        encoded_bucket = urllib.parse.quote(self._bucket, safe="")
        url = f"{self._base_url}/storage/v1/object/sign/{encoded_bucket}/{encoded_key}"
        headers = {
            **_build_supabase_auth_headers(self._api_key),
            "Content-Type": "application/json",
        }

        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.post(
                    url,
                    headers=headers,
                    json={"expiresIn": expires_in},
                )
        except httpx.TimeoutException as exc:
            logger.warning(
                "Supabase Storage sign URL timed out (bucket=%s, object_key=%s, elapsed_ms=%d)",
                self._bucket,
                validated_key,
                _elapsed_ms(started_at),
            )
            raise StorageError(
                "Timed out while creating audio playback URL.",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "Supabase Storage sign URL transport error (%s, bucket=%s, object_key=%s, elapsed_ms=%d)",
                type(exc).__name__,
                self._bucket,
                validated_key,
                _elapsed_ms(started_at),
            )
            raise StorageError(
                "Failed to reach cloud file storage.",
                status_code=502,
            ) from exc

        elapsed = _elapsed_ms(started_at)
        if self._is_not_found_response(response):
            logger.info(
                "Supabase Storage sign URL object not found (status=%d, bucket=%s, object_key=%s, elapsed_ms=%d, error_body=%s)",
                response.status_code,
                self._bucket,
                validated_key,
                elapsed,
                _sanitize_supabase_error_body(response),
            )
            raise StorageNotFoundError("Stored file not found.")

        if response.status_code in (401, 403):
            logger.warning(
                "Supabase Storage rejected sign URL credentials (status=%d, bucket=%s, object_key=%s, elapsed_ms=%d, error_body=%s)",
                response.status_code,
                self._bucket,
                validated_key,
                elapsed,
                _sanitize_supabase_error_body(response),
            )
            raise StorageError(
                "Cloud storage authentication failed.",
                status_code=502,
            )

        if response.status_code >= 400:
            logger.warning(
                "Supabase Storage sign URL failed (status=%d, bucket=%s, object_key=%s, elapsed_ms=%d, error_body=%s)",
                response.status_code,
                self._bucket,
                validated_key,
                elapsed,
                _sanitize_supabase_error_body(response),
            )
            raise StorageError(
                "Failed to create audio playback URL.",
                status_code=502,
            )

        try:
            body = response.json()
            raw_signed = body.get("signedURL") if isinstance(body, dict) else None
        except ValueError as exc:
            logger.warning(
                "Supabase Storage sign URL returned invalid JSON (status=%d, bucket=%s, object_key=%s, elapsed_ms=%d)",
                response.status_code,
                self._bucket,
                validated_key,
                elapsed,
            )
            raise StorageError(
                "Received an invalid response from cloud storage.",
                status_code=502,
            ) from exc

        if not isinstance(raw_signed, str) or not raw_signed.strip():
            logger.warning(
                "Supabase Storage sign URL missing signedURL field (status=%d, bucket=%s, object_key=%s, elapsed_ms=%d, error_body=%s)",
                response.status_code,
                self._bucket,
                validated_key,
                elapsed,
                _sanitize_supabase_error_body(response),
            )
            raise StorageError(
                "Cloud storage did not return a signed URL.",
                status_code=502,
            )

        logger.info(
            "Supabase Storage sign URL ok (status=%d, bucket=%s, object_key=%s, expires_in=%d, elapsed_ms=%d, has_signed_url=True)",
            response.status_code,
            self._bucket,
            validated_key,
            expires_in,
            elapsed,
        )

        signed_path = raw_signed.strip()
        if signed_path.startswith(("http://", "https://")):
            return signed_path
        if signed_path.startswith("/storage/v1/"):
            return f"{self._base_url}{signed_path}"
        if signed_path.startswith("/"):
            return f"{self._base_url}/storage/v1{signed_path}"
        return f"{self._base_url}/storage/v1/{signed_path}"


def get_storage_backend(
    settings: Settings = Depends(get_settings),
) -> StorageBackend:
    """FastAPI dependency returning the configured persistent storage backend."""
    if settings.storage_backend == "supabase":
        return SupabaseStorageBackend(settings)
    return LocalStorageBackend(settings)
