"""What every account holds and what it's worth.

hledger says how much there is of each asset, and what one of it is worth.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext

from ..books import EXACT_PLACES, Books, Draft, amounts_of, exactly, priced, table, without_lot
from ..money import plain
from ..schemas import (
    AccountOut,
    AccountsOut,
    AmountOut,
    AssetOut,
    AssetShareOut,
    AssetTotalOut,
    BankSaysOut,
    BankTotalOut,
    BookOut,
    HoldingOut,
    Kind,
    ProblemOut,
    TotalOut,
)
from .connections import KeptAccount, Problem
from .errors import DomainValidationError, NotFoundError
from .unmoved import read_unmoved, unmoved_command

OWNED = "^(Assets|Liabilities):"
_CATEGORY_RE = re.compile("(Income|Expenses):", re.IGNORECASE)  # like hledger's queries
# Where the difference goes when someone says what an account holds.
UNEXPLAINED = "Equity:Unexplained changes"
# Holds one of each asset, only in what hledger is told besides the books, to learn its price.
_ONE_OF = "One of each asset"
# Enough to multiply and add up the largest amounts without rounding.
_DIGITS = 100
# A price that hledger turned around, such as 1/3, takes more decimals than what it's used for.
_PRICE_PLACES = 40

# Someone may have the page open from before that.
NO_ACCOUNT = "There's no such account. It may have been renamed."

Tags = Mapping[str, str]


@dataclass(frozen=True)
class BankSaid:
    """What a bank last said about an account, and what's wrong with the connection to it."""

    account: KeptAccount
    problem: Problem | None


# By what the `synced:` tag of each account says.
BanksSaid = Mapping[str, BankSaid]
ASKS_OWED = Problem(
    message="The bank gives a positive balance here. Its balance waits until you say whether "
    "that's what you owe."
)
OWED_KINDS = (Kind.CREDIT_CARD, Kind.LOAN)


def titled(name: str, bank: str | None) -> str:
    return f"{name} at {bank}" if bank else name


@dataclass(frozen=True)
class Identity:
    """What accounts.journal says about an account."""

    id: str
    tags: Tags

    @property
    def bank(self) -> str | None:
        return self.tags.get("bank") or None

    @property
    def last4(self) -> str | None:
        return self.tags.get("last4") or None

    @property
    def kind(self) -> Kind:
        kind = self.tags.get("kind", "")
        return Kind(kind) if kind in Kind else Kind.OTHER

    @property
    def is_everyday(self) -> bool:
        return "everyday" in self.tags

    @property
    def is_unopened(self) -> bool:
        """Whether its opening balance is still to come, from the first sync that works."""
        return "unopened" in self.tags

    @property
    def owed(self) -> bool | None:
        """Whether its bank gives what's owed as a positive number. None if nobody has said."""
        said = self.tags.get("owed")
        return None if said is None or self.kind not in OWED_KINDS else said != "no"

    def asks_owed(self, balance: Decimal | None, *, is_signed: bool) -> bool:
        """Whether someone has to say so before the bank's balance means anything."""
        if is_signed or self.kind not in OWED_KINDS or self.owed is not None:
            return False
        return balance is not None and balance > 0

    def has(self, balance: Decimal, *, is_signed: bool) -> Decimal:
        """What the bank says it has, with the sign as in the books."""
        return -balance if self.owed and not is_signed else balance

    def problem_at(self, said: KeptAccount) -> Problem | None:
        """What keeps it from being as its bank has it."""
        asks_owed = self.asks_owed(said.balance, is_signed=said.is_signed)
        return said.problem or (ASKS_OWED if asks_owed else None)

    @property
    def closed(self) -> str | None:
        return self.tags.get("closed")

    @property
    def has_bank_in_id(self) -> bool:
        """Whether the bank is a level of the account's name, as in Assets:Ally:Checking."""
        parts = self.id.split(":")
        return len(parts) > 2 and parts[1] == self.bank

    @property
    def name(self) -> str:
        """Without the root and the bank."""
        return self.id.split(":", 2 if self.has_bank_in_id else 1)[-1]

    @property
    def title(self) -> str:
        return titled(self.name, self.bank)

    @property
    def order(self) -> tuple[bool, str, str, str, str]:
        """By bank, with those without one last, and then by name."""
        bank = self.bank or ""
        return (self.bank is None, bank.casefold(), bank, self.name.casefold(), self.id)


