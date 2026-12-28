"""Transaction pooling conformance suite against PgBouncer."""

import asyncio
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient

from app.audit_events import acting_as
from app.identity.shared import Actor
from app.main import create_app
from app.models.tasks import CreateTaskBody
from app.store import Checked
from app.store.budget import Draws
from app.store.ddl import ACTING_GUCS, TENANT_GUC
from app.store.jobs import Leases
from app.store.migrate import known_version
from app.store.pg import (
    ConnectionRefused,
    ListenRequiresDirectConnection,
    PostgresDatabase,
)
from app.store.pg_jobs import JobClaims
from app.store.timeouts import Timeouts
from tests.integration.conftest import TEST_PASSWORD
from tests.pages import every_event
from tests.pooling.conftest import PooledEnv

SUITE_ACTOR = Actor(issuer="pooling-test", subject="runner", name="Pooling suite")
TENANTS = ("acme", "globex", "initech", "umbrella")


async def _open_txs(conns: list[Any]) -> list[Any]:
    txs: list[Any] = []
    for conn in conns:
        tx = conn.transaction()
        await tx.start()
        _ = await conn.fetchval("SELECT 1")
        txs.append(tx)
    return txs


async def _rollback_txs(txs: list[Any]) -> None:
    for tx in reversed(txs):
        await tx.rollback()


async def test_negative_control_prepared_statements_fail_under_pgbouncer(
    pooled_env: PooledEnv,
) -> None:
    client = await asyncpg.connect(dsn=pooled_env.pooled_app_dsn, statement_cache_size=100)
    warm = [
        await asyncpg.connect(dsn=pooled_env.pooled_app_dsn, statement_cache_size=0)
        for _ in range(4)
    ]
    try:
        async with client.transaction():
            _ = await client.fetchval("SELECT $1::int", 1)
        with pytest.raises(asyncpg.InvalidSQLStatementNameError):
            for start in range(4):
                txs = await _open_txs([warm[start], warm[(start + 1) % 4], warm[(start + 2) % 4]])
                try:
                    async with client.transaction():
                        _ = await client.fetchval("SELECT $1::int", 1)
                finally:
                    await _rollback_txs(txs)
    finally:
        for conn in warm:
            await conn.close()
        await client.close()


async def test_negative_control_startup_server_settings_rejected_by_pgbouncer(
    pooled_env: PooledEnv,
) -> None:
    with pytest.raises(asyncpg.PostgresError, match="unsupported startup parameter"):
        conn = await asyncpg.connect(
            dsn=pooled_env.pooled_app_dsn,
            statement_cache_size=0,
            server_settings={
                "search_path": pooled_env.schema,
                "statement_timeout": "5000",
                "idle_in_transaction_session_timeout": "10000",
            },
        )
        await conn.close()


async def _assert_tenant_jobs(
    pooled_database: PostgresDatabase, tenant: str, expected_ids: set[str]
) -> None:
    async with pooled_database.reading(tenant) as conn:
        rows = await conn.fetch("SELECT id, tenant_id FROM jobs")
        assert {str(row["id"]) for row in rows} == expected_ids
        assert {str(row["tenant_id"]) for row in rows} == {tenant}
    events = await every_event(pooled_database.audit_events(tenant))
    assert [event.resource_type for event in events] == ["tasks"] * 3


async def _assert_unscoped_session_clean(pooled_database: PostgresDatabase, schema: str) -> None:
    async with pooled_database.lent() as conn, conn.transaction():
        for name in (TENANT_GUC, *ACTING_GUCS):
            value = await conn.fetchval("SELECT nullif(current_setting($1, true), '')", name)
            assert value is None
        assert await conn.fetchval(f'SELECT count(*) FROM "{schema}".jobs') == 0


async def test_concurrent_multiplexed_store_operations_keep_tenants_isolated(
    pooled_env: PooledEnv,
    pooled_database: PostgresDatabase,
) -> None:
    pids: set[int] = set()
    users: set[str] = set()
    created_by_tenant: dict[str, set[str]] = {tenant: set() for tenant in TENANTS}

    async def run_one(idx: int) -> None:
        tenant = TENANTS[idx % len(TENANTS)]
        with acting_as(SUITE_ACTOR):
            job = await pooled_database.jobs(tenant).ask("work", {"task": idx})
            _ = await pooled_database.store(tenant).create(CreateTaskBody(title=f"task {idx}"))
        created_by_tenant[tenant].add(job.id)
        async with pooled_database.reading(tenant) as conn:
            info = await conn.fetchrow("SELECT pg_backend_pid() AS pid, current_user AS role")
            assert info is not None
            pids.add(int(info["pid"]))
            users.add(str(info["role"]))
            rows = await conn.fetch("SELECT id, tenant_id FROM jobs")
            assert rows and all(row["tenant_id"] == tenant for row in rows)

    async with asyncio.TaskGroup() as group:
        for idx in range(12):
            _ = group.create_task(run_one(idx))

    assert 1 <= len(pids) <= 4
    assert users == {pooled_env.app_role}
    for tenant in TENANTS:
        await _assert_tenant_jobs(pooled_database, tenant, created_by_tenant[tenant])
    await _assert_unscoped_session_clean(pooled_database, pooled_env.schema)


