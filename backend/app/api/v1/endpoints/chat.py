import json
import logging
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.endpoints.books import (
    _effective_book_language,
    _get_book_or_404,
    _resolve_response_language,
)
from app.core.auth import AuthenticatedUser, require_auth_when_enabled
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models.book import Book
from app.models.chat import BookIndexStatus, ChatConversation, ChatMessage
from app.models.reading_progress import ReadingProgress
from app.schemas.chat import (
    BookIndexResponse,
    ChatClearResponse,
    ChatHistoryResponse,
    ChatMessageResponse,
    ChatPreferencesResponse,
    ChatPreferencesUpdate,
    ChatRequest,
    ChatResponse,
    ChatSourceReference,
)
from app.services.document_text import resolve_document_reading_boundary
from app.services.epub_text import CfiResolutionError, ReadingBoundary
from app.services.pdf import NO_TEXT_PDF_MESSAGE
from app.services.retrieval import (
    RETRIEVAL_MODE_LEXICAL,
    RetrievedPassage,
    ensure_book_indexed,
    retrieve_spoiler_safe_passages,
)
from app.services.sarvam import SarvamClient, SarvamServiceError, get_sarvam_client
from app.services.storage import (
    StorageBackend,
    StorageError,
    StorageNotFoundError,
    get_storage_backend,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/books",
    tags=["chat"],
    dependencies=[Depends(require_auth_when_enabled)],
)


def _deserialize_sources(raw: str | None) -> list[ChatSourceReference]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [ChatSourceReference.model_validate(item) for item in data]
    except (ValueError, TypeError):
        return []
    return []


def _deserialize_metadata(raw: str | None) -> dict[str, object] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except (ValueError, TypeError):
        return None
    return None


def _to_message_response(msg: ChatMessage) -> ChatMessageResponse:
    role = "assistant" if msg.role == "assistant" else "user"
    msg_type = msg.message_type or "chat"
    if msg_type not in ("chat", "recap_partial", "recap_full", "passage_question"):
        msg_type = "chat"
    return ChatMessageResponse(
        id=msg.id,
        role=role,
        message_type=msg_type,  # type: ignore[arg-type]
        language_code=msg.language_code,
        content=msg.content,
        metadata=_deserialize_metadata(msg.metadata_json),
        sources=_deserialize_sources(msg.sources_json),
        boundary_chapter_href=None,
        boundary_progress_percent=msg.boundary_progress_percent,
        boundary_is_completed=bool(msg.boundary_is_completed),
        created_at=msg.created_at,
    )


def _is_message_safe_for_boundary(
    msg: ChatMessage,
    *,
    boundary: ReadingBoundary | None,
    is_completed: bool,
) -> bool:
    """Return True only if a historical message cannot leak unread future content."""
    if is_completed:
        return True
    if boundary is None:
        return False
    if msg.boundary_is_completed:
        return False
    if msg.boundary_spine_index is None:
        return False
    if msg.boundary_spine_index > boundary.spine_index:
        return False
    if msg.boundary_spine_index < boundary.spine_index:
        return True
    # Same chapter: require char offset <= current boundary char offset.
    if msg.boundary_char_offset is None:
        return False
    return msg.boundary_char_offset <= boundary.char_offset


def _load_safe_history_for_context(
    messages: list[ChatMessage],
    *,
    boundary: ReadingBoundary | None,
    is_completed: bool,
    max_messages: int,
) -> list[tuple[str, str]]:
    """Filter persisted history so moving backward never leaks later-position messages."""
    safe_turns: list[tuple[str, str]] = []
    for msg in messages:
        if _is_message_safe_for_boundary(msg, boundary=boundary, is_completed=is_completed):
            safe_turns.append((msg.role, msg.content))
    if max_messages <= 0:
        return []
    return safe_turns[-max_messages:]


def _format_passage_label(passage: RetrievedPassage) -> str:
    if passage.chapter_title:
        return f"Chapter: {passage.chapter_title}"
    return f"Source section ({passage.chapter_href})"


def _get_or_create_conversation(
    db: Session,
    book_id: UUID,
    default_language: str | None = None,
) -> ChatConversation:
    conversation = db.scalar(
        select(ChatConversation).where(ChatConversation.book_id == book_id)
    )
    if conversation is None:
        conversation = ChatConversation(
            book_id=book_id,
            response_language=default_language,
        )
        db.add(conversation)
        db.flush()
    return conversation


