<div align="center">
  <img src="frontend/public/favicon.svg" alt="InkWhisper logo" width="48" height="48" />
  <h1>InkWhisper</h1>
  <p><strong>Read, understand, revisit, and experience your books with an intelligent reading companion.</strong></p>
  <p>
    <img src="https://img.shields.io/badge/React-19-20211F?style=flat-square&logo=react&logoColor=F5F1E8" alt="React 19" />
    <img src="https://img.shields.io/badge/TypeScript-6-20211F?style=flat-square&logo=typescript&logoColor=F5F1E8" alt="TypeScript 6" />
    <img src="https://img.shields.io/badge/Vite-8-20211F?style=flat-square&logo=vite&logoColor=F5F1E8" alt="Vite 8" />
    <img src="https://img.shields.io/badge/FastAPI-0.168-A6382D?style=flat-square&logo=fastapi&logoColor=F5F1E8" alt="FastAPI" />
    <img src="https://img.shields.io/badge/PostgreSQL-SQLAlchemy%202-20211F?style=flat-square&logo=postgresql&logoColor=F5F1E8" alt="PostgreSQL" />
    <img src="https://img.shields.io/badge/Supabase-Auth%20%26%20Storage-20211F?style=flat-square&logo=supabase&logoColor=F5F1E8" alt="Supabase" />
    <img src="https://img.shields.io/badge/Sarvam%20AI-105B%20%26%20Bulbul%20v4-A6382D?style=flat-square" alt="Sarvam AI" />
  </p>
</div>

InkWhisper is a multilingual personal EPUB reading companion. Readers often pause a book for days or weeks, forget characters or subplots, hesitate to look things up for fear of spoilers, or finish a novel wishing they had someone to unpack it with. InkWhisper brings personal library management, distraction-free reading, spoiler-safe AI conversation, voice recaps, and two-host literary podcasts into a single editorial workspace.

## Contents

