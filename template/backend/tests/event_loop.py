"""What asyncio's debug mode reports about the event loops a test runs on, the work each step
on one does, and what is refused: a blocking subprocess call on a running event loop, and an
asyncio primitive used on a second one.

`tests/conftest.py` turns debug mode on for every event loop the suite starts, measures every
step, refuses both, and calls `Reported.check` after each test.
"""

import asyncio
import gc
import heapq
import logging
import os
import subprocess
import sys
import sysconfig
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from inspect import iscoroutinefunction
from types import CodeType
from typing import Any, Final, override

HELD_WORK: Final = 3_000_000
"""The calls and loop turns one step may run on an event loop before its test fails. A call is
each start and each resume of a Python function or generator, in any module. A loop turn is each
jump back in a module that is not of the standard library or of an installed package. The speed of
the machine and its load add nothing to the count. What the process built before the step, such
as a cache, can change it. Code in C adds nothing, and a garbage collection adds nothing."""

HELD_SECONDS: Final = 5.0
"""The CPU time one step may use on an event loop before its test fails, in seconds on the
machine that runs it. It stops a gross hold in code that `HELD_WORK` does not count, such as a
long call into C. It is far above what a step that passes uses on a slow or busy machine. The
time a step waits does not count, and the CPU time of a garbage collection does not count."""

SHOWN_STEPS: Final = 3
"""How many steps `longest_steps` keeps."""

_TOOL: Final = 3
_TOOL_NAME: Final = "tests.event_loop"
_LIBRARIES: Final = (
    "<frozen ",
    *(sysconfig.get_path(name) for name in ("stdlib", "platstdlib", "purelib", "platlib")),
)
_WAITED = "Executing %s took %.3f seconds"
_WORKED = "Executing %s ran %d calls and loop turns, more than %d"
_HELD = "Executing %s used %.3f seconds of CPU, more than %.3f"
_UNMEASURED = asyncio.Handle._run


class _Thread(threading.local):
    """What one thread ran and what its garbage collections took. The values start on the class,
    so a collection that runs while a thread first reads them finds them."""

    work: int = 0
    work_before_collection: int = 0
    collection_started: float = 0.0
    collection_seconds: float = 0.0


_THREAD = _Thread()


def _leave_out_a_collection(phase: str, _info: dict[str, int]) -> None:
    now = time.thread_time()
    if phase == "start":
        _THREAD.collection_started = now
        _THREAD.work_before_collection = _THREAD.work
    else:
        _THREAD.collection_seconds += now - _THREAD.collection_started
        _THREAD.work = _THREAD.work_before_collection


def hold_the_event_loop(seconds: float) -> None:
    """Uses `seconds` of CPU without returning to the event loop: the step a test holds on
    purpose. Its loop adds no loop turns: their count depends on the speed of the machine."""
    until = time.thread_time() + seconds
    while time.thread_time() < until:
        pass


def _count_a_call(_code: CodeType, _offset: int, thread: _Thread = _THREAD) -> None:
    thread.work += 1


def _count_a_loop_turn(
    code: CodeType,
    source: int,
    target: int,
    thread: _Thread = _THREAD,
    ignored: object = sys.monitoring.DISABLE,
    libraries: tuple[str, ...] = _LIBRARIES,
    held: CodeType = hold_the_event_loop.__code__,
) -> object:
    if target > source or code is held or code.co_filename.startswith(libraries):
        return ignored
    thread.work += 1
    return None


_COUNTED: Final = (
    (sys.monitoring.events.PY_START, _count_a_call),
    (sys.monitoring.events.PY_RESUME, _count_a_call),
    (sys.monitoring.events.JUMP, _count_a_loop_turn),
)


class _Steps:
    """The steps that run now, on every thread. Work counts only while there is one, so the work
    between two steps runs no callback."""

    def __init__(self) -> None:
        self._running: int = 0
        self._changes: threading.Lock = threading.Lock()

    def start(self) -> None:
        with self._changes:
            self._running += 1
            if self._running == 1:
                for event, count in _COUNTED:
                    sys.monitoring.register_callback(_TOOL, event, count)

    def end(self) -> None:
        with self._changes:
            self._running -= 1
            if self._running == 0:
                for event, _ in _COUNTED:
                    sys.monitoring.register_callback(_TOOL, event, None)


_STEPS: Final = _Steps()


def _count_work() -> None:
    """Counts each call and loop turn of each thread from now on, while a step runs. Raises
    `ValueError` when another tool holds the `sys.monitoring` id."""
    if sys.monitoring.get_tool(_TOOL) == _TOOL_NAME:
        return
    events = sys.monitoring.events
    sys.monitoring.use_tool_id(_TOOL, _TOOL_NAME)
    sys.monitoring.set_events(_TOOL, events.PY_START | events.PY_RESUME | events.JUMP)
    gc.callbacks.append(_leave_out_a_collection)


@contextmanager
def uncounted() -> Generator[None]:
    """No call or loop turn counts inside the block, on any thread. For a test that reads the
    stack of a running thread: a callback that counts would head that stack. A step then fails
    only past `HELD_SECONDS`."""
    counted = sys.monitoring.get_events(_TOOL)
    sys.monitoring.set_events(_TOOL, 0)
    try:
        yield
    finally:
        sys.monitoring.set_events(_TOOL, counted)


