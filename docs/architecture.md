# InkWhisper System Architecture

InkWhisper is split into three deployable services backed by Supabase (Auth, PostgreSQL, Private Storage), Sarvam AI (LLM, TTS, realtime STT), and LiveKit Cloud (WebRTC transport and voice worker orchestration).

## High-Level System Architecture

```mermaid
flowchart TB
    subgraph Client["Browser Client (React 19 + Vite 8)"]
        UI["Pages: Landing · Library · Reader · PDF · Podcast Studio"]
        Drawer["BookChatDrawer & VoiceModePanel"]
        EPUB["EPUB.js Renderer"]
        PDFJS["Mozilla PDF.js Renderer"]
    end

    subgraph Edge["Vercel Multi-Service Deployment"]
        FE["Static SPA (frontend/)"]
        API["FastAPI Service (backend/app.main:app)\n/api/v1/*"]
    end

    subgraph Voice["LiveKit Cloud"]
        LKRoom["WebRTC Room & Explicit Agent Dispatch"]
        Worker["voice_agent/ (Python 3.12)\nLiveKit Agents 1.9.7"]
    end

    subgraph Data["Supabase"]
        Auth["Supabase Auth\n(Email / Google JWT)"]
        DB[("PostgreSQL\nSQLAlchemy + Alembic")]
        Store[("Private Storage Bucket\ninkwhisper-books")]
    end

    subgraph Sarvam["Sarvam AI"]
        LLM["sarvam-105b\nV2 Chat Completions"]
        TTS["bulbul:v4-flash\nREST TTS & Streaming TTS"]
        STT["saaras:v4\nRealtime Streaming STT"]
    end

    FE -.->|Serves SPA| Client
    UI --> EPUB
    UI --> PDFJS
    Client -->|Supabase Session JWT| Auth
    Client -->|REST + Bearer JWT| API
    API -.->|JWKS / HS256 Verify| Auth
    API --> DB
    API --> Store
    API -->|POST /v2/chat/completions| LLM
    API -->|POST /text-to-speech| TTS
    Store -.->|Short-lived Signed URLs| Client

    Drawer <-->|WebRTC Audio + Transcripts| LKRoom
    API -.->|Mints AccessToken +\nRoomAgentDispatch| LKRoom
    LKRoom <--> Worker
    Worker <-->|WebSocket Audio| STT
    Worker <-->|Streaming Audio| TTS
    Worker -->|HS256 Voice Session Token\nPOST /api/v1/books/:id/voice/turn| API
```

## Component Responsibilities

### Frontend (`frontend/`)
- **Routing** ([App.tsx](../frontend/src/App.tsx)):
  - `/` — `LibraryPage` (renders public `LandingPage` when signed out, personal library workspace when signed in).
  - `/login`, `/signup` — Supabase email/password and Google OAuth flows.
  - `/reader/:bookId` — `ReaderPage` (EPUB.js paginated reader with Paper/Night theme enforcement, Contents drawer, CFI tracking, and `BookChatDrawer`).
  - `/pdf/:bookId` — `PdfReaderPage` (PDF.js canvas + text-layer viewer preserving original document colors, page navigation, zoom, fit-to-width, and `BookChatDrawer`).
  - `/podcast/:bookId` — `PodcastStudioPage` (episode creation, resumable polling/advance loop, playlist playback via `PodcastPlayer`, and synchronized transcript).
- **API client**: [books.ts](../frontend/src/services/books.ts), [podcasts.ts](../frontend/src/services/podcasts.ts), and [voice.ts](../frontend/src/services/voice.ts) attach Supabase Bearer tokens via `authenticatedFetch()`.

### Backend API (`backend/`)
Mounted under `/api/v1` via [router.py](../backend/app/api/v1/router.py):

| Router | File | Responsibility |
| --- | --- | --- |
| Health & Languages | `endpoints/health.py` | `GET /health`, `GET /health/db`, `GET /languages` |
| Books, Progress & Recaps | `endpoints/books.py` | EPUB/PDF upload, validation, metadata/cover extraction, language edits, deletion, progress persistence, partial/full recaps, and WAV recap audio |
| Book Companion & Chat | `endpoints/chat.py` | Lazy chunk indexing, chat history, language preferences, and spoiler-safe `execute_book_chat_turn()` shared with Live Voice Mode |
| Podcast Studio | `endpoints/podcasts.py` | Options, episode history, idempotent creation (100% gate), DB-leased `advance` stepping, playback manifests, and authenticated local streaming |
| Live Voice | `endpoints/voice.py` | Strict-auth LiveKit token minting (`POST .../voice/token`) and internal voice-turn handler (`POST .../voice/turn`) |

### Shared Document Abstraction
[document_text.py](../backend/app/services/document_text.py) exposes one format-agnostic interface for both EPUB and PDF:
- `extract_document_indexed_chapters()` → ordered `IndexedChapter` list (`spine_index` or page index)
- `extract_document_full_text()` → `ExtractedFullBookText`
- `extract_document_text_up_to_location()` → spoiler-safe `ExtractedEpubText` prefix
- `resolve_document_reading_boundary()` → exact `ReadingBoundary` (`spine_index`, `char_offset`, `prefix_text`)

Because downstream retrieval, chat, recaps, Live Voice Mode, and Podcast Studio consume this abstraction, business logic is never duplicated per format.

