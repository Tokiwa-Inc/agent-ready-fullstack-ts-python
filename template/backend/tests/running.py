"""A loop of the app that runs beside a test."""

import asyncio
from collections.abc import AsyncGenerator, Coroutine
from contextlib import asynccontextmanager
from typing import Any


@asynccontextmanager
async def running[T](loop: Coroutine[Any, Any, T]) -> AsyncGenerator[asyncio.Task[T]]:
    """Run `loop` beside the block, and cancel it when the block ends. An error of `loop` cancels
    the block at once, and raises in an `ExceptionGroup`. So a wait of the block for the work of
    `loop` never outlasts `loop`."""
    async with asyncio.TaskGroup() as group:
        task = group.create_task(loop)
        try:
            yield task
        finally:
            _ = task.cancel()