def _cpu_seconds_without_collections() -> float:
    """The CPU time this thread used so far, less the garbage collections that ran on it since
    `measure_every_step`."""
    return time.thread_time() - _THREAD.collection_seconds


@dataclass(frozen=True)
class StepLimit:
    """The work and the CPU time one step may use."""

    work: int = HELD_WORK
    seconds: float = HELD_SECONDS


@dataclass(frozen=True, order=True)
class Step:
    """What one step used, and the test it ran in."""

    seconds: float
    work: int
    test: str


_LONGEST: list[Step] = []


def longest_steps() -> list[Step]:
    """The `SHOWN_STEPS` steps of this process that used the most CPU time, the longest first. It
    is data for a person, and fails no test."""
    return sorted(_LONGEST, reverse=True)


def keep_if_long(step: Step) -> None:
    """Keeps `step` for `longest_steps` when it is one of the longest so far."""
    if len(_LONGEST) < SHOWN_STEPS:
        heapq.heappush(_LONGEST, step)
    elif step.seconds > _LONGEST[0].seconds:
        _ = heapq.heapreplace(_LONGEST, step)


def measure_every_step(limit: StepLimit) -> None:
    """From now on, each step an event loop in this process runs logs a WARNING on the `asyncio`
    logger when it runs more than `limit.work` calls and loop turns, or uses more than
    `limit.seconds` of CPU. A garbage collection that runs during a step counts for neither.
    Work on another thread counts for neither. A second call replaces the limit."""
    _count_work()

    def measured(self: asyncio.Handle) -> None:
        _STEPS.start()
        try:
            worked = _THREAD.work
            started = _cpu_seconds_without_collections()
            _UNMEASURED(self)
            used = _cpu_seconds_without_collections() - started
            work = _THREAD.work - worked
        finally:
            _STEPS.end()
        if len(_LONGEST) < SHOWN_STEPS or used > _LONGEST[0].seconds:
            test = os.environ.get("PYTEST_CURRENT_TEST", "outside a test")
            keep_if_long(Step(used, work, test))
        if work > limit.work:
            logging.getLogger("asyncio").warning(_WORKED, self, work, limit.work)
        if used > limit.seconds:
            logging.getLogger("asyncio").warning(_HELD, self, used, limit.seconds)

    asyncio.Handle._run = measured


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


_LOOP_BOUND: Final[tuple[tuple[type, str], ...]] = (
    (asyncio.Lock, "acquire"),
    (asyncio.Semaphore, "acquire"),
    (asyncio.Event, "wait"),
    (asyncio.Event, "set"),
    (asyncio.Queue, "get"),
    (asyncio.Queue, "put"),
    (asyncio.Queue, "put_nowait"),
)

_UNBOUND: Final[tuple[tuple[type, str, Callable[..., Any]], ...]] = tuple(
    (owner, name, getattr(owner, name)) for owner, name in _LOOP_BOUND
)


def _binding(original: Callable[..., Any]) -> Callable[..., Any]:
    if iscoroutinefunction(original):

        @wraps(original)
        async def awaited(primitive: Any, *args: Any) -> Any:
            _ = primitive._get_loop()
            return await original(primitive, *args)

        return awaited

    @wraps(original)
    def called(primitive: Any, *args: Any) -> Any:
        if _event_loop_running():
            _ = primitive._get_loop()
        return original(primitive, *args)

    return called


def bind_every_primitive() -> None:
    """From now on, each use of an asyncio lock, semaphore, event or queue binds it to the running
    loop, as its first contended use does, so a use on a second loop raises `RuntimeError` on
    every run. A second call replaces the wrappers with the same guard."""
    for owner, name, original in _UNBOUND:
        setattr(owner, name, _binding(original))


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
        """Each step that held an event loop so far, in work, CPU or wall time, then removed, for a
        test that holds one on purpose. Every other record stays."""
        steps = (_WAITED, _WORKED, _HELD)
        held = [one for one in self.records if one.msg in steps]
        self.records = [one for one in self.records if one.msg not in steps]
        return [one.getMessage() for one in held]

    def check(self) -> None:
        """Raises on each failure since the last check. Removes every record either way."""
        failures = self.failures()
        self.records = []
        if failures:
            raise AssertionError(
                "asyncio logged while this test ran. A line that says a step ran calls and loop "
                "turns, or used seconds of CPU, names a step that did CPU work on the event loop, "
                "in a route, a fixture or the lifespan. In a route, do less of that work, or run "
                "it in another process. `asyncio.to_thread` and a `def` route hide CPU work "
                "from this check, and the work can still hold the event loop through the "
                "interpreter lock. In a fixture or the lifespan, run it in `asyncio.to_thread`, "
                "as the lifespan does for `build_routes`. The limits are `HELD_WORK` and "
                "`HELD_SECONDS` in `tests/event_loop.py`.\n" + "\n".join(failures)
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
