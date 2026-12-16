"""One contract, written once, run by every substrate that claims to keep it.

`TaskStoreContract` is not collected: it is not in a `test_*.py` file and its name is not
`Test*`. A substrate runs it by subclassing it and supplying a `database` fixture --
`tests/store/test_store_contract.py` for memory, `tests/integration/test_store_contract.py`
for Postgres. Each subclass is a suite of its own, so a substrate that is not there today is
a suite that is not in the run, never a test that skips itself.

Every test here asserts **shapes and behaviour, never seed rows**. The in-memory substrate
seeds three tasks and Postgres starts empty, on purpose: a suite that passes against both
cannot have assumed either, and the moment it does, the two implementations are free to
drift.

Ids are the same trap one level down. Memory hands out `"1"`, `"2"`, `"3"`; Postgres hands
out uuids. Nothing below may pattern-match one.

Every test acts as `ACTOR`, because Postgres refuses a write with no actor. The audit-event
tests record request events and read them back through `Database.audit_events`, and assert only
the events they recorded: a substrate may hold events from before the test. Row events are
Postgres', and `tests/integration/test_row_events.py` holds them.

The tests named for two tenants, or for a store without one, are the tenancy contract. Postgres
keeps it with a forced policy and memory keeps it with a dictionary, and the suite does not care
which -- only that neither can be talked into answering for a tenant it was not scoped to.
"""

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest

from app.audit_events import RequestEvent, acting_as
from app.identity.shared import SENTINEL_TENANT, Actor
from app.models.shared import PAGE_MAX
from app.models.tasks import CreateTaskBody, UpdateTaskBody
from app.store import Database, NoSuchAuditEvent, TenantUnset
from tests.pages import every_event, every_task

OTHER_TENANT = "a-second-tenant"

ACTOR = Actor(issuer="a-test", subject="the-contract", name="The contract suite")
"""Who every operation below acts as."""

PERSON = Actor(issuer="a-test", subject="a-person", name="A person")
AGENT = Actor(issuer="tasks", subject="an-agent", name="An agent", on_behalf_of=PERSON)

A_REQUEST = RequestEvent(
    actor=AGENT,
    method="PATCH",
    route="/tasks/{id}",
    resource_ids=("does-not-exist",),
    status=404,
    request_id="a-request",
    trace_id=None,
)

NOT_A_TASK_ID = "does-not-exist"
"""Unparsable as a uuid *and* absent from the in-memory list, so one value covers both
substrates -- and it is the value that would reach the driver and come back as a 500."""


