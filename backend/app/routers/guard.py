"""Keeps other websites from changing the books through the browser of someone who is here."""

from __future__ import annotations

from collections.abc import Collection
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_READING = {"GET", "HEAD", "OPTIONS"}


class WriteGuard:
    """Refuses writes that come from another site's page, or that aren't JSON.

    A browser says which site a write comes from, and a page elsewhere can't change that.
    """

    def __init__(self, app: ASGIApp, *, allowed_origins: Collection[str]) -> None:
        self._app = app
        self._allowed = frozenset(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in _READING:
            headers = Headers(scope=scope)
            if refusal := self._refusal(headers):
                await refusal(scope, receive, send)
                return
        await self._app(scope, receive, send)

    def _refusal(self, headers: Headers) -> JSONResponse | None:
        origin = headers.get("origin")
        is_ours = origin is None or origin in self._allowed
        if origin is not None and not is_ours and urlsplit(origin).netloc != headers.get("host"):
            detail = "Changes can only be made from the app's own pages."
            return JSONResponse({"detail": detail}, 403)
        content_type = headers.get("content-type", "")
        has_body = headers.get("content-length", "0") != "0" or "transfer-encoding" in headers
        is_json = content_type.partition(";")[0].strip().lower() == "application/json"
        if (content_type or has_body) and not is_json:
            return JSONResponse({"detail": "Changes have to be sent as JSON."}, 415)
        return None