@router.post("/{book_id}/index", response_model=BookIndexResponse)
def index_book_content(
    book_id: UUID,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
) -> BookIndexResponse:
    """Build or retry the persistent retrieval index for a book owned by the current user."""
    book = _get_book_or_404(db, book_id, current_user)
    if book.extraction_status == "no_text":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=book.extraction_error or NO_TEXT_PDF_MESSAGE,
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
        index_status = ensure_book_indexed(db, book, epub_bytes, settings, force=False)
    except CfiResolutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Could not index book content: {exc.message}",
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save book search index.",
        ) from exc

    return BookIndexResponse(
        book_id=index_status.book_id,
        status=index_status.status,
        retrieval_mode=index_status.retrieval_mode,
        embedding_model=index_status.embedding_model,
        chunk_count=index_status.chunk_count,
        error_message=index_status.error_message,
        indexed_at=index_status.indexed_at,
    )


@router.get("/{book_id}/chat/history", response_model=ChatHistoryResponse)
def get_chat_history(
    book_id: UUID,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ChatHistoryResponse:
    """Return persisted conversation history and chat status for a book owned by the current user."""
    book = _get_book_or_404(db, book_id, current_user)

    progress = db.scalar(
        select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    )
    has_progress = progress is not None and bool(progress.cfi.strip())
    is_completed = (
        has_progress
        and progress is not None
        and progress.progress_percent >= settings.book_completion_threshold_percent
    )

    index_row = db.get(BookIndexStatus, book_id)
    conversation = db.scalar(
        select(ChatConversation).where(ChatConversation.book_id == book_id)
    )
    messages: list[ChatMessageResponse] = []
    if conversation is not None:
        rows = db.scalars(
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conversation.id,
                ChatMessage.book_id == book_id,
            )
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        ).all()
        messages = [_to_message_response(row) for row in rows]

    book_language = _effective_book_language(book)
    response_language = _resolve_response_language(db, book, None)

    return ChatHistoryResponse(
        book_id=book_id,
        conversation_id=conversation.id if conversation is not None else None,
        messages=messages,
        is_completed=is_completed,
        has_progress=has_progress,
        book_language=book_language,
        response_language=response_language,
        retrieval_mode=(
            index_row.retrieval_mode if index_row is not None else RETRIEVAL_MODE_LEXICAL
        ),
        index_status=index_row.status if index_row is not None else "pending",
        chunk_count=index_row.chunk_count if index_row is not None else 0,
    )


@router.patch("/{book_id}/chat/preferences", response_model=ChatPreferencesResponse)
def update_chat_preferences(
    book_id: UUID,
    payload: ChatPreferencesUpdate,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
) -> ChatPreferencesResponse:
    """Persist the preferred response language for a book's companion conversation."""
    book = _get_book_or_404(db, book_id, current_user)
    book_language = _effective_book_language(book)

    try:
        conversation = _get_or_create_conversation(
            db,
            book_id,
            default_language=payload.response_language,
        )
        conversation.response_language = payload.response_language
        conversation.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(conversation)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Failed to update chat preferences")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save language preference.",
        ) from exc

    return ChatPreferencesResponse(
        book_id=book_id,
        conversation_id=conversation.id,
        book_language=book_language,
        response_language=payload.response_language,
    )


@router.delete("/{book_id}/chat/history", response_model=ChatClearResponse)
def clear_chat_history(
    book_id: UUID,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
) -> ChatClearResponse:
    """Clear persisted conversation history for a book owned by the current user."""
    book = _get_book_or_404(db, book_id, current_user)

    conversation = db.scalar(
        select(ChatConversation).where(ChatConversation.book_id == book_id)
    )
    if conversation is None:
        return ChatClearResponse(book_id=book_id, deleted_messages=0)

    try:
        result = db.execute(
            delete(ChatMessage).where(
                ChatMessage.conversation_id == conversation.id,
                ChatMessage.book_id == book_id,
            )
        )
        deleted_count = int(result.rowcount or 0)
        conversation.updated_at = datetime.now(timezone.utc)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Failed to clear chat history")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to clear chat history.",
        ) from exc

    return ChatClearResponse(book_id=book_id, deleted_messages=deleted_count)


