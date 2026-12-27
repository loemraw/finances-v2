"""What the bank sync tests use: telling the banks what to report, and reading the books after."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, NamedTuple

import httpx

from dev.fakes.simplefin import RIVER, SUMMIT

from ..driver import App, Folder

BANKS = {"River Bank": RIVER, "Summit Investments": SUMMIT}

CHECKING = "Assets:River Bank:Checking"
SAVINGS = "Assets:River Bank:Savings"
CARD = "Liabilities:River Bank:Card"
BROKERAGE = "Assets:Summit Investments:Brokerage"
OPENING = "Equity:Opening balances"
UNEXPLAINED = "Equity:Unexplained changes"
SPENT = "Expenses:Unknown"
EARNED = "Income:Unknown"

KINDS = {
    "Checking": "checking",
    "Savings": "savings",
    "Card": "credit_card",
    "Gold": "credit_card",
    "Loan": "loan",
    "Brokerage": "investments",
}


# --- What a bank says ------------------------------------------------------------------------


def midnight(day: str) -> int:
    """In UTC, which is how banks say that they only know the day."""
    return int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp())


def account(
    name: str,
    balance: str,
    *transactions: dict[str, Any],
    bank: str = "River Bank",
    **more: Any,
) -> dict[str, Any]:
    now = int(datetime.now(UTC).timestamp())
    return {
        "id": f"ACT-{name}",
        "name": name,
        "conn_id": BANKS[bank],
        "currency": "USD",
        "balance": balance,
        "available-balance": balance,
        "balance-date": now,
        "transactions": list(transactions),
    } | more


def moved(
    transaction_id: str, day: str, amount: str, payee: str, **more: Any
) -> dict[str, Any]:
    """Money in or out. The description is the same as the payee unless given."""
    when = midnight(day)
    return {
        "id": transaction_id,
        "posted": when,
        "transacted_at": when,
        "amount": amount,
        "payee": payee,
        "description": payee,
        "memo": "",
    } | more


def shares(symbol: str, count: str, value: str, **more: Any) -> dict[str, Any]:
    return {
        "id": f"HOL-{symbol}-{count}",
        "created": 0,
        "cost_basis": "",
        "currency": "USD",
        "description": f"Shares of {symbol}",
        "market_value": value,
        "purchase_price": "",
        "shares": count,
        "symbol": symbol,
    } | more


class SimpleFIN:
    """The stand-in, from the side of whoever runs it."""

    def __init__(self, control: httpx.Client) -> None:
        self._control = control

    def tell(self, action: str, **body: Any) -> dict[str, Any]:
        response = self._control.post(f"/_control/{action}", json=body)
        assert response.is_success, response.text
        answer: dict[str, Any] = response.json()
        return answer

    @property
    def url(self) -> str:
        return str(self._control.base_url).rstrip("/")

    def given(self) -> dict[str, str]:
        """Every access that works: the password by its user."""
        answer: dict[str, str] = self._control.get("/_control/accesses").json()
        return answer

    def reports(self, *accounts: dict[str, Any], errors: Any = ()) -> None:
        """From now on, these are the accounts and the problems."""
        self.tell("set-state", accounts=accounts, errlist=errors)

    def token(self) -> str:
        return str(self.tell("token")["token"])

    def asked(self, path: str = "/accounts") -> list[dict[str, str]]:
        """What each request to that address asked for, in order."""
        requests = self._control.get("/_control/requests").json()["requests"]
        return [request["query"] for request in requests if request["path"] == path]


# --- What the books say ----------------------------------------------------------------------


class Seen(NamedTuple):
    """A transaction in the books, as hledger reads it."""

    date: str
    mark: str  # "!" to review, "*" reviewed, or none
    text: str
    changes: dict[str, Decimal]  # US dollars by account


@dataclass(frozen=True)
class Bank(SimpleFIN):
    """The stand-in together with an app that uses it."""

    _control: httpx.Client
    app: App
    books: Folder

    def day(self, offset: int) -> str:
        return self.books.day(offset)

    # The app, connected to it.

    def connect(self) -> dict[str, Any]:
        body = {"token": self.token()}
        response = self.app.client.post("/api/connections/simplefin", json=body)
        assert response.status_code == 201, f"{response.status_code} {response.text}"
        connection: dict[str, Any] = response.json()
        return connection

    def connection(self) -> dict[str, Any]:
        """The only one there is."""
        [found] = self.app.get("/api/connections")["connections"]
        connection: dict[str, Any] = found
        return connection

    def choices(self, *names: str, **owed: bool) -> list[dict[str, Any]]:
        """ "Add it" for each of these, named and kept as at the bank."""
        known = {a["name"]: a for a in self.connection()["accounts"]}
        return [
            {
                "id": known[name]["id"],
                "new": {
                    "name": name,
                    "bank": known[name]["bank"],
                    "kind": KINDS[name],
                },
            }
            | ({"owed": owed[name]} if name in owed else {})
            for name in names
        ]

    def add(self, choices: list[dict[str, Any]], *, since: int) -> dict[str, Any]:
        body = {"since": self.day(since), "accounts": choices}
        path = f"/api/connections/{self.connection()['id']}/accounts"
        answer: dict[str, Any] = self.app.send("POST", path, body)
        return answer

    def start(self, *names: str, since: int = -30, **owed: bool) -> dict[str, Any]:
        """Connect, and add these accounts."""
        self.connect()
        return self.add(self.choices(*names, **owed), since=since)

    def sync(self) -> dict[str, Any]:
        path = f"/api/connections/{self.connection()['id']}/sync"
        answer: dict[str, Any] = self.app.send("POST", path, {})
        return answer

    def sync_fails(self) -> None:
        """SimpleFIN doesn't answer, or not in a way that makes sense. Nothing changes,
        except for what Banks says about the last sync and what went wrong."""
        self.app.get("/api/history", limit=1)
        before = self.books.files(), self.books.head()
        connection = self.connection()
        path = f"/api/connections/{connection['id']}/sync"
        response = self.app.client.post(path, json={})
        assert response.status_code == 502, f"{response.status_code} {response.text}"
        assert response.json()["detail"]
        after = self.connection()
        failed = after.pop("last_sync")
        last = connection.pop("last_sync")
        problem = after.pop("problem")
        connection.pop("problem")
        assert after == connection
        assert last is None or failed["at"] > last["at"]
        ours = [a for a in connection["accounts"] if a["account"]]
        nothing = {"added": 0, "moves": 0, "balances": 0, "left_out": len(ours)}
        assert failed == {"at": failed["at"], **nothing}
        assert problem["message"] and problem["url"] is None
        assert problem["needs_login"] is False and problem["needs_token"] is False
        assert (self.books.files(), self.books.head()) == before

    def problems(self) -> dict[str, dict[str, Any] | None]:
        """Each account's, by its name at the bank."""
        return {a["name"]: a["problem"] for a in self.connection()["accounts"]}

    # What came into the books.

    def raw(self) -> list[dict[str, Any]]:
        """Every transaction but the opening balances and the corrections."""
        printed = json.loads(self.books.hledger("print", "-x", "-O", "json"))
        return [
            entry
            for entry in printed
            if not any(p["paccount"].startswith("Equity:") for p in entry["tpostings"])
        ]

    def listed(self) -> list[Seen]:
        """The same, the oldest first and then by their text."""
        return in_order(_seen(entry) for entry in self.raw())

    def entry(self, text: str) -> dict[str, Any]:
        """The one with this text, as the app gives it: its id and how it's written."""
        [found] = [e for e in self.raw() if e["tdescription"] == text]
        [entry_id] = [value for name, value in found["ttags"] if name == "id"]
        entry: dict[str, Any] = self.app.get(f"/api/entries/{entry_id}")
        return entry

    def rewrite(self, text: str, lines: str) -> None:
        """Someone replaces an entry by hand, and leaves its id."""
        entry = self.entry(text)
        first, _, rest = lines.strip("\n").partition("\n")
        new = f"{first}  ; id:{entry['id']}\n{rest}"
        self.books.edit(entry["file"], entry["text"], new)
        self.books.check()

    def write(self, *, accounts: str = "", entries: str = "") -> None:
        """Someone adds to the books by hand."""
        self.books.append("accounts.journal", accounts)
        for block in entries.strip("\n").split("\n\n"):
            if block:
                self.books.append(f"transactions/{block[:4]}.journal", f"\n{block}\n")
        self.books.check()


def _seen(entry: dict[str, Any]) -> Seen:
    changes: dict[str, Decimal] = {}
    for posting in entry["tpostings"]:
        for amount in posting["pamount"]:
            assert amount["acommodity"] == "USD", entry
            quantity = amount["aquantity"]
            exact = Decimal(quantity["decimalMantissa"])
            exact = exact.scaleb(-quantity["decimalPlaces"])
            account = posting["paccount"]
            changes[account] = changes.get(account, Decimal(0)) + exact
    mark = {"Pending": "!", "Cleared": "*", "Unmarked": ""}[entry["tstatus"]]
    return Seen(entry["tdate"], mark, entry["tdescription"], changes)


def in_order(entries: Iterable[Seen]) -> list[Seen]:
    return sorted(entries, key=lambda entry: entry[:3])


def seen(day: str, text: str, amount: str, account: str, other: str) -> Seen:
    """A transaction to review that changes `account` by the amount, and `other` against it."""
    change = Decimal(amount)
    return Seen(day, "!", text, {account: change, other: -change})
