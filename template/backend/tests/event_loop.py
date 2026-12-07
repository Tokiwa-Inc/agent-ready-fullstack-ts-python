"""What asyncio's debug mode reports about the event loops a test runs on, the CPU time
each step on one uses, and the blocking subprocess calls refused on a running event loop.

`tests/conftest.py` turns debug mode on for every event loop the suite starts, measures every
step, refuses blocking subprocess calls on any running event loop, and calls `Reported.check`
after each test.
"""

import asyncio
import gc
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from typing import Any, Final, override

from devtools.reference_core import REFERENCE_WORKLOAD_SECONDS, workload_seconds_here

HELD_SECONDS = 1.0
"""The CPU time one step may use on an event loop before its test fails, in seconds on the
reference core. The time a step waits, for a CPU or for anything else, does not count. The CPU
time of a garbage collection that runs during the step does not count."""

_WAITED = "Executing %s took %.3f seconds"
_HELD = "Executing %s used %.3f seconds of CPU, which is %.3f seconds on the reference core"
_UNMEASURED = asyncio.Handle._run


class _Collections(threading.local):
    """The CPU time of the garbage collections that ran on one thread. The values start on the
    class, so a collection that runs while a thread first reads them finds both."""

    started: float = 0.0
    seconds: float = 0.0


_COLLECTIONS = _Collections()


def _time_a_collection(phase: str, _info: dict[str, int]) -> None:
    now = time.thread_time()
    if phase == "start":
        _COLLECTIONS.started = now
    else:
        _COLLECTIONS.seconds += now - _COLLECTIONS.started


def _cpu_seconds_without_collections() -> float:
    """The CPU time this thread used so far, less the garbage collections that ran on it since
    `measure_every_step`."""
    return time.thread_time() - _COLLECTIONS.seconds


@dataclass(frozen=True)
class StepLimit:
    """The CPU time one step may use on a machine that runs `workload` in `workload_seconds` of
    CPU."""

    workload_seconds: float

    @property
    def seconds(self) -> float:
        """`HELD_SECONDS` on the reference core, in seconds of CPU on this machine."""
        return HELD_SECONDS * self.workload_seconds / REFERENCE_WORKLOAD_SECONDS

    def on_the_reference_core(self, seconds: float) -> float:
        """What `seconds` of CPU on this machine comes to on the reference core."""
        return seconds * REFERENCE_WORKLOAD_SECONDS / self.workload_seconds


def step_limit_on_this_machine() -> StepLimit:
    """The limit on this machine, from `workload_seconds_here` timed now."""
    return StepLimit(workload_seconds_here())


def measure_every_step(limit: StepLimit) -> None:
    """From now on, each step an event loop in this process runs logs a WARNING on the `asyncio`
    logger when it uses more than `limit.seconds` of CPU. The CPU time of a garbage collection
    that runs during a step does not count. The line names the CPU time on this machine and on
    the reference core. A second call replaces the limit, and times garbage collections once."""

    def measured(self: asyncio.Handle) -> None:
        started = _cpu_seconds_without_collections()
        _UNMEASURED(self)
        used = _cpu_seconds_without_collections() - started
        if used > limit.seconds:
            logging.getLogger("asyncio").warning(
                _HELD, self, used, limit.on_the_reference_core(used)
            )

    asyncio.Handle._run = measured
    if _time_a_collection not in gc.callbacks:
        gc.callbacks.append(_time_a_collection)


def hold_the_event_loop(seconds: float) -> None:
    """Uses `seconds` of CPU without returning to the event loop: the step a test holds on
    purpose."""
    until = time.thread_time() + seconds
    while time.thread_time() < until:
        pass


class BlockingSubprocessOnEventLoop(RuntimeError):
    """A blocking subprocess call ran on a thread with a running event loop."""


_BLOCKING_SUBPROCESS_TARGETS: Final[tuple[tuple[object, str, str], ...]] = (
    (subprocess, "run", "subprocess.run"),
    (subprocess, "call", "subprocess.call"),
    (subprocess, "check_call", "subprocess.check_call"),
    (subprocess, "check_output", "subprocess.check_output"),
    (subprocess.Popen, "wait", "subprocess.Popen.wait"),
    (subprocess.Popen, "communicate", "subprocess.Popen.communicate"),
    (os, "system", "os.system"),
    (os, "popen", "os.popen"),
)

_BLOCKING_SUBPROCESS: Final[tuple[tuple[object, str, str, Callable[..., Any]], ...]] = tuple(
    (owner, name, qualified, getattr(owner, name))
    for owner, name, qualified in _BLOCKING_SUBPROCESS_TARGETS
)


def _event_loop_running() -> bool:
    try:
        _ = asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _guarded(qualified: str, original: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(original)
    def checked(*args: Any, **kwargs: Any) -> Any:
        if _event_loop_running():
            raise BlockingSubprocessOnEventLoop(
                f"{qualified} ran on a thread with a running event loop. "
                "A blocking subprocess call holds the event loop, and fork() copies the process "
                "page tables on that thread as memory grows. "
                "In app code, run the command with asyncio.create_subprocess_exec or "
                "asyncio.to_thread inside app.waits.waiting, or move long work to a job in "
                "app/jobs.py. "
                "In a test, run it in a sync test or sync fixture, in asyncio.to_thread, or with "
                "asyncio.create_subprocess_exec."
            )
        return original(*args, **kwargs)

    return checked


def refuse_blocking_subprocess() -> None:
    """From now on, refuse blocking subprocess calls on any thread with a running event loop.
    A second call replaces the wrappers with the same guard."""
    for owner, name, qualified, original in _BLOCKING_SUBPROCESS:
        setattr(owner, name, _guarded(qualified, original))


class Reported(logging.Handler):
    """Every record the `asyncio` logger passes to it while it is installed."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    @override
    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def failures(self) -> list[str]:
        """Each record, except asyncio's own line that a step took long in wall time."""
        return [one.getMessage() for one in self.records if one.msg != _WAITED]

    def held_on_purpose(self) -> list[str]:
        """Each step that held an event loop so far, in CPU or in wall time, then removed, for a
        test that holds one on purpose. Every other record stays."""
        held = [one for one in self.records if one.msg in (_WAITED, _HELD)]
        self.records = [one for one in self.records if one.msg not in (_WAITED, _HELD)]
        return [one.getMessage() for one in held]

    def check(self) -> None:
        """Raises on each failure since the last check. Removes every record either way."""
        failures = self.failures()
        self.records = []
        if failures:
            raise AssertionError(
                "asyncio logged while this test ran. A line that says a step used seconds of CPU "
                "names a step that did CPU work on the event loop, in a route, a fixture or the "
                "lifespan. In a route, do less of that work, or run it in another process. "
                "`asyncio.to_thread` and a `def` route hide CPU work from this check, and the "
                "work can still hold the event loop through the interpreter lock. In a fixture or "
                "the lifespan, run it in `asyncio.to_thread`, as the lifespan does for "
                "`build_routes`. The "
                f"limit is {HELD_SECONDS} s of CPU on the reference core, a Google Cloud E2 "
                "core. The line says what the step uses there.\n" + "\n".join(failures)
            )


@contextmanager
def reported() -> Generator[Reported]:
    """Every record from WARNING up on the `asyncio` logger inside the block, kept out of the log
    the app writes to stdout. Restores the logger after."""
    logger = logging.getLogger("asyncio")
    handler = Reported()
    level, propagate = logger.level, logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    logger.propagate = False
    try:
        yield handler
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
        logger.propagate = propagate
