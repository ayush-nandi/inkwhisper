import hashlib
import logging
import math
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.book import Book
from app.models.chat import BookChunk, BookIndexStatus
from app.services.document_text import extract_document_indexed_chapters
from app.services.epub_text import (
    CfiResolutionError,
    IndexedChapter,
    ReadingBoundary,
)

logger = logging.getLogger(__name__)

RETRIEVAL_MODE_LEXICAL = "lexical"

# Match Latin/numeric words plus full Indic Unicode blocks (including combining vowel signs/matras).
_WORD_RE = re.compile(r"[a-z0-9'\u0900-\u0d7f]+")
_SENTENCE_BREAK_RE = re.compile(r"(?<=[.!?।॥])\s+")

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "explain",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "her",
        "here",
        "hers",
        "him",
        "his",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "me",
        "might",
        "more",
        "my",
        "of",
        "on",
        "or",
        "our",
        "out",
        "she",
        "should",
        "so",
        "some",
        "summarize",
        "tell",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "up",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)

_OVERVIEW_HINTS = (
    "summarize",
    "summary",
    "so far",
    "recap",
    "overview",
    "main characters",
    "recent events",
    "what happened",
    "what is happening",
    "current chapter",
    "this chapter",
    "whole book",
    "entire book",
)

_index_locks_guard = Lock()
_index_locks: OrderedDict[str, Lock] = OrderedDict()


def _get_book_index_lock(book_id: UUID) -> Lock:
    key = str(book_id)
    with _index_locks_guard:
        lock = _index_locks.get(key)
        if lock is None:
            lock = Lock()
            _index_locks[key] = lock
            while len(_index_locks) > 128:
                _index_locks.popitem(last=False)
        else:
            _index_locks.move_to_end(key)
        return lock


@dataclass(frozen=True)
class ChunkDraft:
    chunk_index: int
    spine_index: int
    chapter_href: str
    chapter_title: str | None
    char_start: int
    char_end: int
    content: str


@dataclass(frozen=True)
class RetrievedPassage:
    chunk_index: int
    spine_index: int
    chapter_href: str
    chapter_title: str | None
    content: str
    excerpt: str
    score: float
    truncated: bool = False


