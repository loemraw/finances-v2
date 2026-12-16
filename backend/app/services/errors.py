"""Domain exception hierarchy raised by app.services and translated by app.routers."""

from __future__ import annotations


class DomainError(Exception):
    """Base exception for domain rule violations."""


class NotFoundError(DomainError):
    """Requested domain entity was not found."""


class ConflictError(DomainError):
    """Mutation conflicts with current domain state or uniqueness constraints."""


class DomainValidationError(DomainError):
    """Input violates domain validation rules."""
