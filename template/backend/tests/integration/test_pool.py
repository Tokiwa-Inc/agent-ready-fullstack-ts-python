"""The pool: it is sized from the connection budget, every wait on Postgres has a bound that
raises, a connection the server refuses or ends is a refusal of one unit of work, its
connections can be counted, it names who holds each one, and a unit of work that holds one
never waits for a second."""

import asyncio
import contextlib
import math
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Final
from uuid import uuid4

import pytest
from anyio import CancelScope

from app import log, units
from app.audit_events import acting_as
from app.deployment import DATABASE_URL_ENV, IDLE_IN_TRANSACTION_TIMEOUT_ENV, STATEMENT_TIMEOUT_ENV
from app.identity.shared import SENTINEL_TENANT
from app.jobs import kinds
from app.models.tasks import CreateTaskBody
from app.store import Checked, Connections
from app.store.budget import Draws, OverBudget
from app.store.conn import SCHEMA_ENV
from app.store.ddl import ACTING_GUCS, TENANT_GUC
from app.store.migrate import known_version
from app.store.pg import (
    AcquireTimedOut,
    ConnectionLost,
    ConnectionRefused,
    Pool,
    PostgresDatabase,
    SessionStateKept,
)
from app.store.timeouts import SMALLEST_BOUND, TIMEOUTS, milliseconds
from app.units import Need
from app.wiring import build
from tests.bounds import watched_bounds
from tests.clock import elapse
from tests.conftest import Logged
from tests.event_loop import Reported, hold_the_event_loop
from tests.integration.conftest import THE_SUITE, Provisioned, connect, end_session
from tests.pages import every_task

SHORT = 0.2
"""A time that a test lets pass, and then asserts as the least that was measured."""

AT_ONCE: Final = milliseconds(SMALLEST_BOUND)
"""A Postgres setting that a test makes on one session, just before the statement or the idle
time that it ends."""

TENANT = "acme"

Sized = Callable[[int], PostgresDatabase]


@pytest.fixture
async def sized(provisioned: Provisioned) -> AsyncIterator[Sized]:
    """Builds a pool of the connections a test passes, and closes every pool it built. Every
    connection opens with the pool."""
    opened: list[PostgresDatabase] = []

    def bounded(size: int) -> PostgresDatabase:
        database = PostgresDatabase(
            dsn=provisioned.app_dsn,
            schema=provisioned.schema,
            draws=Draws(instances=1, in_process={}, outside={}, pool=size),
            kinds=kinds,
            min_size=size,
            check_each_return=True,
        )
        opened.append(database)
        return database

    try:
        yield bounded
    finally:
        async with asyncio.TaskGroup() as group:
            for one in opened:
                _ = group.create_task(one.close())


@pytest.fixture
def one_connection(sized: Sized) -> PostgresDatabase:
    return sized(1)


def a_unit(route: str, *, reads_a_snapshot: bool = True) -> AbstractAsyncContextManager[units.Unit]:
    return units.unit(lambda: route, reads_a_snapshot=reads_a_snapshot)


def driver() -> Any:
    import asyncpg

    return asyncpg


async def test_a_statement_that_runs_too_long_is_cancelled_by_postgres(
    one_connection: PostgresDatabase,
) -> None:
    async with one_connection.lent() as conn:
        await conn.execute(f"SET statement_timeout = {AT_ONCE}")
        with pytest.raises(driver().QueryCanceledError, match="statement timeout"):
            await conn.execute("SELECT pg_sleep(60)")
        conn.terminate()


async def test_a_transaction_left_idle_is_ended_by_postgres_and_its_connection_replaced(
    one_connection: PostgresDatabase,
) -> None:
    ended = asyncio.Event()

    def gone(_conn: object) -> None:
        ended.set()

    with pytest.raises(ConnectionLost, match="InterfaceError"):
        async with one_connection.lent() as conn:
            conn.add_termination_listener(gone)
            await conn.transaction().start()
            await conn.execute(f"SET LOCAL idle_in_transaction_session_timeout = {AT_ONCE}")
            _ = await ended.wait()
            await conn.execute("SELECT 1")

    assert await one_connection.check() == Checked(known_version(), ())


