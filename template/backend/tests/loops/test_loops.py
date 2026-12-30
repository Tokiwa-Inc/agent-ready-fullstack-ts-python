"""A loop waits for the database within a bound, and stops its process past it.
`docs/adr/template/0027`."""

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Final

import pytest

from app.loops import rounds
from app.store import DatabaseUnavailable
from tests.bounds import watched_bounds
from tests.conftest import Logged

RETRY_AFTER: Final = 1


def unavailable() -> DatabaseUnavailable:
    lost = DatabaseUnavailable("the connection ended", retry_after=RETRY_AFTER)
    lost.__cause__ = ConnectionResetError("the server closed the socket")
    return lost


def scripted(
    turns: Iterable[Exception | None],
) -> tuple[Callable[[], Awaitable[None]], list[float]]:
    """A round that raises each exception of `turns` in turn and ends on each `None`, and the
    time each run started."""
    left = iter(turns)
    started: list[float] = []

    async def each_round() -> None:
        started.append(time.monotonic())
        turn = next(left)
        if turn is not None:
            raise turn

    return each_round, started


def waits_in(logged: Logged) -> list[tuple[str, str, str | None]]:
    return [
        (line["loop"], line["refusal"], line["cause"])
        for line in logged()
        if line["message"] == "loop waits for the database"
    ]


async def test_any_other_error_stops_the_loop_at_once(lines: Logged) -> None:
    each_round, started = scripted([ValueError("a bug")])

    with pytest.raises(ValueError, match="a bug"):
        await rounds("a loop", each_round)

    assert len(started) == 1
    assert waits_in(lines) == []


async def test_a_loop_whose_stop_event_is_already_set_runs_no_round(
    lines: Logged,
) -> None:
    each_round, started = scripted([None])
    stop = asyncio.Event()
    stop.set()

    await rounds("a loop", each_round, stop=stop)

    assert started == []
    assert waits_in(lines) == []


async def test_a_loop_stops_waiting_for_the_database_when_stop_is_set(
    lines: Logged,
) -> None:
    long_retry = DatabaseUnavailable("the connection ended", retry_after=30)
    long_retry.__cause__ = ConnectionResetError("the server closed the socket")
    each_round, started = scripted([long_retry])
    stop, ran = asyncio.Event(), asyncio.Event()

    async def round_that_signals() -> None:
        try:
            await each_round()
        finally:
            ran.set()

    async def trigger_stop() -> None:
        _ = await ran.wait()
        stop.set()

    with watched_bounds() as bounds:
        async with asyncio.TaskGroup() as group:
            _ = group.create_task(rounds("a loop", round_that_signals, stop=stop))
            _ = group.create_task(trigger_stop())

    assert len(started) == 1
    assert not bounds.ran_out_by_itself(long_retry.retry_after)
    assert waits_in(lines) == [("a loop", "DatabaseUnavailable", "ConnectionResetError")]


async def test_a_loop_does_not_wait_when_each_round_sets_stop_before_failing(
    lines: Logged,
) -> None:
    stop = asyncio.Event()
    calls = 0

    async def stopping_round() -> None:
        nonlocal calls
        calls += 1
        stop.set()
        raise unavailable()

    await rounds("a loop", stopping_round, stop=stop)

    assert calls == 1
    assert waits_in(lines) == []
