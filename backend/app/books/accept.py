"""The gate every new state of the books goes through: hledger's checks and an id per entry."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..services.errors import DomainValidationError
from .hledger import Hledger, Transaction
from .journal import Document, decode, encode, new_id, with_id
from .records import Snapshot


class Workspace:
    """A scratch folder where hledger can look at files that aren't the real ones yet."""

    def __init__(self, folder: Path, hledger: Hledger) -> None:
        self._folder = folder / "journal"
        self._folder.mkdir(0o700)
        self._hledger = hledger
        self._shown: Snapshot = {}

    def show(self, files: Snapshot) -> None:
        for name in self._shown.keys() - files.keys():
            (self._folder / name).unlink()
        for name, content in files.items():
            if self._shown.get(name) != content:
                path = self._folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
        self._shown = dict(files)

    def run(self, *args: str) -> str:
        return self._hledger.run(self._folder, *args)

    def included_files(self) -> frozenset[str]:
        return self._hledger.included_files(self._folder)

    def check(self) -> list[Transaction]:
        return self._hledger.check(self._folder)


@dataclass(frozen=True)
class Accepted:
    """Files that hledger accepts, in which every transaction has an id of its own."""

    files: Snapshot
    included: frozenset[str]  # the files that hledger reads
    ids: frozenset[str]


def accept(files: Snapshot, workspace: Workspace, start: Accepted | None = None) -> Accepted:
    """Check the files and give ids where they're missing. Raises if hledger refuses them.

    `start` is what they were made from. It saves asking again which files belong to the books.
    """
    workspace.show(files)
    if start and _includes(start.files) == _includes(files):
        included = start.included
    else:
        included = workspace.included_files()
    for _ in range(2):
        workspace.show(files)
        transactions = workspace.check()
        complete = _give_ids(files, included, transactions)
        if complete == files:
            ids = frozenset(found.id for found in transactions if found.id)
            return Accepted(files, included, ids)
        files = complete
    raise DomainValidationError("Some transactions couldn't be given an id.")


def _includes(files: Snapshot) -> dict[str, list[bytes]]:
    """All that decides which files hledger reads: their names, and any line that may include."""
    return {
        name: [line for line in content.split(b"\n") if b"include" in line]
        for name, content in files.items()
    }


def _give_ids(
    files: Snapshot, included: frozenset[str], transactions: list[Transaction]
) -> Snapshot:
    documents = {name: Document(decode(files[name])) for name in included}
    at = {
        (name, line): index
        for name, document in documents.items()
        for index, (line, block) in enumerate(document.lines())
        if block.is_transaction
    }
    ours = {place: documents[place[0]].blocks[index].id for place, index in at.items()}
    theirs = {(found.file, found.line): found.id for found in transactions}
    if ours != theirs:
        file, line = min(place for place, _ in ours.items() ^ theirs.items())
        raise DomainValidationError(
            f"{file}:{line}: the app can't tell which transaction this is. Is it written in an "
            "unusual way?"
        )
    changed: set[str] = set()
    seen: set[str] = set()
    for found in transactions:
        entry_id = found.id
        # Of two transactions with the same id, the later one is the copy.
        if entry_id is None or entry_id in seen:
            entry_id = new_id()
            index = at[found.file, found.line]
            document = documents[found.file]
            document.replace(index, with_id(document.blocks[index].text, entry_id))
            changed.add(found.file)
        seen.add(entry_id)
    return {**files, **{name: encode(documents[name].text()) for name in changed}}
