import asyncio
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from types import ModuleType

import httpx
import pytest

from app import waits
from app.store.jobs import Leases
from app.store.migrate import MigrationBounds
from app.store.timeouts import SMALLEST_BOUND, TIMEOUTS, Timeouts
from app.worker import SHUTDOWN, Shutdown
from tests.bounds import (
    ShortenedBound,
    bound_constants,
    changed_constants,
    watched_bounds,
)
from tests.clock import elapse, hold_the_thread


def test_a_bound_under_the_shipped_one_is_refused_however_it_is_built() -> None:
    with pytest.raises(ShortenedBound, match=r"Timeouts\.acquire"):
        _ = Timeouts(acquire=0.2)
    with pytest.raises(ShortenedBound, match=r"Leases\.lease"):
        _ = Leases(lease=1.0, renewal=0.2)
    with pytest.raises(ShortenedBound, match=r"Shutdown\.cancel"):
        _ = replace(SHUTDOWN, cancel=0.05)
    with pytest.raises(ShortenedBound, match=r"MigrationBounds\.lock_wait"):
        _ = MigrationBounds(lock_wait=1.0)


def test_a_bound_that_no_work_can_end_within_or_that_is_longer_is_built() -> None:
    assert Shutdown(drain=0.0).drain == 0.0
    assert MigrationBounds(lock_wait=SMALLEST_BOUND).lock_wait == SMALLEST_BOUND
    assert Timeouts(acquire=TIMEOUTS.acquire * 2).acquire == TIMEOUTS.acquire * 2


def test_a_constant_bound_made_shorter_is_named() -> None:
    shipped = bound_constants()

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(waits, "CANCELLED_WITHIN_SECONDS", 0.01)
        [shorter] = changed_constants(shipped)

    assert shorter.startswith("app.waits.CANCELLED_WITHIN_SECONDS is 0.01 here")
    assert changed_constants(shipped) == []


@pytest.mark.parametrize(
    ("name", "ships", "shortened"),
    [
        ("CALL_SECONDS", 8.0, 0.05),
        ("LOOK_WAIT_S", 8, 1),
        ("FETCH_WITHIN", 30.0, 0.05),
        ("LOST_AFTER", timedelta(minutes=30), timedelta(seconds=1)),
        ("START_FOR", 600.0, 0.02),
        ("CLIENT_TIMEOUT", httpx.Timeout(10.0), httpx.Timeout(10.0, connect=0.1)),
    ],
)
def test_a_constant_that_says_a_time_is_a_bound(
    monkeypatch: pytest.MonkeyPatch, name: str, ships: object, shortened: object
) -> None:
    module = _a_module_of_the_app(monkeypatch, name, ships)
    shipped = bound_constants()

    monkeypatch.setattr(module, name, shortened)
    [shorter] = changed_constants(shipped)
    monkeypatch.setattr(module, name, ships)

    assert shorter.startswith(f"{module.__name__}.{name} is ")


@pytest.mark.parametrize(
    ("name", "ships", "changed"),
    [
        ("LOOK_EVERY_SECONDS", 30.0, 0.01),
        ("RETRY_PAUSE_SECONDS", 5.0, 0.01),
        ("READY_WITHIN", 300.0, -1.0),
        ("SWEPT_AFTER", timedelta(days=1), timedelta(0)),
        ("CALL_SECONDS", 8.0, 9.0),
    ],
)
def test_a_period_a_pause_a_zero_bound_and_a_longer_bound_are_free(
    monkeypatch: pytest.MonkeyPatch, name: str, ships: object, changed: object
) -> None:
    module = _a_module_of_the_app(monkeypatch, name, ships)
    shipped = bound_constants()

    monkeypatch.setattr(module, name, changed)
    shorter = changed_constants(shipped)
    monkeypatch.setattr(module, name, ships)

    assert shorter == []


def _a_module_of_the_app(monkeypatch: pytest.MonkeyPatch, name: str, value: object) -> ModuleType:
    module = ModuleType("app.a_module_of_a_test")
    setattr(module, name, value)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


async def test_a_test_ends_the_one_wait_it_names() -> None:
    with watched_bounds() as bounds:
        short = asyncio.get_running_loop().create_task(_timed_out(30.0))
        long = asyncio.get_running_loop().create_task(_timed_out(60.0))
        await bounds.run_out(30.0)

        assert await short
        assert not long.done()
        bounds.at_once(90.0)
        assert await _timed_out(90.0)
        _ = long.cancel()

    assert bounds.ran_out == [30.0, 90.0]


async def test_a_wait_that_ended_by_itself_is_not_ended_again() -> None:
    with watched_bounds() as bounds:
        async with asyncio.timeout(30.0):
            await elapse(0)
        ended = bounds.end(30.0)

    assert ended == 0


async def test_a_test_does_not_wait_for_a_bound_that_already_ran_out() -> None:
    with watched_bounds() as bounds:
        assert await _timed_out(0.001)
        async with asyncio.timeout(30.0):
            await bounds.run_out(0.001)

    assert bounds.ran_out == []


@pytest.mark.parametrize("bound", [0.5, 0.05], ids=["within the bound", "past the bound"])
async def test_a_stall_before_a_timer_is_armed_does_not_hide_its_bound(bound: float) -> None:
    with watched_bounds() as bounds, pytest.raises(TimeoutError):
        wait = asyncio.timeout(bound)
        hold_the_thread(0.1)
        async with wait:
            await bounds.run_out(bound)
            _ = await asyncio.Event().wait()

    assert bounds.ran_out == [bound]


async def test_what_is_left_of_a_bound_is_known_by_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _a_module_of_the_app(monkeypatch, "monotonic", time.monotonic)
    with watched_bounds() as bounds:
        clock: Callable[[], float] = vars(module)["monotonic"]
        deadline = clock() + 0.5
        hold_the_thread(0.1)
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(deadline - clock()):
                await bounds.run_out(0.5)
                _ = await asyncio.Event().wait()

    assert bounds.ran_out == [0.5]


async def _timed_out(seconds: float) -> bool:
    try:
        async with asyncio.timeout(seconds):
            _ = await asyncio.Event().wait()
    except TimeoutError:
        return True
    return False
