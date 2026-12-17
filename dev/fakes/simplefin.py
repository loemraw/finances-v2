"""Thin local HTTP boundary fake for SimpleFIN Bridge v2.

Provides `/_health`, `/_control/reset`, `/_control/fail`, `/_control/set-state`, and
`/accounts` (SimpleFIN v2 payload). Extend with domain fixtures as sync features are built.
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
        "errors": [],
        "accounts": [],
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
    class SimpleFINHandler(BaseHTTPRequestHandler):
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

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/_health":
                self._send_json(200, {"status": "ok", "fake": "simplefin"})
                return
            if path in ("/accounts", "/simplefin/accounts"):
                state = load_state(state_path)
                fail = state.get("fail")
                if fail == "network":
                    self.connection.close()
                    return
                if fail in ("401", "403", "500"):
                    self._send_json(
                        int(fail), {"error": f"Simulated SimpleFIN HTTP {fail}"}
                    )
                    return
                self._send_json(
                    200,
                    {
                        "errors": state.get("errors", []),
                        "accounts": state.get("accounts", []),
                    },
                )
                return
            self._send_json(404, {"error": f"Unknown path: {path}"})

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
                for key in ("accounts", "errors", "fail"):
                    if key in body:
                        state[key] = body[key]
                save_state(state_path, state)
                self._send_json(200, {"status": "updated"})
                return
            self._send_json(404, {"error": f"Unknown control path: {path}"})

    return SimpleFINHandler


def make_server(host: str, port: int, state_path: Path) -> ThreadingHTTPServer:
    load_state(state_path)
    return ThreadingHTTPServer((host, port), build_handler(state_path))
