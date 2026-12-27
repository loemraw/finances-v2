"""A write in the making. Nothing reaches the books before it's accepted as a whole."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from typing import Any

from ..services.errors import ConflictError, DomainValidationError, NotFoundError
from .accept import Accepted, Workspace, accept
from .hledger import MAIN, Names, parse_report, table
from .journal import (
    ACCOUNTS,
    OTHER_ID,
    Document,
    declared,
    decode,
    new_id,
    shown_decimals,
    single_transaction,
    transaction_id,
    with_id,
    with_mark,
    with_renamed_account,
    with_tags,
    writable,
)
from .names import account_name, asset_name, tag_value
from .records import Entry, Snapshot
from .rules import Months, Rule, read_rules, set_monthly

_PRICES = "prices.journal"
# What the banks sent, as comments. Only books that a bank fills have it.
BANK = "bank.journal"
_YEAR_FILE_RE = re.compile(r"transactions/\d{4}\.journal")
# What every account holds, and the accounts that hold nothing.
_BALANCES = [
    ["accounts"],
    ["balance", "-E", "-N", "--flat", "-O", "csv", "--layout", "bare"],
]


def find_entry(documents: dict[str, Document], entry_id: str) -> tuple[Document, int, Entry]:
    for file, document in documents.items():
        index = document.find(entry_id)
        if index is not None:
            text = document.blocks[index].text
            line = next(line for i, (line, _) in enumerate(document.lines()) if i == index)
            return document, index, Entry(entry_id, text, file, line)
    raise NotFoundError("There's no such transaction.")


def texts_of(documents: dict[str, Document]) -> dict[str, str]:
    blocks = (block for document in documents.values() for block in document.blocks)
    return {block.id: block.text for block in blocks if block.id}


def _declared(names: Names) -> dict[str, set[str]]:
    return {"account": set(names.declared_accounts), "commodity": set(names.declared_assets)}


def _rows(answers: list[str]) -> list[tuple[str, ...]]:
    """What `_BALANCES` says, in an order that doesn't depend on hledger."""
    names, balances = answers
    rows = [tuple(row.values()) for row in table(balances)]
    return sorted([*rows, *((name,) for name in names.splitlines())])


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
        # None when it takes hledger to say.
        self._declared: dict[str, set[str]] | None = _declared(start.names)
        self._threads = ThreadPoolExecutor()
        self._confirmations: list[Callable[[], None]] = []
        self._foreseen: list[Callable[[], None]] = []

    def close(self) -> None:
        self._threads.shutdown()

    def report(self, *args: str) -> Any:
        """Like `Books.report`, with what the draft has done so far."""
        return parse_report(self._run(*args, "-O", "json"))

    def lines(self, *args: str) -> list[str]:
        return [line for line in self._run(*args).splitlines() if line.strip()]

    def outputs(self, *commands: Sequence[str], also: str = "") -> list[str]:
        """Like `Books.outputs`."""
        self._workspace.show(self._current_files())
        return self._workspace.outputs(commands, also)

    def names(self) -> Names:
        """Like `Books.names`."""
        files = self._current_files()
        if files == self._start.files:
            return self._start.names
        self._workspace.show(files)
        return self._workspace.names()

    def symbols(self) -> list[str]:
        """The assets of the books, and those that the draft declares. This doesn't ask hledger."""
        return list(dict.fromkeys([*self._start.names.assets, *self.assets()]))

    def confirm(
        self, *commands: Sequence[str], judge: Callable[[list[str]], None], also: str = ""
    ) -> None:
        """Have `judge` look at what hledger says about the draft as it is now.

        It raises if that isn't what was meant, and then nothing is saved. hledger answers while
        it also checks the finished draft, so this takes hardly any longer.
        """
        answers = self._ask(commands, also)
        self._confirmations.append(lambda: judge(answers.result()))

    def foresee(
        self, *commands: Sequence[str], read: Callable[[list[str]], None], also: str = ""
    ) -> None:
        """Have `read` look at what hledger will say once the draft, as it is now, is saved.

        It's for what comes after a save, such as the answer to it. This way nothing has to be read
        when the save counts already, and if `read` raises, nothing is saved. It's called once
        the draft is accepted, and hledger answers in the meantime.
        """
        answers = self._ask(commands, also)
        self._foreseen.append(lambda: read(answers.result()))

    def entry(self, entry_id: str) -> Entry:
        return find_entry(self._documents, entry_id)[2]

    def texts(self) -> dict[str, str]:
        """The text of each transaction by its id."""
        return texts_of(self._documents)

    def add(self, text: str, *, before: str | None = None, after: str | None = None) -> str:
        """Add one transaction to the file of its year, and return its id.

        With the id of another one, it goes right before or after that. Within a day, hledger goes
        by the order in the files.
        """
        text, year = single_transaction(text)
        entry_id = transaction_id(text)
        if entry_id is None or self._has(entry_id):
            entry_id = new_id()
            text = with_id(text, entry_id)
        if before or after:
            self._insert(text, before=before, after=after)
        else:
            self._append(f"transactions/{year}.journal", text, blank_line=True)
        return entry_id

    def move(self, entry_id: str, *, before: str | None = None, after: str | None = None) -> None:
        """Put a transaction right before or after another one."""
        _, index, entry = find_entry(self._documents, entry_id)
        document = self._editable(entry.file)
        text = document.blocks[index].text.replace("\r\n", "\n")
        document.remove(index)
        self._insert(text, before=before, after=after)

    def replace(self, entry_id: str, text: str, *, expected: str) -> None:
        """Give a transaction a new text, in the same place."""
        text, _ = single_transaction(text)
        given = transaction_id(text)
        if given is None:
            text = with_id(text, entry_id)
        elif given != entry_id:
            raise DomainValidationError(OTHER_ID)
        document, index = self._expected_entry(entry_id, expected)
        document.replace(index, document.in_own_newlines(text))

    def unchanged(self, entry_id: str, expected: str) -> Entry:
        """A transaction that's still the text the person saw. Raises if it isn't."""
        entry = self.entry(entry_id)
        if not _same_text(entry.text, expected):
            raise ConflictError("This changed since you opened it. Look at it again first.")
        return entry

    def set_mark(self, ids: Collection[str], mark: str) -> None:
        """Mark transactions with `!` or `*`, or with nothing. All else in them stays."""
        for file, document in list(self._documents.items()):
            for index, block in enumerate(document.blocks):
                if block.id in ids and (text := with_mark(block.text, mark)) != block.text:
                    self._editable(file).replace(index, text)

    def set_account(self, entry_id: str, old: str, new: str) -> None:
        """Give what one transaction books to an account to another. All else in it stays."""
        document, index, entry = find_entry(self._documents, entry_id)
        text = with_renamed_account(document.blocks[index], old, account_name(new), ())
        self._editable(entry.file).replace(index, text)

    def delete(self, entry_id: str, *, expected: str) -> None:
        document, index = self._expected_entry(entry_id, expected)
        document.remove(index)

    def declare_account(self, name: str) -> None:
        self._declare("account", account_name(name), f"account {name}")

    def declare_asset(self, symbol: str, *, decimals: int | None = None) -> None:
        """`decimals` is how many of them hledger shows. It also makes 1,125 mean a thousand."""
        example = "" if decimals is None else f"1,000.{'0' * decimals} "
        self._declare("commodity", symbol, f"commodity {example}{asset_name(symbol)}")

    def accounts(self) -> dict[str, dict[str, str]]:
        """The accounts declared in accounts.journal, with their tags."""
        return declared(self._documents, "account")

    def assets(self) -> dict[str, dict[str, str]]:
        """The assets declared in accounts.journal, with their tags."""
        return declared(self._documents, "commodity")

    def decimals(self) -> dict[str, int]:
        """How many decimals accounts.journal shows of each asset."""
        return shown_decimals(self._documents)

    def tag_account(self, name: str, tags: Mapping[str, str | None]) -> None:
        """Set or (with None) remove tags of an account. All else on its line stays."""
        self._tag(("account", account_name(name)), f"account {name}", tags)

    def tag_asset(self, symbol: str, tags: Mapping[str, str | None]) -> None:
        self._tag(("commodity", symbol), f"commodity {asset_name(symbol)}", tags)

    def rename_account(self, old: str, new: str, *, keep: Collection[str] = ()) -> None:
        """Rename an account and those under it in every file, except for the ones to keep."""
        account_name(new)
        before = self._ask(_BALANCES)
        for file, document in list(self._documents.items()):
            for index, block in enumerate(document.blocks):
                text = with_renamed_account(block, old, new, keep)
                if text != block.text:
                    self._editable(file).replace(index, text)
        self._declared = None
        after = self._ask(_BALANCES)

        def renamed(row: tuple[str, ...]) -> tuple[str, ...]:
            directive = Document(f"account {row[0]}").blocks[0]
            text = with_renamed_account(directive, old, new, keep)
            return (text.removeprefix("account "), *row[1:])

        def confirm() -> None:
            if _rows(after.result()) != sorted(map(renamed, _rows(before.result()))):
                raise DomainValidationError(
                    f"{old} can't be renamed here, because the books also name it in a way the app "
                    "doesn't change, such as an alias or an `apply account`. Rename it by hand."
                )

        self._confirmations.append(confirm)

    def set_price(self, day: date, symbol: str, price: Decimal, *, unit: str) -> None:
        """Record what one of an asset is worth on a day, in place of what that day had."""
        amount = self.amount(price, unit)
        line = f"P {day} {asset_name(symbol)} {amount}"
        document = self._editable(_PRICES)
        for index in range(len(document.blocks) - 1, -1, -1):
            block = document.blocks[index]
            if block.key == ("price", str(day), symbol) and block.priced_in == unit:
                comment = block.text.partition(";")[2]
                document.replace(index, f"{line}  ;{comment}" if comment else line)
                return
        self._append(_PRICES, line, blank_line=False)

    def rules(self) -> list[Rule]:
        """The `~` rules, which say what a month should come to."""
        return read_rules(self._documents)

    def set_monthly(self, account: str, months: Months, target: tuple[Decimal, str] | None) -> None:
        """Set what one month should come to, or all from one on. See `rules.set_monthly`."""
        set_monthly(self._documents, self._editable, account, months, target, self.amount)

    def amount(self, number: Decimal, symbol: str) -> str:
        """An amount as hledger reads it: some assets are declared with a decimal comma."""
        text = f"{number:f}"
        has_comma = False
        for block in self._documents[ACCOUNTS].blocks if ACCOUNTS in self._documents else ():
            if block.key == ("commodity", symbol) and block.has_example:
                has_comma = block.has_decimal_comma  # the last one counts
        if has_comma:
            text = text.replace(".", ",")
        return f"{text} {asset_name(symbol)}"

    def read(self, file: str) -> str:
        """The text of one of the books' files, such as prices.journal."""
        if file == BANK and file not in self._documents:
            # Undoing the change that started it takes the include away, but keeps later lines.
            return decode(self._start.files.get(file, b""))
        if file not in self._documents:
            raise DomainValidationError(f"{file} isn't one of the books' files.")
        return self._documents[file].text()

    def put(self, file: str, text: str) -> None:
        """Replace the text of one of the books' files, or start bank.journal or a new year."""
        if file not in self._documents:
            if file == BANK:
                self._append(MAIN, f"include {file}", blank_line=False)
            elif not _YEAR_FILE_RE.fullmatch(file):
                raise DomainValidationError(f"{file} isn't one of the books' files.")
        old = self._documents.get(file)
        new = self._documents[file] = Document(writable(text))
        new.has_mark = new.has_mark or (old is not None and old.has_mark)
        self._changed.add(file)
        self._declared = None

    def finish(self) -> Accepted:
        """The files as they should become. Raises if hledger refuses them."""
        files = self._current_files()
        if files == self._start.files:
            self._confirm()
            self._foresee()
            return self._start
        try:
            accepted = accept(files, self._workspace, self._start)
        except DomainValidationError:
            self._confirm()  # it may know better what's wrong
            raise
        if unread := sorted(self._changed - accepted.views.keys()):
            raise DomainValidationError(f"main.journal doesn't include {', '.join(unread)}.")
        self._confirm()
        self._foresee()
        return accepted

    def _confirm(self) -> None:
        for confirm in self._confirmations:
            confirm()

    def _foresee(self) -> None:
        for foresee in self._foreseen:
            foresee()

    def _ask(self, commands: Sequence[Sequence[str]], also: str = "") -> Future[list[str]]:
        """hledger's answers about the draft as it is now, while the draft goes on."""
        workspace = self._workspace.copy(self._current_files())
        return self._threads.submit(workspace.outputs, commands, also)

    def _expected_entry(self, entry_id: str, expected: str) -> tuple[Document, int]:
        """Where to change a transaction, if it's still the text the person saw."""
        self.unchanged(entry_id, expected)
        _, index, entry = find_entry(self._documents, entry_id)
        return self._editable(entry.file), index

    def _has(self, entry_id: str) -> bool:
        return any(document.find(entry_id) is not None for document in self._documents.values())

    def _editable(self, file: str) -> Document:
        if file not in self._changed:
            shared = self._documents.get(file)
            self._documents[file] = shared.copy() if shared else Document("")
            self._changed.add(file)
        return self._documents[file]

    def _insert(self, text: str, *, before: str | None, after: str | None) -> None:
        _, index, entry = find_entry(self._documents, before or after or "")
        document = self._editable(entry.file)
        document.insert_apart(index - 1 if before else index, document.in_own_newlines(text))

    def _append(self, file: str, text: str, *, blank_line: bool) -> None:
        document = self._editable(file)
        document.append(document.in_own_newlines(text), blank_line=blank_line)

    def _declare(self, kind: str, name: str, directive: str) -> None:
        if self._declared is None:
            self._declared = _declared(self.names())
        if name not in self._declared[kind]:
            self._append(ACCOUNTS, directive, blank_line=False)
            self._declared[kind].add(name)

    def _tag(self, key: tuple[str, str], directive: str, tags: Mapping[str, str | None]) -> None:
        for value in tags.values():
            tag_value(value or "")
        document = self._editable(ACCOUNTS)
        if not any(block.key == key for block in document.blocks):
            # Declared somewhere else, or nowhere. Saying it twice is fine with hledger.
            self._append(ACCOUNTS, directive, blank_line=False)
        # What only an earlier line about it says holds as well, so all of them change.
        *others, last = [i for i, block in enumerate(document.blocks) if block.key == key]
        document.replace(last, with_tags(document.blocks[last].text, tags))
        for index in others:
            text = with_tags(document.blocks[index].text, dict.fromkeys(tags))
            document.replace(index, text)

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
