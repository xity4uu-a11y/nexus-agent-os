"""Runtime configuration for Nexus Agent OS."""

from __future__ import annotations

import os
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_repo_root() -> Path:
    # backend/nexus/config.py -> repo root is 2 levels up from backend/nexus
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "templates").exists() or (candidate / "backend").exists():
        return candidate
    return Path.cwd()


class Settings(BaseSettings):
    """Application settings sourced from environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="NEXUS_",
        case_sensitive=False,
        extra="ignore",
    )

    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8000)
    data_dir: str | None = Field(default=None)
    keys_dir: str | None = Field(default=None)
    templates_dir: str | None = Field(default=None)
    cors_origins: str = Field(default="http://localhost:3000,http://127.0.0.1:3000")
    default_model: str = Field(default="local-sim/nexus-smart-1")
    default_budget_usd: float = Field(default=5.0)
    log_level: str = Field(default="INFO")


def get_settings() -> Settings:
    """Return a freshly evaluated Settings object reflecting current env vars."""
    return Settings()


def get_data_dir() -> Path:
    """Resolve and create the persistent data directory."""
    env_val = os.environ.get("NEXUS_DATA_DIR")
    if env_val:
        path = Path(env_val).expanduser().resolve()
    else:
        path = (_default_repo_root() / "data").resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_db_path() -> Path:
    """Return the SQLite database file path."""
    return get_data_dir() / "nexus.db"


def get_keys_dir() -> Path:
    """Resolve and create the encrypted vault key directory."""
    env_val = os.environ.get("NEXUS_KEYS_DIR")
    if env_val:
        path = Path(env_val).expanduser().resolve()
    else:
        path = (Path.home() / ".nexus-agent-os" / "keys").resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_templates_dir() -> Path:
    """Resolve the workflow and eval templates directory."""
    env_val = os.environ.get("NEXUS_TEMPLATES_DIR")
    if env_val:
        return Path(env_val).expanduser().resolve()
    return (_default_repo_root() / "templates").resolve()


def get_cors_origins() -> list[str]:
    """Return parsed CORS allow-list origins."""
    raw = os.environ.get("NEXUS_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
    return [item.strip() for item in raw.split(",") if item.strip()]