def identities(names: Iterable[str], declared: Mapping[str, Tags]) -> dict[str, Identity]:
    """The accounts in the order the app lists them.

    As in hledger, an account has the tags of the ones above it, unless it says otherwise.
    """
    found = []
    for name in dict.fromkeys(map(without_lot, names)):
        parts = name.split(":")
        tags: dict[str, str] = {}
        for depth in range(1, len(parts) + 1):
            tags |= declared.get(":".join(parts[:depth]), {})
        found.append(Identity(name, tags))
    return {identity.id: identity for identity in sorted(found, key=lambda i: i.order)}


def is_owned(name: str) -> bool:
    """Whether an account counts as the person's own. Like hledger's queries, whatever capitals."""
    return re.match(OWNED, name, re.IGNORECASE) is not None


def is_category(name: str) -> bool:
    return _CATEGORY_RE.match(name) is not None


def and_above(name: str) -> Iterator[str]:
    """The account and those above it, from the closest one on."""
    while name:
        yield name
        name = name.rpartition(":")[0]


def categories(names: Iterable[str]) -> set[str]:
    """The categories of the books, with those that are only a level of others."""
    return {level for name in names for level in and_above(name) if is_category(level)}


def shown_under(account: Identity, known: Set[str]) -> str | None:
    """The category that the budget shows an account under, or None for a line of its own."""
    category = account.tags.get("budget")
    return category if category in known and not account.is_everyday else None


def main_asset(assets: Mapping[str, Tags]) -> str | None:
    return next((symbol for symbol, tags in assets.items() if "main" in tags), None)


@dataclass(frozen=True)
class Overview:
    book: BookOut
    accounts: AccountsOut
    # When each asset last moved in an account.
    last_moved: Mapping[tuple[str, str], str]

    def account(self, account_id: str) -> AccountOut:
        found = next((a for a in self.accounts.accounts if a.id == account_id), None)
        if found is None:
            raise NotFoundError(NO_ACCOUNT)
        return found


def read_overview(books: Books, said: BanksSaid) -> Overview:
    """Everything the list and the account pages show, as of today."""
    accounts, assets = books.accounts(), books.assets()
    asked = _Questions(books.names().assets, main_asset(assets), _bank_says(accounts, said))
    try:
        answers = books.outputs(*asked.commands.values(), also=asked.also)
        return _overview(asked, answers, accounts, assets)
    except DomainValidationError as exc:
        # In the same words as the notice about it, so that a page needs to show only one.
        raise DomainValidationError(books.problem() or str(exc)) from exc


def foresee[T](draft: Draft, answer: Callable[[Overview], T], said: BanksSaid) -> Callable[[], T]:
    """The answer to a save, from what `read_overview` will say once the draft is saved.

    It's worked out before anything is written. A problem with it refuses the save, and once
    that's done nothing can fail any more.
    """
    accounts, assets = draft.accounts(), draft.assets()
    asked = _Questions(draft.symbols(), main_asset(assets), _bank_says(accounts, said))
    found: list[T] = []

    def read(answers: list[str]) -> None:
        overview = _overview(asked, answers, accounts, assets)
        found.append(answer(overview))

    draft.foresee(*asked.commands.values(), read=read, also=asked.also)
    return lambda: found[0]


def _bank_says(accounts: Mapping[str, Tags], said: BanksSaid) -> dict[str, BankSaid]:
    """What its bank says about each account, by the account's own tag, not one from above it."""
    return {
        name: said[tags["synced"]] for name, tags in accounts.items() if tags.get("synced") in said
    }


def quantities_command(symbols: Iterable[str], day: date | None = None) -> list[str]:
    """What to ask hledger about how much every account holds: at the end of a day, or of all."""
    exact = ["-E", "-O", "csv", *exactly(symbols)]
    until = ["-e", str(day + timedelta(days=1))] if day else []
    return ["balance", "-N", "--layout", "bare", *exact, OWNED, *until]


