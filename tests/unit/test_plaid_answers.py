"""How Plaid's answers are read, from a few that its sandbox gave on 2026-12-26.

The ids are made up, and what the app has no use for is left out.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from app.schemas import Kind
from app.services.bank_answers import BankAccount
from app.services.plaid_answers import (
    add_holdings,
    add_transactions,
    last_heard,
    read_accounts,
)

DAY = date(2026, 12, 26)


@pytest.fixture
def saved() -> Any:
    path = Path(__file__).with_name("plaid_answers.json")
    return json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)


def accounts_in(saved: Any) -> dict[str, BankAccount]:
    accounts, unreadable = read_accounts(saved, "Platypus", DAY)
    assert unreadable == {}
    return accounts


def test_accounts(saved: Any) -> None:
    """What a card or a loan owes is positive at Plaid, and negative in the books."""
    found = accounts_in(saved)
    assert {
        key: (a.name, a.kind, a.last4, a.asset, a.balance) for key, a in found.items()
    } == {
        "checking": ("Plaid Checking", Kind.CHECKING, "0000", "USD", 110),
        "card": ("Plaid Credit Card", Kind.CREDIT_CARD, "3333", "USD", -410),
        "ira": ("Plaid IRA", Kind.INVESTMENTS, "5555", "USD", Decimal("320.76")),
        "401k": ("Plaid 401k", Kind.INVESTMENTS, "6666", "USD", Decimal("23631.9805")),
        "mortgage": ("Plaid Mortgage", Kind.LOAN, "8888", "USD", Decimal("-56302.06")),
        "hsa": ("Plaid HSA", Kind.SAVINGS, "9001", "USD", 6009),
    }
    assert all(a.problem is None for a in found.values())


@pytest.mark.parametrize("digits", [("1111", "1111"), (None, None), ("1111", None)])
def test_two_accounts_of_one_name(
    saved: Any, digits: tuple[str | None, str | None]
) -> None:
    """Neither gets lost, even if their last digits don't tell them apart."""
    checking = saved["accounts"][0]
    assert checking["account_id"] == "checking"
    saved["accounts"] = [
        checking
        | {"account_id": key, "name": "Checking", "mask": mask}
        | {"balances": checking["balances"] | {"current": balance}}
        for key, mask, balance in zip("ab", digits, (1, 2), strict=True)
    ]
    found = accounts_in(saved)
    assert {key: (a.balance, a.last4) for key, a in found.items()} == {
        "a": (1, digits[0]),
        "b": (2, digits[1]),
    }


def test_transactions(saved: Any) -> None:
    """Money that leaves is positive at Plaid, for a card as well."""
    waiting = saved["transactions"][0] | {"pending": True, "transaction_id": "later"}
    accounts = accounts_in(saved)
    add_transactions(accounts, [*saved["transactions"], waiting])

    found = {
        (key, sent.id): (
            sent.day,
            sent.posted,
            sent.amount,
            sent.payee,
            sent.description,
        )
        for key, account in accounts.items()
        for sent in account.transactions.values()
    }
    christmas, sunday = date(2026, 12, 25), date(2026, 12, 20)
    refund = "United Airlines **** REFUND ****"
    assert found == {
        ("card", "transaction-0"): (
            *(christmas, christmas, -500),
            *("United Airlines", "United Airlines"),
        ),
        ("checking", "transaction-1"): (
            *(date(2026, 12, 22), date(2026, 12, 23), Decimal("-6.33")),
            *("Uber", "Uber 072515 SF**POOL**"),
        ),
        ("card", "transaction-2"): (sunday, sunday, -500, "Tectra Inc", "Tectra Inc"),
        ("checking", "transaction-3"): (
            *(date(2026, 12, 8), date(2026, 12, 8), 500),
            *("United Airlines", refund),
        ),
    }


