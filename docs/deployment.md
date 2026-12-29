# InkWhisper Deployment Guide

InkWhisper deploys across three managed services: **Vercel** (frontend + FastAPI backend), **Supabase** (Auth, PostgreSQL, private Storage), and **LiveKit Cloud** (Python voice agent worker).

## Deployment Order

1. **Supabase**: Provision project, PostgreSQL database, Auth providers (Email + optional Google), and private Storage bucket (`inkwhisper-books`). Run Alembic migrations (`upgrade head`).
2. **Vercel** (`frontend/` + `backend/`): Configure env vars and deploy using [vercel.json](../vercel.json). Confirm `/api/v1/health/db` returns `200`.
3. **LiveKit Cloud** (`voice_agent/`): Deploy the Python voice worker with `INKWHISPER_API_URL` pointing to your deployed **HTTPS** Vercel origin (no trailing `/api/v1`).

## Environment Variables

### Backend (Vercel Service: `backend`)

| Variable | Required | Default | Notes |
| --- | --- | --- | --- |
| `DATABASE_URL` | Yes | — | Supabase PostgreSQL SQLAlchemy URL (`postgresql+psycopg://...`) |
| `AUTH_REQUIRED` | Yes (prod) | `false` | Set `true` in production |
| `SUPABASE_URL` | Yes | `""` | `https://<project-ref>.supabase.co` (also drives JWKS verification) |
| `SUPABASE_SECRET_KEY` | Yes | `""` | Server-side secret key (`sb_secret_...` or legacy `service_role`) |
| `SUPABASE_STORAGE_BUCKET` | Yes | `inkwhisper-books` | Private bucket name |
| `STORAGE_BACKEND` | Yes (prod) | `local` | Set `supabase` in production |
| `SUPABASE_STORAGE_TIMEOUT_SECONDS` | No | `30` | HTTP timeout for Storage API |
| `SUPABASE_SIGNED_URL_EXPIRES_SECONDS` | No | `900` | Signed URL TTL in seconds |
| `SUPABASE_JWT_SECRET` | Legacy only | `""` | Only for legacy HS256 Supabase JWTs; RS256/ES256 use JWKS automatically |
| `SUPABASE_JWT_AUDIENCE` | No | `authenticated` | Expected JWT `aud` claim |
| `CORS_ORIGINS` | No | localhost defaults | JSON list or comma-separated allowed origins |
| `MAX_EPUB_SIZE_BYTES` | No | `52428800` | 50 MiB EPUB upload limit |
| `MAX_PDF_SIZE_BYTES` | No | `52428800` | 50 MiB PDF upload limit |
| `MAX_PDF_PAGES` | No | `1200` | Max PDF pages |
| `SARVAM_API_KEY` | Yes | — | Sarvam AI subscription key |
| `SARVAM_MODEL` | No | `sarvam-105b` | Chat, recap, and podcast script model |
| `SARVAM_API_URL` | No | `https://api.sarvam.ai/v2/chat/completions` | Sarvam V2 Chat Completions URL |
| `SARVAM_TIMEOUT_SECONDS` | No | `30` | Per-request LLM timeout |
| `SARVAM_MAX_TOKENS` | No | `4096` | Max output tokens (recaps/podcasts) |
| `SARVAM_CHUNK_MAX_TOKENS` | No | `4096` | Max output tokens (chunk summaries) |
| `SARVAM_MAX_RETRIES` | No | `2` | Retries on transient errors |
| `SARVAM_RETRY_BACKOFF_SECONDS` | No | `0.75` | Base exponential backoff |
| `RECAP_CHUNK_CHAR_LIMIT` | No | `12000` | Chunk size for ordered summarization |
| `RECAP_MAX_CHUNKS` | No | `20` | Partial recap chunk cap |
| `RECAP_LLM_MAX_CONCURRENCY` | No | `3` | Parallel chunk summarization limit |
| `FULL_BOOK_MAX_CHUNKS` | No | `80` | Full-book recap & podcast brief chunk cap |
| `FULL_BOOK_RECAP_PROMPT_VERSION` | No | `full-book-v1` | Cache version tag |
| `BOOK_COMPLETION_THRESHOLD_PERCENT` | No | `98.0` | Unlocks full-book recaps & chat |
| `PODCAST_COMPLETION_THRESHOLD_PERCENT` | No | `100.0` | Unlocks Podcast Studio |
| `SARVAM_TTS_API_URL` | No | `https://api.sarvam.ai/text-to-speech` | Bulbul REST endpoint |
| `SARVAM_TTS_MODEL` | No | `bulbul:v4-flash` | TTS model |
| `SARVAM_TTS_SPEAKER` | No | `shubh_en_audiobook` | Default English speaker |
| `SARVAM_TTS_SPEAKER_OVERRIDES` | No | `{}` | Optional validated JSON map `{ "bn-IN": "..." }` |
| `SARVAM_TTS_LANGUAGE_CODE` | No | `en-IN` | Fallback TTS language |
| `SARVAM_TTS_OUTPUT_FORMAT` | No | `wav` | Default recap codec (podcasts request `mp3`) |
| `SARVAM_TTS_TIMEOUT_SECONDS` | No | `45` | Per-chunk TTS timeout |
| `SARVAM_TTS_MAX_CHARS_PER_CHUNK` | No | `2400` | Hard capped at `2500` |
| `SARVAM_TTS_MAX_CHUNKS` | No | `8` | Recap audio chunk cap |
| `SARVAM_TTS_MAX_CONCURRENCY` | No | `3` | Parallel WAV recap workers |
| `CHAT_CHUNK_TARGET_CHARS` | No | `1000` | Retrieval chunk target size |
| `CHAT_CHUNK_MAX_CHARS` | No | `1400` | Retrieval chunk hard max |
| `CHAT_MAX_PASSAGES` | No | `6` | Max passages per chat turn |
| `CHAT_MAX_CONTEXT_CHARS` | No | `14000` | Max excerpt chars sent to prompt |
| `CHAT_MAX_HISTORY_MESSAGES` | No | `8` | Safe history turns included |
| `CHAT_MAX_QUESTION_CHARS` | No | `2000` | Max text-chat question length |
| `CHAT_MAX_TOKENS` | No | `2048` | Max text-chat output tokens |
| `LIVEKIT_URL` | For Voice | — | `wss://<project>.livekit.cloud` |
| `LIVEKIT_API_KEY` | For Voice | — | LiveKit project API key |
| `LIVEKIT_API_SECRET` | For Voice | — | LiveKit project API secret |
| `LIVEKIT_AGENT_NAME` | No | `inkwhisper-companion` | Must match worker `LIVEKIT_AGENT_NAME` |
| `VOICE_SESSION_SIGNING_SECRET` | For Voice | — | Random `>= 32`-char secret (**backend only**) |
| `VOICE_SESSION_TTL_SECONDS` | No | `1800` | Hard session max duration (30 min) |
| `VOICE_TOKEN_TTL_SECONDS` | No | `600` | LiveKit browser join token TTL (10 min) |
| `VOICE_IDLE_TIMEOUT_SECONDS` | No | `180` | Idle disconnect timeout (3 min) |
| `VOICE_CHAT_MAX_TOKENS` | No | `450` | Spoken reply token cap |
| `VOICE_TURN_MAX_CHARS` | No | `1500` | Max finalized utterance length |