async def test_a_transaction_ended_by_postgres_while_the_loop_was_busy_gives_its_slot_back(
    one_connection: PostgresDatabase, asyncio_reports: Reported
) -> None:
    begun = asyncio.Event()

    async def held() -> None:
        with pytest.raises(ConnectionLost):
            async with one_connection.lent() as conn, conn.transaction():
                await conn.execute(f"SET LOCAL idle_in_transaction_session_timeout = {AT_ONCE}")
                begun.set()
                await elapse(0.05)
                await conn.execute("SELECT 1")

    async def busy() -> None:
        await begun.wait()
        hold_the_event_loop(1)

    async with asyncio.TaskGroup() as group:
        _ = group.create_task(held())
        _ = group.create_task(busy())

    assert await one_connection.check() == Checked(known_version(), ())
    assert asyncio_reports.held_on_purpose() != []


async def test_a_request_that_finds_every_connection_in_use_waits_then_raises(
    one_connection: PostgresDatabase,
) -> None:
    timed: list[float] = []
    one_connection.time_waits(lambda seconds, _holder: timed.append(seconds))

    with watched_bounds() as bounds:
        async with one_connection.lent():
            started = time.monotonic()
            asking = asyncio.get_running_loop().create_task(one_connection.check())
            await elapse(SHORT)
            assert not asking.done()
            await bounds.run_out(TIMEOUTS.acquire)
            with pytest.raises(AcquireTimedOut, match="all 1 stayed in use"):
                _ = await asking
            waited = time.monotonic() - started

    [_, timed_out] = timed
    assert SHORT / 2 <= timed_out <= waited


async def test_a_connection_goes_back_under_the_bound_of_an_answer_not_of_a_wait_for_one(
    one_connection: PostgresDatabase,
) -> None:
    with watched_bounds() as bounds:
        async with one_connection.lent():
            bounds.at_once(TIMEOUTS.acquire)

    assert bounds.ran_out == []
    assert one_connection.connections().idle == 1


async def test_a_store_call_sets_the_tenant_and_who_acts_in_one_statement(
    one_connection: PostgresDatabase,
) -> None:
    sent: list[str] = []

    def logged(query: Any) -> None:
        sent.append(query.query)

    async with one_connection.lent() as conn:
        conn.add_query_logger(logged)
    store = one_connection.store("acme")
    with acting_as(THE_SUITE):
        _ = await store.list(None)
        sent.clear()
        _ = await store.list(None)

    local_sets = [q for q in sent if f"set_config('{TENANT_GUC}', " in q]
    assert len(sent) == 5, sent
    assert len(local_sets) == 1, sent
    assert all(f"set_config('{name}', " in local_sets[0] for name in ACTING_GUCS), local_sets[0]


async def test_the_pool_times_each_wait_that_ends_in_a_connection(
    one_connection: PostgresDatabase,
) -> None:
    timed: list[float] = []
    one_connection.time_waits(lambda seconds, _holder: timed.append(seconds))

    async with one_connection.lent():
        pass
    async with one_connection.lent():
        pass

    assert len(timed) == 2
    assert all(0 <= seconds < TIMEOUTS.acquire for seconds in timed)


async def test_a_connection_lent_out_is_counted_as_used_until_it_comes_back(
    provisioned: Provisioned, one_connection: PostgresDatabase
) -> None:
    async with one_connection.lent():
        lent = one_connection.connections()
    returned = one_connection.connections()

    assert lent == Connections(pool=provisioned.schema, used=1, idle=0, max_size=1)
    assert returned == Connections(pool=provisioned.schema, used=0, idle=1, max_size=1)


async def test_a_closed_pool_counts_no_connections(
    provisioned: Provisioned, one_connection: PostgresDatabase
) -> None:
    await one_connection.check()
    await one_connection.close()

    assert one_connection.connections() == Connections(
        pool=provisioned.schema, used=0, idle=0, max_size=1
    )


