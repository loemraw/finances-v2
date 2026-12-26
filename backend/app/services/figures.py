"""Whether hledger reads a figure as it was meant.

How it reads one depends on how the asset is declared and on `decimal-mark` lines.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ..books import Draft, exact_name, exactly, parse_report, quantity, table, without_lot
from ..money import plain
from .errors import DomainValidationError


@dataclass(frozen=True)
class Question:
    command: list[str]
    judge: Callable[[str], None]
    also: str = ""  # journal text that the question needs besides the books


def confirm(draft: Draft, questions: Sequence[Question]) -> None:
    def judge(answers: list[str]) -> None:
        for question, answer in zip(questions, answers, strict=True):
            question.judge(answer)

    also = "".join(question.also for question in questions)
    draft.confirm(*(question.command for question in questions), judge=judge, also=also)


def read_quantity(entry_id: str, account_id: str, meant: Decimal, asset: str) -> Question:
    """Whether a transaction says this about an account: what it holds, or else what moved."""

    def judge(answer: str) -> None:
        # Nothing is found if main.journal leaves the file out. Then the books refuse the change.
        for entry in parse_report(answer):
            postings = entry["tpostings"]
            posting = next((p for p in postings if p["pbalanceassertion"]), postings[0])
            holds = posting["pbalanceassertion"]
            said = holds["baamount"] if holds else posting["pamount"][0]
            if without_lot(posting["paccount"]) != account_id:
                raise renamed(account_id)
            # hledger's JSON stops at 10 decimals.
            if said["acommodity"] != asset or abs(quantity(said) - meant) > Decimal("1e-9"):
                raise _misread(meant, asset)

    return Question(["print", f"tag:^id$=^{entry_id}$", "-O", "json"], judge)


def read_prices(day: date, meant: Mapping[str, Decimal], unit: str) -> Question:
    """Whether one of each asset is worth this on a day."""

    def judge(answer: str) -> None:
        worth = read_worth(answer, [*meant], unit)
        for asset, price in meant.items():
            if worth.get(asset) != price:
                raise _misread(price, unit)

    command, also = ask_worth(day, [*meant], unit)
    return Question(command, judge, also=also)


def ask_worth(day: date, assets: Sequence[str], unit: str) -> tuple[list[str], str]:
    """The command that says what one of each asset is worth, and the journal text it needs."""
    name = f"One in {unit} on {day}"
    ones = [f'  {name}:{number}  1 "{asset}"' for number, asset in enumerate(assets)]
    also = "\n".join([f"{day} {name}", *ones, f"  {name}", ""])
    pattern = f"{exact_name(name).removesuffix('$')}:"
    layout = ["-E", "-N", "-O", "csv", "--layout", "bare", *exactly([unit])]
    return ["balance", pattern, f"--value={day},{unit}", *layout], also


def read_worth(answer: str, assets: Sequence[str], unit: str) -> dict[str, Decimal]:
    """What one of each is worth. Those without a price are left out."""
    return {
        assets[int(row["account"].rpartition(":")[2])]: Decimal(row["balance"])
        for row in table(answer)
        if row["commodity"] in (unit, "")  # nothing has no unit
    }


def renamed(account_id: str) -> DomainValidationError:
    return DomainValidationError(
        f"hledger reads {account_id} as another account in these books. Look for an `alias` line."
    )


def _misread(meant: Decimal, asset: str) -> DomainValidationError:
    return DomainValidationError(
        f"hledger reads {plain(meant)} {asset} as another number in these books. Look at how "
        f"{asset} is declared in accounts.journal, and at `decimal-mark` lines."
    )
