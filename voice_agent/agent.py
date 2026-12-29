"""InkWhisper Live Voice Mode — isolated LiveKit Agents worker.

Uses:
- Sarvam Saaras V4 realtime STT (`sarvam.STTRealtime`, server-side VAD)
- InkWhisper Book Companion via authenticated internal HTTP endpoint
  (`POST /api/v1/books/{book_id}/voice/turn`) — NEVER replaces Book Companion
  with a generic conversation model
- Sarvam Bulbul V4 Flash TTS (`sarvam.TTS`, single consistent voice per session)

Security:
- Reads trusted session context strictly from `ctx.job.metadata` (server-issued
  via `RoomAgentDispatch`), never from browser participant metadata.
- Uses the scoped short-lived HS256 `voice_session_token`; holds ZERO database
  credentials or Supabase keys.
- Never logs API keys, session tokens, or book text.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass

import httpx
from dotenv import load_dotenv
from livekit.agents import (
    Agent,
    AgentSession,
    APIConnectionError,
    APIConnectOptions,
    APIStatusError,
    JobContext,
    WorkerOptions,
    cli,
    llm,
)
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
from livekit.plugins import sarvam
from livekit.plugins.sarvam.tts import validate_model_speaker_compatibility

load_dotenv()

logger = logging.getLogger("inkwhisper.voice_agent")
if not logger.handlers:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

# Compatibility overrides solely for livekit-plugins-sarvam==1.9.7 static allowlist.
# Does NOT modify backend/app/core/languages.py or Podcast Studio voices.
PLUGIN_SPEAKER_COMPAT_OVERRIDES: dict[str, str] = {
    "ta-IN": "gokul_ta_narration",     # meenakshi_ta_narration absent in plugin 1.9.7
    "te-IN": "kavitha_te_narration",   # lavanya_te_narration absent in plugin 1.9.7
}

VOICE_TURN_TIMEOUT_SECONDS = float(os.getenv("VOICE_TURN_TIMEOUT_SECONDS", "40"))
DEFAULT_STT_MODE = os.getenv("SARVAM_STT_MODE", "transcribe")
DEFAULT_STT_LANGUAGE_AUTO = os.getenv("SARVAM_STT_AUTO_DETECT", "false").lower() == "true"


@dataclass(frozen=True)
class VoiceSessionMetadata:
    session_id: str
    book_id: str
    book_title: str
    response_language: str
    speaker: str
    voice_session_token: str
    max_session_seconds: int
    idle_timeout_seconds: int


def parse_dispatch_metadata(raw_metadata: str | None) -> VoiceSessionMetadata:
    """Validate server-issued RoomAgentDispatch metadata; fail closed if invalid."""
    if not raw_metadata or not raw_metadata.strip():
        raise ValueError("Missing agent dispatch metadata.")
    try:
        data = json.loads(raw_metadata)
    except ValueError as exc:
        raise ValueError("Invalid JSON in agent dispatch metadata.") from exc
    if not isinstance(data, dict):
        raise ValueError("Agent dispatch metadata must be a JSON object.")

    def _req_str(key: str) -> str:
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Dispatch metadata missing required field '{key}'.")
        return val.strip()

    session_id = _req_str("session_id")
    book_id = _req_str("book_id")
    response_language = _req_str("response_language")
    speaker = _req_str("speaker")
    voice_token = _req_str("voice_session_token")
    book_title = str(data.get("book_title") or "your book").strip()[:160]

    # Validate UUID format early.
    uuid.UUID(session_id)
    uuid.UUID(book_id)

    max_session = int(data.get("max_session_seconds") or 1800)
    idle_timeout = int(data.get("idle_timeout_seconds") or 180)
    return VoiceSessionMetadata(
        session_id=session_id,
        book_id=book_id,
        book_title=book_title,
        response_language=response_language,
        speaker=speaker,
        voice_session_token=voice_token,
        max_session_seconds=max(60, min(max_session, 3600)),
        idle_timeout_seconds=max(30, min(idle_timeout, 600)),
    )


def resolve_plugin_tts_speaker(language_code: str, requested_speaker: str) -> str:
    """Ensure speaker ID is accepted by installed livekit-plugins-sarvam==1.9.7."""
    if validate_model_speaker_compatibility("bulbul:v4-flash", requested_speaker):
        return requested_speaker

    override = PLUGIN_SPEAKER_COMPAT_OVERRIDES.get(language_code)
    if override and validate_model_speaker_compatibility("bulbul:v4-flash", override):
        logger.info(
            "Using plugin-compatible Bulbul v4 Flash speaker override for %s: %s -> %s",
            language_code,
            requested_speaker,
            override,
        )
        return override

    raise RuntimeError(
        f"No compatible Bulbul v4 Flash speaker for '{language_code}' in "
        "livekit-plugins-sarvam==1.9.7 static allowlist."
    )


def _extract_latest_user_turn(chat_ctx: llm.ChatContext) -> tuple[str, str] | None:
    """Return `(turn_id, question_text)` for the most recent user message."""
    for item in reversed(chat_ctx.items):
        if getattr(item, "type", None) != "message":
            continue
        if getattr(item, "role", None) != "user":
            continue
        text = (getattr(item, "text_content", None) or "").strip()
        if not text:
            continue
        turn_id = str(getattr(item, "id", "") or uuid.uuid4().hex)[:128]
        return turn_id, text
    return None


class InkWhisperCompanionLLM(llm.LLM):
    """Custom LiveKit LLM adapter delegating strictly to InkWhisper's Book Companion API."""

    def __init__(
        self,
        *,
        api_base_url: str,
        session_meta: VoiceSessionMetadata,
        timeout_seconds: float = VOICE_TURN_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__()
        self._api_base_url = api_base_url.rstrip("/")
        self._meta = session_meta
        self._timeout = timeout_seconds
        self._http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=10.0)
        )

    @property
    def model(self) -> str:
        return "inkwhisper-book-companion"

    @property
    def provider(self) -> str:
        return "inkwhisper"

    def chat(
        self,
        *,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool] | None = None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        parallel_tool_calls=None,
        tool_choice=None,
        extra_kwargs=None,
    ) -> llm.LLMStream:
        return _InkWhisperCompanionStream(
            self,
            api_base_url=self._api_base_url,
            http_client=self._http_client,
            session_meta=self._meta,
            chat_ctx=chat_ctx,
            tools=list(tools or []),
            conn_options=conn_options,
        )

    async def aclose(self) -> None:
        await self._http_client.aclose()


