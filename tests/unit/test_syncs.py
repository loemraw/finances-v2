"""Syncs that happen by themselves, and what's said about them, with the stand-in for SimpleFIN."""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.config import Settings
from app.main import create_app
from app.services.connections import MOST_REQUESTS, Connections, Kept
from app.services.simplefin import SimpleFin
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dev.fakes.simplefin import made_up_accounts, made_up_connections

SINCE = str(date.today() - timedelta(days=30))
# Always on another day than now, or else a while ago.
TIMES = "00:00,12:00"
KINDS = {"River Bank": "checking", "Summit Investments": "investments"}

type Start = Callable[..., AbstractContextManager[TestClient]]


class Bank:
    """A connection to the stand-in, and the files that the app keeps about it."""

    def __init__(self, bridge: httpx.Client, folder: Path) -> None:
        self.bridge = bridge
        self.folder = folder

    def set(self, **state: object) -> None:
        self.bridge.post("/_control/set-state", json=state).raise_for_status()

    def fail(self, mode: str | None) -> None:
        self.bridge.post("/_control/fail", json={"mode": mode}).raise_for_status()

    def asked(self) -> int:
        requests = self.bridge.get("/_control/requests").json()["requests"]
        return sum(request["path"] == "/accounts" for request in requests)

    def connect(self, app: TestClient, *names: str) -> str:
        """Connect it, and bring in the accounts with these names."""
        token = self.bridge.post("/_control/token", json={}).json()["token"]
        connection = app.post(
            "/api/connections/simplefin", json={"token": token}
        ).json()
        accounts = [
            {
                "id": at["id"],
                "new": {
                    "name": at["name"],
                    "bank": at["bank"],
                    "kind": KINDS[at["bank"]],
                },
            }
            for at in connection["accounts"]
            if any(name in at["name"] for name in names)
        ]
        if accounts:
            path = f"/api/connections/{connection['id']}/accounts"
            brought = app.post(path, json={"since": SINCE, "accounts": accounts})
            assert brought.status_code == 200, brought.text
        return str(connection["id"])

    def let_time_pass(self, **by: float) -> None:
        """Move every moment that the app has kept into the past."""

        def earlier(match: re.Match[str]) -> str:
            moment = datetime.fromisoformat(match[0]) - timedelta(**by)
            return moment.isoformat().replace("+00:00", "Z")

        for file in self.folder.glob("*.json"):
            text = file.read_text()
            file.write_text(re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+Z", earlier, text))


@pytest.fixture()
def bank(bridge: httpx.Client, tmp_path: Path) -> Bank:
    return Bank(bridge, tmp_path / "connections")


@pytest.fixture()
def start(bank: Bank, tmp_path: Path, hledger: str) -> Start:
    key = tmp_path / "key"
    key.write_bytes(Fernet.generate_key())

    def start(sync_times: str = "") -> AbstractContextManager[TestClient]:
        settings = Settings(
            books_dir=tmp_path / "books",
            connections_dir=bank.folder,
            fernet_key_file=key,
            hledger_bin=hledger,
            simplefin_base_url=str(bank.bridge.base_url).rstrip("/"),
            sync_times=sync_times,
        )
        return TestClient(create_app(settings))

    return start


def connections(app: TestClient) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = app.get("/api/connections").json()["connections"]
    return found


def alerts(app: TestClient) -> list[tuple[str, str]]:
    found = app.get("/api/alerts").json()["alerts"]
    ids = {connection["id"] for connection in connections(app)}
    assert {alert["connection"] for alert in found} <= ids
    return [(alert["kind"], alert["text"]) for alert in found]


def wait_until(is_so: Callable[[], bool]) -> None:
    until = time.monotonic() + 20
    while not is_so():
        assert time.monotonic() < until, "It didn't happen."
        time.sleep(0.05)


def test_what_was_missed_is_synced_once_after_starting(
    bank: Bank, start: Start
) -> None:
    with start() as app:
        bank.connect(app, "Checking", "Brokerage")
        before = connections(app)[0]
        assert before["next_sync"] is None
        assert before["last_sync"]["at"] == before["synced"]
        assert before["last_sync"]["added"] > 0
        history = app.get("/api/history").json()
    asked = bank.asked()

    with start(TIMES) as app:  # nothing was missed yet
        time.sleep(0.5)
        assert bank.asked() == asked
    bank.let_time_pass(days=1)
    with start(TIMES) as app:
        wait_until(lambda: bool(connections(app)[0]["synced"] >= before["synced"]))
        after = connections(app)[0]
        assert after["syncing"] is False
        assert after["last_sync"] == {
            "at": after["synced"],
            "added": 0,
            "moves": 0,
            "balances": 0,
            "left_out": 0,
        }
        coming = datetime.fromisoformat(after["next_sync"])
        assert timedelta() < coming - datetime.now(UTC) <= timedelta(hours=12)
        assert app.get("/api/history").json() == history
    asked = bank.asked()
    with start(TIMES) as app:
        time.sleep(0.5)
        assert bank.asked() == asked


def test_connections_keep_the_order_they_came_in(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_bytes(Fernet.generate_key())
    connections = Connections(Settings(connections_dir=tmp_path, fernet_key_file=key))
    made = [
        connections.add("access", Kept(provider="simplefin", name="River Bank"))
        for _ in range(20)
    ]
    assert connections.ids() == made


def test_one_that_fails_stops_no_other_and_is_not_tried_again(
    bank: Bank, start: Start
) -> None:
    with start() as app:
        broken = bank.connect(app, "Checking")
        bank.connect(app, "Savings")
    (bank.folder / f"{broken}.access").write_text("nonsense")
    bank.let_time_pass(days=1)
    before = bank.asked()

    with start(TIMES) as app:
        wait_until(lambda: bank.asked() > before)
        wait_until(lambda: not any(one["syncing"] for one in connections(app)))
        first, second = connections(app)
        assert "FERNET_KEY_FILE" in first["problem"]["message"]
        assert first["last_sync"]["at"] > first["synced"]
        assert (first["last_sync"]["added"], first["last_sync"]["left_out"]) == (0, 1)
        assert second["problem"] is None
        assert second["last_sync"]["left_out"] == 0
        assert alerts(app) == []


def test_a_sync_that_is_running_is_shown_and_finished_before_stopping(
    bank: Bank, start: Start
) -> None:
    with start() as app:
        bank.connect(app, "Checking")
        before = connections(app)[0]
    asked = bank.asked()
    bank.let_time_pass(days=1)
    bank.set(delay=1.5)
    with start(TIMES) as app:
        wait_until(lambda: bool(connections(app)[0]["syncing"]))
        refused = app.post(f"/api/connections/{before['id']}/sync")
        assert refused.status_code == 409
        wait_until(lambda: bank.asked() > asked)  # so it's stopped in the middle
    bank.set(delay=0)
    assert bank.asked() == asked + 1
    with start() as app:
        assert bank.asked() == asked + 1
        assert connections(app)[0]["synced"] > before["synced"]


def test_one_by_hand_is_shown_too(bank: Bank, start: Start) -> None:
    with start() as app:
        path = f"/api/connections/{bank.connect(app, 'Checking')}/sync"
        bank.set(delay=1)
        answers: list[httpx.Response] = []
        thread = threading.Thread(target=lambda: answers.append(app.post(path)))
        thread.start()
        wait_until(lambda: bool(connections(app)[0]["syncing"]))
        thread.join()
        assert answers[0].json()["connection"]["syncing"] is False
        assert answers[0].json()["connection"] == connections(app)[0]


def test_too_many_requests_say_when_it_works_again(bank: Bank, start: Start) -> None:
    with start() as app:
        connection = bank.connect(app, "Checking")
    bank.let_time_pass(days=1)
    with start() as app:
        file = bank.folder / f"{connection}.json"
        kept = json.loads(file.read_text())
        first = datetime.now(UTC) - timedelta(hours=20)
        kept["requests"] = [
            (first + timedelta(minutes=n)).isoformat() for n in range(20)
        ]
        file.write_text(json.dumps(kept))
        before = connections(app)
        refused = app.post(f"/api/connections/{connection}/sync")
        assert refused.status_code == 429
        assert refused.json()["again"].endswith("Z")
        assert datetime.fromisoformat(refused.json()["again"]) == first + timedelta(
            days=1
        )
        assert connections(app) == before
    asked = bank.asked()
    # One that comes by itself also counts. It's tried again later, so nothing is noted.
    with start(TIMES) as app:
        time.sleep(0.5)
        assert bank.asked() == asked
        assert connections(app)[0]["last_sync"] == before[0]["last_sync"]
        assert connections(app)[0]["problem"] is None


def test_failing_for_days_shows_everywhere_and_ends(bank: Bank, start: Start) -> None:
    with start() as app:
        path = f"/api/connections/{bank.connect(app, 'Checking', 'Brokerage')}/sync"
        bank.fail("500")
        assert app.post(path).status_code == 502
        failed = connections(app)[0]
        assert "HTTP 500" in failed["problem"]["message"]
        assert failed["last_sync"]["left_out"] == 2
        assert alerts(app) == []

    bank.let_time_pass(days=3)
    with start() as app:
        assert alerts(app) == [
            ("stale", "River Bank hasn't synced for 3 days."),
            ("stale", "Summit Investments hasn't synced for 3 days."),
        ]
        bank.fail(None)
        assert app.post(path).json()["connection"]["problem"] is None
        assert alerts(app) == []

    bank.let_time_pass(days=3)
    with start() as app:
        assert alerts(app) == []  # nobody tried


def test_only_the_bank_that_sends_nothing_has_an_alert(
    bank: Bank, start: Start
) -> None:
    def error(code: str, **about: str) -> list[dict[str, str]]:
        return [{"code": code, "msg": "Something is wrong", **about}]

    with start() as app:
        connection = bank.connect(app, "Checking", "Savings", "Brokerage")
        path = f"/api/connections/{connection}/sync"
        checking = connections(app)[0]["accounts"][0]["id"].partition(":")[2]
    for about, expected in (
        ({"conn_id": "CON-river"}, "River Bank hasn't synced for 4 days."),
        (
            {"conn_id": "CON-river", "account_id": checking},
            "Some accounts at River Bank haven't synced for 4 days.",
        ),
    ):
        bank.let_time_pass(days=2)
        with start() as app:
            bank.set(errlist=error("con.failed", **about))
            app.post(path)
        bank.let_time_pass(days=2)
        with start() as app:
            left_out = app.post(path).json()["connection"]["last_sync"]["left_out"]
            assert left_out == (1 if "account_id" in about else 2)
            assert alerts(app) == [("stale", expected)]
            bank.set(errlist=[])
            app.post(path)
            assert alerts(app) == []

            bank.set(errlist=error("con.auth", **about))
            app.post(path)
            assert alerts(app) == [("login", "River Bank needs you to log in again.")]
            bank.set(errlist=[])
            app.post(path)


@pytest.mark.parametrize(
    ("status", "says"),
    [("403", "a new setup token"), ("402", "subscription has ended")],
)
def test_what_only_the_person_can_do_shows_at_once(
    bank: Bank, start: Start, status: str, says: str
) -> None:
    with start() as app:
        path = f"/api/connections/{bank.connect(app, 'Checking', 'Brokerage')}/sync"
        for mode in (status, "500"):  # a failure after that doesn't hide it
            bank.fail(mode)
            app.post(path)
            [(kind, text)] = alerts(app)
            assert kind == "login"
            assert "River Bank and Summit Investments" in text  # one step helps both
            assert says in text
            assert connections(app)[0]["problem"]["needs_token"] is (status == "403")
        bank.fail(None)
        app.post(path)
        assert alerts(app) == []


def test_a_closed_account_is_no_reason(bank: Bank, start: Start) -> None:
    with start() as app:
        connection = bank.connect(app, "Checking")
        account = connections(app)[0]["accounts"][0]["account"]
        journal = next((bank.folder.parent / "books").glob("accounts.journal"))
        journal.write_text(
            journal.read_text().replace("synced:", "closed:2026-01-01, synced:")
        )
        assert account in journal.read_text()
        bank.set(
            errlist=[{"code": "con.auth", "msg": "Log in", "conn_id": "CON-river"}]
        )
        app.post(f"/api/connections/{connection}/sync")
        assert alerts(app) == []
        assert connections(app)[0]["last_sync"]["left_out"] == 0


def test_a_clock_that_was_ahead_stops_nothing(bank: Bank, start: Start) -> None:
    with start() as app:
        path = f"/api/connections/{bank.connect(app, 'Checking')}/sync"
    bank.let_time_pass(days=-30)
    asked = bank.asked()
    bank.fail("500")
    with start(TIMES) as app:
        wait_until(lambda: bank.asked() > asked)
        wait_until(lambda: not connections(app)[0]["syncing"])
        assert datetime.fromisoformat(connections(app)[0]["last_sync"]["at"]) <= (
            datetime.now(UTC)
        )
    # And nothing says that one worked after this.
    bank.let_time_pass(days=3)
    with start() as app:
        assert app.post(path).status_code == 502
        assert alerts(app) == [("stale", "River Bank hasn't synced for 3 days.")]


def test_requests_from_a_clock_that_was_ahead_end_after_a_day(
    bank: Bank, start: Start
) -> None:
    with start() as app:
        connection = bank.connect(app, "Checking")
        path = f"/api/connections/{connection}/sync"
        file = bank.folder / f"{connection}.json"
        kept = json.loads(file.read_text())
        ahead = datetime.now(UTC) + timedelta(days=300)
        kept["requests"] = [ahead.isoformat()] * MOST_REQUESTS
        file.write_text(json.dumps(kept))
        assert app.post(path).status_code == 429
    bank.let_time_pass(days=1)
    with start() as app:
        assert app.post(path).status_code == 200


@contextmanager
def read_only(folder: Path) -> Iterator[None]:
    folders = [folder, *(path for path in folder.rglob("*") if path.is_dir())]
    before = [path.stat().st_mode for path in folders]
    for path in folders:
        path.chmod(0o500)
    try:
        yield
    finally:
        for path, mode in zip(folders, before, strict=True):
            path.chmod(mode)


@pytest.mark.parametrize("folder", ["connections", "books/.git"])
def test_one_that_can_store_nothing_counts_as_failed(
    bank: Bank,
    start: Start,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    folder: str,
) -> None:
    with start() as app:
        path = f"/api/connections/{bank.connect(app, 'Checking', 'Savings')}/sync"
        connection = connections(app)[0]["id"]
    bank.let_time_pass(days=3)
    asked = bank.asked()
    with start() as app, read_only(tmp_path / folder):
        assert isinstance(app.app, FastAPI)
        state = app.app.state
        state.banks.sync_due(state.books, datetime.now(UTC), threading.Event())
        failed = connections(app)[0]
        assert "Permission denied" in failed["problem"]["message"]
        assert failed["last_sync"]["at"] > failed["synced"]
        assert failed["last_sync"]["left_out"] == 2
        assert alerts(app) == [("stale", "River Bank hasn't synced for 3 days.")]
        assert app.post(path).status_code == 503  # one by hand says it as well
        assert bank.asked() == asked
    assert "Permission denied" in caplog.text
    assert connection not in caplog.text

    with start() as app:
        assert app.post(path).json()["connection"]["problem"] is None
        assert alerts(app) == []


def test_a_bank_that_has_gone_quiet_has_an_alert(bank: Bank, start: Start) -> None:
    def hear(**days_ago: int) -> date:
        """Say when the bank last sent something for each account."""
        accounts = made_up_accounts(time.time())
        days_ago = {"card": days_ago["checking"]} | days_ago
        for account in accounts:
            for name, days in days_ago.items():
                if name in account["name"].lower():
                    account["balance-date"] = int(time.time()) - days * 24 * 60 * 60
        bank.set(accounts=accounts)
        return date.today() - timedelta(days=min(days_ago.values()))

    with start() as app:
        path = f"/api/connections/{bank.connect(app, 'Checking', 'Savings')}/sync"
        for days_ago in ({"checking": 30, "savings": 1}, {"checking": 6, "savings": 6}):
            hear(**days_ago)
            app.post(path)
            assert alerts(app) == []

        day = hear(checking=8, savings=9)
        assert alerts(app) == []  # nobody has asked since
        app.post(path)
        year = "" if day.year == date.today().year else f", {day.year}"
        assert alerts(app) == [
            (
                "stale",
                f"River Bank hasn't sent anything since {day:%b} {day.day}{year}.",
            )
        ]
        assert connections(app)[0]["problem"] is None

        for heard in ({"savings": 0}, {"savings": 8, "card": 0}):  # that one isn't here
            hear(checking=8, savings=8)
            app.post(path)
            assert len(alerts(app)) == 1
            hear(checking=8, **heard)
            app.post(path)
            assert alerts(app) == []


def test_a_quiet_login_is_not_hidden_by_another_one_at_the_same_bank(
    bank: Bank, start: Start
) -> None:
    def hear(**days_ago: int) -> None:
        """Say when each of two logins, for checking and for savings, last sent anything."""
        logins = [
            made_up_connections()[0] | {"conn_id": f"CON-{name}"} for name in days_ago
        ]
        accounts = [
            account
            | {
                "conn_id": f"CON-{name}",
                "balance-date": int(time.time()) - days * 24 * 60 * 60,
            }
            for name, days in days_ago.items()
            for account in made_up_accounts(time.time())
            if name in account["id"]
        ]
        bank.set(connections=logins, accounts=accounts)

    hear(checking=8, savings=0)
    with start() as app:
        path = f"/api/connections/{bank.connect(app, 'Checking', 'Savings')}/sync"
        [(kind, text)] = alerts(app)
        assert kind == "stale"
        assert text.startswith("River Bank hasn't sent anything since ")
        one = text

        hear(checking=8, savings=9)
        app.post(path)
        [(_, both)] = alerts(app)  # still one for the bank, since the first day
        assert both != one

        hear(checking=0, savings=0)
        app.post(path)
        assert alerts(app) == []


@pytest.mark.parametrize("is_gone", [False, True])
def test_a_folder_that_cannot_be_read_does_not_look_empty(
    bank: Bank, start: Start, caplog: pytest.LogCaptureFixture, is_gone: bool
) -> None:
    aside = bank.folder.with_name("aside")
    with start() as app:
        assert connections(app) == []  # a new app has none
        assert not caplog.records
        bank.connect(app, "Checking")
        if is_gone:
            bank.folder.rename(aside)
        else:
            bank.folder.chmod(0o000)
        try:
            why = "No such file or directory" if is_gone else "Permission denied"
            for path in ("/api/connections", "/api/alerts"):
                refused = app.get(path)
                assert refused.status_code == 503
                assert why in refused.json()["detail"]
            assert why in caplog.text
            token = bank.bridge.post("/_control/token", json={}).json()["token"]
            path = "/api/connections/simplefin"
            assert app.post(path, json={"token": token}).status_code == 503
        finally:
            if is_gone:
                assert not bank.folder.exists()  # no empty one took its place
                aside.rename(bank.folder)
            else:
                bank.folder.chmod(0o700)
        assert len(connections(app)) == 1
        # The token wasn't used up.
        assert app.post(path, json={"token": token}).status_code == 201


def test_one_with_nothing_brought_in_does_not_sync_by_itself(
    bank: Bank, start: Start
) -> None:
    with start() as app:
        bank.connect(app)
    asked = bank.asked()
    with start(TIMES) as app:
        time.sleep(0.5)
        assert bank.asked() == asked
        [connection] = connections(app)
        assert connection["last_sync"] is None
        assert connection["next_sync"] is None  # so nobody waits for it

        new = {"name": "Checking", "bank": "River Bank", "kind": "checking"}
        account = {"id": connection["accounts"][0]["id"], "new": new}
        path = f"/api/connections/{connection['id']}/accounts"
        brought = app.post(path, json={"since": SINCE, "accounts": [account]}).json()
        assert brought["connection"]["next_sync"] is not None
        assert connections(app) == [brought["connection"]]


def test_the_earliest_day_leaves_room_for_the_syncs_of_a_day(
    bank: Bank, start: Start
) -> None:
    with start() as app:
        connection = bank.connect(app)
        [checking] = [
            at["id"]
            for at in connections(app)[0]["accounts"]
            if "Checking" in at["name"]
        ]
        new = {"name": "Checking", "bank": "River Bank", "kind": "checking"}
        body = {
            "since": str(date.today() - SimpleFin.furthest),
            "accounts": [{"id": checking, "new": new}],
        }
        path = f"/api/connections/{connection}"
        assert app.post(f"{path}/accounts", json=body).status_code == 200
        for _ in range(2):
            assert app.post(f"{path}/sync").status_code == 200


def test_it_syncs_soon_after_a_new_token(bank: Bank, start: Start) -> None:
    with start() as app:
        connection = bank.connect(app, "Checking")
    bank.let_time_pass(days=3)
    bank.bridge.post("/_control/revoke").raise_for_status()
    with start(TIMES) as app:
        wait_until(lambda: [kind for kind, _ in alerts(app)] == ["login"])
        token = bank.bridge.post("/_control/token", json={}).json()["token"]
        path = f"/api/connections/{connection}/token"
        assert app.put(path, json={"token": token}).json()["problem"] is None
        assert alerts(app) == []
        before = connections(app)[0]["synced"]
    with start(TIMES) as app:  # which is sooner than its next minute
        wait_until(lambda: bool(connections(app)[0]["synced"] > before))
        assert alerts(app) == []
