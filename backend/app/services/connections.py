"""The connections to banks: their access, encrypted, and what the banks last said.

They live outside the books, so neither the books nor their history ever hold an access. Each
connection has two files in CONNECTIONS_DIR: `<id>.access`, encrypted with the app's key, and
`<id>.json` with everything else. A connection is there as soon as its access is. A page at Plaid
that someone may still be at has one, `<id>.link`, encrypted too.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Literal

from pydantic import BaseModel, Field

from ..config import Settings
from ..crypto import SecretConfigurationError, decrypt_secret, encrypt_secret
from ..schemas import Kind, LastSyncOut, Provider
from .errors import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
)

logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"[0-9a-f]{12}")
# SimpleFIN allows about 24 a day, and turns the access off when an app goes far over.
MOST_REQUESTS = 20
_A_DAY = timedelta(hours=24)
_KEEP_LINKS = timedelta(hours=6)


# What only the person can do about a problem.
type Needs = Literal["login", "token", "renewal", "reconnecting"]


class Problem(BaseModel):
    message: str
    url: str | None = None  # where to do it, if it isn't in the app
    needs: Needs | None = None

    @property
    def needs_login(self) -> bool:
        """Which the app can ask for, at Plaid."""
        return self.needs == "login" and self.url is None


class Shared(BaseModel):
    """How an account came to a connection that was there already."""

    began: datetime  # it was no earlier than this
    found: datetime  # when the app first saw it there
    # When the bank had stopped listing it, if it was there before. What Plaid has from until then
    # says nothing about what came since.
    gone: date | None = None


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
    # See `BankAccount`.
    is_signed: bool = False
    kind: Kind | None = None
    last4: str | None = None
    # When a sync last got everything there was.
    synced: datetime | None = None
    # Whether the bank's last answer had it.
    is_listed: bool = True
    # The day it turned out that the bank doesn't have it any more.
    gone: date | None = None
    # Until all of its history is known to have been there. That's not the same as in the books,
    # because someone may bring in only some of it, undo that, and bring in more.
    shared: Shared | None = None


class Kept(BaseModel):
    """What's known about a connection, besides its access."""

    provider: Provider = "simplefin"
    name: str = "SimpleFIN"
    item: str | None = None  # what Plaid calls the connection
    synced: datetime | None = None
    last_sync: LastSyncOut | None = None
    # Whether something that was in the way of syncing is over, and none was tried since.
    wants_sync: bool = False
    problem: Problem | None = None
    requests: list[datetime] = Field(default_factory=list)
    accounts: dict[str, KeptAccount] = Field(default_factory=dict)  # by the bank's ids
    listed: datetime | None = None  # when the bank last said which accounts there are


class Connection:
    """One connection, while nothing else uses it."""

    def __init__(
        self, folder: Path, connection_id: str, key_file: Path | None, unsaved: dict[str, Kept]
    ) -> None:
        self.id = connection_id
        self._access_file = folder / f"{connection_id}.access"
        self._kept_file = folder / f"{connection_id}.json"
        self._key_file = key_file
        self._unsaved = unsaved
        self._has_asked = False
        self.kept = _read_kept(self._kept_file, unsaved)

    def access(self) -> str:
        with _explained():
            return decrypt_secret(self._access_file.read_text("ascii"), self._key_file)

    def store_access(self, access: str) -> None:
        with _explained():
            _write_private(self._access_file, encrypt_secret(access, self._key_file))

    def save(self) -> None:
        """Store what's known. If that fails, the app still knows it for as long as it runs."""
        self.keep_unsaved()
        with _explained():
            _write_private(self._kept_file, self.kept.model_dump_json(indent=1))
        del self._unsaved[self.id]

    def keep_unsaved(self) -> None:
        self._unsaved[self.id] = self.kept.model_copy(deep=True)

    def count_request(self, *, needed: int = 1) -> None:
        """Count one more request, before it's made. Raises unless `needed` of them are allowed."""
        now = datetime.now(UTC)
        is_ahead = any(at > now for at in self.kept.requests)  # the clock was wrong then
        recent = sorted(min(at, now) for at in self.kept.requests if at > now - _A_DAY)
        too_many = len(recent) + needed - MOST_REQUESTS
        if too_many > 0:
            if is_ahead:
                self.kept.requests = recent
                self.save()  # or they would never be a day old
            raise TooManyRequestsError(
                "SimpleFIN allows only so many requests a day.",
                works_again=recent[min(too_many, len(recent)) - 1] + _A_DAY,
                was_asked=self._has_asked,
            )
        self.kept.requests = [*recent, now]
        self.save()
        self._has_asked = True

    def remove(self) -> None:
        with _explained():
            self._access_file.unlink(missing_ok=True)
            self._kept_file.unlink(missing_ok=True)
        self._unsaved.pop(self.id, None)


