"""Fixtures for the tier in this directory. Everything here needs a real Postgres.

`make db-test` runs this folder. `norecursedirs` keeps it out of the default run, so
`make test` needs no daemon, and nothing below has to decide for itself whether to run.

`TEST_DATABASE_URL` says where the server is. `make db-test` starts a throwaway server and
sets it; set it yourself to use your own server instead. Unset, the fixtures here raise: by
the time one runs, the run has already asked for the database.

**Each pytest worker starts with one template database, one schema, and one pair of roles.**
Not one shared schema truncated between tests, and not a full DDL run per test: each worker
creates a template database once per session, applies the roles and schema to it once, and
gives each test a fresh database cloned from that template. Role names derive from the
worker's schema, so parallel workers and parallel agents sharing one Postgres cluster never
collide, and every test starts from empty tables. `TEST_DATABASE_URL` must connect as a
superuser (capable of creating and dropping databases and roles, terminating sessions, and
bypassing row-level security in audit verification).

**And the substrate fixtures connect as the application role, never as the administrator.** A
superuser bypasses row-level security regardless of `FORCE`, so a suite wired to the admin
connection would assert tenant isolation against a database where none was in force and pass.
The schema is applied by the admin connection, exactly as a release step does; everything
after that is the least-privilege role the deployment actually runs as.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import pytest

from app.identity.shared import Actor
from app.jobs import kinds
from app.store import Database
from app.store.acting import acting
from app.store.budget import Draws
from app.store.conn import resolve_schema
from app.store.ddl import ACTING_GUCS
from app.store.migrate import MIGRATION_BOUNDS, MigrationBounds, apply
from app.store.roles import app_role, emit_roles_sql, owner_role
from tests.clock import elapse

TEST_DATABASE_URL = "TEST_DATABASE_URL"

TEST_PASSWORD = "isolation-suite"
"""For a throwaway role on a throwaway server. Nothing outside a test ever sees it."""


def postgres_dsn() -> str:
    """The test database, or an error. Never a default and never a skip -- a silent fallback
    to memory would make the Postgres half of the contract pass without touching Postgres,
    and a skip would make a run that tested nothing look like a run that passed."""
    dsn = os.environ.get(TEST_DATABASE_URL, "").strip()
    if not dsn:
        raise RuntimeError(
            f"{TEST_DATABASE_URL} is unset, and this suite needs a real Postgres. "
            f"Run `make db-test`, which starts one and sets it, or set it yourself."
        )
    return dsn


def a_fresh_schema_name() -> str:
    return resolve_schema(f"test_{uuid4().hex[:12]}")


async def connect(dsn: str) -> Any:
    import asyncpg

    return await asyncpg.connect(dsn=dsn)


async def end_session(admin_dsn: str, pid: int) -> None:
    """End the session `pid` from outside, as Postgres does to each session when it stops."""
    admin = await connect(admin_dsn)
    try:
        assert await admin.fetchval("SELECT pg_terminate_backend($1)", pid)
    finally:
        await admin.close()


ONE_PROCESS = Draws(instances=1, in_process={}, outside={})
"""What a test's own database draws: one process, holding nothing beside the pool."""

THE_SUITE = Actor(issuer="a-test", subject="the-suite", name="The suite")
"""Who a connection the suite opens itself acts as, so the audit triggers let it write."""


_SET_SESSION_ACTING = "SELECT " + ", ".join(
    f"set_config('{name}', ${index}, false)" for index, name in enumerate(ACTING_GUCS, start=1)
)


async def acting_on(conn: Any, actor: Actor = THE_SUITE) -> Any:
    """`conn`, acting as `actor` for the rest of its session."""
    await conn.execute(_SET_SESSION_ACTING, *acting(actor, None, None))
    return conn


async def drop_schema(dsn: str, schema: str) -> None:
    conn: Any = await connect(dsn)
    try:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    finally:
        await conn.close()


async def apply_schema(dsn: str, schema: str, bounds: MigrationBounds = MIGRATION_BOUNDS) -> str:
    """Apply the DDL the way a release does: a separate, privileged, one-off connection.

    Never through `Database`. The application cannot apply DDL and the fixtures must not
    pretend otherwise, or the suite would be testing a deployment nobody runs.
    """
    conn: Any = await connect(dsn)
    try:
        return await apply(conn, schema, bounds)
    finally:
        await conn.close()


def as_role(dsn: str, role: str, password: str) -> str:
    """The same server, as a different role. The host stays as written: an empty one keeps a
    Unix socket named by `?host=` in the query."""
    parts = urlsplit(dsn)
    netloc = f"{role}:{password}@{parts.netloc.rpartition('@')[2]}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def with_database(dsn: str, database: str) -> str:
    """The same server and role, pointed at `database`. Keeps an empty host or authority for a
    Unix socket named by `?host=` and a passwordless URL backed by `PGPASSWORD`."""
    parts = urlsplit(dsn)
    if not parts.scheme:
        raise ValueError("TEST_DATABASE_URL must be a URI (postgres:// or postgresql://)")
    if parts.netloc:
        return urlunsplit((parts.scheme, parts.netloc, f"/{database}", parts.query, parts.fragment))
    return f"{parts.scheme}://{urlunsplit(('', '', f'/{database}', parts.query, parts.fragment))}"


@dataclass(frozen=True)
class Provisioned:
    """A schema with its two roles, and a connection string for each."""

    admin_dsn: str
    app_dsn: str
    schema: str
    owner: str
    app: str


