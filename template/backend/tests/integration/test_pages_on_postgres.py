"""A page is picked in SQL. No read of a list fetches more than one row past the page, so a read
costs what it answers, whatever the tenant holds. `docs/adr/template/0026`."""

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest

from app.audit_events import acting_as
from app.models.shared import PAGE_MAX
from app.models.tasks import CreateTaskBody
from app.store import Database, TaskStore, paging
from app.store.pg import Pool
from app.units import Holder
from tests.pages import every_event, every_task
from tests.store_contract import A_REQUEST, ACTOR


class Counted:
    """A connection that adds the number of rows each `fetch` returns to `fetched`."""

    def __init__(self, conn: Any, fetched: list[int]) -> None:
        self.conn: Any = conn
        self._fetched: list[int] = fetched

    async def fetch(self, *args: Any) -> list[Any]:
        rows: list[Any] = await self.conn.fetch(*args)
        self._fetched.append(len(rows))
        return rows

    def __getattr__(self, name: str) -> Any:
        return getattr(self.conn, name)


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The number of rows each `fetch` on a pooled connection returned, from now on."""
    counts: list[int] = []
    taken, given_back = Pool.taken, Pool.given_back

    async def counted(self: Pool, holder: Holder) -> Counted:
        return Counted(await taken(self, holder), counts)

    async def uncounted(self: Pool, conn: Counted, holder: Holder) -> None:
        await given_back(self, conn.conn, holder)

    monkeypatch.setattr(Pool, "taken", counted)
    monkeypatch.setattr(Pool, "given_back", uncounted)
    return counts


@pytest.fixture(autouse=True)
async def acting() -> AsyncIterator[None]:
    with acting_as(ACTOR):
        yield


async def test_no_read_of_tasks_fetches_more_than_one_row_past_the_page(
    database: Database, fetched: list[int]
) -> None:
    store = database.store(f"paged-{uuid4().hex}")
    for n in range(2 * PAGE_MAX + 1):
        await store.create(CreateTaskBody(title=f"{n}"))

    listed = await every_task(store)

    assert len(listed) == 2 * PAGE_MAX + 1
    assert fetched == [PAGE_MAX + 1, PAGE_MAX + 1, 1]


async def test_no_read_of_audit_events_fetches_more_than_one_row_past_the_page(
    database: Database, fetched: list[int]
) -> None:
    events = database.audit_events(f"paged-{uuid4().hex}")
    for status in range(200, 201 + 2 * PAGE_MAX):
        await events.record(A_REQUEST.model_copy(update={"status": status}))

    recorded = await every_event(events)

    assert len(recorded) == 2 * PAGE_MAX + 1
    assert fetched == [PAGE_MAX + 1, PAGE_MAX + 1, 1]


WIDE = 500
"""The characters of each title in the tests of a page's bytes: about a third of `PAGE_BYTES` once
it is lowered to three titles."""


async def page_lengths(store: TaskStore) -> list[int]:
    """How many tasks each page of the store's tenant holds, first page first."""
    lengths: list[int] = []
    after: str | None = None
    while True:
        page = await store.list(after)
        assert page is not None
        lengths.append(len(page.tasks))
        if page.next is None:
            return lengths
        after = page.next


async def test_a_page_stops_at_its_bytes_and_the_next_page_reads_on(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paging, "PAGE_BYTES", 3 * WIDE)
    store = database.store(f"paged-{uuid4().hex}")
    for n in range(7):
        await store.create(CreateTaskBody(title=f"{n}" * WIDE))

    lengths = await page_lengths(store)

    assert lengths == [2, 2, 2, 1]
    assert [task.title[0] for task in await every_task(store)] == list("6543210")


async def test_a_row_wider_than_a_page_is_a_page_of_its_own(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paging, "PAGE_BYTES", WIDE // 2)
    store = database.store(f"paged-{uuid4().hex}")
    for n in range(3):
        await store.create(CreateTaskBody(title=f"{n}" * WIDE))

    assert await page_lengths(store) == [1, 1, 1]