class TaskStoreContract:
    """What `TaskStore` promises. Subclass it, set `substrate`, and give it a `database`."""

    substrate: str = ""
    """The name the substrate under test reports. Each subclass names its own, and the first
    test below fails on a subclass that forgot to."""

    @pytest.fixture(autouse=True)
    async def acting(self) -> AsyncIterator[Actor]:
        with acting_as(ACTOR) as actor:
            yield actor

    async def test_the_substrate_names_itself(self, database: Database) -> None:
        assert database.name == self.substrate

    async def test_the_substrate_reports_a_schema_version(self, database: Database) -> None:
        assert await database.schema_version() is not None

    async def test_a_created_task_is_not_done_and_appears_in_the_list(
        self, database: Database
    ) -> None:
        store = database.store(SENTINEL_TENANT)
        before = len(await every_task(store))

        created = await store.create(CreateTaskBody(title="Write the contract suite"))

        assert created.done is False
        assert created.title == "Write the contract suite"
        listed = await every_task(store)
        assert len(listed) == before + 1
        assert created.id in {task.id for task in listed}

    async def test_each_created_task_gets_its_own_id(self, database: Database) -> None:
        store = database.store(SENTINEL_TENANT)

        first = await store.create(CreateTaskBody(title="one"))
        second = await store.create(CreateTaskBody(title="two"))

        assert first.id != second.id

    async def test_the_list_is_newest_first(self, database: Database) -> None:
        store = database.store(SENTINEL_TENANT)

        for title in ["first", "second", "third"]:
            await store.create(CreateTaskBody(title=title))

        listed = await every_task(store)
        assert [task.title for task in listed[:3]] == ["third", "second", "first"]

    async def test_update_flips_done_and_returns_the_task(self, database: Database) -> None:
        store = database.store(SENTINEL_TENANT)
        created = await store.create(CreateTaskBody(title="flip me"))

        updated = await store.update(created.id, UpdateTaskBody(done=True))

        assert updated is not None
        assert updated.id == created.id
        assert updated.done is True
        assert {task.id: task.done for task in await every_task(store)}[created.id] is True

    async def test_update_of_an_absent_task_reports_it_rather_than_raising(
        self, database: Database
    ) -> None:
        store = database.store(SENTINEL_TENANT)

        assert await store.update(NOT_A_TASK_ID, UpdateTaskBody(done=True)) is None

    async def test_remove_reports_success_and_the_task_is_gone(self, database: Database) -> None:
        store = database.store(SENTINEL_TENANT)
        created = await store.create(CreateTaskBody(title="remove me"))
        before = len(await every_task(store))

        assert await store.remove(created.id) is True

        listed = await every_task(store)
        assert len(listed) == before - 1
        assert created.id not in {task.id for task in listed}

    async def test_remove_of_an_absent_task_reports_it_rather_than_raising(
        self, database: Database
    ) -> None:
        store = database.store(SENTINEL_TENANT)

        assert await store.remove(NOT_A_TASK_ID) is False

    async def test_removing_twice_reports_failure_the_second_time(self, database: Database) -> None:
        store = database.store(SENTINEL_TENANT)
        created = await store.create(CreateTaskBody(title="once only"))

        assert await store.remove(created.id) is True
        assert await store.remove(created.id) is False

    async def test_two_tenants_do_not_see_each_others_tasks(self, database: Database) -> None:
        mine = database.store(SENTINEL_TENANT)
        theirs = database.store(OTHER_TENANT)
        before = len(await every_task(theirs))

        created = await mine.create(CreateTaskBody(title="Not yours"))

        assert created.id not in {task.id for task in await every_task(theirs)}
        assert len(await every_task(theirs)) == before

    async def test_each_write_changes_the_version_and_a_read_does_not(
        self, database: Database
    ) -> None:
        store = database.store(SENTINEL_TENANT)
        seen = [await store.version()]

        created = await store.create(CreateTaskBody(title="Versioned"))
        seen.append(await store.version())
        await store.list(None)
        seen.append(await store.version())
        await store.update(created.id, UpdateTaskBody(done=True))
        seen.append(await store.version())
        await store.remove(created.id)
        seen.append(await store.version())

        assert seen[1] == seen[2]
        assert len({seen[0], seen[1], seen[3], seen[4]}) == 4

    async def test_a_write_of_one_tenant_leaves_the_version_of_another(
        self, database: Database
    ) -> None:
        theirs = database.store(OTHER_TENANT)
        before = await theirs.version()

        await database.store(SENTINEL_TENANT).create(CreateTaskBody(title="Not yours"))

        assert await theirs.version() == before

    async def test_a_write_that_finds_nothing_leaves_the_version(self, database: Database) -> None:
        store = database.store(SENTINEL_TENANT)
        before = await store.version()

        await store.update(NOT_A_TASK_ID, UpdateTaskBody(done=True))
        await store.remove(NOT_A_TASK_ID)

        assert await store.version() == before

    async def test_a_list_answers_one_page_and_its_next_reads_the_rest(
        self, database: Database
    ) -> None:
        store = database.store(f"paged-{uuid4().hex}")
        created = [await store.create(CreateTaskBody(title=f"{n}")) for n in range(PAGE_MAX + 1)]

        first = await store.list(None)
        assert first is not None
        assert first.next == first.tasks[-1].id
        rest = await store.list(first.next)

        assert len(first.tasks) == PAGE_MAX
        assert rest is not None
        assert rest.next is None
        assert [task.id for task in first.tasks + rest.tasks] == [task.id for task in created[::-1]]

    async def test_the_last_page_names_no_next(self, database: Database) -> None:
        store = database.store(f"paged-{uuid4().hex}")
        created = [await store.create(CreateTaskBody(title=f"{n}")) for n in range(PAGE_MAX)]

        page = await store.list(None)

        assert page is not None
        assert page.next is None
        assert [task.id for task in page.tasks] == [task.id for task in created[::-1]]

    async def test_a_list_after_a_task_that_is_not_there_reports_it_rather_than_raising(
        self, database: Database
    ) -> None:
        store = database.store(SENTINEL_TENANT)
        removed = await store.create(CreateTaskBody(title="gone before the next page"))
        await store.remove(removed.id)
        theirs = await database.store(OTHER_TENANT).create(CreateTaskBody(title="not yours"))

        assert await store.list(NOT_A_TASK_ID) is None
        assert await store.list(removed.id) is None
        assert await store.list(theirs.id) is None

    async def test_a_store_cannot_be_had_without_a_tenant(self, database: Database) -> None:
        """On both substrates, and at construction. There is no unscoped store to hold, which
        is what stops a route from forgetting -- and an unset tenant answers emptily under the
        policy, which is indistinguishable from a tenant that owns nothing."""
        for empty in ("", "   "):
            with pytest.raises(TenantUnset):
                database.store(empty)

    async def test_a_request_event_reads_back_as_it_was_recorded(self, database: Database) -> None:
        events = database.audit_events(SENTINEL_TENANT)
        before = len(await every_event(events))

        await events.record(A_REQUEST)

        [recorded] = (await every_event(events))[before:]
        assert (
            recorded.tenant_id,
            recorded.actor,
            recorded.method,
            recorded.route,
            recorded.resource_ids,
            recorded.status,
            recorded.request_id,
            recorded.trace_id,
        ) == (
            SENTINEL_TENANT,
            AGENT,
            "PATCH",
            "/tasks/{id}",
            ("does-not-exist",),
            404,
            "a-request",
            None,
        )
        assert (recorded.action, recorded.outcome, recorded.resource_type, recorded.fields) == (
            None,
            None,
            None,
            (),
        )

    async def test_events_are_read_back_in_the_order_they_were_recorded(
        self, database: Database
    ) -> None:
        events = database.audit_events(SENTINEL_TENANT)
        before = len(await every_event(events))

        for status in (200, 404, 500):
            await events.record(A_REQUEST.model_copy(update={"status": status}))

        assert [event.status for event in (await every_event(events))[before:]] == [200, 404, 500]

    async def test_two_tenants_do_not_see_each_others_audit_events(
        self, database: Database
    ) -> None:
        theirs = database.audit_events(OTHER_TENANT)
        before = len(await every_event(theirs))

        await database.audit_events(SENTINEL_TENANT).record(A_REQUEST)

        assert len(await every_event(theirs)) == before

    async def test_audit_events_answer_one_page_and_its_next_reads_the_rest(
        self, database: Database
    ) -> None:
        events = database.audit_events(f"paged-{uuid4().hex}")
        statuses = [200 + n for n in range(PAGE_MAX + 1)]
        for status in statuses:
            await events.record(A_REQUEST.model_copy(update={"status": status}))

        first = await events.list(None)
        assert first.next is not None
        rest = await events.list(first.next)

        assert len(first.events) == PAGE_MAX
        assert rest.next is None
        assert [event.status for event in first.events + rest.events] == statuses

    async def test_audit_events_after_an_event_that_is_not_there_are_refused(
        self, database: Database
    ) -> None:
        theirs = database.audit_events(f"paged-{uuid4().hex}")
        mine = database.audit_events(f"paged-{uuid4().hex}")
        for status in range(200, 201 + PAGE_MAX):
            await theirs.record(A_REQUEST.model_copy(update={"status": status}))
            await mine.record(A_REQUEST.model_copy(update={"status": status}))
        their_next = (await theirs.list(None)).next
        my_next = (await mine.list(None)).next
        assert their_next is not None
        assert my_next is not None
        in_other_digits = "".join(chr(0x660 + int(digit)) for digit in my_next)

        for after in ("not-a-next", "-1", "0", in_other_digits, "9" * 20, "1" * 5000, their_next):
            with pytest.raises(NoSuchAuditEvent):
                await mine.list(after)

    async def test_audit_events_cannot_be_had_without_a_tenant(self, database: Database) -> None:
        for empty in ("", "   "):
            with pytest.raises(TenantUnset):
                database.audit_events(empty)
