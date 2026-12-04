"""A route's reads do not grow with its rows, a request holds one connection at a time, and a
request sends each statement once. No GET route and no write route makes more statements or takes
more connections in a tenant past a page than in a tenant of one row, and none holds more than
`HOLDS` connection at once. `docs/adr/template/0032`, `0033` and `0034`.

The template owns this module. `tests/integration/filled.py` is the project's list: how it fills a
tenant, the path of each GET route, what it sends each write route, each route whose reads may
grow with its rows, and each route that may send one statement more than once, until it does not.
No list names a route that may hold more than one connection: a unit of work holds one.
"""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request

from app.deployment import UNIT_OF_WORK_MODE_ENV
from app.deps import PrincipalDep, database_of
from app.main import create_app
from app.models import PAGE_MAX, TaskPage
from app.store.pg import PostgresDatabase
from app.store.units import HOLDS
from app.waits import SharedWork, beside
from tests.integration.conftest import Provisioned
from tests.integration.filled import (
    GROWS_WITH_ROWS,
    NOT_FILLED_YET,
    NOT_READ_YET,
    NOT_WRITTEN_YET,
    REPEATS_A_STATEMENT,
    ROWS,
    WRITES_GROW_WITH_ROWS,
    WRITES_REPEAT_A_STATEMENT,
)
from tests.integration.reading import (
    Count,
    against_the_list,
    counting,
    fill,
    read_by_get,
    sent_to_writes,
    served,
    short_of,
    write_routes,
)
from tests.integration.sent import Sent, method_of

EACH_ALONE: Final = "/each-task-alone"
EACH_AT_ONCE: Final = "/each-task-at-once"
EACH_LOADED: Final = "/each-task-loaded"
READS_ONCE: Final = "/reads-the-first-page"
READS_TWICE: Final = "/reads-the-first-page-twice"
WRITES_WHILE_READING: Final = "/writes-while-reading"
WRITES_INSIDE_A_READ: Final = "/writes-inside-a-read"
CHECKS_A_SESSION: Final = "/checks-a-session-then-reads"
WHILE_OTHERS_HOLD: Final = "/while-others-hold"


@dataclass(frozen=True)
class Reads:
    """What one request did on pooled connections, and the code that sent each statement it
    sent more than once."""

    statements: int
    connections: int
    most_held: int
    repeated: Mapping[str, Sequence[str]]


@pytest.fixture
def count(monkeypatch: pytest.MonkeyPatch) -> Count:
    return counting(monkeypatch)


def reads_of(
    where: Provisioned,
    tenant_id: str,
    monkeypatch: pytest.MonkeyPatch,
    app: FastAPI,
    sent: Mapping[str, Sent],
    count: Count,
) -> dict[str, Reads]:
    """What one request of each route in `sent` did in `tenant_id`, sent in the order of `sent`.
    Fails on a request that does not answer a `2xx`."""
    found: dict[str, Reads] = {}
    with served(where, tenant_id, monkeypatch, app) as client:
        for route, request in sent.items():
            count.clear()
            answered = client.request(method_of(route), request.path, json=request.body)
            assert answered.is_success, (
                f"{request.path} answered {answered.status_code} for {route}: {answered.text}"
            )
            found[route] = Reads(
                count.statements, count.connections, count.most_held, count.repeated()
            )
    return found


def grown(one: Mapping[str, Reads], page: Mapping[str, Reads]) -> dict[str, tuple[Reads, Reads]]:
    """Each route that made more statements or took more connections in `page` than in `one`,
    with both."""
    return {
        route: (one[route], read)
        for route, read in page.items()
        if read.statements > one[route].statements or read.connections > one[route].connections
    }


def held_at_once(*reads: Mapping[str, Reads]) -> dict[str, int]:
    """Each route that held more than `HOLDS` connection at once in any of `reads`, with the
    most."""
    most: dict[str, int] = {}
    for found in reads:
        for route, read in found.items():
            if read.most_held > HOLDS:
                most[route] = max(most.get(route, 0), read.most_held)
    return most


def repeated(*reads: Mapping[str, Reads]) -> dict[str, Mapping[str, Sequence[str]]]:
    """Each route that sent a statement more than once in any of `reads`, with each statement
    and the code that sent it."""
    found: dict[str, Mapping[str, Sequence[str]]] = {}
    for each in reads:
        for route, read in each.items():
            if read.repeated:
                found[route] = {**found.get(route, {}), **read.repeated}
    return found


