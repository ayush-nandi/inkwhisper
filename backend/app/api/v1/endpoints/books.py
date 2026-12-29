import json
import logging
import re
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from threading import Lock
from uuid import UUID

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, get_current_user, require_auth_when_enabled
from app.core.config import Settings, get_settings
from app.core.languages import (
    DEFAULT_LANGUAGE_CODE,
    normalize_language_code,
    resolve_tts_speaker,
)
from app.db.session import get_db
from app.models.book import Book
from app.models.chat import ChatConversation, ChatMessage
from app.models.podcast import PodcastEpisode, PodcastSegment
from app.models.reading_progress import ReadingProgress
from app.schemas.book import BookLanguageUpdate, BookResponse
from app.schemas.reading_progress import ReadingProgressResponse, ReadingProgressUpdate
from app.schemas.recap import (
    FullBookRecapAudioResponse,
    FullBookRecapResponse,
    RecapAudioRequest,
    RecapRequest,
    RecapResponse,
)
from app.services.epub import (
    InvalidEpubError,
    parse_and_validate_epub,
    sanitize_original_filename,
)
from app.services.document_text import (
    extract_document_full_text,
    extract_document_text_up_to_location,
    is_pdf_book,
    resolve_document_reading_boundary,
)
from app.services.epub_text import CfiResolutionError
from app.services.pdf import (
    NO_TEXT_PDF_MESSAGE,
    InvalidPdfError,
    parse_and_validate_pdf,
    sanitize_pdf_filename,
)
from app.services.retrieval import ensure_book_indexed
from app.services.sarvam import (
    SarvamClient,
    SarvamServiceError,
    get_sarvam_client,
)
from app.services.sarvam_tts import (
    SarvamTtsClient,
    SarvamTtsError,
    get_sarvam_tts_client,
)
from app.services.storage import (
    EPUB_MEDIA_TYPE,
    PDF_MEDIA_TYPE,
    StorageBackend,
    StorageError,
    StorageNotFoundError,
    build_full_recap_audio_object_key,
    build_full_recap_text_object_key,
    compute_full_book_recap_cache_hash,
    compute_recap_audio_cache_hash,
    content_type_for_extension,
    get_storage_backend,
)

_CACHE_HASH_RE = re.compile(r"^[0-9a-f]{32}$")

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/books",
    tags=["books"],
    dependencies=[Depends(require_auth_when_enabled)],
)


def _build_book_response(
    book: Book,
    settings: Settings,
    storage: StorageBackend,
) -> BookResponse:
    """Build BookResponse using short-lived signed cover URLs in Supabase mode."""
    if settings.storage_backend == "supabase" and book.cover_path:
        try:
            signed_url = storage.create_signed_url(
                book.cover_path,
                settings.supabase_signed_url_expires_seconds,
            )
            return BookResponse.from_book(
                book,
                settings.api_v1_prefix,
                cover_url_override=signed_url,
                use_override=True,
            )
        except StorageError as exc:
            logger.warning(
                "Failed to sign cover URL for book (book_id=%s, status=%d)",
                book.id,
                exc.status_code,
            )
            return BookResponse.from_book(
                book,
                settings.api_v1_prefix,
                cover_url_override=None,
                use_override=True,
            )
    return BookResponse.from_book(book, settings.api_v1_prefix)

UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MiB
FULL_BOOK_CACHE_MAX_ENTRIES = 32
_INFLIGHT_LOCKS_MAX_ENTRIES = 128

_full_book_cache_lock = Lock()
_full_book_recap_cache: OrderedDict[str, FullBookRecapResponse] = OrderedDict()

_inflight_locks_guard = Lock()
_inflight_locks: OrderedDict[str, Lock] = OrderedDict()


def _get_inflight_lock(key: str) -> Lock:
    """Return a per-key lock to deduplicate concurrent generation in-process."""
    with _inflight_locks_guard:
        lock = _inflight_locks.get(key)
        if lock is None:
            lock = Lock()
            _inflight_locks[key] = lock
            while len(_inflight_locks) > _INFLIGHT_LOCKS_MAX_ENTRIES:
                _inflight_locks.popitem(last=False)
        else:
            _inflight_locks.move_to_end(key)
        return lock


def _read_cached_full_book_recap(
    storage: StorageBackend,
    object_key: str,
) -> FullBookRecapResponse | None:
    """Load a persisted full-book recap JSON from storage, returning None if absent or invalid."""
    try:
        raw = storage.read_object(object_key)
    except StorageNotFoundError:
        return None
    except StorageError as exc:
        logger.warning(
            "Failed to read cached full-book recap (object_key=%s, status=%d)",
            object_key,
            exc.status_code,
        )
        return None

    try:
        return FullBookRecapResponse.model_validate_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        logger.warning(
            "Ignoring corrupt cached full-book recap JSON (object_key=%s)",
            object_key,
        )
        return None


def _write_cached_full_book_recap(
    storage: StorageBackend,
    object_key: str,
    response: FullBookRecapResponse,
) -> bool:
    """Persist a completed full-book recap JSON to storage; returns True on success."""
    try:
        payload = response.model_copy(update={"cached": False}).model_dump_json().encode("utf-8")
        storage.put_object(object_key, payload, "application/json", upsert=True)
        return True
    except StorageError as exc:
        logger.warning(
            "Failed to persist full-book recap cache (object_key=%s, status=%d)",
            object_key,
            exc.status_code,
        )
        return False


def _effective_book_language(book: Book) -> str:
    return (
        normalize_language_code(book.language)
        or normalize_language_code(book.detected_language)
        or DEFAULT_LANGUAGE_CODE
    )


def _get_or_create_book_conversation(db: Session, book: Book) -> ChatConversation:
    conversation = db.scalar(
        select(ChatConversation).where(ChatConversation.book_id == book.id)
    )
    if conversation is None:
        conversation = ChatConversation(
            book_id=book.id,
            response_language=_effective_book_language(book),
        )
        db.add(conversation)
        db.flush()
    return conversation


