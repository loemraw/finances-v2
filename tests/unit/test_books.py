"""The books engine, with the real hledger and real git on folders in tmp_path.

Results are checked by running hledger and git on the folder, so a mistake in how the
engine reads its own books can't hide a mistake in how it writes them.
"""

from __future__ import annotations

import itertools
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
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import pytest
from app.books import Books, MonthlyRule, asset_name, quantity, query_terms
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

    def committed(self) -> dict[str, bytes]:
        """The files as the latest commit has them."""
        return {
            name: self.git("show", f"HEAD:{name}").encode() for name in self.files()
        }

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
        draft.delete(entry_id, expected=draft.entry(entry_id).text)


def changed_lines(diff: str) -> str:
    """The added and removed lines of a diff, without the context around them."""
    return "\n".join(
        line
        for line in diff.splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )


def names_a_folder(message: str) -> bool:
    """Whether it has an absolute path, of the books or of a temporary copy."""
    return re.search(r"(?<![\w.])/\w", message) is not None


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
def made(tmp_path_factory: pytest.TempPathFactory, hledger: str) -> dict[str, Path]:
    """Books to copy, because making them for every test takes most of the time."""
    folder = tmp_path_factory.mktemp("made")
    plain = Home(folder / "plain", hledger)
    set_up(plain)

    lunch = Home(folder / "lunch", hledger)
    shutil.copytree(plain.path, lunch.path)
    add(lunch.open(), tx("Lunch  ; id:lunch"))

    several = Home(folder / "several", hledger)
    shutil.copytree(plain.path, several.path)
    with several.open().write("Seed") as draft:
        for name in "ABC":
            draft.add(tx(f"{name}  ; id:{name}"))
        draft.put(
            "prices.journal",
            "P 2026-01-01 VTI 101 USD\nP 2026-01-02 VTI 102 USD\nP 2026-01-03 VTI 103 USD\n",
        )
        draft.put(
            "budget.journal",
            "~ monthly  food\n    Expenses:Food  201 USD\n    Assets:Checking\n\n"
            "~ yearly  gifts\n    Expenses:Food  202 USD\n    Assets:Checking\n",
        )
    return {"plain": plain.path, "lunch": lunch.path, "several": several.path}


@pytest.fixture()
def books(home: Home, made: dict[str, Path]) -> Books:
    """A few accounts and assets, and no transactions."""
    shutil.copytree(made["plain"], home.path)
    return home.open()


@pytest.fixture()
def lunch_books(home: Home, made: dict[str, Path]) -> Books:
    """One transaction, Lunch, with the id "lunch"."""
    shutil.copytree(made["lunch"], home.path)
    return home.open()


@pytest.fixture()
def abc_books(home: Home, made: dict[str, Path]) -> Books:
    """Transactions A, B and C on one day, with those ids, three prices and two budgets."""
    shutil.copytree(made["several"], home.path)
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


def test_only_the_owner_can_read_the_books(home: Home, hledger: str) -> None:
    previous = os.umask(0o022)
    try:
        fresh = Home(home.path.with_name("fresh"), hledger)
        fresh.create()
        home.path.mkdir(mode=0o755)  # empty, so the books can go here
        with set_up(home).write("Add") as draft:
            draft.add(tx("Lunch"))
            draft.add(tx("Older", date="2019-01-05"))
    finally:
        os.umask(previous)

    for made in (fresh, home):
        assert made.path.stat().st_mode & 0o777 == 0o700
        modes = {n: (made.path / n).stat().st_mode & 0o777 for n in made.files()}
        assert modes == dict.fromkeys(modes, 0o600)


# Reading


def test_report_numbers_are_exact(books: Books) -> None:
    numbers = ["0.00000001", "1234567890.12", "12345678901234567.89", "-0.1"]
    with books.write("Add") as draft:
        for number in numbers:
            draft.add(tx(f"Buy {number}", f"{number} BTC"))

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


def test_reports_follow_changes_made_by_hand(home: Home, lunch_books: Books) -> None:
    file = lunch_books.entry("lunch").file

    def spent() -> list[Decimal]:
        found = lunch_books.report("print", "acct:Food")
        return [quantity(t["tpostings"][0]["pamount"][0]) for t in found]

    assert spent() == [Decimal(5)]
    for old, new in [(5, 6), (6, 7), (7, 4)]:  # always the same file size
        home.edit(file, f"{old}.00 USD", f"{new}.00 USD")
        assert spent() == [Decimal(new)]

    (home.path / "transactions" / "2019.journal").write_text(
        tx("Older", "9.00 USD", date="2019-01-05") + "\n"
    )
    assert spent() == [Decimal(9), Decimal(4)]


