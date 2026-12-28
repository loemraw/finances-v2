"""What one of each asset is worth in the main one, as hledger says.

hledger is told about a transaction besides the books, which holds one of each asset. What that's
worth on a day are the prices of that day, found by hledger's own rules.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from ..books import EXACT_PLACES, exactly, rows
from ..money import plain

_ONE_OF = "One of each asset"
# A price that hledger turned around, such as 1/3, takes more decimals than what it's used for.
PRICE_PLACES = 40

type Prices = dict[str, Decimal]  # by asset, without those that have none


def worth_then(main: str) -> list[str]:
    """Options for what was paid for something, or what it was worth that day.

    An exchange through equity has a price as well, even if it isn't written.
    """
    return ["-B", "--infer-costs", f"--value=then,{main}"]


def one_of_each(symbols: Sequence[str], day: date) -> str:
    """The journal text to read with the books, for `prices_command`."""
    postings = [f'  {_ONE_OF}:{number}  1 "{symbol}"' for number, symbol in enumerate(symbols)]
    return "\n".join([f"{day} {_ONE_OF}", *postings, f"  {_ONE_OF}", ""])


def prices_command(symbols: Sequence[str], main: str, *period: str) -> list[str]:
    """Asks for the prices at the end of the period, or of each day in it with `-D -H`."""
    as_table = ["-E", "-N", "-O", "csv", "--layout", "bare"]
    worth = [f"--value=end,{main}", *exactly(symbols, places=PRICE_PLACES)]
    return ["balance", *as_table, f"^{_ONE_OF}:", *period, *worth]


def read_prices(output: str, symbols: Sequence[str], main: str) -> list[Prices]:
    """The prices at the end of each column of the report. Without any asset there are none."""
    found: list[Prices] = []
    without: list[tuple[str, list[str]]] = []
    for account, asset, *numbers in rows(output):
        found = found or [{} for _ in numbers]
        symbol = symbols[int(account.rpartition(":")[2])]
        # hledger gives nothing at all as a 0 without an asset.
        if asset in (main, ""):
            for prices, number in zip(found, numbers, strict=True):
                prices[symbol] = Decimal(number)
        else:
            without.append((symbol, numbers))
    for symbol, numbers in without:
        # Where one is still there, it has no price in the main asset, and that column has a 0.
        for prices, number in zip(found, numbers, strict=True):
            if Decimal(number):
                prices.pop(symbol, None)
    return found


def value_of(asset: str, quantity: Decimal, main: str, prices: Prices) -> Decimal | None:
    """What hledger's `--value` gives: so many times what it says one is worth."""
    if not quantity:
        return Decimal(0)  # nothing of it is worth nothing, also without a price
    price = Decimal(1) if asset == main else prices.get(asset)
    return None if price is None else rounded(quantity * price)


def price_text(asset: str, main: str, prices: Prices) -> str | None:
    """What one of it is worth. The main asset has no price."""
    price = None if asset == main else prices.get(asset)
    return None if price is None else plain(rounded(price))


def rounded(number: Decimal) -> Decimal:
    return number.quantize(Decimal(1).scaleb(-EXACT_PLACES))
