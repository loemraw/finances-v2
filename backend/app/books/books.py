"""The books: what the rest of the app uses to read and change the financial records."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence, Set
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from sys import getsizeof
from threading import Lock
from typing import Any

from ..services.errors import (
    ConflictError,
    DomainValidationError,
    NotFoundError,
    ServiceUnavailableError,
)
from .accept import Accepted, Workspace, accept
from .draft import BANK, Draft, find_entry, texts_of
from .git import Commit
from .hledger import MAIN, Hledger, HledgerRefusal, Names, parse_report
from .journal import ACCOUNTS, Document, declared, decode, shown_decimals
from .names import account_name
from .past import PastBooks
from .reading import ReadText, UnreadableError, read_text
from .records import Change, Entry, Snapshot
from .refusals import Known, explain_elsewhere
from .rules import Rule, read_rules
from .state import State
from .store import Store
from .undo import added_declarations, has_newer_account_under, standings, undo

_MAIN_TEXT = b"""\
include accounts.journal
include prices.journal
include budget.journal
include transactions/*.journal
"""
_FIRST_MESSAGE = "New books"
_ATTEMPTS = 5
_KEEP_CHANGING = "The files of the books keep changing. Try again in a moment."
# In bytes. A list of every transaction can take 2 kB for each.
_MOST_KEPT = 16 * 2**20
_MOST_KEPT_OF_ONE = 2 * 2**20

# The old name would come back for what was there before, and the rest would stay behind.
_SPLIT = (
    "The account was used again under its new name, so this can't be undone any more. "
    "Change the name or the bank back on the account's page instead."
)
# An account passes its tags on to those below it, so the newer one would get those of the old one.
_IN_THE_WAY = (
    "There's a newer account under the old name now, so this can't be undone any more. Give that "
    "one another name or bank first."
)

# How the rest of the app looks at an undo, see `Books.undo`.
type Judge = Callable[[State, State, State], None]
type _Question = tuple[str | tuple[str, ...], ...]


@dataclass(frozen=True)
class _Seen:
    """The files as last looked at: either accepted, or refused with hledger's message."""

    files: Snapshot
    accepted: Accepted | None
    problem: str


@dataclass
class _Outputs:
    """What hledger said about these files on this day, by what it was asked."""

    files: Snapshot
    day: date  # part of what a report with "this month" depends on
    texts: dict[_Question, list[str]] = field(default_factory=dict)
    size: int = 0


class Books:
    def __init__(self, store: Store, hledger: Hledger) -> None:
        """Use `create` or `open` instead."""
        self._store = store
        self._hledger = hledger
        self._seen: _Seen | None = None
        self._last_accepted: Accepted | None = None
        self._outputs = _Outputs({}, date.min)
        self._asking: dict[_Question, Lock] = {}

    @classmethod
    def create(cls, folder: Path, *, hledger: str, accounts: Sequence[str] = ()) -> Books:
        """Start new, empty books in a folder that doesn't exist yet or is empty.

        `accounts` are declared from the start, so no undo can remove them.
        """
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
                ACCOUNTS: "".join(f"account {account_name(name)}\n" for name in accounts).encode(),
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

    @property
    def hledger_version(self) -> str:
        return self._hledger.version

    def report(self, *args: str) -> Any:
        """What `hledger ARGS -O json` says about the files as they are now.

        hledger's JSON stops at 10 decimal places. `lines` has them all, also with `-O csv`.
        """
        return parse_report(self._output(*args, "-O", "json"))

    def lines(self, *args: str) -> list[str]:
        """The lines of `hledger ARGS` that aren't empty."""
        return [line for line in self._output(*args).splitlines() if line.strip()]

    def outputs(self, *commands: Sequence[str], also: str = "") -> list[str]:
        """What each of several commands says about the same state of the books.

        A few of them run at once, and each run reads the files only once, so this is much faster
        than one after the other. `also` is journal text to read as if it were in the books.
        """
        return list(
            self._answer(
                (*map(tuple, commands), also),
                lambda: self._hledger.outputs_at_once(self._store.folder, commands, also),
            )
        )

    def read_text(self, text: str, entry_id: str | None = None) -> ReadText:
        """What the transaction in a text would be if it were saved, without saving it.

        `entry_id` is the transaction it's for, if there is one already. Raises `UnreadableError` if
        hledger refuses it. This doesn't wait for a write that's going
        on, apart from the moment in which that one replaces the files.
        """
        documents, known = self._documents(), self._known()
        return read_text(text, entry_id, documents=documents, known=known, hledger=self._hledger)

    def _known(self) -> Known:
        names = self.names()
        return Known(names.accounts, names.assets)

    def at_once[T](self, read: Callable[[], T]) -> T:
        """What `read` gives, all of it about the same state of the books.

        For an answer that takes several questions. If something is saved in between, they're all
        asked again.
        """
        for _ in range(_ATTEMPTS):
            start = self._state()
            try:
                answer = read()
            except Exception:
                # It may only have failed because one part of it no longer fits another.
                if self._state() == start:
                    raise
                continue
            if self._state() == start:
                return answer
        raise ConflictError(_KEEP_CHANGING)

    def names(self) -> Names:
        """The names of the accounts and assets. The last check has listed them already."""
        self._notice_changes()
        with self._store.reading() as files:
            seen = self._seen
            if seen and seen.accepted and seen.files == files:
                return seen.accepted.names
            return self._hledger.names(self._store.folder)

    def problem(self) -> str | None:
        """hledger's message, if a change made by hand doesn't pass its check."""
        self._notice_changes()
        return (self._seen.problem if self._seen else "") or None

    def entry(self, entry_id: str) -> Entry:
        return find_entry(self._documents(), entry_id)[2]

    def days(self) -> dict[str, str | None]:
        """The day of each transaction by its id, or None if its year isn't written with it."""
        blocks = (block for document in self._documents().values() for block in document.blocks)
        return {block.id: block.date for block in blocks if block.id}

    def texts(self) -> dict[str, str]:
        """The text of each transaction by its id."""
        return texts_of(self._documents())

    def read(self, file: str) -> str:
        """The text of a file of the books, or nothing if there's no such file."""
        document = self._documents().get(file)
        return document.text() if document else ""

    def accounts(self) -> dict[str, dict[str, str]]:
        """The accounts declared in accounts.journal, with their tags."""
        return declared(self._documents(), "account")

    def assets(self) -> dict[str, dict[str, str]]:
        """The assets declared in accounts.journal, with their tags."""
        return declared(self._documents(), "commodity")

    def decimals(self) -> dict[str, int]:
        """How many decimals accounts.journal shows of each asset."""
        return shown_decimals(self._documents())

    def rules(self) -> list[Rule]:
        """The `~` rules, which say what a month should come to."""
        return read_rules(self._documents())

    def history(self, *, limit: int = 50, before: str | None = None) -> list[Change]:
        """The changes, newest first. `before` is the last change of the previous page."""
        self._notice_changes(also_commits=True)
        history = self._store.git.history()
        ids = list(history)
        start = 0 if before is None else self._position(ids, before) + 1
        standing = standings(history)
        changes = self._changes(ids[start : start + max(limit, 0)])
        return [replace(change, undone=standing[change.id].undone) for change in changes]

    @contextmanager
    def before(self, moment: datetime) -> Iterator[PastBooks | None]:
        """The books after the last change before then.

        None if those are the books as they are now, or if the history starts later.
        """
        self._notice_changes()
        git = self._store.git
        commit = git.last_before(moment)
        if commit is None or commit == git.head():
            yield None
            return
        files = git.read(commit)
        with self._store.copy_of(files) as folder:
            # As everywhere else, hledger mustn't run commands that a file may name.
            self._hledger.included_files(folder)
            known = self._last_accepted
            yield PastBooks(
                folder,
                self._hledger,
                _parsed(files, known)
                if known
                else {name: Document(decode(content)) for name, content in files.items()},
            )

    # Writing

    @contextmanager
    def write(self, message: str) -> Iterator[Draft]:
        """Change the books: all that's done to the draft is applied when the block ends.

        Nobody else can write until then. For what takes longer than a usual save, there's
        `prepare_and_write`.
        """
        with self._store.writing():
            start = self._accepted()
            with self._store.scratch() as scratch, self._draft(start, scratch, message) as draft:
                yield draft
                self._apply(start, draft.finish(), draft.message)

    @contextmanager
    def plainly(self, text: str | None = None, entry_id: str | None = None) -> Iterator[None]:
        """Say in a sentence why hledger refuses a change of one transaction, not with its message.

        That one is about the files as they would become, which nobody can look at. `text` is what
        someone wrote for the transaction `entry_id`, if it's likely about that.
        """
        try:
            yield
        except HledgerRefusal as exc:
            if text is not None:
                try:
                    self.read_text(text, entry_id)
                except UnreadableError as unreadable:
                    raise unreadable from exc
            raise DomainValidationError(explain_elsewhere(str(exc), self._known())) from exc

    def prepare_and_write[T](self, message: str, work: Callable[[Draft], T]) -> T:
        """Like `write`, but others can write as well while `work` changes the draft.

        If someone does, `work` is called again with a new draft. The last time, they wait.
        """
        for _ in range(_ATTEMPTS):
            with ExitStack() as stack:
                with self._store.writing():
                    start = self._accepted()
                    scratch = stack.enter_context(self._store.scratch())
                draft = stack.enter_context(self._draft(start, scratch, message))
                answer = work(draft)
                result = draft.finish()
                if result.files == start.files:
                    return answer
                with self._store.writing():
                    if self._accepted().files == start.files:
                        self._apply(start, result, draft.message)
                        return answer
        with self.write(message) as draft:
            return work(draft)

    def _draft(self, start: Accepted, scratch: Path, message: str) -> closing[Draft]:
        return closing(Draft(start, Workspace(scratch, self._hledger), message))

    def _apply(self, start: Accepted, result: Accepted, message: str) -> None:
        if result.files != start.files:
            self._store.apply(start.files, result.files, message)
            self._remember(_Seen(result.files, result, ""))

    def undo(
        self,
        change_id: str,
        *,
        judge: Judge | None = None,
        check_bank: Callable[[str, str], None] = lambda _was, _now: None,
    ) -> Change:
        """Put back what one change touched, as a new change. Undoing that one redoes it.

        `judge` gets the books as they would be, as they are, and as they were before the change.
        It raises if the undo must not happen. Later changes can be about the same thing in a way
        that only the rest of the app knows of.

        `check_bank` gets the text of bank.journal as it is and as it would become, and raises if
        that can't be.
        """
        with self._store.writing():
            start = self._accepted()
            git = self._store.git
            history = git.history()
            self._position(list(history), change_id)
            standing = standings(history)[change_id]
            [commit, original] = git.commits([change_id, standing.original])
            if commit.parent is None:
                raise ConflictError(
                    "The first change is where the books begin. It can't be undone."
                )
            if standing.undone:
                raise ConflictError("This change is undone already.")
            before, after = git.files(commit.parent), git.files(commit.id)
            files = undo(before, after, start.files, start.documents)
            with self._store.scratch() as scratch:
                workspace = Workspace(scratch, self._hledger)
                try:
                    added = added_declarations(before, after)
                    # Where accounts lost their declaration, those that got one have a new name.
                    renamed = _accounts(added_declarations(after, before))
                    names = _accounts(added) if renamed else set()
                    if names and has_newer_account_under(names, after, start.files):
                        raise ConflictError(_SPLIT)
                    if has_newer_account_under(renamed, after, start.files):
                        raise ConflictError(_IN_THE_WAY)
                    if added and start.files != after:
                        # What a later change uses as well has to stay declared.
                        workspace.show(files)
                        if keep := added & workspace.undeclared():
                            if names and _accounts(keep):
                                raise ConflictError(_SPLIT)
                            files = undo(before, after, start.files, start.documents, keep)
                    result = accept(files, workspace, start)
                    if judge:
                        judge(
                            State(lambda: result.documents),
                            State(lambda: start.documents),
                            State(lambda: _parsed(before, start)),
                        )
                except DomainValidationError as exc:
                    raise ConflictError(
                        f"The books wouldn't be right any more without this change:\n{exc}"
                    ) from exc
            check_bank(*(decode(f.get(BANK, b"")) for f in (start.files, result.files)))
            message = f"{'Redo' if standing.takes_back else 'Undo'}: {original.message}"
            undone = self._store.apply(start.files, result.files, message, undoes=commit.id)
            self._remember(_Seen(result.files, result, ""))
            try:
                return self._changes([undone])[0]
            except ServiceUnavailableError:
                # It's undone all the same, so this mustn't look as if it weren't.
                return Change(undone, datetime.now(UTC), message, "")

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
        raise ConflictError(_KEEP_CHANGING)

    def _settle_once(self) -> _Seen:
        store = self._store
        with store.reading() as files:
            pass
        if store.head is None:
            store.apply(files, files, "Books as found")
        recorded = store.git.files(store.head) if store.head else files
        seen = self._seen
        if seen is None or seen.files != files:
            seen = self._look_at(files, recorded)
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

    def _look_at(self, files: Snapshot, recorded: Snapshot) -> _Seen:
        with self._store.scratch() as scratch:
            try:
                workspace = Workspace(scratch, self._hledger)
                accepted = accept(files, workspace, self._last_accepted, recorded)
                return _Seen(files, accepted, "")
            except DomainValidationError as exc:
                return _Seen(files, None, str(exc))

    # Details

    def _state(self) -> tuple[Snapshot, date]:
        """All that an answer depends on: many are only about what has happened until today."""
        self._notice_changes()
        with self._store.reading() as files:
            return files, date.today()

    def _documents(self) -> dict[str, Document]:
        self._notice_changes()
        with self._store.reading() as files:
            seen = self._seen
            if seen and seen.accepted and seen.files == files:
                return seen.accepted.documents
            return {name: Document(decode(content)) for name, content in files.items()}

    def _output(self, *args: str) -> str:
        [output] = self._answer(args, lambda: [self._hledger.run(self._store.folder, *args)])
        return output

    def _answer(self, question: _Question, ask: Callable[[], list[str]]) -> list[str]:
        """hledger's answer, from before if nothing has changed since then."""
        self._notice_changes()
        # Two pages may want the same report at once. The second one gets what the first one asked.
        with self._asking.setdefault(question, Lock()), self._store.reading() as files:
            today = date.today()
            kept = self._outputs
            if kept.files != files or kept.day != today:
                kept = self._outputs = _Outputs(files, today)
                self._asking = {}
            if question in kept.texts:
                return kept.texts[question]
            output = ask()
            size = sum(map(getsizeof, (*output, *question)))
            if size > _MOST_KEPT_OF_ONE:
                return output
            seen = self._seen
            # Someone may have saved a file while hledger was reading. And of files that aren't
            # accepted, there's no telling what else they include.
            if seen and seen.accepted and seen.files == files == self._store.files():
                if kept.size + size > _MOST_KEPT:
                    kept = self._outputs = _Outputs(files, today)
                kept.texts[question] = output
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


def _parsed(files: Snapshot, known: Accepted) -> dict[str, Document]:
    return {
        name: known.documents[name]
        if name in known.documents and known.files.get(name) == content
        else Document(decode(content))
        for name, content in files.items()
    }


def _accounts(declarations: Set[tuple[str, ...]]) -> set[str]:
    return {name for kind, name in declarations if kind == "account"}
