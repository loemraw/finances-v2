"""Local stand-in for SimpleFIN Bridge, version 2 of its protocol.

What an app uses, as in the real one:
  POST /simplefin/claim/<token>    exchanges a setup token for the access address, once. The
                                   second time it answers 403.
  GET  /simplefin/accounts         needs the access address's user and password, and `version=2`.
                                   Takes `start-date`, `end-date` (not included), `pending=1` and
                                   `balances-only=1`. Over 45 days it adds a warning, and over 90
                                   days it leaves out the oldest.

For people:
  GET  /simplefin/create           a new setup token, as plain text. The real one has a page there.

Control endpoints:
  GET  /_health
  GET  /_control/requests          requests to the two addresses above, in order
  GET  /_control/accesses          the password of each access that works, by its user
  POST /_control/clear-requests
  POST /_control/reset             start over, but keep the tokens and the access they gave
  POST /_control/token             a new setup token, as {"token"}
  POST /_control/revoke            take back every access given so far
  POST /_control/fail              {"mode", "after"}: how `/accounts` fails, once it has answered
                                   `after` more requests. Mode is an HTTP status, "network" (no
                                   answer), "halfway" (it stops in the middle), "garbage" (not
                                   JSON), "empty" (JSON with nothing in it), or null to work again.
  POST /_control/set-state         replace any of:
      accounts, connections        what the banks report, as in an answer. An account's
                                   `transactions` are all there are: the dates asked for decide
                                   which of them are in an answer. One with `pending` is only
                                   there if it's asked for.
      errlist                      problems to report: {code, msg, conn_id?, account_id?}
      delay                        seconds until `/accounts` answers. Others are answered meanwhile.
                                   Set to 0, it lets go of the answers that are still waiting.
      gaps                         ids of accounts to leave out when `end-date` is given, so of all
                                   but the newest part of a long time
      padding                      bytes of spaces to add to an answer
      redirect                     another address that `/accounts` sends people to
      access_url                   what a token is exchanged for, instead of an access to this one

Until `accounts` is set, the banks report made-up accounts that go on from day to day, so the same
ones are up to date whenever someone looks.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import tempfile
import threading
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

DAY = 24 * 60 * 60
WARN_OVER_DAYS = 45
LONGEST_DAYS = 90
RANGE_WARNING = {
    "code": "gen.api",
    "msg": "Requested date range exceeds recommended range of 45 days. "
    "In the future, this may be capped.",
}
# What `set-state` can replace.
SETTABLE = (
    *("accounts", "connections", "errlist", "gaps"),
    *("delay", "padding", "redirect", "access_url"),
)


def default_state() -> dict[str, Any]:
    return {
        "tokens": {},  # whether each was used
        "accesses": {},  # each one's password, by its user
        "fail": None,
        "fail_after": 0,
        "accounts": None,
        "connections": None,
        "errlist": [],
        "gaps": [],
        "delay": 0,
        "padding": 0,
        "redirect": None,
        "access_url": None,
        "requests": [],
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        state = default_state()
        save_state(path, state)
        return state
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return default_state() | loaded


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.flush()
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


# --- The made-up banks -----------------------------------------------------------------------

RIVER = "CON-river"
SUMMIT = "CON-summit"


def made_up_connections() -> list[dict[str, Any]]:
    return [
        {
            "conn_id": conn_id,
            "name": name,
            "org_id": f"ORG-{conn_id}",
            "org_name": name,
            "org_url": f"https://{site}",
            "sfin_url": "https://bridge.example/simplefin",
        }
        for conn_id, name, site in (
            (RIVER, "River Bank", "river-bank.example"),
            (SUMMIT, "Summit Investments", "summit.example"),
        )
    ]


Happening = tuple[
    str, str, str, str, str
]  # account, what kind, amount, payee, description


def _on(day: date, owed: Decimal) -> Iterator[Happening]:
    """What happens on a day, the same every week and every month.

    `owed` is what the card's last statement says, which is paid in full.
    """
    if day.day in (1, 15):
        yield "checking", "salary", "2350.00", "Birch & Co", "BIRCH CO PAYROLL"
    if day.day == 2:
        yield (
            "checking",
            "rent",
            "-2100.00",
            "Oak Street Apartments",
            "OAK ST APTS RENT",
        )
    if day.day == 4:
        yield "card", "streaming", "-15.49", "Lantern", "LANTERN.EXAMPLE SUBSCRIPTION"
    if day.day == 10:
        yield "checking", "power", "-84.12", "Valley Electric", "VALLEY ELECTRIC ACH"
    # Moves between accounts arrive a day later.
    if day.day == 20:
        yield "checking", "pay-card", f"-{owed}", "", "SAPPHIRE CARD AUTOPAY"
        yield "checking", "invest", "-1200.00", "", "TRANSFER TO SUMMIT INV"
    if day.day == 21:
        yield "card", "payment", f"{owed}", "", "PAYMENT THANK YOU"
        yield "brokerage", "deposit", "1200.00", "", "ACH DEPOSIT"
    if day.day == 25:
        yield "checking", "save", "-600.00", "", "TRANSFER TO SAVINGS"
        yield "savings", "saved", "600.00", "", "TRANSFER FROM CHECKING"
    if day.day == 28:
        yield "savings", "interest", "11.27", "", "INTEREST PAID"
    if day.weekday() == 5:
        yield "card", "groceries", "-86.40", "Green Basket", "GREEN BASKET #212"
    if day.weekday() in (1, 3):
        yield "card", "coffee", "-5.75", "Corner Coffee", "SQ *CORNER COFFEE"
    if day.weekday() == 4:
        yield "card", "dinner", "-38.20", "Pasta Fresca", "PASTA FRESCA 0031"


# On FIRST_DAY, before anything happened. Only the transactions move the balances from there.
FIRST_DAY = date(2026, 1, 1)
STARTED_WITH = {
    "checking": Decimal("3120.44"),
    "savings": Decimal("15200.00"),
    "card": Decimal("-640.10"),
    "brokerage": Decimal("1250.00"),
}


def made_up_accounts(now: float) -> list[dict[str, Any]]:
    """Two banks' accounts since FIRST_DAY, with everything that has happened until `now`."""
    balances = dict(STARTED_WITH)
    transactions: dict[str, list[dict[str, Any]]] = {name: [] for name in balances}
    day = FIRST_DAY
    owed = Decimal(0)
    while (noon := _noon(day)) <= now:
        if day.day == 18:
            owed = -balances["card"]
        for account, what, amount, payee, description in _on(day, owed):
            balances[account] += Decimal(amount)
            transactions[account].append(
                {
                    "id": f"TRN-{day:%Y%m%d}-{what}",
                    "posted": noon,
                    "amount": amount,
                    "description": description,
                    "payee": payee or description,
                    "memo": "",
                    "transacted_at": noon,
                }
            )
        day += timedelta(days=1)

    shares = {"VTI": ("Vanguard Total Market", "42.5", "301.12")}
    shares["AAPL"] = ("Shares of Apple", "12", "228.50")
    holdings = [
        {
            "id": f"HOL-{symbol}",
            "created": _noon(FIRST_DAY),
            "cost_basis": "",
            "currency": "USD",
            "description": name,
            "market_value": f"{Decimal(count) * Decimal(price):.2f}",
            "purchase_price": "",
            "shares": count,
            "symbol": symbol,
        }
        for symbol, (name, count, price) in shares.items()
    ]
    balances["brokerage"] += sum(Decimal(str(h["market_value"])) for h in holdings)
    return [
        {
            "id": f"ACT-{key}",
            "name": name,
            "conn_id": conn_id,
            "currency": "USD",
            "balance": f"{balances[key]:.2f}",
            "available-balance": f"{balances[key]:.2f}",
            "balance-date": int(now),
            "holdings": holdings if key == "brokerage" else [],
            "transactions": transactions[key],
        }
        for key, name, conn_id in (
            ("checking", "Everyday Checking (4821)", RIVER),
            ("savings", "Rainy Day Savings (7730)", RIVER),
            ("card", "Sapphire Card (1093)", RIVER),
            ("brokerage", "Brokerage (5512)", SUMMIT),
        )
    ]