class _InkWhisperCompanionStream(llm.LLMStream):
    """Calls `POST /api/v1/books/{book_id}/voice/turn` once per finalized utterance.

    Phase 1 uses the authoritative non-streaming JSON endpoint and emits a single
    `ChatChunk`. Phase 2 can replace the HTTP body with SSE line streaming without
    changing the surrounding `AgentSession` wiring.
    """

    def __init__(
        self,
        llm_instance: InkWhisperCompanionLLM,
        *,
        api_base_url: str,
        http_client: httpx.AsyncClient,
        session_meta: VoiceSessionMetadata,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool],
        conn_options: APIConnectOptions,
    ) -> None:
        super().__init__(
            llm_instance,
            chat_ctx=chat_ctx,
            tools=tools,
            conn_options=conn_options,
        )
        self._api_base_url = api_base_url
        self._http_client = http_client
        self._meta = session_meta

    async def _run(self) -> None:
        latest = _extract_latest_user_turn(self._chat_ctx)
        if latest is None:
            return
        turn_id, question = latest

        url = f"{self._api_base_url}/api/v1/books/{self._meta.book_id}/voice/turn"
        headers = {
            "Authorization": f"Bearer {self._meta.voice_session_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload = {"question": question, "turn_id": turn_id}

        started_at = time.perf_counter()
        try:
            response = await self._http_client.post(url, headers=headers, json=payload)
        except asyncio.CancelledError:
            logger.info(
                "Voice turn cancelled by barge-in or shutdown (session_id=%s, turn_id=%s)",
                self._meta.session_id,
                turn_id,
            )
            raise
        except httpx.HTTPError as exc:
            logger.warning(
                "Book Companion request failed (session_id=%s, turn_id=%s, error=%s)",
                self._meta.session_id,
                turn_id,
                type(exc).__name__,
            )
            raise APIConnectionError(
                message="Could not reach InkWhisper Book Companion."
            ) from exc

        elapsed_ms = int(round((time.perf_counter() - started_at) * 1000))
        if response.status_code >= 400:
            logger.warning(
                "Book Companion rejected voice turn (session_id=%s, turn_id=%s, status=%d, ms=%d)",
                self._meta.session_id,
                turn_id,
                response.status_code,
                elapsed_ms,
            )
            if response.status_code in (401, 403):
                raise APIStatusError(
                    message="Voice session expired or unauthorized.",
                    status_code=response.status_code,
                    retryable=False,
                )
            spoken_fallback = (
                "I couldn't answer that right now. Please try asking again."
            )
            self._emit_text(turn_id, spoken_fallback)
            return

        data = response.json()
        spoken_text = str(data.get("spoken_text") or "").strip()
        if not spoken_text:
            spoken_text = "I didn't have enough context from your current reading position to answer that."

        logger.info(
            "Voice turn completed (session_id=%s, turn_id=%s, duplicate=%s, ms=%d)",
            self._meta.session_id,
            turn_id,
            bool(data.get("duplicate")),
            elapsed_ms,
        )
        self._emit_text(turn_id, spoken_text)

    def _emit_text(self, request_id: str, text: str) -> None:
        self._event_ch.send_nowait(
            llm.ChatChunk(
                id=request_id,
                delta=llm.ChoiceDelta(role="assistant", content=text),
            )
        )


def _require_env(name: str) -> str:
    value = (os.getenv(name) or "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set.")
    return value


async def entrypoint(ctx: JobContext) -> None:
    """Room entrypoint invoked by LiveKit when a user starts Live Voice Mode."""
    api_base_url = _require_env("INKWHISPER_API_URL")
    sarvam_api_key = _require_env("SARVAM_API_KEY")

    meta = parse_dispatch_metadata(ctx.job.metadata)
    tts_speaker = resolve_plugin_tts_speaker(meta.response_language, meta.speaker)
    stt_language = "auto" if DEFAULT_STT_LANGUAGE_AUTO else meta.response_language

    logger.info(
        "Starting voice session (session_id=%s, book_id=%s, lang=%s, stt_lang=%s, speaker=%s)",
        meta.session_id,
        meta.book_id,
        meta.response_language,
        stt_language,
        tts_speaker,
    )

    await ctx.connect()

    companion_llm = InkWhisperCompanionLLM(
        api_base_url=api_base_url,
        session_meta=meta,
    )
    stt_client = sarvam.STTRealtime(
        language=stt_language,
        model="saaras:v4",
        mode=DEFAULT_STT_MODE,
        stream_type="fast",
        api_key=sarvam_api_key,
    )
    tts_client = sarvam.TTS(
        target_language_code=meta.response_language,
        model="bulbul:v4-flash",
        speaker=tts_speaker,
        api_key=sarvam_api_key,
    )

    session = AgentSession(
        vad=None,  # Saaras V4 STTRealtime manages server-side VAD
        turn_detection="stt",
        allow_interruptions=True,
        min_endpointing_delay=0.25,
        user_away_timeout=float(meta.idle_timeout_seconds),
        stt=stt_client,
        llm=companion_llm,
        tts=tts_client,
    )

    agent = Agent(
        instructions=(
            "You are InkWhisper, a calm, spoiler-safe reading companion. "
            "All answers come from the InkWhisper Book Companion backend."
        ),
    )

    shutdown_event = asyncio.Event()
    done = asyncio.Event()
    pending_tasks: set[asyncio.Task[None]] = set()

    @ctx.room.on("disconnected")
    def _on_disconnected(*_args) -> None:
        done.set()

    def _schedule_disconnect(reason: str) -> None:
        if shutdown_event.is_set() or done.is_set() or not ctx.room.isconnected():
            return

        async def _disconnect() -> None:
            try:
                await ctx.room.disconnect()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Room disconnect failed (%s, session_id=%s, error=%s)",
                    reason,
                    meta.session_id,
                    type(exc).__name__,
                )

        task = asyncio.create_task(_disconnect())
        pending_tasks.add(task)
        task.add_done_callback(pending_tasks.discard)

    async def _enforce_session_limits() -> None:
        try:
            await asyncio.wait_for(
                shutdown_event.wait(),
                timeout=float(meta.max_session_seconds),
            )
        except asyncio.TimeoutError:
            logger.info(
                "Voice session reached max duration (%ds); disconnecting (session_id=%s)",
                meta.max_session_seconds,
                meta.session_id,
            )
            if ctx.room.isconnected():
                await ctx.room.disconnect()

    @session.on("user_state_changed")
    def _on_user_state_changed(ev) -> None:
        if getattr(ev, "new_state", None) == "away":
            logger.info(
                "Voice session idle timeout reached; disconnecting (session_id=%s)",
                meta.session_id,
            )
            _schedule_disconnect("idle timeout")

    limit_task = asyncio.create_task(_enforce_session_limits())
    try:
        await session.start(agent=agent, room=ctx.room)
        if not ctx.room.isconnected():
            done.set()
        await done.wait()
    finally:
        shutdown_event.set()
        tasks_to_clean = [limit_task, *pending_tasks]
        for task in tasks_to_clean:
            if not task.done():
                task.cancel()
        if tasks_to_clean:
            await asyncio.gather(*tasks_to_clean, return_exceptions=True)
        await companion_llm.aclose()
        logger.info("Voice session ended (session_id=%s)", meta.session_id)


def main() -> None:
    agent_name = os.getenv("LIVEKIT_AGENT_NAME", "inkwhisper-companion")
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            agent_name=agent_name,
        )
    )


if __name__ == "__main__":
    main()
