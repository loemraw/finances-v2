"""Syncs that nobody asks for."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from time import monotonic, sleep
from typing import Any

import httpx
import pytest

from ..conftest import LiveStack
from .bank import CARD, CHECKING, SAVINGS, SPENT, Bank, Seen, account, moved, seen
from .clock import Clock, connections, is_now, moment, stays, wait_until

SECOND = "Assets:River Bank:Second"


@pytest.fixture
def clock(bank: Bank, live_stack: LiveStack, settings: dict[str, str]) -> Clock:
    return Clock(bank, live_stack, settings)


def start(bank: Bank) -> None:
    bank.reports(account("Checking", "10.00"))
    bank.start("Checking")


def connect_second(bank: Bank) -> str:
    """Another connection, which has the same account under another name. Returns its id."""
    second = bank.connect()
    [checking] = second["accounts"]
    new = {"name": "Second", "bank": "River Bank", "kind": "checking"}
    body = {"since": bank.day(-30), "accounts": [{"id": checking["id"], "new": new}]}
    bank.app.send("POST", f"/api/connections/{second['id']}/accounts", body)
    return str(second["id"])


def buy_tea(bank: Bank) -> None:
    """Something new at the bank."""
    bank.reports(account("Checking", "9.00", moved("1", bank.day(-1), "-1", "Tea")))


def tea(bank: Bank, name: str = CHECKING) -> Seen:
    return seen(bank.day(-1), "Tea", "-1", name, SPENT)


def path_of(connection_id: str) -> str:
    return f"/api/connections/{connection_id}/sync"


def is_done(bank: Bank) -> bool:
    return not any(connection["syncing"] for connection in connections(bank))


# --- At their times --------------------------------------------------------------------------


def test_a_time_that_was_missed(bank: Bank, clock: Clock) -> None:
    start(bank)
    buy_tea(bank)
    asked = len(bank.asked())

    missed = clock.miss_a_time()
    wait_until(bank.listed)

    assert bank.listed() == [tea(bank)]
    wait_until(lambda: is_done(bank))
    connection = bank.connection()
    last = connection["last_sync"]
    assert is_now(last["at"]) and is_now(connection["synced"])
    assert (last["added"], last["moves"], last["left_out"]) == (1, 0, 0)
    assert moment(connection["next_sync"]) == clock.next(missed)

    # Once is enough, also after another start.
    clock.stack.restart()
    stays(lambda: len(bank.asked()), asked + 1)
    assert bank.connection()["last_sync"] == last

    # The next one has nothing new, so there's no trace of it in the history.
    history = bank.app.changes()
    clock.miss_a_time()
    wait_until(lambda: len(bank.asked()) == asked + 2)
    wait_until(lambda: is_done(bank))
    assert is_now(bank.connection()["last_sync"]["at"])
    assert bank.connection()["last_sync"]["added"] == 0
    assert bank.app.changes() == history
    assert bank.listed() == [tea(bank)]


def test_at_the_time_itself_and_during_another_sync(bank: Bank, clock: Clock) -> None:
    """Someone has pressed "Sync" for one of two connections just before, and it's slow."""
    start(bank)
    first = bank.connection()["id"]
    second = connect_second(bank)
    now = datetime.now(UTC)
    due = (now + timedelta(seconds=75)).replace(second=0, microsecond=0)
    later = due + timedelta(hours=3)
    clock.off_for(clock.at(later), clock.at(due))
    assert [moment(c["next_sync"]) for c in connections(bank)] == [due, due]
    buy_tea(bank)
    asked = len(bank.asked())

    # Nothing happens before it's time.
    stays(lambda: len(bank.asked()), asked, (due - datetime.now(UTC)).seconds - 5)
    bank.tell("set-state", delay=60)
    with ThreadPoolExecutor() as pool:
        pressed = pool.submit(bank.app.client.post, path_of(first), json={})
        try:
            wait_until(lambda: len(bank.asked()) == asked + 1)
            assert datetime.now(UTC) < due
            sleep((due - datetime.now(UTC)).total_seconds() + 5)
            # The other connection may have started, and this one isn't asked twice.
            assert len(bank.asked()) <= asked + 2
        finally:
            bank.tell("set-state", delay=0)
        assert pressed.result().status_code == 200, pressed.result().text

    wait_until(lambda: len(bank.listed()) == 2)
    assert sorted(bank.listed(), key=str) == [tea(bank), tea(bank, SECOND)]
    wait_until(lambda: is_done(bank))
    after = {c["id"]: c for c in connections(bank)}
    assert after[second]["last_sync"]["added"] == 1
    assert moment(after[second]["last_sync"]["at"]) >= due
    assert moment(after[second]["next_sync"]) == later