def _resolve_response_language(
    db: Session,
    book: Book,
    requested_language: str | None,
) -> str:
    if requested_language:
        normalized = normalize_language_code(requested_language)
        if normalized:
            return normalized
    conversation = db.scalar(
        select(ChatConversation).where(ChatConversation.book_id == book.id)
    )
    if conversation is not None and conversation.response_language:
        normalized = normalize_language_code(conversation.response_language)
        if normalized:
            return normalized
    return _effective_book_language(book)


def _persist_recap_message(
    db: Session,
    *,
    book: Book,
    message_type: str,
    content: str,
    language_code: str,
    metadata: dict[str, object],
    boundary_cfi: str | None,
    boundary_spine_index: int | None,
    boundary_char_offset: int | None,
    boundary_progress_percent: float | None,
    boundary_is_completed: bool,
) -> uuid.UUID | None:
    """Persist a generated recap card inside the book's unified conversation."""
    try:
        conversation = _get_or_create_book_conversation(db, book)
        now = datetime.now(timezone.utc)
        msg = ChatMessage(
            conversation_id=conversation.id,
            book_id=book.id,
            role="assistant",
            message_type=message_type,
            language_code=language_code,
            content=content,
            metadata_json=json.dumps(metadata, ensure_ascii=False),
            sources_json=None,
            boundary_cfi=boundary_cfi,
            boundary_spine_index=boundary_spine_index,
            boundary_char_offset=boundary_char_offset,
            boundary_progress_percent=boundary_progress_percent,
            boundary_is_completed=boundary_is_completed,
            created_at=now,
        )
        db.add(msg)
        conversation.updated_at = now
        db.commit()
        db.refresh(msg)
        return msg.id
    except SQLAlchemyError:
        db.rollback()
        logger.warning(
            "Failed to persist recap card in conversation (book_id=%s, type=%s)",
            book.id,
            message_type,
        )
        return None


def _attach_audio_to_recap_message(
    db: Session,
    *,
    book_id: UUID,
    message_id: UUID | None,
    audio_metadata: dict[str, object],
) -> None:
    """Merge persisted audio reference metadata onto an existing recap message."""
    if message_id is None:
        return
    try:
        msg = db.get(ChatMessage, message_id)
        if msg is None or msg.book_id != book_id:
            return
        existing: dict[str, object] = {}
        if msg.metadata_json:
            try:
                loaded = json.loads(msg.metadata_json)
                if isinstance(loaded, dict):
                    existing = loaded
            except ValueError:
                existing = {}
        existing["audio"] = audio_metadata
        msg.metadata_json = json.dumps(existing, ensure_ascii=False)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.warning(
            "Failed to attach audio metadata to recap message (book_id=%s, message_id=%s)",
            book_id,
            message_id,
        )


def _full_book_cache_identity(
    book: Book,
    settings: Settings,
    language_code: str = DEFAULT_LANGUAGE_CODE,
) -> tuple[str, str]:
    cache_hash = compute_full_book_recap_cache_hash(
        book_id=book.id,
        book_updated_at=book.updated_at.isoformat(),
        stored_file_path=book.stored_file_path,
        model=settings.sarvam_model,
        max_tokens=settings.sarvam_max_tokens,
        chunk_max_tokens=settings.sarvam_chunk_max_tokens,
        chunk_char_limit=settings.recap_chunk_char_limit,
        prompt_version=settings.full_book_recap_prompt_version,
        language_code=language_code,
    )
    return cache_hash, build_full_recap_text_object_key(book.id, cache_hash)


def _store_memory_full_book_cache(cache_hash: str, response: FullBookRecapResponse) -> None:
    with _full_book_cache_lock:
        _full_book_recap_cache[cache_hash] = response
        _full_book_recap_cache.move_to_end(cache_hash)
        while len(_full_book_recap_cache) > FULL_BOOK_CACHE_MAX_ENTRIES:
            _full_book_recap_cache.popitem(last=False)


def _get_memory_full_book_cache(cache_hash: str) -> FullBookRecapResponse | None:
    with _full_book_cache_lock:
        cached_response = _full_book_recap_cache.get(cache_hash)
        if cached_response is not None:
            _full_book_recap_cache.move_to_end(cache_hash)
        return cached_response


def clear_full_book_recap_cache() -> None:
    """Clear the in-memory full-book recap cache (used by tests)."""
    with _full_book_cache_lock:
        _full_book_recap_cache.clear()


async def _read_upload_with_limit(upload: UploadFile, max_bytes: int) -> bytes:
    """Read an UploadFile in chunks, enforcing max_bytes without over-buffering."""
    chunks: list[bytes] = []
    total = 0

    try:
        while True:
            chunk = await upload.read(UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise InvalidEpubError(
                    f"EPUB file exceeds the maximum allowed size of {max_bytes} bytes.",
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                )
            chunks.append(chunk)
    finally:
        await upload.close()

    return b"".join(chunks)


def _get_book_or_404(
    db: Session,
    book_id: UUID,
    current_user: AuthenticatedUser | None,
) -> Book:
    """Return a book only if it exists and belongs to the current user; otherwise 404."""
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )
    if current_user is None or book.owner_id != current_user.user_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )
    return book