async def test_unscoped_checks_and_job_claims_run_cleanly_behind_pgbouncer(
    pooled_database: PostgresDatabase,
) -> None:
    assert await pooled_database.check() == Checked(known_version(), ())
    assert await pooled_database.schema_version() == known_version()

    claims = JobClaims(pooled_database, Leases(lease=30.0))
    with acting_as(SUITE_ACTOR):
        job = await pooled_database.jobs("acme").ask("work", {"payload": "ok"})
    assert job.state == "pending"

    assert await claims.next_claim_within(["work"]) is not None
    claim = await claims.claim(["work"])
    assert claim is not None
    assert await claims.renew(claim) > 0
    await claims.returned(claim)
    reclaimed = await claims.claim(["work"])
    assert reclaimed is not None and reclaimed.id == job.id


async def test_per_transaction_search_path_and_timeouts_apply_without_startup_params(
    pooled_env: PooledEnv,
) -> None:
    db = PostgresDatabase(
        dsn=pooled_env.pooled_app_dsn,
        schema=pooled_env.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=4),
        kinds=lambda _: {},
        timeouts=Timeouts(statement=7.0, idle_in_transaction=11.0),
        pooling="transaction",
        listen_dsn=pooled_env.direct_app_dsn,
    )
    try:
        async with db.unscoped() as conn:
            assert await conn.fetchval("SELECT current_schema()") == pooled_env.schema
            assert await conn.fetchval("SHOW search_path") == pooled_env.schema
            assert await conn.fetchval("SHOW statement_timeout") == "7s"
            assert await conn.fetchval("SHOW idle_in_transaction_session_timeout") == "11s"

        async with db.scoped("acme") as conn:
            assert await conn.fetchval("SELECT current_schema()") == pooled_env.schema
            with pytest.raises(asyncpg.QueryCanceledError, match="statement timeout"):
                await conn.execute("SELECT pg_sleep(60)")

        async with db.lent() as conn, conn.transaction():
            assert await conn.fetchval("SHOW statement_timeout") != "7s"
            assert await conn.fetchval("SHOW idle_in_transaction_session_timeout") != "11s"
            await conn.execute("SET LOCAL search_path TO public")
            assert await conn.fetchval("SELECT current_schema()") == "public"

        async with db.unscoped() as conn:
            assert await conn.fetchval("SELECT current_schema()") == pooled_env.schema
    finally:
        await db.close()


async def test_listen_without_direct_dsn_is_refused(pooled_env: PooledEnv) -> None:
    no_listen_db = PostgresDatabase(
        dsn=pooled_env.pooled_app_dsn,
        schema=pooled_env.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        kinds=lambda _: {},
        pooling="transaction",
    )
    try:
        with pytest.raises(ListenRequiresDirectConnection):
            await JobClaims(no_listen_db, Leases(lease=30.0)).listen(lambda: None)
    finally:
        await no_listen_db.close()


async def test_direct_listen_wakes_on_job_enqueued_through_pgbouncer(
    pooled_database: PostgresDatabase,
) -> None:
    woken = 0
    ready = asyncio.Event()
    notified = asyncio.Event()

    def on_wake() -> None:
        nonlocal woken
        woken += 1
        if woken == 1:
            ready.set()
        else:
            notified.set()

    claims = JobClaims(pooled_database, Leases(lease=30.0))
    async with asyncio.TaskGroup() as group:
        listener = group.create_task(claims.listen(on_wake))
        await asyncio.wait_for(ready.wait(), timeout=5.0)
        with acting_as(SUITE_ACTOR):
            _ = await pooled_database.jobs("acme").ask("work", {})
        await asyncio.wait_for(notified.wait(), timeout=5.0)
        listener.cancel()
    assert woken >= 2


async def test_password_and_listen_password_callbacks_are_invoked_separately(
    pooled_env: PooledEnv,
) -> None:
    pool_calls = 0
    listen_calls = 0

    async def pool_password() -> str:
        nonlocal pool_calls
        pool_calls += 1
        return TEST_PASSWORD

    def listen_password() -> str:
        nonlocal listen_calls
        listen_calls += 1
        return TEST_PASSWORD

    db = PostgresDatabase(
        dsn=pooled_env.pooled_app_dsn_no_password,
        schema=pooled_env.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        kinds=lambda _: {},
        pooling="transaction",
        listen_dsn=pooled_env.direct_app_dsn_no_password,
        password=pool_password,
        listen_password=listen_password,
    )
    try:
        assert await db.check() == Checked(known_version(), ())
        conn = await db.listen_connection()
        try:
            assert await conn.fetchval("SELECT 1") == 1
        finally:
            await conn.close()
        assert pool_calls >= 1
        assert listen_calls == 1
    finally:
        await db.close()


async def test_wrong_password_callback_is_refused(pooled_env: PooledEnv) -> None:
    calls = 0

    def wrong_password() -> str:
        nonlocal calls
        calls += 1
        return "wrong-password"

    bad_db = PostgresDatabase(
        dsn=pooled_env.pooled_app_dsn_no_password,
        schema=pooled_env.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=2),
        kinds=lambda _: {},
        pooling="transaction",
        password=wrong_password,
    )
    try:
        with pytest.raises(ConnectionRefused) as raised:
            _ = await bad_db.check()
        assert calls >= 1
        assert isinstance(
            raised.value.__cause__,
            (asyncpg.InvalidPasswordError, asyncpg.ProtocolViolationError),
        )
    finally:
        await bad_db.close()


def test_fastapi_ready_serves_through_pgbouncer(pooled_app_env: None) -> None:
    _ = pooled_app_env
    app = create_app()
    with TestClient(app) as client:
        response = client.get("/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ready"}
        assert app.state.database.pooling == "transaction"
        assert app.state.database.budget().limits is None
        assert app.state.database.budget().pool == 6
