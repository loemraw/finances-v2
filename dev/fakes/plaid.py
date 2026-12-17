"""Thin local HTTP boundary fake for Plaid REST endpoints.

Provides `/_health`, `/_control/reset`, `/_control/fail`, `/_control/set-state`, and
`/accounts/get`, `/transactions/sync`, `/investments/holdings/get`.
"""

from __future__ import annotations

import json
import os
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


def default_state() -> dict[str, Any]:
    return {
        "fail": None,
        "item": {"item_id": "item-local", "institution_name": "Local Fake Institution"},
        "accounts": [],
        "transactions": [],
        "holdings": [],
        "securities": [],
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        state = default_state()
        save_state(path, state)
        return state
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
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


def build_handler(state_path: Path) -> type[BaseHTTPRequestHandler]:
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

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            body: dict[str, Any] = json.loads(raw.decode("utf-8"))
            return body

        def _maybe_fail(self, state: dict[str, Any]) -> bool:
            fail = state.get("fail")
            if fail == "network":
                self.connection.close()
                return True
            if fail in ("401", "403", "500"):
                self._send_json(
                    int(fail),
                    {
                        "error_type": "API_ERROR",
                        "error_code": f"SIMULATED_{fail}",
                        "error_message": f"Simulated Plaid HTTP {fail}",
                    },
                )
                return True
            return False

        def do_GET(self) -> None:
            if self.path.split("?", 1)[0] == "/_health":
                self._send_json(200, {"status": "ok", "fake": "plaid"})
                return
            self._send_json(404, {"error": f"Unknown GET path: {self.path}"})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            body = self._read_json()

            if path == "/_control/reset":
                save_state(state_path, default_state())
                self._send_json(200, {"status": "reset"})
                return
            if path == "/_control/fail":
                state = load_state(state_path)
                state["fail"] = body.get("mode")
                save_state(state_path, state)
                self._send_json(200, {"fail": state["fail"]})
                return
            if path == "/_control/set-state":
                state = load_state(state_path)
                for key in (
                    "item",
                    "accounts",
                    "transactions",
                    "holdings",
                    "securities",
                    "fail",
                ):
                    if key in body:
                        state[key] = body[key]
                save_state(state_path, state)
                self._send_json(200, {"status": "updated"})
                return

            state = load_state(state_path)
            if self._maybe_fail(state):
                return

            if path == "/accounts/get":
                self._send_json(
                    200, {"accounts": state["accounts"], "item": state["item"]}
                )
                return
            if path == "/transactions/sync":
                self._send_json(
                    200,
                    {
                        "added": state["transactions"],
                        "modified": [],
                        "removed": [],
                        "next_cursor": "cursor-local",
                        "has_more": False,
                    },
                )
                return
            if path == "/investments/holdings/get":
                self._send_json(
                    200,
                    {
                        "accounts": state["accounts"],
                        "holdings": state["holdings"],
                        "securities": state["securities"],
                    },
                )
                return
            self._send_json(404, {"error": f"Unknown Plaid endpoint: {path}"})

    return PlaidHandler


def make_server(host: str, port: int, state_path: Path) -> ThreadingHTTPServer:
    load_state(state_path)
    return ThreadingHTTPServer((host, port), build_handler(state_path))
