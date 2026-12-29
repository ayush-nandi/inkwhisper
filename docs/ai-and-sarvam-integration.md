# AI & Sarvam Integration Guide

InkWhisper uses **three Sarvam AI products** for all language and speech intelligence. LiveKit handles WebRTC media transport and agent orchestration; Sarvam provides LLM generation, text-to-speech, and realtime speech recognition.

## Verified Sarvam Products & Model IDs

| Product | Exact Model ID | Endpoint / SDK | Source File | Responsibility |
| --- | --- | --- | --- | --- |
| **Sarvam LLM** | `sarvam-105b` | `POST https://api.sarvam.ai/v2/chat/completions` | [sarvam.py](../backend/app/services/sarvam.py) | Grounded Book Companion chat, passage help, Live Voice spoken replies, partial recaps, full-book recaps, and Podcast Studio scripts |
| **Sarvam Bulbul TTS** | `bulbul:v4-flash` | `POST https://api.sarvam.ai/text-to-speech` & `livekit.plugins.sarvam.TTS` | [sarvam_tts.py](../backend/app/services/sarvam_tts.py), [agent.py](../voice_agent/agent.py) | WAV voice recaps, native MP3 Podcast Studio episodes, and realtime spoken replies in Live Voice Mode |
| **Sarvam Saaras STT** | `saaras:v4` | WebSocket (`wss://api.sarvam.ai/speech-to-text-realtime/ws`) via `livekit.plugins.sarvam.STTRealtime` | [agent.py](../voice_agent/agent.py) | Hands-free Live Voice Mode speech recognition with `stream_type="fast"` and server-side VAD |

> [!NOTE]
> `sarvam-105b` is invoked with `temperature=0.2` and `reasoning_effort="none"` so replies stay grounded, predictable, and low-latency. Live Voice Mode uses `VOICE_CHAT_MAX_TOKENS=450` and a spoken-prose prompt appendix (no Markdown symbols).

## AI Processing Pipelines

```mermaid
flowchart LR
    Doc["EPUB / PDF Bytes"] --> Adapter["document_text.py"]
    Adapter -->|Unfinished book| Boundary["ReadingBoundary\n(CFI or PDF page)"]
    Adapter -->|Completed book| Full["ExtractedFullBookText"]

    Boundary --> Ret["retrieval.py\nPre-ranking hard slice\nBM25-style IDF"]
    Boundary --> RecapP["Partial Recap\n(ordered chunks)"]
    Ret --> LLMChat["Sarvam sarvam-105b\nChat / Voice / Passage"]
    RecapP --> LLMRecap["Sarvam sarvam-105b\nRecap synthesis"]
    Full --> FullRecap["Sarvam sarvam-105b\nStructured JSON Full Recap"]
    Full --> PodScript["podcast_script.py\nBrief -> Outline -> Act-by-Act"]

    LLMRecap --> TTSWav["Bulbul v4 Flash (WAV)"]
    FullRecap --> TTSWav
    PodScript --> TTSMp3["Bulbul v4 Flash (MP3)\nDual Host Voices"]
    LLMChat -->|mode=voice| TTSRT["Bulbul v4 Flash (Realtime)"]
```

### 1. Book Companion Chat & Spoiler Safety
Implemented in [chat.py](../backend/app/api/v1/endpoints/chat.py) (`execute_book_chat_turn`) and [retrieval.py](../backend/app/services/retrieval.py):
- **Pre-ranking boundary enforcement**: For unfinished books (`progress_percent < 98.0`), chunks with `spine_index > boundary.spine_index` are dropped before scoring. A partially read chunk on the current chapter/page is sliced strictly from `boundary.prefix_text` so zero unread characters enter ranking or prompts.
- **Boundary-safe history**: `_load_safe_history_for_context()` filters out persisted messages created at later reading positions or after completion so flipping backward never leaks spoilers through prior chat turns.
- **Strict grounding prompts**: System prompts (`CHAT_SPOILER_SAFE_SYSTEM_PROMPT` / `CHAT_FULL_BOOK_SYSTEM_PROMPT`) treat `<book_passages>`, `<conversation_history>`, and `<reader_question>` strictly as data, forbid outside knowledge about recognized books, and prohibit inventing quotes, chapter numbers, or page numbers.
- **Passage help (`Ask InkWhisper`)**: Supports `explain`, `translate`, `clarify`, and `custom` prompts over selected EPUB or PDF text while respecting the same reading boundary.
- **Voice mode adaptation**: Setting `mode="voice"` appends `CHAT_VOICE_SPOKEN_STYLE_APPENDIX` (2–4 concise natural spoken sentences, no Markdown bullets/headings/asterisks) and `to_spoken_text()` strips stray formatting symbols before TTS synthesis. Text chat (`mode="text"`) is unaffected.

