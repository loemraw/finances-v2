"""Secret file reading and Fernet encryption for provider credentials."""

from __future__ import annotations

from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


class SecretConfigurationError(RuntimeError):
    """Raised when required encryption key material is missing or malformed."""


def read_secret_file(path: Path | None, *, name: str) -> str:
    if path is None:
        raise SecretConfigurationError(f"{name} is not configured")
    if not path.is_file():
        raise SecretConfigurationError(f"{name} file does not exist: {path}")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise SecretConfigurationError(f"{name} file is empty: {path}")
    return value


def get_fernet(key_file: Path | None) -> Fernet:
    raw = read_secret_file(key_file, name="FERNET_KEY_FILE")
    try:
        return Fernet(raw.encode("utf-8"))
    except ValueError as exc:
        raise SecretConfigurationError(
            "FERNET_KEY_FILE does not contain a valid Fernet key"
        ) from exc


def encrypt_secret(plaintext: str, key_file: Path | None) -> str:
    return get_fernet(key_file).encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str, key_file: Path | None) -> str:
    try:
        return get_fernet(key_file).decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise SecretConfigurationError("Unable to decrypt stored secret with current key") from exc
