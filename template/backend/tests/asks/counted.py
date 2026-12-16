"""How a test counts the jobs that some work asks for, on the memory substrate. Each call of
`Jobs.ask` counts one ask, and an ask that `once_per` gives to a job that waits counts too.
`docs/adr/template/0037`.

The template owns this module. A project counts the asks of one round of its own loop for one
tenant with `asks_of`, and asserts at most one.
"""

from collections.abc import Awaitable, Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

import pytest

from app.models.jobs import Job, JsonObject
from app.store.job_lifecycle import JOB_START
from app.store.memory import MemoryDatabase


@dataclass
class Asks:
    """How many jobs were asked for since the count started."""

    count: int = 0


@contextmanager
def asks_counted(database: MemoryDatabase) -> Generator[Asks]:
    """Count each ask of a job on `database` inside the block. Each ask still reaches
    `database.asked`, so jobs run or wait for `drained` as `database` is configured."""
    asks = Asks()
    asked = database.asked

    def counted(
        tenant_id: str, kind: str, input: JsonObject, *, once_per: str | None = None
    ) -> Job:
        asks.count += 1
        return asked(tenant_id, kind, input, once_per=once_per)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(database, "asked", counted)
        yield asks


@contextmanager
def asks_held(database: MemoryDatabase) -> Generator[Asks]:
    """Count each ask of a job on `database` inside the block, and run no job that is asked for.
    Each ask answers a job that waits for its first claim."""
    asks = Asks()

    def held(_tenant_id: str, kind: str, _input: JsonObject, *, once_per: str | None = None) -> Job:
        _ = once_per
        asks.count += 1
        return Job(id=f"held {asks.count}", kind=kind, state=JOB_START, outcome=None, failure=None)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(database, "asked", held)
        yield asks


async def asks_of(database: MemoryDatabase, work: Callable[[], Awaitable[object]]) -> int:
    """How many jobs `work` asks for on `database`, with the jobs that those jobs ask, through each
    chain. Drains existing running and held jobs first, and then drains every job that `work` asked.
    Raises `JobsStillAsking` as `MemoryDatabase.drained` does."""
    await database.drained()
    with asks_counted(database) as asks:
        _ = await work()
        await database.drained()
    return asks.count


def grown(one: Mapping[str, int], page: Mapping[str, int]) -> dict[str, tuple[int, int]]:
    """Each entry that asked more jobs in `page` than in `one`, as (in `one`, in `page`)."""
    return {entry: (one[entry], asks) for entry, asks in page.items() if asks > one[entry]}