def test_the_books_as_they_were_need_no_lock_and_leave_nothing(
    home: Home, lunch_books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    noon = datetime(2026, 1, 5, 12, tzinfo=UTC)
    monkeypatch.setenv("GIT_COMMITTER_DATE", noon.isoformat())
    home.git("commit", "--amend", "--no-edit")
    lunch = home.ids()
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    add(lunch_books, tx("Dinner"))

    with lunch_books.before(noon + timedelta(seconds=1)) as past:
        assert past is not None
        add(lunch_books, tx("Breakfast"))
        assert list(past.texts()) == lunch
        [found] = past.outputs(["print"])
        assert "Lunch" in found and "Dinner" not in found and "Breakfast" not in found
    assert [path.name for path in (home.path / ".git" / "books").glob("past-*")] == []

    for moment in (noon - timedelta(days=1), datetime.now(UTC) + timedelta(days=1)):
        with lunch_books.before(moment) as past:
            assert past is None


def test_search_text_becomes_query_terms(books: Books) -> None:
    mcdonalds = "McDonald's"
    with books.write("Add") as draft:
        draft.declare_account(f"Expenses:{mcdonalds}")
        for description in ("Whole Foods", "Foods, whole", "Bakery"):
            draft.add(tx(description))
        draft.add(tx("O'Brien").replace("Expenses:Food", f"Expenses:{mcdonalds}"))
    expected = {
        "desc:bakery": ["Bakery"],
        'desc:"whole foods"': ["Whole Foods"],
        "desc:'whole foods'": ["Whole Foods"],
        '"desc:whole foods"': ["Whole Foods"],
        "  desc:whole   acct:checking ": ["Whole Foods", "Foods, whole"],
        "not:desc:whole": ["Bakery", "O'Brien"],
        "not:desc:'whole foods'": ["Foods, whole", "Bakery", "O'Brien"],
        "McDonald's": ["O'Brien"],
        "desc:o'brien": ["O'Brien"],
        "desc:o'brien desc:'whole foods'": ["Whole Foods", "O'Brien"],
        "": ["Whole Foods", "Foods, whole", "Bakery", "O'Brien"],
    }

    found = {
        search: [t["tdescription"] for t in books.report("print", *query_terms(search))]
        for search in expected
    }

    assert found == expected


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
        "desc:'whole foods",
        "bakery 'whole",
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
def test_a_refused_write_changes_nothing(
    home: Home, lunch_books: Books, bad: str
) -> None:
    before = home.state()

    with (
        pytest.raises(DomainValidationError) as refused,
        lunch_books.write("Bad") as draft,
    ):
        draft.declare_account("Expenses:Rent")
        draft.put("prices.journal", "P 2026-01-05 VTI 250 USD\n")
        draft.add(bad)

    assert home.state() == before
    assert str(refused.value)
    assert not names_a_folder(str(refused.value))


def test_an_exception_inside_a_write_discards_it(
    home: Home, lunch_books: Books
) -> None:
    before = home.state()

    with pytest.raises(RuntimeError), lunch_books.write("Give up") as draft:
        draft.declare_account("Expenses:Rent")
        draft.put("prices.journal", "P 2026-01-05 VTI 250 USD\n")
        dinner = draft.add(tx("Dinner"))
        draft.delete("lunch", expected=draft.entry("lunch").text)
        # The draft shows what it has done so far, which rules out an empty one passing.
        assert "Dinner" in draft.entry(dinner).text
        assert [t["tdescription"] for t in draft.report("print")] == ["Dinner"]
        assert "Expenses:Rent" in draft.lines("accounts", "--declared")
        assert draft.read("prices.journal") == "P 2026-01-05 VTI 250 USD\n"
        raise RuntimeError

    assert home.state() == before
    add(lunch_books, tx("Dinner"))
    assert home.descriptions() == ["Lunch", "Dinner"]


def test_a_write_without_changes_adds_no_entry(home: Home, lunch_books: Books) -> None:
    before = home.state()

    with lunch_books.write("Nothing"):
        pass
    with lunch_books.write("The same again") as draft:
        text = draft.entry("lunch").text
        draft.replace("lunch", text, expected=text)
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


@dataclass(frozen=True)
class Child:
    """A process that starts working when told to, and can be killed at any moment."""

    process: Any
    pipe: Connection

    @classmethod
    def prepare(cls, work: Callable[..., None], home: Home) -> Child:
        pipe, its_end = SPAWN.Pipe()
        process = SPAWN.Process(
            target=run_child, args=(work, home, its_end), daemon=True
        )
        process.start()
        its_end.close()
        return cls(process, pipe)

    def start(self, value: int = 0) -> None:
        assert self.pipe.poll(60)
        assert self.pipe.recv() == "up"
        self.pipe.send(value)

    def kill(self) -> list[Any]:
        """Kills it along with its git and hledger, and returns what it had reported."""
        assert self.process.is_alive()
        os.killpg(self.process.pid, signal.SIGKILL)
        self.process.join()
        with suppress(ProcessLookupError, PermissionError):  # when none are left
            while True:  # a program it was just starting can miss the first signal
                os.killpg(self.process.pid, signal.SIGKILL)
                time.sleep(0.001)
        reports = []
        with suppress(EOFError, ConnectionResetError):
            while True:
                reports.append(self.pipe.recv())
        self.pipe.close()
        return reports

    def start_and_kill(
        self,
        folder: Path,
        moment: float | tuple[str, ...],
        value: int = 0,
        *,
        at_once: bool = False,
    ) -> list[Any]:
        """Kills it after a delay, or right after the first change to files like these.

        A write spends little time on replacing the files, so few of the kills after a
        random delay land there.
        """

        def stamps() -> dict[Path, tuple[int, int]]:
            found = {}
            for pattern in moment if isinstance(moment, tuple) else ():
                for path in folder.glob(pattern):
                    with suppress(FileNotFoundError):
                        stat = path.stat()
                        found[path] = (stat.st_mtime_ns, stat.st_ino)
            return found

        before = stamps()
        self.start(value)
        if isinstance(moment, tuple):
            limit = time.monotonic() + 30
            while stamps() == before:
                assert time.monotonic() < limit, "it changes no file"
            moment = 0 if at_once else random.choice([0, 0, random.uniform(0, 0.01)])
        time.sleep(moment)
        return self.kill()


JOURNALS = ("*.journal", "transactions/*.journal")


def run_child(work: Callable[..., None], home: Home, pipe: Connection) -> None:
    os.setsid()  # its own group, so that git and hledger can be killed with it
    pipe.send("up")
    work(home, pipe, pipe.recv())
    pipe.recv()  # waits to be killed


def write_all_files(home: Home, pipe: Connection, number: int) -> None:
    """Writes the number to every file, then the next number, and so on."""
    books = home.open()
    names = sorted(name for name in home.files() if name != "main.journal")
    while True:
        pipe.send(("started", number))
        with books.write(f"Write {number}") as draft:
            for name in names:
                text = draft.read(name)
                draft.put(name, re.sub(r"write \d+", f"write {number}", text))
        pipe.send(("finished", number))
        number += 1


@pytest.fixture()
def many_files(home: Home, books: Books) -> Books:
    """Books for `write_all_files`: a transaction in each of many years, all "write 0"."""
    for year in range(1980, 2020):
        text = tx(f"write 0  ; id:in{year}", date=f"{year}-01-05")
        (home.path / "transactions" / f"{year}.journal").write_text(f"{text}\n")
    for name in home.files():
        if name != "main.journal":
            home.append(name, "\n; write 0\n")
    books.history()  # records that as a change made by hand
    return books


def numbers_written(home: Home) -> dict[str, set[int]]:
    return {
        name: {int(number) for number in re.findall(rb"write (\d+)", content)}
        for name, content in home.files().items()
        if name != "main.journal"
    }


def test_a_killed_write_is_all_or_nothing(home: Home, many_files: Books) -> None:
    initial = home.messages()
    children = [Child.prepare(write_all_files, home) for _ in range(14)]
    done = interrupted = 0
    for number, child in enumerate(children):
        moment = random.uniform(0.1, 0.6) if number % 2 else JOURNALS
        reports = child.start_and_kill(home.path, moment, value=done + 1)
        progress = {"started": done, "finished": done, **dict(reports)}
        interrupted += progress["started"] > progress["finished"]

        home.open().history()
        found = set().union(*numbers_written(home).values())
        assert len(found) == 1, f"half a write was left behind: {sorted(found)}"
        done = found.pop()
        assert progress["finished"] <= done <= progress["started"]
        writes = [f"Write {number}" for number in range(done, 0, -1)]
        assert home.messages() == writes + initial
        assert home.is_clean()

    home.check()
    assert interrupted >= 5, "too few kills landed inside a write"


def test_a_change_by_hand_after_a_kill_is_kept(home: Home, many_files: Books) -> None:
    """Someone edits a file after a write was killed, before the engine runs again.

    The dangerous moment is when some files have been replaced and others haven't: finishing
    the write, or taking it back, could overwrite the edit.
    """
    children = [Child.prepare(write_all_files, home) for _ in range(12)]
    done = landed = 0
    while landed < 6:
        assert children, "too few kills landed between the first file and the last"
        child = children.pop()
        child.start_and_kill(home.path, JOURNALS, value=done + 1, at_once=True)
        numbers = numbers_written(home)
        highest = max(set().union(*numbers.values()))
        replaced = [name for name, found in numbers.items() if found == {highest}]
        waiting = [name for name in numbers if name not in replaced]
        if not waiting:
            home.open().history()
            done = highest
            continue

        landed += 1
        edited = random.choice(waiting if landed % 2 else replaced)
        line = f"; by hand {landed}"
        home.append(edited, f"{line}\n")
        by_hand = (home.path / edited).read_bytes()

        [recorded] = home.open().history(limit=1)

        assert f"{line}\n".encode() in (home.path / edited).read_bytes()
        assert f"+{line}" in changed_lines(recorded.diff).splitlines()
        assert not recorded.message.startswith("Write ")
        # The write itself is still there completely or not at all.
        numbers = numbers_written(home)
        del numbers[edited]
        [number] = set().union(*numbers.values())
        assert number in (highest - 1, highest)
        # The edit is elsewhere in the file, so it doesn't keep the write out of it.
        assert numbers_written(home)[edited] == {number}
        assert home.messages().count(f"Write {highest}") == (number == highest)
        assert home.is_clean()
        # Nothing else in the edited file is different from how the person left it.
        assert re.sub(rb"write \d+", b"", by_hand) == re.sub(
            rb"write \d+", b"", (home.path / edited).read_bytes()
        )
        done = highest

    home.check()
    for child in children:
        child.process.kill()


def test_a_report_never_shows_half_of_a_write(home: Home, many_files: Books) -> None:
    until = time.monotonic() + 5
    different = itertools.count()  # so that no report is answered from memory

    def read() -> list[set[str]]:
        found: list[set[str]] = []
        while time.monotonic() < until or len({*map(frozenset, found)}) < 3:
            assert time.monotonic() < until + 60, "no writes to see"
            report = many_files.report("print", f"not:desc:{next(different)}x")
            assert len(report) == 40
            found.append({t["tdescription"] for t in report})
        return found

    writer = Child.prepare(write_all_files, home)
    writer.start(1)
    with ThreadPoolExecutor(4) as readers:
        results = [readers.submit(read) for _ in range(4)]
    writer.kill()

    for result in results:
        assert [found for found in result.result() if len(found) > 1] == []


def create_books(home: Home, pipe: Connection, _: int) -> None:
    home.create()


def track_books(home: Home, pipe: Connection, _: int) -> None:
    home.open().history()


@pytest.mark.parametrize("found", [False, True])
def test_making_books_works_after_being_killed(
    tmp_path: Path, hledger: str, found: bool
) -> None:
    calm, *homes = [Home(tmp_path / f"{n}" / "books", hledger) for n in range(10)]
    for home in (calm, *homes):
        home.path.parent.mkdir()
        if found:
            years = {
                f"transactions/{year}.journal": tx("Yearly", date=f"{year}-01-05")
                for year in range(2000, 2010)
            }
            write_by_hand(home.path, {**FOUND, **years})
    began = time.monotonic()
    (calm.open if found else calm.create)().history()
    duration = time.monotonic() - began

    children = [
        Child.prepare(track_books if found else create_books, home) for home in homes
    ]
    for number, (home, child) in enumerate(zip(homes, children, strict=True)):
        at_any_time = duration * (number + random.random()) / len(homes)
        moment = (at_any_time, JOURNALS, (".git", ".git/*"))[number % 3]
        child.start_and_kill(home.path, moment)

        # Someone may try to create the books first, or to open them first.
        again = [home.open] if found else [home.create, home.open]
        if number % 4 < 2:
            again.reverse()
        try:
            books = again[0]()
        except (ConflictError, NotFoundError):
            books = again[-1]()

        history = books.history()
        assert len(history) == len(calm.messages())
        assert [change.message for change in history] == home.messages()
        assert home.is_clean()
        if found:
            assert [tags(t) for t in home.transactions()] == [
                tags(t) for t in calm.transactions()
            ]
            assert len({*home.ids()}) == 11
        else:
            assert home.files() == calm.files()
        with books.write("Afterwards") as draft:
            draft.declare_account("Expenses:Rent")
        assert home.messages()[0] == "Afterwards"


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
    home: Home, lunch_books: Books, tmp_path: Path, how: str
) -> None:
    extra = tmp_path / "extra.journal"
    extra.write_text("; nothing wrong with this file\n")
    before = home.state()

    accepted = []
    for text in NOT_ONE_TRANSACTION:
        text = text.replace("EXTRA", str(extra))
        with suppress(DomainValidationError), lunch_books.write("Bad") as draft:
            if how == "add":
                draft.add(text)
            else:
                draft.replace("lunch", text, expected=draft.entry("lunch").text)
            accepted.append(text)

    assert accepted == []
    assert home.state() == before


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_transaction_that_changed_since_is_not_overwritten(
    home: Home, lunch_books: Books, by_hand: bool
) -> None:
    seen = lunch_books.entry("lunch")
    if by_hand:
        home.edit(seen.file, "Lunch", "Brunch")
        lunch_books.history()
    else:
        edit(lunch_books, "lunch", "Lunch", "Brunch")
    before = home.state()

    with pytest.raises(ConflictError), lunch_books.write("Late") as draft:
        text = seen.text.replace("Lunch", "Dinner")
        draft.replace("lunch", text, expected=seen.text)
    with pytest.raises(ConflictError), lunch_books.write("Late") as draft:
        draft.delete("lunch", expected=seen.text)

    assert home.state() == before
    delete(lunch_books, "lunch")
    assert home.descriptions() == []
    with pytest.raises(NotFoundError):
        lunch_books.entry("lunch")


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
def test_unedited_text_stays_the_same(
    home: Home, lunch_books: Books, target: str
) -> None:
    file = lunch_books.entry("lunch").file
    (home.path / file).write_bytes(ODD_TEXT.encode())
    lunch_books.history()
    before = home.files()
    assert before[file] == ODD_TEXT.encode()

    entry = lunch_books.entry(target)
    text = entry.text.encode()
    assert (entry.id, entry.file) == (target, file)
    assert before[file].count(text) == 1
    above, below = before[file].split(text)
    assert entry.line == above.count(b"\n") + 1
    assert text.startswith(b"2026-01-05 ") and b"Assets:Checking" in text

    edited = "2026-01-05 Edited  ; id:%s\n    Expenses:Food  7 USD\n    Assets:Checking"
    with lunch_books.write("Edit") as draft:
        draft.replace(target, edited % target, expected=entry.text)
    after = home.files()
    assert after[file].startswith(above)
    assert after[file].rstrip(b"\n").endswith(below.rstrip(b"\n"))
    assert b"Edited" in after[file][len(above) :]
    assert {**after, file: b""} == {**before, file: b""}

    delete(lunch_books, target)
    after = home.files()
    assert after[file].startswith(above.rstrip(b"\r\n"))
    assert after[file].rstrip(b"\n").endswith(below.strip(b"\r\n"))
    assert b"Edited" not in after[file]
    home.check()