### 2. Recap Generation (`Recap so far` & `Full-book recap`)
- **Partial recap (`POST /api/v1/books/{book_id}/recap`)**: Extracts text strictly up to the saved CFI/page, splits into ordered chunks (`RECAP_CHUNK_CHAR_LIMIT=12000`, `RECAP_MAX_CHUNKS=20`), summarizes in reading order, hierarchically condenses when needed, and synthesizes a concise 2–4 paragraph recap.
- **Full-book recap (`POST /api/v1/books/{book_id}/recap/full`)**: Unlocked at `BOOK_COMPLETION_THRESHOLD_PERCENT=98.0`. Uses bounded parallel chunk summarization (`RECAP_LLM_MAX_CONCURRENCY=3`, `FULL_BOOK_MAX_CHUNKS=80`) and requests structured JSON (`overall_story`, `major_events`, `character_development`, `themes`, `ending`) with a plain-prose fallback if JSON parsing fails.
- **Voice recaps (`POST .../recap/audio` & `POST .../recap/full/audio`)**: Splits narration at paragraph/sentence boundaries (including Indic danda `।` and `॥`), caps each call at `SARVAM_TTS_MAX_CHARS_PER_CHUNK=2400` (below Sarvam's 2,500 REST limit), synthesizes WAV chunks via `bulbul:v4-flash`, concatenates PCM frames cleanly in Python's `wave` module, and caches full-book audio keyed by content hash, language, and speaker.

### 3. Podcast Studio Script Engine (`podcast_script.py`)
Redesigned around **budget-first, act-by-act generation** rather than post-hoc full-script shortening:

| Preset | Target Duration | Acts | Act Weights | Guard Ratio (min–max min) | `en-IN` bounds (820 cpm*) | `bn-IN` bounds (610 cpm*) |
| --- | --- | --- | --- | --- | --- | --- |
| `short` | `5–8 min` | 2 | `(1.0, 1.0)` | `3.5–10.0 min` | `2,870–8,200` chars | `2,135–6,100` chars |
| `medium` | `10–15 min` | 3 | `(0.95, 1.1, 0.95)` | `7.5–18.0 min` | `6,150–14,760` chars | `4,575–10,980` chars |
| `long` | `20–30 min` | 5 | `(0.9, 1.0, 1.05, 1.1, 0.95)` | `15.0–35.0 min` | `12,300–28,700` chars | `9,150–21,350` chars |

*\*Provisional baseline chars/min per language, optionally refined by `calibrate_chars_per_minute()` from completed `ready` episodes matching `(language_code, host_pair_key)`.*

- **Pipeline stages**:
  1. `assert_podcast_eligible()` enforces exact **100%** completion (`PODCAST_COMPLETION_THRESHOLD_PERCENT=100.0`) and ownership.
  2. `generate_book_brief()` summarizes ordered chunks into a grounded brief cached under `notes_cache_key` (`brief-v2:<sha256>`) inside `draft_generation_json`.
  3. `generate_episode_outline()` validates title/description/act count/summary limits **up front before spending dialogue tokens**. Each act includes `objective`, `key_elements`, `depth`, `target_chars_min/max`, and `target_turns_min/max`.
  4. `_generate_act_with_budget_guard()` generates one act at a time with `previous_act_summary` and the last 2 turns for continuity, immediately checkpointing each valid act to PostgreSQL.
  5. **JSON classification & full-payload repair**: `classify_json_response()` distinguishes `valid`, `fenced`, `wrapped`, `repairable_syntax`, `truncated`, `malformed`, and `empty`. Syntax-only repair sends up to `12,000` chars (preserving Bengali/Indic Unicode). Truncation escalates `max_tokens`.
  6. **Evidence-based bounded reduction**: If total episode length misses bounds, `_tighten_act_once()` edits one target act at a time (up to `MAX_LENGTH_CORRECTION_ATTEMPTS=2`), rejects invalid/single-host/non-improving candidates, accepts helpful partial reductions, and recalculates remaining budget.
- **Audio synthesis & assembly** ([podcast_audio.py](../backend/app/services/podcast_audio.py), [podcast_assembly.py](../backend/app/services/podcast_assembly.py)): Synthesizes each dialogue turn into native MP3 via `bulbul:v4-flash` with deterministic SHA-256 cache keys, splits oversized turns cleanly at sentence boundaries without losing speaker identity, verifies MPEG frames, and writes a private `podcast-episode-manifest-v1` JSON playlist (no FFmpeg required).

## Multilingual Handling

Centralized in [languages.py](../backend/app/core/languages.py):
- **11 languages**: `en-IN`, `hi-IN`, `bn-IN`, `gu-IN`, `kn-IN`, `ml-IN`, `mr-IN`, `od-IN`, `pa-IN`, `ta-IN`, `te-IN`.
- **Detection**: Combines EPUB/PDF metadata with Unicode script blocks (plus Hindi vs. Marathi lexical markers inside Devanagari text).
- **Decoupled preferences**: `books.language` (original book language, editable) and `chat_conversations.response_language` (AI reply language) are independent.
- **Odia speaker mapping**: API `language_code` is `od-IN`; Bulbul v4 Flash speaker IDs use the `or` tag (`debasish_or_narration`, `barsha_or_stories`), validated automatically by `validate_tts_speaker_for_language()`.
- **Overrides**: Optional `SARVAM_TTS_SPEAKER_OVERRIDES` JSON map validated against the target language tag.

## Error Handling, Retries & Caching

- Both `SarvamClient` and `SarvamTtsClient` retry transient HTTP statuses (`429`, `502`, `503`, `504`) and network timeouts up to `SARVAM_MAX_RETRIES=2` with exponential backoff (`SARVAM_RETRY_BACKOFF_SECONDS=0.75`, honoring `Retry-After` capped at `5.0s`).
- Errors map cleanly to HTTP `429` (rate limit), `502` (upstream failure), `503` (missing key), `504` (timeout), and `422` (validation / no extractable text / invalid CFI).
- **Caching**: Full-book recap audio is cached by content/language/speaker hash; podcast scripting drafts persist in `draft_generation_json`; podcast MP3 segments and subchunks are cached privately under deterministic keys so retries skip completed units.
- **Live Voice plugin limitation**: `livekit-plugins-sarvam==1.9.7` currently lacks static `bulbul:v4-flash` allowlist entries for `ml-IN` and `od-IN` (`ta-IN`/`te-IN` use compatible plugin overrides in `voice_agent/agent.py`).
- **Non-streaming voice turns**: Live Voice Mode currently uses non-streaming JSON responses on `/v2/chat/completions`; SSE streaming (`stream: true`) is planned for Phase 2.
