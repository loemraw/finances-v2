"""Stands between the app and Plaid's sandbox, and passes everything on.

It needs the sandbox keys that the app was given, and never reaches anything but the sandbox. Only
three things happen here: someone stands for the person at Plaid's page, a request fails, and something
is changed in or left out of an answer. All of it is forgotten when it stops.

Control endpoints, all with JSON:
  GET  /_health
  POST /_control/person        what someone does at Plaid's page. `url` says at which one, or else
                               it's the one the app got last.
      {"does": "connect",      Connects a bank. `institution` is First Platypus Bank if it's left
       "user", "password",     out, `user` is "user_good", and `password` may be the JSON text of
       "institution"}          the accounts that "user_custom" has.
      {"does": "finish"}       Logs in again or chooses accounts, whichever the app asked for. Also
                               ends a failure that was set for all requests.
      {"does": "open"}         Opens it, and does nothing yet.
      {"does": "give_up"}      Leaves it with its own button. Until "at_bank" it asks them first
                               whether they really want to.
      {"does": "close"}        Closes the tab, before there's a bank.
                               The first two may have `oauth`, for a bank that asks on a page of its
                               own, and `until`, for how far they got: "at_bank", "connected" (the
                               page says it worked, but goes on) or "done".
  POST /_control/fail          {"code", "type", "message", "status", "path", "after", "bank"}: what
                               Plaid answers, such as ITEM_LOGIN_REQUIRED. `type` is ITEM_ERROR if
                               it's left out, and `status` 400. `path` is for requests to that one
                               only, such as "/accounts/get", and otherwise it's for all about a
                               bank, but not for those about Plaid's page. `bank` is as below, and
                               without it, it's for all of them. It starts once `after` more were
                               answered. The code "network" is for no answer at all, and null is to
                               work again.
  POST /_control/transactions  {"leave_out": [id], "change": {id: {field: value}}, "answers"}: for
                               `/transactions/get`, in as many answers as `answers` says, or in all
                               until it's sent again.
  POST /_control/ask           {"path", "body", "bank"}: asks the sandbox with the keys and an
                               access that the app has, and gives its answer. `bank` counts from 0
                               in the order of connecting, and is the last one if it's left out.
                               For `/sandbox/item/reset_login`, `/sandbox/transactions/create`, or
                               for what's to be compared.
  POST /_control/ids           {id: another}: gives accounts another id, as when Plaid can't match
                               them any more after a login.
  POST /_control/hide          {"accounts": [id]}: these aren't shared with the app, and nothing of
                               theirs is in an answer. It's until it's sent again.
  POST /_control/behind        {"heard", "balances": {id: current}, "history"}: Plaid heard from the
                               bank last at this time (or never, if it's null), has these old
                               balances, and says this about its history, such as
                               INITIAL_UPDATE_COMPLETE for only a part. Each may be left out. It's
                               until it's sent again.
  POST /_control/count         {} answers {"count"}: how often it has failed or said that about the
                               history, since it was told to.
  POST /_control/holds         {"text"}: which of the secrets are in it, as {"found": ["access"]}. It
                               knows the keys, and every access, public token and link token.
  POST /_control/reset         works again, and changes nothing any more
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SANDBOX = "https://sandbox.plaid.com"
FIRST_PLATYPUS_BANK = "ins_109508"
MOST_IN_A_PAGE = 500

# Visits to Plaid's real page, and what `/link/token/get` said about each at some moments. The ids are
# made up, and the lists of accounts are left out.
PAGE = json.loads((Path(__file__).parent / "plaid_page.json").read_text())
TIME = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+Z")

type Json = dict[str, Any]
type Answer = tuple[int, Json]


class Between:
    """What this one knows and was told to do. Nothing of it is ever printed."""

    def __init__(self) -> None:
        self.keys: Json = {}
        self.links: dict[str, str] = {}  # the token of each page, by its address
        self.opened_for: dict[str, Json] = {}  # what the app asked for with it
        self.visits: dict[str, list[Json]] = {}  # what was done there, by the token
        self.accesses: list[str] = []
        self.public_tokens: list[str] = []
        self.reset()

    def reset(self) -> None:
        self.failure: Json | None = None
        self.changes: Json = {}
        self.ids: dict[str, str] = {}
        self.behind: Json = {}
        self.hidden: list[str] = []
        self.count = 0

    # What the app asks

    def answer(self, path: str, body: Json) -> Answer | None:
        """Plaid's answer. None if there's none at all."""
        self.keys = {name: body.get(name) for name in ("client_id", "secret")}
        if self.is_failing(path, body) and self.failure:
            if self.failure["code"] == "network":
                return None
            return self.failure.get("status", 400), {
                "error_type": self.failure.get("type", "ITEM_ERROR"),
                "error_code": self.failure["code"],
                "error_message": self.failure.get(
                    "message", "Made up by dev/fakes/plaid.py"
                ),
                "display_message": None,
            }
        body = replaced(body, {new: old for old, new in self.ids.items()})
        if path == "/transactions/get" and (self.changes or self.hidden):
            status, answer = self.changed_transactions(body)
        else:
            status, answer = ask(path, body)
        if status == 200:
            self.note(path, body, answer)
            self.set_back(answer)
        return status, replaced(answer, self.ids)

    def is_failing(self, path: str, body: Json) -> bool:
        if self.failure is None:
            return False
        only = self.failure.get("path")
        if (
            path != only
            if only
            else "access_token" not in body or path.startswith("/link/")
        ):
            return False
        if "bank" in self.failure:
            access = self.accesses[self.failure["bank"]]
            if body.get("access_token") != access:
                return False
        self.failure["after"] = self.failure.get("after", 0) - 1
        is_due: bool = self.failure["after"] < 0
        self.count += is_due
        return is_due

    def note(self, path: str, body: Json, answer: Json) -> None:
        if path == "/link/token/create" and "hosted_link_url" in answer:
            self.links[answer["hosted_link_url"]] = answer["link_token"]
            self.opened_for[answer["link_token"]] = body
        elif path == "/link/token/get" and (
            visits := self.visits.get(body["link_token"])
        ):
            answer["link_sessions"] = [*answer.get("link_sessions", []), *visits]
        elif (
            path == "/item/public_token/exchange"
            and answer["access_token"] not in self.accesses
        ):
            self.accesses.append(answer["access_token"])

    def set_back(self, answer: Json) -> None:
        for what in ("accounts", "holdings"):
            if what in answer:
                items = answer[what]
                answer[what] = [i for i in items if i["account_id"] not in self.hidden]
        old = self.behind.get("balances", {})
        for account in answer.get("accounts", []):
            if account["account_id"] in old:
                account["balances"]["current"] = old[account["account_id"]]
        heard = (answer.get("status") or {}).get("transactions")
        if heard and "heard" in self.behind:
            heard["last_successful_update"] = self.behind["heard"]
        if "transactions_update_status" in answer and "history" in self.behind:
            answer["transactions_update_status"] = self.behind["history"]
            self.count += 1

    def changed_transactions(self, body: Json) -> Answer:
        """A page of what's there after the changes, so its place depends on them too."""
        options = body.get("options", {})
        found: list[Json] = []
        total = 1
        while len(found) < total:
            page = {"count": MOST_IN_A_PAGE, "offset": len(found)}
            status, answer = ask(
                "/transactions/get", {**body, "options": {**options, **page}}
            )
            if status != 200 or not answer["transactions"]:
                break
            found += answer["transactions"]
            total = answer["total_transactions"]
        if status != 200:
            return status, answer
        changes = self.changes
        change, leave_out = changes.get("change", {}), changes.get("leave_out", [])
        kept = [
            item | change.get(item["transaction_id"], {})
            for item in found
            if item["transaction_id"] not in leave_out
            and item["account_id"] not in self.hidden
        ]
        if changes.get("answers"):
            changes["answers"] -= 1
            if not changes["answers"]:
                self.changes = {}
        start = options.get("offset", 0)
        answer["transactions"] = kept[start : start + options.get("count", 100)]
        answer["total_transactions"] = len(kept)
        return status, answer

    # What it's told

    def control(self, action: str, body: Json) -> Answer:
        match action:
            case "person":
                return self.person(body)
            case "fail":
                self.failure = body if body.get("code") else None
                self.count = 0
            case "count":
                return 200, {"count": self.count}
            case "transactions":
                self.changes = body
            case "ids":
                self.ids = body
            case "hide":
                self.hidden = body["accounts"]
            case "behind":
                self.behind = body
                self.count = 0
            case "holds":
                secrets = {
                    "a key": list(self.keys.values()),
                    "access": self.accesses,
                    "public token": self.public_tokens,
                    "link token": list(self.links.values()),
                }
                found = [
                    name
                    for name, values in secrets.items()
                    if any(value and value in body["text"] for value in values)
                ]
                return 200, {"found": found}
            case "ask":
                access = self.accesses[body.get("bank", -1)]
                whole = {"access_token": access, **self.keys, **body.get("body", {})}
                return ask(body["path"], whole)
            case "reset":
                self.reset()
            case _:
                return 404, {"error": f"There's no {action}."}
        return 200, {}

    def person(self, body: Json) -> Answer:
        """Plays a visit that was saved at Plaid's real page, with the ids and times of this one."""
        token = self.links[body.get("url") or list(self.links)[-1]]
        does, until = body.get("does"), body.get("until", "done")
        asked, bank = self.opened_for[token], {}
        access = asked.get("access_token")
        again = "choose" if "update" in asked else "log_in"
        results: list[Json] = []
        match does:
            case "open":
                case, until = again if access else "connect", "open"
            case "give_up":
                # Leaving a login wasn't saved, and is taken to be like leaving the accounts.
                case = "choose_give_up" if access else "connect_give_up"
            case "close":
                case = "connect_close"
            case "finish":
                case, bank = again, self.institution(access)
                if until != "at_bank":
                    if self.failure and not self.failure.get("path"):
                        self.failure = None
                    results = [{"public_token": f"public-sandbox-{token[-12:]}"}]
            case "connect":
                case, bank = "connect", self.institution(None, body.get("institution"))
                if until != "at_bank":
                    status, answer = self.connect(body)
                    if status != 200:
                        return status, answer
                    results = [answer]
            case other:
                return 400, {"error": f"Nobody can {other} there."}
        if body.get("oauth"):
            case += "_oauth"
        visits = self.visits.setdefault(token, [])
        if visits and "finished_at" not in visits[-1]:
            last = visits.pop()
            id, since = last["link_session_id"], last["started_at"]
        else:
            id, since = f"visit-{token[-12:]}-{len(visits)}", now()
        visit = at_this_time(json.loads(json.dumps(PAGE[case][until])), since)
        visit["link_session_id"] = id
        if left := visit.get("exit"):
            left["metadata"]["link_session_id"] = id
        for added, result in zip(
            visit["results"]["item_add_results"], results, strict=False
        ):
            self.public_tokens.append(result["public_token"])
            added |= {"public_token": result["public_token"], "institution": bank}
        for event in visit.get("events", []) if bank else []:
            about = event["event_metadata"]
            if "institution_id" in about:
                about["institution_id"] = bank["institution_id"]
                about["institution_name"] = bank["name"]
        visits.append(visit)
        return 200, {}

    def connect(self, body: Json) -> Answer:
        options = {
            "override_username": body.get("user", "user_good"),
            "override_password": body.get("password", "pass_good"),
            "transactions": {"days_requested": 730},
        }
        asked = {
            "institution_id": body.get("institution", FIRST_PLATYPUS_BANK),
            "initial_products": ["transactions"],
            "options": options,
        }
        return ask("/sandbox/public_token/create", asked | self.keys)

    def institution(self, access: str | None, known: str | None = None) -> Json:
        if access:
            _, answer = ask("/item/get", {"access_token": access} | self.keys)
            known = answer.get("item", {}).get("institution_id")
        known = known or FIRST_PLATYPUS_BANK
        about = {"institution_id": known, "country_codes": ["US"]}
        _, answer = ask("/institutions/get_by_id", about | self.keys)
        name = answer.get("institution", {}).get("name", "A bank")
        return {"institution_id": known, "name": name}


