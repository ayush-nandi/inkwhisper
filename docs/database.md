# InkWhisper Database Schema & Setup

InkWhisper uses **PostgreSQL** with synchronous **SQLAlchemy 2.1**, **Psycopg 3**, and **Alembic** migrations.

## Schema Overview

```mermaid
erDiagram
    books ||--o| reading_progress : "tracks"
    books ||--o| book_index_status : "indexes"
    books ||--o{ book_chunks : "splits into"
    books ||--o| chat_conversations : "has"
    chat_conversations ||--o{ chat_messages : "contains"
    books ||--o{ podcast_episodes : "generates"
    podcast_episodes ||--o{ podcast_segments : "contains"

    books {
        uuid id PK
        uuid owner_id "Supabase auth user ID"
        varchar title
        varchar author
        varchar format "epub | pdf"
        int page_count "nullable, > 0"
        varchar content_hash "nullable SHA-256"
        varchar extraction_status "ready | no_text | failed"
        varchar extraction_error
        varchar detected_language
        varchar language
        varchar language_detection_source
        varchar stored_file_path
        varchar cover_path
    }
    reading_progress {
        uuid id PK
        uuid book_id FK "unique"
        varchar cfi "EPUB CFI or pdf:page:N"
        varchar chapter_href
        float progress_percent "0..100"
    }
    book_index_status {
        uuid book_id PK,FK
        varchar status "pending | ready | failed"
        varchar retrieval_mode "lexical"
        varchar content_hash
        int chunk_count
    }
    book_chunks {
        uuid id PK
        uuid book_id FK
        int chunk_index
        int spine_index
        varchar chapter_href
        int char_start
        int char_end
        text content
    }
    chat_conversations {
        uuid id PK
        uuid book_id FK "unique"
        varchar response_language
    }
    chat_messages {
        uuid id PK
        uuid conversation_id FK
        uuid book_id FK
        varchar role "user | assistant"
        varchar message_type "chat | recap_partial | recap_full | passage_question"
        varchar language_code
        text content
        text metadata_json "passage, audio, or voice turn_id"
        text sources_json
        varchar boundary_cfi
        int boundary_spine_index
        int boundary_char_offset
        float boundary_progress_percent
        bool boundary_is_completed
    }
    podcast_episodes {
        uuid id PK
        uuid book_id FK
        uuid owner_id
        varchar duration_preset "short | medium | long"
        varchar language_code
        varchar host_pair_key
        varchar status "queued | summarizing | scripting | synthesizing | finalizing | ready | failed"
        varchar failed_stage
        text script_json
        text draft_generation_json
        varchar notes_cache_key
        int progress_current
        int progress_total
        varchar audio_storage_key
        varchar audio_format "mp3 | wav"
        float duration_seconds
        bigint size_bytes
        timestamptz locked_until
    }
    podcast_segments {
        uuid id PK
        uuid episode_id FK
        int segment_index
        int act_index
        varchar section_title
        varchar host_role "host_a | host_b"
        varchar host_name
        varchar speaker_id
        text text
        varchar audio_storage_key
        float duration_seconds
        varchar status "pending | ready | failed"
    }
```

### Key Constraints & Ownership Design
- **`books.owner_id`** (non-nullable UUID, indexed): Links every book to its Supabase Auth user (`sub` claim). All downstream tables cascade-delete on `books.id` (`ON DELETE CASCADE`).
- **Format & PDF safety** (`0009_pdf_support`): `ck_books_format_valid` (`epub` | `pdf`), `ck_books_page_count_positive`, `ck_books_extraction_status_valid` (`ready` | `no_text` | `failed`), plus indexed `content_hash`.
- **Reading progress**: Unique per book (`reading_progress.book_id`), constrained to `[0, 100]`. Stores EPUB CFIs for EPUBs and `pdf:page:<n>` references for PDFs.
- **Spoiler-safe message history**: Every `chat_messages` row records the exact reading boundary (`boundary_spine_index`, `boundary_char_offset`, `boundary_progress_percent`, `boundary_is_completed`). Moving backward filters out later-position messages before building LLM context.
- **Voice turn idempotency**: Live Voice turns persist `{"input_mode": "voice", "voice_session_id": "...", "turn_id": "..."}` inside `chat_messages.metadata_json` so retried utterances never double-call Sarvam or insert duplicate rows (no extra table or migration required).
- **Podcast uniqueness & leases**:
  - `uq_podcast_episodes_identity` enforces at most one episode per `(book_id, duration_preset, language_code, host_pair_key)`.
  - `uq_podcast_segments_episode_idx` prevents duplicate segments per `(episode_id, segment_index)`.
  - `podcast_episodes.locked_until` provides atomic database-level concurrency leases suitable for serverless deployments.
  - `podcast_episodes.draft_generation_json` and `notes_cache_key` persist resumable scripting drafts and brief cache keys across retries.

