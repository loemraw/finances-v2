"""Black-box acceptance test harness booting the real isolated stack on ephemeral ports."""

from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet

from dev.fakes import plaid, simplefin

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT / "backend"
FRONTEND_BUILD = ROOT / "frontend" / "build"


@dataclass(frozen=True)
class LiveStack:
    app_url: str
    simplefin_url: str
    plaid_url: str
    log_path: Path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_ready(url: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(url, timeout=1.0)
            if resp.status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.15)
    raise RuntimeError(f"Service did not become ready at {url}")


@contextmanager
def run_live_stack(
    tmp_path_factory: pytest.TempPathFactory,
    *,
    seed_profile: str = "realistic",
    log_filename: str = "acceptance-backend.log",
    plaid_configured: bool = True,
    workdir: Path | None = None,
) -> Iterator[LiveStack]:
    is_reused = workdir is not None
    if workdir is None:
        workdir = tmp_path_factory.mktemp(f"acceptance_stack_{seed_profile}")
    db_path = workdir / "app.db"
    db_existed = is_reused and db_path.exists()
    key_path = workdir / "fernet.key"
    if not key_path.exists():
        key_path.write_text(
            Fernet.generate_key().decode("utf-8") + "\n", encoding="utf-8"
        )

    # Save backend logs in a predictable path so CI can upload them on failure.
    log_dir = ROOT / ".local" / "ci-artifacts"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / log_filename

    sfin_srv = simplefin.make_server("127.0.0.1", 0, workdir / "simplefin.json")
    plaid_srv = plaid.make_server("127.0.0.1", 0, workdir / "plaid.json")
    sfin_port = int(sfin_srv.server_address[1])
    plaid_port = int(plaid_srv.server_address[1])

    sfin_thread = threading.Thread(target=sfin_srv.serve_forever, daemon=True)
    plaid_thread = threading.Thread(target=plaid_srv.serve_forever, daemon=True)
    sfin_thread.start()
    plaid_thread.start()

    app_port = _free_port()
    env = os.environ.copy()
    env.pop("PLAID_CLIENT_ID_FILE", None)
    env.pop("PLAID_SECRET_FILE", None)
    env.pop("PLAID_REDIRECT_URI", None)
    env.update(
        {
            "PYTHONPATH": str(ROOT),
            "DATABASE_URL": f"sqlite:///{db_path}",
            "FERNET_KEY_FILE": str(key_path),
            "SIMPLEFIN_BASE_URL": f"http://127.0.0.1:{sfin_port}",
            "PLAID_BASE_URL": f"http://127.0.0.1:{plaid_port}",
            "WEB_DIR": str(FRONTEND_BUILD),
        }
    )
    if plaid_configured:
        plaid_client_id_path = workdir / "plaid_client_id"
        plaid_secret_path = workdir / "plaid_secret"
        if not plaid_client_id_path.exists():
            plaid_client_id_path.write_text(
                "acceptance-plaid-client-id\n", encoding="utf-8"
            )
            plaid_client_id_path.chmod(0o600)
        if not plaid_secret_path.exists():
            plaid_secret_path.write_text(
                "acceptance-plaid-secret-key\n", encoding="utf-8"
            )
            plaid_secret_path.chmod(0o600)
        env["PLAID_CLIENT_ID_FILE"] = str(plaid_client_id_path)
        env["PLAID_SECRET_FILE"] = str(plaid_secret_path)

    subprocess.run(
        ["uv", "run", "--project", str(BACKEND_DIR), "alembic", "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        check=True,
    )
    if not db_existed:
        subprocess.run(
            [
                "uv",
                "run",
                "--project",
                str(BACKEND_DIR),
                "python",
                "-m",
                "app.services.seed",
                "--profile",
                seed_profile,
                "--as-of",
                "2026-12-16T12:00:00Z",
            ],
            cwd=str(BACKEND_DIR),
            env=env,
            check=True,
        )

    log_fh = log_path.open("wb")
    proc = subprocess.Popen(
        [
            "uv",
            "run",
            "--project",
            str(BACKEND_DIR),
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(app_port),
        ],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
    )
    log_fh.close()

    app_url = f"http://127.0.0.1:{app_port}"
    try:
        _wait_ready(f"{app_url}/api/health")
        yield LiveStack(
            app_url=app_url,
            simplefin_url=f"http://127.0.0.1:{sfin_port}",
            plaid_url=f"http://127.0.0.1:{plaid_port}",
            log_path=log_path,
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        sfin_srv.shutdown()
        sfin_srv.server_close()
        plaid_srv.shutdown()
        plaid_srv.server_close()


@pytest.fixture(scope="module")
def live_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveStack]:
    with run_live_stack(
        tmp_path_factory,
        seed_profile="realistic",
        log_filename="acceptance-backend.log",
    ) as stack:
        yield stack


@pytest.fixture(scope="module")
def empty_live_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveStack]:
    with run_live_stack(
        tmp_path_factory,
        seed_profile="empty",
        log_filename="acceptance-backend-empty.log",
    ) as stack:
        yield stack