@router.post(
    "",
    response_model=BookResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_book(
    file: UploadFile = File(...),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
) -> BookResponse:
    """Upload, validate, extract metadata from, and store an EPUB or PDF book."""
    raw_name = (file.filename or "").strip()
    is_pdf = raw_name.lower().endswith(".pdf")

    if is_pdf:
        try:
            original_filename = sanitize_pdf_filename(file.filename)
            pdf_bytes = await _read_upload_with_limit(file, settings.max_pdf_size_bytes)
            pdf_meta = parse_and_validate_pdf(
                pdf_bytes,
                original_filename,
                max_pages=settings.max_pdf_pages,
            )
        except InvalidPdfError as exc:
            await file.close()
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        except InvalidEpubError as exc:
            await file.close()
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        existing_dup = db.scalar(
            select(Book).where(
                Book.owner_id == current_user.user_id,
                Book.format == "pdf",
                Book.content_hash == pdf_meta.content_hash,
            )
        )
        if existing_dup is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"This PDF is already in your library as '{existing_dup.title}'.",
            )

        book_id = uuid.uuid4()
        try:
            stored = storage.save_pdf_file(book_id=book_id, pdf_bytes=pdf_bytes)
        except StorageError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        book = Book(
            id=book_id,
            owner_id=current_user.user_id,
            title=pdf_meta.title,
            author=pdf_meta.author,
            format="pdf",
            page_count=pdf_meta.page_count,
            content_hash=pdf_meta.content_hash,
            extraction_status=pdf_meta.extraction_status,
            extraction_error=pdf_meta.extraction_error,
            original_filename=original_filename,
            stored_file_path=stored.stored_file_path,
            cover_path=None,
            detected_language=pdf_meta.detected_language,
            language=pdf_meta.detected_language,
            language_detection_source=pdf_meta.language_detection_source,
        )
        try:
            db.add(book)
            db.commit()
            db.refresh(book)
        except SQLAlchemyError as exc:
            db.rollback()
            storage.cleanup_book_files(stored)
            logger.exception("Failed to save PDF book record to database")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to save book metadata.",
            ) from exc

        if pdf_meta.extraction_status == "ready":
            try:
                ensure_book_indexed(db, book, pdf_bytes, settings)
            except Exception:
                logger.warning(
                    "Initial PDF chat indexing failed after upload; will retry lazily (book_id=%s)",
                    book.id,
                )

        return _build_book_response(book, settings, storage)

    try:
        original_filename = sanitize_original_filename(file.filename)
        epub_bytes = await _read_upload_with_limit(file, settings.max_epub_size_bytes)
        metadata = parse_and_validate_epub(epub_bytes, original_filename)
    except InvalidEpubError as exc:
        await file.close()
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    book_id = uuid.uuid4()
    try:
        stored = storage.save_book_files(
            book_id=book_id,
            epub_bytes=epub_bytes,
            cover_bytes=metadata.cover_bytes,
            cover_extension=metadata.cover_extension,
        )
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    book = Book(
        id=book_id,
        owner_id=current_user.user_id,
        title=metadata.title,
        author=metadata.author,
        format="epub",
        page_count=None,
        content_hash=None,
        extraction_status="ready",
        extraction_error=None,
        original_filename=original_filename,
        stored_file_path=stored.stored_file_path,
        cover_path=stored.cover_path,
        detected_language=metadata.detected_language,
        language=metadata.detected_language,
        language_detection_source=metadata.language_detection_source,
    )

    try:
        db.add(book)
        db.commit()
        db.refresh(book)
    except SQLAlchemyError as exc:
        db.rollback()
        storage.cleanup_book_files(stored)
        logger.exception("Failed to save book record to database")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save book metadata.",
        ) from exc

    # Best-effort indexing on upload; failures remain retryable from chat/index endpoints.
    try:
        ensure_book_indexed(db, book, epub_bytes, settings)
    except Exception:
        logger.warning(
            "Initial chat indexing failed after upload; will retry lazily (book_id=%s)",
            book.id,
        )

    return _build_book_response(book, settings, storage)


@router.get("", response_model=list[BookResponse])
def list_books(
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
) -> list[BookResponse]:
    """List books ordered from newest to oldest, scoped to the current user's library."""
    statement = select(Book).order_by(Book.created_at.desc())
    if current_user is not None:
        statement = statement.where(Book.owner_id == current_user.user_id)
    else:
        return []
    books = db.scalars(statement).all()
    return [_build_book_response(book, settings, storage) for book in books]


@router.get("/{book_id}", response_model=BookResponse)
def get_book(
    book_id: UUID,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
) -> BookResponse:
    """Retrieve metadata for a single book owned by the current user."""
    book = _get_book_or_404(db, book_id, current_user)
    return _build_book_response(book, settings, storage)


@router.patch("/{book_id}/language", response_model=BookResponse)
def update_book_language(
    book_id: UUID,
    payload: BookLanguageUpdate,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
) -> BookResponse:
    """Update the user-editable original language metadata for a book."""
    book = _get_book_or_404(db, book_id, current_user)
    book.language = payload.language
    book.language_detection_source = "user"
    try:
        db.commit()
        db.refresh(book)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Failed to update book language")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update book language.",
        ) from exc
    return _build_book_response(book, settings, storage)


@router.get("/{book_id}/cover")
def get_book_cover(
    book_id: UUID,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
) -> Response:
    """Stream the stored cover image from the configured private storage backend."""
    book = _get_book_or_404(db, book_id, current_user)
    if not book.cover_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Cover not found.",
        )

    try:
        cover_bytes = storage.read_object(book.cover_path)
    except StorageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Cover not found.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    media_type = content_type_for_extension(PurePosixPath(book.cover_path).suffix)
    return Response(
        content=cover_bytes,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/{book_id}/file")
def get_book_file(
    book_id: UUID,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
) -> Response:
    """Stream the stored EPUB or PDF inline from the configured private storage backend."""
    book = _get_book_or_404(db, book_id, current_user)

    try:
        file_bytes = storage.read_object(book.stored_file_path)
    except StorageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book file not found.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    media_type = PDF_MEDIA_TYPE if is_pdf_book(book) else EPUB_MEDIA_TYPE
    return Response(
        content=file_bytes,
        media_type=media_type,
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete("/{book_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_book(
    book_id: UUID,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
) -> Response:
    """Delete a book owned by the current user along with extracted data and stored files."""
    book = _get_book_or_404(db, book_id, current_user)

    keys_to_delete: list[str] = [book.stored_file_path]
    if book.cover_path:
        keys_to_delete.append(book.cover_path)

    episodes = db.scalars(
        select(PodcastEpisode).where(PodcastEpisode.book_id == book.id)
    ).all()
    ep_ids = [ep.id for ep in episodes]
    for ep in episodes:
        if ep.audio_storage_key:
            keys_to_delete.append(ep.audio_storage_key)
    if ep_ids:
        segments = db.scalars(
            select(PodcastSegment).where(PodcastSegment.episode_id.in_(ep_ids))
        ).all()
        for seg in segments:
            if seg.audio_storage_key:
                keys_to_delete.append(seg.audio_storage_key)

    try:
        db.delete(book)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Failed to delete book record (book_id=%s)", book_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete book.",
        ) from exc

    # Best-effort cleanup of private storage objects after DB deletion succeeds.
    storage.delete_objects(keys_to_delete)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{book_id}/progress", response_model=ReadingProgressResponse)
def get_reading_progress(
    book_id: UUID,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
) -> ReadingProgressResponse:
    """Return saved reading progress for a book, or an empty state if none exists."""
    book = _get_book_or_404(db, book_id, current_user)

    statement = select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    progress = db.scalar(statement)
    if progress is None:
        return ReadingProgressResponse.empty(book_id)

    return ReadingProgressResponse.from_model(progress)


@router.put("/{book_id}/progress", response_model=ReadingProgressResponse)
def upsert_reading_progress(
    book_id: UUID,
    payload: ReadingProgressUpdate,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
) -> ReadingProgressResponse:
    """Create or update reading progress for a book."""
    book = _get_book_or_404(db, book_id, current_user)

    statement = select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    progress = db.scalar(statement)

    if progress is None:
        progress = ReadingProgress(
            book_id=book_id,
            cfi=payload.cfi,
            chapter_href=payload.chapter_href,
            progress_percent=payload.progress_percent,
        )
        db.add(progress)
    else:
        progress.cfi = payload.cfi
        progress.chapter_href = payload.chapter_href
        progress.progress_percent = payload.progress_percent
        progress.updated_at = datetime.now(timezone.utc)

    try:
        db.commit()
        db.refresh(progress)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Failed to save reading progress")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save reading progress.",
        ) from exc

    return ReadingProgressResponse.from_model(progress)


