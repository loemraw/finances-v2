"""The books engine, with the real hledger and real git on folders in tmp_path.

Results are checked by running hledger and git on the folder, so a mistake in how the
engine reads its own books can't hide a mistake in how it writes them.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import random
import re
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import pytest
from app.books import Books, asset_name, quantity, query_terms
from app.config import Settings
from app.services.errors import (
    ConflictError,
    DomainError,
    DomainValidationError,
    NotFoundError,
    ServiceUnavailableError,
)

ROOT = Path(__file__).resolve().parent.parent.parent
SPAWN = multiprocessing.get_context("spawn")
GIT_IDENTITY = ("-c", "user.name=Someone", "-c", "user.email=someone@example.com")


@dataclass(frozen=True)
class Home:
    """The folder of the books, seen from outside the engine."""

    path: Path
    program: str

    def create(self) -> Books:
        return Books.create(self.path, hledger=self.program)

    def open(self) -> Books:
        return Books.open(self.path, hledger=self.program)

    def hledger(self, *args: str) -> str:
        return run(self.program, "-f", str(self.path / "main.journal"), *args)

    def git(self, *args: str) -> str:
        return run("git", "-C", str(self.path), *GIT_IDENTITY, *args)

    def check(self) -> None:
        self.hledger("check", "commodities", "accounts")

    def transactions(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = json.loads(self.hledger("print", "-O", "json"))
        return found

    def descriptions(self) -> list[str]:
        """In file order, as long as the dates are the same."""
        return [t["tdescription"] for t in self.transactions()]

    def ids(self) -> list[str]:
        """Of every transaction in file order. Fails if one hasn't exactly one."""
        return [entry_id for entry_id, _ in self.entries()]

    def entries(self) -> list[tuple[str, str]]:
        """The id and description of every transaction."""
        found = []
        for t in self.transactions():
            [entry_id] = [value for name, value in t["ttags"] if name == "id"]
            found.append((entry_id, t["tdescription"]))
        return found

    def files(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.path)): path.read_bytes()
            for path in sorted(self.path.rglob("*.journal"))
            if ".git" not in path.parts
        }

    def state(self) -> tuple[dict[str, bytes], str, str]:
        """Everything a refused or empty write must leave alone."""
        return (
            self.files(),
            self.git("rev-parse", "HEAD"),
            self.git("status", "--porcelain", "--", "*.journal"),
        )

    def messages(self) -> list[str]:
        return self.git("log", "--format=%s").splitlines()

    def is_clean(self) -> bool:
        return self.git("status", "--porcelain", "--", "*.journal") == ""

    def edit(self, file: str, old: str, new: str) -> None:
        """A change made by hand."""
        path = self.path / file
        content = path.read_bytes()
        assert content.count(old.encode()) == 1
        path.write_bytes(content.replace(old.encode(), new.encode()))

    def append(self, file: str, text: str) -> None:
        with (self.path / file).open("ab") as handle:
            handle.write(text.encode())


def run(*command: str) -> str:
    result = subprocess.run(command, check=False, capture_output=True)
    assert result.returncode == 0, f"{command}: {result.stderr.decode()}"
    return result.stdout.decode()


def tx(description: str, amount: str = "5.00 USD", date: str = "2026-01-05") -> str:
    return f"{date} {description}\n    Expenses:Food  {amount}\n    Assets:Checking"


def add(books: Books, text: str) -> str:
    with books.write("Add") as draft:
        return draft.add(text)


def edit(books: Books, entry_id: str, old: str, new: str) -> None:
    text = books.entry(entry_id).text
    assert text.count(old) == 1
    with books.write("Edit") as draft:
        draft.replace(entry_id, text.replace(old, new), expected=text)


def delete(books: Books, entry_id: str) -> None:
    with books.write("Delete") as draft:
        draft.delete(entry_id, expected=books.entry(entry_id).text)


def edit_file(books: Books, file: str, old: str, new: str) -> None:
    with books.write(f"Edit {file}") as draft:
        text = draft.read(file)
        assert text.count(old) == 1
        draft.put(file, text.replace(old, new))


def changed_lines(diff: str) -> str:
    """The added and removed lines of a diff, without the context around them."""
    return "\n".join(
        line
        for line in diff.splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )


@pytest.fixture(scope="session")
def hledger() -> str:
    named = shutil.which(os.environ.get("HLEDGER_BIN") or "")
    installed = shutil.which(ROOT / ".local" / "bin" / "hledger")
    program = named or installed
    if program is None:
        pytest.fail(
            "hledger is missing. Run scripts/install-hledger, or set HLEDGER_BIN."
        )
    return str(Path(program).resolve())