def test_adding_leaves_all_other_text_the_same(home: Home, lunch_books: Books) -> None:
    file = lunch_books.entry("lunch").file
    (home.path / file).write_bytes(ODD_TEXT.encode())

    add(lunch_books, tx("Dinner"))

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
    home: Home, lunch_books: Books, by_hand: bool
) -> None:
    texts = [
        header.format("\n    Expenses:Food  5 USD\n    Assets:Checking")
        for header in SHOPPING
    ]
    file = lunch_books.entry("lunch").file
    (home.path / file).write_text("\n\n".join(texts) + "\n")
    intended = [tags(t) for t in home.transactions()]
    assert len(intended) == len(texts)

    if by_hand:
        lunch_books.history()
    else:
        (home.path / file).write_text("")
        with lunch_books.write("Add") as draft:
            given = [draft.add(text) for text in texts]
        assert home.ids() == given

    assert [tags(t) for t in home.transactions()] == intended
    assert len(home.ids()) == len(set(home.ids())) == len(texts)
    for entry_id, (description, _, _) in zip(home.ids(), intended, strict=True):
        assert description in lunch_books.entry(entry_id).text


def test_an_id_stays_when_its_transaction_is_edited(
    home: Home, lunch_books: Books
) -> None:
    add(lunch_books, tx("Dinner"))
    ids = home.ids()
    file = lunch_books.entry("lunch").file

    with lunch_books.write("Edit") as draft:
        draft.replace("lunch", tx("Brunch"), expected=draft.entry("lunch").text)
    assert home.ids() == ids
    assert "Brunch" in lunch_books.entry("lunch").text

    before = home.state()
    other = tx("Brunch  ; id:another")
    with pytest.raises(DomainValidationError), lunch_books.write("Edit") as draft:
        draft.replace("lunch", other, expected=draft.entry("lunch").text)
    assert home.state() == before

    with lunch_books.write("Another year") as draft:
        moved = tx("Brunch", date="2025-01-05")
        draft.replace("lunch", moved, expected=draft.entry("lunch").text)
    assert sorted(home.ids()) == sorted(ids)
    assert "2025-01-05 Brunch" in lunch_books.entry("lunch").text
    assert lunch_books.entry("lunch").file == file