@router.post("/{book_id}/recap", response_model=RecapResponse)
def create_book_recap(
    book_id: UUID,
    payload: RecapRequest | None = Body(default=None),
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
    sarvam_client: SarvamClient = Depends(get_sarvam_client),
) -> RecapResponse:
    """Generate a spoiler-free recap strictly up to the book's saved CFI."""
    book = _get_book_or_404(db, book_id, current_user)

    statement = select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    progress = db.scalar(statement)
    if progress is None or not progress.cfi.strip():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No saved reading progress found for this book.",
        )

    try:
        epub_bytes = storage.read_object(book.stored_file_path)
    except StorageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book file not found.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    if book.extraction_status == "no_text":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=book.extraction_error or NO_TEXT_PDF_MESSAGE,
        )

    try:
        extracted = extract_document_text_up_to_location(book, epub_bytes, progress.cfi)
    except CfiResolutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Could not resolve saved reading location: {exc.message}",
        ) from exc

    if not extracted.text.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No readable story text found before your saved reading position.",
        )

    response_language = _resolve_response_language(
        db,
        book,
        payload.language_code if payload else None,
    )

    try:
        result = sarvam_client.generate_recap(
            text=extracted.text,
            title=book.title,
            author=book.author,
            response_language=response_language,
        )
    except SarvamServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    generated_at = datetime.now(timezone.utc)
    boundary_spine: int | None = None
    boundary_char: int | None = None
    try:
        boundary = resolve_document_reading_boundary(book, epub_bytes, progress.cfi)
        boundary_spine = boundary.spine_index
        boundary_char = boundary.char_offset
    except CfiResolutionError:
        pass

    message_id = _persist_recap_message(
        db,
        book=book,
        message_type="recap_partial",
        content=result.recap,
        language_code=response_language,
        metadata={
            "cfi": extracted.cfi,
            "chapter_href": extracted.chapter_href,
            "progress_percent": progress.progress_percent,
            "chunk_count": result.chunk_count,
            "characters_processed": extracted.characters_extracted,
            "generated_at": generated_at.isoformat(),
        },
        boundary_cfi=extracted.cfi,
        boundary_spine_index=boundary_spine,
        boundary_char_offset=boundary_char,
        boundary_progress_percent=progress.progress_percent,
        boundary_is_completed=False,
    )

    return RecapResponse(
        book_id=book.id,
        title=book.title,
        recap=result.recap,
        cfi=extracted.cfi,
        chapter_href=extracted.chapter_href,
        progress_percent=progress.progress_percent,
        chunk_count=result.chunk_count,
        characters_processed=extracted.characters_extracted,
        language_code=response_language,
        message_id=message_id,
        generated_at=generated_at,
    )


