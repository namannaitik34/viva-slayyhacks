"""Runtime configuration, read from environment variables (and an optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # Model ID and API key for the LLM provider (set both in .env or the host's secrets).
    model: str = os.getenv("VIVA_MODEL", "")
    api_key: str = os.getenv("VIVA_API_KEY", "")
    api_base_url: str = os.getenv("VIVA_API_BASE_URL", "https://api.anthropic.com")
    # Demo mode replays scripted AI output for the bundled samples, so the app
    # works without an API key (e.g. for judges). It is forced on when no key exists.
    # Live AI calls need both an explicit key and a model ID.
    demo: bool = _bool("VIVA_DEMO") or not (os.getenv("VIVA_API_KEY") and os.getenv("VIVA_MODEL"))
    db_path: Path = Path(os.getenv("VIVA_DB", str(ROOT / "data" / "viva.sqlite3")))
    max_upload_bytes: int = int(os.getenv("VIVA_MAX_UPLOAD_BYTES", str(5 * 1024 * 1024)))
    max_chars: int = int(os.getenv("VIVA_MAX_CHARS", "60000"))
    max_references: int = int(os.getenv("VIVA_MAX_REFERENCES", "40"))
    num_questions: int = int(os.getenv("VIVA_NUM_QUESTIONS", "5"))
    rate_limit_per_hour: int = int(os.getenv("VIVA_RATE_LIMIT_PER_HOUR", "60"))
    # Identifies this app to Crossref/OpenAlex "polite pool" users. Generic by default.
    contact_email: str = os.getenv("VIVA_CONTACT_EMAIL", "")
    http_timeout: float = float(os.getenv("VIVA_HTTP_TIMEOUT", "12"))


settings = Settings()
