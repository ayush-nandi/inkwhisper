import logging
import posixpath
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


def build_cover_object_key(book_id: UUID, extension: str) -> str:
    ext = extension.lower().strip()
    if not ext.startswith("."):
        ext = f".{ext}"
    return f"books/{book_id}/cover{ext}"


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
    def put_object(self, object_key: str, data: bytes, content_type: str) -> None:
        """Store raw bytes at `object_key`."""

    @abstractmethod
    def read_object(self, object_key: str) -> bytes:
        """Read raw bytes from `object_key`, raising StorageNotFoundError if absent."""

    @abstractmethod
    def delete_objects(self, object_keys: list[str]) -> None:
        """Best-effort deletion of one or more stored object keys."""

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

    def put_object(self, object_key: str, data: bytes, content_type: str) -> None:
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

    def put_object(self, object_key: str, data: bytes, content_type: str) -> None:
        self._require_config()
        encoded_key = self._encode_object_key(object_key)
        encoded_bucket = urllib.parse.quote(self._bucket, safe="")
        url = f"{self._base_url}/storage/v1/object/{encoded_bucket}/{encoded_key}"
        headers = {
            **_build_supabase_auth_headers(self._api_key),
            "Content-Type": content_type,
            "x-upsert": "false",
        }

        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.post(url, headers=headers, content=data)
        except httpx.TimeoutException as exc:
            logger.warning("Supabase Storage upload timed out (bucket=%s)", self._bucket)
            raise StorageError(
                "Timed out while uploading book file to storage.",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "Supabase Storage upload transport error (%s)",
                type(exc).__name__,
            )
            raise StorageError(
                "Failed to reach cloud file storage.",
                status_code=502,
            ) from exc

        if response.status_code in (401, 403):
            logger.warning(
                "Supabase Storage rejected upload credentials (status=%d, bucket=%s)",
                response.status_code,
                self._bucket,
            )
            raise StorageError(
                "Cloud storage authentication failed.",
                status_code=502,
            )

        if response.status_code >= 400:
            logger.warning(
                "Supabase Storage upload failed (status=%d, bucket=%s)",
                response.status_code,
                self._bucket,
            )
            raise StorageError(
                "Failed to save uploaded book files to cloud storage.",
                status_code=502,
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


def get_storage_backend(
    settings: Settings = Depends(get_settings),
) -> StorageBackend:
    """FastAPI dependency returning the configured persistent storage backend."""
    if settings.storage_backend == "supabase":
        return SupabaseStorageBackend(settings)
    return LocalStorageBackend(settings)
