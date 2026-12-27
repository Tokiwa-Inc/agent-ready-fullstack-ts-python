import asyncio
from dataclasses import replace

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
from tests.clock import elapse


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

    assert shorter.startswith("app.waits.CANCELLED_WITHIN_SECONDS is 0.01 s here")
    assert changed_constants(shipped) == []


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


async def _timed_out(seconds: float) -> bool:
    try:
        async with asyncio.timeout(seconds):
            _ = await asyncio.Event().wait()
    except TimeoutError:
        return True
    return False
