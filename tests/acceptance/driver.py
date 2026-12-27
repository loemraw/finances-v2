"""What the acceptance tests use to prepare books, ask the app, and check with hledger."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

MAIN = """\
include accounts.journal
include prices.journal
include budget.journal
include transactions/*.journal
"""

# Most tests start from these assets, with US dollars as the main one.
ASSETS = """\
commodity 1,000.00 USD  ; main:
commodity 1,000.0000 VTI  ; name:Vanguard Total Market
commodity 1.00000000 BTC
commodity 1. House
commodity 1. Painting
"""

Amounts = dict[str, Decimal]


@dataclass(frozen=True)
class Folder:
    """The books, seen from outside the app."""

    path: Path
    program: str
    time_zone: str

    def day(self, offset: int = 0) -> str:
        """A date relative to today, where the server is."""
        today = datetime.now(ZoneInfo(self.time_zone)).date()
        return (today + timedelta(days=offset)).isoformat()

    def fill(
        self, *, accounts: str, entries: str = "", prices: str = "", budget: str = ""
    ) -> None:
        """Replace all of the books by hand. Entries go in the file of their year."""
        years = {path.stem: "" for path in self.path.glob("transactions/*.journal")}
        years[self.day()[:4]] = ""
        for block in entries.strip("\n").split("\n\n"):
            if block:
                year = str(date.fromisoformat(block[:10]).year)
                years[year] = years.get(year, "") + block + "\n\n"
        files = {
            "main.journal": MAIN,
            "accounts.journal": accounts,
            "prices.journal": prices,
            "budget.journal": budget,
            **{f"transactions/{year}.journal": text for year, text in years.items()},
        }
        (self.path / "transactions").mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (self.path / name).write_text(text, encoding="utf-8")
        self.check()

    def edit(self, file: str, old: str, new: str) -> None:
        """A change made by hand."""
        text = self.text(file)
        assert text.count(old) == 1, f"{old!r} should be in {file} once"
        (self.path / file).write_bytes(text.replace(old, new).encode())

    def append(self, file: str, text: str) -> None:
        with (self.path / file).open("ab") as handle:
            handle.write(text.encode())

    def text(self, file: str) -> str:
        return (self.path / file).read_bytes().decode()

    def files(self) -> dict[str, str]:
        return {
            str(path.relative_to(self.path)): path.read_bytes().decode()
            for path in sorted(self.path.rglob("*.journal"))
            if ".git" not in path.parts
        }

    def head(self) -> str:
        return _run("git", "-C", str(self.path), "rev-parse", "HEAD").strip()

    def saved_changes(self) -> str:
        """The whole history, as text."""
        return _run("git", "-C", str(self.path), "log", "-p", "--format=%B")

    def everything_in_git(self) -> bytes:
        """Every object, also those that no commit has any more."""
        command = ["git", "-C", str(self.path), "cat-file"]
        command += ["--batch-all-objects", "--batch"]
        return subprocess.run(command, check=True, capture_output=True).stdout

    def hledger(self, *args: str, time_zone: str | None = None) -> str:
        """Ask hledger, as if in this time zone. Without one it's that of this machine."""
        command = (self.program, "-n", "-f", str(self.path / "main.journal"), *args)
        return _run(*command, time_zone=time_zone)

    def check(self) -> None:
        self.hledger("check", "commodities", "accounts")

    def balances(self, *query: str, value_in: str | None = None) -> dict[str, Amounts]:
        """What hledger says each account holds at the end of today, without what isn't there.

        With `value_in`, everything that has a price is turned into that asset.
        """
        options = [f"--value=end,{value_in}"] if value_in else []
        report = self.hledger(
            *("balance", "--flat", "-N", "-O", "json", "-e", self.day(1)),
            *(*options, *query),
        )
        found = {row[0]: _amounts(row[3]) for row in json.loads(report)[0]}
        return {account: amounts for account, amounts in found.items() if amounts}

    def total(self, *query: str, value_in: str) -> Amounts:
        """Everything the query finds, added up by hledger and valued today."""
        report = self.hledger(
            *("balance", "-O", "json", "-e", self.day(1), f"--value=end,{value_in}"),
            *query,
        )
        return _amounts(json.loads(report)[1])

    def added_up(self, *args: str) -> Amounts:
        """The total of a balance report with these options and this query."""
        return _amounts(json.loads(self.hledger("balance", "-O", "json", *args))[1])

    def balance(self, account: str) -> Amounts:
        return self.balances().get(account, {})

    def prices(self) -> set[tuple[str, str, Decimal, str]]:
        """(date, asset, price, in what)"""
        found = set()
        for line in self.hledger("prices").splitlines():
            _, day, asset, price, unit = shlex.split(line)
            found.add((day, asset, Decimal(price.replace(",", "")), unit))
        return found

    def declared(self, *query: str) -> list[str]:
        """Accounts found by a query, such as tag:everyday."""
        return self.hledger("accounts", "--declared", *query).splitlines()

    def entries(self, *query: str) -> list[dict[str, Any]]:
        # Terms such as date:lastmonth go by the server's day.
        report = self.hledger("print", "-O", "json", f"--today={self.day()}", *query)
        found: list[dict[str, Any]] = json.loads(report)
        return found

    def ids(self, *query: str) -> list[str]:
        """The transactions that hledger itself finds. They all need an id."""
        return [dict(entry["ttags"])["id"] for entry in self.entries(*query)]


@dataclass(frozen=True)
class App:
    """The API, with the checks every test wants."""

    client: httpx.Client
    books: Folder

    def get(self, path: str, **params: Any) -> Any:
        return self._answer(self.client.get(path, params=params))

    def send(
        self,
        method: str,
        path: str,
        body: Any,
        *,
        status: int | None = None,
        **params: Any,
    ) -> Any:
        """A write that must work. It must also leave books that hledger accepts."""
        response = self.client.request(method, path, json=body, params=params)
        answer = self._answer(response)
        assert status in (None, response.status_code), response.text
        self.books.check()
        return answer

    def refused(
        self,
        method: str,
        path: str,
        body: Any,
        *,
        status: int | None = None,
        headers: Mapping[str, str] | None = None,
        **params: Any,
    ) -> str:
        """A write that must be refused, and leave the files and the history alone."""
        self.get("/api/history", limit=1)  # so that changes made by hand are recorded
        before = self.books.files(), self.books.head()
        response = self.client.request(
            method, path, json=body, params=params, headers=headers
        )
        what = (
            f"{method} {path} {params} {body}: {response.status_code} {response.text}"
        )
        if status is None:
            assert 400 <= response.status_code < 500, what
        else:
            assert response.status_code == status, what
        assert (self.books.files(), self.books.head()) == before, what
        detail = response.json()["detail"]
        # FastAPI's own validation errors arrive as a list.
        assert detail and isinstance(detail, str | list), what
        assert str(self.books.path) not in response.text, what
        return str(detail)

    def account(self, account_id: str) -> dict[str, Any]:
        found: dict[str, Any] = self.get("/api/account", id=account_id)
        assert found["id"] == account_id
        return found

    def accounts(self) -> dict[str, dict[str, Any]]:
        return {a["id"]: a for a in self.get("/api/accounts")["accounts"]}

    def update(self, account_id: str, **body: Any) -> dict[str, Any]:
        body.setdefault("date", self.books.day())
        answer: dict[str, Any] = self.send(
            "POST", "/api/account/updates", body, id=account_id
        )
        assert answer["account"]["id"] == account_id
        return answer

    def register(self, account_id: str, asset: str, **params: Any) -> dict[str, Any]:
        page: dict[str, Any] = self.get(
            "/api/account/register", id=account_id, asset=asset, **params
        )
        return page

    def transactions(self, **params: Any) -> dict[str, Any]:
        page: dict[str, Any] = self.get("/api/transactions", **params)
        return page

    def transaction(self, entry_id: str) -> dict[str, Any]:
        listed = self.transactions()["transactions"]
        [found] = [t for t in listed if t["id"] == entry_id]
        result: dict[str, Any] = found
        return result

    def text(self, entry_id: str) -> str:
        """What the entry says now."""
        text: str = self.get(f"/api/entries/{entry_id}")["text"]
        return text

    def changes(self) -> list[dict[str, Any]]:
        """The newest 50 changes."""
        found: list[dict[str, Any]] = self.get("/api/history")["changes"]
        return found

    def gained(self, before: list[dict[str, Any]]) -> int:
        """How many changes came after `before`. Fails if an old one is no longer there."""
        now = self.changes()
        count = [change["id"] for change in now].index(before[0]["id"])
        assert now[count:] == before[: len(now) - count]
        return count

    def undo(self, change_id: str) -> None:
        self.without_content("POST", f"/api/history/{change_id}/undo", {})

    def delete(self, entry_id: str, *, expected: str) -> None:
        body = {"expected": expected}
        self.without_content("DELETE", f"/api/entries/{entry_id}", body)

    def review_all(self, q: str, version: str) -> None:
        body = {"q": q, "version": version}
        self.without_content("POST", "/api/transactions/review", body)

    def without_content(self, method: str, path: str, body: Any) -> None:
        """A write that must work and has nothing to say."""
        response = self.client.request(method, path, json=body)
        assert response.status_code == 204, (
            f"{method} {path}: {response.status_code} {response.text}"
        )
        self.books.check()

    @staticmethod
    def _answer(response: httpx.Response) -> Any:
        assert response.is_success, (
            f"{response.request.method} {response.request.url}: "
            f"{response.status_code} {response.text}"
        )
        return response.json() if response.content else None


def number(text: Any) -> Decimal:
    """An amount from the API, which must be a plain decimal in a string."""
    assert isinstance(text, str), f"{text!r} should be a string"
    assert not set(text) - set("-.0123456789"), f"{text!r} should be a plain decimal"
    return Decimal(text)


def optional(text: Any) -> Decimal | None:
    return None if text is None else number(text)


def total(node: Mapping[str, Any]) -> tuple[Decimal | None, list[str]]:
    """The value and what it leaves out."""
    return optional(node["total"]["value"]), sorted(node["total"]["missing"])


def held(account: Mapping[str, Any]) -> Amounts:
    """What an account holds, without what it holds zero of."""
    quantities = {h["asset"]: number(h["quantity"]) for h in account["holdings"]}
    assert len(quantities) == len(account["holdings"]), "an asset is listed twice"
    return {asset: quantity for asset, quantity in quantities.items() if quantity}


def holding(account: Mapping[str, Any], asset: str) -> dict[str, Any]:
    [found] = [h for h in account["holdings"] if h["asset"] == asset]
    result: dict[str, Any] = found
    return result


def _amounts(raw: list[dict[str, Any]]) -> Amounts:
    found: Amounts = {}
    for amount in raw:
        quantity = amount["aquantity"]
        exact = Decimal(quantity["decimalMantissa"]).scaleb(-quantity["decimalPlaces"])
        # What was bought at different prices comes in parts.
        asset = amount["acommodity"]
        found[asset] = found.get(asset, Decimal(0)) + exact
    return {asset: quantity for asset, quantity in found.items() if quantity}


def _run(*command: str, time_zone: str | None = None) -> str:
    env = {**os.environ, "TZ": time_zone} if time_zone else None
    result = subprocess.run(
        command, check=False, capture_output=True, text=True, env=env
    )
    assert result.returncode == 0, f"{command}: {result.stderr}"
    return result.stdout
