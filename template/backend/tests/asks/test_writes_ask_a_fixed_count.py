"""No write route asks more jobs in a tenant past a page than in a tenant of one row. The jobs that
those jobs ask count, through each chain. `docs/adr/template/0037`.

The template owns this module. `tests/integration/filled.py` is the project's list: how it fills a
tenant, what it sends each write route, and each route whose asks may grow with its rows, until
they do not. The test runs on the memory substrate, which runs each job it is asked for, so the
commit gate runs it.
"""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Final
from uuid import uuid4

import pytest
from anyio.from_thread import BlockingPortal
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient

from app.audit_events import acting_as
from app.deps import PrincipalDep, admitted, database_of, resolved_principal
from app.identity.shared import SENTINEL_TENANT, Principal
from app.main import ROUTERS
from app.models.jobs import Job, JsonObject
from app.models.shared import PAGE_MAX
from app.pacing import yield_now
from app.store.jobs import Handler, Kinds
from app.store.memory import JobsStillAsking, MemoryDatabase
from tests.asks.counted import asks_counted, asks_held, asks_of, grown
from tests.integration.filled import READS, ROWS, WRITES_ASK_MORE_JOBS, filled, reader, writes
from tests.integration.reading import against_the_list
from tests.integration.sent import Sent, method_of
from tests.jobs_contract import with_contract_kinds
from tests.routed import assembled, routed

ASKS_ONE: Final = "asks one job"
ASKS_ONE_FOR_EACH_TASK: Final = "asks one job for each task"
ASKS_ONE_TWICE: Final = "asks one job twice"
ASKS_IN_A_JOB: Final = "asks a job that asks one for each task"
ASKS_AGAIN: Final = "asks itself again"


def asks_of_writes(
    client: TestClient, database: MemoryDatabase, tenant_id: str, sent: Mapping[str, Sent]
) -> dict[str, int]:
    """How many jobs each request of `sent` asked in `tenant_id`, sent in the order of `sent`,
    with the jobs that those jobs asked. Fails on a request that does not answer a `2xx`."""
    portal = portal_of(client)
    portal.call(database.drained)
    found: dict[str, int] = {}
    with principal_of(client, tenant_id):
        for route, request in sent.items():
            with asks_counted(database) as asks:
                answered = client.request(method_of(route), request.path, json=request.body)
                portal.call(database.drained)
            assert answered.is_success, (
                f"{request.path} answered {answered.status_code} for {route}: {answered.text}"
            )
            found[route] = asks.count
    return found


def portal_of(client: TestClient) -> BlockingPortal:
    assert client.portal is not None
    return client.portal


@contextmanager
def principal_of(client: TestClient, tenant_id: str) -> Generator[None]:
    """Send each request of the block as the reader of `tenant_id`."""
    app = client.app
    assert isinstance(app, FastAPI)

    async def the_reader(request: Request) -> Principal:
        return admitted(request, reader(tenant_id))

    app.dependency_overrides[resolved_principal] = the_reader
    try:
        yield
    finally:
        del app.dependency_overrides[resolved_principal]


def filled_tenant(client: TestClient, database: MemoryDatabase, rows: int) -> str:
    """A new tenant that `filled` wrote `rows` rows to. No job that `filled` asks runs, as on
    Postgres, where no worker runs in the test."""
    tenant_id = f"{rows}-{uuid4().hex}"
    with asks_held(database):
        _ = portal_of(client).call(filled, database, tenant_id, rows)
    return tenant_id


def test_no_write_route_asks_more_jobs_past_a_page_than_at_one_row(
    app_state: dict[str, object],
) -> None:
    database = MemoryDatabase(
        seed_tenant=SENTINEL_TENANT, kinds=with_contract_kinds, hold_jobs=True
    )
    with TestClient(routed(*ROUTERS, database=database, **app_state)) as client:
        try:
            one = filled_tenant(client, database, 1)
            page = filled_tenant(client, database, ROWS)
            at_one = asks_of_writes(
                client, database, one, portal_of(client).call(writes, database, one)
            )
            past_a_page = asks_of_writes(
                client, database, page, portal_of(client).call(writes, database, page)
            )
        finally:
            portal_of(client).call(database.close)

    unsent = sorted(set(WRITES_ASK_MORE_JOBS) - set(at_one))
    grew, grew_in_vain = against_the_list(grown(at_one, past_a_page), WRITES_ASK_MORE_JOBS)
    assert unsent == [], (
        f"WRITES_ASK_MORE_JOBS in tests/integration/filled.py names {unsent}, which is no write "
        f"route that this test sends a request to"
    )
    assert grew == {}, (
        f"Each of these write routes asked more jobs at {ROWS} rows than at one, with the jobs "
        f"that those jobs asked, as (at one, at {ROWS}): {grew}. Ask one job for the write, with "
        f"once_per, and do the work for each row inside its attempt."
    )
    assert grew_in_vain == [], (
        f"WRITES_ASK_MORE_JOBS in tests/integration/filled.py names {grew_in_vain}. Each asked no "
        f"more jobs at {ROWS} rows than at one. Remove each from the list."
    )


