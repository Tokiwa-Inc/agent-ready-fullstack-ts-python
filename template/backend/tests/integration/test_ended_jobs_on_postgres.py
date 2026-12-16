"""A worker deletes each job that ended past `Retention.keep`, with its claim, and nothing else.
`docs/adr/template/0027`."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any, Final
from uuid import UUID

import pytest

from app.audit_events import acting_as
from app.identity.shared import SENTINEL_TENANT, Actor
from app.models.jobs import JsonObject
from app.store.jobs import RETENTION_ACTOR, Handler, Leases, Retention, fenced
from app.store.pg import PostgresDatabase
from app.store.pg_jobs import JobClaims
from app.worker import work
from tests.clock import elapse
from tests.integration.conftest import ONE_PROCESS, Provisioned, connect
from tests.jobs_contract import ASKER

A_KIND: Final = "a kind"
ANOTHER_TENANT: Final = "another-tenant"
LONG: Final = Leases(lease=60.0, renewal=20.0, retry=0.01)
DAY: Final = 24 * 3600.0
WITHIN: Final = 15.0


async def ends_at_once(_tenant_id: str, _input: JsonObject) -> JsonObject:
    return {"ended": True}


async def reported() -> None:
    return None


@pytest.fixture(autouse=True)
def acting() -> Iterator[Actor]:
    with acting_as(ASKER) as actor:
        yield actor


@pytest.fixture
async def database(provisioned: Provisioned) -> AsyncIterator[PostgresDatabase]:
    opened = PostgresDatabase(
        check_each_return=True,
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=ONE_PROCESS,
        kinds=lambda _database: {A_KIND: Handler(JsonObject, ends_at_once)},
    )
    try:
        yield opened
    finally:
        await opened.close()


@pytest.fixture
async def admin(provisioned: Provisioned) -> AsyncIterator[Any]:
    conn: Any = await connect(provisioned.admin_dsn)
    await conn.execute(f'SET search_path TO "{provisioned.schema}"')
    try:
        yield conn
    finally:
        await conn.close()


async def _ended(database: PostgresDatabase, tenant_id: str, *, dies: bool = False) -> str:
    asked = await database.jobs(tenant_id).ask(A_KIND, {})
    claims = JobClaims(database, LONG)
    claim = await claims.claim([A_KIND])
    assert claim is not None
    assert claim.id == asked.id
    with fenced(claim):
        if dies:
            await claims.dead(claim, "internal", reported)
        else:
            await claims.done(claim, {"ended": True})
    return asked.id


async def _aged(admin: Any, id: str, seconds: float) -> None:
    await admin.execute(
        "UPDATE job_claims SET ready_at = now() - make_interval(secs => $2) WHERE id = $1",
        UUID(id),
        seconds,
    )


async def _claims_left(admin: Any) -> set[str]:
    return {str(row["id"]) for row in await admin.fetch("SELECT id FROM job_claims")}


async def _deleted(database: PostgresDatabase, page: int = 10) -> int:
    with acting_as(RETENTION_ACTOR):
        return await JobClaims(database, LONG).delete_ended(DAY, page)


async def test_a_done_job_and_a_dead_job_past_keep_are_deleted_with_their_claims(
    database: PostgresDatabase, admin: Any
) -> None:
    done = await _ended(database, SENTINEL_TENANT)
    dead = await _ended(database, SENTINEL_TENANT, dies=True)
    for id in (done, dead):
        await _aged(admin, id, 2 * DAY)

    assert await _deleted(database) == 2

    assert await database.jobs(SENTINEL_TENANT).read(done) is None
    assert await database.jobs(SENTINEL_TENANT).read(dead) is None
    assert await _claims_left(admin) == set()


async def test_a_job_that_ended_within_keep_stays(database: PostgresDatabase, admin: Any) -> None:
    kept = await _ended(database, SENTINEL_TENANT)
    await _aged(admin, kept, DAY - 3600.0)

    assert await _deleted(database) == 0

    job = await database.jobs(SENTINEL_TENANT).read(kept)
    assert job is not None
    assert job.state == "done"


async def test_an_open_claim_is_never_deleted_however_old(
    database: PostgresDatabase, admin: Any
) -> None:
    running = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    held = await JobClaims(database, LONG).claim([A_KIND])
    assert held is not None
    ready = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    for id in (running.id, ready.id):
        await _aged(admin, id, 30 * DAY)

    assert await _deleted(database) == 0

    assert await _claims_left(admin) == {running.id, ready.id}
    assert await JobClaims(database, LONG).claim([A_KIND]) is not None


async def test_a_job_that_waited_past_keep_stays_keep_after_it_ended(
    database: PostgresDatabase, admin: Any
) -> None:
    asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    await _aged(admin, asked.id, 2 * DAY)
    claims = JobClaims(database, LONG)
    claim = await claims.claim([A_KIND])
    assert claim is not None
    with fenced(claim):
        await claims.done(claim, {"ended": True})

    assert await _deleted(database) == 0

    assert await database.jobs(SENTINEL_TENANT).read(asked.id) is not None


async def test_a_page_deletes_the_oldest_jobs_first_and_no_more(
    database: PostgresDatabase, admin: Any
) -> None:
    newest, older, oldest = [await _ended(database, SENTINEL_TENANT) for _ in range(3)]
    for id, days in ((oldest, 4), (older, 3), (newest, 2)):
        await _aged(admin, id, days * DAY)

    assert await _deleted(database, page=2) == 2

    assert await _claims_left(admin) == {newest}


async def test_a_page_deletes_the_jobs_of_each_tenant_in_it(
    database: PostgresDatabase, admin: Any
) -> None:
    ours = await _ended(database, SENTINEL_TENANT)
    theirs = await _ended(database, ANOTHER_TENANT)
    for id in (ours, theirs):
        await _aged(admin, id, 2 * DAY)

    assert await _deleted(database) == 2

    assert await database.jobs(ANOTHER_TENANT).read(theirs) is None
    assert await _claims_left(admin) == set()


async def test_the_audit_event_of_a_delete_names_the_retention_actor(
    database: PostgresDatabase, admin: Any
) -> None:
    gone = await _ended(database, SENTINEL_TENANT)
    await _aged(admin, gone, 2 * DAY)

    assert await _deleted(database) == 1

    rows = await admin.fetch(
        "SELECT actor_issuer, actor_subject, resource_ids FROM audit_events "
        "WHERE resource_type = 'jobs' AND action = 'delete'"
    )
    assert [(row["actor_issuer"], row["actor_subject"], row["resource_ids"]) for row in rows] == [
        (RETENTION_ACTOR.issuer, RETENTION_ACTOR.subject, [gone])
    ]


async def test_a_job_that_another_transaction_holds_stays_with_its_claim(
    database: PostgresDatabase, admin: Any, provisioned: Provisioned
) -> None:
    held = await _ended(database, SENTINEL_TENANT)
    await _aged(admin, held, 2 * DAY)
    holder: Any = await connect(provisioned.admin_dsn)
    try:
        async with holder.transaction():
            _ = await holder.execute(
                f'SELECT 1 FROM "{provisioned.schema}".jobs WHERE id = $1 FOR UPDATE', UUID(held)
            )
            assert await _deleted(database) == 0
            assert await _claims_left(admin) == {held}
    finally:
        await holder.close()

    assert await _deleted(database) == 1


async def test_a_worker_deletes_a_job_once_it_ended_past_keep(
    database: PostgresDatabase, admin: Any
) -> None:
    asked = await database.jobs(SENTINEL_TENANT).ask(A_KIND, {})
    working = asyncio.get_running_loop().create_task(
        work(
            JobClaims(database, LONG),
            at_once=1,
            sweep=0.1,
            retention=Retention(keep=0.5, period=0.1, page=10, pages=1),
        )
    )
    try:
        async with asyncio.timeout(WITHIN):
            while await database.jobs(SENTINEL_TENANT).read(asked.id) is not None:
                await elapse(0.05)
    finally:
        _ = working.cancel()
        _ = await asyncio.wait([working])

    assert await _claims_left(admin) == set()