def test_what_banks_says_while_one_is_running(bank: Bank, clock: Clock) -> None:
    """Whoever started it."""
    start(bank)
    path = path_of(bank.connection()["id"])
    assert bank.connection()["syncing"] is False
    asked = len(bank.asked())
    buy_tea(bank)

    # By itself.
    bank.tell("set-state", delay=60)
    clock.miss_a_time()
    wait_until(lambda: len(bank.asked()) == asked + 1)
    assert bank.connection()["syncing"] is True
    refused = bank.app.client.post(path, json={})
    assert refused.status_code == 409, refused.text
    assert len(bank.asked()) == asked + 1
    bank.tell("set-state", delay=0)
    wait_until(lambda: is_done(bank))
    last = bank.connection()["last_sync"]
    assert last["added"] == 1
    assert bank.listed() == [tea(bank)]

    # By someone.
    bank.tell("set-state", delay=60)
    with ThreadPoolExecutor() as pool:
        pressed = pool.submit(bank.app.client.post, path, json={})
        try:
            wait_until(lambda: len(bank.asked()) == asked + 2)
            assert bank.connection()["syncing"] is True
        finally:
            bank.tell("set-state", delay=0)
        assert pressed.result().status_code == 200, pressed.result().text
    assert bank.connection()["syncing"] is False
    now = bank.connection()["last_sync"]
    assert now["added"] == 0
    assert moment(now["at"]) > moment(last["at"])


def test_turned_off(bank: Bank, clock: Clock) -> None:
    start(bank)
    buy_tea(bank)
    asked = len(bank.asked())

    clock.off_for(days=1)

    stays(lambda: len(bank.asked()), asked)
    assert bank.connection()["next_sync"] is None
    assert bank.sync()["added"] == 1  # "Sync" works as before


def test_a_connection_that_fails_doesnt_stop_the_others(
    bank: Bank, clock: Clock
) -> None:
    start(bank)
    broken = bank.connection()["id"]
    bank.tell("revoke")
    works = connect_second(bank)
    buy_tea(bank)
    asked = len(bank.asked())

    missed = clock.miss_a_time()
    wait_until(bank.listed)

    assert bank.listed() == [tea(bank, SECOND)]
    wait_until(lambda: is_done(bank))
    after = {c["id"]: c for c in connections(bank)}
    assert after[broken]["problem"] and not after[works]["problem"]
    for connection in after.values():
        assert is_now(connection["last_sync"]["at"])
        assert moment(connection["next_sync"]) == clock.next(missed)
    stays(lambda: len(bank.asked()), asked + 2)  # each has one try


def test_the_clock_was_ahead_once(bank: Bank, clock: Clock) -> None:
    """Everything the app knows about the connection is from three days in the future."""
    start(bank)
    buy_tea(bank)
    asked = len(bank.asked())

    clock.off_for(clock.at(datetime.now(UTC) - timedelta(hours=1)), days=-3)
    wait_until(bank.listed)

    assert bank.listed() == [tea(bank)]
    wait_until(lambda: is_done(bank))
    connection = bank.connection()
    assert is_now(connection["last_sync"]["at"]) and is_now(connection["synced"])
    stays(lambda: len(bank.asked()), asked + 1)  # and from now on it's as usual


def test_nothing_brought_in_yet(bank: Bank, clock: Clock) -> None:
    """There's nothing to update, and a sync would be in the way of "Bring in"."""
    bank.reports(account("Checking", "10.00"))
    bank.connect()
    asked = len(bank.asked())
    clock.miss_a_time()
    stays(lambda: len(bank.asked()), asked)
    connection = bank.connection()
    assert (connection["last_sync"], connection["next_sync"]) == (None, None)

    bank.add(bank.choices("Checking"), since=-30)

    # From now on there's something to update.
    assert bank.connection()["next_sync"]
    buy_tea(bank)
    clock.miss_a_time()
    wait_until(bank.listed)
    assert bank.listed() == [tea(bank)]


