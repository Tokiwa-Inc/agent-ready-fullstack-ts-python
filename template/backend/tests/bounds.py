"""A test ends a product's bound. It does not shorten it.

A bound is how long one wait of the product may last. A shortened bound also covers work that
must succeed, and a loaded machine does not finish that work in time. So each test keeps the
shipped bound, or a longer one, and ends the one wait that it tests:

- A wait that an event loop times: `watched_bounds` ends its timer on the test's signal.
- A wait that Postgres times: set the setting on the one session, before the statement that must
  end, or end the lease with a write.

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
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from datetime import timedelta
from types import ModuleType
from typing import Any, Final, final

import httpx
import pytest

from app.read_limits import LIMITS
from app.reads import Limits
from app.store.jobs import LEASES, Leases
from app.store.migrate import MIGRATION_BOUNDS, MigrationBounds
from app.store.timeouts import SMALLEST_BOUND, TIMEOUTS, Timeouts
from app.worker import SHUTDOWN, Shutdown
from tests.clock import elapse

ARMED_SHARE: Final = 0.9
"""A timer armed for more than this share of a bound, and not for more than the bound, is the
timer of that bound. The rest is the time from the read of the clock to `call_at`. So two bounds
that a test tells apart differ by more than a tenth."""

STOPS: Final = Shutdown(drain=300.0, cancel=400.0, return_within=500.0, close=600.0)
"""A stop whose bounds differ, and are each longer than any test takes. So a phase of the stop
ends only when the test ends it."""


def _armed_for(bound: float, seconds: float) -> bool:
    return bound * ARMED_SHARE < seconds <= bound + 1e-6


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
    """The timers that an event loop armed while `watched_bounds` watched."""

    def __init__(self) -> None:
        self.ran_out: list[float] = []
        """The bound of each timer that the test ended, in the order it ended."""
        self._armed: list[tuple[float, asyncio.TimerHandle, _Timer]] = []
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

    def _run_out(self, bound: float, handle: asyncio.TimerHandle, timer: _Timer) -> bool:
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
        handle: asyncio.TimerHandle,
        timer: _Timer,
    ) -> None:
        self._armed.append((seconds, handle, timer))
        for bound in self._at_once:
            if _armed_for(bound, seconds):
                _ = loop.call_soon(self._run_out, bound, handle, timer)


@contextmanager
def watched_bounds() -> Generator[Bounds]:
    """Watch each timer that any event loop of this process arms, until the block ends."""
    bounds = Bounds()
    armed_by = asyncio.BaseEventLoop.call_at

    def call_at(
        loop: asyncio.BaseEventLoop,
        when: float,
        callback: Callable[..., object],
        *args: Any,
        context: Any = None,
    ) -> asyncio.TimerHandle:
        timer = _Timer(lambda: callback(*args))
        seconds = when - loop.time()
        handle = armed_by(loop, when, timer.run, context=context)
        bounds.watch(loop, seconds, handle, timer)
        return handle

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(asyncio.BaseEventLoop, "call_at", call_at)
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


def _bounds_of(module: ModuleType) -> Iterator[tuple[str, float]]:
    for constant, value in list(vars(module).items()):
        if (
            constant.isupper()
            and _SAYS_A_TIME.search(constant)
            and not _SAYS_NO_BOUND.search(constant)
            and (length := _length(value)) is not None
        ):
            yield constant, length


@final
class ShippedConstants:
    """Each constant of a loaded module of the app that bounds a wait, by module and name, with the
    length it had when this first read the module."""

    def __init__(self) -> None:
        self.lengths: dict[tuple[str, str], float] = {}
        self._read: dict[str, ModuleType] = {}
        self.read_new_modules()

    def read_new_modules(self) -> None:
        """Read each module that loaded since the last read, and no other."""
        for name, module in list(sys.modules.items()):
            if (name == "app" or name.startswith("app.")) and self._read.get(name) is not module:
                self._read[name] = module
                for constant, length in _bounds_of(module):
                    _ = self.lengths.setdefault((name, constant), length)


def changed_constants(shipped: Mapping[tuple[str, str], float]) -> list[str]:
    """Each constant in `shipped` that is shorter now, and above zero."""
    return [
        f"{module}.{constant} is {now} here and ships as {length}"
        for (module, constant), length in shipped.items()
        if module in sys.modules
        and (now := _length(vars(sys.modules[module]).get(constant))) is not None
        and 0 < now < length
    ]