### Status of `pgvector`
Migration `0001_enable_pgvector` conditionally runs `CREATE EXTENSION IF NOT EXISTS vector;` if `vector` is installed on the PostgreSQL server (emitting a `NOTICE` and continuing cleanly otherwise). **Current retrieval uses BM25-style lexical IDF ranking over `book_chunks` (`retrieval_mode="lexical"`)** — vector embedding columns are not yet used in production queries.

---

## Local PostgreSQL Setup

### Prerequisites
- Python virtual environment in `backend/.venv` with `backend/requirements.txt` installed.
- PostgreSQL server (local Postgres or Supabase Postgres).
- Optional: `pgvector` extension (not required for current lexical retrieval).

#### Installing `pgvector` (Optional)
- **Ubuntu / Debian (PostgreSQL 18 via PGDG)**:
  ```bash
  sudo apt update
  sudo apt install postgresql-18-pgvector
  ```
- **macOS (Homebrew)**:
  ```bash
  brew install pgvector
  ```
- **Docker**: Use `pgvector/pgvector:pg18`.

### 1. Create the Local Database

```bash
sudo -u postgres psql
```

```sql
CREATE USER inkwhisper_user WITH PASSWORD 'replace_with_a_strong_password';
CREATE DATABASE inkwhisper OWNER inkwhisper_user;
\q
```

Verify `pgvector` availability (optional):

```sql
SELECT name, default_version, installed_version
FROM pg_available_extensions
WHERE name = 'vector';
```

### 2. Configure `backend/.env`

```bash
cp backend/.env.example backend/.env
```

Set `DATABASE_URL` in `backend/.env` (git-ignored):

```env
DATABASE_URL="postgresql+psycopg://USER:PASSWORD@localhost:5432/inkwhisper"
```

### 3. Alembic Migrations

Run from `backend/`:

```bash
cd backend
.venv/bin/alembic upgrade head --sql   # Preview SQL offline
.venv/bin/alembic heads                # Confirm head: 0009_pdf_support
.venv/bin/alembic current              # Active DB revision
.venv/bin/alembic upgrade head         # Apply migrations
```

Full migration history:

| Revision | Down Revision | Summary |
| --- | --- | --- |
| `0001_enable_pgvector` | *(root)* | Conditionally enables `vector` extension if available (`downgrade` is a no-op) |
| `0002_create_books_table` | `0001_enable_pgvector` | Creates `books` table |
| `0003_create_reading_progress_table` | `0002_create_books_table` | Creates `reading_progress` table |
| `0004_create_chat_and_index_tables` | `0003_reading_progress` | Creates `book_index_status`, `book_chunks`, `chat_conversations`, `chat_messages` |
| `0005_add_books_owner_id` | `0004_chat_and_index` | Adds non-nullable indexed `books.owner_id` |
| `0006_multilingual_companion` | `0005_add_books_owner_id` | Adds book/response language columns and unified `message_type` / `metadata_json` |
| `0007_podcast_studio` | `0006_multilingual_companion` | Creates `podcast_episodes` and `podcast_segments` with constraints |
| `0008_podcast_draft_generation` | `0007_podcast_studio` | Adds `podcast_episodes.draft_generation_json` for resumable script generation |
| `0009_pdf_support` | `0008_podcast_draft_generation` | Adds `format`, `page_count`, `content_hash`, `extraction_status`, and `extraction_error` to `books` |

Creating a new migration later (after importing models in `backend/alembic/env.py`):

```bash
.venv/bin/alembic revision --autogenerate -m "describe change"
.venv/bin/alembic upgrade head
```

### 4. Verify Connectivity

Start FastAPI from `backend/`:

```bash
.venv/bin/uvicorn app.main:app --reload
```

- `GET http://127.0.0.1:8000/api/v1/health` — app liveness (no DB query)
- `GET http://127.0.0.1:8000/api/v1/health/db` — executes `SELECT 1` (`503` if DB unreachable)

### 5. Automated Tests

Backend tests use in-memory SQLite and override `get_db`, so no running PostgreSQL server is required:

```bash
backend/.venv/bin/pytest backend/tests -q
```
