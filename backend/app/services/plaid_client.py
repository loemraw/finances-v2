"""Direct httpx adapter for the Plaid REST API plus credential and token encryption helpers."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from types import TracebackType
from typing import Any, Self

import httpx

from ..config import Settings
from ..crypto import (
    SecretConfigurationError,
    decrypt_secret,
    encrypt_secret,
    get_fernet,
    read_secret_file,
)
from .errors import ServiceUnavailableError, UpstreamProviderError

LOGIN_REQUIRED_ERROR_CODES = frozenset(
    {"ITEM_LOGIN_REQUIRED", "USER_PERMISSION_REVOKED", "ITEM_LOCKED"}
)
NETWORK_ERROR_CODE = "NETWORK_ERROR"
INVALID_RESPONSE_CODE = "INVALID_RESPONSE"

_MAX_ERROR_MESSAGE_LENGTH = 500
_PLAID_TOKEN_RE = re.compile(r"\b(?:access|public|link)-[a-z]+-[A-Za-z0-9-]+")
_REDACTED = "[REDACTED]"


class PlaidApiError(UpstreamProviderError):
    """A Plaid call failed; error_code is Plaid's code or a local NETWORK_/INVALID_ code."""

    def __init__(
        self,
        *,
        path: str,
        error_code: str,
        error_message: str,
        status_code: int | None = None,
    ) -> None:
        self.path = path
        self.error_code = error_code[:64]
        self.error_message = error_message
        self.status_code = status_code
        super().__init__(f"Plaid {path} failed ({self.error_code}): {error_message}")

    @property
    def login_required(self) -> bool:
        return self.error_code in LOGIN_REQUIRED_ERROR_CODES


def malformed_response(path: str, detail: str) -> PlaidApiError:
    return PlaidApiError(
        path=path,
        error_code=INVALID_RESPONSE_CODE,
        error_message=f"Malformed Plaid response: {detail}",
    )


def sanitize_message(message: str, secrets: list[str]) -> str:
    """Strip credentials and Plaid tokens from a provider message and bound its length."""
    cleaned = message
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, _REDACTED)
    cleaned = _PLAID_TOKEN_RE.sub(_REDACTED, cleaned).strip()
    return cleaned[:_MAX_ERROR_MESSAGE_LENGTH] or "Plaid request failed"


@dataclass(frozen=True)
class PlaidCredentials:
    client_id: str
    secret: str


def _unavailable(detail: str) -> ServiceUnavailableError:
    return ServiceUnavailableError(f"Plaid is not configured: {detail}")


def load_credentials(settings: Settings) -> PlaidCredentials:
    """Return Plaid API credentials after verifying the Fernet key, or raise 503-class errors.

    Messages name the missing setting but never the secret file paths or their contents.
    """
    try:
        client_id = read_secret_file(settings.plaid_client_id_file, name="PLAID_CLIENT_ID_FILE")
    except SecretConfigurationError as exc:
        raise _unavailable("PLAID_CLIENT_ID_FILE is missing or empty") from exc
    try:
        secret = read_secret_file(settings.plaid_secret_file, name="PLAID_SECRET_FILE")
    except SecretConfigurationError as exc:
        raise _unavailable("PLAID_SECRET_FILE is missing or empty") from exc
    try:
        get_fernet(settings.fernet_key_file)
    except SecretConfigurationError as exc:
        raise _unavailable("FERNET_KEY_FILE is missing or not a valid Fernet key") from exc
    return PlaidCredentials(client_id=client_id, secret=secret)


def is_configured(settings: Settings) -> bool:
    try:
        load_credentials(settings)
    except ServiceUnavailableError:
        return False
    return True


def encrypt_access_token(settings: Settings, access_token: str) -> str:
    try:
        return encrypt_secret(access_token, settings.fernet_key_file)
    except SecretConfigurationError as exc:
        raise _unavailable("FERNET_KEY_FILE is missing or not a valid Fernet key") from exc


def decrypt_access_token(settings: Settings, ciphertext: str) -> str:
    try:
        return decrypt_secret(ciphertext, settings.fernet_key_file)
    except SecretConfigurationError as exc:
        raise ServiceUnavailableError(
            "Stored Plaid access token cannot be decrypted with the configured FERNET_KEY_FILE"
        ) from exc


class PlaidClient:
    """Synchronous Plaid REST client; use as a context manager."""

    def __init__(self, settings: Settings, credentials: PlaidCredentials) -> None:
        self._base_url = settings.plaid_base_url.rstrip("/")
        self._credentials = credentials
        self._http = httpx.Client(timeout=settings.plaid_timeout_seconds)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._http.close()

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST to a Plaid endpoint; JSON numbers parse as exact Decimal (never float)."""
        payload = {
            **body,
            "client_id": self._credentials.client_id,
            "secret": self._credentials.secret,
        }
        secrets = [
            self._credentials.client_id,
            self._credentials.secret,
            str(body.get("access_token") or ""),
            str(body.get("public_token") or ""),
        ]
        try:
            response = self._http.post(f"{self._base_url}{path}", json=payload)
        except httpx.HTTPError as exc:
            raise PlaidApiError(
                path=path,
                error_code=NETWORK_ERROR_CODE,
                error_message=sanitize_message(
                    f"Network error contacting Plaid: {type(exc).__name__}", secrets
                ),
            ) from exc

        try:
            parsed: object = json.loads(response.text, parse_float=Decimal)
        except ValueError:
            parsed = None

        if response.status_code >= 400:
            error_code = f"HTTP_{response.status_code}"
            message = f"Plaid returned HTTP {response.status_code}"
            if isinstance(parsed, dict):
                code = parsed.get("error_code")
                if isinstance(code, str) and code.strip():
                    error_code = code.strip()
                raw_message = parsed.get("error_message")
                if isinstance(raw_message, str) and raw_message.strip():
                    message = raw_message
            raise PlaidApiError(
                path=path,
                error_code=error_code,
                error_message=sanitize_message(message, secrets),
                status_code=response.status_code,
            )

        if not isinstance(parsed, dict):
            raise malformed_response(path, "expected a JSON object")
        return parsed
