"""A test ends a product's bound. It does not shorten it.

A bound is how long one wait of the product may last. A shortened bound also covers work that
must succeed, and a loaded machine does not finish that work in time. So each test keeps the
shipped bound, or a longer one, and ends the one wait that it tests:

- A wait that an event loop times: `watched_bounds` ends its timer on the test's signal.
- A wait that Postgres times: set the setting on the one session, before the statement that must
  end, or end the lease with a write.
- The bound of a part of `GET /reads`: `end_this_part_s_bound`, in the route of the part.

The part bound is short, and a part that it ends is a normal answer of the product: it leaves its
group. So no shipped length lets work that must succeed finish on a loaded machine.
`hold_part_bounds` takes the clock out of it for the whole process of a test.

`refuse_shortened_bounds` raises `ShortenedBound` where a bound under the shipped one is built.
`changed_constants` names each constant bound that a test made shorter.

A constant of the app bounds a wait when its name says a time (`SECONDS`, `S`, `MS`,
`MILLISECONDS`, `WITHIN`, `TIMEOUT`, `AFTER` or `FOR`) and its value is a number, a
`timedelta` or an `httpx.Timeout`. A name that says `EVERY` is a period, and a name that says
`PAUSE` is a delay before the next try. No work fails when one of them ends, so a test can
shorten it. A test can also set a bound to zero or less: no work ends within it, at any load."""

import asyncio
import re
import sys
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from types import ModuleType
from typing import Any, Final, Self, cast, final, override

import httpx
import pytest

from app import reads
from app.read_limits import LIMITS
from app.reads import Limits
from app.store.jobs import LEASES, Leases
from app.store.migrate import MIGRATION_BOUNDS, MigrationBounds
from app.store.timeouts import SMALLEST_BOUND, TIMEOUTS, Timeouts
from app.worker import SHUTDOWN, Shutdown
from tests.clock import elapse

STOPS: Final = Shutdown(drain=300.0, cancel=400.0, return_within=500.0, close=600.0)
"""A stop whose bounds differ, and are each longer than any test takes. So a phase of the stop
ends only when the test ends it."""


@final
class _Clocked(float):
    """A value made from a read of the monotonic clock. `stopped` is what the same value is where
    the clock stands still between the reads: 0 for a read, the delay for a deadline, and the
    whole bound for what is left of one."""

    stopped: float = 0.0

    def __new__(cls, value: float, stopped: float = 0.0) -> Self:
        made = super().__new__(cls, value)
        made.stopped = stopped
        return made

    @override
    def __add__(self, other: float) -> "_Clocked":
        return _Clocked(float(self) + float(other), self.stopped + _stopped(other))

    @override
    def __radd__(self, other: float) -> "_Clocked":
        return self + other

    @override
    def __sub__(self, other: float) -> "_Clocked":
        return _Clocked(float(self) - float(other), self.stopped - _stopped(other))

    @override
    def __rsub__(self, other: float) -> "_Clocked":
        return _Clocked(float(other) - float(self), _stopped(other) - self.stopped)


def _stopped(value: float) -> float:
    return value.stopped if isinstance(value, _Clocked) else value


def _armed_for(bound: float, seconds: float) -> bool:
    return abs(seconds - bound) <= 1e-9


def _names_of(clock: Callable[[], float]) -> list[tuple[ModuleType, str]]:
    """Each name that a loaded module of the product holds for `clock`, as an import of the
    function from `time` binds one."""
    return [
        (module, name)
        for loaded, module in list(sys.modules.items())
        if loaded.split(".")[0] in ("app",)
        for name, value in list(vars(module).items())
        if value is clock
    ]


@final
class _Timer:
    def __init__(self, callback: Callable[[], object]) -> None:
        self.ran: bool = False
        self._callback: Callable[[], object] = callback

    def run(self) -> None:
        if not self.ran:
            self.ran = True
            _ = self._callback()