def tenants(
    where: Provisioned,
) -> tuple[tuple[str, dict[str, str]], tuple[str, dict[str, str]]]:
    """A tenant of one row and a tenant past a page, each with the path of each GET route."""
    one, page = f"one-{uuid4().hex}", f"page-{uuid4().hex}"
    one_paths, one_held = asyncio.run(fill(where, one, 1))
    page_paths, page_held = asyncio.run(fill(where, page, ROWS))
    short = {
        table: rows for table, rows in short_of(page_held).items() if table not in NOT_FILLED_YET
    }
    assert short == {}, (
        f"filled with {ROWS} rows left {short} rows in these tables, one page or less. Write as "
        f"many rows as filled is asked for."
    )
    full = {table: rows for table, rows in one_held.items() if rows >= PAGE_MAX}
    assert full == {}, (
        f"filled with one row left {full} rows in these tables, a page or more. Write as many "
        f"rows as filled is asked for."
    )
    assert set(one_paths) == set(page_paths), (
        f"filled answers paths for {sorted(one_paths)} at one row and for {sorted(page_paths)} "
        f"past a page. Answer a path for the same routes at each."
    )
    return (one, one_paths), (page, page_paths)


def tenant_of(request: Request, principal: PrincipalDep) -> tuple[PostgresDatabase, str]:
    database = database_of(request)
    assert isinstance(database, PostgresDatabase)
    return database, principal.tenant_id


async def first_page(database: PostgresDatabase, tenant_id: str) -> TaskPage:
    page = await database.store(tenant_id).list(None)
    assert page is not None
    return page


async def titles(conn: Any, ids: Sequence[UUID]) -> Mapping[UUID, str]:
    rows: list[Any] = await conn.fetch("SELECT id, title FROM tasks WHERE id = ANY($1)", ids)
    return {row["id"]: row["title"] for row in rows}


async def title_alone(database: PostgresDatabase, tenant_id: str, id: str) -> str:
    async with database.reading(tenant_id) as conn:
        title: str = await conn.fetchval("SELECT title FROM tasks WHERE id = $1", UUID(id))
    return title


async def each_task_alone(request: Request, principal: PrincipalDep) -> list[str]:
    database, tenant_id = tenant_of(request, principal)
    page = await first_page(database, tenant_id)
    return [await title_alone(database, tenant_id, task.id) for task in page.tasks]


async def each_task_at_once(request: Request, principal: PrincipalDep) -> list[str]:
    database, tenant_id = tenant_of(request, principal)
    page = await first_page(database, tenant_id)
    async with asyncio.TaskGroup() as group:
        read = [group.create_task(title_alone(database, tenant_id, task.id)) for task in page.tasks]
    return [task.result() for task in read]


async def each_task_loaded(request: Request, principal: PrincipalDep) -> list[str]:
    database, tenant_id = tenant_of(request, principal)
    page = await first_page(database, tenant_id)
    loader = database.loader(tenant_id)
    async with asyncio.TaskGroup() as group:
        read = [group.create_task(loader.load(titles, UUID(task.id))) for task in page.tasks]
    return [task.result() for task in read]


async def reads_the_first_page(request: Request, principal: PrincipalDep) -> int:
    database, tenant_id = tenant_of(request, principal)
    return len((await first_page(database, tenant_id)).tasks)


async def reads_the_first_page_twice(request: Request, principal: PrincipalDep) -> int:
    database, tenant_id = tenant_of(request, principal)
    first = await first_page(database, tenant_id)
    again = await first_page(database, tenant_id)
    assert again == first
    return len(first.tasks)


async def writes_while_reading(request: Request, principal: PrincipalDep) -> int:
    database, tenant_id = tenant_of(request, principal)
    page = await first_page(database, tenant_id)
    async with database.scoped(tenant_id) as conn:
        _ = await conn.execute("UPDATE tasks SET done = done WHERE id = $1", UUID(page.tasks[0].id))
    return len(page.tasks)


async def checks_a_session_then_reads(request: Request, principal: PrincipalDep) -> int:
    database, tenant_id = tenant_of(request, principal)
    async with database.lent() as conn:
        _ = await conn.fetchval("SELECT 1")
    return len((await first_page(database, tenant_id)).tasks)


async def writes_inside_a_read(request: Request, principal: PrincipalDep) -> int:
    database, tenant_id = tenant_of(request, principal)
    async with database.reading(tenant_id) as read, database.scoped(tenant_id) as conn:
        tasks: int = await read.fetchval("SELECT count(*) FROM tasks")
        _ = await conn.execute("UPDATE tasks SET done = done WHERE false")
    return tasks


