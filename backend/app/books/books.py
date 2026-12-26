"""The books: what the rest of the app uses to read and change the financial records."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from sys import getsizeof
from typing import Any

from ..services.errors import (
    ConflictError,
    DomainValidationError,
    NotFoundError,
)
from .accept import Accepted, Workspace, accept
from .draft import Draft, find_entry
from .git import Commit
from .hledger import MAIN, Hledger, parse_report
from .journal import Document, decode
from .records import Change, Entry, Snapshot
from .store import Store
from .undo import added_declarations, undo

_MAIN_TEXT = b"""\
include accounts.journal
include prices.journal
include budget.journal
include transactions/*.journal
"""
_FIRST_MESSAGE = "New books"
_ATTEMPTS = 5
# In bytes. A list of every transaction can take 2 kB for each.
_MOST_KEPT = 16 * 2**20
_MOST_KEPT_OF_ONE = 2 * 2**20


@dataclass(frozen=True)
class _Seen:
    """The files as last looked at: either accepted, or refused with hledger's message."""

    files: Snapshot
    accepted: Accepted | None
    problem: str


@dataclass
class _Outputs:
    """What hledger said about these files on this day, by its arguments."""

    files: Snapshot
    day: date  # part of what a report with "this month" depends on
    texts: dict[tuple[str, ...], str] = field(default_factory=dict)
    size: int = 0


class Books:
    def __init__(self, store: Store, hledger: Hledger) -> None:
        """Use `create` or `open` instead."""
        self._store = store
        self._hledger = hledger
        self._seen: _Seen | None = None
        self._last_accepted: Accepted | None = None
        self._outputs = _Outputs({}, date.min)

    @classmethod
    def create(cls, folder: Path, *, hledger: str) -> Books:
        """Start new, empty books in a folder that doesn't exist yet or is empty."""
        program = Hledger(hledger)
        if folder.exists() and not folder.is_dir():
            raise ConflictError("There's already a file where the books should go.")
        folder.mkdir(0o700, parents=True, exist_ok=True)
        books = cls(Store(folder.resolve()), program)
        store = books._store
        taken = ConflictError("The folder for the new books isn't empty.")
        if store.begins_with(_FIRST_MESSAGE):
            # An earlier try was killed halfway. Opening the books finishes it.
            return cls.open(folder, hledger=hledger)
        if not store.is_unused:
            raise taken
        with store.writing():
            # Someone else may have been faster.
            if store.head is not None or not store.is_unused:
                raise taken
            store.folder.chmod(0o700)
            files = {
                MAIN: _MAIN_TEXT,
                "accounts.journal": b"",
                "prices.journal": b"",
                "budget.journal": b"",
                f"transactions/{date.today().year}.journal": b"",
            }
            store.apply({}, files, _FIRST_MESSAGE)
            books._settle()
        return books

    @classmethod
    def open(cls, folder: Path, *, hledger: str) -> Books:
        """Open existing books. They get a history from here on if they have none."""
        program = Hledger(hledger)
        store = Store(folder.resolve())
        if not store.has_pending_write and not (store.folder / MAIN).is_file():
            raise NotFoundError("There are no books in this folder: it has no main.journal.")
        books = cls(store, program)
        with store.writing():
            books._settle()
        return books

    # Reading

    def report(self, *args: str) -> Any:
        """What `hledger ARGS -O json` says about the files as they are now.

        hledger's JSON stops at 10 decimal places. `lines` has them all, also with `-O csv`.
        """
        return parse_report(self._output(*args, "-O", "json"))

    def lines(self, *args: str) -> list[str]:
        """The lines of `hledger ARGS` that aren't empty."""
        return [line for line in self._output(*args).splitlines() if line.strip()]

    def entry(self, entry_id: str) -> Entry:
        self._notice_changes()
        with self._store.reading() as files:
            seen = self._seen
            accepted = seen.accepted if seen and seen.files == files else None
            documents = (
                accepted.documents
                if accepted
                else {name: Document(decode(content)) for name, content in files.items()}
            )
            return find_entry(documents, entry_id)[2]

    def history(self, *, limit: int = 50, before: str | None = None) -> list[Change]:
        """The changes, newest first. `before` is the last change of the previous page."""
        self._notice_changes(also_commits=True)
        ids = self._store.git.history()
        start = 0 if before is None else self._position(ids, before) + 1
        return self._changes(ids[start : start + max(limit, 0)])

    # Writing

    @contextmanager
    def write(self, message: str) -> Iterator[Draft]:
        """Change the books: all that's done to the draft is applied when the block ends."""
        with self._store.writing():
            start = self._accepted()
            with self._store.scratch() as scratch:
                draft = Draft(start, Workspace(scratch, self._hledger), message)
                yield draft
                result = draft.finish()
                if result.files != start.files:
                    self._store.apply(start.files, result.files, draft.message)
                    self._remember(_Seen(result.files, result, ""))

    def undo(self, change_id: str) -> Change:
        """Put back what one change touched, as a new change."""
        with self._store.writing():
            start = self._accepted()
            git = self._store.git
            ids = git.history()
            [commit] = git.commits([ids[self._position(ids, change_id)]])
            if commit.parent is None:
                raise ConflictError(
                    "The first change is where the books begin. It can't be undone."
                )
            before, after = git.files(commit.parent), git.files(commit.id)
            files = undo(before, after, start.files, start.documents)
            with self._store.scratch() as scratch:
                workspace = Workspace(scratch, self._hledger)
                try:
                    added = added_declarations(before, after)
                    if added and start.files != after:
                        # What a later change uses as well has to stay declared.
                        workspace.show(files)
                        if keep := added & workspace.undeclared():
                            files = undo(before, after, start.files, start.documents, keep)
                    result = accept(files, workspace, start)
                except DomainValidationError as exc:
                    raise ConflictError(
                        f"The books wouldn't be right any more without this change: {exc}"
                    ) from exc
            undone = self._store.apply(start.files, result.files, f"Undo: {commit.message}")
            self._remember(_Seen(result.files, result, ""))
            return self._changes([undone])[0]

    # Changes made by hand

    def _accepted(self) -> Accepted:
        """The books to build a write on. Needs the write lock."""
        seen = self._settle()
        if seen.accepted is None:
            raise DomainValidationError(seen.problem)
        return seen.accepted

    def _notice_changes(self, *, also_commits: bool = False) -> None:
        """Record what was changed by hand, unless a writer is busy and will do so itself."""
        if not also_commits:
            with self._store.reading() as files:
                if self._seen and self._seen.files == files:
                    return
        with self._store.writing(wait=False) as free:
            if free:
                self._settle()

    def _settle(self) -> _Seen:
        """Bring the history up to date with the files. Needs the write lock."""
        for _ in range(_ATTEMPTS):
            try:
                return self._settle_once()
            except ConflictError:
                continue  # someone is saving files right now
        raise ConflictError("The files of the books keep changing. Try again in a moment.")

    def _settle_once(self) -> _Seen:
        store = self._store
        with store.reading() as files:
            pass
        if store.head is None:
            store.apply(files, files, "Books as found")
        recorded = store.git.files(store.head) if store.head else files
        seen = self._seen
        if seen is None or seen.files != files:
            seen = self._look_at(files)
        if seen.accepted and seen.accepted.files != recorded:
            by_hand = files != recorded
            message = "Changed by hand" if by_hand else "Added missing ids"
            store.apply(files, seen.accepted.files, message)
            seen = _Seen(seen.accepted.files, seen.accepted, "")
        self._remember(seen)
        return seen

    def _remember(self, seen: _Seen) -> None:
        self._seen = seen
        self._last_accepted = seen.accepted or self._last_accepted

    def _look_at(self, files: Snapshot) -> _Seen:
        with self._store.scratch() as scratch:
            try:
                accepted = accept(files, Workspace(scratch, self._hledger), self._last_accepted)
                return _Seen(files, accepted, "")
            except DomainValidationError as exc:
                return _Seen(files, None, str(exc))

    # Details

    def _output(self, *args: str) -> str:
        """hledger's answer, from before if nothing has changed since then."""
        self._notice_changes()
        with self._store.reading() as files:
            today = date.today()
            kept = self._outputs
            if kept.files != files or kept.day != today:
                kept = self._outputs = _Outputs(files, today)
            if args in kept.texts:
                return kept.texts[args]
            output = self._hledger.run(self._store.folder, *args)
            size = sum(map(getsizeof, (output, *args)))
            if size > _MOST_KEPT_OF_ONE:
                return output
            seen = self._seen
            # Someone may have saved a file while hledger was reading. And of files that aren't
            # accepted, there's no telling what else they include.
            if seen and seen.accepted and seen.files == files == self._store.files():
                if kept.size + size > _MOST_KEPT:
                    kept = self._outputs = _Outputs(files, today)
                kept.texts[args] = output
                kept.size += size
            return output

    def _position(self, ids: Sequence[str], change_id: str) -> int:
        try:
            return ids.index(change_id)
        except ValueError:
            raise NotFoundError("There's no such change in the history.") from None

    def _changes(self, ids: Sequence[str]) -> list[Change]:
        commits: list[Commit] = self._store.git.commits(ids)
        diffs = self._store.git.diffs(commits)
        return [Change(c.id, c.at, c.message, diffs[c.id]) for c in commits]
