# InkWhisper Live Voice Agent

InkWhisper's hands-free **Live Voice Mode** runs as an isolated Python 3.12 **LiveKit Agents** worker in [`voice_agent/`](../voice_agent/) deployed separately from Vercel serverless.

## Architecture & Responsibility Split

- **LiveKit Cloud**: WebRTC media transport, room lifecycle, explicit agent dispatch (`inkwhisper-companion`), barge-in interruption handling, live transcription transport, and worker container hosting.
- **Sarvam AI**:
  - `saaras:v4` realtime STT (`sarvam.STTRealtime`, `stream_type="fast"`, server-side VAD via `vad=None`, `turn_detection="stt"`).
  - `sarvam-105b` authoritative Book Companion replies (called through FastAPI — **never** replaced with a generic conversational model).
  - `bulbul:v4-flash` realtime TTS (`sarvam.TTS`, single consistent voice per session).
- **FastAPI Backend**: Ownership verification, spoiler boundary enforcement, retrieval, language/speaker resolution, history persistence, and voice-session token minting.

The worker holds **zero database credentials**, **zero Supabase keys**, and **no `VOICE_SESSION_SIGNING_SECRET`**.

## End-to-End Turn Lifecycle

```mermaid
sequenceDiagram
    participant B as Browser (VoiceModePanel)
    participant API as FastAPI (/api/v1)
    participant LK as LiveKit Cloud
    participant A as voice_agent/agent.py
    participant S as Sarvam (Saaras v4 / Bulbul v4 Flash)

    B->>API: PUT /books/{id}/progress
    B->>API: POST /books/{id}/voice/token (Supabase Bearer JWT)
    API->>API: Verify JWT, ownership, text status & progress
    API-->>B: livekit_url + room AccessToken (no internal token!)
    B->>LK: room.connect() + setMicrophoneEnabled(true)
    LK->>A: Dispatch job with RoomAgentDispatch.metadata
    A->>A: Validate metadata & resolve plugin-compatible speaker
    A->>S: Open Saaras v4 STTRealtime + Bulbul v4 Flash TTS
    B->>S: Live speech (via LiveKit WebRTC)
    S-->>A: Partial/final transcript + end-of-turn
    A->>API: POST /books/{id}/voice/turn (HS256 voice token, turn_id)
    API->>API: Re-check book ownership & run execute_book_chat_turn(mode="voice")
    API-->>A: spoken_text (Markdown stripped)
    A->>S: Synthesize reply
    S-->>B: Streamed audio (barge-in cancels active LLM turn)
    B->>API: GET /books/{id}/chat/history (sync final turn into drawer)
```

## Authentication & Security Model

Implemented across [voice_auth.py](../backend/app/core/voice_auth.py) and [voice.py](../backend/app/api/v1/endpoints/voice.py):

1. **Strict user authentication**: `POST /api/v1/books/{book_id}/voice/token` always uses `get_current_user()` (rejects unauthenticated requests with `401` even if `AUTH_REQUIRED=false`).
2. **Server-side checks**: Verifies book ownership (`404`), rejects scanned/image-only PDFs (`422`), requires persisted `ReadingProgress` (`409`), and resolves `response_language` + single-voice `speaker` strictly server-side (ignoring client-supplied overrides).
3. **Scoped internal voice token**: Mints a short-lived HS256 JWT (`iss="inkwhisper-api"`, `aud="inkwhisper-voice"`, `sub=user_id`, `book_id`, `sid=session_id`, `lang`, `speaker`, `iat`, `exp`) using `VOICE_SESSION_SIGNING_SECRET` (`>= 32` chars per RFC 7518).
4. **Isolation from browser**: The internal token is placed **only** inside `RoomAgentDispatch.metadata`. Browser `AccessToken` grants set `can_update_own_metadata=False` and `max_participants=2`.
5. **Turn re-authorization & idempotency**: `POST /api/v1/books/{book_id}/voice/turn` verifies the HS256 token, checks `claims.book_id == book_id` (`403`), re-checks `book.owner_id == claims.user_id` in PostgreSQL (`404`), and deduplicates retries via `(voice_session_id, turn_id)` in `chat_messages.metadata_json`.
6. **Hard limits & privacy**: Enforces `VOICE_SESSION_TTL_SECONDS` (`1800s` default) and `VOICE_IDLE_TIMEOUT_SECONDS` (`180s` default). Early disconnects during `session.start()` and idle-timeout disconnect tasks are handled cleanly in `finally:`. Raw microphone audio is never recorded.

