"""Updates that found an account just as the books had it.

`= 45 VTI` with 45 VTI there already is a posting of 0, and hledger keeps no asset with that 0.
So no report by asset has it, although it says that someone looked on that day.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from ..books import parse_report, without_lot


@dataclass(frozen=True)
class Unmoved:
    account: str
    asset: str
    day: str
    transaction: int  # its number, as in hledger's CSV reports
    description: str
    other_accounts: frozenset[str]


def unmoved_command(query: str, *until: str) -> list[str]:
    return ["print", "-O", "json", query, "amt:0", *until]


def read_unmoved(output: str) -> Iterator[Unmoved]:
    for entry in parse_report(output):
        for posting in entry["tpostings"]:
            if posting["pamount"] or not posting["pbalanceassertion"]:
                continue
            account = without_lot(posting["paccount"])
            yield Unmoved(
                account=account,
                asset=posting["pbalanceassertion"]["baamount"]["acommodity"],
                day=posting["pdate"] or entry["tdate"],
                transaction=entry["tindex"],
                description=entry["tdescription"],
                other_accounts=frozenset(p["paccount"] for p in entry["tpostings"]) - {account},
            )
