"""Domain exception hierarchy raised by app.services and translated by app.routers."""

from __future__ import annotations

from datetime import datetime


class DomainError(Exception):
    """Base exception for domain rule violations."""


class NotFoundError(DomainError):
    """Requested domain entity was not found."""


class ConflictError(DomainError):
    """Mutation conflicts with current domain state or uniqueness constraints."""


class DomainValidationError(DomainError):
    """Input violates domain validation rules."""


class ServiceUnavailableError(DomainError):
    """A required local configuration (credentials, encryption key) is missing or invalid."""


class UpstreamProviderError(DomainError):
    """An external provider call failed (HTTP error, malformed response, or network failure)."""


class TooManyRequestsError(DomainError):
    """A provider allows no more requests for now."""

    def __init__(self, message: str, *, works_again: datetime, was_asked: bool) -> None:
        super().__init__(message)
        self.works_again = works_again
        self.was_asked = was_asked  # or the app knew before
