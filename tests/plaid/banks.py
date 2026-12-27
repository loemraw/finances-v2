"""What these tests use: being the person at Plaid's page, and asking the app and the sandbox."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from tests.acceptance.conftest import LiveStack
from tests.acceptance.driver import number
from tests.acceptance.simplefin.bank import EARNED, SPENT, Bank, Seen, in_order, seen

__all__ = ["EARNED", "SPENT", "in_order", "seen"]  # for the tests

PLATYPUS = "First Platypus Bank"
TARTAN = "Tartan Bank"
INSTITUTIONS = {PLATYPUS: "ins_109508", TARTAN: "ins_109511"}

CHECKING = f"Assets:{PLATYPUS}:Checking"
SAVINGS = f"Assets:{PLATYPUS}:Savings"
CARD = f"Liabilities:{PLATYPUS}:Card"
MORTGAGE = f"Liabilities:{PLATYPUS}:Mortgage"
BROKERAGE = f"Assets:{PLATYPUS}:Brokerage"
OTHER_CHECKING = f"Assets:{TARTAN}:Travel"

OPENING = "Equity:Opening balances"
WAIT = "PLAID_HISTORY_WAIT_SECONDS"
QUIET = "PLAID_HISTORY_QUIET_SECONDS"
STILL_COMING = "Your bank is still sending its history. Try again in a few minutes."

# What someone chooses for each account: a new one, or the id of one that's here.
Choices = Mapping[str, str | None]


# --- A bank with figures of our own -----------------------------------------------------------


def account(
    name: str, kind: str, balance: float, *transactions: dict[str, Any], **more: Any
) -> dict[str, Any]:
    """As the sandbox's "user_custom" takes it. What's owed is positive."""
    subtype = {"depository": "checking", "credit": "credit card", "loan": "mortgage"}
    return {
        "type": kind,
        "subtype": subtype.get(kind, "brokerage"),
        "starting_balance": balance,
        "meta": {"name": name, "official_name": f"{name} account"},
        "transactions": list(transactions),
    } | more


def left(
    amount: float, text: str, happened: str, posted: str | None = None
) -> dict[str, Any]:
    """Money that left the account, or came in if it's negative. That's how Plaid counts."""
    return {
        "date_transacted": happened,
        "date_posted": posted or happened,
        "amount": amount,
        "description": text,
        "currency": "USD",
    }


def shares(symbol: str, count: float, price: float) -> dict[str, Any]:
    return {
        "institution_price": price,
        "quantity": count,
        "currency": "USD",
        "security": {"ticker_symbol": symbol, "name": symbol, "currency": "USD"},
    }


# --- The app and the sandbox ------------------------------------------------------------------


class Between:
    """What stands between the app and the sandbox."""

    def __init__(self, control: httpx.Client) -> None:
        self._control = control

    @property
    def url(self) -> str:
        return str(self._control.base_url).rstrip("/")

    def tell(self, action: str, **body: Any) -> dict[str, Any]:
        response = self._control.post(f"/_control/{action}", json=body)
        # Its answers never hold a secret, but the sandbox's might.
        assert response.is_success, f"{action} {sorted(body)}: {response.status_code}"
        answer: dict[str, Any] = response.json()
        return answer

    def ask(self, path: str, bank: int = -1, **body: Any) -> dict[str, Any]:
        """The sandbox's own answer about a bank, with exact numbers."""
        response = self.try_to_ask(path, bank, **body)
        assert response.is_success, f"{path}: {self.error(response)}"
        answer: dict[str, Any] = json.loads(response.text, parse_float=Decimal)
        return answer

    def try_to_ask(self, path: str, bank: int = -1, **body: Any) -> httpx.Response:
        question = {"path": path, "bank": bank, "body": body}
        return self._control.post("/_control/ask", json=question)

    @staticmethod
    def error(response: httpx.Response) -> str:
        return str(response.json().get("error_code"))

    def person(self, does: str, **how: Any) -> None:
        self.tell("person", does=does, **how)

    def logs_in(self, bank: str, *accounts: dict[str, Any], **how: Any) -> None:
        """Someone picks this bank and logs in, at the page the app opened last."""
        if accounts:
            text = json.dumps({"override_accounts": accounts})
            how |= {"user": "user_custom", "password": text}
        self.person("connect", institution=INSTITUTIONS[bank], **how)

    def fails(self, code: str, **how: Any) -> None:
        self.tell("fail", code=code, **how)

    def works(self) -> None:
        self.tell("reset")

    def history(self, bank: int = -1) -> str:
        answer = self.ask("/transactions/sync", bank, count=1)
        return str(answer["transactions_update_status"])

    def wait_for_history(self, bank: int = -1) -> None:
        deadline = time.monotonic() + 90
        while self.history(bank) != "HISTORICAL_UPDATE_COMPLETE":
            assert time.monotonic() < deadline, "The sandbox sends no history."
            time.sleep(0.5)

    def transactions(self, since: str, until: str, bank: int = -1) -> list[Any]:
        found: list[Any] = []
        while True:
            options = {
                "count": 500,
                "offset": len(found),
                "include_original_description": True,
            }
            answer = self.ask(
                "/transactions/get",
                bank,
                start_date=since,
                end_date=until,
                options=options,
            )
            found += answer["transactions"]
            if len(found) >= answer["total_transactions"]:
                return found

    def ids(self, since: str, until: str, bank: int = -1) -> dict[str, str]:
        """The id of each transaction by its text, if only one has it."""
        return {
            t["name"]: t["transaction_id"]
            for t in self.transactions(since, until, bank)
        }

    def secrets_in(self, text: str) -> list[str]:
        """Which kinds of the secrets it knows are there."""
        found: list[str] = self.tell("holds", text=text)["found"]
        return found

    def remove_all(self) -> None:
        for bank in range(50):
            response = self.try_to_ask("/item/remove", bank)
            if "error" in response.json():  # it knows no more of them
                return


