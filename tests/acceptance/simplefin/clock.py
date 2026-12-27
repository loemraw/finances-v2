"""Letting time pass for the app, and waiting for what it does by itself."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..conftest import LiveStack
from .bank import Bank

_MOMENT = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)")
_DAY = re.compile(r'(?<=")\d{4}-\d\d-\d\d(?=")')


@dataclass(frozen=True)
class Clock:
    bank: Bank
    stack: LiveStack
    settings: dict[str, str]  # the app reads them when it starts

    def at(self, moment: datetime) -> str:
        """As in SYNC_TIMES: on the clock where the server is."""
        return moment.astimezone(self._zone).strftime("%H:%M")

    def off_for(self, *times: str, **ago: float) -> None:
        """The app was off for so long, and starts again with these times for syncing.

        To the app it looks as if everything it knows about the banks was that much older. With
        a negative time it's from the future, as if the clock had been ahead.
        """
        self.stack.stop()

        def earlier(found: re.Match[str]) -> str:
            return (datetime.fromisoformat(found[0]) - timedelta(**ago)).isoformat()

        def earlier_day(found: re.Match[str]) -> str:
            days = timedelta(days=timedelta(**ago).days)
            return (date.fromisoformat(found[0]) - days).isoformat()

        for path in self.stack.connections.glob("*.json"):
            text = path.read_text(encoding="utf-8")
            text = _DAY.sub(earlier_day, _MOMENT.sub(earlier, text))
            path.write_text(text, encoding="utf-8")
        self.settings["SYNC_TIMES"] = ",".join(times)
        self.stack.restart()

    def miss_a_time(self) -> str:
        """The app was off for two hours, with a time to sync in between. Returns that."""
        missed = self.at(datetime.now(UTC) - timedelta(hours=1))
        self.off_for(missed, hours=2)
        return missed

    def next(self, clock_time: str) -> datetime:
        """When it's that time again."""
        here = datetime.now(self._zone)
        hour, minute = map(int, clock_time.split(":"))
        due = here.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return due if due > here else due + timedelta(days=1)

    @property
    def _zone(self) -> ZoneInfo:
        return ZoneInfo(self.stack.books.time_zone)


def connections(bank: Bank) -> list[dict[str, Any]]:
    """The oldest one first."""
    found: list[dict[str, Any]] = bank.app.get("/api/connections")["connections"]
    return found


def moment(text: str) -> datetime:
    """From the API, which gives every moment in UTC."""
    found = datetime.fromisoformat(text)
    assert found.utcoffset() == timedelta(0), text
    return found


def is_now(text: str) -> bool:
    return abs(datetime.now(UTC) - moment(text)) < timedelta(seconds=30)


def wait_until(what: Callable[[], object], within: float = 20) -> None:
    deadline = time.monotonic() + within
    while not what():
        assert time.monotonic() < deadline, f"not within {within} seconds"
        time.sleep(0.2)


def stays(what: Callable[[], object], value: object, seconds: float = 4) -> None:
    """Nothing happens for so many seconds."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        assert what() == value
        time.sleep(0.2)
