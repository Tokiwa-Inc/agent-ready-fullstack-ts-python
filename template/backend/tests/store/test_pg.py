"""What `app.store.pg` decides before it reaches a server."""

import asyncio
import contextlib
import inspect
import math
import socket
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager
from typing import Any, Never, final

import asyncpg
import pytest

from app.store import Checked
from app.store.acting import acting, local_tenant_and_acting_sql, tenant_and_acting
from app.store.budget import Draws
from app.store.conn import (
    InvalidSettingName,
    application_name,
    local_search_path_sql,
    local_setting_sql,
    local_settings_sql,
    quote_literal,
    same_target,
)
from app.store.ddl import ACTING_GUCS, TENANT_GUC
from app.store.pg import (
    DEFAULT_IDLE_LIFETIME,
    ConnectionLost,
    ConnectionRefused,
    ListenRequiresDirectConnection,
    Pool,
    PostgresDatabase,
)
from app.store.timeouts import TIMEOUTS, Timeouts
from app.units import BlockInsideABlock, unit
from tests.bounds import watched_bounds
from tests.event_loop import Reported
from tests.integration.reading import is_bookkeeping


@pytest.mark.parametrize(
    "field", ["statement", "idle_in_transaction", "acquire", "connect", "held"]
)
def test_a_bound_postgres_would_read_as_none_is_refused(field: str) -> None:
    with pytest.raises(ValueError, match="under a millisecond"):
        Timeouts(**{field: 0})


def a_port_nothing_answers() -> int:
    with socket.socket() as unbound:
        unbound.bind(("127.0.0.1", 0))
        return unbound.getsockname()[1]


async def test_an_address_nothing_answers_is_refused_with_a_time_to_try_again() -> None:
    database = PostgresDatabase(
        dsn=f"postgresql://app@127.0.0.1:{a_port_nothing_answers()}/app",
        draws=Draws(instances=1, in_process={}, outside={}),
        kinds=lambda _: {},
    )

    with pytest.raises(ConnectionRefused, match="ConnectionRefusedError") as refused:
        await database.check()

    assert refused.value.retry_after == math.ceil(TIMEOUTS.acquire)
    assert refused.value.cause == "ConnectionRefusedError"


@contextlib.contextmanager
def a_server_that_never_answers() -> Generator[int]:
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        yield silent.getsockname()[1]


def a_database_on(port: int, timeouts: Timeouts) -> PostgresDatabase:
    return PostgresDatabase(
        dsn=f"postgresql://app@127.0.0.1:{port}/app",
        draws=Draws(instances=1, in_process={}, outside={}),
        kinds=lambda _: {},
        timeouts=timeouts,
    )


@pytest.mark.parametrize("ended_first", [False, True], ids=["cancel first", "disconnect first"])
async def test_cancelling_a_connection_accounts_for_its_authentication_failure(
    monkeypatch: pytest.MonkeyPatch, asyncio_reports: Reported, ended_first: bool
) -> None:
    connections: list[asyncio.Protocol] = []

    async def interrupted(
        protocol: Callable[[], asyncio.Protocol], _host: str, _port: int
    ) -> Never:
        connection = protocol()
        connections.append(connection)
        if ended_first:
            connection.connection_lost(None)
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio.get_running_loop(), "create_connection", interrupted)
    database = PostgresDatabase(
        dsn="postgresql://app@127.0.0.1/app?sslmode=disable",
        draws=Draws(instances=1, in_process={}, outside={}),
        kinds=lambda _: {},
    )
    with pytest.raises(asyncio.CancelledError):
        await database.dedicated()
    [opened] = connections
    if not ended_first:
        opened.connection_lost(None)
    asyncio_reports.check()


async def test_a_dedicated_connection_waits_its_own_bound_and_not_the_wait_for_one_in_use() -> None:
    with a_server_that_never_answers() as port, watched_bounds() as bounds:
        database = a_database_on(port, Timeouts(acquire=60.0, connect=7.0))
        bounds.at_once(7.0)

        with pytest.raises(ConnectionRefused, match="TimeoutError"):
            await database.dedicated()

    assert bounds.ran_out == [7.0]


@final
class _RoomyServer:
    async def fetch(self, *_: object) -> list[dict[str, object]]:
        return [{"name": "max_connections", "setting": 100}]

    async def close(self) -> None:
        pass


