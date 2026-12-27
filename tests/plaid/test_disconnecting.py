"""No access is left at Plaid that nobody knows of here."""

from __future__ import annotations

from decimal import Decimal

from .banks import CHECKING, PLATYPUS, Banks, account, new

REMOVE = "/item/remove"


def test_a_login_that_expired(new_app: Banks) -> None:
    """In earnest, which nobody can repair in the sandbox. Then the bank is disconnected."""
    banks = new_app
    banks.connect_at(PLATYPUS, account("Checking", "depository", 71.5))
    banks.plaid.wait_for_history()
    banks.bring_in(PLATYPUS, new("Checking"))
    assert banks.books.balance(CHECKING) == {"USD": Decimal("71.5")}

    banks.plaid.ask("/sandbox/item/reset_login")
    answer = banks.sync_at(PLATYPUS)
    assert answer["added"] == 0
    assert answer["connection"]["problem"]["needs_login"] is True
    assert banks.plaid.try_to_ask("/item/get").is_success  # it's still there

    assert banks.disconnect(PLATYPUS) is None
    gone = banks.plaid.try_to_ask("/item/get")
    assert banks.plaid.error(gone) == "ITEM_NOT_FOUND"
    assert banks.connections() == []
    assert banks.books.balance(CHECKING) == {"USD": Decimal("71.5")}
    assert banks.app.account(CHECKING)["bank_says"] is None  # by hand from now on


def test_plaid_isnt_there(banks: Banks) -> None:
    """Then the access would stay there, so the connection stays as well."""
    banks.bring_in(PLATYPUS, new("Checking"))
    connection = banks.at(PLATYPUS)
    path = f"/api/connections/{connection['id']}"
    for failure in (
        {"code": "network"},
        {"code": "INTERNAL_SERVER_ERROR", "type": "API_ERROR", "status": 500},
    ):
        banks.plaid.tell("fail", path=REMOVE, **failure)
        banks.app.refused("DELETE", path, None, status=502)
        assert banks.at(PLATYPUS) == connection
        connection = banks.sync_at(PLATYPUS)["connection"]
        assert connection["problem"] is None


def test_plaid_doesnt_know_it(banks: Banks) -> None:
    """There's nothing to end, so it's only disconnected here."""
    banks.bring_in(PLATYPUS, new("Checking"))
    banks.plaid.fails("INVALID_ACCESS_TOKEN", type="INVALID_INPUT", path=REMOVE)
    note = banks.disconnect(PLATYPUS)
    assert note and "count" in note
    assert PLATYPUS not in {c["name"] for c in banks.connections()}
    assert banks.books.balance(CHECKING) == {"USD": Decimal("1000.10")}
