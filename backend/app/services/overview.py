"""What every account holds and what it's worth. All amounts come from hledger."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ..books import Books, exactly, priced, table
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
    TotalOut,
)
from .connections import KeptAccount
from .errors import DomainValidationError, NotFoundError
from .unmoved import read_unmoved, unmoved_command

OWNED = "^(Assets|Liabilities):"
# Where the difference goes when someone says what an account holds.
UNEXPLAINED = "Equity:Unexplained changes"
# Holds one of each asset, only in what hledger is told besides the books, to learn its price.
_ONE_OF = "One of each asset"
# How hledger names the group of accounts without the tag, and the group of all accounts.
_NO_BANK = "-"
_EVERYTHING = "..."

Tags = Mapping[str, str]
# What the banks last said about each account they keep, by what its `synced:` tag says.
BanksSaid = Mapping[str, KeptAccount]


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
    def is_owed_as_positive(self) -> bool:
        """Whether its bank gives what's owed as a positive number."""
        return "owed" in self.tags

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
    def order(self) -> tuple[bool, str, str, str, str]:
        """By bank, with those without one last, and then by name."""
        bank = self.bank or ""
        return (self.bank is None, bank.casefold(), bank, self.name.casefold(), self.id)


def identities(names: Iterable[str], declared: Mapping[str, Tags]) -> dict[str, Identity]:
    """The accounts in the order the app lists them.

    As in hledger, an account has the tags of the ones above it, unless it says otherwise.
    """
    found = []
    for name in names:
        parts = name.split(":")
        tags: dict[str, str] = {}
        for depth in range(1, len(parts) + 1):
            tags |= declared.get(":".join(parts[:depth]), {})
        found.append(Identity(name, tags))
    return {identity.id: identity for identity in sorted(found, key=lambda i: i.order)}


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
            raise NotFoundError("There's no such account.")
        return found


def read_overview(books: Books, said: BanksSaid) -> Overview:
    """Everything the list and the account pages show, as of today."""
    reports = _Reports(books, said)
    listed = [reports.account(account) for account in reports.accounts.values()]
    active = [account for account in listed if account.closed is None]

    banks: defaultdict[str | None, list[HoldingOut]] = defaultdict(list)
    shares: defaultdict[str, list[AssetShareOut]] = defaultdict(list)
    for account in active:
        banks[account.bank] += account.holdings
        for held in filter(_is_real, account.holdings):
            share = AssetShareOut(id=account.id, quantity=held.quantity, value=held.value)
            shares[held.asset].append(share)

    bank_values = reports.amounts("bank values")
    everything = reports.amounts("total value").get(_EVERYTHING)
    return Overview(
        book=BookOut(
            main=reports.main,
            assets=reports.assets({h.asset for a in listed for h in a.holdings if _is_real(h)}),
            banks=_banks(reports.accounts.values()),
            problem=None,
        ),
        accounts=AccountsOut(
            total=reports.total(everything, [h for account in active for h in account.holdings]),
            banks=[
                BankTotalOut(
                    bank=bank, total=reports.total(bank_values.get(bank or _NO_BANK), holdings)
                )
                for bank, holdings in banks.items()
            ],
            accounts=listed,
            assets=reports.asset_totals(shares),
        ),
        last_moved=reports.last_moved,
    )


