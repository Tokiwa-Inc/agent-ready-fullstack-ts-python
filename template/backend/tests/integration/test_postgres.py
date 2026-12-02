"""What only a real server can answer.

`tests/store/test_schema.py` covers everything about the schema that a fake connection can drive,
so what is left here is the part that needs Postgres to actually parse and apply the DDL:
that it applies, that re-applying is a no-op, that `check` reads a real ledger, that a
database missing a later column gets repaired, and that the pool keeps the schema it was
built for.

The application never applies anything here, because it cannot: every setup below goes
through `conftest.apply_schema`, which is a separate privileged connection, exactly as
`make migrate` is.

Every test takes a schema of its own and drops it afterwards. Run the suite with
`make db-test`, which supplies the server and the `TEST_DATABASE_URL` pointing at it.
"""

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.jobs import kinds
from app.main import create_app
from app.store import Checked, Database, ddl
from app.store.conn import migration_lock
from app.store.migrate import (
    LockNotGrantedError,
    MigrationBounds,
    SchemaTooNewError,
    apply,
    emit_sql,
    known_version,
)
from tests.clock import elapse
from tests.integration.conftest import (
    ONE_PROCESS,
    Provisioned,
    a_fresh_schema_name,
    apply_schema,
    connect,
    drop_schema,
    postgres_dsn,
)

NOTE_REPAIR = (
    f"{ddl.REPAIR_BAND + 99:04d}_tasks_note",
    "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text",
)
"""A repair entry injected by one test, keyed after every repair the template ships. The failure it
guards against -- a column added to a shipped `CREATE TABLE IF NOT EXISTS`, which reaches no
database that already had the table -- bites on the first schema change rather than later."""


SHORT_BOUNDS = MigrationBounds(attempt=0.05, longest_pause=0.1, lock_wait=1.0)
"""Bounds a test outlasts in about a second."""

WITHIN = 30.0
"""How long a test of a lock wait may take before it fails rather than hangs."""


def a_database(schema: str) -> Any:
    from app.store.pg import PostgresDatabase

    return PostgresDatabase(dsn=postgres_dsn(), schema=schema, draws=ONE_PROCESS, kinds=kinds)


async def test_the_schema_applies_and_reports_its_version(database: Database) -> None:
    assert await database.schema_version() == known_version()


async def test_applying_twice_changes_nothing() -> None:
    """`make migrate` wired into a release hook may fire more than once. The second run
    re-applies every entry, which changes nothing because each one is idempotent, and exits
    cleanly rather than raising an error the pipeline has to be taught to ignore."""
    schema = a_fresh_schema_name()
    try:
        assert await apply_schema(postgres_dsn(), schema) == known_version()
        assert await apply_schema(postgres_dsn(), schema) == known_version()
    finally:
        await drop_schema(postgres_dsn(), schema)


async def test_check_passes_once_the_release_step_has_applied_the_schema() -> None:
    schema = a_fresh_schema_name()
    verifier = a_database(schema)
    try:
        await apply_schema(postgres_dsn(), schema)
        assert await verifier.check() == Checked(known_version(), ())
    finally:
        await verifier.close()
        await drop_schema(postgres_dsn(), schema)


A_NEWER_TABLE = (
    f"{ddl.REPAIR_BAND + 98:04d}_notes",
    "CREATE TABLE IF NOT EXISTS notes (id uuid PRIMARY KEY, tenant_id text NOT NULL)",
)
A_NEWER_UNIQUE_TITLE = (
    f"{ddl.REPAIR_BAND + 99:04d}_tasks_title_once",
    "CREATE UNIQUE INDEX IF NOT EXISTS tasks_title_once ON tasks (tenant_id, title)",
)


