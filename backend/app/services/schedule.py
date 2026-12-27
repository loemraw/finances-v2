"""Doing something by itself at certain times of the day, in the server's time zone."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from threading import Event, Thread

logger = logging.getLogger(__name__)

_A_MINUTE = timedelta(minutes=1)

# Does what's due since a moment and hasn't been done yet. Stops early if the event is set.
type CatchUp = Callable[[datetime, Event], None]


@contextmanager
def at_times(times: Sequence[time], catch_up: CatchUp) -> Iterator[None]:
    """Catch up at each of these times for as long as the block runs, and at its start.

    It's also asked every minute in between, because something may have been in the way, and because
    a machine can sleep and its clock can be set. What's running at the end is finished first.
    """
    if not times:
        yield
        return
    is_over = Event()
    thread = Thread(target=_keep, args=(times, catch_up, is_over), name="schedule", daemon=True)
    thread.start()
    try:
        yield
    finally:
        is_over.set()
        thread.join()


def next_time(times: Sequence[time], now: datetime) -> datetime | None:
    """When one of these times of the day comes next. None if there are none."""
    return min((at for at in _around(times, now) if at > now), default=None)


def last_time(times: Sequence[time], now: datetime) -> datetime:
    """When one of these times of the day last came."""
    return max(at for at in _around(times, now) if at <= now)


def _keep(times: Sequence[time], catch_up: CatchUp, is_over: Event) -> None:
    wait = timedelta()
    while not is_over.wait(wait.total_seconds()):
        try:
            catch_up(last_time(times, datetime.now(UTC)), is_over)
        except Exception:
            logger.exception("What the app does by itself failed.")
        now = datetime.now(UTC)
        wait = min((next_time(times, now) or now) - now, _A_MINUTE)


def _around(times: Sequence[time], now: datetime) -> list[datetime]:
    today = now.astimezone().date()
    days = [today + timedelta(days=count) for count in (-1, 0, 1)]
    return [datetime.combine(day, at).astimezone(UTC) for day in days for at in times]
