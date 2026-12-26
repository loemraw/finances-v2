"""Setting monthly targets, compared with a plain table of months. None of this needs hledger."""

from __future__ import annotations

from decimal import Decimal
from random import Random

import pytest
from app.books import MonthlyRule, Months, State, month_number
from app.books.journal import Document, decode
from app.books.rules import read_rules, set_monthly
from app.books.undo import undo
from app.services.budget import refuse_added_up_targets
from app.services.errors import ConflictError

BUDGET = "budget.journal"
FOOD = "Expenses:Food"
FIRST = month_number("2026-01")
SHOWN = range(FIRST, FIRST + 24)
OTHERS = """\
; written by hand

~ weekly from 2026-02  ; keep this
    (Expenses:Fun)  10.00 USD


~ monthly from 2026-03
    (Expenses:Food:Groceries)    55.00 USD ; near
"""

type Plan = dict[
    int, tuple[Decimal, bool]
]  # by month, with whether it was set by itself


def change(text: str, months: Months, amount: int | None, account: str = FOOD) -> str:
    documents = {BUDGET: Document(text)}
    target = None if amount is None else (Decimal(amount), "USD")
    set_monthly(
        documents,
        documents.__getitem__,
        account,
        months,
        target,
        lambda n, unit: f"{n} {unit}",
    )
    return documents[BUDGET].text()


def plan_in(text: str, account: str = FOOD) -> Plan:
    """What each month has. Fails if one has two targets."""
    plan: Plan = {}
    for rule in read_rules({BUDGET: Document(text)}):
        if isinstance(rule, MonthlyRule) and rule.account == account:
            for month in filter(rule.months.__contains__, SHOWN):
                assert month not in plan, text
                plan[month] = rule.number, rule.only_month
    return plan


def others_in(text: str) -> list[str]:
    return [
        block.text for block in Document(text).blocks if f"({FOOD})" not in block.text
    ]


@pytest.mark.parametrize("seed", range(300))
def test_only_the_months_that_were_meant_change(seed: int) -> None:
    random = Random(seed)
    text, plan = OTHERS, dict[int, tuple[Decimal, bool]]()
    for _ in range(random.randint(1, 10)):
        first, by_itself = FIRST + random.randrange(20), random.random() < 0.5
        amount = random.choice([None, 0, 5, 7, -3])
        meant = [first] if by_itself else [m for m in SHOWN if m >= first]
        kept = [m for m in meant if m > first and m in plan and plan[m][1]]
        meant = [m for m in meant if m not in kept]
        new = change(text, Months(first, first + 1 if by_itself else None), amount)
        if amount is None:
            plan = {m: target for m, target in plan.items() if m not in meant}
        elif all(plan.get(m) == (amount, by_itself) for m in meant):
            assert new == text
        else:
            plan |= dict.fromkeys(meant, (Decimal(amount), by_itself))
        text = new
        assert plan_in(text) == plan, text
        assert others_in(text) == others_in(OTHERS)


MINE = f"""\
~ monthly from 2026-09  ; my own words
    ; and more
    ({FOOD})  600.00 USD ; why
"""


@pytest.mark.parametrize("amount", [600, 700])
@pytest.mark.parametrize("first", ["2026-07", "2026-09", "2026-11"])
def test_comments_stay_whichever_month_a_target_changes_from(
    first: str, amount: int
) -> None:
    text = change(MINE, Months(month_number(first)), amount)
    assert all(words in text for words in ("; my own words", "; and more", "; why"))
    assert plan_in(text)[month_number("2026-12")] == (amount, False)


def test_a_target_that_is_there_already_leaves_two_rules_as_they_are() -> None:
    ended = f"~ monthly from 2026-01 to 2026-09\n    ({FOOD})  600 USD\n\n"
    assert change(ended + MINE, Months(month_number("2026-03")), 600) == ended + MINE


def test_the_same_amount_can_be_set_for_other_months() -> None:
    december = month_number("2026-12")
    text = change("", Months(december - 1), 500)
    text = change(text, Months(december, december + 1), 600)
    text = change(text, Months(december + 1), 600)

    from_december = change(text, Months(december), 600)
    later = change(from_december, Months(december - 1), 700)
    assert set(plan_in(later).values()) == {(700, False)}

    only_december = change(from_december, Months(december, december + 1), 600)
    later = plan_in(change(only_december, Months(december - 1), 700))
    assert later.pop(december) == (600, True)
    assert set(later.values()) == {(700, False)}


@pytest.mark.parametrize("seed", range(200))
def test_undoing_a_target_changes_only_the_months_it_was_about(seed: int) -> None:
    random = Random(seed)
    accounts = [FOOD, f"{FOOD}:Groceries", "Expenses:Fun"]
    declared = "".join(f"account {account}\n" for account in accounts).encode()

    def state(files: dict[str, bytes]) -> State:
        return State(
            lambda: {name: Document(decode(content)) for name, content in files.items()}
        )

    def plans(files: dict[str, bytes]) -> dict[tuple[str, int], tuple[Decimal, bool]]:
        text = files[BUDGET].decode()
        return {
            (a, month): t for a in accounts for month, t in plan_in(text, a).items()
        }

    now = {"accounts.journal": declared, BUDGET: b""}
    history = []
    for _ in range(8):
        first = FIRST + random.randrange(12)
        months = Months(first, first + 1 if random.random() < 0.4 else None)
        amount = random.choice([None, 100, 200])
        account = random.choice(accounts)
        after = {
            **now,
            BUDGET: change(now[BUDGET].decode(), months, amount, account).encode(),
        }
        try:
            refuse_added_up_targets(state(after), state(now), state(now))
        except ConflictError:
            continue  # the app wouldn't have let someone set this one
        if after != now:
            history.append((now, after))
            now = after
    for before, after in history:
        documents = {name: Document(decode(content)) for name, content in now.items()}
        try:
            undone = undo(before, after, now, documents)
            refuse_added_up_targets(state(undone), state(now), state(before))
        except ConflictError:
            continue
        about = dict(plans(before).items() ^ plans(after).items()).keys()
        assert dict(plans(undone).items() ^ plans(now).items()).keys() <= about
        food, inside = (
            {m for a, m in plans(undone) if a == name} for name in accounts[:2]
        )
        assert not food & inside
