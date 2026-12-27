"""An answer is about one state of the books, also if something is saved while it's worked out.

The app asks hledger several things for one answer. Here it runs a stand-in for hledger, which
stops at a chosen call until something was saved, and then goes on as hledger itself. So each
test tries every moment between two of these calls, and doesn't depend on luck.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from .conftest import hledger_program, run_live_stack
from .driver import App
from .test_budget import ACCOUNTS, CARD, CHECKING, GROCERIES, SALARY, SHOPPING

STAND_IN = """\
#!/bin/sh
# Each call takes the next number. The one that `stop_at` names lets those before it finish, and
# then waits until there's a file `go`.
at="{folder}"
[ -e "$at/stop_at" ] || exec "{hledger}" "$@"
n=1
until mkdir "$at/call-$n" 2>/dev/null; do n=$((n + 1)); done
if [ "$n" = "$(cat "$at/stop_at")" ]; then
    while [ "$(ls -d "$at"/done-* 2>/dev/null | wc -l)" -lt $((n - 1)) ]; do sleep 0.01; done
    : > "$at/stopped"
    until [ -e "$at/go" ]; do sleep 0.01; done
fi
"{hledger}" "$@"
status=$?
mkdir "$at/done-$n"
exit $status
"""
FILE = "transactions/2024.journal"
# The same transaction before and after: more was paid, for something else, and from checking.
BEFORE = f"2024-11-03 ! Shop  ; id:shop\n    {GROCERIES}  10 USD\n    {CARD}"
AFTER = f"2024-11-03 Shop  ; id:shop\n    {SHOPPING}  25 USD\n    {CHECKING}"
OTHERS = f"""

2024-11-01 Pay  ; id:pay
    {CHECKING}  100 USD
    {SALARY}

2024-11-05 Market  ; id:market
    {GROCERIES}  7 USD
    {CARD}

2024-11-06 Coat  ; id:coat
    {SHOPPING}  50 USD
    {CARD}
"""


@dataclass(frozen=True)
class Stops:
    """The stand-in, from the side of the test."""

    folder: Path

    def at(self, call: int) -> None:
        self.clear()
        (self.folder / "stop_at").write_text(str(call))

    @property
    def is_stopped(self) -> bool:
        return (self.folder / "stopped").exists()

    def go(self) -> None:
        (self.folder / "go").touch()

    def clear(self) -> None:
        for path in self.folder.iterdir():
            if path.is_dir():
                path.rmdir()
            elif path.name != "hledger":
                path.unlink()


@pytest.fixture(scope="module")
def stopping(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[App, Stops]]:
    workdir = tmp_path_factory.mktemp("stopping")
    folder = workdir / "stand-in"
    folder.mkdir()
    program = folder / "hledger"
    program.write_text(STAND_IN.format(folder=folder, hledger=hledger_program()))
    program.chmod(0o755)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HLEDGER_BIN", str(program))
        with (
            run_live_stack(
                workdir, books=workdir / "books", log_filename="acceptance-saving.log"
            ) as stack,
            stack.client() as client,
        ):
            yield App(client, stack.books), Stops(folder)


def by_hand(app: App, old: str, new: str) -> None:
    app.books.edit(FILE, old, new)


def in_the_app(app: App, old: str, new: str) -> None:
    app.send("PUT", "/api/entries/shop", {"expected": old, "text": new})


NOVEMBER = {"from": "2024-11-01", "to": "2024-11-30"}
LIST = {"q": "date:2024-11 acct:^Expenses any:tag:^everyday$", "counted": True}
QUESTIONS: dict[str, tuple[str, dict[str, Any]]] = {
    "budgets": ("/api/budget", {"month": "2024-11"}),
    "cash flow": ("/api/flow", NOVEMBER),
    "a counted list": ("/api/transactions", LIST),
    "a change": ("/api/changes", NOVEMBER),
}


# The app's own saves wait while hledger is reading, and an edit by hand comes at any time.
@pytest.mark.parametrize(
    ("name", "save"),
    [*((name, by_hand) for name in QUESTIONS), ("budgets", in_the_app)],
)
def test_an_answer_is_about_one_state(
    stopping: tuple[App, Stops], name: str, save: Callable[[App, str, str], None]
) -> None:
    app, stops = stopping
    path, params = QUESTIONS[name]
    stops.clear()
    app.books.fill(accounts=ACCOUNTS, entries=BEFORE + OTHERS)

    def ask() -> Any:
        return app.get(path, **params)

    before = ask()
    by_hand(app, BEFORE, AFTER)
    after = ask()
    assert before != after

    call, mixed = 0, []
    with ThreadPoolExecutor(2) as pool:
        while True:
            # The app was asked about the other state last, so it can't have kept the answer.
            by_hand(app, AFTER, BEFORE)
            app.get("/api/history", limit=1)
            call += 1
            stops.at(call)
            answer = pool.submit(ask)
            was_stopped = stopped_or_done(stops, answer)
            if was_stopped:
                saved = pool.submit(save, app, BEFORE, AFTER)
                # A save in the app may have to wait until hledger has said something.
                wait([saved], timeout=0.5)
                stops.go()
                saved.result()
            found = answer.result()
            stops.clear()
            if not was_stopped:
                break
            if found not in (before, after):
                mixed.append(call)
            assert ask() == after
    assert found == before
    assert call > 1, "hledger was never asked"
    assert not mixed, f"it's about both states if saved at these of {call - 1} calls"


def stopped_or_done(stops: Stops, answer: Future[Any]) -> bool:
    while not (stops.is_stopped or answer.done()):
        time.sleep(0.01)
    return stops.is_stopped
