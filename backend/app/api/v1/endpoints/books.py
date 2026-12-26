import logging
import re
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from threading import Lock
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models.book import Book
from app.models.reading_progress import ReadingProgress
from app.schemas.book import BookResponse
from app.schemas.reading_progress import ReadingProgressResponse, ReadingProgressUpdate
from app.schemas.recap import (
    FullBookRecapAudioResponse,
    FullBookRecapResponse,
    RecapAudioRequest,
    RecapResponse,
)
from app.services.epub import (
    InvalidEpubError,
    parse_and_validate_epub,
    sanitize_original_filename,
)
from app.services.epub_text import (
    CfiResolutionError,
    extract_full_book_text,
    extract_text_up_to_cfi,
)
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
    StorageBackend,
    StorageError,
    StorageNotFoundError,
    build_full_recap_audio_object_key,
    compute_recap_audio_cache_hash,
    content_type_for_extension,
    get_storage_backend,
)

_CACHE_HASH_RE = re.compile(r"^[0-9a-f]{32}$")

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/books", tags=["books"])

UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MiB
FULL_BOOK_CACHE_MAX_ENTRIES = 32

_full_book_cache_lock = Lock()
_full_book_recap_cache: OrderedDict[tuple[str, str, str], FullBookRecapResponse] = (
    OrderedDict()
)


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


@router.post(
    "",
    response_model=BookResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_book(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
) -> BookResponse:
    """Upload, validate, extract metadata from, and store an EPUB book."""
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
        title=metadata.title,
        author=metadata.author,
        original_filename=original_filename,
        stored_file_path=stored.stored_file_path,
        cover_path=stored.cover_path,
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

    return BookResponse.from_book(book, settings.api_v1_prefix)


@router.get("", response_model=list[BookResponse])
def list_books(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[BookResponse]:
    """List books ordered from newest to oldest."""
    statement = select(Book).order_by(Book.created_at.desc())
    books = db.scalars(statement).all()
    return [BookResponse.from_book(book, settings.api_v1_prefix) for book in books]


@router.get("/{book_id}", response_model=BookResponse)
def get_book(
    book_id: UUID,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> BookResponse:
    """Retrieve metadata for a single book."""
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )
    return BookResponse.from_book(book, settings.api_v1_prefix)


@router.get("/{book_id}/cover")
def get_book_cover(
    book_id: UUID,
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
) -> Response:
    """Stream the stored cover image from the configured private storage backend."""
    book = db.get(Book, book_id)
    if book is None or not book.cover_path:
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
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
) -> Response:
    """Stream the stored EPUB inline from the configured private storage backend."""
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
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

    return Response(
        content=epub_bytes,
        media_type=EPUB_MEDIA_TYPE,
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/{book_id}/progress", response_model=ReadingProgressResponse)
def get_reading_progress(
    book_id: UUID,
    db: Session = Depends(get_db),
) -> ReadingProgressResponse:
    """Return saved reading progress for a book, or an empty state if none exists."""
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )

    statement = select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    progress = db.scalar(statement)
    if progress is None:
        return ReadingProgressResponse.empty(book_id)

    return ReadingProgressResponse.from_model(progress)


@router.put("/{book_id}/progress", response_model=ReadingProgressResponse)
def upsert_reading_progress(
    book_id: UUID,
    payload: ReadingProgressUpdate,
    db: Session = Depends(get_db),
) -> ReadingProgressResponse:
    """Create or update reading progress for a book."""
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )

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
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
    sarvam_client: SarvamClient = Depends(get_sarvam_client),
) -> RecapResponse:
    """Generate a spoiler-free recap strictly up to the book's saved CFI."""
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )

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

    try:
        extracted = extract_text_up_to_cfi(epub_bytes, progress.cfi)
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

    try:
        result = sarvam_client.generate_recap(
            text=extracted.text,
            title=book.title,
            author=book.author,
        )
    except SarvamServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    return RecapResponse(
        book_id=book.id,
        title=book.title,
        recap=result.recap,
        cfi=extracted.cfi,
        chapter_href=extracted.chapter_href,
        progress_percent=progress.progress_percent,
        chunk_count=result.chunk_count,
        characters_processed=extracted.characters_extracted,
        generated_at=datetime.now(timezone.utc),
    )


