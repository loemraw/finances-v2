"""Running hledger and reading what it says."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shlex
import shutil
import subprocess
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence, Set
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from uuid import uuid4

from ..services.errors import DomainValidationError, ServiceUnavailableError

MAIN = "main.journal"
_TIMEOUT_SECONDS = 120
_PROCESSES = 4
_CHECK = ["check", "commodities", "accounts"]
_LIST = ["print", "-O", "json"]
_LIST_IDS = ["tags", "^id$", "--values", "--parsed"]
_LIST_NAMES = [
    ["accounts"],
    ["accounts", "--declared"],
    ["commodities"],
    ["commodities", "--declared"],
]
EXACT_PLACES = 18
# A comma may be part of an asset's name, so the next amount starts at one before a number.
_AMOUNT_RE = re.compile(r'(-?[\d.]+)(?: (?:"([^"]*)"|(.+?)))?(?:, (?=-?\d)|$)')
# Shares bought at a price can be in a level of their own, such as Broker:{2026-01-31, 100 USD}.
_LOT_RE = re.compile(r":\{.*\}$")
_PRICE_LINE_RE = re.compile(
    r'P (\S+) (?:"([^"]*)"|(\S+)) [^"\w]*[\d.,\s]*(?:"([^"]*)"|([^\s\d.,"+-]+))[-\d.,\s]*'
)

# A quote groups words at the start of a term or right after a prefix like `desc:`. Elsewhere it's
# an ordinary character, and an apostrophe between two letters is one inside single quotes too.
_QUERY_TERM_RE = re.compile(
    r"""(?P<prefix>(?:[a-z]+:)*+)
        (?: "(?P<double>[^"]*)" | '(?P<single>(?:[^']|(?<=\w)'(?=\w))*+)' | (?P<open>["']) )?
        (?P<rest>\S*)""",
    re.VERBOSE,
)


class HledgerRefusal(DomainValidationError):
    """hledger refuses the books or a command. This is its message, for whoever edits the files."""


@dataclass(frozen=True)
class Transaction:
    """Where hledger found a transaction, and the id it read there."""

    file: str  # relative to the folder
    line: int
    id: str | None


@dataclass(frozen=True)
class Names:
    """What the accounts and assets are called: all of them, and those with a declaration."""

    accounts: Sequence[str]
    declared_accounts: Sequence[str]
    assets: Sequence[str]
    declared_assets: Sequence[str]


class Hledger:
    """The hledger program. Every call names the folder whose main.journal it reads."""

    def __init__(self, program: str) -> None:
        found = shutil.which(program)
        if found is None:
            raise ServiceUnavailableError(
                f"hledger isn't installed: there's no program {program}. Run `just install`, or "
                "set HLEDGER_BIN."
            )
        self._program = os.path.abspath(found)
        version = self._run("--version").stdout.strip()
        found_version = re.match(r"hledger (2\b[\d.]*)", version)
        if not found_version:
            raise ServiceUnavailableError(f"The books need hledger 2, and this is: {version}")
        self.version = found_version[1]

    def run(self, folder: Path, *args: str, also: str = "") -> str:
        """What hledger says about the books, and about the journal text in `also` with them."""
        _refuse_null(args)
        # -n: the person's own hledger config must not change what a report says.
        files = ["-f", str(folder / MAIN), *(["-f", "-"] if also else [])]
        result = self._run("-n", *files, *args, also=also)
        if result.returncode:
            message = result.stderr.strip().removeprefix("hledger: ").removeprefix("Error: ")
            raise HledgerRefusal(without_folder(message, folder))
        return result.stdout

    def outputs(self, folder: Path, commands: Sequence[Sequence[str]], also: str) -> list[str]:
        """What each of several commands says, from one process that reads the files once."""
        # Stands between two answers. It's new each time, so that nothing in the books can be it.
        between = f"=== {uuid4()} ==="
        steps = [part for command in commands for part in (command, ["echo", between])]
        output = self._run_all(folder, *steps, also=also)
        return output.split(f"{between}\n")[: len(commands)]

    def outputs_at_once(
        self, folder: Path, commands: Sequence[Sequence[str]], also: str
    ) -> list[str]:
        """The same from a few processes at once."""
        count = min(_PROCESSES, len(commands))
        with ThreadPoolExecutor(count) as pool:
            shares = [commands[start::count] for start in range(count)]
            answers = list(pool.map(lambda share: self.outputs(folder, share, also), shares))
        return [answers[index % count][index // count] for index in range(len(commands))]

    def included_files(self, folder: Path) -> frozenset[str]:
        """The files the books consist of. This runs none of the commands a file may name."""
        files = set()
        for path in map(Path, self.run(folder, "files").splitlines()):
            if not path.is_relative_to(folder) or path.suffix != ".journal":
                raise DomainValidationError(
                    "The books can only include .journal files from their own folder, not "
                    f"{path.name}"
                )
            files.add(str(path.relative_to(folder)))
        return frozenset(files)

    def names(self, folder: Path) -> Names:
        return _names(self.outputs(folder, _LIST_NAMES, ""))

    def check(self, folder: Path) -> tuple[list[Transaction], Names]:
        """Every transaction of the books, by date. Raises if hledger refuses them.

        The names come with it, because the files are read anyway.
        """
        [_, listed, *names] = self.outputs(folder, [_CHECK, _LIST, *_LIST_NAMES], "")
        self._refuse_nameless(folder, names)
        return _transactions(json.loads(listed), folder), _names(names)

    def check_some(
        self, folder: Path, ids: Set[str]
    ) -> tuple[list[Transaction], Counter[str], Names]:
        """Like `check`, but lists only transactions with one of these ids, or without any.

        Also gives every id in the books, in lower case, and how often it's there. Unlike
        `Transaction.id`, all of this counts an `id:` on a posting as well.
        """
        query = 'not tag:"^id$=."'
        if ids:
            query += f' or tag:"^id$=^({"|".join(sorted(ids))})$"'
        commands = [_CHECK, [*_LIST, f"expr:{query}"], _LIST_IDS, *_LIST_NAMES]
        [_, listed, ids_found, *names] = self.outputs(folder, commands, "")
        self._refuse_nameless(folder, names)
        values = Counter(value.lower() for value in ids_found.split("\n") if value)
        return _transactions(json.loads(listed), folder), values, _names(names)

    def _refuse_nameless(self, folder: Path, names: Sequence[str]) -> None:
        """Raise for an amount that's only a number. The app can't show what it's an amount of.

        hledger accepts one if there's a `commodity ""`, which is a name of nothing in its lists.
        """
        if "" not in names[-1].splitlines():
            return
        for entry in parse_report(self.run(folder, "print", "cur:^$", "-O", "json")):
            for posting in entry["tpostings"]:
                for amount in posting["pamount"]:
                    if not amount["acommodity"] and (number := quantity(amount)):
                        [found] = _transactions([entry], folder)
                        what = nameless(posting["paccount"], number)
                        raise HledgerRefusal(f"{found.file}:{found.line}: {what}")

    def undeclared(self, folder: Path) -> set[tuple[str, ...]]:
        """The accounts and assets that are used without a declaration, as in `Block.key`.

        The rules of a budget count as well, and prices.
        """
        output = self.run(
            folder,
            # What's wrong with the books is for `check` to say.
            "--ignore-assertions",
            # Rules count once they've made a transaction.
            "--auto",
            "--forecast=1970..2100",
            "run",
            *("--", "accounts", "--undeclared", "--directives"),
            # As directives, these would come out wrong when a symbol has a digit in it.
            *("--", "commodities", "--undeclared"),
        )
        account = "account "
        return {
            ("account", line.removeprefix(account))
            if line.startswith(account)
            else ("commodity", line)
            for line in output.splitlines()
        }

    def _run_all(self, folder: Path, *commands: Sequence[str], also: str = "") -> str:
        """Several commands in one process, which reads the files only once.

        They're in a file, because hledger takes all that follows `run` for a search as well. It
        would refuse the name of an asset like SPAXX** there, as that isn't a regular expression.
        """
        with NamedTemporaryFile("w", encoding="utf-8", suffix=".txt") as script:
            script.writelines(f"{' '.join(map(_in_script, command))}\n" for command in commands)
            script.flush()
            return self.run(folder, "run", script.name, also=also)

    def _run(self, *args: str, also: str = "") -> subprocess.CompletedProcess[str]:
        kept = ("PATH", "HOME", "TMPDIR", "TZ")
        env = {name: os.environ[name] for name in kept if name in os.environ}
        env = {"PATH": os.defpath, **env, "LC_ALL": "C.UTF-8"}
        try:
            return subprocess.run(
                [self._program, *args],
                input=also,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=_TIMEOUT_SECONDS,
            )
        except OSError as exc:
            raise ServiceUnavailableError(f"hledger couldn't be run: {exc.strerror}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ServiceUnavailableError("hledger took too long and was stopped.") from exc


def _refuse_null(args: Iterable[str]) -> None:
    if any("\0" in arg for arg in args):
        raise DomainValidationError("Text for hledger can't contain a null character.")


def _in_script(arg: str) -> str:
    """An argument as it has to be in a file of commands for hledger."""
    _refuse_null([arg])
    if "\n" in arg:
        raise DomainValidationError("Text for hledger can't contain a line break.")
    # hledger would leave out the rest of the command, with quotes around it as well.
    if arg.startswith("#"):
        raise DomainValidationError("Text for hledger can't start with #.")
    return shlex.quote(arg)


def _transactions(listed: list[dict[str, Any]], folder: Path) -> list[Transaction]:
    found: dict[tuple[str, int], Transaction] = {}
    for item in listed:
        start = item["tsourcepos"][0]
        file = str(Path(start["sourceName"]).relative_to(folder))
        entry_id = next((v for name, v in item["ttags"] if name == "id" and v), None)
        # A file that's included twice gives the same transactions twice.
        line = start["sourceLine"]
        found.setdefault((file, line), Transaction(file, line, entry_id))
    return list(found.values())


def _names(outputs: list[str]) -> Names:
    return Names(*([line for line in output.splitlines() if line.strip()] for output in outputs))


def nameless(account: str, number: Decimal) -> str:
    return f"{account} has {number:f} of something without a name. Add what it is, such as USD."


def without_folder(message: str, folder: Path) -> str:
    """An error message that says which file it's about, but not where on the disk."""
    return message.replace(f"{folder}/", "").replace(str(folder), "the folder")


