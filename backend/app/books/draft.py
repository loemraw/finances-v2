"""A write in the making. Nothing reaches the books before it's accepted as a whole."""

from __future__ import annotations

import re
from typing import Any

from ..services.errors import ConflictError, DomainValidationError, NotFoundError
from .accept import Accepted, Workspace, accept
from .hledger import parse_report
from .journal import (
    Document,
    new_id,
    single_transaction,
    transaction_id,
    with_id,
    writable,
)
from .names import account_name, asset_name
from .records import Entry, Snapshot

_ACCOUNTS = "accounts.journal"
_YEAR_FILE_RE = re.compile(r"transactions/\d{4}\.journal")


def find_entry(documents: dict[str, Document], entry_id: str) -> tuple[Document, int, Entry]:
    for file, document in documents.items():
        index = document.find(entry_id)
        if index is not None:
            text = document.blocks[index].text
            line = next(line for i, (line, _) in enumerate(document.lines()) if i == index)
            return document, index, Entry(entry_id, text, file, line)
    raise NotFoundError("There's no such transaction.")


def _same_text(one: str, other: str) -> bool:
    """A web page may turn line ends into its own kind, which isn't a difference."""
    return one.replace("\r\n", "\n").rstrip() == other.replace("\r\n", "\n").rstrip()


class Draft:
    def __init__(self, start: Accepted, workspace: Workspace, message: str) -> None:
        self.message = message
        self._start = start
        self._workspace = workspace
        self._documents = start.documents
        self._changed: set[str] = set()  # the others are shared, and must stay as they are
        self._declared: dict[str, set[str]] = {}

    def report(self, *args: str) -> Any:
        """Like `Books.report`, with what the draft has done so far."""
        return parse_report(self._run(*args, "-O", "json"))

    def lines(self, *args: str) -> list[str]:
        return [line for line in self._run(*args).splitlines() if line.strip()]

    def entry(self, entry_id: str) -> Entry:
        return find_entry(self._documents, entry_id)[2]

    def add(self, text: str) -> str:
        """Add one transaction to the file of its year, and return its id."""
        text, year = single_transaction(text)
        entry_id = transaction_id(text)
        if entry_id is None or self._has(entry_id):
            entry_id = new_id()
            text = with_id(text, entry_id)
        self._append(f"transactions/{year}.journal", text, blank_line=True)
        return entry_id

    def replace(self, entry_id: str, text: str, *, expected: str) -> None:
        """Give a transaction a new text, in the same place."""
        text, _ = single_transaction(text)
        given = transaction_id(text)
        if given is None:
            text = with_id(text, entry_id)
        elif given != entry_id:
            raise DomainValidationError("The id of a transaction can't be changed.")
        document, index = self._expected_entry(entry_id, expected)
        document.replace(index, document.in_own_newlines(text))

    def delete(self, entry_id: str, *, expected: str) -> None:
        document, index = self._expected_entry(entry_id, expected)
        document.remove(index)

    def declare_account(self, name: str) -> None:
        self._declare("accounts", account_name(name), f"account {name}")

    def declare_asset(self, symbol: str) -> None:
        self._declare("commodities", symbol, f"commodity {asset_name(symbol)}")

    def read(self, file: str) -> str:
        """The text of one of the books' files, such as prices.journal."""
        if file not in self._documents:
            raise DomainValidationError(f"{file} isn't one of the books' files.")
        return self._documents[file].text()

    def put(self, file: str, text: str) -> None:
        """Replace the text of one of the books' files, or start the file of a new year."""
        if file not in self._documents and not _YEAR_FILE_RE.fullmatch(file):
            raise DomainValidationError(f"{file} isn't one of the books' files.")
        old = self._documents.get(file)
        new = self._documents[file] = Document(writable(text))
        new.has_mark = new.has_mark or (old is not None and old.has_mark)
        self._changed.add(file)
        self._declared.clear()

    def finish(self) -> Accepted:
        """The files as they should become. Raises if hledger refuses them."""
        files = self._current_files()
        if files == self._start.files:
            return self._start
        accepted = accept(files, self._workspace, self._start)
        if unread := sorted(self._changed - accepted.views.keys()):
            raise DomainValidationError(f"main.journal doesn't include {', '.join(unread)}.")
        return accepted

    def _expected_entry(self, entry_id: str, expected: str) -> tuple[Document, int]:
        """Where to change a transaction, if it's still the text the person saw."""
        _, index, entry = find_entry(self._documents, entry_id)
        if not _same_text(entry.text, expected):
            raise ConflictError("This transaction has changed since. Look at it again first.")
        return self._editable(entry.file), index

    def _has(self, entry_id: str) -> bool:
        return any(document.find(entry_id) is not None for document in self._documents.values())

    def _editable(self, file: str) -> Document:
        if file not in self._changed:
            shared = self._documents.get(file)
            self._documents[file] = shared.copy() if shared else Document("")
            self._changed.add(file)
        return self._documents[file]

    def _append(self, file: str, text: str, *, blank_line: bool) -> None:
        document = self._editable(file)
        document.append(document.in_own_newlines(text), blank_line=blank_line)

    def _declare(self, kind: str, name: str, directive: str) -> None:
        if kind not in self._declared:
            self._declared[kind] = set(self.lines(kind, "--declared"))
        if name not in self._declared[kind]:
            self._append(_ACCOUNTS, directive, blank_line=False)
            self._declared[kind].add(name)

    def _current_files(self) -> Snapshot:
        files = dict(self._start.files)
        for name in self._changed:
            document = self._documents[name]
            # Left as it was, it isn't written, and so doesn't need a line break at its end.
            if name not in files or document.content() != files[name]:
                files[name] = document.saved()
        return files

    def _run(self, *args: str) -> str:
        self._workspace.show(self._current_files())
        return self._workspace.run(*args)