def _find_span_in_chapter(
    chapter_text: str,
    start_hint: int,
    target_chars: int,
    max_chars: int,
) -> tuple[int, int]:
    """Choose a clean end offset inside `chapter_text` preferring paragraph/sentence breaks."""
    total_len = len(chapter_text)
    if start_hint + max_chars >= total_len:
        return start_hint, total_len

    window_end = min(total_len, start_hint + max_chars)
    search_start = min(window_end, start_hint + max(1, target_chars // 2))
    window = chapter_text[search_start:window_end]

    # Prefer paragraph break closest to target_chars.
    target_pos = start_hint + target_chars
    para_break = chapter_text.rfind("\n\n", search_start, min(window_end, target_pos + 250))
    if para_break > start_hint:
        return start_hint, para_break

    # Next prefer sentence break.
    best_sent = -1
    for match in _SENTENCE_BREAK_RE.finditer(window):
        candidate = search_start + match.start()
        if candidate > start_hint:
            best_sent = candidate
            if candidate >= target_pos:
                break
    if best_sent > start_hint:
        return start_hint, best_sent

    # Finally prefer whitespace break.
    space_break = chapter_text.rfind(" ", search_start, window_end)
    if space_break > start_hint:
        return start_hint, space_break

    return start_hint, window_end


def build_chapter_chunks(
    chapters: list[IndexedChapter],
    *,
    target_chars: int = 1000,
    max_chars: int = 1400,
) -> list[ChunkDraft]:
    """Split ordered chapters into chunks with exact char_start/char_end offsets."""
    drafts: list[ChunkDraft] = []
    global_idx = 0

    for chapter in chapters:
        text = chapter.text
        length = len(text)
        cursor = 0

        while cursor < length:
            # Advance past leading whitespace so char_start aligns with actual chunk text.
            while cursor < length and text[cursor].isspace():
                cursor += 1
            if cursor >= length:
                break

            start, end = _find_span_in_chapter(
                text,
                cursor,
                target_chars=target_chars,
                max_chars=max_chars,
            )
            # Trim trailing whitespace without drifting start/end offsets.
            while end > start and text[end - 1].isspace():
                end -= 1

            content = text[start:end]
            if content:
                drafts.append(
                    ChunkDraft(
                        chunk_index=global_idx,
                        spine_index=chapter.spine_index,
                        chapter_href=chapter.chapter_href,
                        chapter_title=chapter.chapter_title,
                        char_start=start,
                        char_end=end,
                        content=content,
                    )
                )
                global_idx += 1

            cursor = end

    return drafts


def _compute_chapters_hash(chapters: list[IndexedChapter]) -> str:
    hasher = hashlib.sha256()
    for chapter in chapters:
        hasher.update(str(chapter.spine_index).encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(chapter.chapter_href.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(chapter.text.encode("utf-8"))
        hasher.update(b"\n")
    return hasher.hexdigest()


def ensure_book_indexed(
    db: Session,
    book: Book,
    epub_bytes: bytes,
    settings: Settings,
    *,
    force: bool = False,
) -> BookIndexStatus:
    """Ensure ordered, boundary-aware chunks exist in PostgreSQL for `book`.

    Safe to call repeatedly: prevents duplicate chunks, skips already-ready
    indexes with matching content hashes, and cleanly retries after failures.
    """
    lock = _get_book_index_lock(book.id)
    with lock:
        existing_status = db.get(BookIndexStatus, book.id)
        if (
            not force
            and existing_status is not None
            and existing_status.status == "ready"
            and existing_status.chunk_count > 0
            and existing_status.retrieval_mode == RETRIEVAL_MODE_LEXICAL
        ):
            # Confirm chunk rows actually exist before trusting the ready flag.
            has_chunk = db.scalar(
                select(BookChunk.id).where(BookChunk.book_id == book.id).limit(1)
            )
            if has_chunk is not None:
                return existing_status

        if existing_status is None:
            status_row = BookIndexStatus(
                book_id=book.id,
                status="pending",
                retrieval_mode=RETRIEVAL_MODE_LEXICAL,
                embedding_model=None,
                chunk_count=0,
            )
            db.add(status_row)
            db.flush()
        else:
            status_row = existing_status
            status_row.status = "pending"
            status_row.error_message = None

        try:
            chapters = extract_document_indexed_chapters(book, epub_bytes)
            if not chapters:
                raise CfiResolutionError("No readable story chapters found in book.")
            content_hash = _compute_chapters_hash(chapters)
            drafts = build_chapter_chunks(
                chapters,
                target_chars=settings.chat_chunk_target_chars,
                max_chars=settings.chat_chunk_max_chars,
            )
            if not drafts:
                raise CfiResolutionError("EPUB produced no indexable text chunks.")

            # Replace atomically inside the transaction to prevent duplicates and stale rows.
            db.execute(delete(BookChunk).where(BookChunk.book_id == book.id))
            db.flush()
            db.add_all(
                [
                    BookChunk(
                        book_id=book.id,
                        chunk_index=draft.chunk_index,
                        spine_index=draft.spine_index,
                        chapter_href=draft.chapter_href,
                        chapter_title=draft.chapter_title,
                        char_start=draft.char_start,
                        char_end=draft.char_end,
                        content=draft.content,
                    )
                    for draft in drafts
                ]
            )
            status_row.status = "ready"
            status_row.content_hash = content_hash
            status_row.retrieval_mode = RETRIEVAL_MODE_LEXICAL
            status_row.embedding_model = None
            status_row.chunk_count = len(drafts)
            status_row.error_message = None
            status_row.indexed_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(status_row)
            logger.info(
                "Book indexed successfully (book_id=%s, chapters=%d, chunks=%d, mode=%s)",
                book.id,
                len(chapters),
                len(drafts),
                RETRIEVAL_MODE_LEXICAL,
            )
            return status_row
        except Exception as exc:
            db.rollback()
            error_summary = (
                exc.message if isinstance(exc, CfiResolutionError) else type(exc).__name__
            )[:480]
            logger.warning(
                "Book indexing failed (book_id=%s, error=%s)",
                book.id,
                error_summary,
            )
            failed_row = db.get(BookIndexStatus, book.id)
            if failed_row is None:
                failed_row = BookIndexStatus(
                    book_id=book.id,
                    status="failed",
                    retrieval_mode=RETRIEVAL_MODE_LEXICAL,
                    embedding_model=None,
                    chunk_count=0,
                    error_message=error_summary,
                )
                db.add(failed_row)
            else:
                failed_row.status = "failed"
                failed_row.error_message = error_summary
            db.commit()
            db.refresh(failed_row)
            raise


def _tokenize(text: str) -> list[str]:
    return [
        tok
        for tok in _WORD_RE.findall(text.lower())
        if len(tok) >= 2 and tok not in _STOPWORDS
    ]


def _make_excerpt(content: str, query_tokens: list[str], max_len: int = 220) -> str:
    cleaned = " ".join(content.split())
    if len(cleaned) <= max_len:
        return cleaned
    lower = cleaned.lower()
    for token in query_tokens:
        pos = lower.find(token)
        if pos != -1:
            start = max(0, pos - 60)
            end = min(len(cleaned), start + max_len)
            excerpt = cleaned[start:end].strip()
            if start > 0:
                excerpt = f"…{excerpt}"
            if end < len(cleaned):
                excerpt = f"{excerpt}…"
            return excerpt
    return f"{cleaned[:max_len].rstrip()}…"


def _is_overview_question(question: str) -> bool:
    lowered = question.lower()
    return any(hint in lowered for hint in _OVERVIEW_HINTS)


def _filter_eligible_chunks(
    chunks: list[BookChunk],
    *,
    boundary: ReadingBoundary | None,
    is_completed: bool,
) -> list[tuple[BookChunk, str, bool]]:
    """Apply hard pre-ranking spoiler boundary to indexed chunks.

    Returns (chunk, safe_content, was_truncated) tuples. Unread chunks and unread
    tails of partially read chunks are completely excluded before any scoring.
    """
    if is_completed:
        return [(chunk, chunk.content, False) for chunk in chunks if chunk.content.strip()]

    if boundary is None:
        return []

    eligible: list[tuple[BookChunk, str, bool]] = []
    prefix_text = boundary.prefix_text
    prefix_len = len(prefix_text)

    for chunk in chunks:
        if chunk.spine_index > boundary.spine_index:
            # Future chapter: strictly excluded.
            continue

        if chunk.spine_index < boundary.spine_index:
            # Earlier completed chapter: fully eligible.
            if chunk.content.strip():
                eligible.append((chunk, chunk.content, False))
            continue

        # Same chapter as current reading boundary.
        if chunk.char_start >= prefix_len:
            # Chunk starts at or after the unread boundary: strictly excluded.
            continue

        if chunk.char_end <= prefix_len:
            # Entire chunk fits strictly before the boundary.
            if chunk.content.strip():
                eligible.append((chunk, chunk.content, False))
            continue

        # Partially read chunk: slice strictly from verified `prefix_text`
        # so zero unread characters can ever leak into retrieval or prompts.
        safe_slice = prefix_text[chunk.char_start : min(chunk.char_end, prefix_len)].strip()
        if safe_slice:
            eligible.append((chunk, safe_slice, True))

    return eligible


def retrieve_spoiler_safe_passages(
    db: Session,
    *,
    book_id: UUID,
    question: str,
    boundary: ReadingBoundary | None,
    is_completed: bool,
    max_passages: int = 6,
    max_context_chars: int = 14000,
) -> list[RetrievedPassage]:
    """Retrieve relevant passages strictly within the reader's permitted boundary."""
    statement = (
        select(BookChunk)
        .where(BookChunk.book_id == book_id)
        .order_by(BookChunk.chunk_index.asc())
    )
    if not is_completed and boundary is not None:
        statement = statement.where(BookChunk.spine_index <= boundary.spine_index)

    db_chunks = list(db.scalars(statement).all())
    eligible = _filter_eligible_chunks(
        db_chunks,
        boundary=boundary,
        is_completed=is_completed,
    )
    if not eligible:
        return []

    query_tokens = _tokenize(question)
    unique_query_tokens = list(dict.fromkeys(query_tokens))
    query_bigrams = {
        f"{query_tokens[i]} {query_tokens[i + 1]}"
        for i in range(len(query_tokens) - 1)
    }

    doc_tokens_list = [_tokenize(content) for _, content, _ in eligible]
    doc_count = len(eligible)
    avg_doc_len = sum(len(t) for t in doc_tokens_list) / max(1, doc_count)

    # Document frequency for BM25-style IDF weighting.
    df: Counter[str] = Counter()
    for tokens in doc_tokens_list:
        for tok in set(tokens):
            df[tok] += 1

    k1 = 1.5
    b = 0.75
    scored: list[tuple[float, int, BookChunk, str, bool]] = []

    for idx, ((chunk, safe_content, truncated), doc_tokens) in enumerate(
        zip(eligible, doc_tokens_list, strict=True)
    ):
        tf = Counter(doc_tokens)
        doc_len = len(doc_tokens)
        score = 0.0
        for tok in unique_query_tokens:
            freq = tf.get(tok, 0)
            if freq == 0:
                continue
            idf = math.log(1.0 + (doc_count - df[tok] + 0.5) / (df[tok] + 0.5))
            denom = freq + k1 * (1.0 - b + b * (doc_len / max(1.0, avg_doc_len)))
            score += idf * ((freq * (k1 + 1.0)) / max(1e-9, denom))

        lowered_content = safe_content.lower()
        for bigram in query_bigrams:
            if bigram in lowered_content:
                score += 1.5

        # Slight boost for chapter title matches (without violating boundary).
        if chunk.chapter_title:
            title_lower = chunk.chapter_title.lower()
            for tok in unique_query_tokens:
                if tok in title_lower:
                    score += 0.6

        # Mild recency boost for "current chapter" / "recent events" questions.
        if _is_overview_question(question) and doc_count > 1:
            lowered_q = question.lower()
            if "current chapter" in lowered_q or "recent" in lowered_q:
                score += 0.75 * (idx / (doc_count - 1))

        scored.append((score, idx, chunk, safe_content, truncated))

    has_lexical_hits = any(item[0] > 0 for item in scored)
    if _is_overview_question(question) or not has_lexical_hits:
        # Select evenly spread + most recent eligible chunks so broad questions stay grounded.
        chosen_indices: list[int] = []
        if doc_count <= max_passages:
            chosen_indices = list(range(doc_count))
        else:
            # Always include the latest 2 eligible chunks (current position) + evenly spaced earlier ones.
            recent_count = min(2, max_passages)
            earlier_slots = max_passages - recent_count
            earlier_pool = doc_count - recent_count
            if earlier_slots > 0 and earlier_pool > 0:
                for slot in range(earlier_slots):
                    pos = round(slot * max(0, earlier_pool - 1) / max(1, earlier_slots - 1))
                    if pos not in chosen_indices:
                        chosen_indices.append(pos)
            for tail in range(doc_count - recent_count, doc_count):
                if tail not in chosen_indices:
                    chosen_indices.append(tail)
        # Blend any top lexical hits first if present.
        if has_lexical_hits:
            for _, idx, _, _, _ in sorted(scored, key=lambda x: (-x[0], -x[1])):
                if idx not in chosen_indices:
                    chosen_indices.append(idx)
                if len(chosen_indices) >= max_passages:
                    break
        selected = [
            scored[idx] for idx in sorted(chosen_indices[:max_passages])
        ]
    else:
        top = sorted(
            [item for item in scored if item[0] > 0],
            key=lambda x: (-x[0], -x[1]),
        )[:max_passages]
        # Return selected passages in narrative reading order for clearer reasoning.
        selected = sorted(top, key=lambda x: x[1])

    passages: list[RetrievedPassage] = []
    total_chars = 0
    for score, _, chunk, safe_content, truncated in selected:
        remaining = max_context_chars - total_chars
        if remaining <= 0:
            break
        final_content = safe_content
        was_truncated = truncated
        if len(final_content) > remaining:
            final_content = final_content[:remaining].rstrip()
            was_truncated = True
        if not final_content:
            continue
        passages.append(
            RetrievedPassage(
                chunk_index=chunk.chunk_index,
                spine_index=chunk.spine_index,
                chapter_href=chunk.chapter_href,
                chapter_title=chunk.chapter_title,
                content=final_content,
                excerpt=_make_excerpt(final_content, unique_query_tokens),
                score=round(score, 4),
                truncated=was_truncated,
            )
        )
        total_chars += len(final_content)

    return passages