def read_quantities(answer: str) -> dict[str, dict[str, Decimal]]:
    """How much of each asset every account holds, its lots included."""
    found: defaultdict[str, dict[str, Decimal]] = defaultdict(dict)
    with localcontext(prec=_DIGITS):
        for row in table(answer):
            account, asset, held = row["account"], row["commodity"], Decimal(row["balance"])
            if asset:
                quantities = found[without_lot(account)]
                quantities[asset] = quantities.get(asset, Decimal(0)) + held
            elif held:
                raise DomainValidationError(
                    f"{account} holds {plain(held)} of something without a name. Add what it is, "
                    "such as USD, to the amounts in the books that have only a number."
                )
    return found


def _overview(
    asked: _Questions,
    answers: Sequence[str],
    accounts: Mapping[str, Tags],
    assets: Mapping[str, Tags],
) -> Overview:
    with localcontext(prec=_DIGITS):
        reports = _Reports(asked, answers, accounts, assets)
        listed = [reports.account(account) for account in reports.accounts.values()]
        active = [account for account in listed if account.closed is None]

        banks: defaultdict[str | None, list[HoldingOut]] = defaultdict(list)
        shares: defaultdict[str, list[AssetShareOut]] = defaultdict(list)
        for account in active:
            banks[account.bank] += account.holdings
            for held in filter(_is_real, account.holdings):
                share = AssetShareOut(id=account.id, quantity=held.quantity, value=held.value)
                shares[held.asset].append(share)

        return Overview(
            book=BookOut(
                main=reports.main,
                assets=reports.assets({h.asset for a in listed for h in a.holdings if _is_real(h)}),
                banks=_banks(reports.accounts.values()),
                problem=None,
            ),
            # All of these add up the same values, so they can't disagree.
            accounts=AccountsOut(
                total=reports.total(h for account in active for h in account.holdings),
                banks=[
                    BankTotalOut(bank=bank, total=reports.total(holdings))
                    for bank, holdings in banks.items()
                ],
                accounts=listed,
                assets=reports.asset_totals(shares),
            ),
            last_moved=reports.last_moved,
        )


class _Questions:
    """What to ask hledger about these assets, as of today."""

    def __init__(
        self, symbols: Sequence[str], main: str | None, bank_says: Mapping[str, BankSaid]
    ) -> None:
        self.symbols = symbols
        self.main = main
        self.bank_says = bank_says
        self.bank_days = {said.account.day for said in bank_says.values() if said.account.day}
        today = date.today()
        tomorrow = str(today + timedelta(days=1))
        until = ["-e", tomorrow]
        exact = ["-E", "-O", "csv", *exactly(symbols)]
        # None of these uses `--pivot cur`: what one posting has of several assets stays together
        # there. And a query by tag would find transactions with that tag as well.
        self.commands = {
            "names": ["accounts"],
            "moves": ["register", *exact, OWNED, *until],
            "unmoved": unmoved_command(OWNED, *until),
            "price list": ["prices", f"date:..{tomorrow}"],
            "holdings": quantities_command(symbols, today),
        }
        for day in self.bank_days:
            self.commands[_on(day)] = quantities_command(symbols, date.fromisoformat(day))
        if main is not None:
            as_table = ["-E", "-N", "-O", "csv", "--layout", "bare"]
            worth = [f"--value=end,{main}", *exactly([main], places=_PRICE_PLACES)]
            self.commands["prices"] = ["balance", *as_table, f"^{_ONE_OF}:", *until, *worth]
        one_of_each = [f'  {_ONE_OF}:{number}  1 "{s}"' for number, s in enumerate(symbols)]
        self.also = "\n".join([f"{today} {_ONE_OF}", *one_of_each, f"  {_ONE_OF}", ""])


def _on(day: str) -> str:
    return f"holdings on {day}"


