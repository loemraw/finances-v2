"""The gate every new state of the books goes through: hledger's checks and an id per entry.

hledger has to confirm what the engine reads in the files: where each transaction starts, and its
id. Listing them all takes seconds with years of data. So when most of the files are already
accepted, hledger lists only these:

- each transaction that's new or changed, and any that shares an id with one
- each transaction without an id, wherever it is

And it names every id it finds, which must be the ones the engine finds, each as often. If
anything differs, or too much has changed, the full list decides.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from functools import cache, cached_property
from pathlib import Path

from ..services.errors import DomainValidationError
from .hledger import Hledger, Names, Transaction
from .journal import Block, Document, decode, new_id, with_id
from .records import Snapshot

# A query gets slower with each id in it, until listing everything is faster.
_MOST_IDS_IN_A_QUERY = 100
_PLAIN_ID_RE = re.compile(r"[0-9A-Za-z_-]+")


class Workspace:
    """A scratch folder where hledger can look at files that aren't the real ones yet."""

    def __init__(self, folder: Path, hledger: Hledger) -> None:
        self._root = folder
        self._folder = folder / "journal"
        self._folder.mkdir(0o700, parents=True)
        self._hledger = hledger
        self._shown: Snapshot = {}
        self._copies = 0

    def copy(self, files: Snapshot) -> Workspace:
        """Another folder with these files, so that hledger can read them while this one changes."""
        self._copies += 1
        other = Workspace(self._root / f"copy{self._copies}", self._hledger)
        other.show(files)
        return other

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

    def outputs(self, commands: Sequence[Sequence[str]], also: str) -> list[str]:
        return self._hledger.outputs(self._folder, commands, also)

    def included_files(self) -> frozenset[str]:
        return self._hledger.included_files(self._folder)

    def undeclared(self) -> set[tuple[str, ...]]:
        return self._hledger.undeclared(self._folder)

    def names(self) -> Names:
        return self._hledger.names(self._folder)

    def check(self) -> tuple[list[Transaction], Names]:
        return self._hledger.check(self._folder)

    def check_some(self, ids: Set[str]) -> tuple[list[Transaction], Counter[str], Names]:
        return self._hledger.check_some(self._folder, ids)


class FileView:
    """What the engine reads in a file. It's kept for as long as the file stays the same."""

    def __init__(self, content: bytes) -> None:
        self.document = Document(decode(content))  # shared, so change only a copy of it

    @cached_property
    def by_id_value(self) -> dict[str, list[int]]:
        """The transactions with each `id:` in them, one on a posting included.

        In lower case, because an hledger query makes no difference either.
        """
        found: defaultdict[str, list[int]] = defaultdict(list)
        for index, block in enumerate(self.document.blocks):
            for value in block.id_values:
                found[value.lower()].append(index)
        return dict(found)

    @cached_property
    def without_id_value(self) -> list[int]:
        blocks = self.document.blocks
        return [i for i, block in enumerate(blocks) if block.is_transaction and not block.id_values]

    @cached_property
    def lines(self) -> list[int]:
        return [line for line, _ in self.document.lines()]

    @cached_property
    def texts(self) -> Counter[str]:
        return Counter(block.text for block in self.document.blocks if block.is_transaction)


@dataclass(frozen=True)
class Accepted:
    """Files that hledger accepts, in which every transaction has an id of its own."""

    files: Snapshot
    views: Mapping[str, FileView]  # of the files that hledger reads
    names: Names

    @property
    def documents(self) -> dict[str, Document]:
        return {name: view.document for name, view in self.views.items()}


def accept(
    files: Snapshot,
    workspace: Workspace,
    start: Accepted | None = None,
    recorded: Snapshot | None = None,
) -> Accepted:
    """Check the files and give ids where they're missing. Raises if hledger refuses them.

    `start` is an earlier state that was accepted. The closer it is, the less there is to do.
    `recorded` is the last one in the history. Both tell a transaction from a copy of it.
    """
    workspace.show(files)
    assumed = start.views.keys() if start and _same_includes(start.files, files) else None
    included = workspace.included_files() if assumed is None else assumed
    for _ in range(2):
        workspace.show(files)
        views = _views(files, included, start)
        confirmed = _confirm_changes(views, start, workspace) if start else None
        if confirmed is None:
            if included is assumed:
                # hledger may read other files after all.
                included = workspace.included_files()
                views = _views(files, included, start)
            confirmed = _confirm_all(views, workspace)
        transactions, names = confirmed
        complete = _give_ids(files, views, transactions, start, recorded or {})
        if complete == files:
            return Accepted(files, views, names)
        files = complete
    raise DomainValidationError("Some transactions couldn't be given an id.")


