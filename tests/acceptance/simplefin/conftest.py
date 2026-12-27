"""A new app for each of these tests, with new books and a new stand-in for SimpleFIN.

What the app knows about the banks is outside the books, so filling them anew isn't enough here.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from dev.fakes import simplefin

from ..conftest import LiveStack, run_live_stack
from ..driver import App, Folder
from .bank import Bank, SimpleFIN


@pytest.fixture
def settings() -> dict[str, str]:
    """More of the app's settings. They count from its next start."""
    return {}


@pytest.fixture
def live_stack(
    tmp_path: Path, request: pytest.FixtureRequest, settings: dict[str, str]
) -> Iterator[LiveStack]:
    name = re.sub(r"\W+", "-", request.node.name).strip("-")
    with run_live_stack(
        tmp_path / "stack",
        books=tmp_path / "stack" / "books",
        log_filename=f"simplefin/{name}.log",
        settings=settings,
    ) as stack:
        yield stack


@pytest.fixture
def bank(live_stack: LiveStack, app: App, books: Folder) -> Iterator[Bank]:
    with httpx.Client(base_url=live_stack.simplefin_url, timeout=30.0) as control:
        yield Bank(control, app, books)


@pytest.fixture
def elsewhere(tmp_path: Path) -> Iterator[SimpleFIN]:
    """Another SimpleFIN, at an address the app has no business asking."""
    server = simplefin.make_server("127.0.0.1", 0, tmp_path / "elsewhere.json")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{int(server.server_address[1])}"
    try:
        with httpx.Client(base_url=url, timeout=30.0) as control:
            yield SimpleFIN(control)
    finally:
        server.shutdown()
        server.server_close()
