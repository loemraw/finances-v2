"""Whether a positive balance of a card or a loan is what's owed, when nobody can tell at first."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from urllib.parse import quote

import pytest

from ..driver import number
from .bank import CARD, CHECKING, SPENT, Bank, account, moved, seen

LOAN = "Liabilities:River Bank:Loan"


def shown(bank: Bank, name: str) -> dict[str, Any]:
    [found] = [a for a in bank.connection()["accounts"] if a["name"] == name]
    result: dict[str, Any] = found
    return result


def asks(bank: Bank) -> dict[str, tuple[bool | None, bool]]:
    accounts = bank.connection()["accounts"]
    return {a["name"]: (a["owed"], a["asks_owed"]) for a in accounts}


def answer(bank: Bank, name: str, owed: bool) -> None:
    connection = bank.connection()
    account_id = quote(shown(bank, name)["id"], safe="")
    path = f"/api/connections/{connection['id']}/accounts/{account_id}"
    changed = bank.app.send("PUT", path, {"owed": owed})
    assert changed == bank.connection()
    assert (shown(bank, name)["owed"], shown(bank, name)["asks_owed"]) == (owed, False)


def differs(bank: Bank, account_id: str) -> bool:
    says = bank.app.account(account_id)["bank_says"]
    return says is not None and says["differs"]


@pytest.mark.parametrize("before", ["0.00", "-20.00"])
def test_a_first_positive_balance_waits(bank: Bank, before: str) -> None:
    bank.reports(
        account("Checking", "10"),
        account("Card", before),
        account("Loan", before, id="Loan; 50%/a"),
    )
    bank.start("Checking", "Card", "Loan")  # it isn't asked yet
    old = Decimal(before)
    assert asks(bank) == dict.fromkeys(("Checking", "Card", "Loan"), (None, False))
    assert bank.books.total(LOAN, value_in="USD").get("USD", 0) == old

    # 50 more is owed on the card, which this bank gives as a positive number.
    tea = moved("1", bank.day(-2), str(old - 50), "Tea")
    bank.reports(
        account("Checking", "10"),
        account("Card", "50.00", tea),
        account("Loan", "900.00", id="Loan; 50%/a"),
    )
    assert bank.sync()["added"] == 1

    assert bank.listed() == [seen(bank.day(-2), "Tea", str(old - 50), CARD, SPENT)]
    assert asks(bank) == {
        "Checking": (None, False),
        "Card": (None, True),
        "Loan": (None, True),
    }
    assert bank.books.total(LOAN, value_in="USD").get("USD", 0) == old
    assert not differs(bank, CARD)
    assert shown(bank, "Checking")["problem"] is None

    answer(bank, "Card", owed=True)
    answer(bank, "Loan", owed=True)
    bank.sync()

    assert list(bank.problems().values()) == [None] * 3
    assert bank.books.balance(LOAN) == {"USD": Decimal(-900)}
    says = bank.app.account(CARD)["bank_says"]
    assert number(says["balance"]["quantity"]) == -50
    assert says["differs"] is (bank.books.balance(CARD) != {"USD": Decimal(-50)})

    # They were wrong about the loan: it's the bank that owes them.
    answer(bank, "Loan", owed=False)
    bank.sync()
    assert bank.books.balance(LOAN) == {"USD": Decimal(900)}
    assert asks(bank)["Card"] == (True, False)
    assert asks(bank)["Loan"] == (False, False)
    assert bank.listed() == [seen(bank.day(-2), "Tea", str(old - 50), CARD, SPENT)]


@pytest.mark.parametrize("owed", [True, False])
def test_the_answer_stays_with_the_account(bank: Bank, owed: bool) -> None:
    """Connected again, while there's nothing to ask about."""
    bank.reports(account("Loan", "900.00"))
    bank.start("Loan", Loan=owed)
    held = Decimal(-900) if owed else Decimal(900)
    assert bank.books.balance(LOAN) == {"USD": held}
    path = f"/api/connections/{bank.connection()['id']}"
    bank.app.without_content("DELETE", path, {})

    bank.reports(account("Loan", "0.00"))
    bank.connect()
    [choice] = bank.choices("Loan")
    bank.add([{"id": choice["id"], "account": LOAN}], since=-30)
    assert asks(bank) == {"Loan": (owed, False)}
    assert LOAN not in bank.books.balances()

    bank.reports(account("Loan", "800.00"))
    bank.sync()
    assert asks(bank) == {"Loan": (owed, False)}
    assert bank.books.balance(LOAN) == {"USD": Decimal(-800) if owed else Decimal(800)}


def test_what_nobody_can_answer(bank: Bank) -> None:
    """It's only about a card or a loan that's in."""
    bank.reports(account("Checking", "10"), account("Card", "50"), account("Loan", "9"))
    bank.connect()
    path = f"/api/connections/{bank.connection()['id']}/accounts"
    body = {"since": bank.day(-30), "accounts": bank.choices("Loan")}
    bank.app.refused("POST", path, body, status=422)  # this one can be asked right away
    bank.add(bank.choices("Checking"), since=-30)

    for name in ("Checking", "Card"):
        one = f"{path}/{quote(shown(bank, name)['id'], safe='')}"
        bank.app.refused("PUT", one, {"owed": True})
    assert asks(bank)["Checking"] == (None, False)


def test_accounts_say_what_is_wrong_at_the_bank(bank: Bank) -> None:
    """The list of accounts knows it too, until it works again."""

    def said() -> dict[str, dict[str, Any] | None]:
        found = bank.app.accounts()
        assert bank.app.account(CARD)["bank_problem"] == found[CARD]["bank_problem"]
        return {name: found[name]["bank_problem"] for name in (CHECKING, CARD, LOAN)}

    checking = account("Checking", "10")
    bank.reports(checking, account("Card", "-20"), account("Loan", "0.00"))
    bank.start("Checking", "Card", "Loan")
    assert said() == {CHECKING: None, CARD: None, LOAN: None}

    # The card can't be read, and nobody has said yet what a positive balance of the loan is.
    bank.reports(checking, account("Card", "N/A"), account("Loan", "900.00"))
    bank.sync()
    now, at_the_bank = said(), bank.problems()
    own = at_the_bank["Card"]
    assert own is not None and own["message"]
    assert now[CHECKING] is None
    assert now[CARD] == {"message": own["message"], "url": own["url"]}
    waiting = now[LOAN]
    assert waiting is not None and waiting["message"]
    assert waiting["message"] != own["message"]

    # One is answered, and the other can be read again.
    answer(bank, "Loan", owed=True)
    bank.reports(checking, account("Card", "-20"), account("Loan", "900.00"))
    bank.sync()
    assert said() == {CHECKING: None, CARD: None, LOAN: None}