def parse_report(output: str) -> Any:
    """An hledger JSON report, with every number an int or an exact Decimal."""
    return json.loads(output, parse_float=Decimal, object_hook=_exact_quantity)


def _exact_quantity(item: dict[str, Any]) -> dict[str, Any]:
    if "decimalMantissa" in item:
        # hledger went through a float for this field, which loses digits of a long number.
        item["floatingPoint"] = _decimal(item)
    return item


def _decimal(number: Mapping[str, Any]) -> Decimal:
    # A long mantissa is written like 1.5e27. And `scaleb` would round it to the current context.
    sign, digits, exponent = Decimal(number["decimalMantissa"]).as_tuple()
    assert isinstance(exponent, int)  # it isn't infinite
    return Decimal((sign, digits, exponent - int(number["decimalPlaces"])))


def quantity(amount: Mapping[str, Any]) -> Decimal:
    """The exact quantity of an amount in a JSON report."""
    return _decimal(amount["aquantity"])


def table(output: str) -> list[dict[str, str]]:
    """The rows of a report made with `-O csv`, by the names of its columns."""
    return list(csv.DictReader(io.StringIO(output, newline="")))


def rows(output: str) -> list[list[str]]:
    """The same without its header, for a report in which columns share a name."""
    return list(csv.reader(io.StringIO(output, newline="")))[1:]