def test_a_copy_gets_its_own_id(home: Home, books: Books) -> None:
    lunch = add(books, tx("Lunch  ; note: with Ann, id:lunch"))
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

    # The same for a copy made through the engine, even if the original isn't on disk yet.
    with books.write("Copies") as draft:
        given = [draft.add(entry.text), draft.add(tx("Tea  ; id:tea"))]
        given.append(draft.add(tx("Tea  ; id:tea")))
    assert given[1] == "tea"
    assert home.ids()[2:] == given
    assert len(set(home.ids())) == 5
    assert books.entry(lunch).text == entry.text
    assert tags(home.transactions()[2]) == tags(original)


@pytest.mark.parametrize("reopened", [False, True])
@pytest.mark.parametrize("place", ["below", "above", "2025", "2027"])
def test_the_original_keeps_its_id_wherever_a_copy_is_put(
    home: Home, lunch_books: Books, place: str, reopened: bool
) -> None:
    original = lunch_books.entry("lunch")
    copy = original.text.replace("2026-01-05 Lunch", "2025-12-31 Copy")
    path = home.path / original.file
    if place == "below":
        home.append(original.file, f"\n{copy}\n")
    elif place == "above":
        path.write_text(f"{copy}\n\n{path.read_text()}")
    else:
        (home.path / "transactions" / f"{place}.journal").write_text(f"{copy}\n")

    books = home.open() if reopened else lunch_books
    found = books.entry("lunch")
    assert (found.file, found.text) == (original.file, original.text)

    books.history()
    ids = {description: entry_id for entry_id, description in home.entries()}
    assert ids["Lunch"] == "lunch"
    assert ids["Copy"] != "lunch"
    assert "Copy" in books.entry(ids["Copy"]).text
    assert books.entry("lunch") == found


@pytest.mark.parametrize("reopened", [False, True])
@pytest.mark.parametrize("year", ["2025", "2027"])
def test_the_original_keeps_its_id_when_it_is_edited_while_copied(
    home: Home, lunch_books: Books, year: str, reopened: bool
) -> None:
    original = lunch_books.entry("lunch")
    # The copy has the text that the original had, so the text alone would mislead.
    copy = home.path / "transactions" / f"{year}.journal"
    copy.write_text(f"{original.text}\n")
    home.edit(original.file, "Lunch", "Brunch")

    books = home.open() if reopened else lunch_books
    found = books.entry("lunch")
    assert found.file == original.file
    assert found.text == original.text.replace("Lunch", "Brunch")

    books.history()
    ids = {description: entry_id for entry_id, description in home.entries()}
    assert ids["Brunch"] == "lunch"
    assert ids["Lunch"] != "lunch"


@pytest.mark.parametrize("copy_in", ["the same file", "a later file"])
def test_the_first_of_two_keeps_the_id_when_nothing_else_tells(
    home: Home, copy_in: str
) -> None:
    # Nothing was accepted before, and the copy has the earlier date.
    first = tx("First  ; id:same", date="2026-01-05")
    second = tx("Second  ; id:same", date="2025-12-31")
    if copy_in == "the same file":
        files = {"transactions/2026.journal": f"{first}\n\n{second}\n"}
    else:
        files = {
            "transactions/2026.journal": f"{first}\n",
            "transactions/2027.journal": f"{second}\n",
        }
    write_by_hand(home.path, {**FOUND, **files})

    books = home.open()
    assert "First" in books.entry("same").text

    ids = {description: entry_id for entry_id, description in home.entries()}
    assert ids["First"] == "same"
    assert ids["Second"] != "same"


def test_a_long_file_without_ids_opens_about_as_fast_as_short_ones(
    tmp_path: Path, hledger: str
) -> None:
    """The same 3,000 transactions, once in 30 files and once in one.

    Going through the whole file for every transaction in it makes the long one take many times
    longer. Only this process's own computing time counts, so that neither a slow machine nor
    a busy one matters.
    """

    def seconds_to_open(name: str, transactions: dict[str, list[str]]) -> float:
        home = Home(tmp_path / name, hledger)
        files = {
            f"transactions/{year}.journal": "\n\n".join(texts) + "\n"
            for year, texts in transactions.items()
        }
        write_by_hand(home.path, {**FOUND, **files})
        began = time.process_time()
        books = home.open()
        books.history(limit=1)
        duration = time.process_time() - began
        assert len({*home.ids()}) == 3001  # with the one in FOUND
        return duration

    short = {
        str(year): [tx(f"Number {n}", date=f"{year}-01-05") for n in range(100)]
        for year in range(1990, 2020)
    }
    long = {"2019": [text for texts in short.values() for text in texts]}

    in_short_files = seconds_to_open("short", short)
    assert seconds_to_open("long", long) < 3 * in_short_files