def _noon(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, 12, tzinfo=UTC).timestamp())


# --- What the real one does ------------------------------------------------------------------


class Reply:
    """An answer, decided while holding the state and sent after letting go of it."""

    def __init__(
        self,
        status: int,
        body: dict[str, Any] | str,
        *,
        headers: dict[str, str] | None = None,
        cut: str | None = None,
        delay: float = 0,
        padding: int = 0,
    ) -> None:
        self.status = status
        self.kind = "text/plain" if isinstance(body, str) else "application/json"
        self.raw = (body if isinstance(body, str) else json.dumps(body)).encode()
        self.raw += b" " * padding
        self.headers = headers or {}
        self.cut = cut  # "network" or "halfway"
        self.delay = delay


def new_token(state: dict[str, Any], origin: str) -> str:
    name = secrets.token_hex(16).upper()
    state["tokens"][name] = False
    return base64.b64encode(f"{origin}/simplefin/claim/{name}".encode()).decode()


def claim(state: dict[str, Any], name: str, origin: str) -> Reply:
    if state["tokens"].get(name) is not False:
        return Reply(403, "Forbidden")
    state["tokens"][name] = True
    if state["access_url"]:
        return Reply(200, str(state["access_url"]))
    user, password = secrets.token_hex(24).upper(), secrets.token_hex(24)
    state["accesses"][user] = password
    scheme, _, host = origin.partition("://")
    return Reply(200, f"{scheme}://{user}:{password}@{host}/simplefin")


