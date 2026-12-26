"""Configuration management for CareRelay Voice AI."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "CareRelay Voice AI"
    clinic_name: str = "Harbor Health Clinic"
    public_base_url: str = ""
    host: str = "0.0.0.0"
    port: int = 8000
    database_path: str = "data/carerelay.db"

    # Twilio configuration
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_phone_number: str = ""
    escalation_human_number: str = ""
    twilio_validate_signature: bool = False

    # Twilio ConversationRelay TwiML defaults
    twilio_tts_provider: str = "Google"
    twilio_tts_voice: str = "en-US-Journey-F"
    twilio_transcription_provider: str = "Deepgram"
    twilio_speech_timeout: str = "1500"
    twilio_default_language: str = "en-US"

    # LLM adapters
    llm_provider: Literal["auto", "local", "openai", "gemini"] = "auto"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    # Streaming pacing for realistic barge-in demos (set 0 in automated tests)
    stream_token_delay_ms: int = Field(default=18, ge=0, le=500)

    def resolved_llm_provider(self) -> Literal["local", "openai", "gemini"]:
        """Return the effective LLM provider based on configured mode and keys."""
        if self.llm_provider == "openai" and self.openai_api_key:
            return "openai"
        if self.llm_provider == "gemini" and self.gemini_api_key:
            return "gemini"
        if self.llm_provider == "local":
            return "local"
        if self.llm_provider == "auto":
            if self.openai_api_key:
                return "openai"
            if self.gemini_api_key:
                return "gemini"
        return "local"

    def resolved_ws_url(self, request_base_url: str | None = None) -> str:
        """Build the wss:// or ws:// URL for Twilio <ConversationRelay url='...'>."""
        base = (self.public_base_url or request_base_url or "http://localhost:8000").rstrip("/")
        if base.startswith("https://"):
            ws_base = "wss://" + base[len("https://") :]
        elif base.startswith("http://"):
            ws_base = "ws://" + base[len("http://") :]
        elif base.startswith(("wss://", "ws://")):
            ws_base = base
        else:
            ws_base = "wss://" + base
        return f"{ws_base}/ws/conversation"

    def resolved_http_url(self, path: str, request_base_url: str | None = None) -> str:
        """Build an absolute HTTP(S) callback URL for TwiML action attributes."""
        base = (self.public_base_url or request_base_url or "http://localhost:8000").rstrip("/")
        clean_path = "/" + path.lstrip("/")
        return f"{base}{clean_path}"

    def resolved_db_path(self) -> Path:
        """Resolve SQLite database path and ensure parent directory exists."""
        if self.database_path == ":memory:":
            return Path(":memory:")
        path = Path(self.database_path)
        if not path.is_absolute():
            root = Path(__file__).resolve().parent.parent
            path = root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache
def get_settings() -> Settings:
    """Return cached settings singleton."""
    return Settings()