@router.post("/{book_id}/recap/audio")
def create_recap_audio(
    book_id: UUID,
    payload: RecapAudioRequest,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
    tts_client: SarvamTtsClient = Depends(get_sarvam_tts_client),
) -> Response:
    """Convert an existing recap into WAV audio via Sarvam TTS without calling the LLM."""
    book = _get_book_or_404(db, book_id, current_user)

    statement = select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    progress = db.scalar(statement)
    if progress is None or not progress.cfi.strip():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No saved reading progress found for this book.",
        )

    if payload.cfi is not None and payload.cfi != progress.cfi.strip():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Reading position has changed since this recap was generated. Generate a fresh recap first.",
        )

    effective_language = _resolve_response_language(db, book, payload.language_code)
    try:
        resolved_speaker = resolve_tts_speaker(
            effective_language,
            english_default_speaker=settings.sarvam_tts_speaker,
            overrides=settings.sarvam_tts_speaker_overrides,
            model=settings.sarvam_tts_model,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    cache_hash = compute_recap_audio_cache_hash(
        text=payload.text,
        model=settings.sarvam_tts_model,
        speaker=resolved_speaker,
        language_code=effective_language,
        output_format=settings.sarvam_tts_output_format,
    )
    object_key = build_full_recap_audio_object_key(book_id, cache_hash)

    def _build_partial_audio_response(
        audio_bytes: bytes,
        content_type: str,
        *,
        cache_hit: bool,
    ) -> Response:
        headers = {
            "Content-Disposition": 'inline; filename="recap.wav"',
            "Cache-Control": "no-store",
            "X-Audio-Language": effective_language,
            "X-Audio-Cache-Hash": cache_hash,
            "X-Audio-Cache-Hit": "true" if cache_hit else "false",
        }
        if resolved_speaker:
            headers["X-Audio-Speaker"] = resolved_speaker
        return Response(
            content=audio_bytes,
            media_type=content_type,
            headers=headers,
        )

    def _try_read_cached_partial_audio() -> bytes | None:
        try:
            cached_bytes = storage.read_object(object_key)
        except (StorageNotFoundError, StorageError):
            return None
        return cached_bytes if cached_bytes else None

    # 1. For persisted recap cards (message_id provided), check cache first so
    #    replay-on-demand skips Sarvam TTS when audio already exists.
    use_cache = payload.message_id is not None
    if use_cache:
        cached_bytes = _try_read_cached_partial_audio()
        if cached_bytes is not None:
            _attach_audio_to_recap_message(
                db,
                book_id=book_id,
                message_id=payload.message_id,
                audio_metadata={
                    "language_code": effective_language,
                    "speaker": resolved_speaker,
                    "cache_hash": cache_hash,
                    "content_type": "audio/wav",
                    "size_bytes": len(cached_bytes),
                },
            )
            logger.info(
                "Partial recap audio cache hit (book_id=%s, object_key=%s, size_bytes=%d)",
                book_id,
                object_key,
                len(cached_bytes),
            )
            return _build_partial_audio_response(cached_bytes, "audio/wav", cache_hit=True)

    # 2. Deduplicate concurrent synthesis for the same recap audio key in-process.
    inflight_lock = _get_inflight_lock(f"recap-audio:{book_id}:{cache_hash}")
    with inflight_lock:
        if use_cache:
            cached_bytes = _try_read_cached_partial_audio()
            if cached_bytes is not None:
                _attach_audio_to_recap_message(
                    db,
                    book_id=book_id,
                    message_id=payload.message_id,
                    audio_metadata={
                        "language_code": effective_language,
                        "speaker": resolved_speaker,
                        "cache_hash": cache_hash,
                        "content_type": "audio/wav",
                        "size_bytes": len(cached_bytes),
                    },
                )
                return _build_partial_audio_response(cached_bytes, "audio/wav", cache_hit=True)

        try:
            result = tts_client.synthesize_text(
                payload.text,
                language_code=effective_language,
                speaker=resolved_speaker,
            )
        except SarvamTtsError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        if use_cache:
            # Best-effort persist WAV so future Listen clicks can reuse cached audio.
            try:
                storage.put_object(object_key, result.audio_bytes, result.content_type, upsert=True)
                _attach_audio_to_recap_message(
                    db,
                    book_id=book_id,
                    message_id=payload.message_id,
                    audio_metadata={
                        "language_code": result.language_code,
                        "speaker": result.speaker,
                        "cache_hash": cache_hash,
                        "content_type": result.content_type,
                        "size_bytes": len(result.audio_bytes),
                    },
                )
            except StorageError:
                logger.warning(
                    "Could not persist partial recap audio object (book_id=%s, message_id=%s)",
                    book_id,
                    payload.message_id,
                )

        return _build_partial_audio_response(
            result.audio_bytes,
            result.content_type,
            cache_hit=False,
        )


@router.get("/{book_id}/recap/full", response_model=FullBookRecapResponse)
def get_cached_full_book_recap(
    book_id: UUID,
    language_code: str | None = Query(default=None),
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
) -> FullBookRecapResponse:
    """Return an existing cached full-book recap without invoking Sarvam AI."""
    book = _get_book_or_404(db, book_id, current_user)
    effective_language = _resolve_response_language(db, book, language_code)

    cache_hash, recap_object_key = _full_book_cache_identity(book, settings, effective_language)
    mem_cached = _get_memory_full_book_cache(cache_hash)
    if mem_cached is not None:
        return mem_cached.model_copy(update={"cached": True, "language_code": effective_language})

    persisted = _read_cached_full_book_recap(storage, recap_object_key)
    if persisted is not None:
        _store_memory_full_book_cache(cache_hash, persisted)
        return persisted.model_copy(update={"cached": True, "language_code": effective_language})

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="No saved full-book recap found for this book.",
    )