class _Reports:
    """What hledger answered, by account and asset."""

    def __init__(
        self,
        asked: _Questions,
        answers: Sequence[str],
        accounts: Mapping[str, Tags],
        assets: Mapping[str, Tags],
    ) -> None:
        self._declared = assets
        self.main = asked.main
        symbols = asked.symbols
        said = dict(zip(asked.commands, answers, strict=True))
        names = said["names"].splitlines()
        self.accounts = identities(filter(is_owned, names), accounts)
        self._categories = categories(names)
        self._known = {*symbols, *assets}

        self._quantities: defaultdict[str, dict[str, Decimal]] = defaultdict(dict)
        self.last_moved: dict[tuple[str, str], str] = {}
        for row in table(said["moves"]):
            account = row["account"]
            if account[0] in "([":  # a virtual posting
                account = account[1:-1]
            for asset in amounts_of(row["amount"]):
                self._saw(without_lot(account), asset, row["date"])
        for found in read_unmoved(said["unmoved"]):
            self._saw(found.account, found.asset, found.day)

        for account, quantities in read_quantities(said["holdings"]).items():
            self._quantities[account] |= quantities

        self._bank_says = asked.bank_says
        self._had_on = {day: read_quantities(said[_on(day)]) for day in asked.bank_days}

        self._prices = {
            symbols[int(row["account"].rpartition(":")[2])]: Decimal(row["balance"])
            for row in table(said.get("prices", ""))
            # hledger gives nothing at all as a 0 without an asset.
            if row["commodity"] in (self.main, "")
        }
        days = _price_days(priced(said["price list"]), self.main) if self.main else {}
        self._price_days = {asset: day for asset, day in days.items() if asset in self._prices}

    def _saw(self, account: str, asset: str, day: str) -> None:
        if asset:  # there's none in a plain 0
            self._quantities[account].setdefault(asset, Decimal(0))
            self.last_moved[account, asset] = max(day, self.last_moved.get((account, asset), ""))

    def _by_name(self, symbol: str) -> tuple[bool, str, str]:
        """The main asset first, and then by the name people see."""
        name = self._declared.get(symbol, {}).get("name") or symbol
        return symbol != self.main, name.casefold(), symbol

    def _price(self, asset: str) -> str | None:
        price = None if asset == self.main else self._prices.get(asset)
        return None if price is None else plain(_rounded(price))

    def _value(self, asset: str, quantity: Decimal) -> Decimal | None:
        """What hledger's `--value` gives: so many times what it says one is worth."""
        if self.main is None:
            return None
        if not quantity:
            return Decimal(0)  # nothing of it is worth nothing, also without a price
        price = Decimal(1) if asset == self.main else self._prices.get(asset)
        return None if price is None else _rounded(quantity * price)

    def total(self, holdings: Iterable[HoldingOut]) -> TotalOut:
        real = list(filter(_is_real, holdings))
        missing = sorted({h.asset for h in real if h.value is None}, key=self._by_name)
        values = [Decimal(holding.value) for holding in real if holding.value is not None]
        nothing_valued = missing and not values
        return TotalOut(
            value=None if self.main is None or nothing_valued else plain(sum(values, Decimal(0))),
            missing=missing,
        )

    def account(self, identity: Identity) -> AccountOut:
        quantities = self._quantities[identity.id]
        holdings = []
        for asset in sorted(quantities, key=self._by_name):
            value = self._value(asset, quantities[asset])
            holdings.append(
                HoldingOut(
                    asset=asset,
                    quantity=plain(quantities[asset]),
                    price=self._price(asset),
                    price_date=self._price_days.get(asset),
                    value=None if value is None else plain(value),
                )
            )
        days = [self.last_moved.get((identity.id, holding.asset)) for holding in holdings]
        days += [holding.price_date for holding in filter(_is_real, holdings)]
        return AccountOut(
            id=identity.id,
            name=identity.name,
            bank=identity.bank,
            last4=identity.last4,
            kind=identity.kind,
            everyday=identity.is_everyday,
            budget_under=shown_under(identity, self._categories),
            closed=identity.closed,
            updated=max(filter(None, days), default=None),
            total=self.total(holdings),
            holdings=holdings,
            bank_says=self._bank_balance(identity),
            bank_problem=self._bank_problem(identity),
        )

    def _bank_problem(self, identity: Identity) -> ProblemOut | None:
        said = self._bank_says.get(identity.id)
        if said is None:
            return None
        problem = identity.problem_at(said.account)
        if problem is None and identity.is_unopened:
            problem = said.problem  # nothing else says why there's nothing in it
        return shown_problem(problem)

    def _bank_balance(self, identity: Identity) -> BankSaysOut | None:
        """What the bank says an account has, with its sign as in the books."""
        known = self._bank_says.get(identity.id)
        said = known.account if known else None
        if said is None or said.balance is None or said.day is None:
            return None
        balance = identity.has(said.balance, is_signed=said.is_signed)
        found = [s for s in self._known if s.casefold() == said.asset.casefold()]
        asset = said.asset if said.asset in found or not found else found[0]
        # Something may have happened since the day that the bank speaks of.
        had = [self._quantities[identity.id], self._had_on[said.day].get(identity.id, {})]
        return BankSaysOut(
            balance=AmountOut(asset=asset, quantity=plain(balance)),
            date=said.day,
            differs=identity.is_everyday
            and not identity.is_unopened
            and not identity.asks_owed(said.balance, is_signed=said.is_signed)
            and all(quantities.get(asset, 0) != balance for quantities in had),
        )

    def assets(self, held: Set[str]) -> list[AssetOut]:
        return [
            AssetOut(
                symbol=symbol,
                name=self._declared.get(symbol, {}).get("name") or None,
                price=self._price(symbol),
                price_date=self._price_days.get(symbol),
                held=symbol in held,
            )
            for symbol in sorted(self._known, key=self._by_name)
        ]

    def asset_totals(self, shares: Mapping[str, list[AssetShareOut]]) -> list[AssetTotalOut]:
        """What's held of each asset: the most valuable first, those without a price last."""
        totals = [
            AssetTotalOut(
                asset=asset,
                quantity=plain(sum((Decimal(s.quantity) for s in shares[asset]), Decimal(0))),
                price=self._price(asset),
                price_date=self._price_days.get(asset),
                value=None
                if any(share.value is None for share in shares[asset])
                else plain(sum((Decimal(s.value or 0) for s in shares[asset]), Decimal(0))),
                accounts=shares[asset],
            )
            for asset in sorted(shares, key=self._by_name)
        ]
        return sorted(totals, key=lambda t: (t.value is None, -Decimal(t.value or 0)))


