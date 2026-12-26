"""Application configuration loaded from environment variables and secret files."""

from __future__ import annotations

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

    # Configurable external provider endpoints so local stacks and tests hit thin boundary fakes.
    simplefin_base_url: str = "https://beta-bridge.simplefin.org/simplefin"
    plaid_base_url: str = "https://sandbox.plaid.com"
    plaid_client_id_file: Path | None = None
    plaid_secret_file: Path | None = None
    plaid_client_name: str = "finances-v2"
    plaid_country_codes: str = "US"
    plaid_language: str = "en"
    plaid_redirect_uri: str | None = None
    plaid_client_user_id: str = "local-owner"
    plaid_timeout_seconds: float = 30.0

    cors_origins: str = "http://127.0.0.1:5180,http://localhost:5180"
    web_dir: Path | None = None

    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def plaid_country_code_list(self) -> list[str]:
        codes = self.plaid_country_codes.split(",")
        return [code.strip().upper() for code in codes if code.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Clear cached settings (primarily for tests overriding env vars)."""
    get_settings.cache_clear()
