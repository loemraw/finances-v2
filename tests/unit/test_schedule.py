"""When something is done by itself, with the real clock where it's about waiting."""

from __future__ import annotations

import threading
import time as clock
from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta

import pytest
from app.config import Settings
from app.services.schedule import at_times, last_time, next_time

MORNING, EVENING = time(6, 30), time(18, 30)


@pytest.fixture()
def new_york(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "America/New_York")
    clock.tzset()
    yield
    monkeypatch.undo()
    clock.tzset()


@pytest.mark.parametrize(
    ("now", "last", "coming"),
    [
        ("2026-01-05T11:30", "2026-01-05T11:30", "2026-01-05T23:30"),
        ("2026-01-05T11:29", "2026-01-04T23:30", "2026-01-05T11:30"),
        ("2026-01-06T02:00", "2026-01-05T23:30", "2026-01-06T11:30"),
        # The clocks go forward in that night, and back in the other one.
        ("2026-03-08T06:00", "2026-03-07T23:30", "2026-03-08T10:30"),
        ("2026-11-01T05:00", "2026-10-31T22:30", "2026-11-01T11:30"),
    ],
)
def test_the_times_are_those_of_the_server(
    new_york: None, now: str, last: str, coming: str
) -> None:
    moment, before, after = (
        datetime.fromisoformat(text).replace(tzinfo=UTC) for text in (now, last, coming)
    )
    assert last_time([EVENING, MORNING], moment) == before
    assert next_time([EVENING, MORNING], moment) == after


def test_it_happens_at_the_start_and_at_its_time_whatever_goes_wrong() -> None:
    since: list[datetime] = []

    def fail(latest: datetime, is_over: threading.Event) -> None:
        since.append(latest)
        raise RuntimeError("no luck")

    earlier, soon = (
        (datetime.now() + timedelta(seconds=seconds)).time() for seconds in (-3600, 2)
    )
    with at_times([earlier, soon], fail):
        clock.sleep(1)
        assert len(since) == 1
        clock.sleep(2)

    assert since == [last_time([earlier], since[1]), last_time([soon], since[1])]


def test_what_is_running_at_the_end_is_finished() -> None:
    started = threading.Event()
    finished: list[bool] = []

    def work(latest: datetime, is_over: threading.Event) -> None:
        started.set()
        finished.append(is_over.wait(10))

    with at_times([MORNING], work):
        assert started.wait(10)
    assert finished == [True]


def test_no_times_mean_never() -> None:
    assert next_time([], datetime.now(UTC)) is None
    with at_times([], lambda latest, is_over: pytest.fail("It ran")):
        pass


def test_the_setting() -> None:
    assert Settings(sync_times="6:30, 18:30,").sync_time_list() == [MORNING, EVENING]
    assert Settings(sync_times="").sync_time_list() == []
    for wrong in ("noon", "25:00", "6.30"):
        with pytest.raises(ValueError, match="SYNC_TIMES"):
            Settings(sync_times=wrong).sync_time_list()
