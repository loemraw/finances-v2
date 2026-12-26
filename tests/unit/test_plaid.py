"""Plaid's client and the parsing of its payloads."""

from __future__ import annotations

import pytest
from app.services.plaid_client import PlaidApiError, sanitize_message
from app.services.plaid_payloads import parse_sync_page


def test_sanitize_message_removes_secrets() -> None:
    cleaned = sanitize_message(
        "bad access-sandbox-abc123 for sec-ret and public-development-x9", ["sec-ret"]
    )
    assert "access-sandbox" not in cleaned
    assert "sec-ret" not in cleaned
    assert "public-development" not in cleaned


def test_parse_sync_page_next_cursor_rules() -> None:
    path = "/transactions/sync"
    assert (
        parse_sync_page(path, {"next_cursor": "", "has_more": False}).next_cursor == ""
    )
    assert (
        parse_sync_page(path, {"next_cursor": " c1 ", "has_more": True}).next_cursor
        == "c1"
    )
    for response in (
        {"has_more": False},
        {"next_cursor": ["c1"], "has_more": False},
        {"next_cursor": "", "has_more": True},
    ):
        with pytest.raises(PlaidApiError) as raised:
            parse_sync_page(path, response)
        assert raised.value.error_code == "INVALID_RESPONSE"