async def test_the_bounds_a_deployment_sets_are_the_ones_postgres_holds(
    provisioned: Provisioned, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(DATABASE_URL_ENV, provisioned.app_dsn)
    monkeypatch.setenv(SCHEMA_ENV, provisioned.schema)
    monkeypatch.setenv(STATEMENT_TIMEOUT_ENV, "6.5")
    monkeypatch.setenv(IDLE_IN_TRANSACTION_TIMEOUT_ENV, "12.5")
    database = build()
    assert isinstance(database, PostgresDatabase)
    await database.check()
    try:
        async with database.lent() as conn:
            statement = await conn.fetchval("SHOW statement_timeout")
            idle = await conn.fetchval("SHOW idle_in_transaction_session_timeout")
    finally:
        await database.close()

    assert (statement, idle) == ("6500ms", "12500ms")


async def server_allows(provisioned: Provisioned) -> tuple[int, int]:
    conn = await connect(provisioned.admin_dsn)
    try:
        rows = await conn.fetch(
            "SELECT name, setting::int FROM pg_settings WHERE name IN "
            "('max_connections', 'superuser_reserved_connections', 'reserved_connections')"
        )
    finally:
        await conn.close()
    settings = {row["name"]: row["setting"] for row in rows}
    return settings.pop("max_connections"), sum(settings.values())


async def test_the_pool_takes_what_remains_of_the_process_s_share_of_the_server(
    provisioned: Provisioned,
) -> None:
    most, reserved = await server_allows(provisioned)
    database = PostgresDatabase(
        check_each_return=True,
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=Draws(instances=2, in_process={"a feed": 3}, outside={"the release step": 1}),
        kinds=kinds,
    )
    try:
        await database.check()
        budget = database.budget()
        opened = database.connections()
    finally:
        await database.close()

    assert budget.pool == (most - reserved - 1) // 2 - 3
    assert opened.max_size == budget.pool


async def test_draws_the_server_cannot_hold_refuse_to_open(provisioned: Provisioned) -> None:
    most, _ = await server_allows(provisioned)
    database = PostgresDatabase(
        check_each_return=True,
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=Draws(instances=most, in_process={}, outside={}),
        kinds=kinds,
    )

    with pytest.raises(OverBudget, match=f"each of {most} processes"):
        await database.check()


async def _set_connection_limit(provisioned: Provisioned, limit: int) -> None:
    admin = await connect(provisioned.admin_dsn)
    try:
        await admin.execute(f'ALTER ROLE "{provisioned.app}" CONNECTION LIMIT {limit}')
    finally:
        await admin.close()


@asynccontextmanager
async def _connection_limit(provisioned: Provisioned, limit: int) -> AsyncGenerator[None]:
    """Sets `CONNECTION LIMIT` on `provisioned.app` and restores `-1` on exit."""
    await _set_connection_limit(provisioned, limit)
    try:
        yield
    finally:
        await _set_connection_limit(provisioned, -1)


async def test_a_connection_the_server_refuses_is_a_refusal_of_one_request(
    provisioned: Provisioned,
) -> None:
    database = PostgresDatabase(
        check_each_return=True,
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        kinds=kinds,
    )
    timed: list[float] = []
    async with _connection_limit(provisioned, 1):
        try:
            async with database.lent():
                database.time_waits(lambda seconds, _holder: timed.append(seconds))
                with pytest.raises(ConnectionRefused, match="TooManyConnectionsError") as refused:
                    await database.check()
                assert timed == []
            assert await database.check() == Checked(known_version(), ())
        finally:
            await database.close()

    assert refused.value.retry_after == math.ceil(TIMEOUTS.acquire)
    assert len(timed) == 1


async def _ended_after(admin_dsn: str, pid: int) -> None:
    await elapse(SHORT)
    await end_session(admin_dsn, pid)


KILLS = 3
"""More kills than the pool of one has slots, so a slot that one kill keeps fails the next."""


async def test_a_connection_ended_during_a_statement_is_lost_and_gives_its_slot_back(
    provisioned: Provisioned, one_connection: PostgresDatabase
) -> None:
    for _ in range(KILLS):
        with pytest.raises(ConnectionLost) as lost:
            async with one_connection.lent() as conn:
                pid = await conn.fetchval("SELECT pg_backend_pid()")
                ending = asyncio.get_running_loop().create_task(
                    _ended_after(provisioned.admin_dsn, pid)
                )
                try:
                    await conn.execute("SELECT pg_sleep(3)")
                finally:
                    await ending

        assert lost.value.retry_after == math.ceil(TIMEOUTS.acquire)

    assert await one_connection.check() == Checked(known_version(), ())


ENDINGS = 100
"""How many times a test ends the pooled session and asks for a connection again. Over a Unix
socket, about one in seven asks found the ended session before the driver read its end."""


async def test_a_pooled_session_that_postgres_ended_is_refused_or_replaced(
    provisioned: Provisioned, one_connection: PostgresDatabase
) -> None:
    """Any other error stops each loop of a worker. `docs/adr/template/0027`."""
    for _ in range(ENDINGS):
        async with one_connection.lent() as conn:
            pid = await conn.fetchval("SELECT pg_backend_pid()")
        await end_session(provisioned.admin_dsn, pid)
        with contextlib.suppress(ConnectionRefused, ConnectionLost):
            async with one_connection.lent() as conn:
                _ = await conn.fetchval("SELECT 1")

    assert await one_connection.check() == Checked(known_version(), ())


def _not_reset(lines: list[dict[str, Any]]) -> list[str]:
    return [line["cause"] for line in lines if line["message"] == "connection not reset"]


def _end_unread(admin_dsn: str, pid: int) -> None:
    """End the session `pid` while this event loop reads nothing, so its driver learns of the end
    only from what it sends next."""
    with ThreadPoolExecutor(max_workers=1) as elsewhere:
        elsewhere.submit(asyncio.run, end_session(admin_dsn, pid)).result()


async def test_a_session_ended_just_before_its_return_loses_no_work(
    provisioned: Provisioned, one_connection: PostgresDatabase, logged: Logged
) -> None:
    """Any error here stops each loop of a worker. `docs/adr/template/0027`."""
    log.configure(None)

    for _ in range(KILLS):
        async with one_connection.lent() as conn:
            pid = await conn.fetchval("SELECT pg_backend_pid()")
            _end_unread(provisioned.admin_dsn, pid)

    assert await one_connection.check() == Checked(known_version(), ())
    assert len(_not_reset(logged())) == KILLS


async def test_a_session_whose_end_the_driver_reads_during_its_return_loses_no_work(
    provisioned: Provisioned, sized: Sized, monkeypatch: pytest.MonkeyPatch, logged: Logged
) -> None:
    log.configure(None)

    async def ended_first(conn: Any) -> None:
        await end_session(provisioned.admin_dsn, conn.get_server_pid())
        while not conn.is_closed():
            await elapse(0.01)
        _ = await conn.fetchval("SELECT 1")

    monkeypatch.setattr("app.store.pg._refuse_session_state", ended_first)
    database = sized(1)

    async with database.lent() as conn:
        _ = await conn.fetchval("SELECT 1")

    assert _not_reset(logged()) == ["InterfaceError"]


def _held_in_the_step_after_the_next(seconds: float) -> None:
    """Hold the event loop for `seconds` in the step after the next one: the step after the pool
    starts to reset a connection that comes back."""
    loop = asyncio.get_running_loop()
    _ = loop.call_soon(loop.call_soon, hold_the_event_loop, seconds)


async def test_a_connection_the_pool_cannot_reset_in_time_is_replaced_and_the_unit_stands(
    one_connection: PostgresDatabase, asyncio_reports: Reported, logged: Logged
) -> None:
    log.configure(None)

    async with one_connection.lent() as conn:
        await conn.execute("SELECT 1")
        _held_in_the_step_after_the_next(TIMEOUTS.answer + SHORT)

    assert _not_reset(logged()) == ["TimeoutError"]
    assert await one_connection.check() == Checked(known_version(), ())
    assert asyncio_reports.held_on_purpose() != []


async def test_a_transaction_whose_connection_ends_between_statements_writes_nothing(
    provisioned: Provisioned, one_connection: PostgresDatabase
) -> None:
    for _ in range(KILLS):
        with acting_as(THE_SUITE), pytest.raises(ConnectionLost):
            async with one_connection.scoped(SENTINEL_TENANT) as conn:
                await conn.execute(
                    "INSERT INTO tasks (id, tenant_id, title) VALUES ($1, $2, 'lost')",
                    uuid4(),
                    SENTINEL_TENANT,
                )
                await end_session(
                    provisioned.admin_dsn, await conn.fetchval("SELECT pg_backend_pid()")
                )
                await elapse(SHORT)
                await conn.execute("SELECT 1")

    assert await every_task(one_connection.store(SENTINEL_TENANT)) == []


async def test_as_many_units_as_the_pool_lends_each_read_then_write_and_none_waits_for_a_second(
    sized: Sized,
) -> None:
    """The pool locking that a unit of work prevents. Each unit reads its snapshot, and every
    unit holds a connection at once. Then each writes through a store call. Before a unit held
    one connection, the write took a second, and each unit waited for it until `AcquireTimedOut`.
    """
    at_once = 3
    database = sized(at_once)
    each_read = asyncio.Barrier(at_once)

    async def reads_then_writes(n: int) -> None:
        async with a_unit("GET /screenshot"):
            async with database.reading(TENANT) as conn:
                _ = await conn.fetchval("SELECT count(*) FROM tasks")
            _ = await each_read.wait()
            with acting_as(THE_SUITE):
                _ = await database.store(TENANT).create(CreateTaskBody(title=f"task {n}"))

    async with asyncio.TaskGroup() as group:
        for n in range(at_once):
            _ = group.create_task(reads_then_writes(n))

    async with database.reading(TENANT) as conn:
        assert await conn.fetchval("SELECT count(*) FROM tasks") == at_once


async def test_units_that_wait_between_two_blocks_share_one_connection_and_none_times_out(
    sized: Sized,
) -> None:
    at_once = 3
    database = sized(1)
    each_read = asyncio.Barrier(at_once)

    async def reads_waits_then_writes(n: int) -> None:
        async with a_unit("job screenshot", reads_a_snapshot=False):
            async with database.reading(TENANT) as conn:
                _ = await conn.fetchval("SELECT count(*) FROM tasks")
            _ = await each_read.wait()
            with acting_as(THE_SUITE):
                _ = await database.store(TENANT).create(CreateTaskBody(title=f"task {n}"))

    async with asyncio.TaskGroup() as group:
        for n in range(at_once):
            _ = group.create_task(reads_waits_then_writes(n))

    async with database.reading(TENANT) as conn:
        assert await conn.fetchval("SELECT count(*) FROM tasks") == at_once


async def test_a_wait_that_finds_no_connection_names_each_holder_of_the_pool(
    sized: Sized, logged: Logged
) -> None:
    log.configure(None)
    database = sized(1)
    holding, done = asyncio.Event(), asyncio.Event()

    async def holds() -> None:
        async with a_unit("GET /holds"), database.reading(TENANT) as conn:
            _ = await conn.fetchval("SELECT 1")
            holding.set()
            _ = await done.wait()

    async with asyncio.TaskGroup() as group:
        _ = group.create_task(holds())
        _ = await holding.wait()
        await elapse(SHORT)
        with watched_bounds() as bounds, pytest.raises(AcquireTimedOut):
            bounds.at_once(TIMEOUTS.acquire)
            _ = await database.check()
        done.set()

    [timed_out] = [one for one in logged() if one["message"] == "acquire timed out"]
    [holder] = timed_out["holders"]
    assert holder["route"] == "GET /holds"
    assert holder["code.function.name"].endswith("<locals>.holds")
    assert holder["held_ms"] >= SHORT * 1000 / 2
    assert holder["idle_ms"] is None
    assert (timed_out["pool"], timed_out["releasing"], timed_out["opening"]) == (
        database.schema,
        0,
        0,
    )


async def test_a_connection_held_past_its_bound_is_named_while_it_is_held(
    sized: Sized, logged: Logged
) -> None:
    log.configure(None)
    database = sized(1)
    used: list[float] = []
    database.time_uses(lambda seconds, _holder: used.append(seconds))

    with watched_bounds() as bounds:
        async with a_unit("GET /holds"):
            for _ in range(2):
                async with database.lent() as conn:
                    _ = await conn.fetchval("SELECT 1")
            await elapse(SHORT * 2)
            await bounds.run_out(TIMEOUTS.held)
            named = [one for one in logged() if one["message"] == "connection held"]

    [held] = named
    assert (held["route"], held["pool"]) == ("GET /holds", database.schema)
    assert held["held_ms"] >= SHORT * 1000
    assert held["idle_ms"] is not None
    [use] = used
    assert use >= SHORT * 2


async def test_the_pool_opens_within_its_budget_and_can_drain_to_zero(
    provisioned: Provisioned,
) -> None:
    pool = Pool(
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        min_size=3,
        timeouts=TIMEOUTS,
    )
    try:
        opened = await pool.opened()
        assert opened.get_size() == 2
        assert opened.get_min_size() == 0
    finally:
        await pool.close()


async def test_a_unit_that_asks_one_pool_for_a_second_connection_is_refused(
    provisioned: Provisioned,
) -> None:
    pool = Pool(
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        min_size=1,
        timeouts=TIMEOUTS,
    )
    try:
        async with (
            a_unit("GET /twice"),
            units.block("one", pool, Need("bare"), enforced=True) as conn,
        ):
            _ = await conn.fetchval("SELECT 1")
            with pytest.raises(RuntimeError, match="more than 1 connection"):
                async with units.block("two", pool, Need("bare"), enforced=True):
                    pass
    finally:
        await pool.close()


async def test_a_terminated_database_closes_connections_and_refuses_new_work(
    provisioned: Provisioned, logged: Logged
) -> None:
    log.configure(None)
    database = PostgresDatabase(
        check_each_return=True,
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        kinds=kinds,
    )
    with watched_bounds() as bounds:
        async with a_unit("GET /holds"), database.lent() as conn:
            _ = await conn.fetchval("SELECT 1")
            database.terminate()
        assert bounds.end(TIMEOUTS.held) == 0

    assert [one for one in logged() if one["message"] == "connection held"] == []
    with pytest.raises(RuntimeError, match="terminated"):
        _ = await database.check()


@pytest.mark.parametrize(
    ("statement", "kept"),
    [
        ("SET work_mem = '64MB'", "setting work_mem"),
        (f"SELECT set_config('{TENANT_GUC}', 'acme', false)", f"setting {TENANT_GUC}"),
        ("LISTEN wakes", "LISTEN wakes"),
        ("SELECT pg_advisory_lock(42)", "advisory lock 1"),
        ("DECLARE kept CURSOR WITH HOLD FOR SELECT 1", "cursor kept"),
        ("PREPARE twice AS SELECT 1", "prepared statement twice"),
    ],
)
async def test_a_unit_that_leaves_session_state_on_its_connection_fails(
    one_connection: PostgresDatabase, statement: str, kept: str
) -> None:
    with pytest.raises(SessionStateKept, match=kept):
        async with one_connection.lent() as conn:
            await conn.execute(statement)

    async with one_connection.lent() as conn:
        assert await conn.fetchval("SELECT 1") == 1


async def test_a_session_setting_left_at_the_value_reset_gives_is_no_state(
    one_connection: PostgresDatabase,
) -> None:
    async with one_connection.lent() as conn:
        await conn.execute("SELECT set_config('work_mem', current_setting('work_mem'), false)")

    async with one_connection.lent() as conn:
        assert await conn.fetchval("SELECT 1") == 1


async def test_a_unit_that_leaves_another_role_on_its_connection_fails(
    provisioned: Provisioned,
) -> None:
    database = PostgresDatabase(
        dsn=provisioned.admin_dsn,
        schema=provisioned.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=1),
        kinds=kinds,
        check_each_return=True,
    )
    try:
        with pytest.raises(SessionStateKept, match=f"role {provisioned.app}"):
            async with database.lent() as conn:
                await conn.execute(f'SET ROLE "{provisioned.app}"')
    finally:
        await database.close()


