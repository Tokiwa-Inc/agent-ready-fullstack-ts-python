"""No attempt of a job asks more jobs in a tenant past a page than in a tenant of one row.
`docs/adr/template/0037`.

The template owns this module. `tests/integration/filled.py` is the project's list: the input of
each kind's attempt, each kind whose attempt may ask more jobs, and each kind that it answers no
input for yet. An attempt here runs no job that it asks, so each count is the attempt's own asks.
Each job that it asks is an attempt of its own kind, which this test counts too. The test runs on
the memory substrate, so the commit gate runs it.
"""

from collections.abc import Mapping
from typing import Final
from uuid import uuid4

from app.identity.shared import SENTINEL_TENANT
from app.jobs import kinds
from app.models.jobs import JsonObject
from app.models.shared import PAGE_MAX
from app.store.jobs import Handler
from app.store.memory import MemoryDatabase
from tests.asks.counted import asks_held, grown
from tests.integration.attempting import attempt, attempt_gaps, handlers_of
from tests.integration.filled import (
    ATTEMPTS_ASK_MORE_JOBS,
    NOT_ATTEMPTED_YET,
    ROWS,
    attempts,
    filled,
)
from tests.integration.reading import against_the_list
from tests.jobs_contract import with_contract_kinds

ASKS_ONE: Final = "asks one job"
ASKS_ONE_FOR_EACH_TASK: Final = "asks one job for each task"


async def filled_tenant(database: MemoryDatabase, rows: int) -> str:
    """A new tenant that `filled` wrote `rows` rows to. No job that `filled` asks runs."""
    tenant_id = f"{rows}-{uuid4().hex}"
    with asks_held(database):
        _ = await filled(database, tenant_id, rows)
    return tenant_id


async def asks_of_attempts(
    database: MemoryDatabase,
    tenant_id: str,
    handlers: Mapping[str, Handler],
    inputs: Mapping[str, JsonObject],
) -> dict[str, int]:
    """How many jobs one attempt of each kind of `inputs` asked in `tenant_id`, run in the order of
    `inputs`. Raises what an attempt raises."""
    found: dict[str, int] = {}
    for kind, input in inputs.items():
        with asks_held(database) as asks:
            _ = await attempt(kind, handlers[kind], tenant_id, input)
        found[kind] = asks.count
    return found


async def test_no_attempt_of_a_job_asks_more_jobs_past_a_page_than_at_one_row() -> None:
    database = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=with_contract_kinds)
    handlers = handlers_of(kinds(database))
    one = await filled_tenant(database, 1)
    page = await filled_tenant(database, ROWS)
    at_one_inputs = await attempts(database, one)
    past_a_page_inputs = await attempts(database, page)
    found = attempt_gaps(at_one_inputs, frozenset(handlers), NOT_ATTEMPTED_YET)
    assert found == {}, f"tests/integration/filled.py disagrees with app/jobs.py: {found}"
    assert list(at_one_inputs) == list(past_a_page_inputs), (
        f"attempts answers {list(at_one_inputs)} at one row and {list(past_a_page_inputs)} past a "
        f"page. Answer the same kinds, in the same order, at each."
    )

    at_one = await asks_of_attempts(database, one, handlers, at_one_inputs)
    past_a_page = await asks_of_attempts(database, page, handlers, past_a_page_inputs)

    unattempted = sorted(set(ATTEMPTS_ASK_MORE_JOBS) - set(at_one))
    grew, grew_in_vain = against_the_list(grown(at_one, past_a_page), ATTEMPTS_ASK_MORE_JOBS)
    assert unattempted == [], (
        f"ATTEMPTS_ASK_MORE_JOBS in tests/integration/filled.py names {unattempted}, which is no "
        f"kind that this test runs an attempt of"
    )
    assert grew == {}, (
        f"An attempt of each of these kinds asked more jobs at {ROWS} rows than at one, as (at "
        f"one, at {ROWS}): {grew}. Do the work for each row inside the attempt, or in one job for "
        f"a page of rows."
    )
    assert grew_in_vain == [], (
        f"ATTEMPTS_ASK_MORE_JOBS in tests/integration/filled.py names {grew_in_vain}. An attempt "
        f"of each asked no more jobs at {ROWS} rows than at one. Remove each from the list."
    )


def test_each_disagreement_of_attempts_with_the_app_is_named() -> None:
    every_kind = frozenset({"a", "b", "c"})
    inputs: dict[str, JsonObject] = {"a": {}, "b": {}}

    assert attempt_gaps(inputs, every_kind, {"c": "no double of the mail server yet"}) == {}
    assert attempt_gaps(inputs, every_kind, {}) == {
        "Answer an input for each kind from attempts": ["c"]
    }
    assert attempt_gaps(inputs, every_kind, {"a": "why", "c": "why"}) == {
        "Remove each kind from NOT_ATTEMPTED_YET: attempts answers its input": ["a"]
    }
    assert attempt_gaps(inputs, every_kind, {"c": "why", "d": "why"}) == {
        "Remove each kind from NOT_ATTEMPTED_YET: this build runs no such kind": ["d"]
    }
    assert attempt_gaps({**inputs, "d": {}}, every_kind, {"c": "why"}) == {
        "Answer no input for each from attempts: this build runs no such kind": ["d"]
    }


def test_each_entry_of_a_list_names_its_reason() -> None:
    unreasoned = {
        named: [kind for kind, reason in listed.items() if reason.strip() == ""]
        for named, listed in (
            ("ATTEMPTS_ASK_MORE_JOBS", ATTEMPTS_ASK_MORE_JOBS),
            ("NOT_ATTEMPTED_YET", NOT_ATTEMPTED_YET),
        )
    }
    assert unreasoned == {"ATTEMPTS_ASK_MORE_JOBS": [], "NOT_ATTEMPTED_YET": []}, (
        f"tests/integration/filled.py gives these entries an empty reason: {unreasoned}. Write "
        f"the reason."
    )


def planted(database: MemoryDatabase) -> dict[str, Handler]:
    """A kind whose attempt asks one job, and a kind whose attempt asks one job for each task of
    the first page."""

    async def asks_one(tenant_id: str, _input: JsonObject) -> JsonObject:
        _ = await database.jobs(tenant_id).ask(ASKS_ONE, {}, once_per="the tenant")
        return {}

    async def asks_for_each_task(tenant_id: str, _input: JsonObject) -> JsonObject:
        page = await database.store(tenant_id).list(None)
        assert page is not None
        for task in page.tasks:
            _ = await database.jobs(tenant_id).ask(ASKS_ONE, {"id": task.id})
        return {}

    return {
        ASKS_ONE: Handler(JsonObject, asks_one),
        ASKS_ONE_FOR_EACH_TASK: Handler(JsonObject, asks_for_each_task),
    }


async def test_an_attempt_that_asks_a_job_for_each_row_is_found() -> None:
    database = MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=with_contract_kinds)
    handlers = planted(database)
    inputs: dict[str, JsonObject] = {ASKS_ONE: {}, ASKS_ONE_FOR_EACH_TASK: {}}

    at_one = await asks_of_attempts(database, await filled_tenant(database, 1), handlers, inputs)
    past_a_page = await asks_of_attempts(
        database, await filled_tenant(database, ROWS), handlers, inputs
    )

    assert at_one == {ASKS_ONE: 1, ASKS_ONE_FOR_EACH_TASK: 1}
    assert grown(at_one, past_a_page) == {ASKS_ONE_FOR_EACH_TASK: (1, PAGE_MAX)}