def _may_enter(state: dict[str, Any], authorization: str) -> bool:
    scheme, _, given = authorization.partition(" ")
    if scheme.lower() != "basic":
        return False
    user, _, password = base64.b64decode(given).decode().partition(":")
    return bool(password) and state["accesses"].get(user) == password


def _failure(state: dict[str, Any]) -> str | None:
    """How this request has to fail, if it does."""
    if state["fail"] is None:
        return None
    if state["fail_after"] > 0:
        state["fail_after"] -= 1
        return None
    return str(state["fail"])


def accounts(state: dict[str, Any], query: dict[str, str], authorization: str) -> Reply:
    delay = float(state["delay"])
    fail = _failure(state)
    if fail is not None and fail.isdigit():
        text = {
            "ok": False,
            "errors": [f"Simulated SimpleFIN HTTP {fail}"],
        }
        return Reply(int(fail), text, delay=delay)
    if not _may_enter(state, authorization):
        return Reply(403, "Forbidden", delay=delay)
    if state["redirect"]:
        return Reply(302, "", headers={"Location": state["redirect"]}, delay=delay)
    if fail == "garbage":
        return Reply(200, "<html>We'll be right back</html>", delay=delay)
    if fail == "empty":
        return Reply(200, {}, delay=delay)
    if query.get("version") != "2":
        return Reply(400, "This stand-in only knows version=2", delay=delay)

    now = time.time()
    start = int(query.get("start-date", "0"))
    end = int(query["end-date"]) if "end-date" in query else None
    # Without an end, everything up to now counts, and what's dated later is there as well.
    days = ((now if end is None else end) - start) / DAY
    errlist = list(state["errlist"])
    balances_only = query.get("balances-only") == "1"
    if not balances_only:
        if int(days) > WARN_OVER_DAYS:
            errlist.append(RANGE_WARNING)
        if days > LONGEST_DAYS:
            start = int((now if end is None else end) - LONGEST_DAYS * DAY)

    def is_asked_for(transaction: dict[str, Any]) -> bool:
        if balances_only:
            return False
        if transaction.get("pending"):
            return query.get("pending") == "1"
        posted = int(transaction["posted"])
        return start <= posted and (end is None or posted < end)

    known = state["accounts"]
    found = [
        account
        | {"transactions": [t for t in account["transactions"] if is_asked_for(t)]}
        for account in (made_up_accounts(now) if known is None else known)
        if end is None or account.get("id") not in state["gaps"]
    ]
    connections = state["connections"]
    if connections is None:
        connections = made_up_connections()
    return Reply(
        200,
        {"errlist": errlist, "connections": connections, "accounts": found},
        cut=fail,
        delay=delay,
        padding=int(state["padding"]),
    )