# Changes made by hand


@pytest.mark.parametrize("staged", [False, True])
def test_a_change_by_hand_is_recorded_on_its_own(
    home: Home, lunch_books: Books, staged: bool
) -> None:
    file = lunch_books.entry("lunch").file
    earlier = [change.id for change in lunch_books.history()]
    home.edit(file, "Lunch", "Brunch")
    if staged:
        home.git("add", "--all")

    with lunch_books.write("Add dinner") as draft:
        draft.add(tx("Dinner"))

    app, by_hand, *rest = lunch_books.history()
    assert [change.id for change in rest] == earlier
    assert app.message == "Add dinner"
    assert "Dinner" in changed_lines(app.diff)
    assert "runch" not in changed_lines(app.diff)
    assert "Brunch" in changed_lines(by_hand.diff)
    assert "Dinner" not in changed_lines(by_hand.diff)
    assert home.is_clean()


def test_transactions_added_by_hand_are_recorded_with_ids(
    home: Home, lunch_books: Books
) -> None:
    file = lunch_books.entry("lunch").file
    earlier = {change.id for change in lunch_books.history()}
    home.append(file, f"\n{tx('Snack')}\n")
    (home.path / "transactions" / "2019.journal").write_text(
        tx("Older", date="2019-01-05") + "\n"
    )

    new = [change for change in lunch_books.history() if change.id not in earlier]

    recorded = "\n".join(changed_lines(change.diff) for change in new)
    assert "Snack" in recorded and "Older" in recorded
    assert home.descriptions() == ["Older", "Lunch", "Snack"]
    assert len(set(home.ids())) == 3
    assert home.is_clean()


@pytest.mark.parametrize("readable", [True, False])
def test_a_broken_change_by_hand_blocks_writes_and_is_left_alone(
    home: Home, lunch_books: Books, readable: bool
) -> None:
    file = lunch_books.entry("lunch").file
    change = lunch_books.history()[0].id
    if readable:  # only the check for unknown accounts refuses it
        broken = tx("Broken").replace("Expenses:Food", "Expenses:Fod")
    else:
        broken = tx("Broken").replace("Assets:Checking", "Assets:Checking  1 USD")
    home.append(file, f"\n{broken}\n")
    before = home.state()

    for opened in (lunch_books, home.open()):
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
            assert not names_a_folder(str(failed.value))
        with pytest.raises(DomainValidationError) as refused:
            add(opened, tx("Dinner"))
        assert Path(file).name in str(refused.value)
        assert not names_a_folder(str(refused.value))
        with pytest.raises(DomainValidationError):
            opened.undo(change)
        assert home.state() == before

    home.edit(file, broken, tx("Fixed"))
    add(lunch_books, tx("Dinner"))
    assert home.descriptions() == ["Lunch", "Fixed", "Dinner"]
    assert len(set(home.ids())) == 3


def test_changes_committed_by_hand_are_part_of_the_history(
    home: Home, lunch_books: Books
) -> None:
    file = lunch_books.entry("lunch").file
    earlier = [change.id for change in lunch_books.history()]
    home.edit(file, "Lunch", "Brunch")
    home.git("commit", "--quiet", "--all", "--message", "My own fix")
    add(lunch_books, tx("Dinner"))

    app, by_hand, *rest = lunch_books.history()
    assert "Dinner" in changed_lines(app.diff)
    assert by_hand.message == "My own fix"
    assert "Brunch" in changed_lines(by_hand.diff)
    assert [change.id for change in rest] == earlier

    home.append(file, f"\n{tx('Snack')}\n")
    home.git("commit", "--quiet", "--all", "--message", "Without an id")
    add(lunch_books, tx("Supper"))
    assert home.descriptions() == ["Brunch", "Dinner", "Snack", "Supper"]
    assert len(set(home.ids())) == 4
    assert home.is_clean()


@pytest.mark.parametrize("where", ["same file", "other file", "new file", "committed"])
def test_a_change_by_hand_during_a_write_is_kept(
    home: Home, lunch_books: Books, where: str
) -> None:
    file = lunch_books.entry("lunch").file
    earlier = [change.id for change in lunch_books.history()]
    date = "2031-01-05" if where == "new file" else "2026-01-05"

    with pytest.raises(ConflictError), lunch_books.write("Add dinner") as draft:
        draft.add(tx("Dinner", date=date))
        if where == "other file":
            home.append("prices.journal", "; by hand\n")
        elif where == "new file":
            (home.path / "transactions" / "2031.journal").write_text("; by hand\n")
        else:
            home.append(file, "\n; by hand\n")
        if where == "committed":
            home.git("commit", "--quiet", "--all", "--message", "My own")
        by_hand = home.files()

    assert home.files() == by_hand
    recorded, *rest = lunch_books.history()
    assert "+; by hand" in changed_lines(recorded.diff)
    assert [change.id for change in rest] == earlier
    assert home.files() == by_hand
    assert home.is_clean()

    add(lunch_books, tx("Dinner", date=date))
    assert home.descriptions() == ["Lunch", "Dinner"]
    assert b"".join(home.files().values()).count(b"; by hand\n") == 1


@pytest.mark.parametrize("ending", ["comment\n", "comment\nmy notes\n\n"])
def test_adding_after_an_unfinished_comment_does_not_lose_it(
    home: Home, lunch_books: Books, ending: str
) -> None:
    file = lunch_books.entry("lunch").file
    home.append(file, f"\n{ending}")
    lunch_books.history()
    before = home.files()

    try:
        added = add(lunch_books, tx("Dinner"))
    except DomainError:  # refusing is fine
        assert home.files() == before
    else:
        assert (added, "Dinner") in home.entries()
        assert "Dinner" in lunch_books.entry(added).text
        remaining = iter(home.files()[file].split(b"\n"))
        assert all(line in remaining for line in before[file].split(b"\n"))


@pytest.mark.parametrize("change", ["commented out", "added"])
def test_includes_can_be_changed_by_hand(
    home: Home, abc_books: Books, change: str
) -> None:
    main = home.path / "main.journal"
    if change == "commented out":
        text, count = re.subn(
            r"^(include .*budget\.journal)$",
            r"; \1",
            main.read_text(),
            flags=re.MULTILINE,
        )
        assert count == 1
        main.write_text(text)
    else:
        (home.path / "extra.journal").write_text("account Expenses:Extra\n")
        home.append("main.journal", "include extra.journal\n")
    by_hand = home.files()

    assert len(abc_books.report("print")) == 3
    [recorded] = abc_books.history(limit=1)
    assert "include" in changed_lines(recorded.diff)
    for books in (abc_books, home.open()):
        account = "Expenses:Extra" if change == "added" else "Expenses:Food"
        dinner = add(books, tx("Dinner").replace("Expenses:Food", account))
        assert (dinner, "Dinner") in home.entries()
        books.undo(books.history()[0].id)

    assert home.files() == by_hand
    assert home.is_clean()


