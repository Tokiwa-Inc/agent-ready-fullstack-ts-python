import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

import pytest

type Use = Callable[[], Coroutine[Any, Any, None]]


def on_two_loops(first_use: Use, second_use: Use) -> None:
    first, second = asyncio.new_event_loop(), asyncio.new_event_loop()
    try:
        first.run_until_complete(first_use())
        second.run_until_complete(second_use())
    finally:
        first.close()
        second.close()


async def used[T](awaited: Awaitable[T]) -> None:
    _ = await awaited


def a_lock() -> Use:
    held = asyncio.Lock()
    return lambda: used(held.acquire())


def a_semaphore() -> Use:
    held = asyncio.Semaphore(2)
    return lambda: used(held.acquire())


def a_queue() -> Use:
    held: asyncio.Queue[int] = asyncio.Queue()
    return lambda: used(held.put(1))


def an_event() -> Use:
    held = asyncio.Event()

    async def set_it() -> None:
        held.set()

    return set_it


@pytest.mark.parametrize("made", [a_lock, a_semaphore, a_queue, an_event])
def test_an_uncontended_primitive_used_on_a_second_loop_fails(made: Callable[[], Use]) -> None:
    use = made()

    with pytest.raises(RuntimeError, match="bound to a different event loop"):
        on_two_loops(use, use)