# --- The server ------------------------------------------------------------------------------


def control(
    state: dict[str, Any], action: str, body: dict[str, Any], origin: str
) -> Reply:
    if action == "reset":
        kept = {key: state[key] for key in ("tokens", "accesses")}
        state.update(default_state() | kept)
        return Reply(200, {"status": "reset"})
    if action == "clear-requests":
        state["requests"] = []
        return Reply(200, {"status": "cleared"})
    if action == "token":
        return Reply(200, {"token": new_token(state, origin)})
    if action == "revoke":
        state["accesses"] = {}
        return Reply(200, {"status": "revoked"})
    if action == "fail":
        state["fail"] = body.get("mode")
        state["fail_after"] = int(body.get("after", 0))
        return Reply(200, {"fail": state["fail"]})
    if action == "set-state":
        if unknown := sorted(set(body) - set(SETTABLE)):
            return Reply(400, {"error": f"Can't set {', '.join(unknown)}"})
        state.update(body)
        return Reply(200, {"status": "updated"})
    return Reply(404, {"error": f"Unknown control: {action}"})


def build_handler(state_path: Path) -> type[BaseHTTPRequestHandler]:
    lock = threading.Lock()
    let_go = threading.Event()  # another one each time

    class SimpleFINHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            self._answer("GET")

        def do_POST(self) -> None:
            self._answer("POST")

        def _answer(self, method: str) -> None:
            nonlocal let_go
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            with lock:
                state = load_state(state_path)
                reply = self._decide(state, method, raw)
                save_state(state_path, state)
                if not state["delay"]:
                    let_go.set()
                    let_go = threading.Event()
                waiting = let_go
            if reply.delay:
                waiting.wait(reply.delay)
            self._send(reply)

        def _decide(self, state: dict[str, Any], method: str, raw: bytes) -> Reply:
            address = urlsplit(self.path)
            query = dict(parse_qsl(address.query))
            # The app reaches it here, also when a browser in a container calls it something else.
            port = self.connection.getsockname()[1]
            origin = f"http://127.0.0.1:{port}"

            match (method, *address.path.strip("/").split("/")):
                case ("GET", "_health"):
                    return Reply(200, {"status": "ok", "fake": "simplefin"})
                case ("GET", "_control", "requests"):
                    return Reply(200, {"requests": state["requests"]})
                case ("GET", "_control", "accesses"):
                    return Reply(200, state["accesses"])
                case ("POST", "_control", action):
                    return control(state, action, json.loads(raw or b"{}"), origin)
                case ("GET", "simplefin", "create"):
                    return Reply(200, new_token(state, origin) + "\n")
                case ("POST", "simplefin", "claim", name):
                    state["requests"].append({"path": "/claim", "query": query})
                    return claim(state, name, origin)
                case ("GET", "simplefin", "accounts"):
                    state["requests"].append({"path": "/accounts", "query": query})
                    given = self.headers.get("Authorization", "")
                    return accounts(state, query, given)
            return Reply(404, {"error": f"Unknown address: {method} {address.path}"})

        def _send(self, reply: Reply) -> None:
            self.close_connection = True
            if reply.cut == "network":
                return
            self.send_response(reply.status)
            self.send_header("Content-Type", reply.kind)
            self.send_header("Content-Length", str(len(reply.raw)))
            for name, value in reply.headers.items():
                self.send_header(name, value)
            self.end_headers()
            half = len(reply.raw) // 2 if reply.cut == "halfway" else None
            try:
                self.wfile.write(reply.raw[:half])
            except ConnectionError:
                pass  # the app gave up on a long answer

    return SimpleFINHandler


def make_server(host: str, port: int, state_path: Path) -> ThreadingHTTPServer:
    load_state(state_path)
    return ThreadingHTTPServer((host, port), build_handler(state_path))
