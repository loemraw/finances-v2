"""The folder on disk: locks, and writes that happen completely or not at all.

How a write survives being killed at any point:

1. The new state is stored as a git commit that nothing refers to yet.
2. `.git/books/pending` names that commit and the state before it. From here on the write counts.
3. The files are replaced one by one, the history moves to the commit, and `pending` goes away.

Whoever finds a `pending` that nobody is working on finishes step 3 before doing anything else.

Three locks, all released by the system when a process dies. Take them in this order:

- On `.git`: held by a writer from start to end.
- On `.git/books`, the gate: held only while waiting for the next one. Reports that start while a
  write waits queue up behind it, so steady reading can't hold it up. The same goes the other way
  around.
- On the folder: shared while reading the files, exclusive during steps 2 and 3. So a report never
  sees half a write. Never take it twice in a thread, not even shared: a write that waits in
  between would stop both.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from ..services.errors import ConflictError, DomainValidationError, ServiceUnavailableError
from .git import UNFINISHED, Git, GitError, create_repository, is_journal
from .records import Snapshot
from .undo import merge

_PRIVATE = "books"  # the engine's own folder inside .git
_SCRATCH_PREFIX = "tmp-"
_COPY_PREFIX = "past-"
# Someone may be reading a copy. After so long, the process that made it must have been killed.
_COPY_SECONDS = 1800
_writing_here = threading.local()


class Store:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.git = Git(folder)
        self._repository = folder / ".git"
        self._private = self._repository / _PRIVATE
        self._pending = self._private / "pending"
        # The newest commit when the write lock was taken, and after each `apply`.
        self.head: str | None = None

    # Reading

    @property
    def has_pending_write(self) -> bool:
        return self._pending.exists()

    def begins_with(self, message: str) -> bool:
        """Whether a killed process left the very first entry of the history unfinished."""
        with self._files_locked(fcntl.LOCK_SH):
            if not self.has_pending_write:
                return False
            commit = json.loads(self._pending.read_bytes())["commit"]
            [details] = self.git.commits([commit])
            return details.parent is None and details.message == message

    @property
    def is_unused(self) -> bool:
        """Whether the folder is empty, or was left behind by a creation that didn't get far."""
        # macOS puts a .DS_Store in every folder that someone looks at.
        names = {path.name for path in self.folder.iterdir()} - {UNFINISHED, ".DS_Store"}
        return not names or (
            names == {".git"} and self._private.is_dir() and not self.has_pending_write
        )

    def files(self) -> Snapshot:
        """The files as they are now. Only consistent while holding a lock."""
        found: Snapshot = {}
        for directory, folders, names in os.walk(self.folder):
            folders[:] = sorted(name for name in folders if not name.startswith("."))
            for name in sorted(names):
                path = Path(directory, name)
                relative = str(path.relative_to(self.folder))
                if not is_journal(relative):
                    continue
                try:
                    content = _read(path)
                except OSError as exc:
                    raise DomainValidationError(
                        f"{relative} can't be read: {exc.strerror}"
                    ) from exc
                if content is not None:
                    found[relative] = content
        return found

    @contextmanager
    def reading(self) -> Iterator[Snapshot]:
        """The files, which no write of the engine changes inside the block."""
        while True:
            with self._files_locked(fcntl.LOCK_SH):
                if not self.has_pending_write:
                    yield self.files()
                    return
            with self._files_locked(fcntl.LOCK_EX):
                self._recover()

    # Writing

    @contextmanager
    def writing(self, *, wait: bool = True) -> Iterator[bool]:
        """Keep other writers out, after finishing what a killed one began.

        Without `wait` it gives False when another writer is busy, this thread included.
        """
        mine: set[Path] = _writing_here.__dict__.setdefault("folders", set())
        if self.folder in mine:
            if wait:
                raise RuntimeError("A write to these books is already open in this thread.")
            yield False
            return
        with _explained():
            self._ensure_repository()
        with _explained(), _locked(self._repository, fcntl.LOCK_EX, wait=wait) as locked:
            if not locked:
                yield False
                return
            mine.add(self.folder)
            try:
                self._prepare()
                yield True
            finally:
                mine.remove(self.folder)

    @contextmanager
    def scratch(self) -> Iterator[Path]:
        """A folder for work in progress. A later write cleans up after a killed process.

        Start it while holding the write lock. It may outlast that, because it has a lock of its
        own, which says that it's in use.
        """
        with (
            _explained(),
            tempfile.TemporaryDirectory(
                dir=self._private, prefix=_SCRATCH_PREFIX, ignore_cleanup_errors=True
            ) as name,
            _locked(Path(name), fcntl.LOCK_EX),
        ):
            yield Path(name)

    @contextmanager
    def copy_of(self, files: Snapshot) -> Iterator[Path]:
        """A folder with only these files. It needs no lock, so a writer may be busy meanwhile."""
        with tempfile.TemporaryDirectory(
            dir=self._private, prefix=_COPY_PREFIX, ignore_cleanup_errors=True
        ) as name:
            folder = Path(name).resolve()
            for path, content in files.items():
                (folder / path).parent.mkdir(parents=True, exist_ok=True)
                (folder / path).write_bytes(content)
            yield folder

    def apply(
        self, before: Snapshot, after: Snapshot, message: str, *, undoes: str | None = None
    ) -> str:
        """Turn the files from `before` into `after`, as one new commit. Needs the write lock."""
        with _explained(), self.scratch() as scratch:
            head = self.head
            commit = self.git.commit(head, after, message, scratch, undoes=undoes)
            if head and self.git.files(head) == before:
                start = head
            else:
                start = self.git.tree(head, before, scratch)
            with self._files_locked(fcntl.LOCK_EX):
                if self.files() != before:
                    raise ConflictError(
                        "A file of the books was changed by hand in the meantime, so nothing was "
                        "saved. Try again."
                    )
                try:
                    self._set_pending(start, commit, scratch)
                    self._replace_files(before, after, scratch)
                    commit = self._publish(start, commit, head, scratch)
                except Exception:
                    # If this fails too, `pending` stays, and the write is finished later on.
                    self._replace_files(after, before, scratch)
                    self._clear_pending()
                    raise
                # The change counts by now, so from here on nothing may fail. A `pending` that
                # stays is cleared by whoever comes next.
                self.head = commit
                with suppress(OSError):
                    self._clear_pending()
        with suppress(GitError, OSError):
            self.git.tidy()
        return commit

    def _ensure_repository(self) -> None:
        if not self._repository.exists():
            with _locked(self.folder, fcntl.LOCK_EX):
                if not self._repository.exists():
                    create_repository(self.folder, _PRIVATE)
        if self._repository.is_symlink() or not self._repository.is_dir():
            raise DomainValidationError(
                "The books need a git repository of their own, but the .git in their folder "
                "points to one somewhere else."
            )
        self._private.mkdir(0o700, exist_ok=True)

    @contextmanager
    def _files_locked(self, operation: int) -> Iterator[None]:
        with _opened(self.folder) as folder:
            if self._private.is_dir():
                with _locked(self._private, fcntl.LOCK_EX):
                    fcntl.flock(folder, operation)
            else:  # someone removed the repository, and the next write makes a new one
                fcntl.flock(folder, operation)
            yield

    def _prepare(self) -> None:
        """Leave the repository usable and without remains of a killed write."""
        # Only a writer leaves a `pending`, and there's no other one now. So without it there's
        # nothing to finish, no report is finishing anything, and no need to wait for reports.
        if self.has_pending_write:
            with self._files_locked(fcntl.LOCK_EX):
                self._recover()
        try:
            self.head = self.git.head()
        except GitError:
            self.git.complete()
            self.head = self.git.head()
        shutil.rmtree(self.folder / UNFINISHED, ignore_errors=True)
        for path in self._private.glob(f"{_SCRATCH_PREFIX}*"):
            # One that's in use may go away at any moment.
            with suppress(FileNotFoundError), _locked(path, fcntl.LOCK_EX, wait=False) as is_left:
                if is_left:
                    shutil.rmtree(path, ignore_errors=True)
        for path in self._private.glob(f"{_COPY_PREFIX}*"):
            with suppress(OSError):
                if time.time() - path.stat().st_mtime > _COPY_SECONDS:
                    shutil.rmtree(path, ignore_errors=True)

    def _recover(self) -> None:
        """Finish a write whose process died. Needs the exclusive lock on the folder."""
        if not self.has_pending_write:
            return
        pending = json.loads(self._pending.read_bytes())
        start, commit = pending["before"], pending["commit"]
        head = self.git.head()
        with self.scratch() as scratch:
            # Once it's in the history the files were done, and may have changed since.
            if head is None or not self.git.is_ancestor(commit, of=head):
                before, after = self.git.files(start), self.git.files(commit)
                self._replace_files(before, after, scratch)
                [details] = self.git.commits([commit])
                self._publish(start, commit, details.parent, scratch)
            else:
                with suppress(GitError, OSError):
                    self.git.update_index(head, scratch)
        self._clear_pending()

    def _publish(self, start: str, commit: str, parent: str | None, scratch: Path) -> str:
        """Make a commit part of the history. Its id changes if someone committed in between."""
        try:
            self.git.advance(commit, parent)
        except GitError:
            head = self.git.head()
            if head is None or head == parent:
                raise
            if not self.git.is_ancestor(commit, of=head):
                [details] = self.git.commits([commit])
                files = self.git.files(commit)
                commit = self.git.commit(
                    head, files, details.message, scratch, undoes=details.undoes
                )
                self._set_pending(start, commit, scratch)
                self.git.advance(commit, head)
        # The commit counts by now, so nothing may fail any more. The next one fills the index too.
        with suppress(GitError, OSError):
            self.git.update_index(commit, scratch)
        return commit

    def _replace_files(self, before: Snapshot, after: Snapshot, scratch: Path) -> None:
        for name in sorted(before.keys() | after.keys()):
            old, new = before.get(name), after.get(name)
            path = self.folder / name
            if old == new or (current := _read(path)) == new:
                continue
            if current != old:
                # Changed by hand at this very moment, or after a kill. That text is never lost.
                if current is None or old is None or new is None:
                    continue
                new = merge(current, old, new)
            if new is not None:
                self._replace_file(path, new, scratch)
            elif current == old:
                path.unlink(missing_ok=True)
                _sync_folder(path.parent)

    def _replace_file(self, path: Path, content: bytes, scratch: Path) -> None:
        path = path.resolve()  # a link stays a link
        path.parent.mkdir(0o700, parents=True, exist_ok=True)
        staged = scratch / "staged"
        with open(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        if path.exists():
            shutil.copymode(path, staged)
        staged.replace(path)
        _sync_folder(path.parent)

    def _set_pending(self, start: str, commit: str, scratch: Path) -> None:
        content = json.dumps({"before": start, "commit": commit})
        self._replace_file(self._pending, content.encode(), scratch)

    def _clear_pending(self) -> None:
        self._pending.unlink(missing_ok=True)
        _sync_folder(self._private)


@contextmanager
def _explained() -> Iterator[None]:
    """A full disk or a missing permission, told without the path of the folder."""
    try:
        yield
    except OSError as exc:
        raise ServiceUnavailableError(f"The books couldn't be saved: {exc.strerror}") from exc


@contextmanager
def _locked(folder: Path, operation: int, *, wait: bool = True) -> Iterator[bool]:
    """Gives False, without the lock, if it's taken and `wait` is off."""
    with _opened(folder) as descriptor:
        try:
            fcntl.flock(descriptor, operation if wait else operation | fcntl.LOCK_NB)
            locked = True
        except BlockingIOError:
            locked = False
        yield locked


@contextmanager
def _opened(folder: Path) -> Iterator[int]:
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _sync_folder(folder: Path) -> None:
    with _opened(folder) as descriptor:
        os.fsync(descriptor)
