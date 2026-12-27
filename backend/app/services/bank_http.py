"""Asking a service about banks over HTTP, and reading what it answers.

What's sent holds the access to someone's bank. That's why no error from below is passed on, and
why the HTTP library doesn't log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

import httpx

from .errors import UpstreamProviderError

_MOST_BYTES = 20 * 2**20
_MOST_SECONDS = 120

type Json = dict[str, Any]

# What reading a part of an answer raises if it's nonsense.
NOT_READ = (KeyError, TypeError, ValueError, OverflowError, OSError, ArithmeticError)

logging.getLogger("httpx").disabled = True
logging.getLogger("httpcore").setLevel(logging.WARNING)


class _TooLargeError(Exception):
    pass


def request(
    who: str,
    method: str,
    address: str,
    *,
    params: Mapping[str, int] | None = None,
    auth: tuple[str, str] | None = None,
    body: Json | None = None,
) -> tuple[int, bytes]:
    """The status and the body. Errors say nothing about the address, whatever they are."""
    try:
        return asyncio.run(_send(method, address, params, auth, body))
    except TimeoutError:
        raise UpstreamProviderError(
            f"{who} took too long to answer, so nothing was changed. Try again later."
        ) from None
    except _TooLargeError:
        raise UpstreamProviderError(
            f"{who}'s answer was too large, so nothing was changed."
        ) from None
    except Exception:
        raise UpstreamProviderError(
            f"{who} couldn't be reached, so nothing was changed. Try again later."
        ) from None


async def _send(
    method: str,
    address: str,
    params: Mapping[str, int] | None,
    auth: tuple[str, str] | None,
    body: Json | None,
) -> tuple[int, bytes]:
    async with (
        asyncio.timeout(_MOST_SECONDS),
        httpx.AsyncClient(timeout=None, follow_redirects=False) as client,
        client.stream(method, address, params=params, auth=auth, json=body) as response,
    ):
        answer = bytearray()
        async for part in response.aiter_bytes():
            answer += part
            if len(answer) > _MOST_BYTES:
                raise _TooLargeError
        return response.status_code, bytes(answer)


def read_json(who: str, body: bytes) -> Json:
    """An answer, with its numbers as they're written there."""
    try:
        answer = json.loads(body, parse_float=Decimal)
    except (ValueError, RecursionError):
        raise not_understood(who) from None
    if not isinstance(answer, dict):
        raise not_understood(who)
    return answer


def not_understood(who: str) -> UpstreamProviderError:
    return UpstreamProviderError(
        f"{who} answered with something the app can't read, so nothing was changed."
    )


def text(item: Json, key: str) -> str:
    given = item.get(key)
    # A lone surrogate, which JSON can hold, can't be saved.
    return "" if given is None else str(given).encode("utf-8", "replace").decode("utf-8").strip()


def dicts(who: str, answer: Json, key: str) -> list[Json]:
    """A list in an answer. One that's left out is empty."""
    given = answer.get(key)
    if given is None:
        return []
    if not isinstance(given, list) or not all(isinstance(item, dict) for item in given):
        raise not_understood(who)
    return given


def without(secrets: Iterable[str], said: str) -> str:
    """What a service said, with these taken out, so that it can be shown."""
    for secret in filter(None, secrets):
        said = re.sub(_in_any_form(secret), "…", said)
    return said


def _in_any_form(secret: str) -> str:
    """A pattern for it as it is, and with any of its characters percent-encoded."""

    def either(character: str) -> str:
        encoded = "".join(f"%{byte:02x}" for byte in character.encode("utf-8", "surrogateescape"))
        return f"(?:{re.escape(character)}|(?i:{encoded}))"

    return "".join(map(either, secret))
