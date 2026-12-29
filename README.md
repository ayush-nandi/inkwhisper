<div align="center">
  <img src="frontend/public/favicon.svg" alt="InkWhisper logo" width="52" height="52" />
  <h1>InkWhisper</h1>
  <p><strong>Your books, brought to life — read EPUB &amp; PDF books, talk through them hands-free, generate spoiler-safe recaps, and turn finished books into two-host podcasts.</strong></p>
  <p>
    <img src="https://img.shields.io/badge/Sarvam%20AI-105B%20%7C%20Bulbul%20v4%20%7C%20Saaras%20v4-A6382D?style=flat-square" alt="Sarvam AI" />
    <img src="https://img.shields.io/badge/LiveKit-Cloud%20%26%20Agents%201.9-20211F?style=flat-square" alt="LiveKit" />
    <img src="https://img.shields.io/badge/React-19%20%7C%20TypeScript%206-20211F?style=flat-square&logo=react&logoColor=F5F1E8" alt="React 19" />
    <img src="https://img.shields.io/badge/FastAPI-0.168-A6382D?style=flat-square&logo=fastapi&logoColor=F5F1E8" alt="FastAPI" />
    <img src="https://img.shields.io/badge/Supabase-Auth%20%7C%20Postgres%20%7C%20Storage-20211F?style=flat-square&logo=supabase&logoColor=F5F1E8" alt="Supabase" />
  </p>
</div>

InkWhisper is a multilingual, spoiler-aware reading companion for **EPUB** and **text-based PDF** books. Pause a novel for weeks and catch up without spoiling the next chapter, ask questions aloud in a hands-free real-time voice conversation, read in Paper or Night mode, and unlock a full two-host literary podcast once you finish the book.

## Contents