async def provision(admin_dsn: str, schema: str) -> Provisioned:
    """Roles, grants and schema, exactly as `deploy/roles.sql` then `make migrate` would.

    Role names derive from the schema, so every test in this suite gets its own pair and the
    file can run in parallel with itself -- which a cluster-wide fixed name could not.
    """
    conn: Any = await connect(admin_dsn)
    try:
        await conn.execute(emit_roles_sql(schema))
        await conn.execute(f"ALTER ROLE \"{app_role(schema)}\" PASSWORD '{TEST_PASSWORD}'")
    finally:
        await conn.close()
    await apply_schema(admin_dsn, schema)
    return Provisioned(
        admin_dsn=admin_dsn,
        app_dsn=as_role(admin_dsn, app_role(schema), TEST_PASSWORD),
        schema=schema,
        owner=owner_role(schema),
        app=app_role(schema),
    )


async def deprovision(admin_dsn: str, schema: str) -> None:
    conn: Any = await connect(admin_dsn)
    try:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        for role in (app_role(schema), owner_role(schema)):
            await conn.execute(
                "DO $t$\nBEGIN\n"
                f"  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN\n"
                f'    DROP OWNED BY "{role}" CASCADE;\n'
                f'    DROP ROLE "{role}";\n'
                "  END IF;\nEND\n$t$"
            )
    finally:
        await conn.close()


def _fresh_database_name(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


@dataclass(frozen=True)
class _Template:
    """One worker's migrated template database, its admin DSN, and its roles and schema."""

    admin_dsn: str
    database: str
    provisioned: Provisioned


async def _create_empty_database(admin_dsn: str, database: str) -> None:
    conn: Any = await connect(admin_dsn)
    try:
        await conn.execute(f'CREATE DATABASE "{database}" TEMPLATE template0')
    finally:
        await conn.close()


async def _terminate_template_backends(conn: Any, database: str) -> None:
    if conn.get_server_version().major >= 14:
        await conn.execute(
            "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid()",
            database,
        )
        return
    await conn.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE datname = $1 AND pid <> pg_backend_pid()",
        database,
    )
    async with asyncio.timeout(5):
        while await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid())",
            database,
        ):
            await elapse(0.01)


async def _seed_template(admin_dsn: str, database: str, schema: str) -> Provisioned:
    seeded = await provision(with_database(admin_dsn, database), schema)
    conn: Any = await connect(admin_dsn)
    try:
        await conn.execute(f'ALTER DATABASE "{database}" WITH ALLOW_CONNECTIONS false')
        await _terminate_template_backends(conn, database)
    finally:
        await conn.close()
    return seeded


async def _drop_database(admin_dsn: str, database: str) -> None:
    conn: Any = await connect(admin_dsn)
    try:
        await conn.execute(f'DROP DATABASE "{database}" WITH (FORCE)')
    finally:
        await conn.close()


async def _drop_roles(admin_dsn: str, schema: str) -> None:
    conn: Any = await connect(admin_dsn)
    try:
        for role in (app_role(schema), owner_role(schema)):
            await conn.execute(f'DROP ROLE IF EXISTS "{role}"')
    finally:
        await conn.close()


async def _drop_template(admin_dsn: str, database: str, schema: str) -> None:
    try:
        await _drop_database(admin_dsn, database)
    finally:
        await _drop_roles(admin_dsn, schema)


async def _clone_from(template: _Template, database: str) -> Provisioned:
    conn: Any = await connect(template.admin_dsn)
    try:
        await conn.execute(f'CREATE DATABASE "{database}" TEMPLATE "{template.database}"')
    finally:
        await conn.close()
    return Provisioned(
        admin_dsn=with_database(template.admin_dsn, database),
        app_dsn=with_database(template.provisioned.app_dsn, database),
        schema=template.provisioned.schema,
        owner=template.provisioned.owner,
        app=template.provisioned.app,
    )


@pytest.fixture(scope="session")
def _template_database() -> Iterator[_Template]:
    """One migrated template database for this worker, dropped with its roles at session end."""
    admin_dsn = postgres_dsn()
    database = _fresh_database_name("test_tpl")
    schema = a_fresh_schema_name()
    asyncio.run(_create_empty_database(admin_dsn, database))
    try:
        seeded = asyncio.run(_seed_template(admin_dsn, database, schema))
        yield _Template(admin_dsn=admin_dsn, database=database, provisioned=seeded)
    finally:
        asyncio.run(_drop_template(admin_dsn, database, schema))


@pytest.fixture
async def provisioned(_template_database: _Template) -> AsyncIterator[Provisioned]:
    """A database cloned from this worker's migrated template, dropped afterwards.

    Its `app_dsn` is what a deployment puts in `DATABASE_URL`, so a test that wants a
    deployment takes this and reads that field.
    """
    database = _fresh_database_name("test_db")
    cloned = await _clone_from(_template_database, database)
    try:
        yield cloned
    finally:
        await _drop_database(_template_database.admin_dsn, database)


async def a_postgres_database(where: Provisioned) -> Any:
    from app.store.pg import PostgresDatabase

    database = PostgresDatabase(
        dsn=where.app_dsn,
        schema=where.schema,
        draws=ONE_PROCESS,
        kinds=kinds,
        check_each_return=True,
    )
    await database.check()
    return database


@pytest.fixture
async def database(provisioned: Provisioned) -> AsyncIterator[Database]:
    """A `PostgresDatabase` on that schema, connected as the application role.

    Named for what the contract in `tests/store_contract.py` asks for, so the suite that runs
    it here needs nothing but the subclass.
    """
    postgres = await a_postgres_database(provisioned)
    try:
        yield postgres
    finally:
        await postgres.close()