@pytest.fixture(autouse=True)
def plain_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """No personal git settings, and no repository named by a git hook running the tests."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture()
def home(tmp_path: Path, hledger: str) -> Home:
    return Home(tmp_path / "books", hledger)


def set_up(home: Home) -> Books:
    books = home.create()
    with books.write("Set up") as draft:
        for account in ("Assets:Checking", "Expenses:Food", "Income:Salary"):
            draft.declare_account(account)
        for asset in ("USD", "BTC", "VTI"):
            draft.declare_asset(asset)
    return books


@pytest.fixture(scope="session")
def template(tmp_path_factory: pytest.TempPathFactory, hledger: str) -> Path:
    """Books to copy, because making them for every test takes most of the time."""
    home = Home(tmp_path_factory.mktemp("template") / "books", hledger)
    set_up(home)
    return home.path


@pytest.fixture()
def books(home: Home, template: Path) -> Books:
    """Books with a few accounts and assets, and no transactions."""
    shutil.copytree(template, home.path)
    return home.open()


# New books


def test_new_books_are_valid_and_empty(home: Home) -> None:
    books = home.create()

    home.check()
    for report in ("accounts", "commodities", "print"):
        assert home.hledger(report) == ""
        assert books.lines(report) == []
    assert books.report("print") == []
    names = set(home.files())
    assert {
        "main.journal",
        "accounts.journal",
        "prices.journal",
        "budget.journal",
    } < names
    assert any(name.startswith("transactions/") for name in names)
    assert home.git("rev-parse", "--show-toplevel").strip() == str(home.path.resolve())
    assert home.is_clean()


def test_create_and_open_refuse_the_wrong_folder(home: Home) -> None:
    with pytest.raises(NotFoundError):
        home.open()

    home.path.mkdir()
    (home.path / "main.journal").write_text("; someone's books\n")
    with pytest.raises(ConflictError):
        home.create()
    assert home.files() == {"main.journal": b"; someone's books\n"}


@pytest.mark.parametrize("folder_exists", [False, True])
def test_only_the_owner_can_read_the_books(home: Home, folder_exists: bool) -> None:
    previous = os.umask(0o022)
    try:
        if folder_exists:
            home.path.mkdir(mode=0o755)
        books = set_up(home)
        add(books, tx("Lunch"))
        add(books, tx("Older", date="2019-01-05"))
    finally:
        os.umask(previous)

    assert home.path.stat().st_mode & 0o777 == 0o700
    modes = {name: (home.path / name).stat().st_mode & 0o777 for name in home.files()}
    assert modes == dict.fromkeys(modes, 0o600)


# Reading


def test_report_numbers_are_exact(books: Books) -> None:
    numbers = ["0.00000001", "1234567890.12", "12345678901234567.89", "-0.1"]
    for number in numbers:
        add(books, tx(f"Buy {number}", f"{number} BTC"))

    def has_float(value: Any) -> bool:
        if isinstance(value, dict):
            return any(has_float(item) for item in value.values())
        if isinstance(value, list):
            return any(has_float(item) for item in value)
        return isinstance(value, float)

    report = books.report("print")
    amounts = [t["tpostings"][0]["pamount"][0] for t in report]
    assert [quantity(amount) for amount in amounts] == [Decimal(n) for n in numbers]
    assert all(isinstance(quantity(amount), Decimal) for amount in amounts)
    assert not has_float(report)
    assert not has_float(books.report("balance"))


def test_reports_follow_changes_made_by_hand(home: Home, books: Books) -> None:
    file = books.entry(add(books, tx("Lunch", "1.00 USD"))).file

    def spent() -> list[Decimal]:
        found = books.report("print", "acct:Food")
        return [quantity(t["tpostings"][0]["pamount"][0]) for t in found]

    assert spent() == [Decimal(1)]
    for old, new in [(1, 2), (2, 3), (3, 4)]:  # always the same file size
        home.edit(file, f"{old}.00 USD", f"{new}.00 USD")
        assert spent() == [Decimal(new)]

    (home.path / "transactions" / "2019.journal").write_text(
        tx("Older", "9.00 USD", date="2019-01-05") + "\n"
    )
    assert spent() == [Decimal(9), Decimal(4)]


@pytest.mark.parametrize(
    ("search", "found"),
    [
        ("desc:bakery", ["Bakery"]),
        ('desc:"whole foods"', ["Whole Foods"]),
        ("desc:'whole foods'", ["Whole Foods"]),
        ('"desc:whole foods"', ["Whole Foods"]),
        ("  desc:whole   acct:checking ", ["Whole Foods", "Foods, whole"]),
        ("not:desc:whole", ["Bakery"]),
        ("", ["Whole Foods", "Foods, whole", "Bakery"]),
    ],
)
def test_search_text_becomes_query_terms(
    books: Books, search: str, found: list[str]
) -> None:
    with books.write("Add") as draft:
        for description in ("Whole Foods", "Foods, whole", "Bakery"):
            draft.add(tx(description))

    report = books.report("print", *query_terms(search))
    assert [t["tdescription"] for t in report] == found


@pytest.mark.parametrize(
    "search",
    [
        "-f other.journal",
        "desc:lunch --output-file=out.txt",
        "desc:lunch '-o' out.txt",
        '"-f" other.journal',
        "@arguments",
        "desc:lunch '@arguments'",
        'desc:"whole foods',
        "trader joe's",
    ],
)
def test_search_text_with_options_or_an_open_quote_is_refused(search: str) -> None:
    with pytest.raises(DomainValidationError):
        query_terms(search)


# Writing


@pytest.mark.parametrize(
    "bad",
    [
        "2026-01-06 Unbalanced\n    Expenses:Food  5 USD\n    Assets:Checking  5 USD",
        tx("Unknown asset", "5 USDD"),
        "2026-01-06 Unknown account\n    Expenses:Fod  5 USD\n    Assets:Checking",
    ],
    ids=["unbalanced", "unknown asset", "unknown account"],
)
def test_a_refused_write_changes_nothing(home: Home, books: Books, bad: str) -> None:
    add(books, tx("Lunch"))
    before = home.state()

    with pytest.raises(DomainValidationError) as refused, books.write("Bad") as draft:
        draft.declare_account("Expenses:Rent")
        draft.put("prices.journal", "P 2026-01-05 VTI 250 USD\n")
        draft.add(bad)

    assert home.state() == before
    message = str(refused.value)
    assert message
    assert not re.search(r"(?<![\w.])/\w", message), f"names a folder: {message}"


def test_an_exception_inside_a_write_discards_it(home: Home, books: Books) -> None:
    lunch = add(books, tx("Lunch"))
    before = home.state()

    with pytest.raises(RuntimeError), books.write("Give up") as draft:
        draft.declare_account("Expenses:Rent")
        draft.put("prices.journal", "P 2026-01-05 VTI 250 USD\n")
        dinner = draft.add(tx("Dinner"))
        draft.delete(lunch, expected=draft.entry(lunch).text)
        # The draft shows what it has done so far, which rules out an empty one passing.
        assert "Dinner" in draft.entry(dinner).text
        assert [t["tdescription"] for t in draft.report("print")] == ["Dinner"]
        assert "Expenses:Rent" in draft.lines("accounts", "--declared")
        assert draft.read("prices.journal") == "P 2026-01-05 VTI 250 USD\n"
        raise RuntimeError

    assert home.state() == before
    add(books, tx("Dinner"))
    assert home.descriptions() == ["Lunch", "Dinner"]


def test_a_write_without_changes_adds_no_entry(home: Home, books: Books) -> None:
    lunch = add(books, tx("Lunch"))
    before = home.state()

    with books.write("Nothing"):
        pass
    with books.write("The same again") as draft:
        text = draft.entry(lunch).text
        draft.replace(lunch, text, expected=text)
        draft.put("prices.journal", draft.read("prices.journal"))
        draft.declare_account("Assets:Checking")
        draft.declare_asset("USD")

    assert home.state() == before


WRITES = 4


def add_and_append(books: Books, name: str) -> None:
    """Writes that each depend on what's in the books at that moment."""
    for number in range(WRITES):
        with books.write(f"{name} {number}") as draft:
            draft.add(tx(f"{name} {number}"))
            prices = draft.read("prices.journal")
            draft.put("prices.journal", f"{prices}; {name} {number}\n")