class OpenLink(BaseModel):
    """A page at Plaid that was opened for connecting a bank, or for logging in again."""

    id: str
    token: str = Field(repr=False)
    connection: str | None  # which one it's for, if it isn't for a new one
    expires: datetime
    given_up: int = 0  # how often that's been told
    is_given_up: bool = False

    @property
    def is_waiting(self) -> bool:
        return not self.is_given_up and datetime.now(UTC) < self.expires


class _Folder:
    """CONNECTIONS_DIR. A new app doesn't have it yet."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._was_there = path.exists()

    def files(self, ending: str) -> list[Path]:
        """Those with this ending, in order. Raises if there's no telling, because the folder can't
        be read or is gone. That mustn't look as if nothing had ever been connected."""
        with _explained():
            try:
                names = os.listdir(self._path)
            except OSError as exc:
                if isinstance(exc, FileNotFoundError) and not self._was_there:
                    return []
                logger.error("CONNECTIONS_DIR can't be read: %s", exc.strerror)
                raise
        self._was_there = True
        return [self._path / name for name in sorted(names) if name.endswith(ending)]


class Links:
    """What's known about those pages, so that nothing is lost if the app restarts meanwhile."""

    def __init__(self, settings: Settings) -> None:
        self._folder = settings.connections_dir
        self._listed = _Folder(self._folder)
        self._key_file = settings.fernet_key_file
        self.in_use = Lock()  # something only happens once with what comes out

    def add(self, token: str, connection_id: str | None, expires: datetime) -> None:
        self.save(OpenLink(id=_new_id(), token=token, connection=connection_id, expires=expires))

    def save(self, link: OpenLink) -> None:
        with _explained():
            text = encrypt_secret(link.model_dump_json(), self._key_file)
            _write_private(self._file(link.id), text)

    def remove(self, link: OpenLink) -> None:
        with _explained():
            self._file(link.id).unlink(missing_ok=True)

    def open(self) -> list[OpenLink]:
        """The oldest one first. What's too old to lead to anything is removed."""
        found = []
        with _explained():
            for file in self._listed.files(".link"):
                if time.time() - file.stat().st_mtime > _KEEP_LINKS.total_seconds():
                    file.unlink(missing_ok=True)
                    continue
                # Without the right key there's nothing to do with it, and it's no reason to fail.
                with suppress(SecretConfigurationError):
                    text = decrypt_secret(file.read_text("ascii"), self._key_file)
                    found.append(OpenLink.model_validate_json(text))
        return found

    def _file(self, link_id: str) -> Path:
        return self._folder / f"{link_id}.link"


class Connections:
    def __init__(self, settings: Settings) -> None:
        self._folder = settings.connections_dir
        self._listed = _Folder(self._folder)
        self._key_file = settings.fernet_key_file
        self._in_use: dict[str, Lock] = {}
        self._unsaved: dict[str, Kept] = {}  # what couldn't be stored

    def make_sure_it_can_store(self) -> None:
        """Try what storing an access takes. A setup token works only once, so this comes first."""
        self.ids()  # raises if the folder is gone, so that no new one takes its place
        with _explained():
            self._folder.mkdir(0o700, parents=True, exist_ok=True)
            self._folder.chmod(0o700)
            probe = self._folder / ".probe"
            _write_private(probe, encrypt_secret("x" * 1000, self._key_file))
            probe.unlink()

    def add(self, access: str, kept: Kept) -> str:
        """Store the access to a new connection, and return the id of that."""
        connection_id = _new_id()
        connection = self._connection(connection_id)
        # First, because the connection is there as soon as its access is.
        connection.kept = kept
        connection.save()
        connection.store_access(access)
        return connection_id

    def ids(self) -> list[str]:
        """The oldest one first."""
        names = [path.stem for path in self._listed.files(".access")]
        return list(filter(_ID_RE.fullmatch, names))

    def kept(self, connection_id: str) -> Kept:
        """What's known about a connection right now, also while it's in use."""
        return _read_kept(self._folder / f"{connection_id}.json", self._unsaved)

    @contextmanager
    def using(self, connection_id: str) -> Iterator[Connection]:
        """Have a connection to oneself. Raises if something else is using it."""
        self._find(connection_id)
        lock = self._in_use.setdefault(connection_id, Lock())
        if not lock.acquire(blocking=False):
            raise ConflictError("This connection is syncing right now. Wait until it's done.")
        try:
            self._find(connection_id)  # it may have been removed just before
            yield self._connection(connection_id)
        finally:
            lock.release()

    def _connection(self, connection_id: str) -> Connection:
        return Connection(self._folder, connection_id, self._key_file, self._unsaved)

    def _find(self, connection_id: str) -> None:
        if connection_id not in self.ids():
            raise NotFoundError("There's no such connection.")


def _new_id() -> str:
    return f"{int(time.time() * 0x10000):012x}"  # so they sort by age, also within a second


def _read_kept(file: Path, unsaved: Mapping[str, Kept]) -> Kept:
    if newer := unsaved.get(file.stem):
        return newer.model_copy(deep=True)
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
