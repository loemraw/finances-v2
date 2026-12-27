"""What several test files need: a stand-in for SimpleFIN, and the real hledger."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from dev.fakes import simplefin

ROOT = Path(__file__).resolve().parent.parent.parent


@pytest.fixture
def bridge(tmp_path: Path) -> Iterator[httpx.Client]:
    """The stand-in for SimpleFIN."""
    srv = simplefin.make_server("127.0.0.1", 0, tmp_path / "sfin.json")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{srv.server_address[1]}") as http:
            yield http
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def hledger() -> str:
    program = shutil.which(os.environ.get("HLEDGER_BIN") or "") or shutil.which(
        ROOT / ".local" / "bin" / "hledger"
    )
    assert program, "Run scripts/install-hledger, or set HLEDGER_BIN."
    return program
