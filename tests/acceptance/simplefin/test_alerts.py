"""What every page shows once a bank has stopped sending anything."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from dev.fakes.simplefin import made_up_connections

from ..conftest import LiveStack
from .bank import Bank, account, moved
from .clock import Clock, is_now, moment, stays, wait_until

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


def silent_for(days: float) -> dict[str, int]:
    """For an account: when the bank last said something about it."""
    return {"balance-date": int((datetime.now(UTC) - timedelta(days=days)).timestamp())}


def test_a_bank_that_has_gone_quiet(bank: Bank, clock: Clock) -> None:
    """One of two in the same connection. SimpleFIN knows of no problem, and every sync works."""
    two_banks(bank)
    bank.start(*BOTH)
    summit = account("Savings", "10.00", bank=SUMMIT)

    days = 0.0
    for more, expected in ((6, False), (1 + 1 / 24, True)):
        clock.off_for(days=more)
        days += more
        bank.reports(account("Checking", "10.00", **silent_for(days)), summit)
        bank.sync()
        assert bank.connection()["problem"] is None
        assert is_about(bank, "stale", RIVER) is expected, alerts(bank)
        assert bool(alerts(bank)) is expected

    two_banks(bank)
    bank.sync()
    assert alerts(bank) == []


def test_only_the_worst_about_a_bank(bank: Bank, clock: Clock) -> None:
    """It has gone quiet, then its syncs fail as well, and later the access is taken back."""
    bank.reports(account("Checking", "10.00", **silent_for(8)))
    bank.start("Checking")
    bank.sync()
    assert is_about(bank, "stale", RIVER), alerts(bank)
    quiet = alerts(bank)

    bank.tell("fail", mode="500")
    fail_to_sync(bank)
    assert alerts(bank) == quiet
    clock.off_for(days=2, hours=1)
    fail_to_sync(bank)
    assert is_about(bank, "stale", RIVER), alerts(bank)
    failed = alerts(bank)

    # They work again, and it's still quiet. By now that's two days more.
    bank.tell("fail", mode=None)
    bank.reports(account("Checking", "10.00", **silent_for(10)))
    bank.sync()
    assert is_about(bank, "stale", RIVER), alerts(bank)
    assert alerts(bank) != failed  # which was about the syncs

    bank.tell("revoke")
    bank.sync()
    assert is_about(bank, "login", RIVER), alerts(bank)


@pytest.mark.parametrize("other", ["brought in", "left out"])
def test_one_quiet_account_next_to_another(bank: Bank, other: str) -> None:
    """The bank counts as quiet once all its accounts are, also those that aren't in the books."""
    quiet = silent_for(30)
    bank.reports(account("Checking", "10.00", **quiet), account("Savings", "5.00"))
    bank.start("Checking", *(["Savings"] if other == "brought in" else []))
    bank.sync()
    assert alerts(bank) == []

    savings = account("Savings", "5.00", **silent_for(8))
    bank.reports(account("Checking", "10.00", **quiet), savings)
    bank.sync()
    assert is_about(bank, "stale", RIVER), alerts(bank)


def test_two_logins_at_one_bank(bank: Bank) -> None:
    """Such as one for each of two people. Either can go quiet, but it's one alert for the bank."""
    [river, _] = made_up_connections()
    second = {"conn_id": "CON-second"}
    bank.tell("set-state", connections=[river, river | second])

    def sync_after(checking: float, savings: float) -> list[tuple[str, str]]:
        """The alerts, with each account at its own login and silent for so many days."""
        bank.reports(
            account("Checking", "10.00", **silent_for(checking)),
            account("Savings", "5.00", **second, **silent_for(savings)),
        )
        if not bank.app.get("/api/connections")["connections"]:
            bank.start("Checking", "Savings")
        bank.sync()
        return alerts(bank)

    assert sync_after(0, 0) == []
    after_20 = sync_after(0, 20)
    assert is_about(bank, "stale", RIVER), after_20
    assert sync_after(8, 20) == after_20  # one alert, with the earlier day
    after_8 = sync_after(8, 0)
    assert is_about(bank, "stale", RIVER), after_8
    assert after_8 != after_20
    assert sync_after(0, 0) == []