def test_every_account_is_closed(bank: Bank, clock: Clock) -> None:
    """Nothing more is expected from the bank, so it's like nothing brought in."""
    bank.reports(account("Checking", "0.00"), account("Savings", "0.00"))
    bank.start("Checking", "Savings")

    bank.app.send("PATCH", "/api/account", {"closed": bank.day(0)}, id=CHECKING)
    asked = len(bank.asked())
    clock.miss_a_time()  # there's still the other one
    wait_until(lambda: len(bank.asked()) == asked + 1)
    wait_until(lambda: is_done(bank))
    assert bank.connection()["next_sync"]

    bank.app.send("PATCH", "/api/account", {"closed": bank.day(0)}, id=SAVINGS)
    clock.miss_a_time()
    stays(lambda: len(bank.asked()), asked + 1)
    assert bank.connection()["next_sync"] is None


@pytest.mark.parametrize("syncs", ["before", "after"])
def test_the_earliest_day(bank: Bank, clock: Clock, syncs: str) -> None:
    """SimpleFIN is asked for a few weeks at a time, so this takes most of a day's requests. The
    day's two automatic syncs still have to fit."""
    old = moved("1", bank.day(-600), "-3", "Old")
    both = account("Checking", "10.00"), account("Savings", "10.00", old)
    bank.reports(*both)
    if syncs == "before":
        bank.start("Checking")
        clock.off_for(days=2)
        two_automatic_syncs(bank, clock)
    else:
        bank.connect()

    path = f"/api/connections/{bank.connection()['id']}/accounts"
    choices = bank.choices("Savings")
    asked = len(bank.asked())
    for back in range(900, 0, -1):
        body = {"since": bank.day(-back), "accounts": choices}
        answer = bank.app.client.post(path, json=body)
        if answer.status_code != 422:
            break
        assert len(bank.asked()) == asked  # it's refused before anything is asked
    assert answer.is_success, f"{back} days: {answer.status_code} {answer.text}"
    assert back > 700  # it isn't cut short by more than the two need
    assert bank.listed() == [seen(bank.day(-600), "Old", "-3", SAVINGS, SPENT)]

    if syncs == "after":
        two_automatic_syncs(bank, clock)


def two_automatic_syncs(bank: Bank, clock: Clock) -> None:
    for _ in range(2):
        asked = len(bank.asked())
        clock.miss_a_time()
        wait_until(lambda asked=asked: len(bank.asked()) == asked + 1)
        wait_until(lambda: is_done(bank))
        assert bank.connection()["problem"] is None


def test_simplefins_limit(bank: Bank, clock: Clock) -> None:
    """Those that nobody asked for count as well, and stop at the limit too. It's a limit for
    each connection, so another one goes on."""
    start(bank)
    asked = len(bank.asked())
    clock.miss_a_time()
    wait_until(lambda: len(bank.asked()) == asked + 1)
    wait_until(lambda: is_done(bank))

    path = path_of(bank.connection()["id"])
    statuses = [200]
    while statuses[-1] == 200 and len(statuses) < 25:
        refused = bank.app.client.post(path, json={})
        statuses.append(refused.status_code)
    assert statuses[-1] == 429, statuses
    # The token's exchange may count as one.
    assert 18 <= len(bank.asked()) <= 20
    now = datetime.now(UTC)
    again = moment(refused.json()["again"])
    assert now < again <= now + timedelta(hours=24)
    said = parsedate_to_datetime(refused.headers["Retry-After"])
    assert abs(again - said) <= timedelta(minutes=1)

    connect_second(bank)
    buy_tea(bank)
    asked = len(bank.asked())
    clock.miss_a_time()
    wait_until(bank.listed)
    assert bank.listed() == [tea(bank, SECOND)]
    stays(lambda: len(bank.asked()), asked + 1)
    assert all(connection["next_sync"] for connection in connections(bank))
    assert bank.app.client.post(path, json={}).status_code == 429