## Authentication & Authorization Flow

- **Browser → FastAPI** ([auth.py](../backend/app/core/auth.py)):
  - Verifies Supabase Auth Bearer JWTs using asymmetric **RS256/ES256 via cached JWKS** (`{SUPABASE_URL}/auth/v1/.well-known/jwks.json`) or legacy **HS256** (`SUPABASE_JWT_SECRET`).
  - `require_auth_when_enabled` supports staged rollout (`AUTH_REQUIRED=true` in production).
  - `get_current_user` is strictly enforced on sensitive endpoints including `POST /api/v1/books` (upload) and `POST /api/v1/books/{book_id}/voice/token`.
- **Book ownership**: `_get_book_or_404()` checks `book.owner_id == current_user.user_id` and returns HTTP `404` on mismatch so resource existence is not leaked across accounts.
- **Voice Worker → FastAPI** ([voice_auth.py](../backend/app/core/voice_auth.py)):
  - Separate short-lived HS256 token (`iss="inkwhisper-api"`, `aud="inkwhisper-voice"`, `>= 32`-char `VOICE_SESSION_SIGNING_SECRET`), bound to `user_id`, `book_id`, `session_id`, `response_language`, and `speaker`.
  - Delivered exclusively inside LiveKit's `RoomAgentDispatch.metadata` — never returned to the browser or placed in participant metadata/attributes.
  - Every `POST .../voice/turn` verifies the token signature/claims, checks `claims.book_id == book_id`, and re-verifies `book.owner_id == claims.user_id` in PostgreSQL.

## Live Voice Conversation Flow

```mermaid
sequenceDiagram
    participant U as Reader (Browser)
    participant API as FastAPI Backend
    participant LK as LiveKit Cloud
    participant W as voice_agent Worker
    participant STT as Sarvam Saaras v4
    participant LLM as Sarvam 105B
    participant TTS as Sarvam Bulbul v4 Flash

    U->>API: PUT /progress (flush current CFI/page)
    U->>API: POST /books/{id}/voice/token (Supabase JWT)
    API->>API: Verify JWT, ownership, text status, saved progress
    API-->>U: LiveKit URL + short-lived room AccessToken
    Note over API,LK: Internal HS256 voice token placed ONLY<br/>inside RoomAgentDispatch.metadata
    U->>LK: Connect WebRTC room + enable mic
    LK->>W: Dispatch agent job with metadata
    U->>STT: Live audio stream (via LiveKit)
    STT-->>W: Fast partial/final transcript + server-side VAD
    W->>API: POST /books/{id}/voice/turn (HS256 voice token)
    API->>API: Re-check ownership, boundary, retrieval, safe history
    API->>LLM: generate_chat_answer(mode="voice")
    LLM-->>API: Concise spoken prose
    API->>API: Persist user+assistant ChatMessage (idempotent turn_id)
    API-->>W: spoken_text (Markdown stripped)
    W->>TTS: Synthesize reply (single consistent voice)
    TTS-->>U: Streamed audio playback (interruptible)
```

## Podcast Studio Generation Lifecycle

Because Vercel serverless functions have execution time limits, Podcast Studio uses bounded, lease-protected, database-persisted state transitions driven sequentially by `POST /api/v1/books/{book_id}/podcasts/{episode_id}/advance`:

```mermaid
stateDiagram-v2
    [*] --> queued: POST /podcasts (requires 100% progress)
    queued --> scripting: Acquire DB lease (locked_until)
    scripting --> scripting: Save brief & completed acts in draft_generation_json
    scripting --> synthesizing: Validate & atomically upsert podcast_segments
    synthesizing --> synthesizing: Bounded batch of cached MP3 segments/subchunks
    synthesizing --> finalizing: All segments ready
    finalizing --> ready: Verify MP3 frames & store podcast-episode-manifest-v1
    scripting --> failed: Controlled error (preserves draft & prior valid script)
    synthesizing --> failed: Segment error (preserves ready segments)
    finalizing --> failed: Manifest error (preserves ready segments)
    failed --> scripting: Retry (resumes draft)
    failed --> synthesizing: Retry (skips ready segments)
    failed --> finalizing: Retry (re-runs manifest only)
    ready --> [*]
```

## Storage Architecture

[storage.py](../backend/app/services/storage.py) defines two interchangeable backends selected by `STORAGE_BACKEND`:
- **`supabase` (production)**: Private bucket (`SUPABASE_STORAGE_BUCKET`). Assets (books, covers, cached recap audio, podcast MP3 parts, and episode manifests) are never public; covers and audio are served via short-lived signed URLs (`SUPABASE_SIGNED_URL_EXPIRES_SECONDS=900`).
- **`local` (development & tests)**: Stores objects under `backend/storage/` with POSIX path-containment validation against traversal, served via authenticated FastAPI streaming routes.

## Deployment Topology

- **Vercel** ([vercel.json](../vercel.json)): Builds and routes both `frontend/` (static Vite SPA with client-route rewrites) and `backend/` (FastAPI serverless entrypoint `app.main:app` under `/api/*`).
- **LiveKit Cloud** ([voice_agent/Dockerfile](../voice_agent/Dockerfile)): Runs the persistent Python voice worker container separately because serverless functions cannot hold long-lived WebRTC sessions.
- **Supabase**: Provides Auth, managed PostgreSQL, and private object storage.
