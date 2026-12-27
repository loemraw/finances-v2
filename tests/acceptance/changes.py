"""Works out from the files themselves what a change came to, to compare with the app's answer.

This doesn't ask hledger, so it also notices when a report is the wrong one for the question. It
reads what these tests and the app write, which is only a part of what hledger can read.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from .budgets import Value, counted, value
from .driver import Amounts, App, Folder, number, optional

MAIN = "USD"
NOTHING = Decimal(0)
# What hledger knows as accounts for exchanges. They aren't a reason: the two amounts in them say
# what was paid for what.
EXCHANGE = re.compile("Equity:(Conversion|Trading)$")
OPENING = "Equity:Opening balances"

_AMOUNT = r"(-?[\d,]*\.?\d+) ([A-Za-z]+)"
_PART_RE = re.compile(
    rf"\s+(\S.*?)(?:\s\s+(?:{_AMOUNT})?(?: (@@?) {_AMOUNT})?(?:\s*= {_AMOUNT})?)?"
)


@dataclass(frozen=True)
class Part:
    """One amount in a transaction."""

    entry: str  # the transaction's id
    payee: str
    day: str
    account: str
    quantity: Decimal
    asset: str
    paid: tuple[Decimal, str] | None = None  # for all of it, with the same sign


def is_owned(account: str) -> bool:
    return account.startswith(("Assets:", "Liabilities:"))


class Journal:
    def __init__(self, files: dict[str, str]) -> None:
        self.parts: list[Part] = []
        self._prices: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(dict)
        for line in files["prices.journal"].splitlines():
            if line:
                _, day, asset, price, unit = line.split()
                self._prices[asset, unit][day] = _number(price)
        entries = [
            entry
            for name, text in files.items()
            if name.startswith("transactions/")
            for entry in re.split(r"\n\s*\n", text.strip())
            if entry
        ]
        for entry in sorted(entries, key=lambda text: text[:10]):
            self.parts += self._read(entry)
        self.accounts = sorted({p.account for p in self.parts if is_owned(p.account)})

    def _read(self, entry: str) -> list[Part]:
        header, *lines = entry.split("\n")
        said, _, comment = header.partition(";")
        found_id = re.search(r"\bid:([^,\s]+)", comment)
        payee = re.sub(r"^\S+ ([*!] )?", "", said).partition("|")[0].strip()
        blank = Part(
            found_id[1] if found_id else "", payee, header[:10], "", NOTHING, ""
        )

        parts: list[Part] = []
        rest: Part | None = None
        owing: Amounts = defaultdict(Decimal)
        for line in lines:
            text, _, note = line.partition(";")
            if not text.strip():
                continue
            match = _PART_RE.fullmatch(text.rstrip())
            assert match, f"{line!r} is more than these tests can read"
            account, many, asset, at, price, unit, holds, held = match.groups()
            own_day = re.search(r"\bdate:(\S+)", note)
            day = own_day[1] if own_day else blank.day
            part = replace(blank, account=account, day=day)
            if holds:
                now = self.held([account], part.day).get(held, NOTHING)
                part = replace(part, quantity=_number(holds) - now, asset=held)
            elif many:
                quantity = _number(many)
                part = replace(part, quantity=quantity, asset=asset)
                if at:
                    each = _number(price)
                    paid = each.copy_sign(quantity) if at == "@@" else quantity * each
                    part = replace(part, paid=(paid, unit))
            else:
                rest = part
                continue
            if account[0] == "(":
                part = replace(part, account=account[1:-1])
            else:
                amount, unit = part.paid or (part.quantity, part.asset)
                owing[unit] += amount
            parts.append(part)
        if rest:
            parts += [replace(rest, quantity=-q, asset=a) for a, q in owing.items()]
        return [part for part in _exchanged(parts) if part.quantity]

    def price(self, asset: str, day: str) -> Decimal | None:
        """The last one until the end of a day. It may be in something with a price itself."""
        if asset == MAIN:
            return Decimal(1)
        for (what, unit), known in self._prices.items():
            days = [found for found in known if found <= day]
            if what != asset or not days:
                continue
            if (of_unit := self.price(unit, day)) is not None:
                return known[max(days)] * of_unit
        return None

    def held(self, accounts: Collection[str], day: str) -> Amounts:
        """What these accounts held at the end of a day, without what's all gone."""
        found: Amounts = defaultdict(Decimal)
        for part in self.parts:
            if part.account in accounts and part.day <= day:
                found[part.asset] += part.quantity
        return {asset: quantity for asset, quantity in found.items() if quantity}

    def worth(self, accounts: Collection[str], day: str) -> Value:
        held = self.held(accounts, day)
        prices = {asset: self.price(asset, day) for asset in held}
        missing = sorted(asset for asset, price in prices.items() if price is None)
        if held and len(missing) == len(held):
            return None, missing
        return sum((q * (prices[a] or 0) for a, q in held.items()), NOTHING), missing

    def spent(self, part: Part) -> Decimal:
        """What was paid for it, or otherwise what it was worth that day."""
        quantity, asset = part.paid or (part.quantity, part.asset)
        return quantity * (self.price(asset, part.day) or 0)

    def within(self, start: str, end: str) -> list[Part]:
        """What happened after one day until the end of another."""
        return [part for part in self.parts if start < part.day <= end]

    def others(self, accounts: Collection[str], start: str, end: str) -> list[Part]:
        """The other side of what happened in these accounts."""
        touched = {part.entry for part in self.parts if part.account in accounts}
        return [
            part
            for part in self.within(start, end)
            if part.account not in accounts and part.entry in touched
        ]

    def money(self, accounts: Collection[str], start: str, end: str) -> Amounts:
        """What each place did to these accounts."""
        found: Amounts = defaultdict(Decimal)
        for part in self.others(accounts, start, end):
            found[part.account] -= self.spent(part)
        return {place: effect for place, effect in found.items() if effect}

    def split(self, accounts: Collection[str], start: str, end: str) -> list[str]:
        """Payees of what had something come from one place and go to another, besides these."""
        found: dict[tuple[str, str], Amounts] = {}
        for part in self.others(accounts, start, end):
            places = found.setdefault((part.entry, part.payee), defaultdict(Decimal))
            places[part.account] += self.spent(part)
        both = [
            payee
            for (_, payee), places in found.items()
            if min(places.values()) < 0 < max(places.values())
        ]
        return sorted(set(both))

    def by_prices(self, accounts: Collection[str], start: str, end: str) -> Amounts:
        """For each asset, what it's worth more than before and than what was paid since."""
        found: Amounts = defaultdict(Decimal)
        for day, sign in ((start, -1), (end, 1)):
            for asset, quantity in self.held(accounts, day).items():
                found[asset] += sign * quantity * (self.price(asset, day) or 0)
        for part in self.within(start, end):
            if part.account in accounts:
                found[part.asset] -= self.spent(part)
        return {asset: effect for asset, effect in found.items() if effect}