def add_and_append_in_a_process(home: Home, name: str, ready: Any) -> None:
    books = home.open()
    ready.wait()
    add_and_append(books, name)


@pytest.mark.parametrize("kind", ["threads", "processes"])
def test_writers_at_the_same_time_lose_nothing(
    home: Home, books: Books, kind: str
) -> None:
    names = ["first", "second"]
    if kind == "threads":
        workers: list[Any] = [
            threading.Thread(target=add_and_append, args=(books, name))
            for name in names
        ]
    else:
        ready = SPAWN.Barrier(2)
        workers = [
            SPAWN.Process(target=add_and_append_in_a_process, args=(home, name, ready))
            for name in names
        ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
        assert not worker.is_alive()

    everything = sorted(
        f"{name} {number}" for name in names for number in range(WRITES)
    )
    prices = (home.path / "prices.journal").read_text()
    assert sorted(home.descriptions()) == everything
    assert sorted(re.findall(r"^; (\w+ \d)$", prices, re.MULTILINE)) == everything
    assert sorted(home.messages()[: 2 * WRITES]) == everything
    assert len(set(home.ids())) == 2 * WRITES
    assert home.is_clean()


def write_until_killed(home: Home, start: int, pipe: Connection) -> None:
    """Writes one number to every file, then the next number, and so on."""
    os.setsid()  # so the test can kill git and hledger along with it
    books = home.open()
    names = sorted(name for name in home.files() if name != "main.journal")
    pipe.send(("ready", 0))
    number = start
    while True:
        pipe.send(("started", number))
        with books.write(f"Write {number}") as draft:
            for name in names:
                text = draft.read(name)
                draft.put(name, re.sub(r"; write \d+", f"; write {number}", text))
        pipe.send(("finished", number))
        number += 1


def test_a_killed_write_is_all_or_nothing(home: Home, books: Books) -> None:
    for year in range(2000, 2020):
        text = tx(f"Yearly  ; id:in{year}", date=f"{year}-01-05")
        (home.path / "transactions" / f"{year}.journal").write_text(f"{text}\n")
    names = [name for name in home.files() if name != "main.journal"]
    for name in names:
        path = home.path / name
        path.write_text(f"; write 0\n{path.read_text()}")
    books.history()  # records that as a change made by hand
    initial = home.messages()

    def stamps() -> list[tuple[int, int]]:
        stats = [(home.path / name).stat() for name in names]
        return [(stat.st_mtime_ns, stat.st_ino) for stat in stats]

    chance = random.Random(7)
    deadline = time.monotonic() + 10
    done = rounds = interrupted = 0
    while rounds < 40 and (time.monotonic() < deadline or interrupted < 5):
        receiver, sender = SPAWN.Pipe(duplex=False)
        child = SPAWN.Process(target=write_until_killed, args=(home, done + 1, sender))
        child.start()
        sender.close()
        assert receiver.poll(30)
        assert receiver.recv() == ("ready", 0)

        # Half of the kills come at any moment. The other half come right after the first
        # file changes, because a write spends little time on replacing the files.
        if rounds % 2:
            time.sleep(chance.uniform(0, 0.4))
        else:
            before = stamps()
            limit = time.monotonic() + 30
            while stamps() == before:
                assert time.monotonic() < limit, "the child writes nothing"
            time.sleep(chance.choice([0, 0, chance.uniform(0, 0.01)]))
        assert child.is_alive()
        assert child.pid is not None
        os.killpg(child.pid, signal.SIGKILL)
        child.join()

        progress = {"started": done, "finished": done}
        with suppress(EOFError):
            while True:
                event, number = receiver.recv()
                progress[event] = number
        receiver.close()
        rounds += 1
        interrupted += progress["started"] > progress["finished"]

        home.open().history()
        found = {
            int(number)
            for content in home.files().values()
            for number in re.findall(rb"; write (\d+)", content)
        }
        assert len(found) == 1, f"half a write was left behind: {sorted(found)}"
        done = found.pop()
        assert progress["finished"] <= done <= progress["started"]
        writes = [f"Write {number}" for number in range(done, 0, -1)]
        assert home.messages() == writes + initial
        assert home.is_clean()

    home.check()
    assert interrupted >= 5, "too few kills landed inside a write"


NOT_ONE_TRANSACTION = [
    "",
    "; only a comment",
    f"{tx('One')}\n\n{tx('Two')}",
    "include EXTRA",
    "account Expenses:Rent",
    "P 2026-01-05 VTI 250 USD",
    "~ monthly\n    Expenses:Food  5 USD\n    Assets:Checking",
    f"{tx('One')}\n\ninclude EXTRA",
    f"account Expenses:Rent\n\n{tx('One')}",
    f"{tx('One')}\ncomment",
]


@pytest.mark.parametrize("how", ["add", "replace"])
def test_only_one_transaction_is_accepted(
    home: Home, books: Books, tmp_path: Path, how: str
) -> None:
    lunch = add(books, tx("Lunch"))
    extra = tmp_path / "extra.journal"
    extra.write_text("; nothing wrong with this file\n")
    before = home.state()

    accepted = []
    for text in NOT_ONE_TRANSACTION:
        text = text.replace("EXTRA", str(extra))
        with suppress(DomainValidationError), books.write("Bad") as draft:
            if how == "add":
                draft.add(text)
            else:
                draft.replace(lunch, text, expected=draft.entry(lunch).text)
            accepted.append(text)

    assert accepted == []
    assert home.state() == before


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_transaction_that_changed_since_is_not_overwritten(
    home: Home, books: Books, by_hand: bool
) -> None:
    lunch = add(books, tx("Lunch"))
    seen = books.entry(lunch)
    if by_hand:
        home.edit(seen.file, "Lunch", "Brunch")
        books.history()
    else:
        edit(books, lunch, "Lunch", "Brunch")
    before = home.state()

    with pytest.raises(ConflictError), books.write("Late") as draft:
        text = seen.text.replace("Lunch", "Dinner")
        draft.replace(lunch, text, expected=seen.text)
    with pytest.raises(ConflictError), books.write("Late") as draft:
        draft.delete(lunch, expected=seen.text)

    assert home.state() == before
    delete(books, lunch)
    assert home.descriptions() == []
    with pytest.raises(NotFoundError):
        books.entry(lunch)


ODD_TEXT = (
    "; Año 2026 — «notas»\n"
    "\n\n"
    "2026-01-05 * Café Zoë | lunch ☕  ; id:odd1, note: a\u2028b\n"
    "\tExpenses:Food\t\t5.00 USD   ; trip: Zürich\n"
    "    Assets:Checking   \n"
    "\n"
    "; about the next one\n"
    "2026-01-05 ! (12) Windows line ends  ; id:odd2\r\n"
    "  Expenses:Food                     1,000.00 USD\r\n"
    "  Assets:Checking\r\n"
    "\n\n\n"
    "comment\n"
    "2026-01-05 not a transaction\n"
    "end comment\n"
    "2026-01-05 Form\x0cfeed   ; id:odd3\n"
    "    ;   indented   comment\n"
    "    Assets:Checking     -5.00 USD\n"
    "    Expenses:Food"  # the file doesn't end in a line break
)


@pytest.mark.parametrize("target", ["odd1", "odd2", "odd3"])
def test_unedited_text_stays_the_same(home: Home, books: Books, target: str) -> None:
    file = books.entry(add(books, tx("Lunch"))).file
    (home.path / file).write_bytes(ODD_TEXT.encode())
    books.history()
    before = home.files()
    assert before[file] == ODD_TEXT.encode()

    entry = books.entry(target)
    text = entry.text.encode()
    assert (entry.id, entry.file) == (target, file)
    assert before[file].count(text) == 1
    above, below = before[file].split(text)
    assert entry.line == above.count(b"\n") + 1
    assert text.startswith(b"2026-01-05 ") and b"Assets:Checking" in text

    edited = "2026-01-05 Edited  ; id:%s\n    Expenses:Food  7 USD\n    Assets:Checking"
    with books.write("Edit") as draft:
        draft.replace(target, edited % target, expected=entry.text)
    after = home.files()
    assert after[file].startswith(above)
    assert after[file].rstrip(b"\n").endswith(below.rstrip(b"\n"))
    assert b"Edited" in after[file][len(above) :]
    assert {**after, file: b""} == {**before, file: b""}

    delete(books, target)
    after = home.files()
    assert after[file].startswith(above.rstrip(b"\r\n"))
    assert after[file].rstrip(b"\n").endswith(below.strip(b"\r\n"))
    assert b"Edited" not in after[file]
    home.check()


def test_adding_leaves_all_other_text_the_same(home: Home, books: Books) -> None:
    file = books.entry(add(books, tx("Lunch"))).file
    (home.path / file).write_bytes(ODD_TEXT.encode())

    add(books, tx("Dinner"))

    remaining = iter((home.path / file).read_bytes().split(b"\n"))
    assert all(line in remaining for line in ODD_TEXT.encode().split(b"\n"))
    assert len(home.ids()) == 4


def test_only_files_of_the_books_can_be_put(home: Home, books: Books) -> None:
    before = home.state()
    git_config = (home.path / ".git" / "config").read_bytes()

    for file in (
        "notes.txt",
        "../outside.journal",
        "transactions/../../outside.journal",
        str(home.path.parent / "outside.journal"),
        ".git/config",
    ):
        with pytest.raises(DomainError), books.write("Elsewhere") as draft:
            draft.put(file, "; hello\n")

    assert home.state() == before
    assert (home.path / ".git" / "config").read_bytes() == git_config
    assert not (home.path / "notes.txt").exists()
    assert not (home.path.parent / "outside.journal").exists()


# Ids

SHOPPING = [
    "2026-01-05 Nothing{}",
    "2026-01-05 Note  ; just a note{}",
    "2026-01-05 Open tag  ; reminder: call the bank{}",
    "2026-01-05 Two tags  ; a: 1, b: two words{}",
    "2026-01-05 Ends in id  ; paid: yes{}",
    "2026-01-05 Inside a tag  ; ref: order id:5{}",
    "2026-01-05 Below\n    ; reminder: call the bank{}",
    "2026-01-05 In the description id:card{}",
    "2026-01-05 On a posting{}  ; id:bank-reference",
]


def tags(transaction: dict[str, Any]) -> tuple[str, list[Any], list[Any]]:
    """What hledger reads in the comments, apart from the transaction's id."""
    return (
        transaction["tdescription"],
        [tag for tag in transaction["ttags"] if tag[0] != "id"],
        [posting["ptags"] for posting in transaction["tpostings"]],
    )


@pytest.mark.parametrize("by_hand", [False, True])
def test_ids_are_given_without_changing_other_tags(
    home: Home, books: Books, by_hand: bool
) -> None:
    texts = [
        header.format("\n    Expenses:Food  5 USD\n    Assets:Checking")
        for header in SHOPPING
    ]
    file = books.entry(add(books, tx("Lunch"))).file
    (home.path / file).write_text("\n\n".join(texts) + "\n")
    intended = [tags(t) for t in home.transactions()]
    assert len(intended) == len(texts)

    if by_hand:
        books.history()
    else:
        (home.path / file).write_text("")
        with books.write("Add") as draft:
            given = [draft.add(text) for text in texts]
        assert home.ids() == given

    assert [tags(t) for t in home.transactions()] == intended
    assert len(home.ids()) == len(set(home.ids())) == len(texts)
    for entry_id, (description, _, _) in zip(home.ids(), intended, strict=True):
        assert description in books.entry(entry_id).text


def test_an_id_stays_when_its_transaction_is_edited(home: Home, books: Books) -> None:
    lunch = add(books, tx("Lunch"))
    add(books, tx("Dinner"))
    ids = home.ids()

    with books.write("Edit") as draft:
        draft.replace(lunch, tx("Brunch"), expected=draft.entry(lunch).text)
    assert home.ids() == ids
    assert "Brunch" in books.entry(lunch).text

    before = home.state()
    other = tx("Brunch  ; id:another")
    with pytest.raises(DomainValidationError), books.write("Edit") as draft:
        draft.replace(lunch, other, expected=draft.entry(lunch).text)
    assert home.state() == before

    with books.write("Another year") as draft:
        moved = tx("Brunch", date="2025-01-05")
        draft.replace(lunch, moved, expected=draft.entry(lunch).text)
    assert sorted(home.ids()) == sorted(ids)
    assert "2025-01-05 Brunch" in books.entry(lunch).text


def test_a_copy_gets_its_own_id(home: Home, books: Books) -> None:
    lunch = add(books, tx("Lunch  ; note: with Ann"))
    entry = books.entry(lunch)
    copy = entry.text.replace("Lunch", "Copy")
    home.append(entry.file, f"\n{copy}\n")

    books.history()

    original, copied = home.transactions()
    assert ["id", lunch] in original["ttags"]
    assert books.entry(lunch).text == entry.text
    assert original["tdescription"] == "Lunch"
    assert len(set(home.ids())) == 2
    assert copied["tdescription"] == "Copy"
    assert tags(copied)[1:] == tags(original)[1:]

    # Copying through the engine may be refused, but can't make an id appear twice.
    with suppress(DomainError):
        add(books, entry.text)
    assert len(set(home.ids())) == len(home.ids())


# Changes made by hand


@pytest.mark.parametrize("staged", [False, True])
def test_a_change_by_hand_is_recorded_on_its_own(
    home: Home, books: Books, staged: bool
) -> None:
    file = books.entry(add(books, tx("Lunch"))).file
    earlier = [change.id for change in books.history()]
    home.edit(file, "Lunch", "Brunch")
    if staged:
        home.git("add", "--all")

    with books.write("Add dinner") as draft:
        draft.add(tx("Dinner"))

    app, by_hand, *rest = books.history()
    assert [change.id for change in rest] == earlier
    assert app.message == "Add dinner"
    assert "Dinner" in changed_lines(app.diff)
    assert "runch" not in changed_lines(app.diff)
    assert "Brunch" in changed_lines(by_hand.diff)
    assert "Dinner" not in changed_lines(by_hand.diff)
    assert home.is_clean()


def test_transactions_added_by_hand_are_recorded_with_ids(
    home: Home, books: Books
) -> None:
    file = books.entry(add(books, tx("Lunch"))).file
    earlier = {change.id for change in books.history()}
    home.append(file, f"\n{tx('Snack')}\n")
    (home.path / "transactions" / "2019.journal").write_text(
        tx("Older", date="2019-01-05") + "\n"
    )

    new = [change for change in books.history() if change.id not in earlier]

    recorded = "\n".join(changed_lines(change.diff) for change in new)
    assert "Snack" in recorded and "Older" in recorded
    assert home.descriptions() == ["Older", "Lunch", "Snack"]
    assert len(set(home.ids())) == 3
    assert home.is_clean()


@pytest.mark.parametrize("readable", [True, False])
def test_a_broken_change_by_hand_blocks_writes_and_is_left_alone(
    home: Home, books: Books, readable: bool
) -> None:
    file = books.entry(add(books, tx("Lunch"))).file
    change = books.history()[0].id
    if readable:  # only the check for unknown accounts refuses it
        broken = tx("Broken").replace("Expenses:Food", "Expenses:Fod")
    else:
        broken = tx("Broken").replace("Assets:Checking", "Assets:Checking  1 USD")
    home.append(file, f"\n{broken}\n")
    before = home.state()

    for opened in (books, home.open()):
        if readable:
            assert [t["tdescription"] for t in opened.report("print")] == [
                "Lunch",
                "Broken",
            ]
        else:
            with pytest.raises(DomainValidationError) as failed:
                opened.report("print")
            line = (home.path / file).read_text().split("Broken")[0].count("\n") + 1
            assert f"{Path(file).name}:{line}" in str(failed.value)
            assert str(home.path) not in str(failed.value)
        with pytest.raises(DomainValidationError) as refused:
            add(opened, tx("Dinner"))
        assert Path(file).name in str(refused.value)
        assert str(home.path) not in str(refused.value)
        with pytest.raises(DomainValidationError):
            opened.undo(change)
        assert home.state() == before

    home.edit(file, broken, tx("Fixed"))
    add(books, tx("Dinner"))
    assert home.descriptions() == ["Lunch", "Fixed", "Dinner"]
    assert len(set(home.ids())) == 3


def test_changes_committed_by_hand_are_part_of_the_history(
    home: Home, books: Books
) -> None:
    file = books.entry(add(books, tx("Lunch"))).file
    earlier = [change.id for change in books.history()]
    home.edit(file, "Lunch", "Brunch")
    home.git("commit", "--quiet", "--all", "--message", "My own fix")
    add(books, tx("Dinner"))

    app, by_hand, *rest = books.history()
    assert "Dinner" in changed_lines(app.diff)
    assert by_hand.message == "My own fix"
    assert "Brunch" in changed_lines(by_hand.diff)
    assert [change.id for change in rest] == earlier

    home.append(file, f"\n{tx('Snack')}\n")
    home.git("commit", "--quiet", "--all", "--message", "Without an id")
    add(books, tx("Supper"))
    assert home.descriptions() == ["Brunch", "Dinner", "Snack", "Supper"]
    assert len(set(home.ids())) == 4
    assert home.is_clean()


# The repository


def tree(folder: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("own", ["whole", "missing", "half made"])
def test_a_repository_around_the_books_is_never_touched(
    tmp_path: Path, hledger: str, own: str
) -> None:
    outer = tmp_path / "outer"
    outer.mkdir()
    (outer / "notes.txt").write_text("someone's notes\n")
    around = Home(outer, hledger)
    around.git("init", "--quiet")
    around.git("add", "notes.txt")
    around.git("commit", "--quiet", "--message", "Notes")
    before = tree(outer / ".git")

    home = Home(outer / "books", hledger)
    books = set_up(home)
    lunch = add(books, tx("Lunch"))
    if own == "missing":
        shutil.rmtree(home.path / ".git")
    elif own == "half made":
        (home.path / ".git" / "HEAD").unlink()

    # What happens to a half made one is open, as long as it isn't mistaken for the outer one.
    allowed = [DomainError] if own == "half made" else []
    with suppress(*allowed):
        books = home.open()
        home.edit(books.entry(lunch).file, "Lunch", "Brunch")
        add(books, tx("Dinner"))
        books.undo(books.history()[0].id)

    assert tree(outer / ".git") == before
    assert (outer / "notes.txt").read_text() == "someone's notes\n"
    if own != "half made":
        assert home.descriptions() == ["Brunch"]
        assert home.git("rev-parse", "--show-toplevel").strip() == str(
            home.path.resolve()
        )
        assert home.is_clean()


def test_books_without_a_repository_are_tracked_as_found(home: Home) -> None:
    found = {
        "main.journal": "; my own books\ninclude accounts.journal\n"
        "include prices.journal\ninclude budget.journal\ninclude transactions/*.journal\n",
        "accounts.journal": "account Assets:Checking  ; my bank\naccount Expenses:Food\n\n"
        "commodity 1.000,00 USD\n",
        "prices.journal": "; none yet\n",
        "budget.journal": "~ monthly  my plan\n    Expenses:Food  9 USD\n    Assets:Checking\n",
        "transactions/2026.journal": tx("Lunch  ; id:mine") + "\n",
    }
    for name, text in found.items():
        path = home.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    books = home.open()
    assert books.history()

    def committed() -> dict[str, str]:
        return {name: home.git("show", f"HEAD:{name}") for name in found}

    assert home.files() == {name: text.encode() for name, text in found.items()}
    assert committed() == found
    assert "Lunch" in books.entry("mine").text

    add(books, tx("Dinner"))
    assert home.descriptions() == ["Lunch", "Dinner"]
    books.undo(books.history()[0].id)
    assert committed() == found


# History and undo


def test_history_is_newest_first_and_paged(books: Books) -> None:
    start = datetime.now(UTC)
    existing = books.history()
    messages = [
        "#1 Café — “rent”",
        "-m",
        "Third",
        "Fourth",
        "Fifth",
    ]
    for number, message in enumerate(messages):
        with books.write("Not the final message") as draft:
            draft.add(tx(f"Number {number}"))
            draft.message = message

    history = books.history()
    assert [change.message for change in history[:5]] == messages[::-1]
    assert history[5:] == existing
    assert len({change.id for change in history}) == len(history)
    for number, change in enumerate(reversed(history[:5])):
        assert f"Number {number}" in changed_lines(change.diff)
        assert "@@" in change.diff
        assert change.at.utcoffset() is not None
        assert abs(change.at - start) < timedelta(minutes=2)
    times = [change.at for change in history]
    assert times == sorted(times, reverse=True)

    paged = books.history(limit=2)
    assert len(paged) == 2
    while page := books.history(limit=2, before=paged[-1].id):
        assert len(page) <= 2
        paged += page
    assert paged == history


@pytest.fixture(scope="session")
def seeded_template(
    tmp_path_factory: pytest.TempPathFactory, template: Path, hledger: str
) -> Path:
    home = Home(tmp_path_factory.mktemp("seeded") / "books", hledger)
    shutil.copytree(template, home.path)
    with home.open().write("Seed") as draft:
        for name in "ABC":
            draft.add(tx(name))
        draft.put(
            "prices.journal",
            "P 2026-01-01 VTI 101 USD\nP 2026-01-02 VTI 102 USD\nP 2026-01-03 VTI 103 USD\n",
        )
        draft.put(
            "budget.journal",
            "~ monthly  food\n    Expenses:Food  201 USD\n    Assets:Checking\n\n"
            "~ yearly  gifts\n    Expenses:Food  202 USD\n    Assets:Checking\n",
        )
    return home.path


@pytest.fixture()
def seeded(home: Home, seeded_template: Path) -> Books:
    """Transactions A, B and C on the same day, three prices, and two budget entries."""
    shutil.copytree(seeded_template, home.path)
    return home.open()


def id_of(home: Home, description: str) -> str:
    [entry_id] = [found for found, name in home.entries() if name == description]
    return entry_id


Step = Callable[[Home, Books], object]


def adds(name: str) -> Step:
    return lambda home, books: add(books, tx(name))


def edits(name: str, new: str) -> Step:
    return lambda home, books: edit(
        books, id_of(home, name), f"-05 {name}", f"-05 {new}"
    )


def edits_amount(name: str) -> Step:
    return lambda home, books: edit(books, id_of(home, name), "5.00 USD", "6.00 USD")


def deletes(name: str) -> Step:
    return lambda home, books: delete(books, id_of(home, name))


def puts(file: str, old: str, new: str) -> Step:
    return lambda home, books: edit_file(books, file, old, new)


def declares(account: str) -> Step:
    def step(home: Home, books: Books) -> None:
        with books.write(f"Declare {account}") as draft:
            draft.declare_account(account)

    return step


def edits_by_hand(name: str, new: str) -> Step:
    def step(home: Home, books: Books) -> None:
        file = books.entry(id_of(home, name)).file
        home.edit(file, f"2026-01-05 {name}", f"2026-01-05 {new}")

    return step


def changes_several(home: Home, books: Books) -> None:
    b = books.entry(id_of(home, "B"))
    c = books.entry(id_of(home, "C"))
    with books.write("Several") as draft:
        draft.add(tx("D"))
        draft.replace(b.id, b.text.replace("-05 B", "-05 B2"), expected=b.text)
        draft.delete(c.id, expected=c.text)
        draft.declare_account("Expenses:Rent")
        draft.put("prices.journal", draft.read("prices.journal").replace("102", "112"))


@pytest.mark.parametrize(
    "step",
    [
        adds("D"),
        deletes("B"),
        edits_by_hand("B", "B2"),
        puts("budget.journal", "201", "211"),
        changes_several,
    ],
    ids=["added", "deleted", "edited by hand", "budget", "several"],
)
def test_undo_and_undoing_that(home: Home, seeded: Books, step: Step) -> None:
    before = home.files()
    step(home, seeded)
    change = seeded.history()[0]
    after = home.files()
    assert after != before

    undone = seeded.undo(change.id)
    assert home.files() == before
    assert seeded.history()[:2] == [undone, change]

    redone = seeded.undo(undone.id)
    assert home.files() == after
    assert seeded.history()[:3] == [redone, undone, change]
    assert home.is_clean()


@pytest.mark.parametrize(
    ("step", "later", "expected"),
    [
        (adds("D"), [adds("E")], "A B C E"),
        (edits("B", "B2"), [edits("A", "A2"), edits("C", "C2")], "A2 B C2"),
        (deletes("B"), [edits("A", "A2"), edits("C", "C2")], "A2 B C2"),
        (deletes("B"), [deletes("A"), deletes("C")], "B"),
        (deletes("C"), [adds("D")], "A B C D"),
        (changes_several, [edits("A", "A2"), adds("E")], "A2 B C E"),
    ],
    ids=[
        "added",
        "edited",
        "deleted",
        "deleted, then its neighbors",
        "last one deleted",
        "several",
    ],
)
def test_undo_leaves_later_transactions_next_to_it_alone(
    home: Home, seeded: Books, step: Step, later: list[Step], expected: str
) -> None:
    originals = {seeded.entry(entry_id).text for entry_id in home.ids()}
    step(home, seeded)
    change = seeded.history()[0]
    for other in later:
        other(home, seeded)
    current = {seeded.entry(entry_id).text for entry_id in home.ids()}

    seeded.undo(change.id)

    names = expected.split()
    assert sorted(home.descriptions()) == names
    if "E" not in names and "D" not in names:
        assert home.descriptions() == names
    assert {seeded.entry(entry_id).text for entry_id in home.ids()} <= (
        originals | current
    )
    assert home.is_clean()
    home.check()


def test_undo_leaves_later_entries_next_to_it_alone_in_other_files(
    home: Home, seeded: Books
) -> None:
    before = home.files()
    price, next_price = "P 2026-01-04 VTI 104 USD\n", "P 2026-01-05 VTI 105 USD\n"
    steps = [
        puts("prices.journal", "103 USD\n", f"103 USD\n{price}"),
        puts("budget.journal", "201", "211"),
        declares("Expenses:Rent"),
    ]
    later = [
        puts("prices.journal", price, price + next_price),
        puts("budget.journal", "202", "212"),
        declares("Expenses:Travel"),
    ]
    for step in steps:
        step(home, seeded)
    changes = seeded.history(limit=3)
    for step in later:
        step(home, seeded)

    for change in changes:
        seeded.undo(change.id)

    after = home.files()
    assert after["prices.journal"] == before["prices.journal"] + next_price.encode()
    assert after["budget.journal"] == before["budget.journal"].replace(b"202", b"212")
    accounts = home.hledger("accounts", "--declared").splitlines()
    assert "Expenses:Travel" in accounts and "Expenses:Rent" not in accounts
    travel = [
        line for line in after["accounts.journal"].split(b"\n") if b"Travel" in line
    ]
    assert len(travel) == 1
    home.check()


@pytest.mark.parametrize(
    ("step", "later"),
    [
        (adds("D"), edits("D", "D2")),
        (edits("B", "B2"), edits_amount("B2")),
        (edits("B", "B2"), deletes("B2")),
        (edits("B", "B2"), edits_by_hand("B2", "B3")),
        (changes_several, puts("prices.journal", "112", "122")),
        (
            edits("B", "B2"),
            lambda home, books: books.undo(books.history()[0].id),
        ),
    ],
    ids=[
        "added, then edited",
        "edited on another line",
        "edited, then deleted",
        "edited, then edited by hand",
        "price of several",
        "undone already",
    ],
)
def test_undo_is_refused_after_a_later_change_to_the_same_entry(
    home: Home, seeded: Books, step: Step, later: Step
) -> None:
    step(home, seeded)
    change = seeded.history()[0]
    later(home, seeded)
    seeded.history()  # records the later change if it was made by hand
    before = home.state()

    with pytest.raises(ConflictError):
        seeded.undo(change.id)

    assert home.state() == before


def test_undo_that_would_break_the_books_is_refused(home: Home, seeded: Books) -> None:
    declares("Expenses:Rent")(home, seeded)
    change = seeded.history()[0]
    add(seeded, tx("Rent").replace("Expenses:Food", "Expenses:Rent"))
    before = home.state()

    with pytest.raises((ConflictError, DomainValidationError)):
        seeded.undo(change.id)
    with pytest.raises(NotFoundError):
        seeded.undo("0" * 40)

    assert home.state() == before


# Names


def test_valid_names(home: Home) -> None:
    accounts = [
        "Assets:Checking",
        "Liabilities:Crédit Agricole",
        "Income:Job:Bonus 2026",
        "Expenses:Food & Drink",
        "Equity:Opening Balances",
    ]
    symbols = [
        "USD",
        "€",
        "R$",
        "VTI 2050",
        "BRK.B",
        "S&P 500",
        "BTC-USD",
        "1INCH",
        "a@b",
    ]
    books = home.create()
    for _ in range(2):  # the second time does nothing
        with books.write("Declare") as draft:
            for account in accounts:
                draft.declare_account(account)
            for symbol in symbols:
                draft.declare_asset(symbol)
    assert home.messages().count("Declare") == 1
    assert sorted(home.hledger("accounts", "--declared").splitlines()) == sorted(
        accounts
    )
    assert sorted(home.hledger("commodities", "--declared").splitlines()) == sorted(
        symbols
    )

    uses = [(account, "USD") for account in accounts]
    uses += [(accounts[0], symbol) for symbol in symbols]
    (home.path / "transactions" / "2026.journal").write_text(
        "\n".join(
            f"2026-01-05 x\n    {account}  5 {asset_name(symbol)}\n    {account}\n"
            for account, symbol in uses
        )
    )
    home.check()
    used = [
        (posting["paccount"], posting["pamount"][0]["acommodity"])
        for transaction in home.transactions()
        for posting in transaction["tpostings"][:1]
    ]
    assert used == uses


def test_asset_names_are_quoted_only_when_needed() -> None:
    assert asset_name("VTI") == "VTI"
    assert asset_name("VTI 2050") == '"VTI 2050"'


@pytest.mark.parametrize(
    ("declare", "names"),
    [
        (
            "declare_account",
            [
                "",
                "Assets",
                "Checking",
                "Savings:Checking",
                "Assets:",
                "Assets::Checking",
                "Assets:Checking\naccount Assets:Other",
                "Assets:Checking ; note",
                "Assets:Checking;note",
                "Assets:My  bank",
            ],
        ),
        (
            "declare_asset",
            ["", 'V"TI', "VTI\ncommodity X", "VTI;note", "VTI  2050"],
        ),
    ],
    ids=["account", "asset"],
)
def test_names_that_would_break_the_file_are_refused(
    home: Home,
    books: Books,
    declare: str,
    names: list[str],
) -> None:
    before = home.state()
    accepted = []
    for name in names:
        with suppress(DomainValidationError), books.write("Declare") as draft:
            getattr(draft, declare)(name)
            accepted.append(name)
    assert accepted == []
    assert home.state() == before


# The programs


@pytest.fixture()
def fake_version(tmp_path: Path) -> Iterator[Callable[[str], str]]:
    def make(version: str) -> str:
        program = tmp_path / "other-hledger"
        program.write_text(f"#!/bin/sh\necho 'hledger {version}, some-machine'\n")
        program.chmod(0o755)
        return str(program)

    yield make


@pytest.mark.parametrize("version", [None, "1.52", "3.0"])
def test_a_missing_or_other_hledger_is_reported(
    home: Home,
    books: Books,
    tmp_path: Path,
    fake_version: Callable[[str], str],
    version: str | None,
) -> None:
    program = fake_version(version) if version else str(tmp_path / "no-hledger")
    before = home.state()
    with pytest.raises(ServiceUnavailableError):
        Books.open(home.path, hledger=program).report("print")
    with pytest.raises(ServiceUnavailableError):
        add(Books.open(home.path, hledger=program), tx("Lunch"))
    assert home.state() == before


def test_a_missing_git_is_reported(
    home: Home, books: Books, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = home.state()
    with monkeypatch.context() as without_git:
        without_git.setenv("PATH", str(tmp_path / "nothing"))
        with pytest.raises(ServiceUnavailableError):
            add(home.open(), tx("Lunch"))
    assert home.state() == before


def test_the_program_is_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HLEDGER_BIN", raising=False)
    assert Settings().hledger_bin == "hledger"
    monkeypatch.setenv("HLEDGER_BIN", "/opt/hledger")
    assert Settings().hledger_bin == "/opt/hledger"