@final
class Bounds:
    """The timers that an event loop armed while `watched_bounds` watched. A timer is known by the
    seconds that the code asked for, never by a measured time, so no stall of the machine hides
    one."""

    def __init__(self) -> None:
        self.ran_out: list[float] = []
        """The bound of each timer that the test ended, in the order it ended."""
        self._armed: list[tuple[float, asyncio.Handle, _Timer]] = []
        self._at_once: tuple[float, ...] = ()

    def at_once(self, *bounds: float) -> None:
        """From now on, end each wait that is armed for one of `bounds` seconds on the next turn
        of its loop, after what it waits for blocks."""
        self._at_once = bounds

    def end(self, bound: float) -> int:
        """End each wait for `bound` seconds that is armed now, and return how many ended."""
        return sum(
            self._run_out(bound, handle, timer)
            for armed, handle, timer in list(self._armed)
            if _armed_for(bound, armed)
        )

    async def run_out(self, bound: float) -> None:
        """Wait until a wait for `bound` seconds is armed, then end it. Returns at once when
        one already ran out by itself."""
        while not (self.end(bound) or self._passed(bound)):
            await elapse(0.001)

    def _passed(self, bound: float) -> bool:
        return any(
            timer.ran and not handle.cancelled() and _armed_for(bound, armed)
            for armed, handle, timer in self._armed
        )

    def _run_out(self, bound: float, handle: asyncio.Handle, timer: _Timer) -> bool:
        if handle.cancelled() or timer.ran:
            return False
        handle.cancel()
        self.ran_out.append(bound)
        handle.get_context().run(timer.run)
        return True

    def ran_out_by_itself(self, bound: float) -> bool:
        """Whether a wait for `bound` seconds lasted until its own timer ended it. A test of a wait
        that something else must end asserts that this is false."""
        return self._passed(bound)

    def watch(
        self,
        loop: asyncio.AbstractEventLoop,
        seconds: float,
        handle: asyncio.Handle,
        timer: _Timer,
    ) -> None:
        self._armed.append((seconds, handle, timer))
        for bound in self._at_once:
            if _armed_for(bound, seconds):
                _ = loop.call_soon(self._run_out, bound, handle, timer)


def _watching_passed_deadlines(bounds: Bounds) -> Callable[[asyncio.Timeout, float | None], None]:
    """`asyncio.Timeout.reschedule`, which shows `bounds` a deadline that passed before it is armed.
    asyncio arms no timer for one, and ends the wait on the next turn of the loop."""
    rescheduled_by = asyncio.Timeout.reschedule

    def reschedule(wait: asyncio.Timeout, when: float | None) -> None:
        rescheduled_by(wait, when)
        held = cast(Any, wait)
        if when is None or isinstance(held._timeout_handler, asyncio.TimerHandle):
            return
        loop = asyncio.get_running_loop()
        timer = _Timer(held._on_timeout)
        held._timeout_handler.cancel()
        held._timeout_handler = loop.call_soon(timer.run)
        bounds.watch(loop, _stopped(when), held._timeout_handler, timer)

    return reschedule


@contextmanager
def watched_bounds() -> Generator[Bounds]:
    """Watch each timer that any event loop of this process arms, until the block ends. A deadline
    that is made and armed inside the block is known by its bound. An `asyncio.timeout` is known
    also where its deadline passed before it was armed. An `asyncio.wait_for` of a remainder at or
    below zero, and an anyio scope past its deadline, are not."""
    bounds = Bounds()
    armed_by = asyncio.BaseEventLoop.call_at
    read = time.monotonic

    def monotonic() -> float:
        return _Clocked(read())

    def call_at(
        loop: asyncio.BaseEventLoop,
        when: float,
        callback: Callable[..., object],
        *args: Any,
        context: Any = None,
    ) -> asyncio.TimerHandle:
        timer = _Timer(lambda: callback(*args))
        seconds = _stopped(when - loop.time())
        handle = armed_by(loop, when, timer.run, context=context)
        bounds.watch(loop, seconds, handle, timer)
        return handle

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(asyncio.BaseEventLoop, "call_at", call_at)
        patched.setattr(asyncio.Timeout, "reschedule", _watching_passed_deadlines(bounds))
        patched.setattr(time, "monotonic", monotonic)
        for module, name in _names_of(read):
            patched.setattr(module, name, monotonic)
        yield bounds


class ShortenedBound(AssertionError):
    """A test built a bound of the product that is shorter than the shipped one."""