- [Features](#features)
- [AI Podcast Studio](#ai-podcast-studio)
- [Supported Languages](#supported-languages)
- [Technology Stack](#technology-stack)
- [Architecture](#architecture)
- [Project Structure](#project-structure)
- [Local Development Setup](#local-development-setup)
- [Environment Variables](#environment-variables)
- [Database Migrations](#database-migrations)
- [API Overview](#api-overview)
- [Deployment](#deployment)
- [Security & Privacy](#security--privacy)
- [Current Limitations](#current-limitations)

## Features

| Area | What Is Implemented |
| --- | --- |
| **Public Homepage** | Editorial landing page (`/`) introducing the reader, Book Companion, recaps, Podcast Studio, and supported languages with interactive Paper/Night, companion, and podcast previews. |
| **Personal EPUB Library** | Authenticated email/password and Google sign-in via Supabase Auth, per-user `.epub` uploads with validation and automatic cover/metadata extraction, typographic cover fallbacks, search, Continue Reading highlight, and completion tracking. |
| **Immersive Reader** | Paginated EPUB.js reader (`/reader/:bookId`) with Paper and Night themes (including dark-mode contrast enforcement over embedded EPUB colors), adjustable font size, keyboard navigation, nested Table of Contents drawer, and persistent EPUB CFI progress. |
| **AI Book Companion** | Unified per-book conversation drawer combining grounded Q&A, spoiler-safe partial recaps, full-book recaps, passage questions (**Ask InkWhisper**: explain, translate, clarify, or custom prompt on selected text), and persistent response language selection. |
| **Intelligent Recaps** | Spoiler-aware **Recap so far** strictly anchored to the saved EPUB CFI, optional **Voice recap** playback with a custom waveform player, and structured **Full-book recap** (overview, major events, characters, themes, ending) once reading progress reaches **98%**. |
| **Multilingual Intelligence** | Automatic book language detection on upload (editable in the UI) kept independent from the chosen response language across chat, recaps, voice recaps, passage help, and podcasts. Original EPUB files are never modified. |

## AI Podcast Studio

Once a book's persisted reading progress reaches **100%**, InkWhisper unlocks a dedicated **Podcast Studio** (`/podcast/:bookId`), linked from both the Library card and the Book Companion.

- **Two distinct hosts**: Every episode is a multi-act conversation between **The Analyst** (`host_a` — themes, symbolism, character development, motivations) and **The Curious Reader** (`host_b` — conversational follow-ups, respectful pushback, alternative perspectives), never a monologue summary.
- **Three duration presets**:
  - **Short** (`5–8 min`): 2 focused acts.
  - **Medium** (`10–15 min`): 3 acts exploring motivations, motifs, and competing readings.
  - **Long** (`20–30 min`): 5-act deep dive into arcs, subplots, twists, craft, and themes.
- **Eleven languages & native voice pairs**: Uses verified dual-host speaker pairings on Sarvam `bulbul:v4-flash` (native `mp3` output, no FFmpeg dependency).
- **Length budgeting & bounded recovery**: Prompts communicate whole-episode and per-act character budgets across acts; scripts landing slightly outside preset bounds trigger up to two targeted single-act shorten/expand passes before failing cleanly.
- **Synchronized playback**: Custom playlist player with play/pause, previous/next turn, segment seek bar, `−15s`/`+15s` skipping across boundaries, playback speeds (`0.75×`, `1×`, `1.25×`, `1.5×`, `2×`), act jump pills, brief natural pauses between speakers, `localStorage` resume, and click-to-jump transcript synced to actual audio offsets.
- **Persistent, resumable pipeline**: Job state, validated scripts, per-episode scripting drafts (`draft_generation_json`), segment statuses, and DB-backed leases (`locked_until`) survive browser closure. Audio segments and oversized-turn subchunks are cached privately under deterministic SHA-256 keys so retries never regenerate completed audio.
- **Ordered playlist-manifest assembly**: Instead of raw binary MP3 concatenation (which risks ID3 boundary issues and missing seek headers without FFmpeg), finalized episodes store a verified private `podcast-episode-manifest-v1` JSON referencing ordered private MP3 objects with exact frame-measured durations.
- **Episode history**: Reopen and replay previously generated episodes without regenerating audio; duplicate episodes for the same `(book, duration_preset, language_code, host_pair_key)` identity are prevented.

> [!NOTE]
> The **98%** completion threshold for full-book recaps/chat and the **100%** completion threshold for Podcast Studio are configured independently (`BOOK_COMPLETION_THRESHOLD_PERCENT` and `PODCAST_COMPLETION_THRESHOLD_PERCENT`).

## Supported Languages

All 11 languages are centrally defined in [backend/app/core/languages.py](backend/app/core/languages.py) and shared across language detection, LLM prompts, Bulbul v4 Flash TTS, and Podcast Studio host pairs:

| Language | Native Name | Code | Podcast Hosts (Host A / Host B) |
| --- | --- | --- | --- |
| English | English | `en-IN` | Shubh / Aditi (`shubh_en_audiobook`, `aditi_en_stories`) |
| Hindi | हिन्दी | `hi-IN` | Kavya / Manan (`kavya_hi_conversational`, `manan_hi_conversational`) |
| Bengali | বাংলা | `bn-IN` | Roopa / Arnab (`roopa_bn_conversational`, `arnab_bn_conversation`) |
| Gujarati | ગુજરાતી | `gu-IN` | Pooja / Bhavik (`pooja_gu_conversational`, `bhavik_gu_conversation`) |
| Kannada | ಕನ್ನಡ | `kn-IN` | Chaitra / Prajwal (`chaitra_kn_narration`, `prajwal_kn_narration`) |
| Malayalam | മലയാളം | `ml-IN` | Anagha / Midhun (`anagha_ml_companion`, `midhun_ml_companion`) |
| Marathi | मराठी | `mr-IN` | Mrunal / Soham (`mrunal_mr_narration`, `soham_mr_narration`) |
| Odia | ଓଡ଼ିଆ | `od-IN` | Debasish / Barsha (`debasish_or_narration`, `barsha_or_stories`) |
| Punjabi | ਪੰਜਾਬੀ | `pa-IN` | Harpreet / Anand (`harpreet_pa_narration`, `anand_pa_conversation`) |
| Tamil | தமிழ் | `ta-IN` | Meenakshi / Gokul (`meenakshi_ta_narration`, `gokul_ta_narration`) |
| Telugu | తెలుగు | `te-IN` | Lavanya / Raviteja (`lavanya_te_narration`, `raviteja_te_narration`) |

> [!TIP]
> Bulbul v4 Flash Odia speaker IDs use the `or` language tag internally while the API `language_code` is `od-IN`. This mapping is handled automatically in `languages.py`.

## Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 19, TypeScript 6, Vite 8, React Router 7, EPUB.js, `@supabase/supabase-js` |
| **Backend** | Python 3.12+, FastAPI, Uvicorn, Pydantic v2, `pydantic-settings`, HTTPX, PyJWT, `cryptography` |
| **Database & ORM** | PostgreSQL, SQLAlchemy 2.1 (sync), Psycopg 3, Alembic |
| **Auth & Storage** | Supabase Auth (JWT HS256 / RS256 / ES256 via JWKS), Supabase Private Storage (with local disk fallback for development/tests) |
| **AI & Speech** | Sarvam AI V2 Chat Completions (`sarvam-105b`), Sarvam Bulbul TTS (`bulbul:v4-flash`, WAV recaps & native MP3 podcasts) |
| **Deployment & Tooling** | Vercel (multi-service monorepo config in `vercel.json`), pytest, ESLint, `tsc -b` |

## Architecture

```mermaid
flowchart LR
    User["Reader Browser\nReact + Vite + EPUB.js"] -->|JWT Bearer Token\nREST / JSON| API["FastAPI Backend\n/api/v1"]
    User -->|Email / Google Sign-In| Auth["Supabase Auth"]
    Auth -.->|JWKS / JWT Verification| API

    API --> DB[("PostgreSQL\nbooks, reading_progress,\nchat, podcast_episodes,\npodcast_segments")]
    API --> Store[("Private Storage\nSupabase Storage or\nlocal backend/storage/")]
    API -->|POST /v2/chat/completions| LLM["Sarvam AI LLM\n(sarvam-105b)"]
    API -->|POST /text-to-speech| TTS["Sarvam Bulbul TTS\n(bulbul:v4-flash)"]

    Store -.->|Short-lived Signed URLs\nor Auth Stream| User
```

### Core Pipeline Flows

- **Spoiler-aware reading & chat**: On recap/chat requests, the reader flushes its current EPUB CFI via `PUT /api/v1/books/{book_id}/progress`. The backend resolves the CFI directly against the OPF spine and XHTML DOM tree, emitting only content strictly before that position. Invalid CFIs return HTTP `422` rather than falling back to later chapters.
- **Book language vs. response language**: Upload detects primary language from EPUB metadata and extracted text (`detected_language` / editable `language`). Each book's `ChatConversation` stores its own `response_language`, passed explicitly to Sarvam LLM and Bulbul TTS.
- **Podcast generation pipeline**:
  1. `POST /api/v1/books/{book_id}/podcasts` verifies 100% completion and creates or reuses a unique episode (`queued`).
  2. Repeated bounded `POST .../advance` calls step through: `scripting` (book brief → outline → per-act dialogue → length correction & validation → atomic segment upsert) → `synthesizing` (bounded batches of private MP3 segments/subchunks with deterministic caching and read-back verification) → `finalizing` (verifies every MP3 frame and writes `podcast-episode-manifest-v1`) → `ready`.
  3. All stages use atomic DB conditional lease updates on `PodcastEpisode.locked_until` so concurrent requests receive HTTP `409` and expired leases are reclaimed cleanly.
- **Playback**: `GET .../playback` returns ordered acts, segments, actual frame-measured durations, and short-lived signed URLs (Supabase mode) or authenticated streaming URLs (local mode).

## Project Structure

```text
InkWhisper/
├── backend/
│   ├── alembic/
│   │   └── versions/                 # Migrations 0001_enable_pgvector through 0008_podcast_draft_generation
│   ├── app/
│   │   ├── api/v1/
│   │   │   ├── endpoints/            # health.py, books.py, chat.py, podcasts.py
│   │   │   └── router.py             # API v1 router registration
│   │   ├── core/                     # auth.py, config.py, languages.py
│   │   ├── db/                       # base.py, session.py
│   │   ├── models/                   # book.py, reading_progress.py, chat.py, podcast.py
│   │   ├── schemas/                  # book.py, reading_progress.py, recap.py, chat.py, health.py, podcast.py
│   │   ├── services/
│   │   │   ├── epub.py               # EPUB upload validation, metadata & cover extraction
│   │   │   ├── epub_text.py          # CFI resolution & spoiler-safe / full-book extraction
│   │   │   ├── retrieval.py          # Book chunk indexing & spoiler-safe passage retrieval
│   │   │   ├── sarvam.py             # Sarvam V2 chat completions client
│   │   │   ├── sarvam_tts.py         # Sarvam Bulbul TTS client (WAV recaps + MP3 chunks)
│   │   │   ├── podcast_script.py     # Multi-act script engine, budgets, correction & validation
│   │   │   ├── podcast_audio.py      # MP3 synthesis engine, splitter, frame parser & caching
│   │   │   ├── podcast_assembly.py   # Playlist manifest assembly, leases & scoped cleanup
│   │   │   └── storage.py            # LocalStorageBackend & SupabaseStorageBackend
│   │   └── main.py                   # FastAPI app & CORS setup
│   ├── tests/                        # pytest suite (mocked Sarvam, in-memory SQLite, local temp storage)
│   ├── .env.example
│   └── requirements.txt
├── docs/
│   └── database.md                   # Detailed PostgreSQL, pgvector, and Alembic guide
├── frontend/
│   ├── public/
│   │   ├── favicon.svg               # InkWhisper geometric mark
│   │   └── icons.svg
│   ├── src/
│   │   ├── components/               # LandingPage, BookChatDrawer, PodcastPlayer, RecapAudioPlayer,
│   │   │                             # BookCover, BrandMark, LanguageSelector, GoogleIcon, Icons
│   │   ├── hooks/useAuth.ts          # Supabase auth session hook
│   │   ├── lib/                      # supabase.ts, languages.ts
│   │   ├── pages/                    # LibraryPage, ReaderPage, PodcastStudioPage, LoginPage, SignupPage
│   │   ├── services/                 # books.ts, podcasts.ts, health.ts
│   │   └── App.tsx                   # Client-side routes (/, /login, /signup, /reader/:bookId, /podcast/:bookId)
│   ├── .env.example
│   └── package.json
└── vercel.json                       # Vercel multi-service frontend + FastAPI backend config
```

## Local Development Setup

### Prerequisites

- **Python 3.12+**
- **Node.js 20+** and **npm**
- **PostgreSQL** (or a Supabase Postgres database)
- **Sarvam AI API key** (needed for live chat, recaps, TTS, and podcasts)
- **Supabase project** (optional for local development when `AUTH_REQUIRED=false` and `STORAGE_BACKEND=local`; required for authentication and private cloud storage)

### 1. Clone the repository

```bash
git clone <your-repo-url>
cd InkWhisper
```

### 2. Backend setup

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Edit `backend/.env` with your local `DATABASE_URL` and `SARVAM_API_KEY` (plus Supabase values if testing auth/cloud storage).

Apply database migrations:

```bash
.venv/bin/alembic upgrade head
```

Start the FastAPI server:

```bash
.venv/bin/uvicorn app.main:app --reload
```

Backend URL: `http://localhost:8000` (interactive OpenAPI docs at `http://localhost:8000/docs`).

> [!TIP]
> Restart Uvicorn after editing `backend/.env` — settings are cached via `lru_cache`, and `--reload` only watches Python files.

### 3. Frontend setup

In a separate terminal:

```bash
cd frontend
npm install
cp .env.example .env
```

For separate local servers, set `VITE_API_BASE_URL=http://localhost:8000` in `frontend/.env` (leave empty on Vercel for same-origin `/api/v1` routing).

```bash
npm run dev
```

Open `http://localhost:5173`.

### 4. Verification commands

```bash
# Backend test suite (uses mocked Sarvam responses and in-memory SQLite)
backend/.venv/bin/pytest backend/tests -q

# Frontend lint & production build
cd frontend && npm run lint && npm run build
```

## Environment Variables

### Backend (`backend/.env`)

Loaded via [backend/app/core/config.py](backend/app/core/config.py). Shell environment variables override `.env`.

| Variable | Required | Default | Purpose / Source |
| --- | --- | --- | --- |
| `DATABASE_URL` | Yes | — | PostgreSQL SQLAlchemy URL (`postgresql+psycopg://...`) from local Postgres or Supabase |
| `APP_NAME` | No | `InkWhisper API` | Service display name for health endpoints |
| `API_V1_PREFIX` | No | `/api/v1` | Base prefix for all API routes |
| `CORS_ORIGINS` | No | `["http://localhost:5173","http://127.0.0.1:5173"]` | Allowed frontend origins (JSON list or comma-separated) |
| `STORAGE_BACKEND` | No | `local` | `local` for disk storage or `supabase` for private Supabase Storage |
| `STORAGE_DIR` | No | `storage` | Local directory (relative to `backend/` unless absolute) when `STORAGE_BACKEND=local` |
| `SUPABASE_URL` | If using Supabase | `""` | Supabase project URL (`https://<project-ref>.supabase.co`) |
| `SUPABASE_SECRET_KEY` | If `STORAGE_BACKEND=supabase` | `""` | Server-side Supabase secret key (`sb_secret_...` or legacy `service_role` JWT) — **never expose to frontend** |
| `SUPABASE_STORAGE_BUCKET` | If `STORAGE_BACKEND=supabase` | `inkwhisper-books` | Private Supabase Storage bucket name |
| `SUPABASE_STORAGE_TIMEOUT_SECONDS` | No | `30` | HTTP timeout for Supabase Storage requests |
| `SUPABASE_SIGNED_URL_EXPIRES_SECONDS` | No | `900` | TTL (seconds) for short-lived signed cover and audio URLs |
| `AUTH_REQUIRED` | Prod: Yes | `false` | Enforce verified Bearer JWT on all protected endpoints |
| `SUPABASE_JWT_SECRET` | Legacy HS256 only | `""` | Optional JWT secret for legacy HS256 Supabase tokens (RS256/ES256 use JWKS automatically via `SUPABASE_URL`) |
| `SUPABASE_JWT_AUDIENCE` | No | `authenticated` | Expected JWT `aud` claim |
| `MAX_EPUB_SIZE_BYTES` | No | `52428800` | Max EPUB upload size (50 MiB) |
| `SARVAM_API_KEY` | For AI/TTS | — | Sarvam AI subscription key (sent as `api-subscription-key`) |
| `SARVAM_MODEL` | No | `sarvam-105b` | Sarvam chat completions model ID |
| `SARVAM_API_URL` | No | `https://api.sarvam.ai/v2/chat/completions` | Sarvam V2 chat completions endpoint |
| `SARVAM_TIMEOUT_SECONDS` | No | `30` | Timeout per Sarvam LLM request |
| `SARVAM_MAX_TOKENS` | No | `4096` | Output token budget for recaps and podcast dialogue |
| `SARVAM_CHUNK_MAX_TOKENS` | No | `4096` | Output token budget for chunk summarization |
| `SARVAM_MAX_RETRIES` | No | `2` | Retries on transient Sarvam HTTP/timeout errors |
| `SARVAM_RETRY_BACKOFF_SECONDS` | No | `0.75` | Base exponential backoff between retries |
| `RECAP_CHUNK_CHAR_LIMIT` | No | `12000` | Max characters per ordered summarization chunk |
| `RECAP_MAX_CHUNKS` | No | `20` | Hard chunk limit for partial recaps |
| `RECAP_LLM_MAX_CONCURRENCY` | No | `3` | Bounded parallelism for chunk summarization |
| `FULL_BOOK_MAX_CHUNKS` | No | `80` | Hard chunk limit for full-book recaps and podcast briefs |
| `FULL_BOOK_RECAP_PROMPT_VERSION` | No | `full-book-v1` | Cache-key prompt version for full-book recaps |
| `BOOK_COMPLETION_THRESHOLD_PERCENT` | No | `98.0` | Minimum progress to unlock full-book recap & chat |
| `PODCAST_COMPLETION_THRESHOLD_PERCENT` | No | `100.0` | Minimum progress to unlock Podcast Studio (defined in `config.py`) |
| `SARVAM_TTS_API_URL` | No | `https://api.sarvam.ai/text-to-speech` | Sarvam Bulbul REST endpoint |
| `SARVAM_TTS_MODEL` | No | `bulbul:v4-flash` | TTS model ID |
| `SARVAM_TTS_SPEAKER` | No | `shubh_en_audiobook` | Default English (`en-IN`) TTS speaker |
| `SARVAM_TTS_SPEAKER_OVERRIDES` | No | `{}` | Optional JSON map of per-language speaker overrides (validated per language tag) |
| `SARVAM_TTS_LANGUAGE_CODE` | No | `en-IN` | Fallback TTS language code |
| `SARVAM_TTS_OUTPUT_FORMAT` | No | `wav` | Default format for recap TTS (Podcast Studio explicitly requests native `mp3`) |
| `SARVAM_TTS_TIMEOUT_SECONDS` | No | `45` | Timeout per TTS request |
| `SARVAM_TTS_MAX_CHARS_PER_CHUNK` | No | `2400` | Max characters per TTS call (capped at Sarvam's `2500` limit) |
| `SARVAM_TTS_MAX_CHUNKS` | No | `8` | Max chunks per recap voice generation |
| `SARVAM_TTS_MAX_CONCURRENCY` | No | `3` | Parallel TTS workers for WAV recap audio |
| `CHAT_CHUNK_TARGET_CHARS` | No | `1000` | Target chunk size for book chat indexing |
| `CHAT_CHUNK_MAX_CHARS` | No | `1400` | Hard chunk size for book chat indexing |
| `CHAT_MAX_PASSAGES` | No | `6` | Max retrieved passages per chat answer |
| `CHAT_MAX_CONTEXT_CHARS` | No | `14000` | Max total excerpt characters passed to chat prompt |
| `CHAT_MAX_HISTORY_MESSAGES` | No | `8` | Prior conversation turns included in chat context |
| `CHAT_MAX_QUESTION_CHARS` | No | `2000` | Max question length per chat turn |
| `CHAT_MAX_TOKENS` | No | `2048` | Max output tokens per chat answer |

### Frontend (`frontend/.env`)

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `VITE_API_BASE_URL` | Local separate-origin only | `""` | FastAPI base URL (leave empty on Vercel for same-origin `/api/v1`) |
| `VITE_SUPABASE_URL` | For Auth | `""` | Supabase project URL |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | For Auth | `""` | Frontend-safe Supabase publishable/anon key (never put secret keys here) |

## Database Migrations

InkWhisper uses Alembic with synchronous SQLAlchemy and PostgreSQL. See [docs/database.md](docs/database.md) for local Postgres installation notes.

```bash
cd backend
.venv/bin/alembic current            # Check active revision
.venv/bin/alembic heads              # Check latest migration head
.venv/bin/alembic upgrade head       # Apply pending migrations
.venv/bin/alembic upgrade head --sql # Preview SQL offline without touching a DB
```

Verified migration history:

| Revision | Description |
| --- | --- |
| `0001_enable_pgvector` | Enables `pgvector` extension if available on the Postgres server |
| `0002_create_books_table` | Creates `books` table |
| `0003_create_reading_progress_table` | Creates `reading_progress` table (unique CFI per book) |
| `0004_create_chat_and_index_tables` | Creates book indexing & chat conversation/message tables |
| `0005_add_books_owner_id` | Adds non-nullable `owner_id` column for per-user ownership |
| `0006_multilingual_companion` | Adds detected/editable book language, response language, and unified companion message types |
| `0007_podcast_studio` | Creates `podcast_episodes` and `podcast_segments` tables with unique/check constraints |
| `0008_podcast_draft_generation` | Adds `draft_generation_json` column to `podcast_episodes` for resumable scripting drafts |

## API Overview

All endpoints are prefixed with `/api/v1`:

- **Health & Languages**: `GET /health`, `GET /health/db`, `GET /languages`
- **Library & Books**: `POST /books`, `GET /books`, `GET /books/{book_id}`, `PATCH /books/{book_id}/language`, `GET /books/{book_id}/cover`, `GET /books/{book_id}/file`
- **Reading Progress**: `GET /books/{book_id}/progress`, `PUT /books/{book_id}/progress`
- **Recaps & Voice Recaps**: `POST /books/{book_id}/recap`, `POST /books/{book_id}/recap/audio`, `GET /books/{book_id}/recap/full`, `POST /books/{book_id}/recap/full`, `POST /books/{book_id}/recap/full/audio`, `GET /books/{book_id}/recap/full/audio/{cache_hash}`
- **Book Companion & Chat**: `POST /books/{book_id}/index`, `GET /books/{book_id}/chat/history`, `PATCH /books/{book_id}/chat/preferences`, `DELETE /books/{book_id}/chat/history`, `POST /books/{book_id}/chat`
- **Podcast Studio**:
  - `GET /books/{book_id}/podcasts/options` — eligibility, default language, and all 11 dual-host pairs
  - `GET /books/{book_id}/podcasts` — owner-scoped episode history
  - `POST /books/{book_id}/podcasts` — idempotent episode create/retrieve (`100%` completion required)
  - `GET /books/{book_id}/podcasts/{episode_id}` — persisted status & progress
  - `POST /books/{book_id}/podcasts/{episode_id}/advance` — bounded, lease-protected stage/batch step
  - `GET /books/{book_id}/podcasts/{episode_id}/playback` — ordered playback manifest (short-lived signed URLs or local stream paths)
  - `GET /books/{book_id}/podcasts/{episode_id}/segments/{segment_index}/parts/{part_index}/stream` — authenticated local MP3 part streaming

## Deployment

[vercel.json](vercel.json) configures a multi-service Vercel monorepo deployment:

- **`backend`**: `backend/` running FastAPI (`app.main:app`), serving `/api/*`.
- **`frontend`**: `frontend/` built with Vite, with SPA fallback rewrites for client routes (`/reader/:bookId`, `/podcast/:bookId`, etc.).

| Concern | Local Development | Production (Vercel + Supabase) |
| --- | --- | --- |
| **API Routing** | `VITE_API_BASE_URL=http://localhost:8000` | Empty `VITE_API_BASE_URL` (same-origin `/api/v1`) |
| **Authentication** | `AUTH_REQUIRED=false` (optional) | `AUTH_REQUIRED=true` + `SUPABASE_URL` + frontend publishable key |
| **File Storage** | `STORAGE_BACKEND=local` (`backend/storage/`) | `STORAGE_BACKEND=supabase` + private bucket + `SUPABASE_SECRET_KEY` |
| **Database** | Local PostgreSQL or dev Supabase DB | Managed PostgreSQL (Supabase) with Alembic migrations applied |

> [!IMPORTANT]
> Run `alembic upgrade head` against your target database before deploying new releases that include migrations such as `0007_podcast_studio` and `0008_podcast_draft_generation`.

## Security & Privacy

- **Authentication**: Protected endpoints verify Supabase Auth Bearer JWTs (asymmetric RS256/ES256 via cached JWKS or legacy HS256 secret) when `AUTH_REQUIRED=true`.
- **Ownership isolation**: Every book, progress, chat, recap, and podcast query checks `owner_id` against the authenticated user and returns HTTP `404` for unauthorized IDs.
- **Private storage**: Covers, EPUBs, recap audio, podcast MP3 segments, and episode manifests are kept in private storage and accessed only through short-lived signed URLs or authenticated backend streaming — never permanent public URLs.
- **Input & EPUB hardening**: Validates EPUB archive structure, XML entity guards, upload size caps, and strict POSIX key containment to prevent path traversal.
- **Secret redaction**: Backend logs omit API keys, JWTs, signed URLs, prompts, and book content; persisted error messages redact key/token/JWT patterns before storage.

## Current Limitations

- **No background job worker**: Podcast Studio persists full progress and drafts in PostgreSQL so state survives browser closure, but advancing a job requires the user's open Studio tab to call `POST .../advance` sequentially. Automatic server-side background execution is not configured.
- **Playlist-based podcast playback**: Episodes play from ordered private MP3 segment manifests rather than a single concatenated `.mp3` download (avoiding FFmpeg and MP3 frame-boundary issues on serverless hosts).
- **Provisional duration estimates**: Script character-per-minute estimates for all 11 languages are heuristic until calibrated against larger real-world synthesized MP3 samples. Actual duration shown in the player is always measured directly from validated MPEG frames.
- **Frontend automated tests**: The frontend verifies TypeScript compilation and ESLint (`npm run lint && npm run build`), with no automated unit or E2E test runner currently configured.
- **Single-language live smoke verification**: Podcast MP3 end-to-end streaming was smoke-tested live on `en-IN` and dual-host voices were live-verified across all 11 languages; automated tests mock external Sarvam API calls.