def test_holdings(saved: Any) -> None:
    """Shares by price is the value, and cash is no holding."""
    noisy = saved["holdings"][0] | {
        "account_id": "ira",
        "security_id": "spaxx",
        "quantity": Decimal("1296.2250000000001"),
        "institution_price": 1,
        "institution_value": Decimal("1296.225"),
    }
    saved["holdings"].append(noisy)
    fund = {"security_id": "spaxx", "ticker_symbol": "SPAXX", "name": "Fidelity Fund"}
    saved["securities"].append(fund)
    accounts = accounts_in(saved)
    investments = {key: accounts[key] for key in ("ira", "401k")}
    add_holdings(investments, saved)

    found = {
        key: {
            (h.symbol or h.name, h.shares, round(h.value, 3)) for h in a.holdings or ()
        }
        for key, a in investments.items()
    }
    assert found == {
        "ira": {
            ("NFLX180201C00355000", 10000, 110),
            ("EWZ", 5, Decimal("210.75")),
            ("SPAXX", Decimal("1296.225"), Decimal("1296.225")),
        },
        "401k": {
            ("Trp Equity Income", Decimal("21.5"), 430),
            ("MIPTX", Decimal("23.567"), Decimal("636.309")),
            ("BTC", Decimal("0.00293644"), Decimal("115.573")),
        },
    }
    assert all(a.problem is None for a in investments.values())


def test_a_bond_with_a_price_per_100(saved: Any) -> None:
    """It's worth what the bank says, and nothing is left over as cash."""
    [first, *_] = [h for h in saved["holdings"] if h["account_id"] == "ira"]
    first |= {
        "security_id": "bond",
        "quantity": 5000,
        "institution_price": Decimal("98.5"),
        "institution_value": 4925,
    }
    bond = {"security_id": "bond", "ticker_symbol": None, "name": "Treasury 4% 2030"}
    saved["securities"].append(bond)
    accounts = accounts_in(saved)
    add_holdings({"ira": accounts["ira"]}, saved)
    held = {h.name: (h.shares, h.value) for h in accounts["ira"].holdings or ()}
    assert held["Treasury 4% 2030"] == (5000, 4925)


def test_a_holding_without_a_price_or_value(saved: Any) -> None:
    """It isn't worth nothing, and isn't cash either."""
    saved["holdings"][0]["institution_price"] = None
    saved["holdings"][0]["institution_value"] = None
    key = saved["holdings"][0]["account_id"]
    saved["holdings"][0]["security_id"] = saved["securities"][0]["security_id"]
    accounts = accounts_in(saved)
    investments = {name: accounts[name] for name in ("ira", "401k")}
    add_holdings(investments, saved)
    assert [name for name, a in investments.items() if a.problem] == [key]


def test_currencies_and_missing_balances(saved: Any) -> None:
    checking, card, hsa = (
        next(a for a in saved["accounts"] if a["account_id"] == key)
        for key in ("checking", "card", "hsa")
    )
    unofficial = {"iso_currency_code": None, "unofficial_currency_code": "BTC"}
    checking["balances"] |= unofficial
    card["balances"]["iso_currency_code"] = None
    hsa["balances"]["current"] = None
    accounts, unreadable = read_accounts(saved, "Platypus", DAY)

    assert accounts["checking"].asset == "BTC"
    assert unreadable.keys() == {"card", "hsa"}
    assert "currency" in unreadable["card"].problem.message
    # What's in it is unknown, though 6009 are available.
    assert unreadable["hsa"].problem.message

    # A purchase in another currency would be a wrong figure in this one.
    others = [t for t in saved["transactions"] if t["account_id"] == "checking"]
    add_transactions(accounts, others)
    assert accounts["checking"].problem is not None
    assert accounts["checking"].transactions == {}


def test_when_plaid_last_heard(saved: Any) -> None:
    saved["status"]["transactions"]["last_successful_update"] = "2026-12-24T12:00:00Z"
    heard = last_heard(saved, "transactions")
    assert heard is not None and abs((heard - date(2026, 12, 24)).days) <= 1
    saved["status"]["transactions"]["last_successful_update"] = None
    assert last_heard(saved, "transactions") is None