## Custom Companion LLM Adapter

`InkWhisperCompanionLLM` in [agent.py](../voice_agent/agent.py) subclasses `livekit.agents.llm.LLM` and `_InkWhisperCompanionStream` subclasses `llm.LLMStream`:
- Extracts the latest `user` `ChatMessage` (`item.id` as idempotent `turn_id`, `item.text_content` as `question`).
- Calls `{INKWHISPER_API_URL}/api/v1/books/{book_id}/voice/turn` with `httpx.AsyncClient`.
- Handles `asyncio.CancelledError` cleanly on barge-in interruption so active requests cancel without logging secrets or book text.
- Emits the returned `spoken_text` into LiveKit's TTS pipeline (structured for a drop-in SSE streaming upgrade in Phase 2).

## Local Development

```bash
cd voice_agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Set in `voice_agent/.env`:
- `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` (matching `backend/.env`)
- `LIVEKIT_AGENT_NAME="inkwhisper-companion"`
- `SARVAM_API_KEY`
- `INKWHISPER_API_URL="http://localhost:8000"`

Start alongside backend and frontend:

```bash
.venv/bin/python agent.py dev
```

For production-mode drain testing locally:

```bash
.venv/bin/python agent.py start
```

## Production Container & Deployment

- [Dockerfile](../voice_agent/Dockerfile): `python:3.12-slim`, `PYTHONUNBUFFERED=1`, `PYTHONDONTWRITEBYTECODE=1`, non-root `appuser`, pinned `requirements.txt`, JSON-form `CMD ["python", "agent.py", "start"]` (ensures `SIGTERM` reaches Python for graceful shutdown).
- [.dockerignore](../voice_agent/.dockerignore): Excludes `.env`, `.env.*` (keeping `!.env.example`), `.venv/`, caches, and `README.md` from remote build context uploads.
- `voice_agent/livekit.toml`: Binds this directory to the deployed LiveKit Cloud agent (git-tracked config with project subdomain and agent ID — keep subsequent updates on `lk agent deploy`).

See [docs/deployment.md](deployment.md#livekit-cloud-voice-agent) for exact deployment commands and secrets.

## Known Limitations

- **Plugin speaker allowlist (`livekit-plugins-sarvam==1.9.7`)**:
  - `en-IN`, `hi-IN`, `bn-IN`, `gu-IN`, `kn-IN`, `mr-IN`, `pa-IN` use InkWhisper's primary speakers directly.
  - `ta-IN` (`meenakshi_ta_narration`) and `te-IN` (`lavanya_te_narration`) are automatically remapped via `PLUGIN_SPEAKER_COMPAT_OVERRIDES` to `gokul_ta_narration` and `kavitha_te_narration`.
  - **`ml-IN` and `od-IN` have no entries in `livekit-plugins-sarvam==1.9.7`'s static allowlist** and currently raise a clear `RuntimeError` until a newer plugin release adds them.
- **Non-streaming backend turn**: Phase 1 returns a single JSON `spoken_text` per utterance rather than SSE streaming chunks.
- **Per-turn boundary download**: Unfinished EPUB/PDF voice turns currently fetch the book file to resolve exact spoiler boundaries (caching planned for Phase 2).
- **No Redis active-session lock**: Duplicate starts are prevented client-side (`connectingRef`), by LiveKit `max_participants=2`, and server-side on turns via `(voice_session_id, turn_id)` idempotency.