@dataclass(frozen=True)
class Listed:
    """A list of `tests/integration/filled.py`: its name, and each route it names, with the
    reason."""

    name: str
    routes: Mapping[str, str]


@dataclass(frozen=True)
class Kind:
    """A kind of route that a test sends requests to. `name` names the kind in a failure. `grows`
    names each route whose reads may grow with its rows. `repeats` names each route that may send
    one statement more than once."""

    name: str
    grows: Listed
    repeats: Listed


GET_ROUTES: Final = Kind(
    "GET route",
    Listed("GROWS_WITH_ROWS", GROWS_WITH_ROWS),
    Listed("REPEATS_A_STATEMENT", REPEATS_A_STATEMENT),
)
WRITE_ROUTES: Final = Kind(
    "write route",
    Listed("WRITES_GROW_WITH_ROWS", WRITES_GROW_WITH_ROWS),
    Listed("WRITES_REPEAT_A_STATEMENT", WRITES_REPEAT_A_STATEMENT),
)


@dataclass(frozen=True)
class Tenant:
    """A tenant, and what a test sends each route in it."""

    id: str
    requests: Mapping[str, Sent]


def assert_a_fixed_count(
    where: Provisioned,
    monkeypatch: pytest.MonkeyPatch,
    app: FastAPI,
    count: Count,
    one: Tenant,
    page: Tenant,
    kind: Kind,
) -> None:
    """Send each request of `one` in its tenant of one row, and each of `page` in its tenant past
    a page. Fail on a route that reads more past a page than at one row, holds more than `HOLDS`
    connection at once, or sends a statement twice, unless its list names it. Fail on a list entry
    of `kind` that names no route of `one`, or a route that does not need it."""
    for listed in (kind.grows, kind.repeats):
        unsent = sorted(set(listed.routes) - set(one.requests))
        assert unsent == [], (
            f"{listed.name} in tests/integration/filled.py names {unsent}, "
            f"which is no {kind.name} that this test sends a request to"
        )
    at_one = reads_of(where, one.id, monkeypatch, app, one.requests, count)
    past_a_page = reads_of(where, page.id, monkeypatch, app, page.requests, count)

    grew, grew_in_vain = against_the_list(grown(at_one, past_a_page), kind.grows.routes)
    held = held_at_once(at_one, past_a_page)
    repeats, repeats_in_vain = against_the_list(repeated(at_one, past_a_page), kind.repeats.routes)

    assert grew == {}, (
        f"Each of these {kind.name}s made more statements or took more connections at {ROWS} rows "
        f"than at one, as (at one, at {ROWS}): {grew}. Read each fact of the items of a page in "
        f"one set read, through PostgresDatabase.loader in the store."
    )
    assert held == {}, (
        f"Each of these {kind.name}s held more than {HOLDS} connection at once: {held}. A unit of "
        f"work holds one, so each took a connection outside its unit, as "
        f"{UNIT_OF_WORK_MODE_ENV}=evaluate lends one. Run each block of the request on the "
        f"connection of its unit: end a block before the next one starts."
    )
    assert repeats == {}, (
        f"Each of these {kind.name}s sent a statement to the database more than once in one "
        f"request, as {{route: {{statement: [the code that sent it, each time]}}}}: {repeats}. "
        f"Read the same thing once, read each item's fact in one set read through "
        f"PostgresDatabase.loader."
    )
    assert grew_in_vain == [], (
        f"{kind.grows.name} in tests/integration/filled.py names {grew_in_vain}. Each read no "
        f"more at {ROWS} rows than at one. Remove each from the list."
    )
    assert repeats_in_vain == [], (
        f"{kind.repeats.name} in tests/integration/filled.py names {repeats_in_vain}. Each sent "
        f"each statement once. Remove each from the list."
    )


def test_no_get_route_reads_more_past_a_page_than_at_one_row(
    provisioned: Provisioned, monkeypatch: pytest.MonkeyPatch, count: Count
) -> None:
    (one, one_paths), (page, page_paths) = tenants(provisioned)
    app = create_app()
    routes = read_by_get(app) - set(NOT_READ_YET)

    def read(tenant_id: str, paths: Mapping[str, str]) -> Tenant:
        return Tenant(tenant_id, {route: Sent(p) for route, p in paths.items() if route in routes})

    assert_a_fixed_count(
        provisioned,
        monkeypatch,
        app,
        count,
        read(one, one_paths),
        read(page, page_paths),
        GET_ROUTES,
    )


