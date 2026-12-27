"""Made-up books for development: about a year that ends today, or none at all.

One transaction is still to come.

The same day always gives the same files.

    python -m app.services.seed --profile realistic
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from random import Random

from ..books import Books
from ..config import Settings, get_settings
from .errors import NotFoundError
from .overview import UNEXPLAINED

CHECKING = "Assets:Ally:Checking"
SAVINGS = "Assets:Ally:Savings"
OLD_CHECKING = "Assets:Wells Fargo:Checking"
CARD = "Liabilities:Chase:Sapphire"
BROKERAGE = "Assets:Fidelity:Brokerage"
RETIREMENT = "Assets:Fidelity:401k"
MORTGAGE = "Liabilities:Wells Fargo:Mortgage"
HOUSE = "Assets:House"
WALLET = "Assets:Ledger wallet"
WATCH = "Assets:Watch"
CASH = "Assets:Travel cash"
OPENING = "Equity:Opening balances"

_ACCOUNTS = f"""\
commodity 1,000.00 USD  ; main:, name:US Dollar
commodity 1,000.00 EUR  ; name:Euro
commodity 1,000.0000 VTI  ; name:Vanguard Total Market
commodity 1,000.0000 VXUS  ; name:Vanguard Total International
commodity 1,000.00000000 BTC  ; name:Bitcoin
commodity 1,000.0000 HOUSE  ; name:House
commodity 1,000.0000 WATCH  ; name:Grandpa's watch

account {CHECKING}  ; kind:checking, bank:Ally, last4:4821, everyday:
account {SAVINGS}  ; kind:savings, bank:Ally, last4:7730, everyday:
account {OLD_CHECKING}  ; kind:checking, bank:Wells Fargo, last4:0912, everyday:, closed:{{closed}}
account {CARD}  ; kind:credit_card, bank:Chase, last4:1187, everyday:
account {BROKERAGE}  ; kind:investments, bank:Fidelity, last4:3305
account {RETIREMENT}  ; kind:investments, bank:Fidelity
account {MORTGAGE}  ; kind:loan, bank:Wells Fargo, last4:6642, budget:Expenses:Home:Mortgage
account {HOUSE}  ; kind:other
account {WALLET}  ; kind:investments
account {WATCH}  ; kind:other
account {CASH}  ; kind:other, everyday:

account Income:Salary
account Income:Interest
account Expenses:Food:Coffee
account Expenses:Food:Groceries
account Expenses:Food:Restaurants
account Expenses:Fun:Subscriptions
account Expenses:Fun:Travel
account Expenses:Health:Pharmacy
account Expenses:Home:Mortgage:Interest
account Expenses:Home:Utilities
account Expenses:Shopping:Clothing
account Expenses:Shopping:Household
account Expenses:Taxes:Payroll
account Expenses:Transport:Gas
account Expenses:Transport:Rideshare
account {OPENING}
account {UNEXPLAINED}
"""


@dataclass(frozen=True)
class _Shop:
    name: str
    category: str
    lowest: int  # in cents
    highest: int
    chance: float  # of going there on a day


_SHOPS = [
    _Shop("Trader Joe's", "Expenses:Food:Groceries", 4000, 13000, 0.26),
    _Shop("Whole Foods", "Expenses:Food:Groceries", 2500, 11000, 0.12),
    _Shop("Blue Bottle", "Expenses:Food:Coffee", 500, 1400, 0.35),
    _Shop("Tartine", "Expenses:Food:Restaurants", 1800, 6000, 0.16),
    _Shop("Izakaya Rintaro", "Expenses:Food:Restaurants", 6000, 16000, 0.06),
    _Shop("Shell", "Expenses:Transport:Gas", 3500, 6200, 0.09),
    _Shop("Lyft", "Expenses:Transport:Rideshare", 1200, 4400, 0.10),
    _Shop("Amazon", "Expenses:Shopping:Household", 1200, 14000, 0.13),
    _Shop("Uniqlo", "Expenses:Shopping:Clothing", 3000, 15000, 0.03),
    _Shop("CVS", "Expenses:Health:Pharmacy", 800, 4500, 0.05),
    _Shop("United Airlines", "Expenses:Fun:Travel", 18000, 62000, 0.013),
]


@dataclass
class _Year:
    """The books as they're written, day by day."""

    today: date
    random: Random = field(default_factory=lambda: Random(7))
    transactions: list[tuple[date, str]] = field(default_factory=list)
    prices: list[str] = field(default_factory=list)
    price_of: dict[str, Decimal] = field(default_factory=dict)
    owed: Decimal = Decimal("398000.00")

    @property
    def start(self) -> date:
        return (self.today - timedelta(days=365)).replace(day=1)

    def cents(self, lowest: int, highest: int) -> Decimal:
        return Decimal(self.random.randint(lowest, highest)) / 100

    def add(self, day: date, payee: str, *postings: tuple[str, str], mark: str = "*") -> None:
        """Add a transaction. A posting without an amount takes the rest."""
        entry_id = f"{self.random.getrandbits(48):012x}"
        lines = [f"    {account}    {amount}".rstrip() for account, amount in postings]
        header = f"{day} {mark + ' ' if mark else ''}{payee}  ; id:{entry_id}"
        self.transactions.append((day, "\n".join([header, *lines])))

    def set_price(self, day: date, asset: str, price: Decimal) -> None:
        self.price_of[asset] = price
        self.prices.append(f"P {day} {asset} {price} USD")


