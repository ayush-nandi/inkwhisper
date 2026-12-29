import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.languages import parse_speaker_overrides

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "InkWhisper API"
    api_v1_prefix: str = "/api/v1"
    cors_origins: Annotated[list[str], NoDecode] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
    database_url: str | None = None
    storage_backend: Literal["local", "supabase"] = "local"
    storage_dir: str = "storage"
    supabase_url: str | None = None
    supabase_secret_key: str | None = None
    supabase_storage_bucket: str = "inkwhisper-books"
    supabase_storage_timeout_seconds: float = 30.0
    supabase_signed_url_expires_seconds: int = 900
    auth_required: bool = False
    supabase_jwt_secret: str | None = None
    supabase_jwt_audience: str = "authenticated"
    max_epub_size_bytes: int = 50 * 1024 * 1024
    max_pdf_size_bytes: int = 50 * 1024 * 1024
    max_pdf_pages: int = 1200
    sarvam_api_key: str | None = None
    sarvam_model: str = "sarvam-105b"
    sarvam_api_url: str = "https://api.sarvam.ai/v2/chat/completions"
    sarvam_timeout_seconds: float = 30.0
    sarvam_max_tokens: int = 4096
    sarvam_chunk_max_tokens: int = 4096
    sarvam_max_retries: int = 2
    sarvam_retry_backoff_seconds: float = 0.75
    recap_chunk_char_limit: int = 12000
    recap_max_chunks: int = 20
    recap_llm_max_concurrency: int = 3
    full_book_max_chunks: int = 80
    full_book_recap_prompt_version: str = "full-book-v1"
    book_completion_threshold_percent: float = 98.0
    podcast_completion_threshold_percent: float = 100.0
    sarvam_tts_api_url: str = "https://api.sarvam.ai/text-to-speech"
    sarvam_tts_model: str = "bulbul:v4-flash"
    sarvam_tts_speaker: str = "shubh_en_audiobook"
    sarvam_tts_speaker_overrides: Annotated[dict[str, str], NoDecode] = {}
    sarvam_tts_language_code: str = "en-IN"
    sarvam_tts_output_format: str = "wav"
    sarvam_tts_timeout_seconds: float = 45.0
    sarvam_tts_max_chars_per_chunk: int = 2400
    sarvam_tts_max_chunks: int = 8
    sarvam_tts_max_concurrency: int = 3
    chat_chunk_target_chars: int = 1000
    chat_chunk_max_chars: int = 1400
    chat_max_passages: int = 6
    chat_max_context_chars: int = 14000
    chat_max_history_messages: int = 8
    chat_max_question_chars: int = 2000
    chat_max_tokens: int = 2048
    livekit_url: str | None = None
    livekit_api_key: str | None = None
    livekit_api_secret: str | None = None
    livekit_agent_name: str = "inkwhisper-companion"
    voice_session_signing_secret: str | None = None
    voice_session_ttl_seconds: int = 1800
    voice_token_ttl_seconds: int = 600
    voice_idle_timeout_seconds: int = 180
    voice_chat_max_tokens: int = 450
    voice_turn_max_chars: int = 1500

    @property
    def storage_path(self) -> Path:
        configured = Path(self.storage_dir)
        if configured.is_absolute():
            return configured
        return BACKEND_DIR / configured

    @property
    def books_storage_path(self) -> Path:
        return self.storage_path / "books"

    @property
    def covers_storage_path(self) -> Path:
        return self.storage_path / "covers"

    @field_validator("max_epub_size_bytes", "max_pdf_size_bytes", "max_pdf_pages")
    @classmethod
    def validate_max_epub_size(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("File size and page limits must be positive integers")
        return value

    @field_validator("storage_backend", mode="before")
    @classmethod
    def normalize_storage_backend(cls, value: str) -> str:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator(
        "sarvam_timeout_seconds",
        "sarvam_tts_timeout_seconds",
        "supabase_storage_timeout_seconds",
        "sarvam_retry_backoff_seconds",
    )
    @classmethod
    def validate_sarvam_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("Timeout and backoff seconds must be positive")
        return value

    @field_validator("sarvam_max_retries")
    @classmethod
    def validate_non_negative_retries(cls, value: int) -> int:
        if value < 0:
            raise ValueError("sarvam_max_retries must be zero or positive")
        return value

    @field_validator(
        "sarvam_max_tokens",
        "sarvam_chunk_max_tokens",
        "recap_chunk_char_limit",
        "recap_max_chunks",
        "recap_llm_max_concurrency",
        "full_book_max_chunks",
        "sarvam_tts_max_chars_per_chunk",
        "sarvam_tts_max_chunks",
        "sarvam_tts_max_concurrency",
        "supabase_signed_url_expires_seconds",
        "chat_chunk_target_chars",
        "chat_chunk_max_chars",
        "chat_max_passages",
        "chat_max_context_chars",
        "chat_max_history_messages",
        "chat_max_question_chars",
        "chat_max_tokens",
        "voice_session_ttl_seconds",
        "voice_token_ttl_seconds",
        "voice_idle_timeout_seconds",
        "voice_chat_max_tokens",
        "voice_turn_max_chars",
    )
    @classmethod
    def validate_positive_recap_limits(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("token and recap chunk limits must be positive integers")
        return value

    @field_validator(
        "book_completion_threshold_percent",
        "podcast_completion_threshold_percent",
    )
    @classmethod
    def validate_completion_threshold(cls, value: float) -> float:
        if not (0.0 < value <= 100.0):
            raise ValueError("completion threshold percent must be in (0, 100]")
        return value

    @field_validator("sarvam_tts_max_chars_per_chunk")
    @classmethod
    def validate_tts_chunk_char_limit(cls, value: int) -> int:
        if value > 2500:
            raise ValueError(
                "sarvam_tts_max_chars_per_chunk must not exceed 2500 (Sarvam REST limit)"
            )
        return value

    @field_validator("sarvam_tts_speaker_overrides", mode="before")
    @classmethod
    def parse_tts_speaker_overrides(cls, value: str | dict[str, str] | None) -> dict[str, str]:
        return parse_speaker_overrides(value)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        if isinstance(value, list):
            return [origin.strip() for origin in value if origin.strip()]
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(origin).strip() for origin in parsed if str(origin).strip()]
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        raise ValueError("cors_origins must be a list or string of origins")


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
