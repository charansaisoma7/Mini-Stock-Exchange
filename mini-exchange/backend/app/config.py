"""Application settings, loaded from environment variables (and an optional .env file).

Every tunable lives here so nothing is hard-coded elsewhere. See .env.example
at the repository root for the documented list.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime configuration. Field names map to UPPER_CASE env vars."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- general
    symbol: str = "DEMO"
    log_level: str = "INFO"
    log_json: bool = True
    static_dir: str | None = None  # auto-detected when unset

    # --- database
    database_url: str | None = None
    db_connect_timeout_s: int = Field(60, ge=1)
    db_pool_size: int = Field(3, ge=1)
    db_batch_size: int = Field(200, ge=1)
    db_flush_interval_ms: int = Field(500, ge=10)
    db_queue_max: int = Field(50_000, ge=100)
    db_retry_max_s: int = Field(30, ge=1)

    # --- book / tape
    book_depth: int = Field(10, ge=1, le=50)
    tape_size: int = Field(200, ge=50)
    terminal_order_memory: int = Field(100_000, ge=1_000)

    # --- websocket
    ws_max_broadcasts_per_sec: int = Field(20, ge=1, le=100)
    ws_ping_interval_s: int = Field(20, ge=1)
    ws_client_queue_max: int = Field(64, ge=4)
    ws_max_clients: int = Field(500, ge=1)
    ws_send_timeout_s: int = Field(5, ge=1)

    # --- rate limiting (per client IP, order + simulator endpoints)
    rate_limit_enabled: bool = True
    rate_limit_per_sec: int = Field(5, ge=1)
    rate_limit_burst: int = Field(20, ge=1)

    # --- simulator
    sim_autostart: bool = True
    sim_orders_per_sec: int = Field(8, ge=1, le=2_000)
    sim_max_open_orders: int = Field(300, ge=10)
    sim_anchor_price_cents: int = Field(10_000, ge=100)
    sim_min_price_cents: int = Field(5_000, ge=1)
    sim_max_price_cents: int = Field(20_000, ge=2)
    sim_seed: int | None = None
    sim_allow_remote_control: bool = True

    @field_validator("database_url")
    @classmethod
    def _blank_to_none(cls, v: str | None) -> str | None:
        return v.strip() or None if v else None

    @property
    def sqlalchemy_url(self) -> str | None:
        """DATABASE_URL normalised to the psycopg v3 SQLAlchemy driver."""
        return normalize_database_url(self.database_url)

    def resolved_static_dir(self) -> Path | None:
        """Directory holding the built SPA (index.html + assets/), if any."""
        candidates = (
            [Path(self.static_dir)]
            if self.static_dir
            else [BACKEND_DIR / "app" / "static", BACKEND_DIR.parent / "frontend" / "dist"]
        )
        for c in candidates:
            if (c / "index.html").is_file():
                return c.resolve()
        return None


def normalize_database_url(url: str | None) -> str | None:
    """Turn ``postgres://`` / ``postgresql://`` URLs into ``postgresql+psycopg://``.

    Render and Heroku-style providers hand out ``postgres://``; SQLAlchemy
    needs an explicit driver for psycopg v3.
    """
    if not url:
        return None
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton."""
    return Settings()