def _write_year(today: date) -> dict[str, str]:
    """The text of each file."""
    year = _Year(today)
    start = year.start
    closed = start + timedelta(days=75)
    walks = {"VTI": (285.0, 0.008), "VXUS": (66.0, 0.007), "BTC": (84000.0, 0.022)}
    for number in range((today - start).days + 1):
        day = start + timedelta(days=number)
        for asset, (price, swing) in walks.items():
            moved = price * (1 + year.random.gauss(0.0005, swing))
            if number == 0 or asset == "BTC" or day.weekday() < 5:
                walks[asset] = (moved, swing)
                year.set_price(day, asset, Decimal(f"{moved:.2f}"))
        if number == 0:
            _open(year, day)
            continue
        _shop(year, day)
        _pay_bills(year, day)
        _invest(year, day)
        if day == closed - timedelta(days=3):
            year.add(
                day,
                "Move everything to Ally",
                (CHECKING, "1240.55 USD"),
                (OLD_CHECKING, "-1240.55 USD"),
            )
    _update(year)
    _refund(year)
    _plan(year)

    files: defaultdict[str, list[str]] = defaultdict(list)
    for day, text in sorted(year.transactions, key=lambda added: added[0]):
        files[f"transactions/{day.year}.journal"].append(f"{text}\n")
    written = {file: "\n".join(texts) for file, texts in files.items()}
    written["prices.journal"] = "\n".join([*sorted(year.prices, key=lambda line: line[:12]), ""])
    written["budget.journal"] = _targets(today)
    written["accounts.journal"] = _ACCOUNTS.format(closed=closed)
    return written


def _targets(today: date) -> str:
    """The monthly targets, as the app writes them. Clothing has one in this month only."""
    start = today - timedelta(days=270)
    following = today.replace(day=1) + timedelta(days=31)
    targets = {
        "Income:Salary": "-10380.00",
        "Expenses:Food": "1250.00",
        "Expenses:Fun": "250.00",
        "Expenses:Home:Mortgage": "2420.00",
        "Expenses:Transport": "320.00",
        BROKERAGE: "300.00",
    }
    rules = [
        f"~ monthly from {start:%Y-%m}\n    ({name})  {amount} USD\n"
        for name, amount in targets.items()
    ]
    rules.append(
        f"~ monthly from {today:%Y-%m} to {following:%Y-%m}  ; only-this-month:\n"
        "    (Expenses:Shopping:Clothing)  150.00 USD\n"
    )
    return "\n".join(rules)


def _open(year: _Year, day: date) -> None:
    year.set_price(day, "HOUSE", Decimal("512000.00"))
    year.set_price(day, "EUR", Decimal("1.08"))
    year.add(
        day,
        "Opening balances",
        (CHECKING, "6200.00 USD"),
        (SAVINGS, "18500.00 USD"),
        (OLD_CHECKING, "1240.55 USD"),
        (CARD, "-640.00 USD"),
        (BROKERAGE, "92.5 VTI"),
        (BROKERAGE, "140 VXUS"),
        (BROKERAGE, "310.00 USD"),
        (RETIREMENT, "205.25 VTI"),
        (WALLET, "0.21 BTC"),
        (HOUSE, "1 HOUSE"),
        (WATCH, "1 WATCH"),
        (CASH, "240.00 EUR"),
        (MORTGAGE, f"-{year.owed} USD"),
        (OPENING, ""),
    )


def _shop(year: _Year, day: date) -> None:
    for shop in _SHOPS:
        if year.random.random() >= shop.chance:
            continue
        cost = year.cents(shop.lowest, shop.highest)
        pays_with = CHECKING if shop.category.endswith("Coffee") else CARD
        mark = "!" if year.random.random() < 0.06 else "*"
        year.add(day, shop.name, (pays_with, f"-{cost} USD"), (shop.category, ""), mark=mark)
    if year.random.random() < 0.05:
        food, soap, socks = year.cents(3000, 9000), year.cents(800, 3000), year.cents(900, 2500)
        year.add(
            day,
            "Target",
            (CARD, f"-{food + soap + socks} USD"),
            ("Expenses:Food:Groceries", f"{food} USD"),
            ("Expenses:Shopping:Household", f"{soap} USD"),
            ("Expenses:Shopping:Clothing", f"{socks} USD"),
        )


