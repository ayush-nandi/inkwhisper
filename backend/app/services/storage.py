import logging
import uuid
from dataclasses import dataclass
from pathlib import Path

from app.core.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StoredBookFiles:
    """Relative POSIX paths inside the configured storage directory."""

    stored_file_path: str
    cover_path: str | None


def save_epub_and_cover(
    epub_bytes: bytes,
    cover_bytes: bytes | None,
    cover_extension: str | None,
    settings: Settings,
) -> StoredBookFiles:
    """Persist EPUB and optional cover bytes using generated UUID filenames."""
    settings.books_storage_path.mkdir(parents=True, exist_ok=True)
    file_id = uuid.uuid4().hex
    epub_relative_path = f"books/{file_id}.epub"
    epub_target = settings.storage_path / epub_relative_path

    cover_relative_path: str | None = None
    cover_target: Path | None = None

    try:
        epub_target.write_bytes(epub_bytes)

        if cover_bytes and cover_extension:
            settings.covers_storage_path.mkdir(parents=True, exist_ok=True)
            cover_relative_path = f"covers/{file_id}{cover_extension}"
            cover_target = settings.storage_path / cover_relative_path
            cover_target.write_bytes(cover_bytes)
    except OSError:
        _safe_unlink(epub_target)
        if cover_target is not None:
            _safe_unlink(cover_target)
        raise

    return StoredBookFiles(
        stored_file_path=epub_relative_path,
        cover_path=cover_relative_path,
    )


def cleanup_stored_files(stored: StoredBookFiles, settings: Settings) -> None:
    """Best-effort removal of stored files if database persistence fails."""
    for relative_path in (stored.stored_file_path, stored.cover_path):
        if not relative_path:
            continue
        try:
            _safe_unlink(resolve_storage_path(relative_path, settings))
        except ValueError:
            logger.warning("Refusing to clean up invalid storage path: %s", relative_path)


def resolve_storage_path(relative_path: str, settings: Settings) -> Path:
    """Resolve a stored relative path and ensure it stays within storage_path."""
    base_dir = settings.storage_path.resolve()
    target = (base_dir / relative_path).resolve()
    try:
        target.relative_to(base_dir)
    except ValueError as exc:
        raise ValueError("Path escapes configured storage directory.") from exc
    return target


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Failed to remove file during cleanup: %s", path.name)