@final
class _HalfBuilt:
    """A pool whose first connections never finish opening."""

    def __init__(self) -> None:
        self.terminated = False

    def __await__(self) -> Generator[object, None, bool]:
        return asyncio.Event().wait().__await__()

    def terminate(self) -> None:
        self.terminated = True


async def test_a_pool_whose_first_connections_do_not_open_within_the_bound_is_refused_and_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def connected(**_: object) -> _RoomyServer:
        return _RoomyServer()

    half_built = _HalfBuilt()

    def created(**_: object) -> _HalfBuilt:
        return half_built

    monkeypatch.setattr(asyncpg, "connect", connected)
    monkeypatch.setattr(asyncpg, "create_pool", created)
    database = a_database_on(a_port_nothing_answers(), Timeouts(connect=7.0))

    with watched_bounds() as bounds, pytest.raises(ConnectionRefused, match="TimeoutError"):
        bounds.at_once(7.0)
        await database.check()

    assert bounds.ran_out == [7.0]
    assert half_built.terminated


@final
class _Session:
    """A pooled session whose driver answers `InternalClientError`, as on a session that Postgres
    ended before the driver read its end."""

    def __init__(self) -> None:
        self._con = self

    def is_closed(self) -> bool:
        return True

    def terminate(self) -> None:
        pass

    async def execute(self, *_: object) -> None:
        raise asyncpg.InternalClientError(
            "cannot switch to state 12; another operation (2) is in progress"
        )


@final
class _Lends:
    def __init__(self, session: _Session) -> None:
        self._session = session

    async def acquire(self, timeout: float) -> _Session:
        _ = timeout
        return self._session

    async def release(self, session: _Session, *, timeout: float) -> None:
        _ = session, timeout


def lending(monkeypatch: pytest.MonkeyPatch, session: _Session) -> PostgresDatabase:
    database = PostgresDatabase(
        dsn="postgresql://app@127.0.0.1:1/app",
        draws=Draws(instances=1, in_process={}, outside={}),
        kinds=lambda _: {},
    )

    async def opened(_pool: Pool) -> _Lends:
        return _Lends(session)

    monkeypatch.setattr(Pool, "opened", opened)
    return database


async def test_the_first_statement_on_a_session_that_ended_before_it_was_lent_is_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = lending(monkeypatch, _Session())

    with pytest.raises(ConnectionLost, match="InternalClientError") as lost:
        async with database.lent() as conn:
            await conn.execute("SELECT 1")

    assert lost.value.cause == "InternalClientError"


def test_quote_literal_escapes_quotes_and_rejects_nul() -> None:
    assert quote_literal("O'Reilly") == "'O''Reilly'"
    assert quote_literal("") == "''"
    with pytest.raises(ValueError, match="NUL"):
        quote_literal("bad\x00value")


def test_local_sql_helpers_quote_identifiers_and_validate_settings() -> None:
    assert local_search_path_sql() == 'SET LOCAL search_path TO "app"'
    assert local_search_path_sql("billing") == 'SET LOCAL search_path TO "billing"'
    assert local_setting_sql("statement_timeout", "5000") == "SET LOCAL statement_timeout = '5000'"
    assert local_setting_sql(TENANT_GUC, "ac'me") == "SET LOCAL app.tenant_id = 'ac''me'"


@pytest.mark.parametrize(
    "name",
    [
        "",
        "App.tenant",
        ".tenant",
        "app..tenant",
        "app.",
        "a.b.c",
        "1bad",
        "a" * 64,
        "app; DROP TABLE tasks",
    ],
)
def test_local_setting_sql_refuses_invalid_setting_names(name: str) -> None:
    with pytest.raises(InvalidSettingName):
        local_setting_sql(name, "value")


def test_same_target_normalizes_uri_parts() -> None:
    assert same_target(
        "postgres://u1@POOLER.internal/app",
        "postgresql://u2:pw@pooler.internal:5432/app?sslmode=require",
    )
    assert same_target(
        "postgres://u@/app?host=/var/run/postgresql",
        "postgresql://u2@/app?host=/var/run/postgresql",
    )
    assert not same_target("postgres://u@host:5432/app", "postgres://u@host:6432/app")
    assert not same_target("postgres://u@a.internal/app", "postgres://u@b.internal/app")
    assert not same_target("postgres://u@host:5432/app", "postgres://u@host:5432/other")


