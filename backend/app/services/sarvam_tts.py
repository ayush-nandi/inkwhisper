import base64
import binascii
import io
import logging
import re
import time
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

import httpx
from fastapi import Depends

from app.core.config import Settings, get_settings
from app.core.languages import (
    get_language_spec,
    resolve_tts_speaker,
    validate_tts_speaker_for_language,
)

logger = logging.getLogger(__name__)

# Support both Latin sentence terminators and Indic danda / double-danda.
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।॥])\s+|(?<=[.!?।॥][\"'”’)\]])\s+")
_SUPPORTED_FORMAT = "wav"
_TRANSIENT_HTTP_STATUSES = frozenset({429, 502, 503, 504})
_MAX_RETRY_AFTER_SECONDS = 5.0


def _parse_retry_after_seconds(response: httpx.Response, fallback_seconds: float) -> float:
    raw = response.headers.get("retry-after", "").strip()
    if raw:
        try:
            parsed = float(raw)
            if parsed > 0:
                return min(parsed, _MAX_RETRY_AFTER_SECONDS)
        except ValueError:
            pass
    return min(fallback_seconds, _MAX_RETRY_AFTER_SECONDS)


class SarvamTtsError(Exception):
    """Raised when Sarvam Text-to-Speech cannot synthesize valid audio."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class TtsSynthesisResult:
    audio_bytes: bytes
    content_type: str
    chunk_count: int
    language_code: str = "en-IN"
    speaker: str | None = None


def _split_oversized_unit(unit: str, max_chars: int) -> list[str]:
    """Split a single sentence/paragraph that exceeds max_chars by words or hard slice."""
    pieces: list[str] = []
    current_words: list[str] = []
    current_len = 0

    for word in unit.split():
        if len(word) > max_chars:
            if current_words:
                pieces.append(" ".join(current_words))
                current_words = []
                current_len = 0
            for start in range(0, len(word), max_chars):
                pieces.append(word[start : start + max_chars])
            continue

        sep = 1 if current_words else 0
        if current_len + sep + len(word) <= max_chars:
            current_words.append(word)
            current_len += sep + len(word)
        else:
            pieces.append(" ".join(current_words))
            current_words = [word]
            current_len = len(word)

    if current_words:
        pieces.append(" ".join(current_words))

    return pieces


def _split_paragraph_by_sentences(paragraph: str, max_chars: int) -> list[str]:
    """Split a paragraph into ordered chunks preferring sentence boundaries."""
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(paragraph) if s.strip()]
    chunks: list[str] = []
    current_parts: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current_parts, current_len
        if current_parts:
            chunks.append(" ".join(current_parts))
            current_parts = []
            current_len = 0

    for sentence in sentences:
        if len(sentence) <= max_chars:
            sep = 1 if current_parts else 0
            if current_len + sep + len(sentence) <= max_chars:
                current_parts.append(sentence)
                current_len += sep + len(sentence)
            else:
                flush()
                current_parts.append(sentence)
                current_len = len(sentence)
            continue

        flush()
        chunks.extend(_split_oversized_unit(sentence, max_chars))

    flush()
    return chunks


def split_text_for_tts(text: str, max_chars: int) -> list[str]:
    """Split recap text into ordered chunks each <= max_chars.

    Prefers paragraph boundaries, then sentence boundaries, then words,
    preserving order without losing or duplicating content.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")

    cleaned = text.strip()
    if not cleaned:
        return []

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    chunks: list[str] = []
    current_parts: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current_parts, current_len
        if current_parts:
            chunks.append("\n\n".join(current_parts))
            current_parts = []
            current_len = 0

    for paragraph in paragraphs:
        if len(paragraph) <= max_chars:
            sep = 2 if current_parts else 0
            if current_len + sep + len(paragraph) <= max_chars:
                current_parts.append(paragraph)
                current_len += sep + len(paragraph)
            else:
                flush()
                current_parts.append(paragraph)
                current_len = len(paragraph)
            continue

        flush()
        chunks.extend(_split_paragraph_by_sentences(paragraph, max_chars))

    flush()
    return chunks


def _decode_wav_chunk(audio_bytes: bytes) -> tuple[tuple[int, int, int, str, str], bytes]:
    """Parse and validate a WAV byte payload, returning (params_tuple, raw_frames)."""
    if not audio_bytes:
        raise SarvamTtsError("Sarvam TTS returned empty audio data.", status_code=502)

    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as wav_in:
            params = (
                wav_in.getnchannels(),
                wav_in.getsampwidth(),
                wav_in.getframerate(),
                wav_in.getcomptype(),
                wav_in.getcompname(),
            )
            frames = wav_in.readframes(wav_in.getnframes())
    except (wave.Error, EOFError, OSError) as exc:
        raise SarvamTtsError(
            "Sarvam TTS returned invalid or unreadable WAV audio.",
            status_code=502,
        ) from exc

    if not frames:
        raise SarvamTtsError(
            "Sarvam TTS returned a WAV file with no audio frames.",
            status_code=502,
        )

    return params, frames


def combine_wav_audio(wav_chunks: list[bytes]) -> bytes:
    """Validate and combine compatible WAV chunks into a single valid WAV stream."""
    if not wav_chunks:
        raise SarvamTtsError("No audio chunks were generated.", status_code=502)

    first_params, first_frames = _decode_wav_chunk(wav_chunks[0])
    if len(wav_chunks) == 1:
        return wav_chunks[0]

    nchannels, sampwidth, framerate, comptype, compname = first_params
    expected_compat = (nchannels, sampwidth, framerate, comptype)

    all_frames = [first_frames]
    for index, chunk_bytes in enumerate(wav_chunks[1:], start=2):
        params, frames = _decode_wav_chunk(chunk_bytes)
        compat = (params[0], params[1], params[2], params[3])
        if compat != expected_compat:
            logger.warning(
                "Incompatible WAV parameters in TTS chunk %d (expected=%s, got=%s)",
                index,
                expected_compat,
                compat,
            )
            raise SarvamTtsError(
                "Generated audio chunks have incompatible WAV formats and cannot be combined.",
                status_code=502,
            )
        all_frames.append(frames)

    output = io.BytesIO()
    with wave.open(output, "wb") as wav_out:
        wav_out.setnchannels(nchannels)
        wav_out.setsampwidth(sampwidth)
        wav_out.setframerate(framerate)
        wav_out.setcomptype(comptype, compname)
        for frames in all_frames:
            wav_out.writeframes(frames)

    return output.getvalue()


class SarvamTtsClient:
    """HTTP client for Sarvam AI Text-to-Speech REST API (Bulbul)."""

    def __init__(self, settings: Settings) -> None:
        self._api_key = (settings.sarvam_api_key or "").strip()
        self._api_url = settings.sarvam_tts_api_url.strip()
        self._model = settings.sarvam_tts_model.strip()
        self._speaker = settings.sarvam_tts_speaker.strip()
        self._speaker_overrides = dict(settings.sarvam_tts_speaker_overrides)
        self._language_code = settings.sarvam_tts_language_code.strip()
        self._output_format = settings.sarvam_tts_output_format.strip().lower()
        self._timeout = settings.sarvam_tts_timeout_seconds
        self._max_retries = settings.sarvam_max_retries
        self._retry_backoff_seconds = settings.sarvam_retry_backoff_seconds
        self._max_chars_per_chunk = settings.sarvam_tts_max_chars_per_chunk
        self._max_chunks = settings.sarvam_tts_max_chunks
        self._max_concurrency = settings.sarvam_tts_max_concurrency

    @property
    def model(self) -> str:
        return self._model

    @property
    def max_chars_per_chunk(self) -> int:
        return self._max_chars_per_chunk

    def resolve_voice(self, language_code: str | None = None) -> tuple[str, str]:
        """Resolve `(effective_language_code, verified_speaker)` safely."""
        if not language_code:
            spec = get_language_spec(self._language_code)
            speaker = resolve_tts_speaker(
                spec.code,
                english_default_speaker=self._speaker,
                overrides=self._speaker_overrides,
                model=self._model,
            )
            return spec.code, speaker
        spec = get_language_spec(language_code)
        speaker = resolve_tts_speaker(
            spec.code,
            english_default_speaker=self._speaker,
            overrides=self._speaker_overrides,
            model=self._model,
        )
        return spec.code, speaker

    def _synthesize_chunk(
        self,
        text: str,
        *,
        chunk_index: int,
        total_chunks: int,
        language_code: str,
        speaker: str | None,
        output_format: str | None = None,
    ) -> bytes:
        if not self._api_key:
            raise SarvamTtsError(
                "Sarvam AI is not configured. Set SARVAM_API_KEY in backend/.env.",
                status_code=503,
            )

        effective_codec = (output_format or self._output_format).strip().lower()
        headers = {
            "api-subscription-key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload: dict[str, str] = {
            "text": text,
            "language_code": language_code,
            "model": self._model,
            "output_audio_codec": effective_codec,
        }
        if speaker:
            payload["speaker"] = speaker

        response: httpx.Response | None = None
        elapsed_ms = 0
        total_attempts = self._max_retries + 1

        for attempt in range(total_attempts):
            started_at = time.perf_counter()
            try:
                with httpx.Client(timeout=self._timeout) as client:
                    response = client.post(self._api_url, headers=headers, json=payload)
            except httpx.TimeoutException as exc:
                elapsed_ms = int(round((time.perf_counter() - started_at) * 1000))
                can_retry = attempt < self._max_retries
                logger.warning(
                    "Sarvam TTS request timed out (chunk=%d/%d, model=%s, attempt=%d/%d, elapsed_ms=%d, will_retry=%s)",
                    chunk_index,
                    total_chunks,
                    self._model,
                    attempt + 1,
                    total_attempts,
                    elapsed_ms,
                    can_retry,
                )
                if can_retry:
                    time.sleep(
                        min(self._retry_backoff_seconds * (2**attempt), _MAX_RETRY_AFTER_SECONDS)
                    )
                    continue
                raise SarvamTtsError(
                    "Voice recap generation timed out while contacting Sarvam TTS.",
                    status_code=504,
                ) from exc
            except httpx.HTTPError as exc:
                elapsed_ms = int(round((time.perf_counter() - started_at) * 1000))
                can_retry = attempt < self._max_retries
                logger.warning(
                    "Sarvam TTS transport error (chunk=%d/%d, error=%s, attempt=%d/%d, elapsed_ms=%d, will_retry=%s)",
                    chunk_index,
                    total_chunks,
                    type(exc).__name__,
                    attempt + 1,
                    total_attempts,
                    elapsed_ms,
                    can_retry,
                )
                if can_retry:
                    time.sleep(
                        min(self._retry_backoff_seconds * (2**attempt), _MAX_RETRY_AFTER_SECONDS)
                    )
                    continue
                raise SarvamTtsError(
                    "Failed to reach Sarvam TTS service.",
                    status_code=502,
                ) from exc

            elapsed_ms = int(round((time.perf_counter() - started_at) * 1000))
            if response.status_code in _TRANSIENT_HTTP_STATUSES and attempt < self._max_retries:
                wait_s = _parse_retry_after_seconds(
                    response,
                    self._retry_backoff_seconds * (2**attempt),
                )
                logger.warning(
                    "Sarvam TTS transient error status=%d (chunk=%d/%d, model=%s, attempt=%d/%d, elapsed_ms=%d, retry_in_s=%.2f)",
                    response.status_code,
                    chunk_index,
                    total_chunks,
                    self._model,
                    attempt + 1,
                    total_attempts,
                    elapsed_ms,
                    wait_s,
                )
                time.sleep(wait_s)
                continue
            break

        assert response is not None

        if response.status_code in (401, 403):
            logger.warning(
                "Sarvam TTS rejected credentials (status=%d, chunk=%d/%d)",
                response.status_code,
                chunk_index,
                total_chunks,
            )
            raise SarvamTtsError(
                "Sarvam TTS authentication failed. Check SARVAM_API_KEY.",
                status_code=502,
            )

        if response.status_code == 429:
            logger.warning(
                "Sarvam TTS rate limit persisted after retries (status=429, chunk=%d/%d, attempts=%d)",
                chunk_index,
                total_chunks,
                total_attempts,
            )
            raise SarvamTtsError(
                "Sarvam TTS is temporarily rate limited. Please retry in a moment.",
                status_code=429,
            )

        if response.status_code >= 400:
            logger.warning(
                "Sarvam TTS returned error status=%d (chunk=%d/%d, model=%s)",
                response.status_code,
                chunk_index,
                total_chunks,
                self._model,
            )
            raise SarvamTtsError(
                f"Sarvam TTS returned an error (HTTP {response.status_code}).",
                status_code=502,
            )

        try:
            data = response.json()
            audios = data.get("audios") if isinstance(data, dict) else None
        except (ValueError, TypeError, AttributeError) as exc:
            logger.warning(
                "Sarvam TTS returned malformed JSON (status=%d, chunk=%d/%d)",
                response.status_code,
                chunk_index,
                total_chunks,
            )
            raise SarvamTtsError(
                "Received an invalid response from Sarvam TTS.",
                status_code=502,
            ) from exc

        if not isinstance(audios, list) or not audios or not isinstance(audios[0], str):
            logger.warning(
                "Sarvam TTS response missing audio payload (status=%d, chunk=%d/%d)",
                response.status_code,
                chunk_index,
                total_chunks,
            )
            raise SarvamTtsError(
                "Sarvam TTS returned no audio data.",
                status_code=502,
            )

        encoded_audio = audios[0].strip()
        if not encoded_audio:
            raise SarvamTtsError(
                "Sarvam TTS returned empty audio data.",
                status_code=502,
            )

        try:
            audio_bytes = base64.b64decode(encoded_audio, validate=True)
        except (binascii.Error, ValueError) as exc:
            logger.warning(
                "Sarvam TTS returned invalid base64 audio (chunk=%d/%d)",
                chunk_index,
                total_chunks,
            )
            raise SarvamTtsError(
                "Sarvam TTS returned malformed base64 audio data.",
                status_code=502,
            ) from exc

        logger.info(
            "Sarvam TTS synthesized chunk (status=%d, model=%s, speaker=%s, "
            "language=%s, chunk=%d/%d, char_count=%d, audio_bytes=%d, elapsed_ms=%d)",
            response.status_code,
            self._model,
            speaker or "<default>",
            language_code,
            chunk_index,
            total_chunks,
            len(text),
            len(audio_bytes),
            elapsed_ms,
        )
        return audio_bytes

    def synthesize_text(
        self,
        text: str,
        *,
        language_code: str | None = None,
        speaker: str | None = None,
    ) -> TtsSynthesisResult:
        """Synthesize text into playable WAV audio, chunking safely if needed."""
        started_at = time.perf_counter()
        if self._output_format != _SUPPORTED_FORMAT:
            raise SarvamTtsError(
                f"Unsupported TTS output format '{self._output_format}'. Only 'wav' is supported.",
                status_code=500,
            )

        try:
            effective_lang, resolved_speaker = self.resolve_voice(language_code)
            if isinstance(speaker, str) and speaker.strip():
                effective_speaker = validate_tts_speaker_for_language(
                    speaker,
                    effective_lang,
                    model=self._model,
                )
            else:
                effective_speaker = resolved_speaker
        except ValueError as exc:
            raise SarvamTtsError(str(exc), status_code=422) from exc

        chunks = split_text_for_tts(text, self._max_chars_per_chunk)
        if not chunks:
            raise SarvamTtsError(
                "Recap text must not be empty.",
                status_code=422,
            )

        if len(chunks) > self._max_chunks:
            raise SarvamTtsError(
                "Recap text exceeds the maximum voice generation limit "
                f"({len(chunks)} chunks needed, limit is {self._max_chunks}).",
                status_code=422,
            )

        total_chunks = len(chunks)
        workers = max(1, min(self._max_concurrency, total_chunks))
        if workers == 1 or total_chunks == 1:
            wav_chunks = [
                self._synthesize_chunk(
                    chunk,
                    chunk_index=index,
                    total_chunks=total_chunks,
                    language_code=effective_lang,
                    speaker=effective_speaker,
                )
                for index, chunk in enumerate(chunks, start=1)
            ]
        else:
            ordered_chunks: list[bytes | None] = [None] * total_chunks
            with ThreadPoolExecutor(max_workers=workers) as executor:
                future_to_idx = {
                    executor.submit(
                        self._synthesize_chunk,
                        chunk,
                        chunk_index=idx + 1,
                        total_chunks=total_chunks,
                        language_code=effective_lang,
                        speaker=effective_speaker,
                    ): idx
                    for idx, chunk in enumerate(chunks)
                }
                try:
                    for future in as_completed(future_to_idx):
                        idx = future_to_idx[future]
                        ordered_chunks[idx] = future.result()
                except Exception:
                    for future in future_to_idx:
                        future.cancel()
                    raise
            wav_chunks = [chunk for chunk in ordered_chunks if chunk is not None]

        combined_audio = combine_wav_audio(wav_chunks)
        logger.info(
            "Sarvam TTS synthesis complete (model=%s, language=%s, speaker=%s, chunk_count=%d, audio_bytes=%d, total_ms=%d)",
            self._model,
            effective_lang,
            effective_speaker or "<default>",
            total_chunks,
            len(combined_audio),
            int(round((time.perf_counter() - started_at) * 1000)),
        )
        return TtsSynthesisResult(
            audio_bytes=combined_audio,
            content_type="audio/wav",
            chunk_count=total_chunks,
            language_code=effective_lang,
            speaker=effective_speaker,
        )

    def synthesize_mp3_chunk(
        self,
        text: str,
        *,
        language_code: str,
        speaker: str,
        chunk_index: int = 1,
        total_chunks: int = 1,
    ) -> bytes:
        """Synthesize a single validated text unit as native MP3 (Bulbul v4 Flash).

        Does not affect existing WAV recap synthesis (`synthesize_text`).
        Never truncates input text; rejects oversized chunks with HTTP 422.
        """
        cleaned = (text or "").strip()
        if not cleaned:
            raise SarvamTtsError("Podcast dialogue text must not be empty.", status_code=422)
        if len(cleaned) > self._max_chars_per_chunk:
            raise SarvamTtsError(
                f"TTS chunk length ({len(cleaned)} chars) exceeds limit "
                f"({self._max_chars_per_chunk} chars).",
                status_code=422,
            )
        try:
            spec = get_language_spec(language_code)
            validated_speaker = validate_tts_speaker_for_language(
                speaker,
                spec.code,
                model=self._model,
            )
        except ValueError as exc:
            raise SarvamTtsError(str(exc), status_code=422) from exc

        return self._synthesize_chunk(
            cleaned,
            chunk_index=chunk_index,
            total_chunks=total_chunks,
            language_code=spec.code,
            speaker=validated_speaker,
            output_format="mp3",
        )


def get_sarvam_tts_client(
    settings: Settings = Depends(get_settings),
) -> SarvamTtsClient:
    """FastAPI dependency returning a configured Sarvam TTS client."""
    return SarvamTtsClient(settings)