def write_gaps(
    sent: Mapping[str, Sent], every_write: frozenset[str], not_written: Mapping[str, str]
) -> dict[str, list[str]]:
    """Each way that `writes` in `tests/integration/filled.py` and `NOT_WRITTEN_YET` disagree with
    each write route in `openapi.json`, `every_write`. Each key says what to do."""
    found = {
        "Send each route a request from writes": every_write - set(not_written) - set(sent),
        "Remove each route from NOT_WRITTEN_YET: writes sends it a request": set(sent)
        & set(not_written),
        "Remove each route from NOT_WRITTEN_YET: it is no write route": set(not_written)
        - every_write,
        "Send nothing to each from writes: openapi.json has no write route for it": set(sent)
        - every_write,
    }
    return {problem: sorted(routes) for problem, routes in found.items() if routes}


def test_no_write_route_reads_more_past_a_page_than_at_one_row(
    provisioned: Provisioned, monkeypatch: pytest.MonkeyPatch, count: Count
) -> None:
    (one, _), (page, _) = tenants(provisioned)
    app = create_app()
    at_one = asyncio.run(sent_to_writes(provisioned, one))
    past_a_page = asyncio.run(sent_to_writes(provisioned, page))
    found = write_gaps(at_one, write_routes(app), NOT_WRITTEN_YET)
    assert found == {}, f"tests/integration/filled.py disagrees with the app: {found}"
    assert list(at_one) == list(past_a_page), (
        f"writes sends {list(at_one)} at one row and {list(past_a_page)} past a page. Send the "
        f"same routes, in the same order, at each."
    )

    assert_a_fixed_count(
        provisioned,
        monkeypatch,
        app,
        count,
        Tenant(one, at_one),
        Tenant(page, past_a_page),
        WRITE_ROUTES,
    )


def test_each_disagreement_of_writes_with_the_app_is_named() -> None:
    every_write = frozenset({"POST /a", "DELETE /a/{id}", "PATCH /a/{id}"})
    sent = {"POST /a": Sent("/a"), "DELETE /a/{id}": Sent("/a/1")}

    assert write_gaps(sent, every_write, {"PATCH /a/{id}": "no row to patch yet"}) == {}
    assert write_gaps(sent, every_write, {}) == {
        "Send each route a request from writes": ["PATCH /a/{id}"]
    }
    assert write_gaps(sent, every_write, {"POST /a": "why", "PATCH /a/{id}": "why"}) == {
        "Remove each route from NOT_WRITTEN_YET: writes sends it a request": ["POST /a"]
    }
    assert write_gaps(sent, every_write, {"PATCH /a/{id}": "why", "PUT /b": "why"}) == {
        "Remove each route from NOT_WRITTEN_YET: it is no write route": ["PUT /b"]
    }
    assert write_gaps({**sent, "PUT /b": Sent("/b")}, every_write, {"PATCH /a/{id}": "why"}) == {
        "Send nothing to each from writes: openapi.json has no write route for it": ["PUT /b"]
    }


@pytest.mark.parametrize(
    ("named", "listed"),
    [
        ("GROWS_WITH_ROWS", GROWS_WITH_ROWS),
        ("REPEATS_A_STATEMENT", REPEATS_A_STATEMENT),
        ("WRITES_GROW_WITH_ROWS", WRITES_GROW_WITH_ROWS),
        ("WRITES_REPEAT_A_STATEMENT", WRITES_REPEAT_A_STATEMENT),
        ("NOT_WRITTEN_YET", NOT_WRITTEN_YET),
    ],
)
def test_each_entry_of_a_list_names_its_reason(named: str, listed: Mapping[str, str]) -> None:
    unreasoned = [entry for entry, reason in listed.items() if reason.strip() == ""]
    assert unreasoned == [], (
        f"{named} in tests/integration/filled.py gives {unreasoned} an empty reason. Write the "
        f"reason."
    )


