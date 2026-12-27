"""Plaid's page, with someone there who finishes, gives up, or comes back later."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .banks import PLATYPUS, Banks, account, shares
from .conftest import run_app, run_between

LINKS = "/api/connections/plaid/links"


def test_a_new_bank(new_app: Banks) -> None:
    banks = new_app
    assert banks.app.get("/api/connections") == {
        "connections": [],
        "plaid": {"ready": True, "sandbox": True, "waiting": False},
    }
    answer = banks.app.send("POST", LINKS, {"connection": None}, status=201)
    page = answer["url"]
    assert page.startswith("https://secure.plaid.com/")
    ends = datetime.fromisoformat(answer["expires"]) - datetime.now(UTC)
    assert timedelta(minutes=20) < ends < timedelta(minutes=40)

    nothing = {
        "connections": [],
        "gave_up": False,
        "gave_up_on": None,
        "waiting": False,
    }
    nothing_yet = nothing | {"waiting": True}
    assert banks.finish() == nothing_yet
    banks.plaid.person("close")  # which Plaid never says
    banks.stack.restart()
    assert banks.waiting()
    assert banks.finish() == nothing_yet

    banks.plaid.person("give_up", until="at_bank")
    assert banks.finish() == nothing_yet
    banks.plaid.person("give_up")
    assert banks.finish() == nothing | {"gave_up": True}
    assert banks.finish() == nothing
    assert not banks.waiting()

    # They go on at the same address after all.
    money = account("Everyday", "depository", 12.5)
    funds = account("Fund", "investment", 100, holdings=[shares("VTI", 1, 60)])
    money["meta"]["mask"] = "4321"
    house = account("House", "loan", 9000.1)
    plastic = account("Plastic", "credit", -20)  # the bank owes them
    savings = account("Rainy day", "depository", 1, subtype="money market")
    banks.plaid.logs_in(PLATYPUS, money, funds, house, plastic, savings, url=page)
    answer = banks.finish()

    [connection] = answer["connections"]
    assert answer == nothing | {"connections": [connection]}
    assert banks.connections() == [connection]
    assert (connection["provider"], connection["name"]) == ("plaid", PLATYPUS)
    assert (connection["synced"], connection["problem"]) == (None, None)
    accounts = {a["name"]: a for a in connection["accounts"]}
    assert {name: (a["kind"], a["balance"]) for name, a in accounts.items()} == {
        "Everyday": ("checking", {"asset": "USD", "quantity": "12.5"}),
        "Fund": ("investments", {"asset": "USD", "quantity": "100"}),
        "House": ("loan", {"asset": "USD", "quantity": "-9000.1"}),
        "Plastic": ("credit_card", {"asset": "USD", "quantity": "20"}),
        "Rainy day": ("savings", {"asset": "USD", "quantity": "1"}),
    }
    assert accounts["Everyday"]["last4"] == "4321"
    for a in accounts.values():
        assert (a["bank"], a["account"], a["problem"]) == (PLATYPUS, None, None)
        assert (a["owed"], a["asks_owed"]) == (None, False)
    assert banks.finish() == nothing

    # The same bank again is another connection, such as someone else's login.
    # This time the bank asks on a page of its own, and Plaid's goes on after that.
    banks.open_page()
    banks.plaid.logs_in(PLATYPUS, money, oauth=True, until="at_bank")
    assert banks.finish() == nothing_yet
    banks.plaid.logs_in(PLATYPUS, money, oauth=True)
    answer = banks.finish()
    [second] = answer["connections"]
    assert answer == nothing | {"connections": [second]}
    assert second["id"] != connection["id"]
    assert [c["id"] for c in banks.connections()] == [connection["id"], second["id"]]


def test_what_is_refused(banks: Banks) -> None:
    app = banks.app
    simplefin = banks.connect()["id"]
    at_plaid = f"/api/connections/{banks.at(PLATYPUS)['id']}"

    app.refused("POST", LINKS, {"connection": "nobody"}, status=404)
    app.refused("POST", LINKS, {"connection": simplefin}, status=409)
    token = {"token": banks.token()}
    app.refused("PUT", f"{at_plaid}/token", token, status=409)
    [checking] = banks.chosen(PLATYPUS, {"Checking": None})
    body = {"since": banks.day(-731), "accounts": [checking]}
    app.refused("POST", f"{at_plaid}/accounts", body, status=422)
    assert not banks.waiting()


def test_wrong_keys(connected: tuple[Path, object], tmp_path: Path) -> None:
    """Plaid doesn't know them, and neither the page nor a sync works."""
    for name in ("id", "secret"):
        (tmp_path / name).write_text(f"made-up-{name}-0123456789\n", encoding="utf-8")
    keys = {
        "PLAID_CLIENT_ID_FILE": str(tmp_path / "id"),
        "PLAID_SECRET_FILE": str(tmp_path / "secret"),
    }
    workdir = shutil.copytree(connected[0], tmp_path / "stack")
    with (
        run_between() as between,
        run_app(workdir, "wrong-keys", between, keys) as banks,
    ):
        before = banks.connections()
        banks.app.refused("POST", LINKS, {"connection": None}, status=503)
        path = f"/api/connections/{before[0]['id']}/sync"
        banks.app.refused("POST", path, {}, status=503)
        assert banks.connections() == before
        assert between.secrets_in("so made-up-secret-0123456789 it is") == ["a key"]