### Frontend (Vercel Service: `frontend`)

| Variable | Required | Default | Notes |
| --- | --- | --- | --- |
| `VITE_API_BASE_URL` | No (leave empty on Vercel) | `""` | Empty uses same-origin `/api/v1` rewrites; set `http://localhost:8000` only for split local dev |
| `VITE_SUPABASE_URL` | Yes | `""` | Public Supabase project URL |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | Yes | `""` | Frontend-safe publishable/anon key (**never** service-role/secret keys) |

### Voice Agent (LiveKit Cloud Secrets)

| Variable | Required | Default | Notes |
| --- | --- | --- | --- |
| `SARVAM_API_KEY` | Yes | — | For `saaras:v4` STT and `bulbul:v4-flash` TTS |
| `INKWHISPER_API_URL` | Yes | — | Deployed HTTPS Vercel origin (e.g., `https://<domain>`, **no** `/api/v1` suffix) |
| `LIVEKIT_AGENT_NAME` | No | `inkwhisper-companion` | Must match backend `LIVEKIT_AGENT_NAME` |
| `LIVEKIT_URL` / `LIVEKIT_API_KEY` / `LIVEKIT_API_SECRET` | Cloud-managed or explicit | — | Supply if not auto-injected by LiveKit Cloud |
| `SARVAM_STT_AUTO_DETECT` | No | `false` | `"true"` enables Saaras V4 auto-detect / code-mixing |
| `SARVAM_STT_MODE` | No | `transcribe` | Saaras V4 mode |
| `VOICE_TURN_TIMEOUT_SECONDS` | No | `40` | HTTP timeout for calls to FastAPI `/voice/turn` |
| `LOG_LEVEL` | No | `INFO` | Worker log level |