def test_each_entry_of_the_list_names_its_reason() -> None:
    unreasoned = [route for route, reason in WRITES_ASK_MORE_JOBS.items() if reason.strip() == ""]
    assert unreasoned == [], (
        f"WRITES_ASK_MORE_JOBS in tests/integration/filled.py gives {unreasoned} an empty reason. "
        f"Write the reason."
    )


async def done(_tenant_id: str, _input: JsonObject) -> JsonObject:
    return {}


def planted_kinds(database: MemoryDatabase) -> Kinds:
    """The kinds of the contract, and kinds that ask jobs: a kind that asks one job twice, which
    `once_per` takes into one job, a kind that asks one job for each task of the first page, a
    kind that asks that kind, and a kind that asks itself again."""

    async def asks_one_twice(tenant_id: str, _input: JsonObject) -> JsonObject:
        jobs = database.jobs(tenant_id)
        first = await jobs.ask(ASKS_ONE, {}, once_per="the tenant")
        await yield_now()
        second = await jobs.ask(ASKS_ONE, {}, once_per="the tenant")
        return {"one job": first.id == second.id}

    async def asks_one_for_each_task(tenant_id: str, _input: JsonObject) -> JsonObject:
        page = await database.store(tenant_id).list(None)
        assert page is not None
        for task in page.tasks:
            _ = await database.jobs(tenant_id).ask(ASKS_ONE, {"id": task.id})
        return {}

    async def asks_one_for_each_task_in_a_job(tenant_id: str, _input: JsonObject) -> JsonObject:
        _ = await database.jobs(tenant_id).ask(ASKS_ONE_FOR_EACH_TASK, {})
        return {}

    async def asks_again(tenant_id: str, _input: JsonObject) -> JsonObject:
        _ = await database.jobs(tenant_id).ask(ASKS_AGAIN, {})
        return {}

    return {
        **with_contract_kinds(database),
        ASKS_ONE: Handler(JsonObject, done),
        ASKS_ONE_TWICE: Handler(JsonObject, asks_one_twice),
        ASKS_ONE_FOR_EACH_TASK: Handler(JsonObject, asks_one_for_each_task),
        ASKS_IN_A_JOB: Handler(JsonObject, asks_one_for_each_task_in_a_job),
        ASKS_AGAIN: Handler(JsonObject, asks_again),
    }


def path_of(kind: str) -> str:
    return "/" + kind.replace(" ", "-")


def asking(kind: str) -> APIRouter:
    """A router whose one write route asks one job of `kind`."""
    router = APIRouter()

    async def route(request: Request, principal: PrincipalDep) -> JsonObject:
        job = await database_of(request).jobs(principal.tenant_id).ask(kind, {})
        return {"id": job.id}

    router.add_api_route(path_of(kind), route, methods=["POST"])
    return router


PLANTED: Final = (ASKS_ONE_TWICE, ASKS_IN_A_JOB)


def test_a_job_for_each_row_two_jobs_away_and_an_ask_that_once_per_takes_are_counted() -> None:
    database = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=planted_kinds, hold_jobs=True)
    routers = [asking(kind) for kind in PLANTED]
    sent = {f"POST {path_of(kind)}": Sent(path_of(kind)) for kind in PLANTED}
    with TestClient(assembled(*routers, database=database)) as client:
        try:
            one = filled_tenant(client, database, 1)
            page = filled_tenant(client, database, ROWS)
            at_one = asks_of_writes(client, database, one, sent)
            past_a_page = asks_of_writes(client, database, page, sent)
        finally:
            portal_of(client).call(database.close)

    assert at_one == {
        f"POST {path_of(ASKS_ONE_TWICE)}": 3,
        f"POST {path_of(ASKS_IN_A_JOB)}": 3,
    }
    assert grown(at_one, past_a_page) == {f"POST {path_of(ASKS_IN_A_JOB)}": (3, PAGE_MAX + 2)}


def test_a_job_that_asks_itself_again_fails_the_count_and_does_not_hang() -> None:
    database = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=planted_kinds, hold_jobs=True)
    with TestClient(assembled(asking(ASKS_AGAIN), database=database)) as client:
        try:
            tenant_id = filled_tenant(client, database, 1)
            sent = {f"POST {path_of(ASKS_AGAIN)}": Sent(path_of(ASKS_AGAIN))}
            with pytest.raises(JobsStillAsking, match=ASKS_AGAIN):
                _ = asks_of_writes(client, database, tenant_id, sent)
        finally:
            portal_of(client).call(database.close)


async def nothing() -> None:
    return None


async def test_asks_of_counts_the_asks_of_the_work_through_each_chain_and_no_others() -> None:
    database = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=planted_kinds)
    jobs = database.jobs(SENTINEL_TENANT)
    asked: list[Job] = []

    async def asks_one_twice() -> None:
        asked.append(await jobs.ask(ASKS_ONE_TWICE, {}))

    with acting_as(READS):
        _ = await jobs.ask(ASKS_IN_A_JOB, {})

        assert await asks_of(database, nothing) == 0
        database.hold_jobs()
        assert await asks_of(database, asks_one_twice) == 3
        assert await asks_of(database, lambda: jobs.ask(ASKS_IN_A_JOB, {})) == 5
    ended = database.job(SENTINEL_TENANT, asked[0].id)
    assert ended is not None
    assert ended.outcome == {"one job": True}
