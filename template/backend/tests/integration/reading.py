"""How the tests of what each route reads fill a tenant, serve the app, and count what each
request does on its pooled connections. `tests/integration/test_routes_read_pages.py` and
`tests/integration/test_routes_read_a_fixed_count.py` send each route a request with it, and
`tests/integration/test_attempts_read_a_fixed_count.py` runs each attempt of a job with it."""

import asyncio
import re
import traceback
from collections.abc import AsyncGenerator, Generator, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.types import ASGIApp, Receive, Scope, Send

from app import waits
from app.deps import admitted, resolved_principal
from app.identity.shared import Principal
from app.models.shared import PAGE_MAX
from app.store.ddl import TENANT_GUC, TENANT_TABLES, VERSIONS_TABLE
from app.store.pg import Pool, PostgresDatabase
from app.units import Holder
from tests.integration.conftest import ONE_PROCESS, Provisioned
from tests.integration.filled import NOT_FILLED_YET, ROWS, filled, reader, writes
from tests.integration.sent import Sent
from tests.jobs_contract import with_contract_kinds

READ_ALONE: Final = frozenset({"/reads"})
"""GET routes the tests do not read."""

_SERVING: ContextVar[bool] = ContextVar("serving_a_request", default=False)
"""Whether the running task serves a request of `served`, or was started by one."""


def is_bookkeeping(query: str) -> bool:
    """Whether `query` is the statement that sets a transaction's scope, in either form, which
    `Count.asked` skips."""
    if query.startswith("SELECT set_config("):
        return f"set_config('{TENANT_GUC}', " in query
    return query.startswith("SET LOCAL ") and (
        f"SET LOCAL {TENANT_GUC} = " in query or "SET LOCAL search_path TO " in query
    )


@dataclass
class Count:
    """What the requests did on pooled connections since the last `clear`: the rows that each
    read returned, each statement, each connection taken, the most held at once, and the code
    that sent each statement that is not `BOOKKEEPING`, by its text."""

    fetched: list[int] = field(default_factory=list)
    statements: int = 0
    connections: int = 0
    held: int = 0
    most_held: int = 0
    asked: dict[str, list[str]] = field(default_factory=dict)

    def clear(self) -> None:
        self.fetched.clear()
        self.asked.clear()
        self.statements = self.connections = self.most_held = 0

    def sent(self, query: str) -> None:
        self.statements += 1
        if not is_bookkeeping(query):
            self.asked.setdefault(query, []).append(_sender())

    def repeated(self) -> dict[str, list[str]]:
        """Each statement text sent more than once, with the code that sent each."""
        return {query: senders for query, senders in self.asked.items() if len(senders) > 1}


_SENDS: Final = re.compile(r"/backend/(app|tests)/(?!store/|integration/reading\.py)")
"""The files of code that sends a statement: the app and its tests, but not the store, which
each statement passes through, and not this counter."""


def _sender() -> str:
    for frame in reversed(traceback.extract_stack()):
        if _SENDS.search(frame.filename) is not None:
            return f"{frame.filename.rsplit('/backend/', 1)[-1]}:{frame.lineno} {frame.name}"
    return "a turn of a loader"