def _find_duplicate_voice_turn(
    db: Session,
    *,
    book_id: UUID,
    voice_session_id: str,
    turn_id: str,
) -> tuple[ChatConversation, ChatMessage, ChatMessage] | None:
    """Look up an already-persisted `(voice_session_id, turn_id)` pair for idempotent retries."""
    conversation = db.scalar(
        select(ChatConversation).where(ChatConversation.book_id == book_id)
    )
    if conversation is None:
        return None
    recent = list(
        db.scalars(
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conversation.id,
                ChatMessage.book_id == book_id,
            )
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(80)
        ).all()
    )
    matched_user: ChatMessage | None = None
    matched_assistant: ChatMessage | None = None
    for msg in recent:
        meta = _deserialize_metadata(msg.metadata_json)
        if not meta:
            continue
        if meta.get("voice_session_id") != voice_session_id or meta.get("turn_id") != turn_id:
            continue
        if msg.role == "user" and matched_user is None:
            matched_user = msg
        elif msg.role == "assistant" and matched_assistant is None:
            matched_assistant = msg
        if matched_user is not None and matched_assistant is not None:
            return conversation, matched_user, matched_assistant
    return None


def execute_book_chat_turn(
    *,
    db: Session,
    book: Book,
    question: str,
    settings: Settings,
    storage: StorageBackend,
    sarvam_client: SarvamClient,
    requested_language: str | None = None,
    passage: object | None = None,
    mode: str = "text",
    voice_session_id: str | None = None,
    turn_id: str | None = None,
) -> tuple[ChatResponse, bool]:
    """Execute one authoritative, spoiler-safe Book Companion turn.

    Shared by both text chat (`POST /books/{id}/chat`) and Live Voice Mode
    (`POST /books/{id}/voice/turn`) so ownership, reading-boundary resolution,
    retrieval, safe history filtering, prompts, and persistence live in one place.

    Returns `(ChatResponse, is_duplicate)`.
    """
    started_at = time.perf_counter()
    book_id = book.id

    max_q = settings.voice_turn_max_chars if mode == "voice" else settings.chat_max_question_chars
    if len(question) > max_q:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Question must be {max_q} characters or fewer.",
        )

    if book.extraction_status == "no_text":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=book.extraction_error or NO_TEXT_PDF_MESSAGE,
        )

    # Idempotency check for voice retries: return persisted turn without double LLM calls.
    if mode == "voice" and voice_session_id and turn_id:
        existing = _find_duplicate_voice_turn(
            db,
            book_id=book_id,
            voice_session_id=voice_session_id,
            turn_id=turn_id,
        )
        if existing is not None:
            conv, u_msg, a_msg = existing
            return (
                ChatResponse(
                    book_id=book_id,
                    conversation_id=conv.id,
                    user_message=_to_message_response(u_msg),
                    assistant_message=_to_message_response(a_msg),
                    is_completed=bool(a_msg.boundary_is_completed),
                    boundary_cfi=a_msg.boundary_cfi or "",
                    boundary_chapter_href=None,
                    boundary_progress_percent=float(a_msg.boundary_progress_percent or 0.0),
                    response_language=a_msg.language_code or _effective_book_language(book),
                    retrieval_mode=RETRIEVAL_MODE_LEXICAL,
                    passages_used=len(_deserialize_sources(a_msg.sources_json)),
                    history_messages_used=0,
                ),
                True,
            )

    # 2. Retrieve persisted reading progress (never trust client completion/boundary).
    progress = db.scalar(
        select(ReadingProgress).where(ReadingProgress.book_id == book_id)
    )
    if progress is None or not progress.cfi.strip():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No saved reading progress found for this book. Open a page first.",
        )

    is_completed = (
        progress.progress_percent >= settings.book_completion_threshold_percent
    )

    # 3. Check whether we need book bytes (always for unfinished boundary resolution,
    #    or when the book index isn't ready yet).
    index_row = db.get(BookIndexStatus, book_id)
    needs_indexing = (
        index_row is None
        or index_row.status != "ready"
        or index_row.chunk_count <= 0
    )
    epub_bytes: bytes | None = None
    if needs_indexing or not is_completed:
        try:
            epub_bytes = storage.read_object(book.stored_file_path)
        except StorageNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Book file not found.",
            ) from exc
        except StorageError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    # 4. Ensure book chunks are indexed (handles pre-Milestone-8 books & retries failures).
    if needs_indexing:
        assert epub_bytes is not None
        try:
            index_row = ensure_book_indexed(db, book, epub_bytes, settings)
        except CfiResolutionError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Could not index book content: {exc.message}",
            ) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to prepare book search index.",
            ) from exc

    # 5. Determine exact spoiler boundary for unfinished books.
    boundary: ReadingBoundary | None = None
    if not is_completed:
        assert epub_bytes is not None
        try:
            boundary = resolve_document_reading_boundary(book, epub_bytes, progress.cfi)
        except CfiResolutionError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Could not resolve saved reading location: {exc.message}",
            ) from exc

    # 6. Retrieve strictly bounded passages (boundary applied BEFORE ranking).
    retrieval_query = question
    if passage is not None:
        retrieval_query = f"{question} {passage.text[:500]}"  # type: ignore[attr-defined]

    passages = retrieve_spoiler_safe_passages(
        db,
        book_id=book_id,
        question=retrieval_query,
        boundary=boundary,
        is_completed=is_completed,
        max_passages=settings.chat_max_passages,
        max_context_chars=settings.chat_max_context_chars,
    )

    # 7. Load safe recent conversation context (filtering out later-position messages).
    book_language = _effective_book_language(book)
    response_language = _resolve_response_language(db, book, requested_language)

    conversation = db.scalar(
        select(ChatConversation).where(ChatConversation.book_id == book_id)
    )
    prior_messages: list[ChatMessage] = []
    if conversation is not None:
        prior_messages = list(
            db.scalars(
                select(ChatMessage)
                .where(
                    ChatMessage.conversation_id == conversation.id,
                    ChatMessage.book_id == book_id,
                )
                .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
            ).all()
        )

    safe_history = _load_safe_history_for_context(
        prior_messages,
        boundary=boundary,
        is_completed=is_completed,
        max_messages=settings.chat_max_history_messages,
    )

    # 8. Generate grounded answer using existing Sarvam service.
    llm_started_at = time.perf_counter()
    try:
        answer = sarvam_client.generate_chat_answer(
            question=question,
            title=book.title,
            author=book.author,
            passages=[
                (_format_passage_label(p), p.content) for p in passages
            ],
            history=safe_history,
            is_completed=is_completed,
            response_language=response_language,
            book_language=book_language,
            selected_passage=passage.text if passage else None,  # type: ignore[attr-defined]
            passage_action=passage.action if passage else None,  # type: ignore[attr-defined]
            mode=mode,
            max_tokens_override=settings.voice_chat_max_tokens if mode == "voice" else None,
        )
    except SarvamServiceError as exc:
        logger.warning(
            "Book chat LLM failed (book_id=%s, mode=%s, status=%d, llm_ms=%d, total_ms=%d)",
            book_id,
            mode,
            exc.status_code,
            int(round((time.perf_counter() - llm_started_at) * 1000)),
            int(round((time.perf_counter() - started_at) * 1000)),
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    llm_ms = int(round((time.perf_counter() - llm_started_at) * 1000))

    sources = [
        ChatSourceReference(
            chapter_title=p.chapter_title,
            chapter_href=p.chapter_href,
            excerpt=p.excerpt,
            spine_index=p.spine_index,
            chunk_index=p.chunk_index,
        )
        for p in passages
    ]
    sources_json = json.dumps([s.model_dump() for s in sources], ensure_ascii=False)

    # 9. Persist both messages atomically with exact boundary metadata.
    boundary_spine = boundary.spine_index if boundary is not None else None
    boundary_char = boundary.char_offset if boundary is not None else None
    boundary_chapter = (
        boundary.chapter_href if boundary is not None else progress.chapter_href
    )

    message_type = "passage_question" if passage is not None else "chat"
    user_meta: dict[str, object] = {}
    assistant_meta: dict[str, object] = {}
    if passage is not None:
        user_meta["passage"] = {
            "text": passage.text,  # type: ignore[attr-defined]
            "action": passage.action,  # type: ignore[attr-defined]
            "chapter_href": passage.chapter_href or boundary_chapter,  # type: ignore[attr-defined]
            "cfi": passage.cfi or progress.cfi,  # type: ignore[attr-defined]
        }
    if mode == "voice":
        user_meta["input_mode"] = "voice"
        assistant_meta["input_mode"] = "voice"
        if voice_session_id and turn_id:
            user_meta["voice_session_id"] = voice_session_id
            user_meta["turn_id"] = turn_id
            assistant_meta["voice_session_id"] = voice_session_id
            assistant_meta["turn_id"] = turn_id

    user_metadata_json = json.dumps(user_meta, ensure_ascii=False) if user_meta else None
    assistant_metadata_json = (
        json.dumps(assistant_meta, ensure_ascii=False) if assistant_meta else None
    )

    try:
        if conversation is None:
            conversation = _get_or_create_conversation(
                db,
                book_id,
                default_language=response_language,
            )
        elif not conversation.response_language:
            conversation.response_language = response_language
        now = datetime.now(timezone.utc)
        user_msg = ChatMessage(
            conversation_id=conversation.id,
            book_id=book_id,
            role="user",
            message_type=message_type,
            language_code=response_language,
            content=question,
            metadata_json=user_metadata_json,
            sources_json=None,
            boundary_cfi=progress.cfi,
            boundary_spine_index=boundary_spine,
            boundary_char_offset=boundary_char,
            boundary_progress_percent=progress.progress_percent,
            boundary_is_completed=is_completed,
            created_at=now,
        )
        assistant_msg = ChatMessage(
            conversation_id=conversation.id,
            book_id=book_id,
            role="assistant",
            message_type=message_type,
            language_code=response_language,
            content=answer,
            metadata_json=assistant_metadata_json,
            sources_json=sources_json,
            boundary_cfi=progress.cfi,
            boundary_spine_index=boundary_spine,
            boundary_char_offset=boundary_char,
            boundary_progress_percent=progress.progress_percent,
            boundary_is_completed=is_completed,
            created_at=now + timedelta(microseconds=1),
        )
        db.add(user_msg)
        db.add(assistant_msg)
        conversation.updated_at = now
        db.commit()
        db.refresh(user_msg)
        db.refresh(assistant_msg)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Failed to persist chat messages")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save chat conversation.",
        ) from exc

    retrieval_mode = (
        index_row.retrieval_mode if index_row is not None else RETRIEVAL_MODE_LEXICAL
    )
    logger.info(
        "Book chat complete (book_id=%s, mode=%s, completed=%s, type=%s, lang=%s, "
        "retrieval_mode=%s, passages_used=%d, history_used=%d, llm_ms=%d, total_ms=%d)",
        book_id,
        mode,
        is_completed,
        message_type,
        response_language,
        retrieval_mode,
        len(passages),
        len(safe_history),
        llm_ms,
        int(round((time.perf_counter() - started_at) * 1000)),
    )

    user_resp = _to_message_response(user_msg).model_copy(
        update={"boundary_chapter_href": boundary_chapter}
    )
    assistant_resp = _to_message_response(assistant_msg).model_copy(
        update={"boundary_chapter_href": boundary_chapter}
    )

    return (
        ChatResponse(
            book_id=book_id,
            conversation_id=conversation.id,
            user_message=user_resp,
            assistant_message=assistant_resp,
            is_completed=is_completed,
            boundary_cfi=progress.cfi,
            boundary_chapter_href=boundary_chapter,
            boundary_progress_percent=progress.progress_percent,
            response_language=response_language,
            retrieval_mode=retrieval_mode,
            passages_used=len(passages),
            history_messages_used=len(safe_history),
        ),
        False,
    )


@router.post("/{book_id}/chat", response_model=ChatResponse)
def chat_with_book(
    book_id: UUID,
    payload: ChatRequest,
    current_user: AuthenticatedUser | None = Depends(require_auth_when_enabled),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: StorageBackend = Depends(get_storage_backend),
    sarvam_client: SarvamClient = Depends(get_sarvam_client),
) -> ChatResponse:
    """Answer a reader's question strictly within their persisted reading position."""
    book = _get_book_or_404(db, book_id, current_user)
    response, _ = execute_book_chat_turn(
        db=db,
        book=book,
        question=payload.question,
        settings=settings,
        storage=storage,
        sarvam_client=sarvam_client,
        requested_language=payload.language_code,
        passage=payload.passage,
        mode="text",
    )
    return response