def test_local_tenant_and_acting_sql_builds_single_script() -> None:
    values = acting(None, "req'1", "trace-1")
    script = local_tenant_and_acting_sql(
        "ac'me",
        values,
        prefix=(local_search_path_sql("billing"),),
    )
    parts = script.split("; ")

    assert parts[0] == 'SET LOCAL search_path TO "billing"'
    assert parts[1] == f"SET LOCAL {TENANT_GUC} = 'ac''me'"
    assert parts[-2] == "SET LOCAL app.request_id = 'req''1'"
    assert len(parts) == 2 + len(ACTING_GUCS)

    with pytest.raises(ValueError):
        local_tenant_and_acting_sql("acme", ("only-one",))


@final
class _TxConn:
    def __init__(self, executed: list[str]) -> None:
        self._con: object = object()
        self._executed: list[str] = executed

    def is_closed(self) -> bool:
        return False

    def terminate(self) -> None:
        pass

    @asynccontextmanager
    async def transaction(self, **_: object) -> AsyncGenerator[None]:
        yield

    async def execute(self, sql: str, *_: object) -> None:
        self._executed.append(sql)


@final
class _FakePool:
    def __init__(
        self, executed: list[str], pool_calls: list[dict[str, Any]], **kwargs: Any
    ) -> None:
        pool_calls.append(kwargs)
        self._conn: _TxConn = _TxConn(executed)

    def __await__(self) -> Generator[None, None, "_FakePool"]:
        if False:
            yield
        return self

    async def acquire(self, timeout: float) -> _TxConn:
        _ = timeout
        return self._conn

    async def release(self, conn: _TxConn, *, timeout: float) -> None:
        _ = conn, timeout

    async def close(self) -> None:
        pass


def _fake_pool_env(
    monkeypatch: pytest.MonkeyPatch, executed: list[str], pool_calls: list[dict[str, Any]]
) -> None:
    async def fake_connect(**_: object) -> _RoomyServer:
        return _RoomyServer()

    async def fake_check(_conn: object, _schema: str) -> Checked:
        return Checked("0001", ())

    def fake_create_pool(**kwargs: Any) -> _FakePool:
        return _FakePool(executed, pool_calls, **kwargs)

    monkeypatch.setattr(asyncpg, "connect", fake_connect)
    monkeypatch.setattr(asyncpg, "create_pool", fake_create_pool)
    monkeypatch.setattr("app.store.pg.check", fake_check)


async def test_direct_pool_defaults_and_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    pool_calls: list[dict[str, Any]] = []
    executed: list[str] = []
    _fake_pool_env(monkeypatch, executed, pool_calls)
    direct = PostgresDatabase(
        dsn="postgresql://app@127.0.0.1:5432/app",
        draws=Draws(instances=1, in_process={}, outside={}, pool=6),
        kinds=lambda _: {},
    )

    assert DEFAULT_IDLE_LIFETIME == 60.0
    assert await direct.check() == Checked("0001", ())
    assert executed == []
    [direct_kwargs] = pool_calls
    assert "server_settings" in direct_kwargs
    assert "statement_cache_size" not in direct_kwargs
    assert "application_name" not in direct_kwargs["server_settings"]
    reset = direct_kwargs["reset"]
    assert await reset(object()) is None
    assert "password" not in direct_kwargs
    assert direct_kwargs["min_size"] == 0
    assert direct_kwargs["init_size"] == 0
    assert direct_kwargs["timeout"] == TIMEOUTS.connect
    assert direct_kwargs["max_inactive_connection_lifetime"] == DEFAULT_IDLE_LIFETIME
    await direct.close()


