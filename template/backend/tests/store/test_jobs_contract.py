"""The jobs contract, against the in-memory substrate, which runs its own jobs.

The Postgres half is `tests/integration/test_jobs_contract.py`, where a worker runs them.
"""

import asyncio
from collections.abc import AsyncIterator, Callable

import pytest

from app.audit_events import acting_as
from app.identity.shared import SENTINEL_TENANT
from app.models.jobs import JsonObject
from app.pacing import yield_now
from app.store import Jobs
from app.store.jobs import AskedAgainWithAnotherInput, Handler, Kinds
from app.store.memory import (
    LONGEST_CHAIN,
    JobsStillAsking,
    MemoryDatabase,
    UsedFromAnotherEventLoop,
)
from app.waits import CANCELLED_WITHIN_SECONDS, OutlivedItsCancel
from tests.bounds import watched_bounds
from tests.hang_guard import PAST_THE_HANG_GUARD
from tests.jobs_contract import ASKER, Finish, JobsContract, contract_kinds


class TestTheMemorySubstrate(JobsContract):
    @pytest.fixture
    async def database(self) -> AsyncIterator[MemoryDatabase]:
        memory = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=contract_kinds)
        yield memory
        await memory.close()

    @pytest.fixture
    def finish(self, database: MemoryDatabase) -> Finish:
        return database.drained


async def test_a_job_cancelled_before_it_starts_takes_no_ask_once_per_its_key() -> None:
    memory = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=contract_kinds)
    jobs = memory.jobs(SENTINEL_TENANT)
    with acting_as(ASKER):
        cancelled = await jobs.ask("answers who asked", {"n": 1}, once_per="cancelled")
        await memory.close()
        later = await jobs.ask("answers who asked", {"n": 1}, once_per="cancelled")
        await memory.drained()

    read = await jobs.read(later.id)
    assert read is not None
    assert (later.id != cancelled.id, read.state) == (True, "done")


def _chaining_kinds(database: MemoryDatabase) -> Kinds:
    async def chains(tenant_id: str, input: JsonObject) -> JsonObject:
        left = input["left"]
        assert isinstance(left, int)
        if left <= 1:
            return {"child": None}
        child = await database.jobs(tenant_id).ask("chains", {"left": left - 1})
        return {"child": child.id}

    async def asks_itself(tenant_id: str, input: JsonObject) -> JsonObject:
        step = input["n"]
        assert isinstance(step, int)
        _ = await database.jobs(tenant_id).ask("asks itself", {"n": step + 1})
        return {}

    return {
        **contract_kinds(database),
        "chains": Handler(JsonObject, chains),
        "asks itself": Handler(JsonObject, asks_itself),
    }


async def _chain_states(jobs: Jobs, start_id: str) -> tuple[list[str], object]:
    states: list[str] = []
    current: object = start_id
    for _ in range(LONGEST_CHAIN):
        if not isinstance(current, str):
            return states, current
        job = await jobs.read(current)
        assert job is not None
        states.append(job.state)
        assert job.outcome is not None
        current = job.outcome["child"]
    return states, current


def test_a_second_event_loop_cannot_use_a_memory_database_bound_to_one_event_loop() -> None:
    first = asyncio.new_event_loop()
    second = asyncio.new_event_loop()
    memory = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=contract_kinds)

    async def bind() -> asyncio.AbstractEventLoop:
        with acting_as(ASKER):
            _ = await memory.jobs(SENTINEL_TENANT).ask("answers who asked", {"n": 1})
        return memory.on_its_loop()

    async def ask_on_second() -> None:
        with acting_as(ASKER):
            _ = await memory.jobs(SENTINEL_TENANT).ask("answers who asked", {"n": 2})

    async def check_on_second() -> asyncio.AbstractEventLoop:
        return memory.on_its_loop()

    try:
        assert first.run_until_complete(bind()) is first
        with pytest.raises(UsedFromAnotherEventLoop):
            second.run_until_complete(ask_on_second())
        with pytest.raises(UsedFromAnotherEventLoop):
            second.run_until_complete(memory.drained())
        with pytest.raises(UsedFromAnotherEventLoop):
            second.run_until_complete(memory.close())
        with pytest.raises(UsedFromAnotherEventLoop):
            _ = second.run_until_complete(check_on_second())
    finally:
        first.run_until_complete(memory.close())
        first.close()
        second.close()


