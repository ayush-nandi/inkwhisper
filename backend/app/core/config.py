import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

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
    storage_dir: str = "storage"
    max_epub_size_bytes: int = 50 * 1024 * 1024
    sarvam_api_key: str | None = None
    sarvam_model: str = "sarvam-105b"
    sarvam_api_url: str = "https://api.sarvam.ai/v2/chat/completions"
    sarvam_timeout_seconds: float = 30.0
    sarvam_max_tokens: int = 4096
    sarvam_chunk_max_tokens: int = 4096
    recap_chunk_char_limit: int = 12000
    recap_max_chunks: int = 20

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

    @field_validator("max_epub_size_bytes")
    @classmethod
    def validate_max_epub_size(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("max_epub_size_bytes must be a positive integer")
        return value

    @field_validator("sarvam_timeout_seconds")
    @classmethod
    def validate_sarvam_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("sarvam_timeout_seconds must be positive")
        return value

    @field_validator(
        "sarvam_max_tokens",
        "sarvam_chunk_max_tokens",
        "recap_chunk_char_limit",
        "recap_max_chunks",
    )
    @classmethod
    def validate_positive_recap_limits(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("token and recap chunk limits must be positive integers")
        return value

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