async def test_an_older_build_serves_a_database_that_a_newer_one_added_a_table_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rolling deploy: the release step of the newer build has run, and the older build
    still serves. It reads what the ledger records about the entry it does not carry."""
    schema = a_fresh_schema_name()
    older = a_database(schema)
    try:
        monkeypatch.setattr(ddl, "SCHEMA", [*ddl.SCHEMA, A_NEWER_TABLE])
        await apply_schema(postgres_dsn(), schema)
        monkeypatch.undo()

        assert await older.check() == Checked(known_version(), (A_NEWER_TABLE[0],))
        assert await apply_schema(postgres_dsn(), schema) == known_version()
    finally:
        await older.close()
        await drop_schema(postgres_dsn(), schema)


async def test_an_older_build_refuses_a_database_where_a_newer_one_changed_its_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The older build inserts two tasks with one title and reports success. The newer index
    refuses the second, so the older build refuses to serve rather than fail on that write."""
    schema = a_fresh_schema_name()
    older = a_database(schema)
    try:
        monkeypatch.setattr(ddl, "SCHEMA", [*ddl.SCHEMA, A_NEWER_UNIQUE_TITLE])
        await apply_schema(postgres_dsn(), schema)
        monkeypatch.undo()

        with pytest.raises(
            SchemaTooNewError, match=rf"{A_NEWER_UNIQUE_TITLE[0]} changes \['tasks'\]"
        ):
            await older.check()
    finally:
        await older.close()
        await drop_schema(postgres_dsn(), schema)


async def test_a_release_step_keeps_the_strictest_reading_of_an_entry() -> None:
    """A newer release step can read an entry as changing more than an older one did. An older
    release step that runs after it, in a rollback, does not undo that reading."""
    schema = a_fresh_schema_name()
    conn: Any = await connect(postgres_dsn())
    ledger = f'"{schema}".applied_once'
    try:
        await apply_schema(postgres_dsn(), schema)
        await conn.execute(
            f"UPDATE {ledger} SET changes = '{{tasks,jobs}}' WHERE key = '0011_tasks_seq_idx'"
        )
        await conn.execute(f"UPDATE {ledger} SET changes = NULL WHERE key = '0040_job_claims'")

        await apply_schema(postgres_dsn(), schema)

        recorded = dict(await conn.fetch(f"SELECT key, changes FROM {ledger}"))
        assert recorded["0011_tasks_seq_idx"] == ["jobs", "tasks"]
        assert recorded["0040_job_claims"] is None
        assert recorded["0201_audit_events_method"] == []
    finally:
        await conn.close()
        await drop_schema(postgres_dsn(), schema)


async def test_a_database_missing_a_later_column_is_repaired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schema = a_fresh_schema_name()
    database = a_database(schema)
    try:
        await apply_schema(postgres_dsn(), schema)
        assert await _column_exists(database, schema, "note") is False

        monkeypatch.setattr(ddl, "SCHEMA", [*ddl.SCHEMA, NOTE_REPAIR])
        assert await apply_schema(postgres_dsn(), schema) == NOTE_REPAIR[0]

        assert await _column_exists(database, schema, "note") is True
    finally:
        await database.close()
        await drop_schema(postgres_dsn(), schema)


async def test_the_pool_points_at_our_schema_on_every_checkout() -> None:
    """The `RESET ALL` trap. A `SET search_path` from a connect hook survives one checkout;
    a startup parameter survives all of them. Held over enough checkouts to exhaust the pool
    and come back round, because the first query on each connection works either way."""
    schema = a_fresh_schema_name()
    database = a_database(schema)
    try:
        await apply_schema(postgres_dsn(), schema)
        for _ in range(6):
            async with database.lent() as conn:
                assert await conn.fetchval("SELECT current_schema()") == schema
    finally:
        await database.close()
        await drop_schema(postgres_dsn(), schema)


async def test_the_emitted_script_applies_and_satisfies_check_mode() -> None:
    """`deploy/schema.sql` run by hand, then the app verifying it.

    The whole promise of the emitted script is that a database whose own tooling applied it
    passes the startup check afterwards -- which needs every statement to be in an order
    Postgres accepts *and* every key recorded. Asserting the text alone cannot see either:
    the first version of `emit_sql` wrote the ledger's first row above the statement that
    creates the ledger, and every text assertion passed.
    """
    schema = a_fresh_schema_name()
    conn: Any = await connect(postgres_dsn())
    verifier = a_database(schema)
    try:
        await conn.execute(emit_sql(schema))
        assert await verifier.check() == Checked(known_version(), ())
    finally:
        await conn.close()
        await verifier.close()
        await drop_schema(postgres_dsn(), schema)


