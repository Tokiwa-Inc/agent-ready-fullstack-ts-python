"""No attempt of a job sends more statements or takes more connections in a tenant past a page
than in a tenant of one row. `docs/adr/template/0037`, beside the rule of `0032` for a route.

The template owns this module. `tests/integration/filled.py` is the project's list: the input of
each kind's attempt, and each kind whose attempt may grow with its rows, until it does not.
`tests/asks/test_attempts_ask_a_fixed_count.py` checks `attempts` against `app/jobs.py`.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Final
from uuid import UUID

import pytest

from app.jobs import kinds
from app.models.jobs import JsonObject
from app.store.jobs import Handler
from app.store.pg import PostgresDatabase
from tests.integration.attempting import attempt, handlers_of
from tests.integration.conftest import Provisioned
from tests.integration.filled import ATTEMPTS_GROW_WITH_ROWS, ROWS, attempts
from tests.integration.reading import (
    Count,
    against_the_list,
    counted_here,
    counting,
    opened,
    tenants,
)

READS_EACH_TASK_ALONE: Final = "reads each task alone"
READS_A_PAGE: Final = "reads a page"

type Reads = tuple[int, int]
"""The statements that an attempt sent, and the connections that it took."""

type Handlers = Callable[[PostgresDatabase], Mapping[str, Handler]]
"""Each kind that a test runs an attempt of, and its handler, on a database."""

type Inputs = Callable[[PostgresDatabase, str], Awaitable[Mapping[str, JsonObject]]]
"""The input of one attempt of each kind, in a tenant of a database."""


@pytest.fixture
def count(monkeypatch: pytest.MonkeyPatch) -> Count:
    return counting(monkeypatch)


def reads_of(
    where: Provisioned,
    tenant_id: str,
    count: Count,
    handlers_from: Handlers,
    inputs_from: Inputs,
) -> dict[str, Reads]:
    """What one attempt of each kind did in `tenant_id`, run in the order of its inputs."""

    async def run() -> dict[str, Reads]:
        async with opened(where) as database:
            handlers = handlers_from(database)
            inputs = await inputs_from(database, tenant_id)
            found: dict[str, Reads] = {}
            for kind, input in inputs.items():
                count.clear()
                with counted_here():
                    _ = await attempt(kind, handlers[kind], tenant_id, input)
                found[kind] = (count.statements, count.connections)
            return found

    return asyncio.run(run())


def grown(one: Mapping[str, Reads], page: Mapping[str, Reads]) -> dict[str, tuple[Reads, Reads]]:
    """Each kind whose attempt sent more statements or took more connections in `page` than in
    `one`, with both."""
    return {
        kind: (one[kind], read)
        for kind, read in page.items()
        if read[0] > one[kind][0] or read[1] > one[kind][1]
    }


def test_no_attempt_of_a_job_reads_more_past_a_page_than_at_one_row(
    provisioned: Provisioned, count: Count
) -> None:
    (one, _), (page, _) = tenants(provisioned)

    def every_kind(database: PostgresDatabase) -> dict[str, Handler]:
        return handlers_of(kinds(database))

    at_one = reads_of(provisioned, one, count, every_kind, attempts)
    past_a_page = reads_of(provisioned, page, count, every_kind, attempts)

    unattempted = sorted(set(ATTEMPTS_GROW_WITH_ROWS) - set(at_one))
    grew, grew_in_vain = against_the_list(grown(at_one, past_a_page), ATTEMPTS_GROW_WITH_ROWS)
    assert unattempted == [], (
        f"ATTEMPTS_GROW_WITH_ROWS in tests/integration/filled.py names {unattempted}, which is no "
        f"kind that this test runs an attempt of"
    )
    assert grew == {}, (
        f"An attempt of each of these kinds sent more statements or took more connections at "
        f"{ROWS} rows than at one, as ((statements, connections) at one, at {ROWS}): {grew}. Read "
        f"each fact of the items of a page in one set read, through PostgresDatabase.loader."
    )
    assert grew_in_vain == [], (
        f"ATTEMPTS_GROW_WITH_ROWS in tests/integration/filled.py names {grew_in_vain}. An attempt "
        f"of each read no more at {ROWS} rows than at one. Remove each from the list."
    )


def test_each_entry_of_the_list_names_its_reason() -> None:
    unreasoned = [kind for kind, reason in ATTEMPTS_GROW_WITH_ROWS.items() if reason.strip() == ""]
    assert unreasoned == [], (
        f"ATTEMPTS_GROW_WITH_ROWS in tests/integration/filled.py gives {unreasoned} an empty "
        f"reason. Write the reason."
    )


def planted(database: PostgresDatabase) -> dict[str, Handler]:
    """A kind whose attempt reads the title of each task of the first page alone, and a kind whose
    attempt reads the first page."""

    async def reads_each_alone(tenant_id: str, _input: JsonObject) -> JsonObject:
        page = await database.store(tenant_id).list(None)
        assert page is not None
        titles: list[str] = []
        for task in page.tasks:
            async with database.reading(tenant_id) as conn:
                titles.append(
                    await conn.fetchval("SELECT title FROM tasks WHERE id = $1", UUID(task.id))
                )
        return {"titles": len(titles)}

    async def reads_a_page(tenant_id: str, _input: JsonObject) -> JsonObject:
        page = await database.store(tenant_id).list(None)
        assert page is not None
        return {"tasks": len(page.tasks)}

    return {
        READS_EACH_TASK_ALONE: Handler(JsonObject, reads_each_alone),
        READS_A_PAGE: Handler(JsonObject, reads_a_page),
    }


async def planted_inputs(_database: PostgresDatabase, _tenant_id: str) -> dict[str, JsonObject]:
    return {READS_EACH_TASK_ALONE: {}, READS_A_PAGE: {}}


def test_an_attempt_that_reads_each_row_alone_is_found(
    provisioned: Provisioned, count: Count
) -> None:
    (one, _), (page, _) = tenants(provisioned)

    at_one = reads_of(provisioned, one, count, planted, planted_inputs)
    past_a_page = reads_of(provisioned, page, count, planted, planted_inputs)

    assert sorted(grown(at_one, past_a_page)) == [READS_EACH_TASK_ALONE]
    assert at_one[READS_A_PAGE] == past_a_page[READS_A_PAGE]