> [!IMPORTANT]
> Never pass `voice_agent/.env` directly as `--secrets-file` when deploying to LiveKit Cloud if it contains `INKWHISPER_API_URL=http://localhost:8000`. Always inject the deployed HTTPS backend URL via `--secrets`.

## Vercel Configuration

[vercel.json](../vercel.json) defines two services:
- `backend` (`root: "backend"`, `framework: "fastapi"`, `entrypoint: "app.main:app"`) mounted on `/api/(.*)`.
- `frontend` (`root: "frontend"`, `framework: "vite"`) serving all other paths with SPA fallback rewrites.

Before deploying releases containing schema changes, apply migrations against Supabase Postgres:

```bash
cd backend
DATABASE_URL="<PROD_POSTGRES_URL>" .venv/bin/alembic upgrade head
```

## LiveKit Cloud Voice Agent

First-time creation (writes `voice_agent/livekit.toml`, binding the directory to one agent ID):

```bash
lk cloud auth
cd voice_agent
lk agent create \
  --region <REGION_CODE> \
  --secrets SARVAM_API_KEY=<SARVAM_API_KEY> \
  --secrets INKWHISPER_API_URL=https://<YOUR_VERCEL_DOMAIN> \
  --secrets LIVEKIT_AGENT_NAME=inkwhisper-companion \
  --secrets SARVAM_STT_AUTO_DETECT=false \
  --secrets SARVAM_STT_MODE=transcribe \
  --secrets VOICE_TURN_TIMEOUT_SECONDS=40 \
  --secrets LOG_LEVEL=INFO
```

Subsequent deploys (uses existing `voice_agent/livekit.toml`):

```bash
cd voice_agent
lk agent deploy
lk agent status
lk agent logs
```

> [!TIP]
> [`voice_agent/.dockerignore`](../voice_agent/.dockerignore) excludes `.env`, `.env.*` (except `.env.example`), `.venv/`, and caches so local secrets are never uploaded during remote container builds.

## Troubleshooting

| Symptom | Likely Cause | Fix |
| --- | --- | --- |
| `POST /voice/token` returns `503` | Missing `LIVEKIT_*` or `VOICE_SESSION_SIGNING_SECRET` (`< 32` chars) on backend | Set all 4 vars in Vercel backend env vars and redeploy |
| `POST /voice/token` returns `409` | Book has no saved `ReadingProgress` yet | Open the book once so progress flushes before starting Live Voice |
| `POST /voice/token` returns `422` on PDF | Scanned/image-only PDF (`extraction_status="no_text"`) | Expected — OCR is not implemented yet |
| Worker connects but never joins room | `LIVEKIT_AGENT_NAME` mismatch between backend and worker | Ensure both are `inkwhisper-companion` |
| Worker fails with `No compatible Bulbul v4 Flash speaker` | Session language is `ml-IN` or `od-IN` | Known `livekit-plugins-sarvam==1.9.7` allowlist limitation |
| Voice turns fail with timeout / connection refused | `INKWHISPER_API_URL` still points to `localhost` or includes `/api/v1` | Set to `https://<your-vercel-domain>` (no trailing `/api/v1`) |
| `GET /api/v1/health/db` returns `503` | Wrong `DATABASE_URL` or unreachable Postgres | Check Supabase connection string and pooler/IP settings |
| Podcasts stay stuck after browser closes | No automatic background worker | Reopen `/podcast/:bookId` — persisted state resumes from the last completed step |

## Production Security Checklist

- `AUTH_REQUIRED=true` in Vercel backend env vars.
- `STORAGE_BACKEND=supabase` with a **private** bucket (no public bucket read policies).
- `VOICE_SESSION_SIGNING_SECRET` is a strong random string (`>= 32` chars) stored **only** in the backend.
- `SARVAM_API_KEY`, `SUPABASE_SECRET_KEY`, `DATABASE_URL`, and `LIVEKIT_API_SECRET` never appear in `frontend/` env vars or Git history.
- Keep `voice_agent/.dockerignore` intact before running `lk agent deploy`.
