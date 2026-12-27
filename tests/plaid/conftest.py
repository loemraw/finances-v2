"""The real app and Plaid's real sandbox, with `dev/fakes/plaid.py` between the two.

It takes a while until the sandbox has a new bank's history. So most tests start with a copy of an
app that has its banks already, and connect none themselves. Every connection is removed at the
end, also if a test failed.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from dev.fakes import plaid as pass_through
from tests.acceptance.conftest import run_live_stack
from tests.acceptance.driver import App

from .banks import PLATYPUS, TARTAN, Banks, Between, account, left, shares

KEYS = ("PLAID_CLIENT_ID_FILE", "PLAID_SECRET_FILE")


@pytest.fixture(scope="session", autouse=True)
def keys() -> dict[str, str]:
    """Where the keys are. What's in them is only for the app."""
    missing = [
        name for name in KEYS if not Path(os.environ.get(name) or "/-").is_file()
    ]
    if missing:
        pytest.exit(
            f"These tests need Plaid's sandbox. Set {' and '.join(missing)} to a file with "
            "the client id and one with the sandbox secret from dashboard.plaid.com.",
            returncode=1,
        )
    return {name: str(Path(os.environ[name]).resolve()) for name in KEYS}


@contextmanager
def run_between() -> Iterator[Between]:
    server = pass_through.make_server("127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{int(server.server_address[1])}"
    try:
        with httpx.Client(base_url=url, timeout=90.0) as control:
            between = Between(control)
            try:
                yield between
            finally:
                between.works()
                between.remove_all()
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def run_app(
    workdir: Path, name: str, between: Between, settings: dict[str, str]
) -> Iterator[Banks]:
    """It must never have given away a secret by the end."""
    heard: list[str] = []

    def listen(response: httpx.Response) -> None:
        response.read()
        heard.append(f"{response.headers}\n{response.text}")

    log_name = re.sub(r"\W+", "-", name).strip("-")
    hooks = {"response": [listen]}
    with (
        run_live_stack(
            workdir,
            books=workdir / "books",
            log_filename=f"plaid/{log_name}.log",
            settings={"PLAID_BASE_URL": between.url, **settings},
        ) as stack,
        httpx.Client(base_url=stack.app_url, timeout=180, event_hooks=hooks) as client,
        httpx.Client(base_url=stack.simplefin_url, timeout=30) as simplefin,
    ):
        app = App(client, stack.books)
        banks = Banks(simplefin, app, stack.books, between, stack, heard)
        yield banks
        banks.nothing_leaked()


@pytest.fixture
def new_app(
    tmp_path: Path, request: pytest.FixtureRequest, keys: dict[str, str]
) -> Iterator[Banks]:
    """One that knows no bank yet. A test with this one connects its own."""
    with (
        run_between() as between,
        run_app(tmp_path / "stack", request.node.name, between, keys) as banks,
    ):
        try:
            yield banks
        finally:
            # A connection can only be removed once the app has asked what became of it.
            between.works()
            banks.app.client.post("/api/connections/plaid/links/finish", json={})


@pytest.fixture(scope="session")
def connected(
    tmp_path_factory: pytest.TempPathFactory, keys: dict[str, str]
) -> Iterator[tuple[Path, Between]]:
    """An app with two banks that have all their history. None of their accounts is in yet."""
    workdir = tmp_path_factory.mktemp("connected") / "stack"
    with run_between() as between:
        with run_app(workdir, "connected", between, keys) as banks:
            day = banks.day
            banks.connect_at(
                PLATYPUS,
                account(
                    *("Checking", "depository", 1000.10),
                    left(-2350, "Birch & Co", day(-20)),
                    left(86.4, "Green Basket", day(-12), day(-10)),
                    left(5.5, "Tea Stall", day(-8)),
                    left(5.5, "Tea Stall", day(-8)),
                    left(1200, "Home Lender", day(-7)),
                    left(200, "To savings", day(-6)),
                    left(75, "To travel", day(-5)),
                    left(33, "To the other app", day(-4)),
                    left(9.99, "Late Kiosk", day(-3)),
                ),
                account(
                    *("Savings", "depository", 5000.01),
                    left(-100, "Old gift", day(-45)),
                    left(-200, "From checking", day(-5)),
                    left(-1.01, "Thanks", day(-3)),
                    subtype="savings",
                ),
                account(
                    *("Card", "credit", 300.25),
                    left(40.1, "Shoes", day(-6), day(-4)),
                    left(-15, "Shoes back", day(-3)),
                ),
                account("Mortgage", "loan", 250000.5),
                account(
                    *("Brokerage", "investment", 5000.13),
                    holdings=[
                        shares("VTI", 12.3456, 104.9967),
                        shares("SPAXX", 1200.25, 1),
                        shares("CUR:USD", 33.33, 1),
                    ],
                ),
            )
            travel = account(
                *("Travel", "depository", 400),
                left(-75, "From everyday", day(-4)),
                left(12, "Ferry", day(-3)),
            )
            banks.connect_at(TARTAN, travel)
            between.wait_for_history(0)
            between.wait_for_history(1)
        yield workdir, between


@pytest.fixture
def banks(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    connected: tuple[Path, Between],
    keys: dict[str, str],
) -> Iterator[Banks]:
    """A copy of that app, so that nothing is left of the test before. A test may add settings."""
    workdir, between = connected
    settings = {**keys, **getattr(request, "param", {})}
    shutil.copytree(workdir, tmp_path / "stack")
    try:
        with run_app(tmp_path / "stack", request.node.name, between, settings) as banks:
            yield banks
    finally:
        between.works()