_BOUND_FIELDS: Final[tuple[tuple[type, object, tuple[str, ...]], ...]] = (
    (Timeouts, TIMEOUTS, ("statement", "idle_in_transaction", "acquire", "connect", "held")),
    (Leases, LEASES, ("lease",)),
    (Shutdown, SHUTDOWN, ("drain", "cancel", "return_within", "close")),
    (MigrationBounds, MIGRATION_BOUNDS, ("lock_wait", "statement")),
    (Limits, LIMITS, ("part_bound_seconds",)),
)

_THIS_PART: ContextVar[asyncio.Timeout] = ContextVar("the bound of this part")

SHIPPED_PART_BOUND: Final = reads.part_bound
"""The bound of a part as the product arms it, which `hold_part_bounds` replaces. A test of it puts
it back for its own run."""

_HELD: Final = pytest.MonkeyPatch()


def _held_part_bound(seconds: float) -> asyncio.Timeout:
    del seconds
    bound = asyncio.timeout(None)
    _ = _THIS_PART.set(bound)
    return bound


def hold_part_bounds() -> None:
    """Make the bound of each part of `GET /reads` run out only when a test ends it, for the rest
    of this process."""
    _HELD.setattr(reads, "part_bound", _held_part_bound)


def end_this_part_s_bound() -> None:
    """End the bound of the part whose route calls this. The part leaves its group at its next
    `await` that does not return at once. Raises `LookupError` outside a part."""
    _THIS_PART.get().reschedule(0.0)


_NOTHING_ENDS_WITHIN: Final[Mapping[tuple[type, str], float]] = {
    (MigrationBounds, "lock_wait"): SMALLEST_BOUND,
}
"""A field whose shortest value is above zero. No work ends within it, so none must."""


def _refusing(built: type, shipped: object, fields: tuple[str, ...]) -> Callable[..., None]:
    made: Callable[..., None] = vars(built)["__init__"]

    def __init__(self: object, *args: Any, **kwargs: Any) -> None:
        made(self, *args, **kwargs)
        for field in fields:
            value, least = getattr(self, field), getattr(shipped, field)
            if 0 < value < least and value != _NOTHING_ENDS_WITHIN.get((built, field)):
                raise ShortenedBound(
                    f"{built.__name__}.{field} is {value} s here and ships as {least} s. Work "
                    f"that must succeed runs under it too, and a loaded machine does not finish "
                    f"it in time. Keep the shipped bound, and end the wait under test with "
                    f"tests.bounds.watched_bounds."
                )

    return __init__


_REFUSAL: Final = pytest.MonkeyPatch()


def refuse_shortened_bounds() -> None:
    """Make each bound type of the product raise `ShortenedBound` for a value under the shipped
    one, for the rest of this process."""
    for built, shipped, fields in _BOUND_FIELDS:
        _REFUSAL.setattr(built, "__init__", _refusing(built, shipped, fields))


_SAYS_A_TIME: Final = re.compile(r"(^|_)(SECONDS|S|MS|MILLISECONDS|WITHIN|TIMEOUT|AFTER|FOR)(_|$)")
_SAYS_NO_BOUND: Final = re.compile(r"(^|_)(EVERY|PAUSE)(_|$)")


def _length(value: object) -> float | None:
    """How long `value` is, in the unit that the name of its constant says, or `None` where it
    is no length of time."""
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, httpx.Timeout):
        phases = [seconds for seconds in value.as_dict().values() if seconds is not None]
        return min(phases, default=None)
    if isinstance(value, int | float) and not isinstance(value, bool):
        return value
    return None


def bound_constants() -> dict[tuple[str, str], float]:
    """Each constant of a loaded module of the app that bounds a wait, by module and name."""
    return {
        (name, constant): length
        for name, module in list(sys.modules.items())
        if name.split(".")[0] == "app"
        for constant, value in list(vars(module).items())
        if constant.isupper()
        and _SAYS_A_TIME.search(constant)
        and not _SAYS_NO_BOUND.search(constant)
        and (length := _length(value)) is not None
    }


def changed_constants(shipped: Mapping[tuple[str, str], float]) -> list[str]:
    """Each constant in `shipped` that is shorter now, and above zero."""
    now = bound_constants()
    return [
        f"{module}.{constant} is {now[module, constant]} here and ships as {length}"
        for (module, constant), length in shipped.items()
        if 0 < now.get((module, constant), length) < length
    ]