@router.post("/{book_id}/recap/audio")
def create_recap_audio(
    book_id: UUID,
    payload: RecapAudioRequest,
    db: Session = Depends(get_db),
    tts_client: SarvamTtsClient = Depends(get_sarvam_tts_client),
) -> Response:
    """Convert an existing recap into WAV audio via Sarvam TTS without calling the LLM."""
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )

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

    try:
        result = tts_client.synthesize_text(payload.text)
    except SarvamTtsError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    return Response(
        content=result.audio_bytes,
        media_type=result.content_type,
        headers={
            "Content-Disposition": 'inline; filename="recap.wav"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/{book_id}/recap/full", response_model=FullBookRecapResponse)
def create_full_book_recap(
    book_id: UUID,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
    sarvam_client: SarvamClient = Depends(get_sarvam_client),
) -> FullBookRecapResponse:
    """Generate a structured full-book recap once a book is marked completed."""
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )

    statement = select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    progress = db.scalar(statement)
    if progress is None or not progress.cfi.strip():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Complete the book before generating a full-book recap.",
        )

    threshold = settings.book_completion_threshold_percent
    if progress.progress_percent < threshold:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Complete the book before generating a full-book recap "
                f"(currently at {progress.progress_percent:.1f}%, requires at least {threshold:.0f}%)."
            ),
        )

    cache_key = (str(book.id), book.updated_at.isoformat(), settings.sarvam_model)
    with _full_book_cache_lock:
        cached_response = _full_book_recap_cache.get(cache_key)
        if cached_response is not None:
            _full_book_recap_cache.move_to_end(cache_key)
            return cached_response.model_copy(update={"cached": True})

    try:
        epub_bytes = storage.read_object(book.stored_file_path)
    except StorageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book file not found.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    try:
        extracted = extract_full_book_text(epub_bytes)
    except CfiResolutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Could not extract book content: {exc.message}",
        ) from exc

    if not extracted.text.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No readable story text found in this book.",
        )

    try:
        result = sarvam_client.generate_full_book_recap(
            text=extracted.text,
            title=book.title,
            author=book.author,
        )
    except SarvamServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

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
        generated_at=datetime.now(timezone.utc),
    )

    with _full_book_cache_lock:
        _full_book_recap_cache[cache_key] = response
        _full_book_recap_cache.move_to_end(cache_key)
        while len(_full_book_recap_cache) > FULL_BOOK_CACHE_MAX_ENTRIES:
            _full_book_recap_cache.popitem(last=False)

    return response


@router.post("/{book_id}/recap/full/audio", response_model=FullBookRecapAudioResponse)
def create_full_book_recap_audio(
    book_id: UUID,
    payload: RecapAudioRequest,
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
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )

    statement = select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    progress = db.scalar(statement)
    if progress is None or not progress.cfi.strip():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Complete the book before generating full-book recap audio.",
        )

    threshold = settings.book_completion_threshold_percent
    if progress.progress_percent < threshold:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Complete the book before generating full-book recap audio "
                f"(currently at {progress.progress_percent:.1f}%, requires at least {threshold:.0f}%)."
            ),
        )

    cache_hash = compute_recap_audio_cache_hash(
        text=payload.text,
        model=settings.sarvam_tts_model,
        speaker=settings.sarvam_tts_speaker,
        language_code=settings.sarvam_tts_language_code,
        output_format=settings.sarvam_tts_output_format,
    )
    object_key = build_full_recap_audio_object_key(book_id, cache_hash)
    expires_in = settings.supabase_signed_url_expires_seconds
    local_stream_url = f"{settings.api_v1_prefix}/books/{book_id}/recap/full/audio/{cache_hash}"

    # 1. Check cache first (issuing a fresh signed URL without calling Sarvam TTS).
    try:
        signed_url = storage.create_signed_url(object_key, expires_in)
    except StorageNotFoundError:
        signed_url = None
        cache_hit = False
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    else:
        cache_hit = True

    if cache_hit:
        if signed_url is not None:
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
            return FullBookRecapAudioResponse(
                book_id=book_id,
                audio_url=signed_url,
                content_type="audio/wav",
                expires_in=expires_in,
                expires_at=expires_at,
                cached=True,
            )
        return FullBookRecapAudioResponse(
            book_id=book_id,
            audio_url=local_stream_url,
            content_type="audio/wav",
            expires_in=None,
            expires_at=None,
            cached=True,
        )

    # 2. Cache miss: synthesize full-book recap audio with existing Sarvam TTS pipeline.
    try:
        result = tts_client.synthesize_text(payload.text)
    except SarvamTtsError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    # 3. Persist WAV directly to the configured storage backend (upsert=True handles races).
    try:
        storage.put_object(object_key, result.audio_bytes, result.content_type, upsert=True)
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    # 4. Issue a short-lived signed URL (or local streaming URL in local dev mode).
    try:
        signed_url = storage.create_signed_url(object_key, expires_in)
    except StorageError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    if signed_url is not None:
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        return FullBookRecapAudioResponse(
            book_id=book_id,
            audio_url=signed_url,
            content_type=result.content_type,
            expires_in=expires_in,
            expires_at=expires_at,
            cached=False,
            size_bytes=len(result.audio_bytes),
        )

    return FullBookRecapAudioResponse(
        book_id=book_id,
        audio_url=local_stream_url,
        content_type=result.content_type,
        expires_in=None,
        expires_at=None,
        cached=False,
        size_bytes=len(result.audio_bytes),
    )


@router.get("/{book_id}/recap/full/audio/{cache_hash}")
def get_cached_full_book_recap_audio(
    book_id: UUID,
    cache_hash: str,
    db: Session = Depends(get_db),
    storage: StorageBackend = Depends(get_storage_backend),
) -> Response:
    """Stream cached full-book recap WAV audio (used in local development mode)."""
    if not _CACHE_HASH_RE.match(cache_hash):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Audio recap not found.",
        )

    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Book not found.",
        )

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
