"""The connections to banks: their access, encrypted, and what the banks last said.

They live outside the books, so neither the books nor their history ever hold an access. Each
connection has two files in CONNECTIONS_DIR: `<id>.access`, encrypted with the app's key, and
`<id>.json` with everything else. A connection is there as soon as its access is.
"""

from __future__ import annotations

import os
import re
import secrets
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Lock

from pydantic import BaseModel, Field

from ..config import Settings
from ..crypto import SecretConfigurationError, decrypt_secret, encrypt_secret
from .errors import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
)

_ID_RE = re.compile(r"[0-9a-f]{12}")
# SimpleFIN allows about 24 a day, and turns the access off when an app goes far over.
MOST_REQUESTS = 20
_A_DAY = timedelta(hours=24)


class Problem(BaseModel):
    message: str
    url: str | None = None


class KeptAccount(BaseModel):
    """What the bank last said about one of its accounts, with the sign it gave."""

    name: str
    bank: str
    asset: str
    # The last ones that could be read. None together, if there never were any.
    balance: Decimal | None
    day: str | None
    holdings: int
    problem: Problem | None = None
    # Whether the bank's last answer had it.
    is_listed: bool = True


class Kept(BaseModel):
    """What's known about a connection, besides its access."""

    name: str = "SimpleFIN"
    synced: datetime | None = None
    problem: Problem | None = None
    requests: list[datetime] = Field(default_factory=list)
    accounts: dict[str, KeptAccount] = Field(default_factory=dict)  # by the bank's ids


class Connection:
    """One connection, while nothing else uses it."""

    def __init__(self, folder: Path, connection_id: str, key_file: Path | None) -> None:
        self.id = connection_id
        self._access_file = folder / f"{connection_id}.access"
        self._kept_file = folder / f"{connection_id}.json"
        self._key_file = key_file
        self.kept = _read_kept(self._kept_file)

    def access(self) -> str:
        with _explained():
            return decrypt_secret(self._access_file.read_text("ascii"), self._key_file)

    def store_access(self, access: str) -> None:
        with _explained():
            _write_private(self._access_file, encrypt_secret(access, self._key_file))

    def save(self) -> None:
        with _explained():
            _write_private(self._kept_file, self.kept.model_dump_json(indent=1))

    def count_request(self, *, needed: int = 1) -> None:
        """Count one more request, before it's made. Raises unless `needed` of them are allowed."""
        now = datetime.now(UTC)
        recent = sorted(at for at in self.kept.requests if at > now - _A_DAY)
        too_many = len(recent) + needed - MOST_REQUESTS
        if too_many > 0:
            works_again = recent[min(too_many, len(recent)) - 1] + _A_DAY
            local = works_again.astimezone() + timedelta(minutes=1)  # the seconds aren't shown
            raise TooManyRequestsError(
                "SimpleFIN allows only so many requests a day. Sync works again on "
                f"{local:%b} {local.day} at {local:%H:%M}.",
                works_again=works_again,
            )
        self.kept.requests = [*recent, now]
        self.save()

    def remove(self) -> None:
        with _explained():
            self._access_file.unlink(missing_ok=True)
            self._kept_file.unlink(missing_ok=True)


class Connections:
    def __init__(self, settings: Settings) -> None:
        self._folder = settings.connections_dir
        self._key_file = settings.fernet_key_file
        self._in_use: dict[str, Lock] = {}

    def make_sure_it_can_store(self) -> None:
        """Try what storing an access takes. A setup token works only once, so this comes first."""
        with _explained():
            self._folder.mkdir(0o700, parents=True, exist_ok=True)
            self._folder.chmod(0o700)
            probe = self._folder / ".probe"
            _write_private(probe, encrypt_secret("x" * 1000, self._key_file))
            probe.unlink()

    def add(self, access: str) -> str:
        """Store the access to a new connection, and return the id of that."""
        connection_id = f"{int(time.time()):08x}{secrets.token_hex(2)}"  # so they sort by age
        Connection(self._folder, connection_id, self._key_file).store_access(access)
        return connection_id

    def ids(self) -> list[str]:
        """The oldest one first."""
        with _explained():
            names = [path.stem for path in self._folder.glob("*.access")]
        return sorted(filter(_ID_RE.fullmatch, names))

    def kept(self, connection_id: str) -> Kept:
        """What's known about a connection right now, also while it's in use."""
        return _read_kept(self._folder / f"{connection_id}.json")

    @contextmanager
    def using(self, connection_id: str) -> Iterator[Connection]:
        """Have a connection to oneself. Raises if something else is using it."""
        self._find(connection_id)
        lock = self._in_use.setdefault(connection_id, Lock())
        if not lock.acquire(blocking=False):
            raise ConflictError("This connection is syncing right now. Wait until it's done.")
        try:
            self._find(connection_id)  # it may have been removed just before
            yield Connection(self._folder, connection_id, self._key_file)
        finally:
            lock.release()

    def _find(self, connection_id: str) -> None:
        if connection_id not in self.ids():
            raise NotFoundError("There's no such connection.")


def _read_kept(file: Path) -> Kept:
    with _explained():
        try:
            return Kept.model_validate_json(file.read_bytes())
        except FileNotFoundError:
            return Kept()


def _write_private(file: Path, text: str) -> None:
    """Replace a file at once, so that a kill leaves either the old or the new one."""
    descriptor, name = tempfile.mkstemp(dir=file.parent, prefix=".new-")  # only for its owner
    staged = Path(name)
    try:
        with open(descriptor, "w", encoding="utf-8") as opened:
            opened.write(text)
            opened.flush()
            os.fsync(opened.fileno())
        staged.replace(file)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    folder = os.open(file.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


@contextmanager
def _explained() -> Iterator[None]:
    """A missing key or a full disk, told without any path or content."""
    try:
        yield
    except SecretConfigurationError:
        raise ServiceUnavailableError(
            "The app's key for encrypting the access to banks is missing, or it isn't the right "
            "one. Look at FERNET_KEY_FILE."
        ) from None
    except OSError as exc:
        raise ServiceUnavailableError(
            f"What the app keeps about the banks couldn't be read or saved: {exc.strerror}"
        ) from None