async def test_a_unit_gives_its_connection_back_sending_nothing(provisioned: Provisioned) -> None:
    database = PostgresDatabase(
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=1),
        kinds=kinds,
        min_size=1,
    )
    sent: list[str] = []

    def logged(query: Any) -> None:
        sent.append(query.query)

    try:
        async with database.lent() as conn:
            conn.add_query_logger(logged)
        with acting_as(THE_SUITE):
            _ = await database.store(TENANT).list(None)
        async with database.lent() as conn:
            conn.remove_query_logger(logged)
    finally:
        await database.close()

    assert len(sent) == 4, sent
    assert sent[0].startswith("BEGIN"), sent
    assert sent[1].startswith("SELECT set_config("), sent
    assert sent[3] == "COMMIT;", sent


async def test_the_pool_names_who_held_each_connection(one_connection: PostgresDatabase) -> None:
    held: list[str] = []
    one_connection.time_uses(lambda _seconds, holder: held.append(holder))

    async with a_unit("GET /tasks"):
        with acting_as(THE_SUITE):
            _ = await one_connection.store(TENANT).list(None)
    with units.in_a_loop("sweep"):
        async with one_connection.unscoped():
            pass
    async with one_connection.lent():
        pass

    assert held == ["GET /tasks", "loop sweep", units.UNNAMED]


