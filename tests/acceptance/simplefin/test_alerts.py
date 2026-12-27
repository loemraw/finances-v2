"""What every page shows once a bank has stopped sending anything."""

from __future__ import annotations

from typing import Any

import pytest

from ..conftest import LiveStack
from .bank import Bank, account, moved
from .clock import Clock, stays, wait_until

RIVER, SUMMIT = "River Bank", "Summit Investments"
BOTH = {"Checking": RIVER, "Savings": SUMMIT}


@pytest.fixture
def clock(bank: Bank, live_stack: LiveStack, settings: dict[str, str]) -> Clock:
    return Clock(bank, live_stack, settings)


def alerts(bank: Bank) -> list[tuple[str, str]]:
    """The kind of each, and its text. They're all about the only connection there is."""
    found: list[dict[str, Any]] = bank.app.get("/api/alerts")["alerts"]
    for alert in found:
        assert set(alert) == {"kind", "text", "connection"}
        assert alert["connection"] == bank.connection()["id"]
    return [(alert["kind"], alert["text"]) for alert in found]


def is_about(bank: Bank, kind: str, name: str) -> bool:
    """Whether there's one alert, for this bank and no other."""
    found = alerts(bank)
    others = {RIVER, SUMMIT} - {name}
    return (
        [found_kind for found_kind, _ in found] == [kind]
        and name in found[0][1]
        and not any(other in found[0][1] for other in others)
    )


def two_banks(bank: Bank, *errors: dict[str, str]) -> None:
    accounts = [account(name, "10.00", bank=at) for name, at in BOTH.items()]
    bank.reports(*accounts, errors=errors)


def fail_to_sync(bank: Bank) -> None:
    path = f"/api/connections/{bank.connection()['id']}/sync"
    assert bank.app.client.post(path, json={}).status_code == 502


def test_a_bank_that_needs_a_login(bank: Bank) -> None:
    """One of two that SimpleFIN has in one connection."""
    assert bank.app.get("/api/alerts") == {"alerts": []}
    two_banks(bank)
    bank.start(*BOTH)
    assert alerts(bank) == []

    message = "Please log in once more"
    two_banks(bank, {"code": "con.auth", "msg": message, "conn_id": "CON-summit"})
    bank.sync()
    assert is_about(bank, "login", SUMMIT), alerts(bank)

    two_banks(bank)
    bank.sync()
    assert alerts(bank) == []


@pytest.mark.parametrize("how", ["taken back", "402"])
def test_simplefin_itself_needs_someone(bank: Bank, how: str) -> None:
    """The access was taken back, or the subscription has ended. One step helps both banks."""
    two_banks(bank)
    bank.start(*BOTH)
    if how == "taken back":
        bank.tell("revoke")
    else:
        bank.tell("fail", mode=how)
    bank.sync()
    [(kind, text)] = alerts(bank)
    assert kind == "login" and RIVER in text and SUMMIT in text
    needs_token = bank.connection()["problem"]["needs_token"]
    assert needs_token is (how == "taken back")

    if how == "taken back":
        path = f"/api/connections/{bank.connection()['id']}/token"
        bank.app.send("PUT", path, {"token": bank.token()})
    else:
        bank.tell("fail", mode=None)
    bank.sync()
    assert alerts(bank) == []


def test_syncs_that_have_failed_for_two_days(bank: Bank, clock: Clock) -> None:
    bank.reports(account("Checking", "10.00"))
    bank.start("Checking")

    # The next one usually works.
    bank.tell("fail", mode="500")
    fail_to_sync(bank)
    assert alerts(bank) == []
    clock.off_for(days=1, hours=23)
    fail_to_sync(bank)
    assert alerts(bank) == []

    clock.off_for(hours=2)
    [(kind, text)] = alerts(bank)
    assert kind == "stale" and ("SimpleFIN" in text or RIVER in text)
    fail_to_sync(bank)
    assert alerts(bank) == [(kind, text)]

    # Also one that has nothing new shows that it works.
    bank.tell("fail", mode=None)
    assert bank.sync()["added"] == 0
    assert alerts(bank) == []


def test_one_bank_of_two_is_silent(bank: Bank, clock: Clock) -> None:
    """The syncs work, and bring what's new at the other one."""
    two_banks(bank)
    bank.start(*BOTH)
    silent = {"code": "con.failed", "msg": "No answer", "conn_id": "CON-river"}
    two_banks(bank, silent)
    bank.sync()
    assert alerts(bank) == []

    for days, expected in ((1, False), (1.1, True), (5, True)):
        clock.off_for(days=days)
        bank.sync()
        assert is_about(bank, "stale", RIVER) is expected, alerts(bank)
        assert bool(alerts(bank)) is expected

    two_banks(bank)
    bank.sync()
    assert alerts(bank) == []


def test_nobody_tried(bank: Bank, clock: Clock) -> None:
    """The app was off over a long weekend, or syncs are turned off."""
    bank.reports(account("Checking", "10.00"))
    bank.start("Checking")
    clock.off_for(days=5)
    assert alerts(bank) == []

    # It catches up, and there never was any trouble.
    tea = moved("1", bank.day(-1), "-1", "Tea")
    bank.reports(account("Checking", "9.00", tea))
    clock.miss_a_time()
    wait_until(bank.listed)
    assert alerts(bank) == []


def test_syncs_that_nobody_asked_for_count(bank: Bank, clock: Clock) -> None:
    """They're the ones that can fail for weeks without anyone noticing."""
    bank.reports(account("Checking", "10.00"))
    bank.start("Checking")
    bank.tell("fail", mode="500")
    clock.off_for(days=3)
    assert alerts(bank) == []
    asked = len(bank.asked())

    clock.miss_a_time()
    wait_until(lambda: alerts(bank))
    stays(lambda: len(bank.asked()), asked + 1)  # it isn't tried over and over
    assert [kind for kind, _ in alerts(bank)] == ["stale"]

    bank.tell("fail", mode=None)
    clock.miss_a_time()
    wait_until(lambda: not alerts(bank))