def test_how_many_accounts_were_left_out(bank: Bank) -> None:
    has = [account(name, "0.00") for name in ("Card", "Savings", "Loan")]
    bank.reports(account("Checking", "10.00"), *has)
    bank.start("Checking", "Card", "Savings")  # and not the loan
    broken = [
        {
            "code": "act.failed",
            "msg": "This account is missing data",
            "conn_id": "CON-river",
            "account_id": f"ACT-{name}",
        }
        for name in ("Card", "Loan")
    ]
    checking = account("Checking", "9.00", moved("1", bank.day(-1), "-1", "Tea"))
    bank.reports(checking, *has, errors=broken)

    answer = bank.sync()

    last = bank.connection()["last_sync"]
    assert is_now(last["at"]) and answer["added"] == 1
    counts = {name: answer[name] for name in ("added", "moves", "balances")}
    assert last == {"at": last["at"], **counts, "left_out": 1}

    # If the bank doesn't answer at all, it's all of them.
    bank.tell("fail", mode="500")
    synced = bank.connection()["synced"]
    path = path_of(bank.connection()["id"])
    assert bank.app.client.post(path, json={}).status_code == 502
    failed = bank.connection()["last_sync"]
    assert moment(failed["at"]) > moment(last["at"])
    assert (failed["added"], failed["left_out"]) == (0, 3)
    assert bank.connection()["synced"] == synced

    bank.tell("fail", mode=None)
    bank.reports(checking, *has)
    bank.sync()
    assert bank.connection()["last_sync"]["left_out"] == 0


# --- The app ends in the middle of one -------------------------------------------------------


@pytest.mark.parametrize("how", ["killed", "stopped"])
@pytest.mark.parametrize("by", ["someone", "itself"])
def test_the_app_ends_while_the_bank_answers(
    bank: Bank, clock: Clock, how: str, by: str
) -> None:
    changes = much_to_bring(bank)
    asked = len(bank.asked())
    bank.tell("set-state", delay=3)
    with ThreadPoolExecutor() as pool:
        if by == "someone":
            pool.submit(sync_until_it_ends, bank)
        else:
            clock.miss_a_time()
        wait_until(lambda: len(bank.asked()) == asked + 1)
        if how == "killed":
            clock.stack.stop(at_once=True)
        else:
            assert clock.stack.stop(timeout=30), "it didn't end by itself"
    bank.tell("set-state", delay=0)

    clock.settings["SYNC_TIMES"] = ""
    clock.stack.restart()
    if by == "itself":
        assert bank.connection()["syncing"] is False
    all_or_nothing(bank, changes)


@pytest.mark.parametrize("part", ["bank.journal", "transactions"])
def test_the_app_is_killed_while_it_writes(
    bank: Bank, live_stack: LiveStack, part: str
) -> None:
    """A sync replaces several files. It's killed right after one of them."""
    changes = much_to_bring(bank)
    year = f"transactions/{bank.day(-1)[:4]}.journal"
    file = bank.books.path / (year if part == "transactions" else part)
    before = file.stat().st_ino
    with ThreadPoolExecutor() as pool:
        pool.submit(sync_until_it_ends, bank)
        deadline = monotonic() + 20
        while file.stat().st_ino == before and monotonic() < deadline:
            pass  # a pause here would miss the moment
        live_stack.stop(at_once=True)
    assert file.stat().st_ino != before

    live_stack.restart()
    all_or_nothing(bank, changes)


def sync_until_it_ends(bank: Bank) -> None:
    with suppress(httpx.HTTPError):
        bank.app.client.post(path_of(bank.connection()["id"]), json={})


def much_to_bring(bank: Bank) -> int:
    """The next sync brings 30 transactions for two accounts. Returns how many changes the
    history has before it."""
    bank.reports(account("Checking", "10.00"), account("Card", "0.00"))
    bank.start("Checking", "Card")
    bank.reports(
        account("Checking", "-10.00", *(cup(bank, n) for n in range(20))),
        account("Card", "-10.00", *(cup(bank, n) for n in range(20, 30))),
    )
    return len(bank.app.changes())


def cup(bank: Bank, number: int) -> dict[str, Any]:
    return moved(f"{number}", bank.day(-1), "-1", f"Tea {number:02}")


def all_or_nothing(bank: Bank, changes: int) -> None:
    everything = [
        seen(bank.day(-1), f"Tea {n:02}", "-1", CHECKING if n < 20 else CARD, SPENT)
        for n in range(30)
    ]
    assert bank.app.get("/api/book")["problem"] is None
    bank.books.check()
    came = bank.listed()
    assert came in ([], everything)
    # It's one change, and none that looks as if someone had made it by hand.
    history = bank.app.changes()
    assert len(history) == changes + bool(came)
    assert not came or "Sync" in history[0]["message"]

    assert bank.sync()["added"] == len(everything) - len(came)
    assert bank.listed() == everything
    assert bank.sync()["added"] == 0