class Counted:
    """A connection that adds each statement, and the rows that each read returns, to `count`."""

    def __init__(self, conn: Any, count: Count) -> None:
        self.conn: Any = conn
        self._conn: Any = conn
        self._count: Count = count

    async def fetch(self, query: str, *args: Any, **kwargs: Any) -> list[Any]:
        self._count.sent(query)
        rows: list[Any] = await self._conn.fetch(query, *args, **kwargs)
        self._count.fetched.append(len(rows))
        return rows

    async def fetchmany(self, query: str, *args: Any, **kwargs: Any) -> list[Any]:
        self._count.sent(query)
        rows: list[Any] = await self._conn.fetchmany(query, *args, **kwargs)
        self._count.fetched.append(len(rows))
        return rows

    async def fetchrow(self, query: str, *args: Any, **kwargs: Any) -> Any:
        self._count.sent(query)
        row = await self._conn.fetchrow(query, *args, **kwargs)
        self._count.fetched.append(0 if row is None else 1)
        return row

    async def fetchval(self, query: str, *args: Any, **kwargs: Any) -> Any:
        self._count.sent(query)
        self._count.fetched.append(1)
        return await self._conn.fetchval(query, *args, **kwargs)

    async def execute(self, query: str, *args: Any, **kwargs: Any) -> Any:
        self._count.sent(query)
        return await self._conn.execute(query, *args, **kwargs)

    async def executemany(self, query: str, *args: Any, **kwargs: Any) -> Any:
        self._count.sent(query)
        return await self._conn.executemany(query, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def counting(monkeypatch: pytest.MonkeyPatch) -> Count:
    """What each pooled connection that a request of `served` takes does from now on: its route,
    and the tasks and shared work it starts. A loop of the process, an attempt of a job and work
    beside the requests are not counted, even when they run during the request. A block inside
    `counted_here` is counted as a request is."""
    counted = Count()
    taken, given_back = Pool.taken, Pool.given_back

    async def counted_taken(self: Pool, holder: Holder) -> Any:
        conn = await taken(self, holder)
        if not _SERVING.get() or waits.started_beside():
            return conn
        counted.connections += 1
        counted.held += 1
        counted.most_held = max(counted.most_held, counted.held)
        return Counted(conn, counted)

    async def counted_given_back(self: Pool, conn: Any, holder: Holder) -> None:
        if isinstance(conn, Counted):
            counted.held -= 1
            conn = conn.conn
        await given_back(self, conn, holder)

    monkeypatch.setattr(Pool, "taken", counted_taken)
    monkeypatch.setattr(Pool, "given_back", counted_given_back)
    return counted


@contextmanager
def counted_here() -> Generator[None]:
    """Count what the block does on pooled connections as `counting` counts a request: one
    attempt of a job, for example."""
    serving = _SERVING.set(True)
    try:
        yield
    finally:
        _SERVING.reset(serving)


@asynccontextmanager
async def opened(where: Provisioned) -> AsyncGenerator[PostgresDatabase]:
    """A database on `where`, with the template's kinds of job and the contract's, closed after."""
    database = PostgresDatabase(
        check_each_return=True,
        dsn=where.app_dsn,
        schema=where.schema,
        draws=ONE_PROCESS,
        kinds=with_contract_kinds,
    )
    try:
        yield database
    finally:
        await database.close()


async def fill(
    where: Provisioned, tenant_id: str, rows: int
) -> tuple[dict[str, str], dict[str, int]]:
    """The path of each GET route that `filled` answers for `rows`, and the rows of `tenant_id`
    that each tenant table holds after it."""
    async with opened(where) as database:
        paths = await filled(database, tenant_id, rows)
        held: dict[str, int] = {}
        for table in (table for table in TENANT_TABLES if table != VERSIONS_TABLE):
            async with database.reading(tenant_id) as conn:
                held[table] = await conn.fetchval(f'SELECT count(*) FROM "{table}"')
        return paths, held


async def sent_to_writes(where: Provisioned, tenant_id: str) -> dict[str, Sent]:
    """What `writes` sends each write route in `tenant_id`, in its order."""
    async with opened(where) as database:
        return await writes(database, tenant_id)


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


def short_of(held: Mapping[str, int]) -> dict[str, int]:
    """Each table of `held` that holds no more than `PAGE_MAX + 1` rows, with its count: one page
    or less."""
    return {table: rows for table, rows in held.items() if rows <= PAGE_MAX + 1}


def read_by_get(app: FastAPI) -> frozenset[str]:
    """The template of each GET route in `openapi.json` that the tests read."""
    paths: dict[str, dict[str, Any]] = app.openapi()["paths"]
    return frozenset(path for path, methods in paths.items() if "get" in methods) - READ_ALONE


def write_routes(app: FastAPI) -> frozenset[str]:
    """Each route in `openapi.json` whose method is not GET or HEAD, as `METHOD /path`."""
    paths: dict[str, dict[str, Any]] = app.openapi()["paths"]
    return frozenset(
        f"{method.upper()} {path}"
        for path, methods in paths.items()
        for method in methods
        if method not in ("get", "head")
    )


@contextmanager
def served(
    where: Provisioned, tenant_id: str, monkeypatch: pytest.MonkeyPatch, app: FastAPI
) -> Generator[TestClient]:
    monkeypatch.setenv("DATABASE_URL", where.app_dsn)
    monkeypatch.setenv("DB_SCHEMA", where.schema)

    async def the_reader(request: Request) -> Principal:
        return admitted(request, reader(tenant_id))

    app.dependency_overrides[resolved_principal] = the_reader
    with TestClient(_Serving(app)) as client:
        yield client


class _Serving:
    """Marks each HTTP request, and each task it starts, as one that `counting` counts."""

    def __init__(self, app: ASGIApp) -> None:
        self._app: ASGIApp = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        serving = _SERVING.set(True)
        try:
            await self._app(scope, receive, send)
        finally:
            _SERVING.reset(serving)


def against_the_list[T](
    found: Mapping[str, T], listed: Mapping[str, str]
) -> tuple[dict[str, T], list[str]]:
    """Each route in `found` that `listed` does not name, with what was found, and each route
    that `listed` names and `found` does not."""
    return (
        {route: seen for route, seen in found.items() if route not in listed},
        sorted(set(listed) - set(found)),
    )
