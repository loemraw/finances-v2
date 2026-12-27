"""Application configuration loaded from environment variables and secret files."""

from __future__ import annotations

from datetime import datetime, time
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", extra="ignore")

    app_version: str = "0.1.0-dev"
    # The folder of the journal files. New books start there if it's missing or empty.
    books_dir: Path = Path(".local/dev/books")
    # What the connections to banks need: their access, encrypted, and what the banks last said.
    connections_dir: Path = Path(".local/dev/connections")
    fernet_key_file: Path | None = None

    # The hledger program behind app.books: a name on the PATH, or a path.
    hledger_bin: str = "hledger"

    # Configurable external provider endpoints so that local stacks and tests can stand in between.
    simplefin_base_url: str = "https://beta-bridge.simplefin.org/simplefin"
    plaid_base_url: str = "https://production.plaid.com"
    plaid_client_id_file: Path | None = None
    plaid_secret_file: Path | None = None
    # How long bringing accounts in waits for a bank that's still sending its history.
    plaid_history_wait_seconds: float = 120
    # An account that's shared later has all of its history, even if it's short, once Plaid has got
    # nothing new for so long.
    plaid_history_quiet_seconds: float = 600

    # When every connection syncs by itself, in the server's time zone. Never if it's empty.
    sync_times: str = "06:30,18:30"

    cors_origins: str = "http://127.0.0.1:5180,http://localhost:5180"
    web_dir: Path | None = None

    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def sync_time_list(self) -> list[time]:
        times = [text.strip() for text in self.sync_times.split(",") if text.strip()]
        try:
            return [datetime.strptime(text, "%H:%M").time() for text in times]
        except ValueError:
            raise ValueError("SYNC_TIMES has to be times such as 06:30,18:30, or empty.") from None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
