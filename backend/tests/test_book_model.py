import uuid

import pytest
from sqlalchemy import Uuid, create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import Base
from app.models.book import Book
from app.models.chat import (
    BookChunk,
    BookIndexStatus,
    ChatConversation,
    ChatMessage,
)
from app.models.reading_progress import ReadingProgress


def _make_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(
        bind=engine,
        class_=Session,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    return engine, factory


def test_book_owner_id_column_matches_migration_contract() -> None:
    col = Book.__table__.c.owner_id
    assert isinstance(col.type, Uuid)
    assert col.type.as_uuid is True
    assert col.nullable is False
    assert col.index is True

    engine, _ = _make_session_factory()
    try:
        inspector = inspect(engine)
        indexes = inspector.get_indexes("books")
        owner_indexes = [idx for idx in indexes if idx["column_names"] == ["owner_id"]]
        assert len(owner_indexes) == 1
        assert owner_indexes[0]["name"] == "ix_books_owner_id"
        assert not owner_indexes[0]["unique"]
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_book_requires_owner_id_uuid() -> None:
    engine, session_factory = _make_session_factory()
    try:
        with session_factory() as db:
            db.add(
                Book(
                    title="Missing Owner",
                    author="Test Author",
                    original_filename="missing.epub",
                    stored_file_path="books/missing/book.epub",
                    cover_path=None,
                )
            )
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_shared_books_table_supports_multiple_books_per_user_and_preserves_relations() -> None:
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    book_a1_id = uuid.uuid4()
    book_a2_id = uuid.uuid4()
    book_b1_id = uuid.uuid4()

    engine, session_factory = _make_session_factory()
    try:
        with session_factory() as db:
            db.add_all(
                [
                    Book(
                        id=book_a1_id,
                        owner_id=user_a,
                        title="User A Book 1",
                        author="Author One",
                        original_filename="a1.epub",
                        stored_file_path=f"books/{book_a1_id}/book.epub",
                    ),
                    Book(
                        id=book_a2_id,
                        owner_id=user_a,
                        title="User A Book 2",
                        author="Author Two",
                        original_filename="a2.epub",
                        stored_file_path=f"books/{book_a2_id}/book.epub",
                    ),
                    Book(
                        id=book_b1_id,
                        owner_id=user_b,
                        title="User B Book 1",
                        author="Author Three",
                        original_filename="b1.epub",
                        stored_file_path=f"books/{book_b1_id}/book.epub",
                    ),
                ]
            )
            db.flush()

            # Dependent records continue linking strictly to books.id.
            db.add(
                ReadingProgress(
                    book_id=book_a1_id,
                    cfi="epubcfi(/6/4!/4/2/1:10)",
                    chapter_href="ch1.xhtml",
                    progress_percent=42.5,
                )
            )
            db.add(
                BookIndexStatus(
                    book_id=book_a1_id,
                    status="ready",
                    retrieval_mode="lexical",
                    chunk_count=1,
                )
            )
            db.add(
                BookChunk(
                    book_id=book_a1_id,
                    chunk_index=0,
                    spine_index=1,
                    chapter_href="ch1.xhtml",
                    chapter_title="Chapter 1",
                    char_start=0,
                    char_end=24,
                    content="Sample indexed sentence.",
                )
            )
            conv = ChatConversation(book_id=book_a1_id)
            db.add(conv)
            db.flush()
            db.add(
                ChatMessage(
                    conversation_id=conv.id,
                    book_id=book_a1_id,
                    role="user",
                    content="Who is the main character?",
                    boundary_cfi="epubcfi(/6/4!/4/2/1:10)",
                    boundary_spine_index=1,
                    boundary_char_offset=24,
                    boundary_progress_percent=42.5,
                    boundary_is_completed=False,
                )
            )
            db.commit()

            user_a_books = db.scalars(
                select(Book).where(Book.owner_id == user_a).order_by(Book.title)
            ).all()
            user_b_books = db.scalars(
                select(Book).where(Book.owner_id == user_b).order_by(Book.title)
            ).all()

            assert [b.id for b in user_a_books] == [book_a1_id, book_a2_id]
            assert [b.id for b in user_b_books] == [book_b1_id]
            assert all(isinstance(b.owner_id, uuid.UUID) for b in user_a_books)

            # Confirm dependent rows remain intact on book_a1_id.
            prog = db.scalar(
                select(ReadingProgress).where(ReadingProgress.book_id == book_a1_id)
            )
            assert prog is not None
            assert prog.progress_percent == 42.5
            assert db.get(BookIndexStatus, book_a1_id) is not None
            assert db.scalar(select(BookChunk).where(BookChunk.book_id == book_a1_id)) is not None
            assert db.scalar(select(ChatMessage).where(ChatMessage.book_id == book_a1_id)) is not None
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