@router.post("/{book_id}/recap/full", response_model=FullBookRecapResponse)
def create_full_book_recap(
    book_id: UUID,
    payload: RecapRequest | None = Body(default=None),
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
    sarvam_client: SarvamClient = Depends(get_sarvam_client),
) -> FullBookRecapResponse:
    """Generate a structured full-book recap once a book is marked completed."""
    request_started_at = time.perf_counter()
    req_id = uuid.uuid4().hex[:8]
    logger.info(
        "Full-book recap request start (req_id=%s, book_id=%s, model=%s, storage_backend=%s)",
        req_id,
        book_id,
        settings.sarvam_model,
        settings.storage_backend,
    )

    book = _get_book_or_404(db, book_id, current_user)

    statement = select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    progress = db.scalar(statement)
    if progress is None or not progress.cfi.strip():
        logger.info(
            "Full-book recap request aborted: no progress (book_id=%s, total_ms=%d)",
            book_id,
            int(round((time.perf_counter() - request_started_at) * 1000)),
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Complete the book before generating a full-book recap.",
        )

    threshold = settings.book_completion_threshold_percent
    if progress.progress_percent < threshold:
        logger.info(
            "Full-book recap request aborted: incomplete (book_id=%s, progress=%.2f, threshold=%.2f, total_ms=%d)",
            book_id,
            progress.progress_percent,
            threshold,
            int(round((time.perf_counter() - request_started_at) * 1000)),
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Complete the book before generating a full-book recap "
                f"(currently at {progress.progress_percent:.1f}%, requires at least {threshold:.0f}%)."
            ),
        )

    effective_language = _resolve_response_language(
        db,
        book,
        payload.language_code if payload else None,
    )
    cache_hash, recap_object_key = _full_book_cache_identity(book, settings, effective_language)

    def _persist_full_card(resp: FullBookRecapResponse) -> FullBookRecapResponse:
        msg_id = _persist_recap_message(
            db,
            book=book,
            message_type="recap_full",
            content=resp.overall_story or resp.narration_text,
            language_code=effective_language,
            metadata={
                "overall_story": resp.overall_story,
                "major_events": resp.major_events,
                "character_development": resp.character_development,
                "themes": resp.themes,
                "ending": resp.ending,
                "narration_text": resp.narration_text,
                "chapters_included": resp.chapters_included,
                "chunk_count": resp.chunk_count,
                "characters_processed": resp.characters_processed,
                "cached": resp.cached,
                "generated_at": resp.generated_at.isoformat(),
            },
            boundary_cfi=progress.cfi,
            boundary_spine_index=None,
            boundary_char_offset=None,
            boundary_progress_percent=progress.progress_percent,
            boundary_is_completed=True,
        )
        return resp.model_copy(update={"message_id": msg_id, "language_code": effective_language})

    # Fast path: in-memory cache hit.
    mem_cached = _get_memory_full_book_cache(cache_hash)
    if mem_cached is not None:
        logger.info(
            "Full-book recap request complete (req_id=%s, book_id=%s, cache_layer=memory, cache_hit=True, total_ms=%d)",
            req_id,
            book_id,
            int(round((time.perf_counter() - request_started_at) * 1000)),
        )
        return _persist_full_card(mem_cached.model_copy(update={"cached": True}))

    # Persistent cache check (survives restarts and Vercel cold starts).
    cache_read_started_at = time.perf_counter()
    persisted = _read_cached_full_book_recap(storage, recap_object_key)
    cache_read_ms = int(round((time.perf_counter() - cache_read_started_at) * 1000))
    if persisted is not None:
        _store_memory_full_book_cache(cache_hash, persisted)
        logger.info(
            "Full-book recap request complete (req_id=%s, book_id=%s, cache_layer=storage, cache_hit=True, "
            "object_key=%s, cache_read_ms=%d, total_ms=%d)",
            req_id,
            book_id,
            recap_object_key,
            cache_read_ms,
            int(round((time.perf_counter() - request_started_at) * 1000)),
        )
        return _persist_full_card(persisted.model_copy(update={"cached": True}))

    # Deduplicate concurrent generation requests in the same process.
    lock_wait_started_at = time.perf_counter()
    inflight_lock = _get_inflight_lock(f"recap-text:{cache_hash}")
    with inflight_lock:
        lock_wait_ms = int(round((time.perf_counter() - lock_wait_started_at) * 1000))
        mem_cached = _get_memory_full_book_cache(cache_hash)
        if mem_cached is not None:
            logger.info(
                "Full-book recap request complete after wait (req_id=%s, book_id=%s, cache_layer=memory, "
                "cache_hit=True, lock_wait_ms=%d, total_ms=%d)",
                req_id,
                book_id,
                lock_wait_ms,
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            return _persist_full_card(mem_cached.model_copy(update={"cached": True}))

        persisted = _read_cached_full_book_recap(storage, recap_object_key)
        if persisted is not None:
            _store_memory_full_book_cache(cache_hash, persisted)
            logger.info(
                "Full-book recap request complete after wait (req_id=%s, book_id=%s, cache_layer=storage, "
                "cache_hit=True, object_key=%s, lock_wait_ms=%d, total_ms=%d)",
                req_id,
                book_id,
                recap_object_key,
                lock_wait_ms,
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            return _persist_full_card(persisted.model_copy(update={"cached": True}))

        storage_started_at = time.perf_counter()
        try:
            epub_bytes = storage.read_object(book.stored_file_path)
        except StorageNotFoundError as exc:
            logger.warning(
                "Full-book recap EPUB missing (book_id=%s, object_key=%s, storage_read_ms=%d, total_ms=%d)",
                book_id,
                book.stored_file_path,
                int(round((time.perf_counter() - storage_started_at) * 1000)),
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Book file not found.",
            ) from exc
        except StorageError as exc:
            logger.warning(
                "Full-book recap EPUB read failed (book_id=%s, object_key=%s, status=%d, storage_read_ms=%d, total_ms=%d)",
                book_id,
                book.stored_file_path,
                exc.status_code,
                int(round((time.perf_counter() - storage_started_at) * 1000)),
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        storage_read_ms = int(round((time.perf_counter() - storage_started_at) * 1000))

        if book.extraction_status == "no_text":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=book.extraction_error or NO_TEXT_PDF_MESSAGE,
            )

        extract_started_at = time.perf_counter()
        try:
            extracted = extract_document_full_text(book, epub_bytes)
        except CfiResolutionError as exc:
            logger.warning(
                "Full-book recap extraction failed (book_id=%s, extract_ms=%d, total_ms=%d)",
                book_id,
                int(round((time.perf_counter() - extract_started_at) * 1000)),
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Could not extract book content: {exc.message}",
            ) from exc
        extract_ms = int(round((time.perf_counter() - extract_started_at) * 1000))

        if not extracted.text.strip():
            logger.warning(
                "Full-book recap extraction empty (book_id=%s, extract_ms=%d, total_ms=%d)",
                book_id,
                extract_ms,
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="No readable story text found in this book.",
            )

        llm_started_at = time.perf_counter()
        try:
            result = sarvam_client.generate_full_book_recap(
                text=extracted.text,
                title=book.title,
                author=book.author,
                response_language=effective_language,
            )
        except SarvamServiceError as exc:
            logger.warning(
                "Full-book recap LLM failed (book_id=%s, status=%d, llm_ms=%d, total_ms=%d)",
                book_id,
                exc.status_code,
                int(round((time.perf_counter() - llm_started_at) * 1000)),
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        llm_ms = int(round((time.perf_counter() - llm_started_at) * 1000))

        response = FullBookRecapResponse(
            book_id=book.id,
            title=book.title,
            overall_story=result.overall_story,
            major_events=result.major_events,
            character_development=result.character_development,
            themes=result.themes,
            ending=result.ending,
            narration_text=result.narration_text,
            chapters_included=extracted.chapters_included,
            chunk_count=result.chunk_count,
            characters_processed=extracted.characters_extracted,
            cached=False,
            language_code=effective_language,
            generated_at=datetime.now(timezone.utc),
        )

        # Persist only completed, valid full-book recaps.
        cache_write_started_at = time.perf_counter()
        persisted_ok = _write_cached_full_book_recap(storage, recap_object_key, response)
        cache_write_ms = int(round((time.perf_counter() - cache_write_started_at) * 1000))
        _store_memory_full_book_cache(cache_hash, response)
        response = _persist_full_card(response)

        logger.info(
            "Full-book recap request complete (req_id=%s, book_id=%s, cache_hit=False, persisted=%s, "
            "object_key=%s, epub_bytes=%d, chapters=%d, chars=%d, chunk_count=%d, "
            "cache_read_ms=%d, lock_wait_ms=%d, storage_read_ms=%d, extract_ms=%d, "
            "llm_ms=%d, cache_write_ms=%d, total_ms=%d)",
            req_id,
            book_id,
            persisted_ok,
            recap_object_key,
            len(epub_bytes),
            extracted.chapters_included,
            extracted.characters_extracted,
            result.chunk_count,
            cache_read_ms,
            lock_wait_ms,
            storage_read_ms,
            extract_ms,
            llm_ms,
            cache_write_ms,
            int(round((time.perf_counter() - request_started_at) * 1000)),
        )
        return response


@router.post("/{book_id}/recap/full/audio", response_model=FullBookRecapAudioResponse)
def create_full_book_recap_audio(
    book_id: UUID,
    payload: RecapAudioRequest,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
    tts_client: SarvamTtsClient = Depends(get_sarvam_tts_client),
) -> FullBookRecapAudioResponse:
    """Synthesize (or reuse cached) full-book WAV audio and return a playback URL.

    In Supabase mode, uploads the WAV directly to the private bucket and returns
    a short-lived signed URL so large audio files bypass Vercel's HTTP response path.
    In local mode, returns a backend streaming URL backed by local storage.
    """
    request_started_at = time.perf_counter()
    bucket_name = (
        settings.supabase_storage_bucket
        if settings.storage_backend == "supabase"
        else str(settings.storage_path)
    )
    logger.info(
        "Full-book recap audio request start (book_id=%s, storage_backend=%s, bucket=%s, text_chars=%d)",
        book_id,
        settings.storage_backend,
        bucket_name,
        len(payload.text),
    )

    book = _get_book_or_404(db, book_id, current_user)

    statement = select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    progress = db.scalar(statement)
    if progress is None or not progress.cfi.strip():
        logger.info(
            "Full-book recap audio aborted: no progress (book_id=%s, total_ms=%d)",
            book_id,
            int(round((time.perf_counter() - request_started_at) * 1000)),
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Complete the book before generating full-book recap audio.",
        )

    threshold = settings.book_completion_threshold_percent
    if progress.progress_percent < threshold:
        logger.info(
            "Full-book recap audio aborted: incomplete (book_id=%s, progress=%.2f, threshold=%.2f, total_ms=%d)",
            book_id,
            progress.progress_percent,
            threshold,
            int(round((time.perf_counter() - request_started_at) * 1000)),
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Complete the book before generating full-book recap audio "
                f"(currently at {progress.progress_percent:.1f}%, requires at least {threshold:.0f}%)."
            ),
        )

    effective_language = _resolve_response_language(db, book, payload.language_code)
    try:
        resolved_speaker = resolve_tts_speaker(
            effective_language,
            english_default_speaker=settings.sarvam_tts_speaker,
            overrides=settings.sarvam_tts_speaker_overrides,
            model=settings.sarvam_tts_model,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    # If a saved full-book recap exists for this book/config/language, ensure audio matches it exactly.
    recap_cache_hash, recap_object_key = _full_book_cache_identity(book, settings, effective_language)
    saved_recap = _get_memory_full_book_cache(recap_cache_hash)
    if saved_recap is None:
        saved_recap = _read_cached_full_book_recap(storage, recap_object_key)
        if saved_recap is not None:
            _store_memory_full_book_cache(recap_cache_hash, saved_recap)

    if saved_recap is not None and payload.text != saved_recap.narration_text.strip():
        logger.warning(
            "Full-book recap audio rejected stale narration text (book_id=%s, requested_chars=%d, saved_chars=%d)",
            book_id,
            len(payload.text),
            len(saved_recap.narration_text.strip()),
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Full-book recap has changed since this view loaded. Reopen the recap before generating audio.",
        )

    cache_hash = compute_recap_audio_cache_hash(
        text=payload.text,
        model=settings.sarvam_tts_model,
        speaker=resolved_speaker,
        language_code=effective_language,
        output_format=settings.sarvam_tts_output_format,
    )
    object_key = build_full_recap_audio_object_key(book_id, cache_hash)
    expires_in = settings.supabase_signed_url_expires_seconds
    local_stream_url = f"{settings.api_v1_prefix}/books/{book_id}/recap/full/audio/{cache_hash}"

    # 1. Check cache first (issuing a fresh signed URL without calling Sarvam TTS).
    def check_audio_cache() -> tuple[bool, str | None, int]:
        started = time.perf_counter()
        try:
            url = storage.create_signed_url(object_key, expires_in)
        except StorageNotFoundError:
            ms = int(round((time.perf_counter() - started) * 1000))
            logger.info(
                "Full-book recap audio cache miss (expected; book_id=%s, bucket=%s, object_key=%s, sign_check_ms=%d)",
                book_id,
                bucket_name,
                object_key,
                ms,
            )
            return False, None, ms
        except StorageError as exc:
            ms = int(round((time.perf_counter() - started) * 1000))
            logger.warning(
                "Full-book recap audio cache-check sign failed (book_id=%s, bucket=%s, object_key=%s, status=%d, sign_check_ms=%d, total_ms=%d)",
                book_id,
                bucket_name,
                object_key,
                exc.status_code,
                ms,
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        else:
            ms = int(round((time.perf_counter() - started) * 1000))
            return True, url, ms

    def build_cached_audio_response(url: str | None, ms: int) -> FullBookRecapAudioResponse:
        _attach_audio_to_recap_message(
            db,
            book_id=book_id,
            message_id=payload.message_id,
            audio_metadata={
                "language_code": effective_language,
                "speaker": resolved_speaker,
                "cache_hash": cache_hash,
                "content_type": "audio/wav",
            },
        )
        logger.info(
            "Full-book recap audio request complete (book_id=%s, bucket=%s, object_key=%s, "
            "cache_hit=True, has_signed_url=%s, sign_check_ms=%d, total_ms=%d)",
            book_id,
            bucket_name,
            object_key,
            url is not None,
            ms,
            int(round((time.perf_counter() - request_started_at) * 1000)),
        )
        if url is not None:
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
            return FullBookRecapAudioResponse(
                book_id=book_id,
                audio_url=url,
                content_type="audio/wav",
                language_code=effective_language,
                speaker=resolved_speaker,
                expires_in=expires_in,
                expires_at=expires_at,
                cached=True,
            )
        return FullBookRecapAudioResponse(
            book_id=book_id,
            audio_url=local_stream_url,
            content_type="audio/wav",
            language_code=effective_language,
            speaker=resolved_speaker,
            expires_in=None,
            expires_at=None,
            cached=True,
        )

    cache_hit, signed_url, sign_check_ms = check_audio_cache()
    if cache_hit:
        return build_cached_audio_response(signed_url, sign_check_ms)

    # Deduplicate concurrent TTS synthesis for the same audio cache key in-process.
    inflight_lock = _get_inflight_lock(f"recap-audio:{book_id}:{cache_hash}")
    with inflight_lock:
        cache_hit, signed_url, sign_check_ms = check_audio_cache()
        if cache_hit:
            return build_cached_audio_response(signed_url, sign_check_ms)

        # 2. Cache miss: synthesize full-book recap audio with existing Sarvam TTS pipeline.
        tts_started_at = time.perf_counter()
        try:
            result = tts_client.synthesize_text(
                payload.text,
                language_code=effective_language,
                speaker=resolved_speaker,
            )
        except SarvamTtsError as exc:
            logger.warning(
                "Full-book recap audio TTS failed (book_id=%s, status=%d, tts_ms=%d, total_ms=%d)",
                book_id,
                exc.status_code,
                int(round((time.perf_counter() - tts_started_at) * 1000)),
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        tts_ms = int(round((time.perf_counter() - tts_started_at) * 1000))

        # 3. Persist WAV directly to the configured storage backend (upsert=True handles races).
        upload_started_at = time.perf_counter()
        try:
            storage.put_object(object_key, result.audio_bytes, result.content_type, upsert=True)
        except StorageError as exc:
            logger.warning(
                "Full-book recap audio upload failed (book_id=%s, bucket=%s, object_key=%s, status=%d, size_bytes=%d, upload_ms=%d, total_ms=%d)",
                book_id,
                bucket_name,
                object_key,
                exc.status_code,
                len(result.audio_bytes),
                int(round((time.perf_counter() - upload_started_at) * 1000)),
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        upload_ms = int(round((time.perf_counter() - upload_started_at) * 1000))

        # 4. Issue a short-lived signed URL (or local streaming URL in local dev mode).
        sign_after_started_at = time.perf_counter()
        try:
            signed_url = storage.create_signed_url(object_key, expires_in)
        except StorageError as exc:
            logger.warning(
                "Full-book recap audio post-upload sign failed (book_id=%s, bucket=%s, object_key=%s, status=%d, sign_after_upload_ms=%d, total_ms=%d)",
                book_id,
                bucket_name,
                object_key,
                exc.status_code,
                int(round((time.perf_counter() - sign_after_started_at) * 1000)),
                int(round((time.perf_counter() - request_started_at) * 1000)),
            )
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        sign_after_upload_ms = int(round((time.perf_counter() - sign_after_started_at) * 1000))

        logger.info(
            "Full-book recap audio request complete (book_id=%s, bucket=%s, object_key=%s, "
            "cache_hit=False, chunk_count=%d, size_bytes=%d, has_signed_url=%s, "
            "sign_check_ms=%d, tts_ms=%d, upload_ms=%d, sign_after_upload_ms=%d, total_ms=%d)",
            book_id,
            bucket_name,
            object_key,
            result.chunk_count,
            len(result.audio_bytes),
            signed_url is not None,
            sign_check_ms,
            tts_ms,
            upload_ms,
            sign_after_upload_ms,
            int(round((time.perf_counter() - request_started_at) * 1000)),
        )

        _attach_audio_to_recap_message(
            db,
            book_id=book_id,
            message_id=payload.message_id,
            audio_metadata={
                "language_code": result.language_code,
                "speaker": result.speaker,
                "cache_hash": cache_hash,
                "content_type": result.content_type,
                "size_bytes": len(result.audio_bytes),
            },
        )

        if signed_url is not None:
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
            return FullBookRecapAudioResponse(
                book_id=book_id,
                audio_url=signed_url,
                content_type=result.content_type,
                language_code=result.language_code,
                speaker=result.speaker,
                expires_in=expires_in,
                expires_at=expires_at,
                cached=False,
                size_bytes=len(result.audio_bytes),
            )

        return FullBookRecapAudioResponse(
            book_id=book_id,
            audio_url=local_stream_url,
            content_type=result.content_type,
            language_code=result.language_code,
            speaker=result.speaker,
            expires_in=None,
            expires_at=None,
            cached=False,
            size_bytes=len(result.audio_bytes),
        )


@router.get("/{book_id}/recap/full/audio/{cache_hash}")
def get_cached_full_book_recap_audio(
    book_id: UUID,
    cache_hash: str,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
) -> Response:
    """Stream cached full-book recap WAV audio (used in local development mode)."""
    if not _CACHE_HASH_RE.match(cache_hash):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Audio recap not found.",
        )

    book = _get_book_or_404(db, book_id, current_user)

    object_key = build_full_recap_audio_object_key(book_id, cache_hash)
    try:
        audio_bytes = storage.read_object(object_key)
    except StorageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Audio recap not found.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    return Response(
        content=audio_bytes,
        media_type="audio/wav",
        headers={
            "Content-Disposition": 'inline; filename="full-recap.wav"',
            "Cache-Control": "private, max-age=900",
        },
    )