def test_a_read_for_each_item_is_found_and_a_loader_reads_each_set_read_once(
    provisioned: Provisioned, monkeypatch: pytest.MonkeyPatch, count: Count
) -> None:
    (one, _), (page, _) = tenants(provisioned)
    monkeypatch.setenv(UNIT_OF_WORK_MODE_ENV, "evaluate")
    app = create_app()
    planted = {EACH_ALONE: each_task_alone, EACH_AT_ONCE: each_task_at_once}
    routes = {
        **planted,
        EACH_LOADED: each_task_loaded,
        READS_ONCE: reads_the_first_page,
        READS_TWICE: reads_the_first_page_twice,
        WRITES_WHILE_READING: writes_while_reading,
        WRITES_INSIDE_A_READ: writes_inside_a_read,
        CHECKS_A_SESSION: checks_a_session_then_reads,
    }
    for path, route in routes.items():
        app.add_api_route(path, route, methods=["GET"])
    paths = {path: Sent(path) for path in routes}

    at_one = reads_of(provisioned, one, monkeypatch, app, paths, count)
    past_a_page = reads_of(provisioned, page, monkeypatch, app, paths, count)

    assert sorted(grown(at_one, past_a_page)) == sorted(planted)
    assert sorted(repeated(at_one, past_a_page)) == sorted(planted)
    assert held_at_once(at_one, past_a_page) == {WRITES_INSIDE_A_READ: 2}
    assert past_a_page[WRITES_WHILE_READING].most_held == HOLDS
    assert past_a_page[CHECKS_A_SESSION].connections == past_a_page[READS_ONCE].connections == 1
    assert past_a_page[EACH_LOADED] == at_one[EACH_LOADED]
    assert past_a_page[EACH_LOADED].connections == past_a_page[READS_ONCE].connections
    assert past_a_page[READS_TWICE] == past_a_page[READS_ONCE]
    assert past_a_page[EACH_ALONE].statements - at_one[EACH_ALONE].statements >= PAGE_MAX - 1


@dataclass(frozen=True)
class Overlap:
    """When a route reads, and when shared work that the lifespan started holds a connection."""

    route_started: asyncio.Event
    lifespan_holds: asyncio.Event
    route_done: asyncio.Event


async def holds(database: PostgresDatabase, holding: asyncio.Event, until: asyncio.Event) -> None:
    async with database.connection() as conn:
        _ = await conn.fetchval("SELECT 1")
        holding.set()
        await until.wait()


def with_lifespan_work_that_reads(app: FastAPI, overlap: Overlap) -> None:
    """Start a task in the lifespan of `app`. When a route starts, the task holds a connection in
    shared work until the route is done."""
    serves = app.router.lifespan_context
    shared = SharedWork[str, None]("held by the lifespan")

    async def reads(database: Any) -> None:
        assert isinstance(database, PostgresDatabase)
        await overlap.route_started.wait()
        await shared.joined(
            "held", lambda: holds(database, overlap.lifespan_holds, overlap.route_done)
        )

    @asynccontextmanager
    async def lifespan(started: FastAPI) -> AsyncGenerator[Any]:
        async with serves(started) as state, asyncio.TaskGroup() as group:
            work = group.create_task(reads(started.state.database))
            yield state
            _ = work.cancel()

    app.router.lifespan_context = lifespan


def while_others_hold(overlap: Overlap) -> Callable[..., Awaitable[int]]:
    """A route that reads while the lifespan's shared work holds a connection, and while shared
    work that its own work beside the request starts holds another."""
    shared = SharedWork[str, None]("held beside the request")

    async def route(request: Request, principal: PrincipalDep) -> int:
        database, tenant_id = tenant_of(request, principal)
        overlap.route_started.set()
        beside_holds, route_done = asyncio.Event(), asyncio.Event()
        held = beside(
            shared.joined("held", lambda: holds(database, beside_holds, route_done)),
            name="holds beside the request",
            within=5,
        )
        async with asyncio.timeout(5):
            _ = await asyncio.gather(overlap.lifespan_holds.wait(), beside_holds.wait())
        async with database.reading(tenant_id) as conn:
            tasks: int = await conn.fetchval("SELECT count(*) FROM tasks")
        route_done.set()
        overlap.route_done.set()
        await held
        return tasks

    return route


def test_work_that_serves_no_request_is_not_counted_as_the_request_s(
    provisioned: Provisioned, monkeypatch: pytest.MonkeyPatch, count: Count
) -> None:
    (one, _), _ = tenants(provisioned)
    overlap = Overlap(asyncio.Event(), asyncio.Event(), asyncio.Event())
    app = create_app()
    app.add_api_route(WHILE_OTHERS_HOLD, while_others_hold(overlap), methods=["GET"])
    with_lifespan_work_that_reads(app, overlap)
    read: list[Reads] = []
    with served(provisioned, one, monkeypatch, app) as client:
        for _ in range(2):
            count.clear()
            assert client.get(WHILE_OTHERS_HOLD).status_code == 200
            read.append(
                Reads(count.statements, count.connections, count.most_held, count.repeated())
            )

    assert overlap.lifespan_holds.is_set()
    assert read[0] == read[1]
    assert read[0].most_held == 1