def test_closing_a_memory_database_binds_it_to_that_event_loop() -> None:
    first = asyncio.new_event_loop()
    second = asyncio.new_event_loop()
    memory = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=contract_kinds)

    async def ask_on_second() -> None:
        with acting_as(ASKER):
            _ = await memory.jobs(SENTINEL_TENANT).ask("answers who asked", {"n": 1})

    try:
        first.run_until_complete(memory.close())
        with pytest.raises(UsedFromAnotherEventLoop):
            second.run_until_complete(ask_on_second())
        with pytest.raises(UsedFromAnotherEventLoop):
            second.run_until_complete(memory.close())
    finally:
        first.close()
        second.close()


async def _done_outcome(jobs: Jobs, job_id: str) -> JsonObject:
    read = await jobs.read(job_id)
    assert read is not None and read.state == "done" and read.outcome is not None
    return read.outcome


def _expected_outcome(n: int) -> JsonObject:
    assert ASKER.on_behalf_of is not None
    return {"input": {"n": n}, "actor": ASKER.subject, "for": ASKER.on_behalf_of.subject}


async def _assert_chain_stops(kind: str, input: JsonObject) -> None:
    memory = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=_chaining_kinds)
    try:
        with acting_as(ASKER):
            _ = await memory.jobs(SENTINEL_TENANT).ask(kind, input)
        with pytest.raises(JobsStillAsking):
            await memory.drained()
    finally:
        await memory.close()


async def _state_of(jobs: Jobs, job_id: str) -> str:
    read = await jobs.read(job_id)
    assert read is not None
    return read.state


def _waiting_kinds(
    started: asyncio.Event, release: asyncio.Event, cancelled: list[bool]
) -> Callable[[MemoryDatabase], Kinds]:
    def kinds(database: MemoryDatabase) -> Kinds:
        async def waits(_tenant_id: str, _input: JsonObject) -> JsonObject:
            started.set()
            try:
                _ = await release.wait()
            except asyncio.CancelledError:
                cancelled.append(True)
                raise
            return {}

        return {**contract_kinds(database), "waits": Handler(JsonObject, waits)}

    return kinds


def _holding_kinds(release: asyncio.Event) -> Callable[[MemoryDatabase], Kinds]:
    def kinds(database: MemoryDatabase) -> Kinds:
        async def holds(_tenant_id: str, _input: JsonObject) -> JsonObject:
            try:
                _ = await asyncio.Event().wait()
            except asyncio.CancelledError:
                _ = await release.wait()
            return {}

        return {**contract_kinds(database), "holds": Handler(JsonObject, holds)}

    return kinds


async def _holding(release: asyncio.Event) -> MemoryDatabase:
    memory = MemoryDatabase(
        seed_tenant=SENTINEL_TENANT, kinds=_holding_kinds(release), hold_jobs=False
    )
    with acting_as(ASKER):
        _ = await memory.jobs(SENTINEL_TENANT).ask("holds", {})
    await yield_now()
    return memory


async def test_drained_waits_for_a_job_however_long_it_takes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, release = asyncio.Event(), asyncio.Event()
    memory = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=_waiting_kinds(started, release, []))
    jobs = memory.jobs(SENTINEL_TENANT)
    try:
        with acting_as(ASKER):
            job = await jobs.ask("waits", {})
        async with asyncio.TaskGroup() as group:
            _ = group.create_task(memory.drained())
            _ = await started.wait()
            clock = asyncio.get_running_loop().time
            monkeypatch.setattr(
                asyncio.get_running_loop(), "time", lambda: clock() + PAST_THE_HANG_GUARD
            )
            for _ in range(10):
                await yield_now()
            release.set()
        assert await _state_of(jobs, job.id) == "done"
    finally:
        release.set()
        await memory.close()


