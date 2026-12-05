"""Each table and each JSON column of the schema is a location, a column of a table that a
location reads, or named in a `READ_INTO_NO_MODEL`. So `shapes.json` covers each place one
build writes and another reads. `docs/adr/template/0035`."""

import asyncio
from typing import Any, Final

from pydantic import TypeAdapter

from app import locations as project
from app.shapes import located
from app.store import locations as template
from app.store.jobs import JOB_INPUTS
from tests.integration.conftest import Provisioned, connect

_TABLES: Final = (
    "SELECT table_name FROM information_schema.tables "
    "WHERE table_schema = $1 AND table_type = 'BASE TABLE'"
)
_JSON_COLUMNS: Final = (
    "SELECT table_name, column_name FROM information_schema.columns "
    "WHERE table_schema = $1 AND data_type IN ('json', 'jsonb')"
)


def _columns_of(table: str) -> set[str]:
    held = located().get(table)
    if held is None:
        return set()
    return set(TypeAdapter(held.writer).json_schema(mode="validation").get("properties", {}))


def _unnamed_of(tables: list[str], columns: list[tuple[str, str]]) -> list[str]:
    named = {*located(), JOB_INPUTS}
    unread = template.READ_INTO_NO_MODEL | project.READ_INTO_NO_MODEL
    return sorted(
        [table for table in tables if table not in named | unread]
        + [
            f"{table}.{column}"
            for table, column in columns
            if f"{table}.{column}" not in named | unread
            and table not in unread
            and column not in _columns_of(table)
        ]
    )


async def _unnamed(conn: Any, schema: str) -> list[str]:
    tables = [row["table_name"] for row in await conn.fetch(_TABLES, schema)]
    columns = [
        (row["table_name"], row["column_name"]) for row in await conn.fetch(_JSON_COLUMNS, schema)
    ]
    return await asyncio.to_thread(_unnamed_of, tables, columns)


async def test_each_table_and_json_column_of_the_schema_is_named(provisioned: Provisioned) -> None:
    conn = await connect(provisioned.admin_dsn)
    try:
        unnamed = await _unnamed(conn, provisioned.schema)
    finally:
        await conn.close()

    missing = sorted(set(unnamed) - project.NOT_LOCATED_YET)
    stale = sorted(project.NOT_LOCATED_YET - set(unnamed))
    assert missing == [], (
        f"{missing} hold values that no location names. Declare a Location for each in "
        f"app/locations.py and read through it, or name it in READ_INTO_NO_MODEL there."
    )
    assert stale == [], (
        f"{stale} are in NOT_LOCATED_YET, and a location names each, READ_INTO_NO_MODEL holds "
        f"it, or the schema no longer has it. Delete each from NOT_LOCATED_YET in app/locations.py."
    )


async def test_a_json_column_that_no_location_names_is_found(provisioned: Provisioned) -> None:
    conn = await connect(provisioned.admin_dsn)
    try:
        await conn.execute(f"ALTER TABLE {provisioned.schema}.tasks ADD COLUMN later jsonb")
        await conn.execute(f"CREATE TABLE {provisioned.schema}.unread (id int)")
        unnamed = await _unnamed(conn, provisioned.schema)
    finally:
        await conn.close()

    assert sorted(set(unnamed) - project.NOT_LOCATED_YET) == ["tasks.later", "unread"]
