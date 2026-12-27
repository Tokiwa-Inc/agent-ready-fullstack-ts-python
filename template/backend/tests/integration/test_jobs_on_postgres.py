"""What only Postgres keeps of the jobs contract: the fence, the lease, the wake, and a second
process. `docs/adr/template/0027`.

`python -m app.worker` itself, on the example's kind, is in
`tests/integration/test_tasks_on_postgres.py`. A worker dies here as a cancelled task: it
releases nothing, as a killed process releases nothing, so another worker gets the job only when
the lease ends.
"""

import asyncio
import math
import os
import signal
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Protocol
from uuid import UUID

import pytest

from app import log
from app.audit_events import acting_as
from app.failing import AttemptsSpent, Internal, KindRetired
from app.identity.shared import SENTINEL_TENANT, Actor
from app.models.failures import Failure
from app.models.jobs import Job, JsonObject
from app.models.tasks import CreateTaskBody
from app.store.job_lifecycle import JobMoveRefused
from app.store.jobs import (
    MAX_ATTEMPTS,
    Claim,
    Handler,
    Kinds,
    LeaseLost,
    Leases,
    Retired,
    fenced,
)
from app.store.pg import ConnectionLost, PostgresDatabase
from app.store.pg_jobs import JobClaims
from app.store.timeouts import TIMEOUTS, Timeouts
from app.worker import run, work
from tests.bounds import STOPS, watched_bounds
from tests.clock import elapse
from tests.conftest import Logged
from tests.integration.conftest import (
    ONE_PROCESS,
    Provisioned,
    acting_on,
    connect,
    end_session,
)
from tests.jobs_contract import ASKER, contract_kinds
from tests.pages import every_task

RENEWED: Final = Leases(renewal=0.2, retry=0.01)
"""The shipped lease, renewed often, so a test sees a renewal soon."""

LONG: Final = Leases(lease=60.0, renewal=20.0, retry=0.01)
"""A lease that outlasts any test."""

WITHIN: Final = 15.0
"""The longest a test waits for a job to end."""

STARTED: Final[dict[str, asyncio.Event]] = {}
"""Set when an attempt of the job with the key in its input starts."""


async def starts_and_waits(_tenant_id: str, input: JsonObject) -> JsonObject:
    STARTED.setdefault(str(input["key"]), asyncio.Event()).set()
    _ = await asyncio.Event().wait()
    return {}


async def ends_at_once(_tenant_id: str, _input: JsonObject) -> JsonObject:
    return {"ended": True}


async def fails_once(_tenant_id: str, input: JsonObject) -> JsonObject:
    key = str(input["key"])
    if key not in STARTED:
        STARTED[key] = asyncio.Event()
        raise ConnectionError("the first attempt fails")
    return {"ended": True}


async def answers_what_cannot_be_stored(_tenant_id: str, _input: JsonObject) -> JsonObject:
    return {"ratio": math.nan}


A_KIND: Final = "a kind"

BACKEND: Final = Path(__file__).resolve().parents[2]


async def reported() -> None:
    return None


Run = Callable[[str, JsonObject], Awaitable[JsonObject]]
"""The work of a job of `A_KIND`, whose input is any JSON object."""


def kinds(run: Run) -> Callable[[PostgresDatabase], Kinds]:
    return lambda _database: {A_KIND: Handler(JsonObject, run)}


@pytest.fixture(autouse=True)
def acting() -> Iterator[Actor]:
    with acting_as(ASKER) as actor:
        yield actor


@pytest.fixture
async def opened(
    provisioned: Provisioned,
) -> AsyncIterator[Callable[[Run], PostgresDatabase]]:
    """Each call opens a database on the one schema, whose jobs of `A_KIND` the handler runs."""
    held: list[PostgresDatabase] = []

    def opening(handler: Run) -> PostgresDatabase:
        database = PostgresDatabase(
            check_each_return=True,
            dsn=provisioned.app_dsn,
            schema=provisioned.schema,
            draws=ONE_PROCESS,
            kinds=kinds(handler),
        )
        held.append(database)
        return database

    try:
        yield opening
    finally:
        for database in held:
            await database.close()


async def end_lease(provisioned: Provisioned, id: str) -> None:
    """End the lease of the job `id` now, as time does when nobody renews it."""
    admin = await connect(provisioned.admin_dsn)
    try:
        await admin.execute(
            f'UPDATE "{provisioned.schema}".job_claims SET lease_ends = now() WHERE id = $1',
            UUID(id),
        )
    finally:
        await admin.close()


