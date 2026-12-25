# InkWhisper

An EPUB library, web reader, and spoiler-aware recap application powered by FastAPI, React, PostgreSQL, and Sarvam AI.

InkWhisper lets you upload EPUB books, read them in the browser with persistent CFI-based reading progress, and generate concise **"Recap so far"** summaries grounded strictly in the portion of the book you have actually read.

## Features

- **EPUB Library & Upload**: Upload `.epub` files via multipart form data with validation (extension, ZIP/mimetype structure, `container.xml`, XML entity guard, path-traversal protection, and configurable size limit), local UUID-based storage, and automatic extraction of title, author(s), and cover art (EPUB 3 and EPUB 2).
- **Browser EPUB Reader (`/reader/:bookId`)**: Built with EPUB.js, featuring previous/next page and arrow-key navigation, a collapsible table of contents drawer, adjustable font size (`80%–180%`), light/dark reading themes, and percentage progress tracking.
- **Persistent CFI Reading Progress**: Saves exact EPUB Canonical Fragment Identifiers (CFIs) — rather than fragile page numbers — with debounced updates on page turns so reading position survives font-size changes, theme switches, window resizes, and reopening the book.
- **Spoiler-Aware Recaps ("Recap so far")**: Resolves the saved EPUB CFI directly against the OPF spine and XHTML DOM tree, extracts only text strictly before your reading location, and summarizes it in reading order through Sarvam AI's V2 Chat Completions API (`sarvam-105b`, with `"reasoning_effort": "none"`).
- **Bounded Chunked Summarization**: Splits long reading excerpts along paragraph boundaries into bounded chunks, summarizes each section sequentially in reading order, and synthesizes a cohesive recap without silently dropping earlier chapters.
- **Health Checks**: Separate liveness (`GET /api/v1/health`) and database connectivity (`GET /api/v1/health/db`) endpoints, plus a live connection status indicator in the library header.

> [!NOTE]
> InkWhisper is currently a single-user local development milestone. Authentication, voice/podcast features, chat, and vector-search embeddings (`pgvector`) are not implemented yet.

## Tech Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 19, TypeScript, Vite 8, React Router 7, EPUB.js |
| **Backend** | FastAPI, Python 3.12, Uvicorn, Pydantic v2, pydantic-settings, HTTPX |
| **Database** | PostgreSQL, SQLAlchemy 2.x (sync), Psycopg 3, Alembic, pgvector (migration prepared) |
| **AI** | Sarvam AI V2 Chat Completions API (`sarvam-105b`) |
| **Testing & Lint** | pytest, FastAPI TestClient, ESLint, TypeScript (`tsc -b`) |

## Architecture

```mermaid
flowchart LR
    UI["React + EPUB.js Reader\n(localhost:5173)"] -->|REST / JSON| API["FastAPI API\n(localhost:8000/api/v1)"]
    API --> DB[("PostgreSQL\nbooks & reading_progress")]
    API --> FS[("Local Storage\nbackend/storage/")]
    API -->|POST /v2/chat/completions| Sarvam["Sarvam AI\n(sarvam-105b)"]
```

### How Spoiler-Aware Recaps Work

1. Clicking **Recap so far** cancels any pending debounced save, persists the reader's current EPUB CFI via `PUT /api/v1/books/{book_id}/progress`, and waits for the save to succeed.
2. `POST /api/v1/books/{book_id}/recap` loads the saved CFI from PostgreSQL and resolves it against the stored EPUB's OPF `<package>` XML and `<spine>` reading order (never ZIP file order).
3. Non-story entries (`properties="nav"`, `linear="no"`, non-XHTML files) are skipped, and only the prefix of the current chapter strictly preceding the CFI character offset or element boundary is emitted.
4. Range CFIs use the conservative start bound (`parent + start`). Any invalid, out-of-range, or mismatched CFI fails with HTTP `422` and **never** falls back to the full chapter or book.
5. Extracted prose is placed inside `<book_excerpt>` tags in the user message, separated from system instructions that forbid outside knowledge and prompt-injection execution.

## Project Structure

```text
InkWhisper/
├── backend/
│   ├── alembic/                  # Alembic config & migrations (0001 pgvector, 0002 books, 0003 reading_progress)
│   ├── app/
│   │   ├── api/v1/               # Versioned router & endpoints (health, books, progress, recap)
│   │   ├── core/config.py        # pydantic-settings configuration (loads backend/.env)
│   │   ├── db/                   # Sync SQLAlchemy engine, session factory, Base, get_db
│   │   ├── models/               # Book & ReadingProgress ORM models
│   │   ├── schemas/              # Pydantic request/response schemas
│   │   ├── services/             # EPUB parsing, CFI text extraction, storage, Sarvam client
│   │   └── main.py               # FastAPI app factory & CORS middleware
│   ├── tests/                    # pytest suite (independent of live PostgreSQL and Sarvam)
│   ├── .env.example
│   └── requirements.txt
├── docs/
│   └── database.md               # Detailed PostgreSQL, pgvector, and Alembic guide
└── frontend/
    ├── src/
    │   ├── pages/                # LibraryPage (/) & ReaderPage (/reader/:bookId)
    │   ├── services/             # API client modules (health.ts, books.ts)
    │   └── App.tsx               # Client-side routes
    ├── .env.example
    └── package.json
```

## Getting Started

### Prerequisites

- **Python 3.12+** (with virtual environment at `backend/.venv`)
- **Node.js** & **npm**
- **PostgreSQL** (tested with PostgreSQL 18; `pgvector` is optional for current migrations — see [docs/database.md](docs/database.md))
- **Sarvam AI API key** (required only for generating live recaps)

