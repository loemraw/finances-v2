"""Thin local HTTP boundary fake for Plaid REST endpoints.

Control endpoints:
  GET  /_health
  GET  /_control/requests          recorded Plaid API requests, in order
  POST /_control/reset             restore default state and clear recorded requests
  POST /_control/clear-requests    clear recorded requests only
  POST /_control/fail              legacy global failure mode ("401", "403", "500", "network")
  POST /_control/set-state         merge legacy single-item keys, `institutions`,
                                   `public_tokens`, `items`, and `endpoint_errors`

Plaid endpoints: /link/token/create, /item/public_token/exchange, /item/get,
/institutions/get_by_id, /accounts/get, /accounts/balance/get, /investments/holdings/get,
/transactions/sync, /item/remove.

Requests carrying an `access_token` registered under `items` use that item's state; any
other request falls back to the legacy top-level single-item keys.

An item's `endpoint_delays` ({path: seconds}) holds back an answer that is already decided:
the request is recorded first, and other requests are answered meanwhile.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

LEGACY_KEYS = ("item", "accounts", "transactions", "holdings", "securities", "fail")
MERGED_KEYS = (
    *LEGACY_KEYS,
    "institutions",
    "public_tokens",
    "items",
    "endpoint_errors",
)


def default_state() -> dict[str, Any]:
    return {
        "fail": None,
        "item": {"item_id": "item-local", "institution_name": "Local Fake Institution"},
        "accounts": [],
        "transactions": [],
        "holdings": [],
        "securities": [],
        "institutions": {},
        "public_tokens": {},
        "items": {},
        "endpoint_errors": {},
        "requests": [],
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        state = default_state()
        save_state(path, state)
        return state
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    for key, value in default_state().items():
        loaded.setdefault(key, value)
    return loaded


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.flush()
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _request_id() -> str:
    return f"req-{uuid.uuid4().hex[:12]}"


def _plaid_error(
    error_type: str, error_code: str, error_message: str
) -> dict[str, Any]:
    return {
        "error_type": error_type,
        "error_code": error_code,
        "error_message": error_message,
        "display_message": None,
        "request_id": _request_id(),
    }


class _Reply:
    """A response decided while holding the state lock, sent after releasing it."""

    def __init__(
        self, status: int = 200, payload: dict[str, Any] | None = None
    ) -> None:
        self.status = status
        self.payload = payload
        self.drop_connection = False

    @classmethod
    def network(cls) -> _Reply:
        reply = cls()
        reply.drop_connection = True
        return reply

    @classmethod
    def error(
        cls, status: int, error_type: str, error_code: str, message: str
    ) -> _Reply:
        return cls(status, _plaid_error(error_type, error_code, message))


def _error_reply(spec: dict[str, Any]) -> _Reply:
    if spec.get("mode") == "network":
        return _Reply.network()
    return _Reply.error(
        int(spec.get("status", 400)),
        str(spec.get("error_type", "API_ERROR")),
        str(spec.get("error_code", "INTERNAL_SERVER_ERROR")),
        str(spec.get("error_message", "Simulated Plaid error")),
    )


def _take_error(errors: dict[str, Any] | None, path: str) -> _Reply | None:
    """Return the configured fault for path, consuming it when marked `once`."""
    if not errors or path not in errors:
        return None
    spec = errors[path]
    if spec.get("once"):
        del errors[path]
    return _error_reply(spec)


def _legacy_fail(state: dict[str, Any]) -> _Reply | None:
    fail = state.get("fail")
    if fail == "network":
        return _Reply.network()
    if fail in ("401", "403", "500"):
        return _Reply.error(
            int(fail), "API_ERROR", f"SIMULATED_{fail}", f"Simulated Plaid HTTP {fail}"
        )
    return None


def _answer_delay(state: dict[str, Any], path: str, body: dict[str, Any]) -> float:
    item_state = state["items"].get(str(body.get("access_token"))) or {}
    return float((item_state.get("endpoint_delays") or {}).get(path, 0))


def _handle_plaid(state: dict[str, Any], path: str, body: dict[str, Any]) -> _Reply:
    legacy = _legacy_fail(state)
    if legacy is not None:
        return legacy

    access_token = body.get("access_token")
    items: dict[str, Any] = state["items"]
    item_state: dict[str, Any] | None = (
        items.get(access_token) if isinstance(access_token, str) else None
    )

    if item_state is not None:
        if item_state.get("revoked"):
            return _Reply.error(
                400, "ITEM_ERROR", "ITEM_NOT_FOUND", "The requested item was not found."
            )
        fault = _take_error(item_state.get("endpoint_errors"), path)
        if fault is not None:
            return fault
    fault = _take_error(state["endpoint_errors"], path)
    if fault is not None:
        return fault

    source = item_state if item_state is not None else state
    item = dict(source.get("item") or {})
    rid = _request_id()

    if path == "/link/token/create":
        if not body.get("client_id") or not body.get("secret"):
            return _Reply.error(
                400,
                "INVALID_INPUT",
                "INVALID_API_KEYS",
                "invalid client_id or secret provided",
            )
        return _Reply(
            200,
            {
                "link_token": f"link-sandbox-{uuid.uuid4().hex}",
                "expiration": "2099-01-01T00:00:00Z",
                "request_id": rid,
            },
        )
    if path == "/item/public_token/exchange":
        public_token = str(body.get("public_token") or "")
        mapped = state["public_tokens"].get(public_token)
        if mapped is None:
            mapped = {
                "access_token": f"access-sandbox-{public_token}",
                "item_id": f"item-{public_token}",
            }
        return _Reply(
            200,
            {
                "access_token": mapped["access_token"],
                "item_id": mapped["item_id"],
                "request_id": rid,
            },
        )
    if path == "/institutions/get_by_id":
        institution = state["institutions"].get(body.get("institution_id"))
        if institution is None:
            return _Reply.error(
                400,
                "INVALID_INPUT",
                "INVALID_INSTITUTION",
                "invalid institution_id provided",
            )
        return _Reply(200, {"institution": institution, "request_id": rid})
    if path == "/item/get":
        return _Reply(200, {"item": item, "request_id": rid})
    if path in ("/accounts/get", "/accounts/balance/get"):
        return _Reply(
            200,
            {"accounts": source.get("accounts", []), "item": item, "request_id": rid},
        )
    if path == "/investments/holdings/get":
        return _Reply(
            200,
            {
                "accounts": source.get("accounts", []),
                "holdings": source.get("holdings", []),
                "securities": source.get("securities", []),
                "item": item,
                "request_id": rid,
            },
        )
    if path == "/transactions/sync":
        return _transactions_sync(source, body, rid)
    if path == "/item/remove":
        if item_state is not None:
            item_state["revoked"] = True
        return _Reply(200, {"request_id": rid})
    return _Reply(404, {"error": f"Unknown Plaid endpoint: {path}"})


def _transactions_sync(
    source: dict[str, Any], body: dict[str, Any], rid: str
) -> _Reply:
    cursor = body.get("cursor") or ""
    pages: dict[str, Any] | None = source.get("sync_pages")
    if pages is None:
        return _Reply(
            200,
            {
                "added": source.get("transactions", []),
                "modified": [],
                "removed": [],
                "next_cursor": "cursor-local",
                "has_more": False,
                "request_id": rid,
            },
        )
    page = pages.get(cursor)
    if page is None:
        # A cursor past the last configured page means nothing new happened upstream.
        return _Reply(
            200,
            {
                "added": [],
                "modified": [],
                "removed": [],
                "next_cursor": cursor,
                "has_more": False,
                "request_id": rid,
            },
        )
    if int(page.get("mutation_fail_times") or 0) > 0:
        page["mutation_fail_times"] = int(page["mutation_fail_times"]) - 1
        return _Reply.error(
            400,
            "TRANSACTIONS_ERROR",
            "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION",
            "Underlying transaction data changed since last page was fetched.",
        )
    error_spec = page.get("error")
    if error_spec is not None:
        if error_spec.get("once"):
            del page["error"]
        return _error_reply(error_spec)
    return _Reply(
        200,
        {
            "added": page.get("added", []),
            "modified": page.get("modified", []),
            "removed": page.get("removed", []),
            "next_cursor": page.get("next_cursor", cursor),
            "has_more": bool(page.get("has_more", False)),
            "request_id": rid,
        },
    )


def build_handler(state_path: Path) -> type[BaseHTTPRequestHandler]:
    lock = threading.Lock()

    class PlaidHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_reply(self, reply: _Reply) -> None:
            if reply.drop_connection:
                self.close_connection = True
                self.connection.close()
                return
            self._send_json(reply.status, reply.payload or {})

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            parsed = json.loads(raw.decode("utf-8") or "{}")
            return parsed if isinstance(parsed, dict) else {}

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/_health":
                self._send_json(200, {"status": "ok", "fake": "plaid"})
                return
            if path == "/_control/requests":
                with lock:
                    state = load_state(state_path)
                self._send_json(200, {"requests": state["requests"]})
                return
            self._send_json(404, {"error": f"Unknown GET path: {self.path}"})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            body = self._read_json()
            delay = 0.0

            with lock:
                if path == "/_control/reset":
                    save_state(state_path, default_state())
                    reply = _Reply(200, {"status": "reset"})
                elif path == "/_control/clear-requests":
                    state = load_state(state_path)
                    state["requests"] = []
                    save_state(state_path, state)
                    reply = _Reply(200, {"status": "cleared"})
                elif path == "/_control/fail":
                    state = load_state(state_path)
                    state["fail"] = body.get("mode")
                    save_state(state_path, state)
                    reply = _Reply(200, {"fail": state["fail"]})
                elif path == "/_control/set-state":
                    state = load_state(state_path)
                    for key in MERGED_KEYS:
                        if key in body:
                            state[key] = body[key]
                    save_state(state_path, state)
                    reply = _Reply(200, {"status": "updated"})
                else:
                    state = load_state(state_path)
                    state["requests"].append(
                        {"method": "POST", "path": path, "body": body}
                    )
                    delay = _answer_delay(state, path, body)
                    reply = _handle_plaid(state, path, body)
                    save_state(state_path, state)

            if delay > 0:
                time.sleep(delay)

            self._send_reply(reply)

    return PlaidHandler


def make_server(host: str, port: int, state_path: Path) -> ThreadingHTTPServer:
    load_state(state_path)
    return ThreadingHTTPServer((host, port), build_handler(state_path))