@dataclass(frozen=True)
class Banks(Bank):
    """An app that reaches SimpleFIN's stand-in and, through `plaid`, the sandbox."""

    plaid: Between
    stack: LiveStack
    heard: list[str]  # everything the app has answered

    def connection(self, provider: str = "simplefin") -> dict[str, Any]:
        [found] = [c for c in self.connections() if c["provider"] == provider]
        return found

    def connections(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self.app.get("/api/connections")["connections"]
        return found

    def at(self, bank: str) -> dict[str, Any]:
        """The connection to this bank."""
        [found] = [c for c in self.connections() if c["name"] == bank]
        return found

    def waiting(self) -> bool:
        return bool(self.app.get("/api/connections")["plaid"]["waiting"])

    # Plaid's page

    def open_page(self, connection: str | None = None) -> str:
        body = {"connection": connection}
        path = "/api/connections/plaid/links"
        return str(self.app.send("POST", path, body, status=201)["url"])

    def finish(self) -> dict[str, Any]:
        path = "/api/connections/plaid/links/finish"
        answer: dict[str, Any] = self.app.send("POST", path, {})
        return answer

    def connect_at(
        self, bank: str, *accounts: dict[str, Any], **how: Any
    ) -> dict[str, Any]:
        self.open_page()
        self.plaid.logs_in(bank, *accounts, **how)
        [connection] = self.finish()["connections"]
        assert connection["name"] == bank
        found: dict[str, Any] = connection
        return found

    # Accounts

    def chosen(self, bank: str, choices: Choices) -> list[dict[str, Any]]:
        """ "Add it" as the bank says it is, or "It's already here"."""
        known = {a["name"]: a for a in self.at(bank)["accounts"]}
        chosen = []
        for name, here in choices.items():
            at = known[name]
            new = {key: at[key] for key in ("name", "bank", "kind", "last4")}
            choice = {"account": here} if here else {"new": new}
            chosen.append({"id": at["id"], **choice})
        return chosen

    def bring_in(
        self, bank: str, choices: Choices, *, since: int = -30
    ) -> dict[str, Any]:
        body = {"since": self.day(since), "accounts": self.chosen(bank, choices)}
        path = f"/api/connections/{self.at(bank)['id']}/accounts"
        answer: dict[str, Any] = self.app.send("POST", path, body)
        return answer

    def sync_at(self, bank: str) -> dict[str, Any]:
        path = f"/api/connections/{self.at(bank)['id']}/sync"
        answer: dict[str, Any] = self.app.send("POST", path, {}, status=200)
        return answer

    def sync_refused(self, bank: str, status: int) -> str:
        """What's wrong with Plaid itself or on the way there. Nothing changes, except for
        what Banks says about the last sync and what went wrong. A login that was
        needed before still is."""
        before = self.connections()
        [connection] = [c for c in before if c["name"] == bank]
        path = f"/api/connections/{connection['id']}/sync"
        says = self.app.refused("POST", path, {}, status=status)
        now = self.at(bank)
        ours = [a for a in connection["accounts"] if a["account"]]
        nothing = {"added": 0, "moves": 0, "balances": 0, "left_out": len(ours)}
        last, failed = connection["last_sync"], now["last_sync"]
        assert failed == {"at": failed["at"], **nothing}
        assert last is None or failed["at"] > last["at"]
        problem = now["problem"]
        if (connection["problem"] or {}).get("needs_login"):
            assert problem == connection["problem"]
        else:
            assert problem["message"]
            no_step = {"url": None, "needs_login": False, "needs_token": False}
            assert problem == {"message": problem["message"], **no_step}
        connection |= {"last_sync": failed, "problem": problem}
        assert self.connections() == before
        return says

    def disconnect(self, bank: str) -> str | None:
        """What there is to know about it, if there's anything."""
        path = f"/api/connections/{self.at(bank)['id']}"
        answer = self.app.send("DELETE", path, None)
        return str(answer["note"]) if answer else None

    def nothing_leaked(self) -> None:
        """No secret is in an answer, the log, the books, their history or any other file."""
        places = {
            "an answer": "\n".join(self.heard).encode(),
            "the log": self.stack.log_path.read_bytes(),
            "the history": self.books.everything_in_git(),
        } | {
            str(path): path.read_bytes()
            for path in self.stack.workdir.rglob("*")
            if path.is_file()
        }
        for place, content in places.items():
            found = self.plaid.secrets_in(content.decode("utf-8", errors="replace"))
            assert not found, f"{place} has {found}"

    # What's to be there, from what the sandbox answers

    def expected(
        self, accounts: Mapping[str, str], bank: int, *, since: int = -30
    ) -> list[Seen]:
        """Each transaction to review. `accounts` has the one in the books by the bank's name."""
        about = self.plaid.ask("/accounts/get", bank)["accounts"]
        books_of = {a["account_id"]: accounts.get(a["name"]) for a in about}
        listed = []
        for sent in self.plaid.transactions(self.day(since), self.day(0), bank):
            account_id = books_of[sent["account_id"]]
            if account_id and not sent["pending"]:
                amount = -Decimal(sent["amount"])
                day = sent["authorized_date"] or sent["date"]
                other = EARNED if amount > 0 else SPENT
                listed.append(seen(day, text_of(sent), str(amount), account_id, other))
        return listed

    def says(self, account_id: str) -> tuple[Decimal, bool]:
        """What the bank has, and whether the books differ."""
        says = self.app.account(account_id)["bank_says"]
        return number(says["balance"]["quantity"]), says["differs"]


def new(*names: str) -> Choices:
    return dict.fromkeys(names)


def text_of(sent: Mapping[str, Any]) -> str:
    """The payee, and the description if it says something else."""
    payee = sent["merchant_name"] or sent["name"]
    description = sent["original_description"] or sent["name"]
    return payee if payee == description else f"{payee} | {description}"


def opening(banks: Banks, account_id: str) -> tuple[str, Decimal]:
    entries = banks.books.entries(f"acct:^{OPENING}$", "date:2000-")
    [found] = [
        (entry["tdate"], posting)
        for entry in entries
        for posting in entry["tpostings"]
        if posting["paccount"] == account_id
    ]
    [amount] = found[1]["pamount"]
    quantity = amount["aquantity"]
    exact = Decimal(quantity["decimalMantissa"]).scaleb(-quantity["decimalPlaces"])
    return found[0], exact


def is_out(banks: Banks, *names: str) -> None:
    """Nothing about these accounts is in the books or in their history."""
    left_out = {a["name"]: a for a in banks.at(PLATYPUS)["accounts"]}
    written = "\n".join([*banks.books.files().values(), banks.books.saved_changes()])
    for name in names:
        assert left_out[name]["account"] is None
        assert left_out[name]["id"] not in written
        assert f"{PLATYPUS}:{name}" not in written