def amounts_of(text: str) -> dict[str, Decimal]:
    """The amounts in a field such as "1.50 USD, -3.00 VTI" of a CSV report made with `exactly`.

    What has no asset is under an empty name, also a 0 that stands for nothing of anything.
    """
    found: dict[str, Decimal] = {}
    position = 0
    while position < len(text):
        amount = _AMOUNT_RE.match(text, position)
        if not amount:
            raise DomainValidationError(f"The app can't read an amount in the books: {text}")
        found[amount[2] or amount[3] or ""] = Decimal(amount[1])
        position = amount.end()
    return found


def priced(output: str) -> list[tuple[str, str, str]]:
    """What `hledger prices` lists: for each price its day, the asset, and what it's given in."""
    found = map(_PRICE_LINE_RE.fullmatch, output.splitlines())
    return [(m[1], m[2] or m[3], m[4] or m[5]) for m in found if m]


def exactly(symbols: Iterable[str], *, places: int = EXACT_PLACES) -> list[str]:
    """Options that keep a CSV report from rounding amounts of these assets to how they're shown.

    18 decimals are what a token on a blockchain has. hledger rounds anything smaller.
    """
    number = f"1.{'0' * places}"
    return [part for symbol in symbols for part in ("-c", f'{number} "{symbol}"')]


def exact_name(name: str) -> str:
    """A pattern for a query that only this account or asset fits, capitals aside."""
    return f"^{_escaped(name)}$"


def any_name(names: Iterable[str], above: Iterable[str] = ()) -> str:
    """A pattern for a query that fits these accounts, and those in `above` with all under them.

    It has no double quote, so it can stand between two. `any:` needs them around a term.
    """
    fitting = [*(f"{_escaped(name)}(:|$)" for name in above), *(f"{_escaped(n)}$" for n in names)]
    # Without any names this fits nothing, because no account is called an empty name.
    pattern = f"({'|'.join(fitting)})" if len(fitting) > 1 else (fitting or ["$"])[0]
    return f"^{pattern}".replace('"', ".")


def _escaped(name: str) -> str:
    return re.sub(r"([][\\^$.|?*+(){}])", r"\\\1", name)


def without_lot(name: str) -> str:
    """The account that hledger keeps a lot in, or the name itself if it isn't that of a lot."""
    return _LOT_RE.sub("", name)


def exact_account(name: str) -> str:
    """Like `exact_name`, for all postings of an account, those to its lots included."""
    return f"{exact_name(name).removesuffix('$')}(:[{{].*)?$"


def exact_accounts(names: Iterable[str]) -> str:
    """The same for several accounts."""
    # Without any names this fits nothing, because no account is called an empty name.
    return "|".join(map(exact_account, names)) or "^$"


def query_terms(text: str) -> list[str]:
    """Search text from a person, as arguments for a report."""
    terms = []
    for found in _QUERY_TERM_RE.finditer(text.replace("\n", " ")):
        if found["open"]:
            raise DomainValidationError("That search has a quote that isn't closed.")
        words = found["double"] or found["single"] or ""
        if term := found["prefix"] + words + found["rest"]:
            terms.append(term)
    if any(term[0] in "-@" for term in terms):
        raise DomainValidationError(
            "A search can't contain options: no word may start with - or @."
        )
    if "\0" in text:
        raise DomainValidationError("A search can't contain a null character.")
    return terms