async def test_each_connection_names_its_process_to_postgres(provisioned: Provisioned) -> None:
    database = PostgresDatabase(
        check_each_return=True,
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=1),
        kinds=kinds,
        application_name="app worker",
    )
    try:
        async with database.lent() as conn:
            assert await conn.fetchval("SHOW application_name") == "app worker"
    finally:
        await database.close()


async def test_each_query_of_a_block_reaches_postgres_commented_with_its_holder(
    provisioned: Provisioned,
) -> None:
    database = PostgresDatabase(
        dsn=provisioned.app_dsn,
        schema=provisioned.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=1),
        kinds=kinds,
        min_size=1,
        application_name="app web",
        check_each_return=True,
    )
    sent: list[str] = []

    def logged(query: Any) -> None:
        sent.append(query.query)

    try:
        async with database.lent() as conn:
            conn.add_query_logger(logged)
        async with a_unit("GET /tasks", reads_a_snapshot=False):
            with acting_as(THE_SUITE):
                _ = await database.store(TENANT).list(None)
        async with database.lent() as conn:
            conn.remove_query_logger(logged)
    finally:
        await database.close()

    comment = "/*application='app%20web',route='GET%20%2Ftasks'*/"
    queries = [query for query in sent if query.endswith(comment)]
    bookkeeping = [query for query in sent if not query.endswith(comment)]
    assert len(queries) == 1, sent
    assert all(
        query.startswith(("BEGIN", "SELECT set_config(", "COMMIT", "SELECT array_remove("))
        for query in bookkeeping
    ), sent