def _views(files: Snapshot, included: Set[str], start: Accepted | None) -> dict[str, FileView]:
    return {
        name: start.views[name]
        if start and name in start.views and start.files[name] == files[name]
        else FileView(files[name])
        for name in sorted(included)
    }


def _same_includes(one: Snapshot, other: Snapshot) -> bool:
    """Whether hledger reads the same files: they have the same names, and the same includes."""

    def includes(content: bytes) -> list[bytes]:
        if b"include" not in content:
            return []
        # An include in a `comment` block is none, so the start and end of those count as well.
        lines = content.split(b"\n")
        return [line for line in lines if b"include" in line or b"comment" in line]

    return one.keys() == other.keys() and all(
        content == other[name] or includes(content) == includes(other[name])
        for name, content in one.items()
    )


def _confirm_changes(
    views: Mapping[str, FileView], start: Accepted, workspace: Workspace
) -> tuple[list[Transaction], Names] | None:
    """Have hledger confirm what differs from `start`. None if that takes the full list."""
    ids: set[str] = set()
    for name, view in views.items():
        old = start.views.get(name)
        if view is not old:
            changed = view.texts - old.texts if old else view.texts
            for block in view.document.blocks:
                if block.text in changed:
                    ids.update(block.id_values)
    if len(ids) > _MOST_IDS_IN_A_QUERY or not all(map(_PLAIN_ID_RE.fullmatch, ids)):
        return None

    expected: dict[tuple[str, int], str | None] = {}
    all_values: Counter[str] = Counter()
    for name, view in views.items():
        indexes = set(view.without_id_value)
        for value in ids:
            indexes.update(view.by_id_value.get(value.lower(), ()))
        blocks = view.document.blocks
        expected.update({(name, view.lines[i]): blocks[i].id for i in indexes})
        all_values.update({value: len(found) for value, found in view.by_id_value.items()})

    transactions, values, names = workspace.check_some(ids)
    if values != all_values or _places(transactions) != expected:
        return None
    return transactions, names


def _confirm_all(
    views: Mapping[str, FileView], workspace: Workspace
) -> tuple[list[Transaction], Names]:
    transactions, names = workspace.check()
    ours = {
        (name, line): block.id
        for name, view in views.items()
        for line, block in view.document.lines()
        if block.is_transaction
    }
    if differences := ours.items() ^ _places(transactions).items():
        file, line = min(place for place, _ in differences)
        raise DomainValidationError(
            f"{file}:{line}: the app can't tell which transaction this is. Is it written in an "
            "unusual way?"
        )
    return transactions, names


def _places(transactions: list[Transaction]) -> dict[tuple[str, int], str | None]:
    return {(found.file, found.line): found.id for found in transactions}


def _give_ids(
    files: Snapshot,
    views: Mapping[str, FileView],
    transactions: list[Transaction],
    start: Accepted | None,
    recorded: Snapshot,
) -> Snapshot:
    def index_of(found: Transaction) -> int:
        return bisect_left(views[found.file].lines, found.line)

    @cache
    def recorded_view(file: str) -> FileView | None:
        return FileView(recorded[file]) if file in recorded else None

    def order(found: Transaction) -> tuple[int, int, str, int]:
        """The original comes first. If nothing tells which that is, the one further up does."""
        block = views[found.file].document.blocks[index_of(found)]
        accepted_view = start.views.get(found.file) if start else None
        return (
            _difference(block, accepted_view),
            _difference(block, recorded_view(found.file)),
            found.file,
            found.line,
        )

    by_id: defaultdict[str | None, list[Transaction]] = defaultdict(list)
    for found in transactions:
        by_id[found.id].append(found)
    without = by_id.pop(None, [])
    for same in by_id.values():
        if len(same) > 1:
            without += sorted(same, key=order)[1:]

    changed: dict[str, Document] = {}
    for found in without:
        if found.file not in changed:
            changed[found.file] = views[found.file].document.copy()
        document, index = changed[found.file], index_of(found)
        document.replace(index, with_id(document.blocks[index].text, new_id()))
    return {**files, **{name: document.saved() for name, document in changed.items()}}


def _difference(block: Block, earlier: FileView | None) -> int:
    """How far a transaction is from the one with its id in an earlier version of its file.

    0 if it's the same, 1 if its text changed, and 2 if there was none.
    """
    if earlier is None or block.id is None:
        return 2
    blocks = [earlier.document.blocks[i] for i in earlier.by_id_value.get(block.id.lower(), ())]
    texts = [old.text for old in blocks if old.id == block.id]
    return int(block.text not in texts) if texts else 2