async def ended(database: PostgresDatabase, id: str) -> Job:
    """The job `id` once it is not pending. Fails the test after `WITHIN`."""
    async with asyncio.timeout(WITHIN):
        while True:
            job = await database.jobs(SENTINEL_TENANT).read(id)
            assert job is not None
            if job.state != "pending":
                return job
            await elapse(0.05)


async def until(condition: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(WITHIN):
        while not await condition():
            await elapse(0.02)


async def test_an_attempt_whose_lease_ended_writes_nothing_after_another_worker_claims_the_job(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    database = opened(ends_at_once)
    claims = JobClaims(database)
    asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    slow = await claims.claim([A_KIND])
    assert slow is not None
    await end_lease(provisioned, asked.id)

    fast = await claims.claim([A_KIND])

    assert fast is not None
    assert (fast.id, fast.attempts) == (slow.id, 2)
    with fenced(slow), pytest.raises(LeaseLost):
        _ = await database.store(SENTINEL_TENANT).create(CreateTaskBody(title="too late"))
    assert await every_task(database.store(SENTINEL_TENANT)) == []


async def test_a_job_whose_transaction_is_open_is_not_claimed_when_its_lease_ends(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    database = opened(ends_at_once)
    claims = JobClaims(database)
    asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    held = await claims.claim([A_KIND])
    assert held is not None

    with fenced(held):
        async with database.scoped(SENTINEL_TENANT):
            await end_lease(provisioned, asked.id)
            assert await claims.claim([A_KIND]) is None

    after = await claims.claim([A_KIND])
    assert after is not None
    assert after.id == held.id


async def test_an_attempt_reads_through_the_store_while_it_holds_its_claim(
    opened: Callable[[Run], PostgresDatabase],
) -> None:
    database = opened(ends_at_once)
    claims = JobClaims(database)
    asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    held = await claims.claim([A_KIND])
    assert held is not None

    with fenced(held):
        read = await database.jobs(SENTINEL_TENANT).read(asked.id)

    assert read is not None
    assert read.id == asked.id


async def test_a_job_whose_worker_died_is_ended_by_another_worker(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    key = "died"
    dies = opened(starts_and_waits)
    asked = await dies.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": key})
    dying = asyncio.get_running_loop().create_task(work(JobClaims(dies), at_once=1))
    await until(lambda: _started(key))
    _ = dying.cancel()
    _ = await asyncio.wait([dying])
    await end_lease(provisioned, asked.id)

    lives = opened(ends_at_once)
    living = asyncio.get_running_loop().create_task(work(JobClaims(lives), at_once=1, sweep=0.1))
    try:
        job = await ended(lives, asked.id)
    finally:
        _ = living.cancel()
        _ = await asyncio.wait([living])

    assert (job.state, job.outcome) == ("done", {"ended": True})


async def _started(key: str) -> bool:
    return key in STARTED and STARTED[key].is_set()


async def test_a_job_wakes_a_worker_that_waits_for_one(
    opened: Callable[[Run], PostgresDatabase],
) -> None:
    database = opened(ends_at_once)
    waiting = asyncio.get_running_loop().create_task(
        work(JobClaims(database), at_once=1, sweep=3600.0)
    )
    try:
        await elapse(0.5)
        asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
        job = await ended(database, asked.id)
    finally:
        _ = waiting.cancel()
        _ = await asyncio.wait([waiting])

    assert job.state == "done"


async def test_a_job_whose_attempts_are_spent_with_no_outcome_is_dead(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    database = opened(ends_at_once)
    asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    for _ in range(MAX_ATTEMPTS):
        assert await JobClaims(database).claim([A_KIND]) is not None
        await end_lease(provisioned, asked.id)

    claims = JobClaims(database, LONG)
    last = await claims.claim([A_KIND])
    assert last is not None
    await run(claims, last)

    job = await database.jobs(SENTINEL_TENANT).read(asked.id)
    assert job is not None
    assert (job.state, job.failure) == ("dead", Failure(cause=AttemptsSpent.cause))


async def test_a_job_of_a_kind_that_a_later_build_retires_is_dead_and_does_not_run(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    key = "its kind is retired"
    asked = await opened(starts_and_waits).jobs(SENTINEL_TENANT).ask(A_KIND, {"key": key})
    retiring = PostgresDatabase(
        check_each_return=True,
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=ONE_PROCESS,
        kinds=lambda _: {A_KIND: Retired()},
    )
    try:
        claims = JobClaims(retiring, LONG)
        claim = await claims.claim([A_KIND])
        assert claim is not None
        await run(claims, claim)
        job = await retiring.jobs(SENTINEL_TENANT).read(asked.id)
    finally:
        await retiring.close()

    assert job is not None
    assert (job.state, job.failure) == ("dead", Failure(cause=KindRetired.cause))
    assert key not in STARTED


async def _working(database: PostgresDatabase, leases: Leases = RENEWED) -> asyncio.Task[None]:
    task = asyncio.get_running_loop().create_task(
        work(JobClaims(database, leases), at_once=1, sweep=3600.0)
    )
    await elapse(0.3)
    return task


async def _stopped(task: asyncio.Task[None]) -> None:
    _ = task.cancel()
    _ = await asyncio.wait([task])


async def test_a_handler_that_runs_past_its_lease_keeps_its_claim(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    key = "runs past its lease"
    database = opened(ends_once_released)
    working = await _working(database)
    try:
        asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": key})
        await until(lambda: _started(key))
        first_end = (await _claim_row(provisioned, asked.id))["lease_ends"]
        await until(lambda: _ends_later(provisioned, asked.id, first_end))
        taken = await JobClaims(database).claim([A_KIND])
        RELEASED.setdefault(key, asyncio.Event()).set()
        job = await ended(database, asked.id)
    finally:
        await _stopped(working)

    assert taken is None
    assert (job.state, job.outcome) == ("done", {"ended": True})


async def _ends_later(provisioned: Provisioned, id: str, than: datetime) -> bool:
    return (await _claim_row(provisioned, id))["lease_ends"] > than


@pytest.mark.parametrize("ending", ["done", "dead", "again", "deferred", "returned"])
async def test_an_end_whose_lease_ended_writes_nothing_after_another_worker_claims_the_job(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned, ending: str
) -> None:
    database = opened(ends_at_once)
    claims = JobClaims(database)
    asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    slow = await claims.claim([A_KIND])
    assert slow is not None
    await end_lease(provisioned, asked.id)
    assert await JobClaims(database, LONG).claim([A_KIND]) is not None
    ends: dict[str, Callable[[Claim], Awaitable[None]]] = {
        "done": lambda claim: claims.done(claim, {"ended": True}),
        "dead": lambda claim: claims.dead(claim, "TooLate", reported),
        "again": claims.again,
        "deferred": lambda claim: claims.deferred(claim, 0.01),
        "returned": claims.returned,
    }

    end = ends[ending]
    with fenced(slow), pytest.raises(LeaseLost):
        await end(slow)

    job = await database.jobs(SENTINEL_TENANT).read(asked.id)
    assert job is not None
    assert job.state == "pending"
    assert await claims.claim([A_KIND]) is None


async def _ended_by_hand(provisioned: Provisioned, id: str) -> None:
    conn: Any = await acting_on(await connect(provisioned.admin_dsn))
    try:
        await conn.execute(
            f"UPDATE \"{provisioned.schema}\".jobs SET state = 'done', outcome = '{{}}'::jsonb"
            " WHERE id = $1",
            UUID(id),
        )
    finally:
        await conn.close()


@pytest.mark.parametrize("ending", ["done", "dead"])
async def test_an_end_of_a_job_that_is_no_longer_pending_is_refused_and_writes_nothing(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned, ending: str
) -> None:
    database = opened(ends_at_once)
    claims = JobClaims(database, LONG)
    asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    held = await claims.claim([A_KIND])
    assert held is not None
    await _ended_by_hand(provisioned, asked.id)
    ends: dict[str, Callable[[Claim], Awaitable[None]]] = {
        "done": lambda claim: claims.done(claim, {"ended": True}),
        "dead": lambda claim: claims.dead(claim, "TooLate", reported),
    }

    end = ends[ending]
    with fenced(held), pytest.raises(JobMoveRefused):
        await end(held)

    job = await database.jobs(SENTINEL_TENANT).read(asked.id)
    assert job is not None
    assert (job.state, job.outcome, job.failure) == ("done", {}, None)


async def test_a_worker_whose_end_is_refused_names_the_job_and_returns(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned, logged: Logged
) -> None:
    log.configure(None)
    database = opened(ends_at_once)
    claims = JobClaims(database, LONG)
    refused = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    held = await claims.claim([A_KIND])
    assert held is not None
    await _ended_by_hand(provisioned, refused.id)

    await run(claims, held)

    assert [line["job"] for line in logged() if line["message"] == "job move refused"] == [
        refused.id
    ]


async def test_a_job_that_failed_is_tried_again_once_its_delay_has_passed(
    opened: Callable[[Run], PostgresDatabase],
) -> None:
    database = opened(fails_once)
    delayed = Leases(retry=0.5)
    working = await _working(database, delayed)
    try:
        asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": "tried again"})
        started = asyncio.get_running_loop().time()
        job = await ended(database, asked.id)
        waited = asyncio.get_running_loop().time() - started
    finally:
        await _stopped(working)

    assert job.state == "done"
    assert delayed.retry_in(1) <= waited < WITHIN


async def test_a_job_that_is_ready_again_after_its_claim_takes_no_ask_once_per_its_key(
    opened: Callable[[Run], PostgresDatabase],
) -> None:
    database = opened(ends_at_once)
    jobs = database.jobs(SENTINEL_TENANT)
    claims = JobClaims(database, LONG)
    first = await jobs.ask(A_KIND, {"key": "again"}, once_per="again")
    claim = await claims.claim(database.kinds)
    assert claim is not None
    assert claim.id == first.id

    await claims.again(claim)
    later = await jobs.ask(A_KIND, {"key": "again"}, once_per="again")
    joined = await jobs.ask(A_KIND, {"key": "again"}, once_per="again")

    assert later.id != first.id
    assert joined.id == later.id


async def test_asks_once_per_a_key_at_the_same_time_are_one_job(
    opened: Callable[[Run], PostgresDatabase],
) -> None:
    jobs = opened(ends_at_once).jobs(SENTINEL_TENANT)

    async with asyncio.TaskGroup() as group:
        tasks = [
            group.create_task(jobs.ask(A_KIND, {"key": "at once"}, once_per="at once"))
            for _ in range(8)
        ]
    asked = [task.result() for task in tasks]

    assert len({job.id for job in asked}) == 1


async def test_an_outcome_that_cannot_be_stored_fails_its_attempt_and_not_the_worker(
    opened: Callable[[Run], PostgresDatabase],
) -> None:
    database = opened(answers_what_cannot_be_stored)
    working = await _working(database)
    try:
        asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
        job = await ended(database, asked.id)
        still_working = not working.done()
    finally:
        await _stopped(working)

    assert (job.state, job.failure) == ("dead", Failure(cause=Internal.cause))
    assert still_working


PATIENT: Final = Timeouts(acquire=60.0)
"""Bounds whose `Retry-After` is a minute, longer than a lease and longer than a test."""

PIDS: Final[dict[str, int]] = {}
"""The session of the attempt of the job with the key in its input."""


def sleeps_until_ended(database: PostgresDatabase) -> Run:
    """A handler whose first attempt sleeps in a transaction of the job until the test ends its
    session, and whose next attempt ends the job."""

    async def handler(tenant_id: str, input: JsonObject) -> JsonObject:
        key = str(input["key"])
        if key in STARTED:
            return {"ended": True}
        STARTED[key] = asyncio.Event()
        async with database.scoped(tenant_id) as conn:
            PIDS[key] = await conn.fetchval("SELECT pg_backend_pid()")
            STARTED[key].set()
            await conn.execute("SELECT pg_sleep(3)")
        raise AssertionError("the session of the first attempt did not end")

    return handler


RELEASED: Final[dict[str, asyncio.Event]] = {}
"""Set to let the first attempt of the job with the key in its input end."""


async def ends_once_released(_tenant_id: str, input: JsonObject) -> JsonObject:
    """A handler whose first attempt ends when the test releases it, and whose next one at once."""
    key = str(input["key"])
    if key not in STARTED:
        STARTED[key] = asyncio.Event()
        STARTED[key].set()
        _ = await RELEASED.setdefault(key, asyncio.Event()).wait()
    return {"ended": True}


class Opening(Protocol):
    def __call__(
        self, handler: Callable[[PostgresDatabase], Run], timeouts: Timeouts = TIMEOUTS
    ) -> PostgresDatabase: ...


@pytest.fixture
async def handled(provisioned: Provisioned) -> AsyncIterator[Opening]:
    """Each call opens a database whose jobs of `A_KIND` the handler that the call builds from it
    runs."""
    held: list[PostgresDatabase] = []

    def opening(
        handler: Callable[[PostgresDatabase], Run], timeouts: Timeouts = TIMEOUTS
    ) -> PostgresDatabase:
        database = PostgresDatabase(
            check_each_return=True,
            dsn=provisioned.app_dsn,
            schema=provisioned.schema,
            draws=ONE_PROCESS,
            kinds=lambda opened: {A_KIND: Handler(JsonObject, handler(opened))},
            timeouts=timeouts,
        )
        held.append(database)
        return database

    try:
        yield opening
    finally:
        for database in held:
            await database.close()


@pytest.fixture
def sleeping(handled: Opening) -> PostgresDatabase:
    """A database whose jobs of `A_KIND` `sleeps_until_ended` runs."""
    return handled(sleeps_until_ended)


async def _listening(provisioned: Provisioned) -> set[int]:
    admin = await connect(provisioned.admin_dsn)
    try:
        rows = await admin.fetch(
            "SELECT pid FROM pg_stat_activity "
            "WHERE datname = current_database() AND usename = $1 AND query LIKE 'LISTEN %'",
            provisioned.app,
        )
    finally:
        await admin.close()
    return {row["pid"] for row in rows}


async def _end_every_session(provisioned: Provisioned, *, then_refuse: bool = False) -> int:
    """End each session of the application role on this database, as a restart of Postgres does.
    With `then_refuse`, the role gets no new session until `_admit` runs."""
    admin = await connect(provisioned.admin_dsn)
    try:
        if then_refuse:
            await admin.execute(f'ALTER ROLE "{provisioned.app}" CONNECTION LIMIT 0')
        return await admin.fetchval(
            "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
            "WHERE datname = current_database() AND usename = $1",
            provisioned.app,
        )
    finally:
        await admin.close()


async def _admit(provisioned: Provisioned) -> None:
    admin = await connect(provisioned.admin_dsn)
    try:
        await admin.execute(f'ALTER ROLE "{provisioned.app}" CONNECTION LIMIT -1')
    finally:
        await admin.close()


async def _heard_until_ended(
    database: PostgresDatabase, provisioned: Provisioned, *, heard_for: float
) -> asyncio.Task[None]:
    listening = asyncio.get_running_loop().create_task(JobClaims(database).listen(lambda: None))
    await until(lambda: _listening_again(provisioned, set()))
    await elapse(heard_for)
    [pid] = await _listening(provisioned)
    await end_session(provisioned.admin_dsn, pid)
    _ = await asyncio.wait([listening])
    return listening


async def test_a_listen_connection_that_heard_and_then_ended_ends_its_round(
    sleeping: PostgresDatabase, provisioned: Provisioned
) -> None:
    listened = await _heard_until_ended(sleeping, provisioned, heard_for=TIMEOUTS.acquire * 1.5)

    assert listened.exception() is None


async def test_a_listen_connection_that_ends_at_once_is_lost(
    handled: Opening, provisioned: Provisioned
) -> None:
    database = handled(sleeps_until_ended, PATIENT)
    listened = await _heard_until_ended(database, provisioned, heard_for=0)

    assert isinstance(listened.exception(), ConnectionLost)


async def test_a_worker_whose_sessions_all_end_hears_again_and_ends_the_next_job(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    database = opened(ends_at_once)
    working = await _working(database)
    try:
        before = await _listening_now(provisioned)
        ended_sessions = await _end_every_session(provisioned)
        await until(lambda: _listening_again(provisioned, before))
        asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
        job = await ended(database, asked.id)
        still_working = not working.done()
    finally:
        await _stopped(working)

    assert ended_sessions >= 2
    assert job.state == "done"
    assert still_working


async def _listening_now(provisioned: Provisioned) -> set[int]:
    """The `LISTEN` session of the worker, once it listens."""
    await until(lambda: _listening_again(provisioned, set()))
    return await _listening(provisioned)


async def _listening_again(provisioned: Provisioned, before: set[int]) -> bool:
    return (await _listening(provisioned) - before) != set()


async def test_a_worker_waits_out_an_outage_and_then_ends_a_job(
    sleeping: PostgresDatabase, provisioned: Provisioned, logged: Logged
) -> None:
    log.configure(None)
    lines: list[dict[str, Any]] = []
    working = await _working(sleeping)
    try:
        before = await _listening_now(provisioned)
        _ = await _end_every_session(provisioned, then_refuse=True)
        await until(lambda: _logged_wait(logged, lines, "listen"))
        await _admit(provisioned)
        await until(lambda: _listening_again(provisioned, before))
        asked = await sleeping.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": "after an outage"})
        job = await ended(sleeping, asked.id)
        still_working = not working.done()
    finally:
        await _admit(provisioned)
        await _stopped(working)

    waits = [
        (line["loop"], line["refusal"], line["cause"])
        for line in lines
        if line["message"] == "loop waits for the database"
    ]
    assert ("listen", "ConnectionRefused", "TooManyConnectionsError") in waits
    assert job.state == "done"
    assert still_working


async def _logged_wait(logged: Logged, lines: list[dict[str, Any]], loop: str) -> bool:
    lines.extend(logged())
    return any(
        line["message"] == "loop waits for the database"
        and (line["loop"], line["refusal"]) == (loop, "ConnectionRefused")
        for line in lines
    )


async def test_an_attempt_whose_session_ends_is_deferred_and_does_not_count(
    sleeping: PostgresDatabase, provisioned: Provisioned
) -> None:
    key = "its session ends"
    working = await _working(sleeping)
    try:
        asked = await sleeping.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": key})
        await until(lambda: _started(key))
        await end_session(provisioned.admin_dsn, PIDS[key])
        job = await ended(sleeping, asked.id)
    finally:
        await _stopped(working)

    assert (job.state, job.outcome) == ("done", {"ended": True})
    assert await _attempts_of(provisioned, asked.id) == 1


async def _attempts_of(provisioned: Provisioned, id: str) -> int:
    admin = await connect(provisioned.admin_dsn)
    try:
        return await admin.fetchval(
            f'SELECT attempts FROM "{provisioned.schema}".job_claims WHERE id = $1',
            UUID(id),
        )
    finally:
        await admin.close()


async def test_the_end_of_an_attempt_runs_again_after_an_outage_within_its_lease(
    handled: Opening, provisioned: Provisioned, logged: Logged
) -> None:
    log.configure(None)
    key = "its end waits out an outage"
    database = handled(lambda _: ends_once_released)
    lines: list[dict[str, Any]] = []
    working = await _working(database)
    try:
        asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": key})
        await until(lambda: _started(key))
        _ = await _end_every_session(provisioned, then_refuse=True)
        RELEASED.setdefault(key, asyncio.Event()).set()
        await until(lambda: _logged(logged, lines, "database unavailable"))
        await _admit(provisioned)
        job = await ended(database, asked.id)
        still_working = not working.done()
    finally:
        await _admit(provisioned)
        await _stopped(working)

    assert (job.state, job.outcome) == ("done", {"ended": True})
    assert await _attempts_of(provisioned, asked.id) == 1
    assert [line for line in lines + logged() if line["message"] == "attempt abandoned"] == []
    assert still_working


async def test_the_end_of_an_attempt_is_abandoned_when_its_lease_would_end_first(
    handled: Opening, provisioned: Provisioned, logged: Logged
) -> None:
    log.configure(None)
    key = "its end outlasts its lease"
    database = handled(lambda _: ends_once_released, PATIENT)
    lines: list[dict[str, Any]] = []
    working = await _working(database)
    try:
        asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": key})
        await until(lambda: _started(key))
        _ = await _end_every_session(provisioned, then_refuse=True)
        RELEASED.setdefault(key, asyncio.Event()).set()
        await until(lambda: _logged(logged, lines, "attempt abandoned"))
        still_working = not working.done()
    finally:
        await _admit(provisioned)
        await _stopped(working)
    await end_lease(provisioned, asked.id)
    job = await _ended_by_a_new_worker(handled(lambda _: ends_once_released), asked.id)

    assert (job.state, job.outcome) == ("done", {"ended": True})
    assert await _attempts_of(provisioned, asked.id) == 2
    assert still_working


async def _ended_by_a_new_worker(database: PostgresDatabase, id: str) -> Job:
    working = await _working(database)
    try:
        return await ended(database, id)
    finally:
        await _stopped(working)


async def _logged(logged: Logged, lines: list[dict[str, Any]], message: str) -> bool:
    lines.extend(logged())
    return any(line["message"] == message for line in lines)


async def test_a_worker_in_another_process_ends_a_job_that_this_process_asked_for(
    provisioned: Provisioned,
) -> None:
    database = PostgresDatabase(
        check_each_return=True,
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=ONE_PROCESS,
        kinds=contract_kinds,
    )
    worker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import asyncio, sys\n"
        "from app.store.pg import PostgresDatabase\n"
        "from app.store.pg_jobs import JobClaims\n"
        "from app.worker import work\n"
        "from tests.integration.conftest import ONE_PROCESS\n"
        "from tests.jobs_contract import contract_kinds\n"
        "database = PostgresDatabase(dsn=sys.argv[1], schema=sys.argv[2], draws=ONE_PROCESS, "
        "kinds=contract_kinds, check_each_return=True)\n"
        "asyncio.run(work(JobClaims(database), sweep=3600.0))\n",
        provisioned.app_dsn,
        provisioned.schema,
        cwd=BACKEND,
        env={**os.environ, "APP_ENV": "development"},
        stdout=asyncio.subprocess.DEVNULL,
    )
    try:
        await elapse(2.0)
        asked = await database.jobs(SENTINEL_TENANT).ask("creates a task", {"title": "elsewhere"})
        job = await ended(database, asked.id)
        tasks = await every_task(database.store(SENTINEL_TENANT))
    finally:
        worker.kill()
        _ = await worker.wait()
        await database.close()

    assert job.state == "done"
    assert job.outcome is not None
    assert [task.id for task in tasks] == [job.outcome["id"]]


async def test_a_job_that_an_earlier_release_ended_reads_as_a_cause(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    """A worker of a release before 0.76.0 stores the class of the error. It can still end a job
    while the next release serves, and after a rollback. `docs/adr/template/0031`."""
    jobs = opened(ends_at_once).jobs(SENTINEL_TENANT)
    spent, raised = await jobs.ask(A_KIND, {}), await jobs.ask(A_KIND, {})
    conn: Any = await acting_on(await connect(provisioned.admin_dsn))
    try:
        for job, failure in ((spent, "AttemptsSpent"), (raised, "ChildFailed")):
            await conn.execute(
                f"UPDATE \"{provisioned.schema}\".jobs SET state = 'dead', failure = $2"
                " WHERE id = $1",
                UUID(job.id),
                failure,
            )
    finally:
        await conn.close()

    read = [await jobs.read(job.id) for job in (spent, raised)]

    assert [None if job is None else job.failure for job in read] == [
        Failure(cause=AttemptsSpent.cause),
        Failure(cause=Internal.cause),
    ]


async def _claim_row(provisioned: Provisioned, id: str) -> dict[str, Any]:
    admin = await connect(provisioned.admin_dsn)
    try:
        row = await admin.fetchrow(
            f'SELECT state, token, lease_ends, attempts, ready_at FROM "{provisioned.schema}".job_claims '
            "WHERE id = $1",
            UUID(id),
        )
        assert row is not None
        return dict(row)
    finally:
        await admin.close()


async def test_an_ended_job_and_an_expired_lease_are_not_returned(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    database = opened(ends_at_once)
    claims = JobClaims(database)
    ended_job = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    ended_claim = await claims.claim([A_KIND])
    assert ended_claim is not None
    with fenced(ended_claim):
        await claims.done(ended_claim, {"ended": True})
    ended_before = await _claim_row(provisioned, ended_job.id)
    with pytest.raises(LeaseLost):
        await claims.returned(ended_claim)
    assert await _claim_row(provisioned, ended_job.id) == ended_before

    expired_job = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    expired = await claims.claim([A_KIND])
    assert expired is not None
    await end_lease(provisioned, expired_job.id)
    expired_before = await _claim_row(provisioned, expired_job.id)
    with pytest.raises(LeaseLost):
        await claims.returned(expired)
    assert await _claim_row(provisioned, expired_job.id) == expired_before


async def test_returning_a_claim_keeps_its_earlier_ready_at_ahead_of_later_jobs(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    database = opened(ends_at_once)
    claims = JobClaims(database, LONG)
    first = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": "first"})
    before = (await _claim_row(provisioned, first.id))["ready_at"]
    claimed = await claims.claim([A_KIND])
    assert claimed is not None and claimed.id == first.id
    await elapse(0.05)
    _ = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": "second"})

    await claims.returned(claimed)

    after = await _claim_row(provisioned, first.id)
    assert (after["state"], after["attempts"], after["ready_at"]) == (
        "ready",
        0,
        before,
    )
    reclaimed = await claims.claim([A_KIND])
    assert reclaimed is not None and reclaimed.id == first.id


async def _run_and_stop(
    database: PostgresDatabase,
    key: str,
    *,
    before_stop: Callable[[], Awaitable[None]] | None = None,
) -> None:
    STARTED.pop(key, None)
    stop = asyncio.Event()
    worker = asyncio.get_running_loop().create_task(
        work(
            JobClaims(database, LONG),
            at_once=1,
            sweep=3600.0,
            stop=stop,
            shutdown=STOPS,
        )
    )
    try:
        await until(lambda: _started(key))
        if before_stop is not None:
            await before_stop()
        with watched_bounds() as bounds:
            bounds.at_once(STOPS.drain)
            stop.set()
            await asyncio.wait_for(worker, timeout=WITHIN)
    finally:
        if not worker.done():
            _ = worker.cancel()
        await asyncio.wait([worker])


async def test_a_returned_claim_wakes_another_worker_and_does_not_spend_attempts(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    key = "wakes-next"
    first_db = opened(starts_and_waits)
    second_db = opened(ends_at_once)
    asked = await first_db.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": key})
    worker2: asyncio.Task[None] | None = None

    async def start_second() -> None:
        nonlocal worker2
        before = await _listening_now(provisioned)
        worker2 = asyncio.get_running_loop().create_task(
            work(JobClaims(second_db, LONG), at_once=1, sweep=3600.0)
        )
        await until(lambda: _listening_again(provisioned, before))

    try:
        await _run_and_stop(first_db, key, before_stop=start_second)
        job = await ended(second_db, asked.id)
    finally:
        if worker2 is not None:
            await _stopped(worker2)

    assert (job.state, job.outcome) == ("done", {"ended": True})
    assert await _attempts_of(provisioned, asked.id) == 1


async def test_repeated_graceful_stops_do_not_spend_attempts_past_max_attempts(
    opened: Callable[[Run], PostgresDatabase], provisioned: Provisioned
) -> None:
    key = "reclaimed-many"
    first_db = opened(starts_and_waits)
    asked = await first_db.jobs(SENTINEL_TENANT).ask(A_KIND, {"key": key})
    for _ in range(MAX_ATTEMPTS + 1):
        await _run_and_stop(first_db, key)

    assert await _attempts_of(provisioned, asked.id) == 0
    finisher_db = opened(ends_at_once)
    finisher = await _working(finisher_db)
    try:
        job = await ended(finisher_db, asked.id)
    finally:
        await _stopped(finisher)

    assert (job.state, job.outcome) == ("done", {"ended": True})
    assert await _attempts_of(provisioned, asked.id) == 1


async def test_a_worker_stopped_by_sigterm_returns_its_in_flight_claim(
    provisioned: Provisioned,
) -> None:
    database = PostgresDatabase(
        check_each_return=True,
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=ONE_PROCESS,
        kinds=kinds(ends_at_once),
    )
    script = (
        "import asyncio, sys\n"
        "from app.models.jobs import JsonObject\n"
        "from app.models.tasks import CreateTaskBody\n"
        "from app.store.jobs import Handler\n"
        "from app.store.pg import PostgresDatabase\n"
        "from app.worker import serve\n"
        "from tests.integration.conftest import ONE_PROCESS\n"
        "def make_kinds(db):\n"
        "    async def wait_forever(tenant_id, _input):\n"
        "        await db.store(tenant_id).create(CreateTaskBody(title='in-flight'))\n"
        "        await asyncio.Event().wait()\n"
        "        return {}\n"
        f"    return {{{A_KIND!r}: Handler(JsonObject, wait_forever)}}\n"
        "database = PostgresDatabase(dsn=sys.argv[1], schema=sys.argv[2], draws=ONE_PROCESS, kinds=make_kinds, check_each_return=True)\n"
        "asyncio.run(serve(database, None))\n"
    )
    worker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        provisioned.app_dsn,
        provisioned.schema,
        cwd=BACKEND,
        env={**os.environ, "APP_ENV": "development"},
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )

    async def claimed() -> bool:
        if worker.returncode is not None:
            _, stderr = await worker.communicate()
            raise AssertionError(
                f"worker exited {worker.returncode} before claiming: {stderr.decode()}"
            )
        return await _has_tasks(database)

    try:
        asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
        await until(claimed)
        worker.send_signal(signal.SIGTERM)
        returncode = await asyncio.wait_for(worker.wait(), timeout=WITHIN)
        row = await _claim_row(provisioned, asked.id)
    finally:
        if worker.returncode is None:
            worker.kill()
            _ = await worker.wait()
        await database.close()

    assert returncode == 0
    assert (row["state"], row["token"], row["lease_ends"], row["attempts"]) == (
        "ready",
        None,
        None,
        0,
    )


async def _has_tasks(database: PostgresDatabase) -> bool:
    return bool(await every_task(database.store(SENTINEL_TENANT)))
