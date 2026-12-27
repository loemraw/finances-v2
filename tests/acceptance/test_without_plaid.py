"""Most people start without keys for Plaid, and everything else works."""

from __future__ import annotations

from .driver import App


def test_without_keys(app: App) -> None:
    body = {"connection": None}
    app.refused("POST", "/api/connections/plaid/links", body, status=503)