@pytest.mark.parametrize("how", ["unreadable", "gone"])
def test_whats_known_about_the_banks_is_out_of_reach(
    bank: Bank, live_stack: LiveStack, how: str
) -> None:
    """While the app runs. It mustn't look as if no bank had ever been connected."""
    bank.reports(account("Checking", "10.00"))
    bank.start("Checking")
    before = bank.connection()
    folder = live_stack.connections
    away = folder.with_name("elsewhere")
    mode = folder.stat().st_mode
    if how == "unreadable":
        folder.chmod(0)
    else:
        folder.rename(away)
    try:
        for path in ("/api/connections", "/api/alerts"):
            answer = bank.app.client.get(path)
            assert answer.status_code == 503, f"{path}: {answer.text}"
            assert answer.json()["detail"]
    finally:
        if how == "unreadable":
            folder.chmod(mode)
        else:
            away.rename(folder)
    assert bank.connection() == before
    assert alerts(bank) == []


@pytest.mark.parametrize("what", ["connections", "history"])
def test_nothing_can_be_stored(
    bank: Bank, clock: Clock, live_stack: LiveStack, what: str
) -> None:
    """What the app knows about the banks, or the history of the books, has become read-only. A
    sync couldn't keep anything, so the bank isn't even asked."""
    bank.reports(account("Checking", "10.00"))
    bank.start("Checking")
    folder = (
        live_stack.connections if what == "connections" else bank.books.path / ".git"
    )
    asked = len(bank.asked())

    def press_sync() -> None:
        path = f"/api/connections/{bank.connection()['id']}/sync"
        with live_stack.client() as client:  # which may be cut off after an error
            assert not client.post(path, json={}).is_success

    def tried_since(begin: datetime) -> bool:
        last = bank.connection()["last_sync"]
        return last is not None and moment(last["at"]) >= begin

    def has_failed() -> None:
        connection = bank.connection()
        assert connection["problem"]["message"]
        last = connection["last_sync"]
        assert is_now(last["at"])
        assert (last["added"], last["left_out"]) == (0, 1)
        assert len(bank.asked()) == asked

    with read_only(folder):
        press_sync()
        has_failed()
        assert alerts(bank) == []

    # By itself, three days after the last one that worked.
    clock.off_for(days=3)
    if what == "connections":
        due = datetime.now(UTC)
        clock.settings["SYNC_TIMES"] = clock.at(due - timedelta(hours=1))
    else:
        # The app doesn't start with a history like this, so it has to be running already. One
        # that has just been tried keeps it from catching up before it's time.
        with read_only(folder):
            press_sync()
        due = datetime.now(UTC) + timedelta(seconds=80)
        due = due.replace(second=0, microsecond=0)
        clock.settings["SYNC_TIMES"] = clock.at(due)
        live_stack.restart()
    with read_only(folder):
        if what == "connections":
            live_stack.restart()
        wait_until(lambda: tried_since(due), within=100)
        has_failed()
        assert is_about(bank, "stale", RIVER), alerts(bank)
        stays(lambda: len(bank.asked()), asked)

    # It works again, and the app has been running all the time.
    bank.sync()
    assert bank.connection()["problem"] is None
    assert alerts(bank) == []


@contextmanager
def read_only(folder: Path) -> Iterator[None]:
    """With everything in it, and only for so long, so that it can be deleted afterwards."""
    modes = {path: path.stat().st_mode for path in (folder, *folder.rglob("*"))}
    try:
        for path, mode in modes.items():
            path.chmod(mode & ~0o222)
        yield
    finally:
        for path, mode in modes.items():
            path.chmod(mode)


def test_a_new_token_after_days(bank: Bank, clock: Clock) -> None:
    """It syncs without waiting for its next time, so no alert says that it hasn't for days."""
    bank.reports(account("Checking", "10.00"))
    bank.start("Checking")
    bank.tell("revoke")
    clock.off_for(days=3)
    clock.miss_a_time()
    wait_until(lambda: alerts(bank))
    assert is_about(bank, "login", RIVER), alerts(bank)

    tea = moved("1", bank.day(-1), "-1", "Tea")
    bank.reports(account("Checking", "9.00", tea))
    path = f"/api/connections/{bank.connection()['id']}/token"
    bank.app.send("PUT", path, {"token": bank.token()})

    wait_until(bank.listed, within=75)  # it may look only once a minute
    assert [entry.text for entry in bank.listed()] == ["Tea"]
    wait_until(lambda: not alerts(bank))


def test_nobody_tried(bank: Bank, clock: Clock) -> None:
    """The app was off over the holidays, or syncs are turned off."""
    bank.reports(account("Checking", "10.00"))
    bank.start("Checking")
    for _ in range(2):  # the second time, it's longer than a bank may be quiet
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
