"""The waits on time a test makes, each named for why it waits. ruff refuses a bare sleep in each
test that `per-file-ignores` does not exempt from `TID251`. `docs/adr/template/0027`."""

import asyncio
import time


async def elapse(seconds: float) -> None:
    """Let `seconds` pass on the event loop, as a test waits for a lease, a tick or a bound to
    end, or polls for a condition within a bound. It never orders two concurrent steps: a stalled
    loop fires two timers in one turn, in either order. To run a step after another, wait on an
    event that the other step sets."""
    await asyncio.sleep(seconds)


def hold_the_thread(seconds: float) -> None:
    """Block the calling thread for `seconds`, as a test holds the event loop or a worker thread
    on purpose."""
    time.sleep(seconds)