def test_a_file_can_start_with_a_byte_order_mark(
    home: Home, lunch_books: Books
) -> None:
    mark = b"\xef\xbb\xbf"
    file = lunch_books.entry("lunch").file
    for name in (file, "accounts.journal"):
        path = home.path / name
        path.write_bytes(mark + path.read_bytes().lstrip())
    home.append(file, f"\n{tx('Snack')}\n")

    def marked() -> list[str]:
        """Files that start with the mark and have no other one inside."""
        files = home.files().items()
        assert all(content.count(mark) <= 1 for _, content in files)
        return [name for name, content in files if content.startswith(mark)]

    assert len(lunch_books.report("print")) == 2
    lunch_books.history()
    assert marked() == ["accounts.journal", file]

    entry = lunch_books.entry("lunch")  # right after the mark
    assert entry.text.startswith("2026-01-05 Lunch")
    with lunch_books.write("More") as draft:
        draft.replace("lunch", tx("Brunch"), expected=entry.text)
        draft.declare_account("Expenses:Rent")
        draft.add(tx("Dinner"))
    assert [name for _, name in home.entries()] == ["Brunch", "Snack", "Dinner"]
    assert marked() == ["accounts.journal", file]

    delete(lunch_books, "lunch")
    lunch_books.undo(lunch_books.history()[0].id)
    assert home.descriptions() == ["Brunch", "Snack", "Dinner"]
    assert marked() == ["accounts.journal", file]
    assert home.is_clean()


# The repository