async def test_transaction_pool_kwargs_and_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    pool_calls: list[dict[str, Any]] = []
    executed: list[str] = []
    _fake_pool_env(monkeypatch, executed, pool_calls)

    def provider() -> str:
        return "secret"

    pooled = PostgresDatabase(
        dsn="postgresql://app@127.0.0.1:6432/app",
        draws=Draws(instances=1, in_process={}, outside={}, pool=6),
        kinds=lambda _: {},
        pooling="transaction",
        listen_dsn="postgresql://app@127.0.0.1:5432/app",
        password=provider,
    )

    assert await pooled.check() == Checked("0001", ())
    assert executed == [
        "SET LOCAL search_path TO \"app\"; SET LOCAL statement_timeout = '5000'; "
        "SET LOCAL idle_in_transaction_session_timeout = '10000'"
    ]
    [pooled_kwargs] = pool_calls
    assert "server_settings" not in pooled_kwargs
    assert pooled_kwargs["statement_cache_size"] == 0
    reset_fn = pooled_kwargs["reset"]
    assert inspect.iscoroutinefunction(reset_fn)
    assert await reset_fn(object()) is None
    assert pooled_kwargs["password"] is provider
    assert pooled_kwargs["min_size"] == 0
    assert pooled_kwargs["init_size"] == 0
    assert pooled_kwargs["timeout"] == TIMEOUTS.connect
    assert pooled_kwargs["max_inactive_connection_lifetime"] == DEFAULT_IDLE_LIFETIME
    await pooled.close()