def shown_problem(problem: Problem | None) -> ProblemOut | None:
    return ProblemOut(**problem.model_dump()) if problem else None


def _rounded(number: Decimal) -> Decimal:
    return number.quantize(Decimal(1).scaleb(-EXACT_PLACES))


def _is_real(holding: HoldingOut) -> bool:
    """Whether there's any of it. What's all gone needs no price."""
    return holding.quantity != "0"


def read_book(books: Books) -> BookOut:
    """The main asset, the assets and the banks, also of books that hledger can't read."""
    problem = books.problem()
    try:
        return read_overview(books, {}).book.model_copy(update={"problem": problem})
    except DomainValidationError as exc:
        # Someone may have broken them right after the first look.
        problem = books.problem() or str(exc)
    declared = books.assets()
    accounts = books.accounts()
    return BookOut(
        main=main_asset(declared),
        assets=[
            AssetOut(
                symbol=symbol,
                name=tags.get("name") or None,
                price=None,
                price_date=None,
                held=False,
            )
            for symbol, tags in declared.items()
        ],
        banks=_banks(identities(accounts, accounts).values()),
        problem=problem,
    )


def _banks(accounts: Iterable[Identity]) -> list[str]:
    return sorted({a.bank for a in accounts if a.bank}, key=lambda bank: (bank.casefold(), bank))


def _price_days(prices: Iterable[tuple[str, str, str]], main: str) -> dict[str, str]:
    """The newest day among the prices behind what each asset is worth in the main one.

    hledger says which prices there are but not which it uses, so this follows its rule: the
    fewest steps, first with prices as they're given and then also the other way around.
    """
    days: dict[tuple[str, str], str] = {}
    for day, asset, unit in prices:
        days[asset, unit] = max(day, days.get((asset, unit), ""))
    both_ways = {(unit, asset): day for (asset, unit), day in days.items()} | days
    return _days_to(main, both_ways) | _days_to(main, days)


def _days_to(main: str, days: Mapping[tuple[str, str], str]) -> dict[str, str]:
    priced_in: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
    for (asset, unit), day in days.items():
        priced_in[unit].append((asset, day))
    found = {main: ""}
    reached = [main]
    for unit in reached:  # grows while it's read, so the closest ones come first
        for asset, day in priced_in[unit]:
            if asset not in found:
                found[asset] = max(day, found[unit])
                reached.append(asset)
    del found[main]
    return found