### 1. Backend Setup

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Edit `backend/.env` and set your local `DATABASE_URL` and `SARVAM_API_KEY`.

> [!IMPORTANT]
> `backend/.env` is ignored by Git. Never commit real credentials or API keys.

Run database migrations:

```bash
.venv/bin/alembic upgrade head
```

Start the API server:

```bash
.venv/bin/uvicorn app.main:app --reload
```

> [!TIP]
> Restart Uvicorn after editing `backend/.env` — settings are cached via `lru_cache`, and `--reload` only watches Python files.

The API is available at `http://localhost:8000` (interactive OpenAPI docs at `http://localhost:8000/docs`).

### 2. Frontend Setup

In a separate terminal:

```bash
cd frontend
npm install
cp .env.example .env
npm run dev
```

Open `http://localhost:5173`, confirm the header pill reads **API Connected**, upload an EPUB, click its card to open `/reader/:bookId`, and click **Recap so far** after moving into the book.

## Configuration

### Backend (`backend/.env`)

Settings are loaded from `backend/.env` regardless of working directory via [config.py](backend/app/core/config.py). Shell environment variables take precedence over `.env`.

| Variable | Default | Description |
| --- | --- | --- |
| `APP_NAME` | `InkWhisper API` | Service display name returned by health endpoints |
| `API_V1_PREFIX` | `/api/v1` | Prefix for all API routes |
| `CORS_ORIGINS` | `["http://localhost:5173","http://127.0.0.1:5173"]` | Allowed origins (JSON array or comma-separated) |
| `DATABASE_URL` | `None` | PostgreSQL SQLAlchemy URL (`postgresql+psycopg://...`) |
| `STORAGE_DIR` | `storage` | Local directory for uploaded EPUBs and covers (relative to `backend/` unless absolute) |
| `MAX_EPUB_SIZE_BYTES` | `52428800` | Maximum allowed EPUB upload size (50 MiB) |
| `SARVAM_API_KEY` | `None` | Sarvam AI subscription key (sent via `api-subscription-key`) |
| `SARVAM_MODEL` | `sarvam-105b` | Sarvam chat completion model ID |
| `SARVAM_API_URL` | `https://api.sarvam.ai/v2/chat/completions` | Sarvam V2 chat completions endpoint |
| `SARVAM_TIMEOUT_SECONDS` | `30` | HTTP request timeout for Sarvam calls |
| `SARVAM_MAX_TOKENS` | `4096` | Output token budget for single recaps and final synthesis |
| `SARVAM_CHUNK_MAX_TOKENS` | `4096` | Output token budget for chunk summaries and intermediate condensation |
| `RECAP_CHUNK_CHAR_LIMIT` | `12000` | Maximum character length per ordered text chunk |
| `RECAP_MAX_CHUNKS` | `20` | Hard chunk cap (fails with `422` instead of dropping earlier chapters) |

### Frontend (`frontend/.env`)

| Variable | Default | Description |
| --- | --- | --- |
| `VITE_API_BASE_URL` | `http://localhost:8000` | Base URL for the FastAPI backend |

## API Reference

All endpoints are prefixed with `/api/v1`. Responses never expose absolute filesystem paths.

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/health` | Application liveness check |
| `GET` | `/health/db` | Database connectivity check (`SELECT 1`; returns `503` on failure) |
| `POST` | `/books` | Upload an EPUB (`multipart/form-data`, field `file`); returns `201`, `400`, or `413` |
| `GET` | `/books` | List uploaded books newest-first |
| `GET` | `/books/{book_id}` | Retrieve book metadata (`404` if missing) |
| `GET` | `/books/{book_id}/cover` | Serve the extracted cover image (`404` if absent) |
| `GET` | `/books/{book_id}/file` | Serve the stored EPUB inline (`application/epub+zip`) |
| `GET` | `/books/{book_id}/progress` | Get saved CFI progress (`has_progress: false` when none saved; `404` if book missing) |
| `PUT` | `/books/{book_id}/progress` | Save or update reading progress (`cfi`, `chapter_href`, `progress_percent` in `0–100`) |
| `POST` | `/books/{book_id}/recap` | Generate a spoiler-free recap strictly up to the saved CFI (`404` missing book, `409` no saved progress, `422` unresolvable CFI / empty text / chunk limit, `502`–`504` Sarvam errors) |

## Verification & Testing

### Backend Tests

Automated tests use in-memory SQLite, temporary storage directories, and mocked Sarvam HTTP responses — no live PostgreSQL server or Sarvam API key is required.

```bash
cd backend
.venv/bin/pytest -v
```

### Frontend Build & Lint

```bash
cd frontend
npm run build
npm run lint
```

### Database Migrations

See [docs/database.md](docs/database.md) for creating the local database, installing `pgvector`, and inspecting migrations offline:

```bash
cd backend
.venv/bin/alembic heads
.venv/bin/alembic upgrade head --sql
```

## Privacy & Security Notes

- Uploaded files are stored under generated UUID filenames inside `backend/storage/` (git-ignored) and resolved with containment checks to prevent path traversal.
- API responses never return local filesystem paths.
- Sarvam diagnostic logs record only HTTP status, model name, `finish_reason`, token counts, and `has_content` — never API keys, prompts, book text, recap content, or reasoning traces.
- Responses with `finish_reason="length"` or empty content fail explicitly with HTTP `502` instead of returning truncated text.
