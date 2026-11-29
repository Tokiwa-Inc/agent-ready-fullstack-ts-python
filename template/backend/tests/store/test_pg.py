"""What `app.store.pg` decides before it reaches a server."""

import asyncio
import contextlib
import math
import socket
import time
from collections.abc import Generator
from typing import final

import asyncpg
import pytest

from app.store.budget import Draws
from app.store.pg import ConnectionLost, ConnectionRefused, Pool, PostgresDatabase
from app.store.timeouts import SMALLEST_BOUND, TIMEOUTS, Timeouts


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


async def test_a_dedicated_connection_waits_its_own_bound_and_not_the_wait_for_one_in_use() -> None:
    with a_server_that_never_answers() as port:
        database = a_database_on(port, Timeouts(acquire=SMALLEST_BOUND, connect=0.1))
        started = time.monotonic()

        with pytest.raises(ConnectionRefused, match="TimeoutError"):
            async with asyncio.timeout(TIMEOUTS.connect):
                await database.dedicated()

    assert time.monotonic() - started >= 0.1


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
    database = a_database_on(a_port_nothing_answers(), Timeouts(connect=0.1))

    with pytest.raises(ConnectionRefused, match="TimeoutError"):
        async with asyncio.timeout(TIMEOUTS.connect):
            await database.check()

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

    async def release(self, session: _Session) -> None:
        _ = session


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
        async with database.connection():
            pass

    assert lost.value.cause == "InternalClientError"