def _exchanged(parts: list[Part]) -> list[Part]:
    """50 EUR for 59 USD through equity says the same as 50 EUR @@ 59 USD."""
    through = [part for part in parts if EXCHANGE.match(part.account)]
    if not through:
        return parts
    bought, paid = through
    return [
        replace(part, paid=(paid.quantity, paid.asset))
        if (part.quantity, part.asset) == (-bought.quantity, bought.asset)
        else part
        for part in parts
        if part not in through
    ]


def _number(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def day_after(day: str, count: int = 1) -> str:
    return (date.fromisoformat(day) + timedelta(days=count)).isoformat()


def ask(app: App, start: str, end: str, account: str | None = None) -> dict[str, Any]:
    params = {"from": start, "to": end} | ({"account": account} if account else {})
    change: dict[str, Any] = app.get("/api/changes", **params)
    assert (change["from"], change["to"], change["account"]) == (start, end, account)
    return change


def explained(
    app: App,
    start: str,
    end: str,
    account: str | None = None,
    *,
    balanced: bool = True,
    queries: bool = True,
    left_out: Collection[str] = (),
) -> dict[str, Any]:
    """The answer about a change, after checking all of it with the files.

    `balanced` is for books in which each transaction comes to exactly nothing within the days.
    `left_out` is what the net worth doesn't count.
    """
    change = ask(app, start, end, account)
    journal = read_files(app)
    own = [name for name in journal.accounts if name not in left_out]
    accounts = [account] if account else own
    where = f"{account or 'net worth'} from {start} to {end}"

    # What it was and is.
    before, after = (journal.worth(accounts, day) for day in (start, end))
    assert (value(change["start"]), value(change["end"])) == (before, after), where
    difference = (after[0] or NOTHING) - (before[0] or NOTHING)
    assert (optional(change["change"]["value"]) or NOTHING) == difference, where
    assert sorted(change["change"]["missing"]) == sorted({*before[1], *after[1]}), where

    # The promise: money and prices are all of it, to the last digit.
    money, prices = (number(change[part]["total"]) for part in ("money", "prices"))
    rest = optional(change["not_explained"])
    assert rest != 0, where
    assert money + prices + (rest or NOTHING) == difference, where
    if not balanced:
        return change
    assert rest is None, f"{where}: {rest}"

    reasons = change["money"]["reasons"]
    effects = effects_of(reasons, "account")
    assert _some(effects) == journal.money(accounts, start, end), where
    assert sum(effects.values(), NOTHING) == money, where
    sizes = [abs(effect) for effect in effects.values()]
    assert sizes == sorted(sizes, reverse=True), where
    for reason in reasons:
        assert reason["kind"] == kind_of(reason["account"]), reason
        if queries:
            _check_query(app, journal, accounts, start, end, reason)

    split = change["money"]["split"]
    assert sorted(split) == (journal.split(accounts, start, end) if account else [])

    # Here, what did nothing isn't listed.
    effects = effects_of(change["prices"]["reasons"], "asset")
    assert effects == journal.by_prices(accounts, start, end), where
    assert sum(effects.values(), NOTHING) == prices, where
    held = journal.held(accounts, end)
    for reason in change["prices"]["reasons"]:
        asset = reason["asset"]
        assert number(reason["quantity"]) == held.get(asset, NOTHING), where
        old, new = (journal.price(asset, day) for day in (start, end))
        assert optional(reason["from_price"]) == old, f"{asset}, {where}"
        assert optional(reason["to_price"]) == new, f"{asset}, {where}"
        assert reason["is_first"] is (old is None and new is not None), where
    return change


def effects_of(reasons: Iterable[dict[str, Any]], named: str) -> Amounts:
    """What each did, in the order of the answer."""
    found = [(reason[named], number(reason["effect"])) for reason in reasons]
    assert len(dict(found)) == len(found), "something is listed twice"
    return dict(found)


def _some(effects: Amounts) -> Amounts:
    return {name: effect for name, effect in effects.items() if effect}


def kind_of(account: str) -> str:
    root = account.partition(":")[0]
    kinds = {"Income": "income", "Expenses": "spending", "Equity": "unexplained"}
    return "added" if account == OPENING else kinds.get(root, "account")


def _check_query(
    app: App,
    journal: Journal,
    accounts: Collection[str],
    start: str,
    end: str,
    reason: dict[str, Any],
) -> None:
    """Transactions finds exactly the ones behind it, and which part of each it was."""
    behind = {
        part.entry
        for part in journal.others(accounts, start, end)
        if part.account == reason["account"]
    }
    page = app.transactions(q=reason["query"], limit=1000)
    assert {found["id"] for found in page["transactions"]} == behind, reason
    assert reason["count"] == len(behind), reason
    assert counted(app, reason["query"]) == number(reason["effect"]), reason


def read_files(app: App) -> Journal:
    """The books as they are, once the app has given every transaction its id."""
    journal = Journal(app.books.files())
    assert all(part.entry for part in journal.parts), "a transaction has no id"
    return journal


def commit(books: Folder, day: str, time: str) -> None:
    """Record the files by hand, as if it were this time where the server is."""
    at = datetime.fromisoformat(f"{day}T{time}").replace(
        tzinfo=ZoneInfo(books.time_zone)
    )
    dates = {"GIT_AUTHOR_DATE": at.isoformat(), "GIT_COMMITTER_DATE": at.isoformat()}
    who = ["-c", "user.name=Sam", "-c", "user.email=sam@localhost"]
    options = ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
    for command in (["init", "--quiet"], ["add", "."], ["commit", "-qm", "By hand"]):
        subprocess.run(
            ["git", "-C", str(books.path), *who, *options, *command],
            env={**os.environ, **dates},
            check=True,
        )