async def test_close_names_a_job_that_outlives_its_cancel() -> None:
    release = asyncio.Event()
    memory = await _holding(release)
    try:
        with (
            watched_bounds() as bounds,
            pytest.raises(OutlivedItsCancel, match="^job holds did not end"),
        ):
            bounds.at_once(CANCELLED_WITHIN_SECONDS)
            await memory.close()
    finally:
        release.set()
        await memory.close()


async def test_a_held_job_stays_pending_until_drained_and_takes_asks_once_per_its_key() -> None:
    memory = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=contract_kinds)
    jobs = memory.jobs(SENTINEL_TENANT)
    try:
        with acting_as(ASKER):
            first = await jobs.ask("answers who asked", {"n": 1}, once_per="held")
            await yield_now()
            same = await jobs.ask("answers who asked", {"n": 1}, once_per="held")
            with pytest.raises(AskedAgainWithAnotherInput):
                _ = await jobs.ask("answers who asked", {"n": 2}, once_per="held")
        assert await _state_of(jobs, first.id) == "pending"
        assert same.id == first.id
        await memory.drained()
        assert await _done_outcome(jobs, first.id) == _expected_outcome(1)
        with acting_as(ASKER):
            after_drain = await jobs.ask("answers who asked", {"n": 2}, once_per="held")
        await memory.drained()
        assert after_drain.id != first.id
        assert await _done_outcome(jobs, after_drain.id) == _expected_outcome(2)
    finally:
        await memory.close()


async def test_held_jobs_drain_chained_jobs_and_stop_on_endless_chain() -> None:
    memory = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=_chaining_kinds)
    jobs = memory.jobs(SENTINEL_TENANT)
    try:
        with acting_as(ASKER):
            first = await jobs.ask("chains", {"left": LONGEST_CHAIN})
        await memory.drained()
        states, tail = await _chain_states(jobs, first.id)
        assert (states, tail) == (["done"] * LONGEST_CHAIN, None)
    finally:
        await memory.close()

    await _assert_chain_stops("chains", {"left": LONGEST_CHAIN + 1})
    await _assert_chain_stops("asks itself", {"n": 1})


async def test_closing_with_held_jobs_drops_them_and_clears_their_once_per_keys() -> None:
    memory = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=contract_kinds)
    jobs = memory.jobs(SENTINEL_TENANT)
    try:
        with acting_as(ASKER):
            dropped = await jobs.ask("answers who asked", {"n": 1}, once_per="drop")
            await memory.close()
            later = await jobs.ask("answers who asked", {"n": 1}, once_per="drop")
            await memory.drained()
        assert (
            await _state_of(jobs, dropped.id),
            later.id != dropped.id,
            await _state_of(jobs, later.id),
        ) == ("pending", True, "done")
    finally:
        await memory.close()


async def test_closing_cancels_a_running_job_and_drops_a_held_job() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    cancelled: list[bool] = []
    memory = MemoryDatabase(
        seed_tenant=SENTINEL_TENANT,
        kinds=_waiting_kinds(started, release, cancelled),
        hold_jobs=False,
    )
    jobs = memory.jobs(SENTINEL_TENANT)
    try:
        with acting_as(ASKER):
            running = await jobs.ask("waits", {}, once_per="running")
            _ = await started.wait()
            memory.hold_jobs()
            held = await jobs.ask("answers who asked", {"n": 1}, once_per="held")
        await memory.close()
        with acting_as(ASKER):
            later_running = await jobs.ask("answers who asked", {"n": 1}, once_per="running")
            later_held = await jobs.ask("answers who asked", {"n": 2}, once_per="held")
        await memory.drained()
        states = [
            await _state_of(jobs, id)
            for id in (running.id, held.id, later_running.id, later_held.id)
        ]
        assert (cancelled, later_running.id != running.id, later_held.id != held.id, states) == (
            [True],
            True,
            True,
            ["pending", "pending", "done", "done"],
        )
    finally:
        await memory.close()