class _Reports:
    """What hledger says about today, by account and asset."""

    def __init__(self, books: Books, banks_said: BanksSaid) -> None:
        self._declared = books.assets()
        self.main = main_asset(self._declared)
        symbols = books.names().assets
        accounts = books.accounts()
        # An account's own tag, because the accounts under it would have it as well.
        self._bank_says = {
            name: banks_said[tags["synced"]]
            for name, tags in accounts.items()
            if tags.get("synced") in banks_said
        }
        self._said = self._ask(books, symbols)
        self.accounts = identities(self._said["names"].splitlines(), accounts)
        self._known = set(symbols) | self._declared.keys()

        self._quantities: defaultdict[str, dict[str, Decimal]] = defaultdict(dict)
        self._values: dict[tuple[str, str], Decimal] = {}
        values = self.amounts("holding values")
        for name, quantity in self.amounts("holdings").items():
            if holding := self._holding(name):
                account, asset = holding
                self._quantities[account][asset] = quantity
                if name in values:
                    self._values[holding] = values[name]

        self.last_moved: dict[tuple[str, str], str] = {}
        for row in table(self._said["moves"]):
            # A virtual posting's account is in brackets.
            if holding := self._holding(row["account"].strip("()[]")):
                self.last_moved[holding] = max(row["date"], self.last_moved.get(holding, ""))

        for found in read_unmoved(self._said["unmoved"]):
            holding = found.account, found.asset
            self._quantities[found.account].setdefault(found.asset, Decimal(0))
            self.last_moved[holding] = max(found.day, self.last_moved.get(holding, ""))

        ones = self.amounts("prices")
        named = {symbol: f"{_ONE_OF}:{number}" for number, symbol in enumerate(symbols)}
        self._prices = {
            symbol: plain(ones[name])
            for symbol, name in named.items()
            if symbol != self.main and name in ones
        }
        days = _price_days(priced(self._said["price list"]), self.main) if self.main else {}
        self._price_days = {asset: day for asset, day in days.items() if asset in self._prices}
        self._account_values = self.amounts("account values")

    def _ask(self, books: Books, symbols: Sequence[str]) -> dict[str, str]:
        today = date.today()
        tomorrow = str(today + timedelta(days=1))
        until = ["-e", tomorrow]
        active = [OWNED, "not:tag:^closed$", *until]
        balance = ["balance", "-E", "-N", "-O", "csv", "--layout", "bare", *exactly(symbols)]
        by_holding = [*balance, "--pivot", "acct:cur", OWNED, *until]
        by_asset = [*balance, "--pivot", "cur", *active]
        commands = {
            "names": ["accounts", OWNED],
            "moves": ["register", "-E", "-O", "csv", "--pivot", "acct:cur", OWNED, *until],
            "unmoved": unmoved_command(OWNED, *until),
            "price list": ["prices", f"date:..{tomorrow}"],
            "holdings": by_holding,
            "assets": by_asset,
        }
        if self.main is not None:
            worth = {
                "holding values": by_holding,
                "asset values": by_asset,
                "account values": [*balance, OWNED, *until],
                "bank values": [*balance, "--pivot", "bank", *active],
                "total value": [*balance, "--depth", "0", *active],
                "prices": [*balance, f"^{_ONE_OF}:", *until],
            }
            commands |= {name: [*c, f"--value=end,{self.main}"] for name, c in worth.items()}
        for day in {account.day for account in self._bank_says.values()} - {str(today)}:
            end = str(date.fromisoformat(day) + timedelta(days=1))
            commands[f"had on {day}"] = [*balance, "--flat", OWNED, "-e", end]
        one_of_each = [f'  {_ONE_OF}:{number}  1 "{s}"' for number, s in enumerate(symbols)]
        also = "\n".join([f"{today} {_ONE_OF}", *one_of_each, f"  {_ONE_OF}", ""])
        answers = books.outputs(*commands.values(), also=also)
        return dict(zip(commands, answers, strict=True))

    def amounts(self, report: str) -> dict[str, Decimal]:
        """The amounts of a report. Of values, only what could be given in the main asset."""
        is_valued = report not in ("holdings", "assets")
        return {
            row["account"]: Decimal(row["balance"])
            for row in table(self._said.get(report, ""))
            if not is_valued or row["commodity"] in (self.main, "")
        }

    def _holding(self, name: str) -> tuple[str, str] | None:
        """The account and the asset in a name such as Assets:Fidelity:VTI."""
        end = len(name)
        while (end := name.rfind(":", 0, end)) > 0:
            account, asset = name[:end], name[end + 1 :]
            if account in self.accounts and asset in self._known:
                return account, asset
        return None  # an amount without an asset, such as a plain 0

    def _by_name(self, symbol: str) -> tuple[bool, str, str]:
        """The main asset first, and then by the name people see."""
        name = self._declared.get(symbol, {}).get("name") or symbol
        return symbol != self.main, name.casefold(), symbol

    def total(self, value: Decimal | None, holdings: Iterable[HoldingOut]) -> TotalOut:
        real = list(filter(_is_real, holdings))
        missing = sorted({h.asset for h in real if h.value is None}, key=self._by_name)
        nothing_valued = missing and all(holding.value is None for holding in real)
        return TotalOut(
            value=None if self.main is None or nothing_valued else plain(value or Decimal(0)),
            missing=missing,
        )

    def account(self, identity: Identity) -> AccountOut:
        quantities = self._quantities[identity.id]
        holdings = []
        for asset in sorted(quantities, key=self._by_name):
            value = self._values.get((identity.id, asset))
            if self.main is not None and not quantities[asset]:
                value = Decimal(0)  # nothing of it is worth nothing, also without a price
            holdings.append(
                HoldingOut(
                    asset=asset,
                    quantity=plain(quantities[asset]),
                    price=self._prices.get(asset),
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
            closed=identity.closed,
            updated=max(filter(None, days), default=None),
            total=self.total(self._account_values.get(identity.id), holdings),
            holdings=holdings,
            bank_says=self._bank_balance(identity),
        )

    def _bank_balance(self, identity: Identity) -> BankSaysOut | None:
        """What the bank says an account has, with its sign as in the books."""
        said = self._bank_says.get(identity.id)
        if said is None:
            return None
        balance = -said.balance if identity.is_owed_as_positive else said.balance
        found = [s for s in self._known if s.casefold() == said.asset.casefold()]
        asset = said.asset if said.asset in found or not found else found[0]
        # Something may have happened since the day that the bank speaks of.
        had = [self._quantities[identity.id].get(asset)]
        if (on_that_day := f"had on {said.day}") in self._said:
            rows = table(self._said[on_that_day])
            same = (r for r in rows if (r["account"], r["commodity"]) == (identity.id, asset))
            had.append(sum((Decimal(row["balance"]) for row in same), Decimal(0)))
        return BankSaysOut(
            balance=AmountOut(asset=asset, quantity=plain(balance)),
            date=said.day,
            differs=identity.is_everyday
            and all((quantity or Decimal(0)) != balance for quantity in had),
        )

    def assets(self, held: Set[str]) -> list[AssetOut]:
        return [
            AssetOut(
                symbol=symbol,
                name=self._declared.get(symbol, {}).get("name") or None,
                price=self._prices.get(symbol),
                price_date=self._price_days.get(symbol),
                held=symbol in held,
            )
            for symbol in sorted(self._known, key=self._by_name)
        ]

    def asset_totals(self, shares: Mapping[str, list[AssetShareOut]]) -> list[AssetTotalOut]:
        """What's held of each asset: the most valuable first, those without a price last."""
        nothing = Decimal(0)
        quantities, values = self.amounts("assets"), self.amounts("asset values")
        valued = {asset for asset in shares if asset in (self.main, *self._prices)}
        ordered = sorted(shares, key=self._by_name)
        ordered.sort(key=lambda asset: values.get(asset, nothing), reverse=True)
        ordered.sort(key=lambda asset: asset not in valued)
        return [
            AssetTotalOut(
                asset=asset,
                quantity=plain(quantities.get(asset, nothing)),
                price=self._prices.get(asset),
                price_date=self._price_days.get(asset),
                value=plain(values.get(asset, nothing)) if asset in valued else None,
                accounts=shares[asset],
            )
            for asset in ordered
        ]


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