def _pay_bills(year: _Year, day: date) -> None:
    if day.day in (1, 15):
        shares = (Decimal(600) / year.price_of["VTI"]).quantize(Decimal("0.0001"))
        year.add(
            day,
            "Acme payroll",
            (CHECKING, "3350.00 USD"),
            ("Expenses:Taxes:Payroll", "1240.00 USD"),
            (RETIREMENT, f"{shares} VTI @@ 600.00 USD"),
            ("Income:Salary", "-5190.00 USD"),
        )
    if day.day == 2:
        # The interest is spent. The rest of the payment makes the loan smaller.
        interest = (year.owed * Decimal("0.0525") / 12).quantize(Decimal("0.01"))
        principal = Decimal("2420.00") - interest
        year.owed -= principal
        year.add(
            day,
            "Wells Fargo mortgage",
            (CHECKING, "-2420.00 USD"),
            ("Expenses:Home:Mortgage:Interest", f"{interest} USD"),
            (MORTGAGE, f"{principal} USD"),
        )
    if day.day == 5:
        bill = year.cents(9000, 19000)
        year.add(day, "PG&E", (CARD, f"-{bill} USD"), ("Expenses:Home:Utilities", ""))
    if day.day == 8:
        year.add(day, "Netflix", (CARD, "-22.99 USD"), ("Expenses:Fun:Subscriptions", ""))
    if day.day == 20:
        year.add(day, "Chase card payment", (CHECKING, "-2400.00 USD"), (CARD, ""))
    if day.day == 28:
        interest = year.cents(5800, 6600)
        year.add(day, "Ally interest", (SAVINGS, f"{interest} USD"), ("Income:Interest", ""))


def _invest(year: _Year, day: date) -> None:
    if day.day == 16:
        year.add(day, "Transfer to Fidelity", (CHECKING, "-300.00 USD"), (BROKERAGE, ""))
    if day.day == 19:
        shares = (Decimal(300) / year.price_of["VTI"]).quantize(Decimal("0.0001"))
        year.add(
            day, "Buy VTI", (BROKERAGE, f"{shares} VTI @@ 300.00 USD"), (BROKERAGE, "-300.00 USD")
        )


def _update(year: _Year) -> None:
    """What was updated by hand, as the app writes it."""
    ago = {days: year.today - timedelta(days=days) for days in (20, 34, 61, 120, 185)}
    year.set_price(ago[185], "HOUSE", Decimal("521000.00"))
    year.set_price(ago[20], "HOUSE", Decimal("526500.00"))
    year.set_price(ago[61], "EUR", Decimal("1.11"))
    for day, note, account, holds in (
        (ago[120], "", WALLET, "0.2250 BTC"),
        (ago[34], ": Bought a little more", WALLET, "0.2475 BTC"),
        (ago[61], ": After the trip to Lisbon", CASH, "85.00 EUR"),
    ):
        year.add(day, f"Update{note}", (account, f"= {holds}"), (UNEXPLAINED, ""), mark="")


def _refund(year: _Year) -> None:
    day = year.today - timedelta(days=4)
    payee = "Uniqlo | Sent the jacket back"
    year.add(day, payee, (CARD, "59.90 USD"), ("Expenses:Shopping:Clothing", ""))


def _plan(year: _Year) -> None:
    day = year.today + timedelta(days=9)
    payee = "United Airlines | Flight to Portland"
    year.add(day, payee, (CARD, "-218.40 USD"), ("Expenses:Fun:Travel", ""))


def seed_books(settings: Settings, *, profile: str, today: date) -> bool:
    """Start books in BOOKS_DIR. False if there are some already."""
    folder, hledger = settings.books_dir, settings.hledger_bin
    try:
        Books.open(folder, hledger=hledger)
        return False
    except NotFoundError:
        books = Books.create(folder, hledger=hledger, accounts=[UNEXPLAINED])
    if profile == "realistic":
        with books.write("Bring in a year of made-up books") as draft:
            for file, text in _write_year(today).items():
                draft.put(file, text)
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Start made-up books in BOOKS_DIR.")
    parser.add_argument("--profile", choices=["realistic", "empty"], default="realistic")
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = parser.parse_args()
    settings = get_settings()
    is_new = seed_books(settings, profile=args.profile, today=args.today)
    what = f"Started {args.profile} books" if is_new else "There are books already"
    print(f"{what} in {settings.books_dir}")


if __name__ == "__main__":
    main()