async def _column_exists(database: Any, schema: str, column: str) -> bool:
    async with database.lent() as conn:
        found = await conn.fetchval(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = $1 AND table_name = 'tasks' AND column_name = $2",
            schema,
            column,
        )
    return found is not None


def test_the_app_reports_postgres_as_its_substrate(
    provisioned: Provisioned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guards the silent-fallback failure: a deployment that came up on memory would pass
    every test above and lose its data on restart."""
    monkeypatch.setenv("DATABASE_URL", provisioned.app_dsn)
    monkeypatch.setenv("DB_SCHEMA", provisioned.schema)

    app = create_app()
    with TestClient(app):
        assert app.state.database.name == "postgres"


async def test_a_migration_stops_and_names_a_reader_of_another_role_that_keeps_its_table(
    provisioned: Provisioned,
) -> None:
    reader = await connect(provisioned.app_dsn)
    try:
        await reader.execute("BEGIN")
        await reader.execute(f'SELECT count(*) FROM "{provisioned.schema}".tasks')

        async with asyncio.timeout(WITHIN):
            with pytest.raises(LockNotGrantedError, match="_tasks_") as stopped:
                await apply_schema(provisioned.admin_dsn, provisioned.schema, SHORT_BOUNDS)

        message = str(stopped.value)
        assert f"pid {reader.get_server_pid()}, role {provisioned.app}," in message
        assert "idle in transaction, transaction since 2" in message
        assert f'SELECT count(*) FROM "{provisioned.schema}".tasks' in message
        await reader.execute("ROLLBACK")
        assert await apply_schema(provisioned.admin_dsn, provisioned.schema) == known_version()
    finally:
        await reader.close()


async def test_a_migration_waits_out_a_reader_that_ends_inside_the_bound() -> None:
    schema = a_fresh_schema_name()
    await apply_schema(postgres_dsn(), schema)
    reader = await connect(postgres_dsn())
    try:
        await reader.execute("BEGIN")
        await reader.execute(f'SELECT count(*) FROM "{schema}".tasks')
        async with asyncio.timeout(WITHIN), asyncio.TaskGroup() as group:
            migration = group.create_task(
                apply_schema(
                    postgres_dsn(), schema, MigrationBounds(attempt=0.05, longest_pause=0.1)
                )
            )
            await elapse(0.3)
            assert not migration.done()
            await reader.execute("ROLLBACK")

        assert migration.result() == known_version()
    finally:
        await reader.close()
        await drop_schema(postgres_dsn(), schema)


async def test_a_migration_stops_and_names_another_migration_that_keeps_the_lock() -> None:
    schema = a_fresh_schema_name()
    other = await connect(postgres_dsn())
    try:
        await other.execute("SELECT pg_advisory_lock($1)", migration_lock(schema))

        async with asyncio.timeout(WITHIN):
            with pytest.raises(LockNotGrantedError, match="the migration lock") as stopped:
                await apply_schema(postgres_dsn(), schema, SHORT_BOUNDS)

        assert f"pid {other.get_server_pid()}," in str(stopped.value)
        assert "idle, transaction since none" in str(stopped.value)
    finally:
        await other.close()
        await drop_schema(postgres_dsn(), schema)


async def test_a_migration_sets_its_own_statement_bound_over_the_one_its_login_has() -> None:
    import asyncpg

    schema = a_fresh_schema_name()
    conn = await asyncpg.connect(dsn=postgres_dsn(), server_settings={"statement_timeout": "1"})
    try:
        assert await apply(conn, schema) == known_version()
    finally:
        await conn.close()
        await drop_schema(postgres_dsn(), schema)


async def test_a_session_of_the_application_role_is_bounded_before_it_sets_anything(
    provisioned: Provisioned,
) -> None:
    conn = await connect(provisioned.app_dsn)
    try:
        assert await conn.fetchval("SHOW statement_timeout") == "5s"
        assert await conn.fetchval("SHOW idle_in_transaction_session_timeout") == "10s"
    finally:
        await conn.close()