def at_this_time(visit: Json, since: str) -> Json:
    """Its times, spread between then and now."""
    text = json.dumps(visit)
    saved = sorted({read(found) for found in TIME.findall(text)})
    start, end = datetime.fromisoformat(since), datetime.now(UTC)
    whole = (saved[-1] - saved[0]) or timedelta(seconds=1)

    def moved(found: re.Match[str]) -> str:
        return written(start + (read(found[0]) - saved[0]) / whole * (end - start))

    changed: Json = json.loads(TIME.sub(moved, text))
    return changed


def read(time: str) -> datetime:
    """Plaid writes some with nanoseconds."""
    return datetime.fromisoformat(re.sub(r"(\.\d{6})\d*Z", r"\1Z", time))


def written(time: datetime) -> str:
    return time.isoformat(timespec="microseconds").replace("+00:00", "Z")


def replaced(body: Json, ids: dict[str, str]) -> Json:
    if not ids:
        return body
    text = json.dumps(body)
    for old, new in ids.items():
        text = text.replace(json.dumps(old), json.dumps(new))
    changed: Json = json.loads(text)
    return changed


def ask(path: str, body: Json) -> Answer:
    """The sandbox's answer, with its numbers as they're written there."""
    request = urllib.request.Request(
        SANDBOX + path,
        json.dumps(body).encode("utf-8"),
        {"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, json.load(exc)


def now() -> str:
    return datetime.now(UTC).isoformat()


def make_server(host: str, port: int) -> ThreadingHTTPServer:
    between = Between()
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            is_health = self.path == "/_health"
            self.send(200 if is_health else 404, {"status": "ok"} if is_health else {})

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = json.loads(raw or b"{}")
            action = self.path.removeprefix("/_control/")
            try:
                with lock:
                    if action != self.path:
                        answer = between.control(action, body)
                    else:
                        answer = between.answer(self.path, body)
            except (OSError, ValueError, LookupError) as exc:
                # Only the kind of it, because the rest may hold what was sent.
                answer = (
                    502,
                    {"error": f"{type(exc).__name__} on the way to the sandbox"},
                )
            self.close_connection = True
            if answer is not None:
                self.send(*answer)

        def send(self, status: int, answer: Json) -> None:
            raw = json.dumps(answer).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return ThreadingHTTPServer((host, port), Handler)
