"""An account that's shared after its bank was connected, with a made-up Plaid in memory.

Plaid lists it before its history is there, gets the last 30 days of that first, and then the rest.
All the while it says that everything is complete, because that's about the time of connecting.
"""

from __future__ import annotations

import os
import shutil
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from app.books import Books
from app.config import Settings
from app.schemas import (
    AccountCreateIn,
    BankAccountIn,
    BankAccountOut,
    BankAccountsIn,
    Kind,
)
from app.services.bank_service import Asked
from app.services.bank_sync import Banks
from app.services.connections import Shared
from app.services.history import undo_change
from app.services.plaid import Plaid, PlaidError
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parent.parent.parent
NOT_YET = "Your bank is still sending its history. Try again in a few minutes."
BANK = "Made-up Bank"


def ago(days: int) -> str:
    return str(date.today() - timedelta(days=days))


class FakePlaid:
    """One bank at Plaid, and what it has got from it so far."""

    def __init__(self) -> None:
        self.accounts = {"checking": 100}
        self.transactions: list[tuple[str, int, int]] = []  # account, amount, days ago
        self.heard = datetime.now(UTC)
        self.visited = datetime.now(UTC)
        self.is_bank_silent = False
        self.refusal: PlaidError | None = None
        self.asked = 0

    def get(self, account: str, *transactions: tuple[int, int]) -> None:
        """Plaid gets these of an account: what each adds to it, and how many days ago."""
        self.transactions += [(account, amount, days) for amount, days in transactions]
        self.heard = datetime.now(UTC)

    def answer(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.asked += 1
        if self.refusal and path in ("/item/get", "/accounts/get"):
            raise self.refusal
        if self.is_bank_silent and path == "/accounts/get":
            raise PlaidError("INSTITUTION_ERROR", "INSTITUTION_DOWN", "It's down.")
        status = {"last_successful_update": self.heard.isoformat()}
        options = body.get("options", {})
        found = [
            {
                "transaction_id": f"{account} {amount} {days}",
                "account_id": account,
                "amount": -amount,
                "iso_currency_code": "USD",
                "date": ago(days),
                "name": f"{account} {amount}",
                "pending": False,
            }
            for account, amount, days in self.transactions
            if body.get("start_date", "") <= ago(days) <= body.get("end_date", "")
            and account in options.get("account_ids", self.accounts)
        ]
        accounts = [
            {
                "account_id": name,
                "name": name.title(),
                "type": "depository",
                "subtype": name,
                "balances": {"current": balance, "iso_currency_code": "USD"},
            }
            for name, balance in self.accounts.items()
        ]
        visit = {
            "started_at": self.visited.isoformat(),
            "finished_at": datetime.now(UTC).isoformat(),
            "results": {
                "item_add_results": [
                    {"public_token": "once", "institution": {"name": BANK}}
                ]
            },
        }
        answers: dict[str, dict[str, Any]] = {
            "/link/token/create": {
                "link_token": "page",
                "hosted_link_url": "https://plaid.example/page",
                "expiration": (datetime.now(UTC) + timedelta(minutes=30)).isoformat(),
            },
            "/link/token/get": {"link_sessions": [visit]},
            "/item/public_token/exchange": {
                "access_token": "access",
                "item_id": "item",
            },
            "/item/get": {
                "item": {"institution_name": BANK},
                "status": {"transactions": status},
            },
            "/accounts/get": {"accounts": accounts},
            "/transactions/sync": {
                "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE"
            },
            "/transactions/get": {
                "accounts": accounts,
                "transactions": found[options.get("offset", 0) :],
                "total_transactions": len(found),
            },
        }
        return answers[path]


class Home:
    """The app with that bank connected, and its checking account brought in."""

    def __init__(self, folder: Path, plaid: FakePlaid) -> None:
        program = shutil.which(os.environ.get("HLEDGER_BIN") or "") or shutil.which(
            ROOT / ".local" / "bin" / "hledger"
        )
        assert program, "Run scripts/install-hledger, or set HLEDGER_BIN."
        key = folder / "key"
        key.write_bytes(Fernet.generate_key())
        self.plaid = plaid
        self.books = Books.create(folder / "books", hledger=program)
        self.settings = Settings(
            connections_dir=folder / "connections",
            fernet_key_file=key,
            plaid_history_wait_seconds=0,
        )
        self.restart()
        self.banks.start_link(None)
        [connection] = self.banks.finish_links(self.books).connections
        self.id = connection.id
        assert self.bring_in("checking").problem is None

    def restart(self, **settings: float) -> None:
        self.banks = Banks(self.settings.model_copy(update=settings))

    def share(
        self, name: str, balance: int, *, since: timedelta = timedelta(0)
    ) -> None:
        """Someone adds an account at Plaid's page, which they opened so long ago."""
        self.plaid.visited = datetime.now(UTC) - since
        self.plaid.accounts[name] = balance
        self.banks.start_link(self.id)
        [connection] = self.banks.finish_links(self.books).connections
        assert name in {at.id for at in connection.accounts}

    def bring_in(self, name: str, *, days: int = 60) -> BankAccountOut:
        new = AccountCreateIn(name=name.title(), bank=BANK, kind=Kind.SAVINGS)
        body = BankAccountsIn.model_validate(
            {"since": ago(days), "accounts": [BankAccountIn(id=name, new=new)]}
        )
        synced = self.banks.bring_in(self.books, self.id, body)
        [at] = [at for at in synced.connection.accounts if at.id == name]
        return at

    def lines(self, name: str) -> list[str]:
        account = f"Assets:{BANK}:{name.title()}"
        if account not in self.books.accounts():
            return []
        return [line for line in self.books.lines("register", account) if line.strip()]

    def balance(self, name: str) -> str:
        account = f"Assets:{BANK}:{name.title()}"
        return " ".join(
            self.books.lines("balance", account, "-N", "--format", "%(total)")
        )


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Home:
    plaid = FakePlaid()
    monkeypatch.setattr(Plaid, "_ask", lambda _, path, body: plaid.answer(path, body))
    return Home(tmp_path, plaid)


def said(at: BankAccountOut) -> str | None:
    return at.problem.message if at.problem else None


def test_it_comes_in_only_with_all_of_its_history(home: Home) -> None:
    home.share("savings", 500)
    assert said(home.bring_in("savings")) == NOT_YET

    home.plaid.get("savings", (-50, 20), (-20, 5), (-10, 2))
    assert said(home.bring_in("savings")) == NOT_YET
    assert home.lines("savings") == []

    home.plaid.get("savings", (300, 40))
    assert said(home.bring_in("savings")) is None
    assert home.balance("savings") == "500.00 USD"
    assert len(home.lines("savings")) == 5  # with the opening balance

    home.plaid.get("savings", (7, 0))
    home.plaid.accounts["savings"] = 507
    assert home.banks.sync(home.books, home.id).added == 1
    assert home.balance("savings") == "507.00 USD"


def test_the_other_accounts_go_on_meanwhile(home: Home) -> None:
    home.share("savings", 500)
    home.bring_in("savings")
    home.plaid.get("checking", (5, 0))
    home.plaid.accounts["checking"] = 105
    assert home.banks.sync(home.books, home.id).added == 1
    assert home.balance("checking") == "105.00 USD"


def test_one_without_an_older_transaction_comes_in_when_nothing_more_came(
    home: Home,
) -> None:
    home.share("savings", 500, since=timedelta(minutes=20))
    home.plaid.get("savings", (-20, 5))
    assert said(home.bring_in("savings")) == NOT_YET

    home.restart(plaid_history_quiet_seconds=0)
    assert said(home.bring_in("savings")) is None
    assert home.balance("savings") == "500.00 USD"


def test_nobody_is_stuck_if_plaid_never_gets_the_history(home: Home) -> None:
    home.plaid.heard = datetime.now(UTC) - timedelta(days=3)
    home.share("savings", 500, since=timedelta(hours=25))
    message = said(home.bring_in("savings"))
    assert message is not None
    assert "since today" in message

    assert said(home.bring_in("savings", days=0)) is None
    assert home.balance("savings") == "500.00 USD"


def test_an_account_that_was_away_for_a_while_gets_what_it_missed(home: Home) -> None:
    del home.plaid.accounts["checking"]
    home.banks.sync(home.books, home.id)
    home.share("checking", 100)
    synced = home.banks.sync(home.books, home.id)
    assert [said(at) for at in synced.connection.accounts] == [NOT_YET]

    home.plaid.get("checking", (-30, 50), (30, 1))
    home.restart(plaid_history_quiet_seconds=0)
    synced = home.banks.sync(home.books, home.id)
    assert [said(at) for at in synced.connection.accounts] == [None]


def test_bringing_it_in_since_today_and_undoing_that_does_not_end_the_waiting(
    home: Home,
) -> None:
    home.share("savings", 500)
    assert said(home.bring_in("savings", days=0)) is None
    undo_change(home.books, home.books.history(limit=1)[0].id)
    assert said(home.bring_in("savings")) == NOT_YET

    home.plaid.get("savings", (300, 40), (-20, 5))
    assert said(home.bring_in("savings")) is None
    assert len(home.lines("savings")) == 3
    assert home.balance("savings") == "500.00 USD"


def test_a_sync_that_finds_an_account_again_waits_for_what_it_missed(
    home: Home,
) -> None:
    del home.plaid.accounts["checking"]
    home.banks.sync(home.books, home.id)
    home.plaid.accounts["checking"] = 100
    home.plaid.get("checking", (-20, 1))
    synced = home.banks.sync(home.books, home.id)
    assert [said(at) for at in synced.connection.accounts] == [NOT_YET]

    home.plaid.get("checking", (20, 3))
    home.restart(plaid_history_quiet_seconds=0)
    synced = home.banks.sync(home.books, home.id)
    assert [said(at) for at in synced.connection.accounts] == [None]
    assert home.balance("checking") == "100.00 USD"


def fetch(home: Home, shared: Shared, *, days: int) -> str | None:
    """Ask Plaid for everything since then, and whether an account shared like this is complete."""
    asked = Asked(
        name=BANK,
        starts={"checking": date.today() - timedelta(days=days)},
        new=set(),
        shared={"checking": shared},
        reached={},
        known={"checking"},
        unlikely=(),
        count_request=lambda _: None,
        note_waiting=lambda: None,
    )
    answer = Plaid(home.settings).fetch("access", asked)
    problem = answer.accounts["checking"].problem
    assert (problem is None) == ("checking" in answer.complete)
    return problem.message if problem else None


def test_what_plaid_has_from_before_says_nothing_about_what_came_since(
    home: Home,
) -> None:
    now = datetime.now(UTC)
    again = Shared(began=now, found=now, gone=date.today() - timedelta(days=100))
    home.plaid.get("checking", (-7, 120), (-20, 5))
    assert fetch(home, again, days=114) == NOT_YET
    home.plaid.get("checking", (-30, 60))
    assert fetch(home, again, days=114) is None


def test_the_first_part_counts_from_when_it_may_have_been_shared(home: Home) -> None:
    now = datetime.now(UTC)
    long_ago = Shared(began=now - timedelta(days=20), found=now)
    home.plaid.get("checking", (-7, 45))
    assert fetch(home, long_ago, days=90) == NOT_YET
    home.plaid.get("checking", (-7, 60))
    assert fetch(home, long_ago, days=90) is None


def test_one_that_is_here_already_waits_without_disturbing_the_others(
    home: Home,
) -> None:
    """As Plaid may give an account another id when it's shared again."""
    del home.plaid.accounts["checking"]
    home.banks.sync(home.books, home.id)
    home.share("checking again", 100)
    home.share("savings", 500)
    home.plaid.get("savings", (300, 40))
    body = BankAccountsIn.model_validate(
        {
            "since": ago(60),
            "accounts": [
                BankAccountIn(id="checking again", account=f"Assets:{BANK}:Checking"),
                BankAccountIn(
                    id="savings",
                    new=AccountCreateIn(name="Savings", bank=BANK, kind=Kind.SAVINGS),
                ),
            ],
        }
    )
    synced = home.banks.bring_in(home.books, home.id, body)
    problems = {at.id: said(at) for at in synced.connection.accounts}
    assert problems["checking again"] == NOT_YET
    assert problems["savings"] is None
    assert home.balance("savings") == "500.00 USD"

    home.plaid.get("checking again", (-1, 40))
    body = body.model_copy(update={"accounts": body.accounts[:1]})
    synced = home.banks.bring_in(home.books, home.id, body)
    assert all(at.problem is None for at in synced.connection.accounts)


def test_a_bank_that_is_silent_just_then_does_not_undo_what_someone_did(
    home: Home,
) -> None:
    home.plaid.is_bank_silent = True
    home.banks.start_link(home.id)
    found = home.banks.finish_links(home.books)
    assert not found.gave_up
    assert not found.waiting
    assert [connection.problem is not None for connection in found.connections] == [
        True
    ]


def test_a_refusal_by_plaid_itself_is_not_tried_again_each_minute(home: Home) -> None:
    home.plaid.refusal = PlaidError("RATE_LIMIT_EXCEEDED", "RATE_LIMIT", "Too many.")
    home.banks.sync_due(home.books, datetime.now(UTC), Event())
    [connection] = home.banks.overview(home.books).connections
    assert connection.problem is not None
    assert connection.last_sync is not None

    asked = home.plaid.asked
    home.banks.sync_due(home.books, connection.last_sync.at, Event())
    assert home.plaid.asked == asked


def test_it_syncs_soon_after_a_new_login_that_works(home: Home) -> None:
    def tried() -> datetime:
        [connection] = home.banks.overview(home.books).connections
        assert connection.last_sync is not None
        return connection.last_sync.at

    home.plaid.refusal = PlaidError("ITEM_ERROR", "ITEM_LOGIN_REQUIRED", "Log in.")
    home.banks.sync(home.books, home.id)
    failed = tried()
    home.banks.start_link(home.id)
    assert home.banks.finish_links(home.books).gave_up
    home.banks.sync_due(home.books, failed, Event())
    assert tried() == failed

    home.plaid.refusal = None
    home.banks.start_link(home.id)
    home.banks.finish_links(home.books)
    home.banks.sync_due(home.books, failed, Event())
    worked = tried()
    assert worked > failed
    home.banks.sync_due(home.books, failed, Event())
    assert tried() == worked