async def test_nonzero_min_size_opens_as_init_size_with_zero_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool_calls: list[dict[str, Any]] = []
    executed: list[str] = []
    _fake_pool_env(monkeypatch, executed, pool_calls)
    direct = PostgresDatabase(
        dsn="postgresql://app@127.0.0.1:5432/app",
        draws=Draws(instances=1, in_process={}, outside={}, pool=6),
        min_size=2,
        kinds=lambda _: {},
    )

    assert await direct.check() == Checked("0001", ())
    [direct_kwargs] = pool_calls
    assert direct_kwargs["min_size"] == 0
    assert direct_kwargs["init_size"] == 2
    assert direct_kwargs["max_size"] == 6
    await direct.close()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_size": -1, "draws": Draws(instances=1, in_process={}, outside={}, pool=2)},
        {
            "pooling": "transaction",
            "draws": Draws(instances=1, in_process={}, outside={}, pool=None),
        },
        {
            "pooling": "transaction",
            "draws": Draws(instances=1, in_process={}, outside={}, pool=2),
            "listen_dsn": "   ",
        },
    ],
)
def test_validate_pool_config_refuses_invalid_arguments(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        PostgresDatabase(dsn="postgresql://app@127.0.0.1:6432/app", kinds=lambda _: {}, **kwargs)


def test_listen_password_requires_listen_dsn() -> None:
    with pytest.raises(ValueError, match="listen_password"):
        PostgresDatabase(
            dsn="postgresql://app@127.0.0.1:6432/app",
            draws=Draws(instances=1, in_process={}, outside={}, pool=2),
            kinds=lambda _: {},
            pooling="transaction",
            listen_password=lambda: "secret",
        )


@pytest.mark.parametrize(
    ("dsn", "listen_dsn"),
    [
        ("postgresql://app@127.0.0.1:6432/app", None),
        ("postgresql://app@127.0.0.1:6432/app", "postgresql://app@127.0.0.1:6432/app"),
        ("postgres://u1@pooler.internal/app", "postgresql://u2:pw@POOLER.INTERNAL:5432/app"),
    ],
)
async def test_listen_in_transaction_mode_requires_distinct_direct_dsn(
    dsn: str, listen_dsn: str | None
) -> None:
    database = PostgresDatabase(
        dsn=dsn,
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        kinds=lambda _: {},
        pooling="transaction",
        listen_dsn=listen_dsn,
    )

    with pytest.raises(ListenRequiresDirectConnection):
        await database.listen_connection()


async def test_listen_connection_uses_listen_password_not_pool_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    async def fake_connect(**kwargs: object) -> _RoomyServer:
        calls.append(dict(kwargs))
        return _RoomyServer()

    monkeypatch.setattr(asyncpg, "connect", fake_connect)
    pool_pw = lambda: "pool-token"
    listen_pw = lambda: "listen-token"
    database = PostgresDatabase(
        dsn="postgresql://app@pooler.internal:6432/app",
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        kinds=lambda _: {},
        pooling="transaction",
        listen_dsn="postgresql://app@direct.internal:5432/app",
        password=pool_pw,
        listen_password=listen_pw,
    )

    await database.listen_connection()
    await database.listen_connection()

    assert len(calls) == 2
    assert calls[0]["dsn"] == "postgresql://app@direct.internal:5432/app"
    assert calls[0]["password"] is listen_pw
    assert "server_settings" in calls[0]
    assert "statement_cache_size" not in calls[0]


async def test_listen_connection_with_listen_dsn_and_no_listen_password_omits_pool_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    async def fake_connect(**kwargs: object) -> _RoomyServer:
        calls.append(dict(kwargs))
        return _RoomyServer()

    monkeypatch.setattr(asyncpg, "connect", fake_connect)
    database = PostgresDatabase(
        dsn="postgresql://app@pooler.internal:6432/app",
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        kinds=lambda _: {},
        pooling="transaction",
        listen_dsn="postgresql://app@direct.internal:5432/app",
        password=lambda: "pool-token",
    )

    await database.listen_connection()

    assert len(calls) == 1
    assert calls[0]["dsn"] == "postgresql://app@direct.internal:5432/app"
    assert "password" not in calls[0]


@pytest.mark.parametrize("reads_a_snapshot", [False, True])
async def test_unscoped_cannot_nest_inside_scoped_or_reading(
    monkeypatch: pytest.MonkeyPatch, reads_a_snapshot: bool
) -> None:
    pool_calls: list[dict[str, Any]] = []
    executed: list[str] = []
    _fake_pool_env(monkeypatch, executed, pool_calls)
    db = PostgresDatabase(
        dsn="postgresql://app@127.0.0.1:6432/app",
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        kinds=lambda _: {},
        pooling="transaction",
    )
    try:
        async with unit(lambda: "GET /test", reads_a_snapshot=reads_a_snapshot):
            async with db.scoped("acme"):
                with pytest.raises(BlockInsideABlock):
                    async with db.unscoped():
                        pass
            async with db.reading("acme"):
                with pytest.raises(BlockInsideABlock):
                    async with db.unscoped(readonly=True):
                        pass
            async with db.unscoped():
                with pytest.raises(BlockInsideABlock):
                    async with db.scoped("acme"):
                        pass
    finally:
        await db.close()


def test_is_bookkeeping_matches_set_local_scope_and_prefix() -> None:
    assert is_bookkeeping(local_search_path_sql("app"))
    assert is_bookkeeping(local_settings_sql(tenant_and_acting("acme", acting(None, None, None))))
    assert not is_bookkeeping(local_settings_sql([("work_mem", "64MB")]))
    assert is_bookkeeping(local_tenant_and_acting_sql("acme", acting(None, None, None)))
    assert is_bookkeeping(
        "; ".join([local_search_path_sql("app"), local_setting_sql("statement_timeout", "5000")])
    )
    assert not is_bookkeeping("SELECT 1")
    assert not is_bookkeeping("SET LOCAL work_mem = '64MB'")


async def test_migrate_connect_forwards_password_callback(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.migrate import connect

    calls: list[dict[str, object]] = []

    async def fake_connect(**kwargs: object) -> _RoomyServer:
        calls.append(dict(kwargs))
        return _RoomyServer()

    monkeypatch.setattr(asyncpg, "connect", fake_connect)

    def cb() -> str:
        return "owner-token"

    await connect("postgresql://owner@127.0.0.1:5432/app")
    await connect("postgresql://owner@127.0.0.1:5432/app", password=cb)

    assert calls[0] == {"dsn": "postgresql://owner@127.0.0.1:5432/app"}
    assert calls[1] == {"dsn": "postgresql://owner@127.0.0.1:5432/app", "password": cb}


def test_local_settings_sql_sets_every_setting_in_one_statement() -> None:
    assert local_settings_sql([(TENANT_GUC, "ac'me"), ("app.request_id", "r1")]) == (
        "SELECT set_config('app.tenant_id', 'ac''me', true), set_config('app.request_id', 'r1', true)"
    )
    with pytest.raises(InvalidSettingName):
        local_settings_sql([("work_mem; RESET ALL", "1")])
    with pytest.raises(ValueError, match="at least one"):
        local_settings_sql([])


def test_a_pool_behind_a_pooler_cannot_check_each_return() -> None:
    with pytest.raises(ValueError, match="direct pooling"):
        PostgresDatabase(
            dsn="postgresql://app@127.0.0.1:6432/app",
            draws=Draws(instances=1, in_process={}, outside={}, pool=6),
            kinds=lambda _: {},
            pooling="transaction",
            listen_dsn="postgresql://app@127.0.0.1:5432/app",
            check_each_return=True,
        )


def test_each_process_names_itself_to_postgres_by_its_schema_and_kind() -> None:
    assert application_name(None, serves_requests=True) == "app web"
    assert application_name("billing", serves_requests=False) == "billing worker"