def tree(folder: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@pytest.fixture()
def other(tmp_path: Path, hledger: str) -> Home:
    """Someone's repository that has nothing to do with the books."""
    other = Home(tmp_path / "other", hledger)
    other.path.mkdir()
    (other.path / "notes.txt").write_text("someone's notes\n")
    other.git("init", "--quiet")
    # Otherwise git goes on in the background after the commit, and what's there still changes.
    other.git("config", "maintenance.auto", "false")
    other.git("add", "notes.txt")
    other.git("commit", "--quiet", "--message", "Notes")
    return other


@pytest.mark.parametrize("own", ["whole", "missing", "half made"])
def test_a_repository_around_the_books_is_never_touched(
    other: Home, made: dict[str, Path], own: str
) -> None:
    before = tree(other.path / ".git")
    home = Home(other.path / "books", other.program)
    if own == "whole":
        add(set_up(home), tx("Lunch  ; id:lunch"))
    else:
        shutil.copytree(made["lunch"], home.path)
    if own == "missing":
        shutil.rmtree(home.path / ".git")
    elif own == "half made":
        (home.path / ".git" / "HEAD").unlink()

    books = home.open()
    home.edit(books.entry("lunch").file, "Lunch", "Brunch")
    add(books, tx("Dinner"))
    books.undo(books.history()[0].id)

    assert tree(other.path / ".git") == before
    assert home.descriptions() == ["Brunch"]
    assert home.git("rev-parse", "--show-toplevel").strip() == str(home.path.resolve())
    assert home.is_clean()


@pytest.mark.parametrize("damage", ["locks", "no HEAD"])
def test_what_a_killed_git_leaves_behind_does_not_block_the_books(
    home: Home, made: dict[str, Path], damage: str
) -> None:
    shutil.copytree(made["lunch"], home.path)
    git = home.path / ".git"
    if damage == "locks":
        branch = home.git("symbolic-ref", "HEAD").strip()
        for name in ("HEAD", "config", branch):
            (git / f"{name}.lock").write_text("")
    else:
        (git / "HEAD").unlink()
    [file] = [name for name, text in home.files().items() if b"Lunch" in text]
    home.append(file, "\n; by hand\n")
    before = home.files()

    books = home.open()
    assert "Lunch" in books.entry("lunch").text
    books.history()
    assert home.files() == before
    assert home.is_clean()

    add(books, tx("Dinner"))
    assert home.descriptions() == ["Lunch", "Dinner"]
    assert "Dinner" in changed_lines(books.history()[0].diff)
    books.undo(books.history()[0].id)
    assert home.files() == before
    assert home.is_clean()


def test_a_lock_on_the_index_is_left_alone_and_blocks_nothing(
    home: Home, lunch_books: Books
) -> None:
    lock = home.path / ".git" / "index.lock"
    lock.write_text("someone's git command")
    home.append(lunch_books.entry("lunch").file, "\n; by hand\n")
    before = home.files()

    for books in (lunch_books, home.open()):
        recorded = [changed_lines(change.diff) for change in books.history()]
        assert sum("+; by hand" in lines for lines in recorded) == 1
        assert home.committed() == home.files() == before
        add(books, tx("Dinner"))
        assert [t["tdescription"] for t in books.report("print")] == ["Lunch", "Dinner"]
        assert "Dinner" in changed_lines(books.history()[0].diff)
        assert home.committed() == home.files()
        books.undo(books.history()[0].id)
        assert home.committed() == home.files() == before
        assert lock.read_text() == "someone's git command"

    lock.unlink()
    add(lunch_books, tx("Supper"))
    assert home.descriptions() == ["Lunch", "Supper"]
    assert home.committed() == home.files()
    assert home.is_clean()


HOSTILE_SETTINGS = """
[commit]
    gpgsign = true
[gpg]
    program = false
[core]
    hooksPath = {folder}/hooks
    excludesFile = {folder}/exclude
    autocrlf = true
[init]
    templateDir = {folder}
[diff]
    external = false
    noprefix = true
[color]
    ui = always
"""


@pytest.mark.parametrize("from_outside", ["another repository", "settings"])
def test_git_settings_from_outside_do_not_affect_the_books(
    home: Home,
    other: Home,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    from_outside: str,
) -> None:
    before = tree(other.path)
    if from_outside == "another repository":
        variables = {
            "GIT_DIR": other.path / ".git",
            "GIT_INDEX_FILE": other.path / ".git" / "index",
            "GIT_OBJECT_DIRECTORY": other.path / ".git" / "objects",
            "GIT_WORK_TREE": other.path,
        }
    else:
        settings = tmp_path / "settings"
        (settings / "hooks").mkdir(parents=True)
        for hook in (
            "pre-commit",
            "commit-msg",
            "post-commit",
            "reference-transaction",
        ):
            (settings / "hooks" / hook).write_text("#!/bin/sh\nexit 1\n")
            (settings / "hooks" / hook).chmod(0o755)
        (settings / "exclude").write_text("*.journal\n")
        (settings / ".gitconfig").write_text(HOSTILE_SETTINGS.format(folder=settings))
        variables = {
            "HOME": settings,
            "GIT_CONFIG_GLOBAL": settings / ".gitconfig",
            "GIT_TEMPLATE_DIR": settings,
        }

    with monkeypatch.context() as outside:
        for name, value in variables.items():
            outside.setenv(name, str(value))
        books = set_up(home)
        lunch = add(books, tx("Lunch"))
        with books.write("A Windows line end") as draft:
            draft.put("prices.journal", "; none yet\r\n")
        home.edit(books.entry(lunch).file, "Lunch", "Brunch")
        add(home.open(), tx("Dinner"))
        books.undo(books.history()[0].id)
        history = books.history()

    assert tree(other.path) == before
    assert home.descriptions() == ["Brunch"]
    assert home.is_clean()
    assert [change.message for change in history] == home.messages()
    assert "\n-2026-01-05 Dinner" in history[0].diff
    assert home.committed() == home.files()


FOUND = {
    "main.journal": "; my own books\ninclude accounts.journal\n"
    "include prices.journal\ninclude budget.journal\ninclude transactions/*.journal\n",
    "accounts.journal": "account Assets:Checking  ; my bank\naccount Expenses:Food\n\n"
    "commodity 1.000,00 USD\n",
    "prices.journal": "; none yet\n",
    "budget.journal": "~ monthly  my plan\n    Expenses:Food  9 USD\n    Assets:Checking\n",
    "transactions/2026.journal": tx("Lunch  ; id:mine") + "\n",
}


def write_by_hand(folder: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def test_books_without_a_repository_are_tracked_as_found(home: Home) -> None:
    write_by_hand(home.path, FOUND)

    books = home.open()
    assert books.history()

    def committed() -> dict[str, str]:
        return {name: home.git("show", f"HEAD:{name}") for name in FOUND}

    assert home.files() == {name: text.encode() for name, text in FOUND.items()}
    assert committed() == FOUND
    assert "Lunch" in books.entry("mine").text

    add(books, tx("Dinner"))
    assert home.descriptions() == ["Lunch", "Dinner"]
    books.undo(books.history()[0].id)
    assert committed() == FOUND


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


# A change to a draft, and a step made of one or more of them. Books made with `abc_books`.
DraftChange = Callable[[Any], object]
Step = Callable[[Home, Books], object]


def adds(name: str) -> DraftChange:
    return lambda draft: draft.add(tx(f"{name}  ; id:{name}"))


def adds_in_another_year(name: str) -> DraftChange:
    text = tx(f"{name}  ; id:{name}", date="2019-01-05")
    return lambda draft: draft.add(text)


def edits(entry_id: str, old: str, new: str) -> DraftChange:
    def change(draft: Any) -> None:
        text = draft.entry(entry_id).text
        assert text.count(old) == 1
        draft.replace(entry_id, text.replace(old, new), expected=text)

    return change


def renames(entry_id: str, new: str) -> DraftChange:
    return edits(entry_id, "2026-01-05 ", f"2026-01-05 {new}")


def deletes(entry_id: str) -> DraftChange:
    return lambda draft: draft.delete(entry_id, expected=draft.entry(entry_id).text)


def puts(file: str, old: str, new: str) -> DraftChange:
    def change(draft: Any) -> None:
        text = draft.read(file)
        assert text.count(old) == 1
        draft.put(file, text.replace(old, new))

    return change


def declares(account: str) -> DraftChange:
    return lambda draft: draft.declare_account(account)


def writes(*changes: DraftChange) -> Step:
    def step(home: Home, books: Books) -> None:
        with books.write("Change") as draft:
            for change in changes:
                change(draft)

    return step


def edits_by_hand(home: Home, books: Books) -> None:
    home.edit(books.entry("B").file, "B  ; id:B", "by hand  ; id:B")
    books.history()


SEVERAL = writes(
    adds("D"),
    renames("B", "2"),
    deletes("C"),
    declares("Expenses:Rent"),
    puts("prices.journal", "102", "112"),
)


@pytest.mark.parametrize(
    "step",
    [
        writes(adds("D")),
        writes(deletes("B")),
        edits_by_hand,
        writes(puts("budget.journal", "201", "211")),
        SEVERAL,
    ],
    ids=["added", "deleted", "edited by hand", "budget", "several"],
)
def test_undo_and_undoing_that(home: Home, abc_books: Books, step: Step) -> None:
    before = home.files()
    step(home, abc_books)
    change = abc_books.history()[0]
    after = home.files()
    assert after != before

    undone = abc_books.undo(change.id)
    assert home.files() == before
    assert abc_books.history()[:2] == [undone, change]

    redone = abc_books.undo(undone.id)
    assert home.files() == after
    assert abc_books.history()[:3] == [redone, undone, change]
    assert home.is_clean()


@pytest.mark.parametrize(
    ("step", "later", "expected"),
    [
        (adds("D"), [adds("E")], "A B C E"),
        (renames("B", "2"), [renames("A", "2"), renames("C", "2")], "2A B 2C"),
        (deletes("B"), [renames("A", "2"), renames("C", "2")], "2A B 2C"),
        (deletes("B"), [deletes("A"), deletes("C")], "B"),
        (deletes("C"), [adds("D")], "A B C D"),
        (None, [renames("A", "2"), adds("E")], "2A B C E"),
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
    home: Home,
    abc_books: Books,
    step: DraftChange | None,
    later: list[DraftChange],
    expected: str,
) -> None:
    def texts() -> set[str]:
        return {abc_books.entry(entry_id).text for entry_id in home.ids()}

    originals = texts()
    (writes(step) if step else SEVERAL)(home, abc_books)
    change = abc_books.history()[0]
    writes(*later)(home, abc_books)
    current = texts()

    abc_books.undo(change.id)

    names = expected.split()
    if {"D", "E"} & {*names}:  # where in the file something is added is open
        assert sorted(home.descriptions()) == sorted(names)
    else:
        assert home.descriptions() == names
    assert texts() <= originals | current
    assert home.is_clean()
    home.check()


def test_undo_leaves_later_entries_next_to_it_alone_in_other_files(
    home: Home, abc_books: Books
) -> None:
    before = home.files()
    price, next_price = "P 2026-01-04 VTI 104 USD\n", "P 2026-01-05 VTI 105 USD\n"
    for change in (
        puts("prices.journal", "103 USD\n", f"103 USD\n{price}"),
        puts("budget.journal", "201", "211"),
        declares("Expenses:Rent"),
    ):
        writes(change)(home, abc_books)
    undone = abc_books.history(limit=3)
    writes(
        puts("prices.journal", price, price + next_price),
        puts("budget.journal", "202", "212"),
        declares("Expenses:Travel"),
    )(home, abc_books)

    for change_to_undo in undone:
        abc_books.undo(change_to_undo.id)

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
        (writes(adds("D")), writes(renames("D", "2"))),
        (writes(renames("B", "2")), writes(edits("B", "5.00 USD", "6.00 USD"))),
        (writes(renames("B", "2")), writes(deletes("B"))),
        (writes(deletes("B")), writes(adds_in_another_year("B"))),
        (writes(edits("B", "5.00 USD", "6.00 USD")), edits_by_hand),
        (SEVERAL, writes(puts("prices.journal", "112", "122"))),
        (
            writes(renames("B", "2")),
            lambda home, books: books.undo(books.history()[0].id),
        ),
    ],
    ids=[
        "added, then edited",
        "edited on another line",
        "edited, then deleted",
        "deleted, then added again in another year",
        "edited, then edited by hand",
        "price of several",
        "undone already",
    ],
)
def test_undo_is_refused_after_a_later_change_to_the_same_entry(
    home: Home, abc_books: Books, step: Step, later: Step
) -> None:
    step(home, abc_books)
    change = abc_books.history()[0]
    later(home, abc_books)
    before = home.state()

    with pytest.raises(ConflictError):
        abc_books.undo(change.id)

    assert home.state() == before


def test_undo_that_would_break_the_books_is_refused(
    home: Home, abc_books: Books
) -> None:
    writes(declares("Expenses:Rent"))(home, abc_books)
    change = abc_books.history()[0]
    add(abc_books, tx("Rent").replace("Expenses:Food", "Expenses:Rent"))
    before = home.state()

    with pytest.raises((ConflictError, DomainValidationError)):
        abc_books.undo(change.id)
    with pytest.raises(NotFoundError):
        abc_books.undo("0" * 40)

    assert home.state() == before


@pytest.mark.parametrize("later", ["account and asset", "account", "nothing"])
def test_undo_keeps_declarations_that_are_used_by_now(
    home: Home, abc_books: Books, later: str
) -> None:
    def declared() -> set[str]:
        return {
            *home.hledger("accounts", "--declared").splitlines(),
            *home.hledger("commodities", "--declared").splitlines(),
        }

    before, declared_before = home.files(), declared()
    rent = tx("D  ; id:D", "5 EUR").replace("Expenses:Food", "Expenses:Rent")
    writes(
        declares("Expenses:Rent"),
        lambda draft: draft.declare_asset("EUR"),
        lambda draft: draft.add(rent),
    )(home, abc_books)
    change = abc_books.history()[0]
    if later != "nothing":
        text = rent.replace("D  ; id:D", "E  ; id:E")
        add(abc_books, text if "asset" in later else text.replace("EUR", "USD"))
    after = home.files()

    undone = abc_books.undo(change.id)

    if later == "nothing":
        assert home.files() == before
    else:
        kept = {"Expenses:Rent", "EUR"} if "asset" in later else {"Expenses:Rent"}
        assert home.descriptions() == ["A", "B", "C", "E"]
        assert declared() == declared_before | kept
        for name in ("main.journal", "prices.journal", "budget.journal"):
            assert home.files()[name] == before[name]
        if "asset" in later:
            assert home.files()["accounts.journal"] == after["accounts.journal"]
    assert home.is_clean()
    home.check()

    abc_books.undo(undone.id)
    assert home.files() == after


@pytest.mark.parametrize("found", [False, True])
def test_the_first_entry_cannot_be_undone(home: Home, found: bool) -> None:
    if found:
        write_by_hand(home.path, FOUND)
        books = home.open()
    else:
        books = home.create()

    for _ in range(2):  # as the latest entry, then as an older one
        first = books.history()[-1]
        before = home.state()
        with pytest.raises(ConflictError):
            books.undo(first.id)
        assert home.state() == before
        with books.write("Later") as draft:
            draft.declare_account("Expenses:Rent")


@pytest.mark.parametrize(
    "directive",
    [
        "",
        "commodity USD",
        "commodity 1,000.00 USD",
        "commodity 1.000,00 USD",
    ],
)
def test_a_target_is_the_number_that_hledger_reads(home: Home, directive: str) -> None:
    books = home.create()
    numbers = ["1,500", "1.500", "1,500.00", "1,500,000"]
    accounts = [f"Expenses:{letter}" for letter in "ABCD"]
    declared = "".join(f"account {account}\n" for account in accounts)
    home.append("accounts.journal", f"\n{declared}{directive}\n")
    for account, number in zip(accounts, numbers, strict=True):
        home.append(
            "budget.journal",
            f"\n~ monthly from 2026-01\n    ({account})  {number} USD\n",
        )

    read = {
        rule.account: rule.number
        for rule in books.rules()
        if isinstance(rule, MonthlyRule)
    }
    forecast = home.hledger("print", "--forecast=2026-01-01..2026-02-01", "-O", "json")
    meant = {}
    for transaction in json.loads(forecast):
        [posting] = transaction["tpostings"]
        number = posting["pamount"][0]["aquantity"]
        meant[posting["paccount"]] = Decimal(number["decimalMantissa"]).scaleb(
            -number["decimalPlaces"]
        )
    assert sorted(meant) == accounts
    assert read == meant


@pytest.mark.parametrize(
    ("after_name", "line_end"),
    [("", "\n"), (" ", "\n"), ("", "\r\n")],
    ids=["plain", "space after the name", "Windows line endings"],
)
def test_an_account_line_by_hand_keeps_its_settings(
    home: Home, books: Books, after_name: str, line_end: str
) -> None:
    text = (
        "; by hand\n"
        "account Assets:Checking  ; kind:checking\n"
        f"account Assets:Cash{after_name}\n"
        "    ; from the drawer\n"
        "    ; kind:cash, last4:1234\n"
        "account Expenses:Food\n"
        "commodity USD\n"
    ).replace("\n", line_end)
    file = home.path / "accounts.journal"
    file.write_bytes(text.encode())

    assert books.accounts() == {
        "Assets:Checking": {"kind": "checking"},
        "Assets:Cash": {"kind": "cash", "last4": "1234"},
        "Expenses:Food": {},
    }
    with books.write("Edit") as draft:
        draft.tag_account("Assets:Cash", {"last4": "9876"})
    assert file.read_bytes() == text.replace("1234", "9876").encode()


def test_two_lines_about_one_account_are_read_and_changed_as_one(
    home: Home, books: Books
) -> None:
    """An earlier version added the second line, because of the space in the first."""
    (home.path / "accounts.journal").write_text(
        "account Assets:Cash \n"
        "    ; from the drawer\n"
        "    ; kind:cash, last4:1234, bank:River Bank\n"
        "account Expenses:Food\n"
        "commodity USD\n"
        "account Assets:Cash  ; kind:savings, last4:9876, note:rainy day\n"
    )
    tags = {
        "kind": "savings",
        "last4": "9876",
        "bank": "River Bank",
        "note": "rainy day",
    }
    assert books.accounts() == {"Assets:Cash": tags, "Expenses:Food": {}}

    with books.write("Change") as draft:
        draft.tag_account("Assets:Cash", {"last4": "5555", "bank": "Lake Bank"})
    tags |= {"last4": "5555", "bank": "Lake Bank"}
    assert books.accounts() == {"Assets:Cash": tags, "Expenses:Food": {}}

    with books.write("Remove") as draft:
        draft.tag_account("Assets:Cash", {"last4": None, "bank": None})
    tags = {"kind": "savings", "note": "rainy day"}
    assert books.accounts() == {"Assets:Cash": tags, "Expenses:Food": {}}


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
