"""Fixtures for testing transaction pooling behind PgBouncer."""

import asyncio
import os
from collections.abc import AsyncIterator, Generator, Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import pytest

from app.deployment import (
    DATABASE_URL_ENV,
    LISTEN_URL_ENV,
    POOL_SIZE_ENV,
    POOLING_ENV,
)
from app.models.jobs import JsonObject
from app.store.budget import Draws
from app.store.conn import SCHEMA_ENV, resolve_schema
from app.store.ddl import TENANT_TABLES
from app.store.jobs import Handler, Kinds
from app.store.pg import PostgresDatabase
from tests.integration.conftest import (
    TEST_PASSWORD,
    a_fresh_schema_name,
    as_role,
    connect,
    deprovision,
    provision,
)

TEST_DATABASE_URL = "TEST_DATABASE_URL"
TEST_PGBOUNCER_URL = "TEST_PGBOUNCER_URL"


def _required_url(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(
            f"{name} is unset, and this suite needs Postgres behind PgBouncer. Run `make pool-test`."
        )
    return value


def _without_password(dsn: str, role: str) -> str:
    parts = urlsplit(dsn)
    netloc = f"{role}@{parts.netloc.rpartition('@')[2]}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


@dataclass(frozen=True)
class PooledEnv:
    """One module-scoped provisioned schema and its direct vs PgBouncer DSNs."""

    admin_dsn: str
    pgbouncer_admin_dsn: str
    direct_app_dsn: str
    pooled_app_dsn: str
    direct_app_dsn_no_password: str
    pooled_app_dsn_no_password: str
    schema: str
    app_role: str


@pytest.fixture(scope="module")
def pooled_env() -> Iterator[PooledEnv]:
    admin_dsn = _required_url(TEST_DATABASE_URL)
    pgbouncer_dsn = _required_url(TEST_PGBOUNCER_URL)
    schema = resolve_schema(a_fresh_schema_name())
    provisioned = asyncio.run(provision(admin_dsn, schema))
    try:
        yield PooledEnv(
            admin_dsn=admin_dsn,
            pgbouncer_admin_dsn=pgbouncer_dsn,
            direct_app_dsn=provisioned.app_dsn,
            pooled_app_dsn=as_role(pgbouncer_dsn, provisioned.app, TEST_PASSWORD),
            direct_app_dsn_no_password=_without_password(admin_dsn, provisioned.app),
            pooled_app_dsn_no_password=_without_password(pgbouncer_dsn, provisioned.app),
            schema=provisioned.schema,
            app_role=provisioned.app,
        )
    finally:
        asyncio.run(deprovision(admin_dsn, schema))


@pytest.fixture(autouse=True)
async def clean_tables(pooled_env: PooledEnv) -> AsyncIterator[None]:
    conn = await connect(pooled_env.admin_dsn)
    tables = ", ".join(
        f'"{pooled_env.schema}"."{table}"' for table in (*TENANT_TABLES, "job_claims")
    )
    try:
        await conn.execute(f"TRUNCATE {tables} RESTART IDENTITY")
    finally:
        await conn.close()
    yield


async def _work(_tenant_id: str, input: JsonObject) -> JsonObject:
    return {"received": input}


def _work_kinds(_database: PostgresDatabase) -> Kinds:
    return {"work": Handler(JsonObject, _work)}


@pytest.fixture
async def pooled_database(pooled_env: PooledEnv) -> AsyncIterator[PostgresDatabase]:
    db = PostgresDatabase(
        dsn=pooled_env.pooled_app_dsn,
        schema=pooled_env.schema,
        draws=Draws(instances=1, in_process={}, outside={}, pool=8),
        kinds=_work_kinds,
        pooling="transaction",
        listen_dsn=pooled_env.direct_app_dsn,
    )
    try:
        yield db
    finally:
        await db.close()


@pytest.fixture
def pooled_app_env(pooled_env: PooledEnv, monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    monkeypatch.setenv(DATABASE_URL_ENV, pooled_env.pooled_app_dsn)
    monkeypatch.setenv(SCHEMA_ENV, pooled_env.schema)
    monkeypatch.setenv(POOLING_ENV, "transaction")
    monkeypatch.setenv(POOL_SIZE_ENV, "6")
    monkeypatch.setenv(LISTEN_URL_ENV, pooled_env.direct_app_dsn)
    yield