- [The Problem & Solution](#the-problem--solution)
- [Features](#features)
- [Built with Sarvam AI](#built-with-sarvam-ai)
- [Supported Formats & Languages](#supported-formats--languages)
- [Technology Stack](#technology-stack)
- [How InkWhisper Works](#how-inkwhisper-works)
- [Project Structure](#project-structure)
- [Local Development Setup](#local-development-setup)
- [Environment Variables](#environment-variables)
- [Database Migrations](#database-migrations)
- [Running Tests & Builds](#running-tests--builds)
- [Deployment Overview](#deployment-overview)
- [Security & Privacy](#security--privacy)
- [Known Limitations](#known-limitations)
- [Future Improvements](#future-improvements)
- [Detailed Documentation](#detailed-documentation)
- [Acknowledgements](#acknowledgements)

## The Problem & Solution

Reading long books across busy weeks breaks continuity:

- **Lost context**: Readers pause mid-book and forget characters, relationships, and earlier events.
- **Fear of spoilers**: Searching the web or asking a generic LLM almost always leaks plot twists and endings.
- **Solitary reading**: Finishing a great book often leaves readers wishing they could unpack its themes in a natural conversation.
- **Language barriers**: Readers reading in Indian languages — or reading in one language and preferring to discuss in another — are poorly served by English-only reading tools.

**InkWhisper solves this by anchoring every AI feature to your persisted reading position.** Whether you read an EPUB (by exact CFI character offset) or a PDF (by exact page number), spoiler protection is enforced in code *before* passages are ranked or sent to the model. Text chat, passage explanations, Live Voice Mode, recaps, and Podcast Studio all share one grounded backend pipeline.

## Features

| Capability | What Is Implemented |
| --- | --- |
| **Editorial Public Homepage** | Landing page (`/`) showcasing EPUB & PDF reading, interactive Paper/Night reader specimen, Book Companion & Live Voice previews, Podcast Studio preview, and supported languages. |
| **Personal EPUB & PDF Library** | Supabase Auth (email/password + Google), drag-and-drop or file-picker uploads for `.epub` and `.pdf` (up to 50 MiB, 1,200 PDF pages), cover/metadata extraction, typographic cover fallbacks, search, Continue Reading highlight, and book deletion. |
| **Native EPUB & PDF Readers** | Reflowable EPUB.js reader (`/reader/:bookId`) with Paper/Night themes (contrast enforcement over embedded book colors), font sizing, nested Contents drawer, and CFI progress. Native Mozilla PDF.js reader (`/pdf/:bookId`) preserving original page layout with jump-to-page, zoom, fit-to-width, text selection, and page progress. |
| **Spoiler-Aware Book Companion** | Unified per-book conversation drawer combining grounded Q&A, passage actions (**Ask InkWhisper**: explain, translate, clarify, custom), partial recaps, full-book recaps, and independent book vs. response language settings. |
| **Hands-Free Live Voice Mode** | Real-time two-way spoken conversation inside the Book Companion drawer, powered by **LiveKit Cloud** transport/turn-taking and **Sarvam Saaras v4** + **InkWhisper Book Companion (`sarvam-105b`)** + **Bulbul v4 Flash**. Supports barge-in interruptions, live partial/final transcripts, mic mute, and history sync with text chat. |
| **Text & Voice Recaps** | Spoiler-safe **Recap so far** strictly anchored to saved reading progress, optional **Voice recap** playback with a custom waveform player (WAV), and structured **Full-book recap** (overview, major events, characters, themes, ending) unlocked at **98%** progress. |
| **AI Podcast Studio** | Dedicated `/podcast/:bookId` workspace unlocked at **100%** reading progress. Generates multi-act, two-host conversations (**The Analyst** & **The Curious Reader**) in **Short** (`5–8 min`, 2 acts), **Medium** (`10–15 min`, 3 acts), or **Long** (`20–30 min`, 5 acts) formats across 11 languages, with budget-first act generation, resumable PostgreSQL drafts, private MP3 caching, synchronized transcript playback, `0.75×–2×` speed, `±15s` seeking, act navigation, and episode history. |
| **Multilingual Intelligence** | Automatic book language detection from metadata and extracted text (editable in the UI) kept independent from the chosen AI response language without ever altering the original EPUB or PDF. |

## Built with Sarvam AI

InkWhisper uses **three Sarvam AI products** directly in production code — each with a distinct role across reading, listening, and hands-free conversation. **LiveKit** provides WebRTC media transport, room dispatch, and agent session orchestration; **Sarvam AI** provides all language and speech intelligence.

| Sarvam Product | Model ID | API / Integration | Where InkWhisper Uses It | Why It Was Chosen |
| --- | --- | --- | --- | --- |
| **Sarvam LLM** | `sarvam-105b` | `POST https://api.sarvam.ai/v2/chat/completions` ([sarvam.py](backend/app/services/sarvam.py)) | Book Companion text chat, passage explain/translate/clarify, Live Voice Mode replies (`mode="voice"`), spoiler-safe partial recaps, structured full-book recaps, and Podcast Studio briefs/outlines/multi-act dialogue scripts | Strong multilingual comprehension across English and 10 Indian languages, reliable instruction-following with `reasoning_effort="none"` for low-latency replies, and grounded synthesis across ordered book chunks. |
| **Sarvam Bulbul TTS** | `bulbul:v4-flash` | `POST https://api.sarvam.ai/text-to-speech` ([sarvam_tts.py](backend/app/services/sarvam_tts.py)) & `livekit.plugins.sarvam.TTS` ([agent.py](voice_agent/agent.py)) | Spoken voice recaps (WAV), Podcast Studio dual-host episodes (native MP3 across 22 verified personas), and Live Voice Mode spoken responses (single consistent voice per session) | Natural Indian-language prosody, native MP3 output for FFmpeg-free podcast assembly, and low-latency streaming synthesis for real-time voice conversations. |
| **Sarvam Saaras STT** | `saaras:v4` | Realtime WebSocket via `livekit.plugins.sarvam.STTRealtime` ([agent.py](voice_agent/agent.py)) | Live Voice Mode hands-free speech recognition (`stream_type="fast"`, server-side VAD with `vad=None`) | Low-latency streaming transcripts with server-side voice activity detection, enabling responsive turn-taking and natural barge-in interruptions for English and Indian languages. |

### How Sarvam Products Work Together

1. **Reading & text Q&A**: `sarvam-105b` grounds answers strictly in retrieved passages before your saved EPUB CFI or PDF page boundary.
2. **Catching up by ear**: `sarvam-105b` writes the spoiler-safe recap; `bulbul:v4-flash` turns it into cached WAV audio played in the custom waveform player.
3. **Hands-free Live Voice Mode**: You speak into your mic → `saaras:v4` streams realtime transcripts over LiveKit WebRTC → FastAPI runs the authoritative Book Companion using `sarvam-105b` in concise spoken prose (preserving spoiler rules and history) → `bulbul:v4-flash` speaks the reply back with natural interruption support.
4. **Finishing a book (Podcast Studio)**: `sarvam-105b` builds a budget-first, multi-act dialogue script between *The Analyst* and *The Curious Reader*; `bulbul:v4-flash` synthesizes both native host voices into cached private MP3 segments assembled into an ordered playlist manifest.

See [docs/ai-and-sarvam-integration.md](docs/ai-and-sarvam-integration.md) for exact prompts, retry policies, caching, and budget allocation details.

## Supported Formats & Languages

- **Book formats**: `.epub` (reflowable EPUB.js reader, resilient to imperfect OPF/spine/nav files) and `.pdf` (native PDF.js reader, text extraction via `pypdf`). Scanned or image-only PDFs can be uploaded and read visually, while AI features are cleanly gated (`extraction_status="no_text"`).
- **11 supported languages** defined centrally in [backend/app/core/languages.py](backend/app/core/languages.py):

| Language | Native | Code | Default Voice (Recaps & Live Voice*) | Podcast Host Pair (Host A / Host B) |
| --- | --- | --- | --- | --- |
| English | English | `en-IN` | `shubh_en_audiobook` | Shubh / Aditi (`aditi_en_stories`) |
| Hindi | हिन्दी | `hi-IN` | `kavya_hi_conversational` | Kavya / Manan (`manan_hi_conversational`) |
| Bengali | বাংলা | `bn-IN` | `roopa_bn_conversational` | Roopa / Arnab (`arnab_bn_conversation`) |
| Gujarati | ગુજરાતી | `gu-IN` | `pooja_gu_conversational` | Pooja / Bhavik (`bhavik_gu_conversation`) |
| Kannada | ಕನ್ನಡ | `kn-IN` | `chaitra_kn_narration` | Chaitra / Prajwal (`prajwal_kn_narration`) |
| Malayalam | മലയാളം | `ml-IN` | `anagha_ml_companion` | Anagha / Midhun (`midhun_ml_companion`) |
| Marathi | मराठी | `mr-IN` | `mrunal_mr_narration` | Mrunal / Soham (`soham_mr_narration`) |
| Odia | ଓଡ଼ିଆ | `od-IN` | `debasish_or_narration` | Debasish / Barsha (`barsha_or_stories`) |
| Punjabi | ਪੰਜਾਬੀ | `pa-IN` | `harpreet_pa_narration` | Harpreet / Anand (`anand_pa_conversation`) |
| Tamil | தமிழ் | `ta-IN` | `meenakshi_ta_narration` | Meenakshi / Gokul (`gokul_ta_narration`) |
| Telugu | తెలుగు | `te-IN` | `lavanya_te_narration` | Lavanya / Raviteja (`raviteja_te_narration`) |

> [!WARNING]
> \*In `livekit-plugins-sarvam==1.9.7` (used by Live Voice Mode), `ta-IN` and `te-IN` automatically use plugin-allowlisted speakers (`gokul_ta_narration`, `kavitha_te_narration`), while `ml-IN` and `od-IN` have no entries in that plugin version's static allowlist and currently fail with an explicit error. All 11 languages work in Book Companion chat, recaps, and Podcast Studio REST synthesis.

## Technology Stack

| Layer | Stack |
| --- | --- |
| **Frontend** | React 19, TypeScript 6, Vite 8, React Router 7, `epubjs`, `pdfjs-dist` v6, `livekit-client` v2.26+, `@supabase/supabase-js` |
| **Backend API** | Python 3.12, FastAPI 0.168, Uvicorn, Pydantic v2, `pydantic-settings`, HTTPX, `pypdf` 7, PyJWT, `cryptography`, `livekit-api` 2.1 |
| **Database** | PostgreSQL, SQLAlchemy 2.1 (sync), Psycopg 3, Alembic (revisions `0001`–`0009`) |
| **Voice Worker** | Python 3.12, `livekit-agents[sarvam]==1.9.7`, `livekit==1.3.0`, HTTPX (async) |
| **Auth & Storage** | Supabase Auth (JWT RS256/ES256 via JWKS or legacy HS256), Supabase Private Storage (with local disk fallback) |
| **AI & Speech** | Sarvam LLM (`sarvam-105b`), Sarvam Bulbul TTS (`bulbul:v4-flash`), Sarvam Saaras STT (`saaras:v4`) |
| **Hosting** | Vercel (`vercel.json` multi-service frontend + FastAPI), LiveKit Cloud (`voice_agent/Dockerfile` + `livekit.toml`), Supabase |

## How InkWhisper Works

```mermaid
flowchart LR
    Browser["Browser (React + Vite)\nEPUB.js · PDF.js · LiveKit Client"] -->|Supabase JWT\nREST /api/v1| API["FastAPI Backend\nVercel Serverless"]
    Browser -->|Email / Google Auth| SupaAuth["Supabase Auth"]
    SupaAuth -.->|JWKS / JWT Verify| API

    Browser <-->|WebRTC Audio\n& Transcripts| LK["LiveKit Cloud Room\n& Agent Dispatch"]
    LK <--> Worker["voice_agent Worker\nLiveKit Agents 1.9.7"]
    Worker <-->|WebSocket Audio| STT["Sarvam Saaras v4\nRealtime STT"]
    Worker <-->|Streaming Audio| TTS_RT["Sarvam Bulbul v4 Flash\nRealtime TTS"]
    Worker -->|HS256 Voice Token\nPOST /voice/turn| API

    API --> DB[("PostgreSQL\nbooks, progress, chunks,\nchat, podcast tables")]
    API --> Store[("Private Storage\nSupabase / Local Disk")]
    API -->|V2 Chat Completions| LLM["Sarvam sarvam-105b"]
    API -->|REST TTS| TTS["Sarvam Bulbul v4 Flash\n(WAV recaps / MP3 podcasts)"]
```

- **Shared document layer**: [document_text.py](backend/app/services/document_text.py) routes EPUB and PDF extraction behind a common interface so indexing, spoiler-safe chat, recaps, Live Voice Mode, and Podcast Studio work identically across both formats.
- **Spoiler boundary first**: Reading progress is flushed before every chat, recap, or voice session; the backend enforces exact EPUB CFI or PDF page boundaries *before* passage ranking.
- **Zero-duplication voice brain**: The LiveKit worker holds no database or Supabase secrets — it delegates every finalized spoken utterance to `POST /api/v1/books/{book_id}/voice/turn`, which reuses `execute_book_chat_turn()`.

For deeper architecture, flow, and lifecycle diagrams, see [docs/architecture.md](docs/architecture.md), [docs/voice-agent.md](docs/voice-agent.md), and [docs/ai-and-sarvam-integration.md](docs/ai-and-sarvam-integration.md).

## Project Structure

```text
InkWhisper/
├── backend/
│   ├── alembic/versions/         # Migrations 0001_enable_pgvector through 0009_pdf_support
│   ├── app/
│   │   ├── api/v1/endpoints/     # health.py, books.py, chat.py, podcasts.py, voice.py
│   │   ├── core/                 # auth.py, voice_auth.py, config.py, languages.py
│   │   ├── db/                   # base.py, session.py
│   │   ├── models/               # book.py, reading_progress.py, chat.py, podcast.py
│   │   ├── schemas/              # Pydantic request/response schemas
│   │   └── services/             # document_text.py, epub.py, epub_text.py, pdf.py, retrieval.py,
│   │                             # sarvam.py, sarvam_tts.py, podcast_script.py, podcast_audio.py,
│   │                             # podcast_assembly.py, storage.py
│   ├── tests/                    # 19 pytest modules (mocked Sarvam, in-memory SQLite)
│   ├── .env.example
│   └── requirements.txt
├── docs/
│   ├── architecture.md           # Full system, auth, data flow & deployment architecture
│   ├── database.md               # PostgreSQL, schema, pgvector & Alembic guide
│   ├── ai-and-sarvam-integration.md  # Sarvam models, prompts, budgets, TTS/STT & caching
│   ├── voice-agent.md            # LiveKit Cloud worker, auth tokens & lifecycle
│   └── deployment.md             # Vercel, Supabase & LiveKit Cloud deployment guide
├── frontend/
│   ├── public/favicon.svg        # InkWhisper logo mark
│   ├── src/
│   │   ├── components/           # LandingPage, BookChatDrawer, VoiceModePanel, PodcastPlayer,
│   │   │                         # RecapAudioPlayer, BookCover, BrandMark, LanguageSelector, Icons
│   │   ├── pages/                # LibraryPage, ReaderPage, PdfReaderPage, PodcastStudioPage,
│   │   │                         # LoginPage, SignupPage
│   │   ├── services/             # books.ts, podcasts.ts, voice.ts, health.ts
│   │   └── App.tsx               # Client-side routes (/, /login, /signup, /reader/:id, /pdf/:id, /podcast/:id)
│   ├── .env.example
│   └── package.json
├── voice_agent/
│   ├── agent.py                  # LiveKit Agents worker (Saaras v4 + Companion LLM + Bulbul v4 Flash)
│   ├── Dockerfile                # Hardened python:3.12-slim non-root container
│   ├── .dockerignore             # Excludes .env, .venv, caches from remote build context
│   ├── .env.example
│   ├── livekit.toml              # LiveKit Cloud agent binding (project-specific)
│   └── requirements.txt
└── vercel.json                   # Vercel multi-service frontend + FastAPI backend config
```

## Local Development Setup

### Prerequisites

- **Python 3.12+**
- **Node.js 20+** and **npm** (tested on Node `v24.14.1`)
- **PostgreSQL** (local or Supabase Postgres)
- **Sarvam AI API key** (`SARVAM_API_KEY`)
- **Supabase project** (required for auth and cloud storage; optional locally with `AUTH_REQUIRED=false` and `STORAGE_BACKEND=local`)
- **LiveKit Cloud project** (required only for Live Voice Mode)

### 1. Clone the repository

```bash
git clone <your-repo-url>
cd InkWhisper
```

### 2. Backend (`http://localhost:8000`)

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Edit backend/.env with DATABASE_URL and SARVAM_API_KEY (plus Supabase/LiveKit vars as needed)
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --reload
```

Interactive OpenAPI docs are available at `http://localhost:8000/docs`.

### 3. Frontend (`http://localhost:5173`)

In a second terminal:

```bash
cd frontend
npm install
cp .env.example .env
# For separate local servers, set VITE_API_BASE_URL=http://localhost:8000
npm run dev
```

### 4. Voice agent worker (optional, for Live Voice Mode)

In a third terminal:

```bash
cd voice_agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Edit voice_agent/.env with LIVEKIT_*, SARVAM_API_KEY, and INKWHISPER_API_URL=http://localhost:8000
.venv/bin/python agent.py dev
```

> [!TIP]
> Restart Uvicorn after editing `backend/.env` — settings are cached via `lru_cache`, and `--reload` watches Python source files only.

## Environment Variables

Each service has its own `.env.example` with placeholders only. Never commit `.env` files or expose server secrets to `frontend/`.

- **Backend ([backend/.env.example](backend/.env.example))**: Database (`DATABASE_URL`), storage (`STORAGE_BACKEND`, `STORAGE_DIR`, `SUPABASE_*`), auth (`AUTH_REQUIRED`, `SUPABASE_JWT_SECRET`, `SUPABASE_JWT_AUDIENCE`), upload limits (`MAX_EPUB_SIZE_BYTES`, `MAX_PDF_SIZE_BYTES`, `MAX_PDF_PAGES`), Sarvam LLM & TTS (`SARVAM_*`, `RECAP_*`, `FULL_BOOK_*`, `CHAT_*`), completion gates (`BOOK_COMPLETION_THRESHOLD_PERCENT=98.0`, `PODCAST_COMPLETION_THRESHOLD_PERCENT=100.0`), and LiveKit voice token signing (`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVEKIT_AGENT_NAME`, `VOICE_SESSION_SIGNING_SECRET`, `VOICE_*`).
- **Frontend ([frontend/.env.example](frontend/.env.example))**: `VITE_API_BASE_URL` (empty on Vercel for same-origin `/api/v1`), `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`.
- **Voice Agent ([voice_agent/.env.example](voice_agent/.env.example))**: `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVEKIT_AGENT_NAME`, `SARVAM_API_KEY`, `SARVAM_STT_AUTO_DETECT`, `SARVAM_STT_MODE`, `INKWHISPER_API_URL`, `VOICE_TURN_TIMEOUT_SECONDS`, `LOG_LEVEL`. The worker requires **no** database URL, Supabase keys, or `VOICE_SESSION_SIGNING_SECRET`.

Full variable tables live in [docs/deployment.md](docs/deployment.md#environment-variables).

## Database Migrations

```bash
cd backend
.venv/bin/alembic current            # Check active revision
.venv/bin/alembic heads              # Latest revision: 0009_pdf_support
.venv/bin/alembic upgrade head       # Apply pending migrations
.venv/bin/alembic upgrade head --sql # Preview SQL offline
```

Revision chain: `0001_enable_pgvector` → `0002_create_books_table` → `0003_create_reading_progress_table` → `0004_create_chat_and_index_tables` → `0005_add_books_owner_id` → `0006_multilingual_companion` → `0007_podcast_studio` → `0008_podcast_draft_generation` → `0009_pdf_support`. See [docs/database.md](docs/database.md) for table schemas and constraints.

## Running Tests & Builds

```bash
# Backend pytest suite (19 test modules; mocked Sarvam, in-memory SQLite)
backend/.venv/bin/pytest backend/tests -q

# Frontend lint & production build
cd frontend && npm run lint && npm run build

# Voice agent syntax check
voice_agent/.venv/bin/python -m py_compile voice_agent/agent.py
```

## Deployment Overview

InkWhisper splits across three managed services:

1. **Vercel** ([vercel.json](vercel.json)): Serves the Vite SPA (`frontend/`) and FastAPI API (`backend/`, `app.main:app` under `/api/*`).
2. **Supabase**: Provides Auth, managed PostgreSQL, and private file Storage (`inkwhisper-books`).
3. **LiveKit Cloud** ([voice_agent/Dockerfile](voice_agent/Dockerfile)): Runs the Python `voice_agent/` worker separately from Vercel serverless (with `.dockerignore` excluding local secrets and `.venv`).

See [docs/deployment.md](docs/deployment.md) for step-by-step deployment commands, secret placement, and troubleshooting.

## Security & Privacy

- **Strict authentication**: Protected APIs verify Supabase JWTs (RS256/ES256 via JWKS or legacy HS256). `POST /api/v1/books/{book_id}/voice/token` always enforces strict JWT verification regardless of `AUTH_REQUIRED`.
- **Scoped voice tokens**: Short-lived HS256 voice-session tokens (`>= 32`-char secret) are bound to `(user_id, book_id, session_id, language, speaker)` and sent *only* inside LiveKit's `RoomAgentDispatch.metadata` — never to browser participant metadata or HTTP responses.
- **Per-user isolation**: Every book, progress, chat, recap, podcast, and voice-turn operation enforces `owner_id` ownership checks (HTTP `404` on mismatch).
- **Private media storage**: Books, covers, recap audio, podcast MP3 segments, and manifests are served only through short-lived signed URLs or authenticated streaming endpoints.
- **No raw mic recording**: Live Voice Mode streams audio in real time through LiveKit; raw audio recordings are not stored.
- **Secret redaction**: Logs and persisted errors omit API keys, tokens, prompts, and book contents.

## Known Limitations

- **Scanned / image-only PDFs**: No OCR is implemented; scanned PDFs open normally in the visual reader, while chat, recaps, Live Voice Mode, and Podcast Studio return a clear notice requiring extractable text.
- **Live Voice language coverage**: `livekit-plugins-sarvam==1.9.7` currently lacks static `bulbul:v4-flash` allowlist entries for `ml-IN` and `od-IN` (`ta-IN` and `te-IN` use compatible plugin overrides). All 11 languages work in text chat, recaps, and Podcast Studio.
- **No streaming LLM on voice turns yet**: Live Voice Mode currently calls the non-streaming internal `/voice/turn` endpoint and re-reads book bytes for unfinished boundary resolution (Phase 2 optimization targets).
- **No automatic podcast background worker**: Podcast job state and drafts persist in PostgreSQL across browser closes, but advancing requires the open Podcast Studio tab to invoke `POST .../advance`.
- **Playlist-based podcast playback**: Episodes play ordered private MP3 segments via a verified manifest rather than a single concatenated MP3 download (avoiding FFmpeg on serverless).
- **No frontend unit/E2E test runner**: Frontend verification currently covers ESLint and `tsc -b && vite build`.

## Future Improvements

*(Planned — not yet implemented)*

- SSE token streaming (`stream: true`) on `sarvam-105b` for lower time-to-first-audio in Live Voice Mode.
- Reading-boundary prefix caching to eliminate full-book storage reads on unfinished voice/chat turns.
- Vector embeddings / hybrid semantic retrieval using the `pgvector` extension enabled by migration `0001_enable_pgvector`.
- Expanded Live Voice speaker compatibility for `ml-IN` and `od-IN` as `livekit-plugins-sarvam` updates its allowlist.
- Optional background job runner for hands-off Podcast Studio generation.

## Detailed Documentation

- [docs/architecture.md](docs/architecture.md) — System architecture, data flows, auth, and deployment topology
- [docs/database.md](docs/database.md) — PostgreSQL setup, full schema, constraints, `pgvector`, and Alembic migrations
- [docs/ai-and-sarvam-integration.md](docs/ai-and-sarvam-integration.md) — Sarvam LLM, Bulbul TTS, Saaras STT, prompts, budgets, retries & caching
- [docs/voice-agent.md](docs/voice-agent.md) — LiveKit Cloud voice agent architecture, auth tokens, lifecycle & local dev
- [docs/deployment.md](docs/deployment.md) — Production deployment on Vercel, Supabase & LiveKit Cloud

## Acknowledgements

- [Sarvam AI](https://www.sarvam.ai/) for `sarvam-105b`, `bulbul:v4-flash`, and `saaras:v4`.
- [LiveKit](https://livekit.io/) for WebRTC infrastructure and the LiveKit Agents SDK.
- [Supabase](https://supabase.com/) for authentication, managed PostgreSQL, and private storage.
- [EPUB.js](https://github.com/futurepress/epub.js) and [Mozilla PDF.js](https://mozilla.github.io/pdf.js/) for browser-native book rendering.
