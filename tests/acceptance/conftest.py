"""Starts the real app on books in a temporary folder, with local fakes for the banks."""

from __future__ import annotations

import base64
import os
import secrets
import shutil
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from types import MappingProxyType

import httpx
import pytest

from dev.fakes import simplefin

from .driver import App, Folder

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT / "backend"
FRONTEND_BUILD = ROOT / "frontend" / "build"
LOG_DIR = ROOT / ".local" / "ci-artifacts"

# Another address that may use the API, through CORS_ORIGINS.
TRUSTED_ORIGIN = "http://trusted.example:5180"


@dataclass(frozen=True)
class LiveStack:
    app_url: str
    simplefin_url: str
    log_path: Path
    books: Folder
    workdir: Path  # everything the app and the stand-ins for the banks keep
    connections: Path  # where the app keeps its access to banks
    restart: Callable[[], None]
    stop: Callable[..., bool]

    def client(self) -> httpx.Client:
        return httpx.Client(base_url=self.app_url, timeout=30.0)


def hledger_program() -> str:
    """HLEDGER_BIN, else the one that scripts/install-hledger installs."""
    named = os.environ.get("HLEDGER_BIN")
    program = shutil.which(named or ROOT / ".local" / "bin" / "hledger")
    if program is None:
        pytest.fail(
            f"hledger isn't at {named or '.local/bin/hledger'}. Run scripts/install-hledger, "
            "or set HLEDGER_BIN to an hledger 2 you already have."
        )
    return program


@cache
def server_time_zone() -> str:
    """One where today is another day than in UTC, and midnight is at least two hours away.

    It stays the same for the whole run, as some tests share what others have set up.

    So the tests can't run into midnight, and they notice when the app uses the wrong day.
    """
    behind = datetime.now(UTC).hour < 10
    # These names have the sign the other way round: the first is UTC-12, the second UTC+14.
    return "Etc/GMT+12" if behind else "Etc/GMT-14"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_ready(
    url: str, process: subprocess.Popen[bytes], log_path: Path, timeout: float = 20.0
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and process.poll() is None:
        try:
            if httpx.get(url, timeout=1.0).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    log = log_path.read_text(encoding="utf-8", errors="replace")[-3000:]
    raise RuntimeError(
        f"The app did not become ready at {url}. Its log ends with:\n{log}"
    )


def _secret_file(path: Path, content: str) -> None:
    path.write_text(content + "\n", encoding="utf-8")
    path.chmod(0o600)


@contextmanager
def run_live_stack(
    workdir: Path,
    *,
    books: Path,
    log_filename: str,
    settings: Mapping[str, str] = MappingProxyType({}),
) -> Iterator[LiveStack]:
    """The app on the folder `books`, which may be missing, empty, or hold books.

    It has no keys for Plaid, unless they're in the settings. Those are read at every start, so
    a test can change them and restart the app. It syncs by itself only with SYNC_TIMES.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    program = hledger_program()
    time_zone = server_time_zone()

    # In a fixed place, so that CI can upload the logs of a failed run.
    log_path = LOG_DIR / log_filename
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.unlink(missing_ok=True)

    simplefin_server = simplefin.make_server("127.0.0.1", 0, workdir / "simplefin.json")
    threading.Thread(target=simplefin_server.serve_forever, daemon=True).start()
    simplefin_url = f"http://127.0.0.1:{int(simplefin_server.server_address[1])}"

    port = _free_port()
    fernet_key = workdir / "fernet.key"
    if not fernet_key.exists():
        key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
        _secret_file(fernet_key, key)
    inherited = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("PLAID_") and name != "DATABASE_URL"
    }
    env = {
        **inherited,
        "PYTHONPATH": str(ROOT),
        "BOOKS_DIR": str(books),
        "HLEDGER_BIN": program,
        "TZ": time_zone,
        "CORS_ORIGINS": TRUSTED_ORIGIN,
        "WEB_DIR": str(FRONTEND_BUILD),
        "CONNECTIONS_DIR": str(workdir / "connections"),
        "SIMPLEFIN_BASE_URL": simplefin_url,
        # Nothing answers there, so no test can reach Plaid by mistake.
        "PLAID_BASE_URL": "http://127.0.0.1:9",
        "FERNET_KEY_FILE": str(fernet_key),
        "SYNC_TIMES": "",
    }

    app_url = f"http://127.0.0.1:{port}"
    running: list[subprocess.Popen[bytes]] = []

    def stop(*, at_once: bool = False, timeout: float = 5) -> bool:
        """End it, `at_once` or after what it's doing. Returns whether it ended by itself."""
        by_itself = True
        while running:
            process = running.pop()
            if not at_once:
                process.terminate()
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout)
                    continue
            by_itself = False
            os.killpg(process.pid, signal.SIGKILL)  # with everything it has started
            process.wait()
        return by_itself

    def restart() -> None:
        stop()
        with log_path.open("ab") as log:
            process = subprocess.Popen(
                ["uv", "run", "--project", str(BACKEND_DIR), "uvicorn", "app.main:app"]
                + ["--host", "127.0.0.1", "--port", str(port)],
                cwd=BACKEND_DIR,
                env={**env, **settings},
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        running.append(process)
        _wait_ready(f"{app_url}/api/health", process, log_path)

    try:
        restart()
        yield LiveStack(
            app_url=app_url,
            simplefin_url=simplefin_url,
            log_path=log_path,
            books=Folder(books, program, time_zone),
            workdir=workdir,
            connections=workdir / "connections",
            restart=restart,
            stop=stop,
        )
    finally:
        stop()
        simplefin_server.shutdown()
        simplefin_server.server_close()


@pytest.fixture(scope="session")
def live_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveStack]:
    """One running app for almost every test, started on a folder that didn't exist."""
    workdir = tmp_path_factory.mktemp("stack")
    with run_live_stack(
        workdir, books=workdir / "books", log_filename="acceptance-backend.log"
    ) as stack:
        yield stack


@pytest.fixture
def books(live_stack: LiveStack) -> Folder:
    """The folder of the running app. A test calls `books.fill` first, which replaces what
    the test before it left there, the way someone would by hand."""
    return live_stack.books


@pytest.fixture
def app(live_stack: LiveStack) -> Iterator[App]:
    with live_stack.client() as client:
        yield App(client, live_stack.books)