@asynccontextmanager
async def a_savepoint(database: PostgresDatabase) -> AsyncGenerator[Any]:
    async with database.scoped(TENANT) as conn, conn.transaction():
        yield conn


@asynccontextmanager
async def a_request_snapshot(database: PostgresDatabase) -> AsyncGenerator[Any]:
    async with a_unit("GET /events"), database.reading(TENANT) as conn:
        yield conn


async def left_during_a_statement(block: AbstractAsyncContextManager[Any]) -> bool:
    """Whether a cancel scope that is cancelled while a statement of `block` waits for its answer
    catches the cancel, as Starlette cancels the stream of a client that leaves."""
    with CancelScope() as leaving:
        async with block as conn:
            _ = asyncio.get_running_loop().call_soon(leaving.cancel)
            await conn.fetchval("SELECT 1")
    return leaving.cancelled_caught


BLOCKS: dict[str, Callable[[PostgresDatabase], AbstractAsyncContextManager[Any]]] = {
    "write": lambda database: database.scoped(TENANT),
    "read": lambda database: database.reading(TENANT),
    "unscoped": lambda database: database.unscoped(),
    "savepoint": a_savepoint,
    "request_snapshot": a_request_snapshot,
}


@pytest.mark.parametrize("block", BLOCKS.values(), ids=BLOCKS)
async def test_a_cancelled_block_ends_its_transaction_before_its_connection_goes_back(
    one_connection: PostgresDatabase,
    block: Callable[[PostgresDatabase], AbstractAsyncContextManager[Any]],
) -> None:
    left = await left_during_a_statement(block(one_connection))

    assert (left, one_connection.connections().used) == (True, 0)
