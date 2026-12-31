"""A step that runs more than `HELD_WORK` calls and loop turns on an event loop, or uses more than
`HELD_SECONDS` of CPU on it, is an error at teardown of its test, from either event loop a test
runs on. A step that only waits is not. Work in C code, on another thread, or in a garbage
collection adds nothing to the count. A loop of an installed package adds nothing."""

import asyncio
import re
import sys
import threading
from collections.abc import Callable, Generator

import pytest

from app.pacing import yield_now
from tests.event_loop import (
    HELD_WORK,
    Reported,
    StepLimit,
    hold_the_event_loop,
    longest_steps,
    measure_every_step,
)

GROSS = 0.1
"""A gross CPU limit short enough for a test to pass it."""


@pytest.fixture
def held_to(step_limit: StepLimit) -> Generator[Callable[[StepLimit], None]]:
    """Holds each step that starts after the call to another limit, until the test ends."""
    yield measure_every_step
    measure_every_step(step_limit)


def run(pytester: pytest.Pytester, source: str) -> pytest.RunResult:
    pytester.makeconftest("from tests.conftest import asyncio_logged, asyncio_reports\n")
    pytester.makepyfile(source)
    return pytester.runpytest("-p", "no:asyncio")


A_ROUTE = """
import asyncio
import gc
import sysconfig
import time
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.event_loop import hold_the_event_loop


def turns(count: int) -> None:
    for _ in range(count):
        pass


LIBRARY: dict[str, Any] = {{}}
exec(
    compile(
        "def turns(count):\\n    for _ in range(count):\\n        pass\\n",
        sysconfig.get_path("purelib") + "/library.py",
        "exec",
    ),
    LIBRARY,
)


class Finalized:
    def __init__(self) -> None:
        self.itself = self

    def __del__(self) -> None:
        turns({past})


def collects_for(seconds: float) -> None:
    collected = 0.0
    while collected < seconds:
        started = time.thread_time()
        gc.collect()
        collected += time.thread_time() - started


def test_a_route() -> None:
    app = FastAPI()

    @app.get("/step")
    async def step() -> None:
        {step}

    assert TestClient(app).get("/step").status_code == 200
"""


def run_a_route(pytester: pytest.Pytester, step: str) -> pytest.RunResult:
    return run(pytester, A_ROUTE.format(step=step, past=2 * HELD_WORK))


@pytest.mark.parametrize(
    "step",
    [
        f"turns({2 * HELD_WORK})",
        f"sum(map(lambda number: number, range({2 * HELD_WORK})))",
        f"sum(number for number in range({2 * HELD_WORK}))",
    ],
    ids=["loop turns", "calls", "generator resumes"],
)
def test_a_route_past_the_work_limit_is_an_error_that_counts_it(
    pytester: pytest.Pytester, asyncio_reports: Reported, step: str
) -> None:
    ran = run_a_route(pytester, step)

    ran.assert_outcomes(passed=1, errors=1)
    ran.stdout.fnmatch_lines([f"*ran * calls and loop turns, more than {HELD_WORK}*"])
    assert asyncio_reports.held_on_purpose() != []


@pytest.mark.parametrize(
    "step",
    [
        f"turns({HELD_WORK // 2})",
        f"sorted(range({4 * HELD_WORK}), key=abs)",
        f"await asyncio.to_thread(turns, {2 * HELD_WORK})",
        "Finalized(); gc.collect()",
        f"LIBRARY['turns']({2 * HELD_WORK})",
    ],
    ids=[
        "under the limit",
        "work in C",
        "work on another thread",
        "work in a collection",
        "loops of a library",
    ],
)
def test_a_route_whose_step_does_not_count_past_the_work_limit_passes(
    pytester: pytest.Pytester, asyncio_reports: Reported, step: str
) -> None:
    ran = run_a_route(pytester, step)

    ran.assert_outcomes(passed=1)
    asyncio_reports.held_on_purpose()


def test_a_route_past_the_gross_cpu_limit_is_an_error(
    pytester: pytest.Pytester,
    asyncio_reports: Reported,
    held_to: Callable[[StepLimit], None],
) -> None:
    held_to(StepLimit(work=sys.maxsize, seconds=GROSS))

    ran = run_a_route(pytester, f"hold_the_event_loop({2 * GROSS})")

    ran.assert_outcomes(passed=1, errors=1)
    ran.stdout.fnmatch_lines([f"*seconds of CPU, more than {GROSS:.3f}*"])
    assert asyncio_reports.held_on_purpose() != []


@pytest.mark.parametrize(
    "step",
    [f"time.sleep({2 * GROSS})", f"collects_for({2 * GROSS})"],
    ids=["a wait", "garbage collections"],
)
def test_a_route_whose_step_is_long_without_its_own_cpu_passes(
    pytester: pytest.Pytester,
    asyncio_reports: Reported,
    held_to: Callable[[StepLimit], None],
    step: str,
) -> None:
    held_to(StepLimit(seconds=GROSS))

    ran = run_a_route(pytester, step)

    ran.assert_outcomes(passed=1)
    assert asyncio_reports.held_on_purpose() != []


async def test_a_step_of_a_test_past_the_work_limit_is_reported(
    asyncio_reports: Reported,
) -> None:
    for _ in range(2 * HELD_WORK):
        pass
    await yield_now()

    assert len(asyncio_reports.failures()) == 1
    asyncio_reports.held_on_purpose()


async def test_the_same_step_counts_the_same_work_each_time(
    asyncio_reports: Reported, held_to: Callable[[StepLimit], None]
) -> None:
    async def turns() -> None:
        for _ in range(20_000):
            pass

    held_to(StepLimit(work=10_000))
    for _ in range(2):
        async with asyncio.TaskGroup() as group:
            _ = group.create_task(turns())

    counted = [re.findall(r"ran (\d+) calls", line) for line in asyncio_reports.held_on_purpose()]
    assert len(counted) == 2
    assert counted[0] == counted[1]


def test_a_step_keeps_its_count_when_a_step_on_another_thread_ends_first(
    asyncio_reports: Reported, held_to: Callable[[StepLimit], None]
) -> None:
    outlasting, other_ended = threading.Event(), threading.Event()

    async def turns_after_the_other_ended() -> None:
        outlasting.set()
        _ = other_ended.wait()
        for _ in range(20_000):
            pass

    async def ends_first() -> None:
        _ = outlasting.wait()

    held_to(StepLimit(work=10_000))
    thread = threading.Thread(target=asyncio.run, args=(turns_after_the_other_ended(),))
    thread.start()
    asyncio.run(ends_first())
    other_ended.set()
    thread.join()

    assert [line for line in asyncio_reports.held_on_purpose() if " calls and loop turns" in line]


async def test_a_hold_on_purpose_adds_no_loop_turns(
    asyncio_reports: Reported, held_to: Callable[[StepLimit], None]
) -> None:
    async def holds() -> None:
        hold_the_event_loop(GROSS)

    held_to(StepLimit(work=1_000))
    async with asyncio.TaskGroup() as group:
        _ = group.create_task(holds())

    assert asyncio_reports.failures() == []
    asyncio_reports.held_on_purpose()


async def test_the_longest_step_keeps_its_cpu_time(asyncio_reports: Reported) -> None:
    hold_the_event_loop(2 * GROSS)
    await yield_now()

    assert longest_steps()[0].seconds >= 2 * GROSS
    asyncio_reports.held_on_purpose()
