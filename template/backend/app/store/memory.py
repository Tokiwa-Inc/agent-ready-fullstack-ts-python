"""`Database` and `TaskStore` in a list — the substrate the hermetic tests run against.

Not a stub with the SQL knocked out. A second implementation of the same contract, which is
what makes the contract a contract: one suite runs against this and against Postgres, and a
rule this cannot keep is a rule the design has not actually specified.

**It resets on restart, and that is the point.** It exists so the demo runs with no
infrastructure and so `make test` needs no database. Do not delete it when Postgres feels
real enough — the fast tier and the frontend's zero-backend mode both stand on it.
"""

import asyncio
from collections.abc import Callable
from contextvars import Context
from datetime import UTC, datetime
from typing import Final, NamedTuple
from uuid import uuid4

from app import log
from app.audit_events import AuditEventPage, RecordedAuditEvent, RequestEvent, acting_as
from app.models.failures import Failure
from app.models.jobs import Job, JsonObject
from app.models.shared import PAGE_MAX
from app.models.tasks import CreateTaskBody, Task, TaskPage, UpdateTaskBody
from app.pacing import backoff
from app.store import (
    AuditEvents,
    Checked,
    Jobs,
    NoSuchAuditEvent,
    TaskStore,
    TenantUnset,
    numbered,
)
from app.store.job_lifecycle import JOB_START, job_moved
from app.store.jobs import (
    MAX_ATTEMPTS,
    Asked,
    Deferred,
    Failed,
    Handler,
    InAJob,
    Kinds,
    asker,
    attempted,
    digest_of,
    encoded,
    handler_of,
    in_a_job,
    refuse_another_input,
    refuse_another_tenant,
)
from app.store.migrate import known_version
from app.waits import CANCELLED_WITHIN_SECONDS, cancelled_within

LONGEST_CHAIN: Final = 8
"""The most jobs in a chain that `MemoryDatabase.drained` waits for. In a chain, a job asks the
next job."""


DRAINED_WITHIN_SECONDS: Final = 30.0
"""The longest `MemoryDatabase.drained` waits for the jobs of one link of a chain to
end."""


class JobsStillRunning(RuntimeError):
    """Jobs did not end within `DRAINED_WITHIN_SECONDS` of a wait in `MemoryDatabase.drained`."""


class JobsStillAsking(RuntimeError):
    """Jobs still ran after `MemoryDatabase.drained` waited for a chain of `LONGEST_CHAIN` jobs."""


class UsedFromAnotherEventLoop(RuntimeError):
    """`MemoryDatabase` ran a job operation or `on_its_loop` from a second event loop."""


class _HeldJob(NamedTuple):
    tenant_id: str
    job: Job
    handler: Handler
    asked: Asked
    once: tuple[str, str, bytes] | None


SEED: tuple[tuple[str, str, bool], ...] = (
    ("1", "Read AGENTS.md", True),
    ("2", "Run the app in mock mode", False),
    ("3", "Replace this demo with a real feature", False),
)
"""Only this substrate seeds. A real database starts empty, which is why
`tests/store_contract.py` asserts shapes and never seed rows."""


class MemoryTaskStore:
    """`TaskStore` over a list, holding one tenant's rows.

    Ids are small integers as strings, unlike Postgres' uuids — deliberate, so that a suite
    passing against both cannot have assumed either. It records no row event: those are the
    Postgres trigger's.
    """

    def __init__(self, tasks: list[Task], counter: list[int], version: list[str]) -> None:
        self._tasks: list[Task] = tasks
        self._counter: list[int] = counter
        self._version: list[str] = version

    async def version(self) -> str:
        return self._version[0]

    async def list(self, after: str | None) -> TaskPage | None:
        newest = self._tasks[::-1]
        ids = [task.id for task in newest]
        if after is not None and after not in ids:
            return None
        start = 0 if after is None else ids.index(after) + 1
        tasks = newest[start : start + PAGE_MAX]
        more = start + PAGE_MAX < len(newest)
        return TaskPage(tasks=tasks, next=tasks[-1].id if more else None)

    async def create(self, body: CreateTaskBody) -> Task:
        self._counter[0] += 1
        task = Task(id=str(self._counter[0]), title=body.title, done=False)
        self._tasks.append(task)
        self._version[0] = uuid4().hex
        return task

    async def update(self, id: str, body: UpdateTaskBody) -> Task | None:
        for task in self._tasks:
            if task.id == id:
                task.done = body.done
                self._version[0] = uuid4().hex
                return task
        return None

    async def remove(self, id: str) -> bool:
        for index, task in enumerate(self._tasks):
            if task.id == id:
                del self._tasks[index]
                self._version[0] = uuid4().hex
                return True
        return False


class MemoryAuditEvents:
    """`AuditEvents` over one tenant's list. Each event holds a number from one counter for
    every tenant, as `seq` is on Postgres, and a cursor is that number."""

    def __init__(
        self, tenant_id: str, events: list[tuple[int, RecordedAuditEvent]], counter: list[int]
    ) -> None:
        self._tenant_id: str = tenant_id
        self._events: list[tuple[int, RecordedAuditEvent]] = events
        self._counter: list[int] = counter

    async def record(self, event: RequestEvent) -> None:
        self._counter[0] += 1
        self._events.append(
            (
                self._counter[0],
                RecordedAuditEvent(
                    tenant_id=self._tenant_id,
                    recorded_at=datetime.now(UTC),
                    actor=event.actor,
                    action=None,
                    outcome=None,
                    resource_type=None,
                    method=event.method,
                    route=event.route,
                    status=event.status,
                    resource_ids=event.resource_ids,
                    fields=(),
                    request_id=event.request_id,
                    trace_id=event.trace_id,
                ),
            )
        )

    async def list(self, after: str | None) -> AuditEventPage:
        start = 0 if after is None else self._number_of(after)
        later = [(number, event) for number, event in self._events if number > start]
        page = later[:PAGE_MAX]
        more = len(later) > PAGE_MAX
        return AuditEventPage(
            events=tuple(event for _, event in page), next=str(page[-1][0]) if more else None
        )

    def _number_of(self, after: str) -> int:
        number = numbered(after)
        if number is None or all(held != number for held, _ in self._events):
            raise NoSuchAuditEvent(f"no audit event {after!r} in this tenant")
        return number


class MemoryJobs:
    """`Jobs` over one tenant's dictionary. The substrate runs each job it is asked for."""

    def __init__(self, database: "MemoryDatabase", tenant_id: str) -> None:
        self._database: MemoryDatabase = database
        self._tenant_id: str = tenant_id

    async def ask(self, kind: str, input: JsonObject, *, once_per: str | None = None) -> Job:
        return self._database.asked(self._tenant_id, kind, input, once_per=once_per)

    async def read(self, id: str) -> Job | None:
        return self._database.job(self._tenant_id, id)


def _refuse_unset_or_another(tenant_id: str) -> None:
    if tenant_id.strip() == "":
        raise TenantUnset(
            "the in-memory substrate has no policy to fail closed for it, so an unset "
            "tenant is refused here rather than answered with an empty list"
        )
    refuse_another_tenant(tenant_id)


class MemoryDatabase:
    """One list of rows and one list of request events per tenant, held for the life of the
    process.

    Exactly one tenant is seeded — the one a deployment with no identity resolver serves. Any
    other starts empty, which is what makes `two tenants do not see each other` a real
    assertion here and not a coincidence of both being handed the same rows.

    It runs each job it is asked for, in this process, through the handlers that `kinds(self)`
    builds: no other process can see its rows, so no worker could claim one. A job runs outside
    every request, as the actor that asked, inside `in_a_job` as on Postgres, and is tried again
    at once when it fails. `asked`, `drained`, `close`, and `on_its_loop` run on one event loop.
    Each job it is asked for stays held until `drained` runs it, so no job runs beside the
    caller's own steps. `hold_jobs=False` starts each job when it is asked, as the web process of
    a server does.
    `docs/adr/template/0027`.
    """

    name: str = "memory"

    def __init__(
        self,
        seed_tenant: str,
        *,
        kinds: Callable[["MemoryDatabase"], Kinds],
        hold_jobs: bool = True,
    ) -> None:
        self._tenants: dict[str, list[Task]] = {
            seed_tenant: [Task(id=id, title=title, done=done) for id, title, done in SEED]
        }
        self._events: dict[str, list[tuple[int, RecordedAuditEvent]]] = {}
        self._counter: list[int] = [len(SEED)]
        self._versions: dict[str, list[str]] = {}
        self._recorded: list[int] = [0]
        self._jobs: dict[str, dict[str, Job]] = {}
        self._asked: list[int] = [0]
        self._running: set[asyncio.Task[None]] = set()
        self._held: list[_HeldJob] = []
        self._hold_jobs: bool = hold_jobs
        self._loop: asyncio.AbstractEventLoop | None = None
        self._waiting: dict[tuple[str, str, bytes], tuple[str, str]] = {}
        self._kinds: Kinds = kinds(self)

    def hold_jobs(self) -> None:
        """Hold the jobs that `asked` creates from now until `drained` runs, on a substrate that
        starts each at once."""
        self._hold_jobs = True

    def on_its_loop(self) -> asyncio.AbstractEventLoop:
        """Return this substrate's event loop, binding it on the first call. Raises
        `UsedFromAnotherEventLoop` on a second event loop."""
        running = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = running
        elif self._loop is not running:
            raise UsedFromAnotherEventLoop(
                "This `MemoryDatabase` already runs on another event loop. Run every async call "
                "against it on that event loop. With `TestClient`, use `client.portal.call(...)`."
            )
        return running

    def store(self, tenant_id: str) -> TaskStore:
        _refuse_unset_or_another(tenant_id)
        return MemoryTaskStore(
            self._tenants.setdefault(tenant_id, []),
            self._counter,
            self._versions.setdefault(tenant_id, [uuid4().hex]),
        )

    def audit_events(self, tenant_id: str) -> AuditEvents:
        _refuse_unset_or_another(tenant_id)
        return MemoryAuditEvents(tenant_id, self._events.setdefault(tenant_id, []), self._recorded)

    def jobs(self, tenant_id: str) -> Jobs:
        _refuse_unset_or_another(tenant_id)
        return MemoryJobs(self, tenant_id)

    def asked(
        self, tenant_id: str, kind: str, input: JsonObject, *, once_per: str | None = None
    ) -> Job:
        """Write a job of `kind` in `tenant_id`, and hold or start it in this process, outside
        every request, as the actor that asked. Returns the job, `pending`. With `once_per`, a
        job of `kind` with that key that waits for its first claim takes the ask, as `Jobs.ask`
        says. Here a job waits for its first claim until it starts. Raises
        `UsedFromAnotherEventLoop` on a second event loop."""
        loop = self.on_its_loop()
        handler = handler_of(self._kinds, kind)
        actor = asker()
        written = handler.written(input)
        stored = encoded(written)
        once = None if once_per is None else (tenant_id, kind, digest_of(once_per))
        if once is not None and once in self._waiting:
            id, waiting = self._waiting[once]
            refuse_another_input(kind, waiting, stored)
            return self._jobs[tenant_id][id].model_copy(deep=True)
        self._asked[0] += 1
        job = Job(id=str(self._asked[0]), kind=kind, state=JOB_START, outcome=None, failure=None)
        self._jobs.setdefault(tenant_id, {})[job.id] = job
        if once is not None:
            self._waiting[once] = (job.id, stored)
        held = _HeldJob(tenant_id, job, handler, Asked(input=written, actor=actor), once)
        if self._hold_jobs:
            self._held.append(held)
        else:
            self._start_job(held, loop)
        return job.model_copy(deep=True)

    def _start_job(self, held: _HeldJob, loop: asyncio.AbstractEventLoop) -> None:
        run = self._run(held.tenant_id, held.job, held.handler, held.asked, held.once)
        task = loop.create_task(run, name=f"job {held.job.kind}", context=Context())
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        task.add_done_callback(lambda _: self._no_longer_waiting(held.once, held.job.id))

    def _start_held(self, loop: asyncio.AbstractEventLoop) -> None:
        held_jobs = self._held
        self._held = []
        for held in held_jobs:
            self._start_job(held, loop)

    def _drop_held(self) -> None:
        held_jobs = self._held
        self._held = []
        for held in held_jobs:
            self._no_longer_waiting(held.once, held.job.id)

    def _still_asking(self) -> list[str]:
        return sorted(
            {one.get_name() for one in self._running if not one.done()}
            | {f"job {held.job.kind}" for held in self._held}
        )

    def _no_longer_waiting(self, once: tuple[str, str, bytes] | None, id: str) -> None:
        if once is not None and once in self._waiting and self._waiting[once][0] == id:
            del self._waiting[once]

    def job(self, tenant_id: str, id: str) -> Job | None:
        """The job `id` of `tenant_id`, or `None`."""
        held = self._jobs.get(tenant_id, {}).get(id)
        return None if held is None else held.model_copy(deep=True)

    async def drained(self) -> None:
        """Wait until every job this substrate started or held has ended, the jobs those asked
        included. Raises `JobsStillAsking` when jobs still remain after a chain of `LONGEST_CHAIN`
        jobs, as a job that asks itself again does, and `JobsStillRunning` when the jobs of one
        link do not end within `DRAINED_WITHIN_SECONDS`. Raises `UsedFromAnotherEventLoop` on a
        second event loop."""
        loop = self.on_its_loop()
        for _ in range(LONGEST_CHAIN):
            self._start_held(loop)
            running = [one for one in self._running if not one.done()]
            if not running:
                return
            _, still = await asyncio.wait(running, timeout=DRAINED_WITHIN_SECONDS)
            if still:
                raise JobsStillRunning(
                    f"{', '.join(sorted(task.get_name() for task in still))} did not end within "
                    f"{DRAINED_WITHIN_SECONDS} s. A job that waits on nothing it is given never "
                    f"ends."
                )
            for task in running:
                _ = task.result()
        still = self._still_asking()
        if still:
            raise JobsStillAsking(
                f"{still} still run after a chain of {LONGEST_CHAIN} jobs, each asked by the "
                f"one before. A job asks a job that asks again, with no end."
            )

    async def _run(
        self,
        tenant_id: str,
        job: Job,
        handler: Handler,
        asked: Asked,
        once: tuple[str, str, bytes] | None,
    ) -> None:
        self._no_longer_waiting(once, job.id)
        with (
            acting_as(asked.actor),
            in_a_job(InAJob(id=job.id, tenant_id=tenant_id, kind=job.kind)),
        ):
            attempt, result = await self._attempts(tenant_id, job, handler, asked)
            if isinstance(result, Failed):
                failure = Failure(cause=result.cause)
                await handler.dead(tenant_id, asked.input, failure)
                job.state, job.failure = job_moved(job.state, "died"), failure
                log.job_dead(
                    kind=job.kind,
                    job=job.id,
                    attempts=attempt,
                    cause=result.cause,
                    error=result.error,
                )
            else:
                job.state, job.outcome = job_moved(job.state, "done"), result
                log.job_done(kind=job.kind, job=job.id, attempt=attempt)

    async def _attempts(
        self, tenant_id: str, job: Job, handler: Handler, asked: Asked
    ) -> tuple[int, JsonObject | Failed]:
        attempt = 1
        while True:
            result = await attempted(
                handler, tenant_id, asked, job=job.id, kind=job.kind, attempt=attempt
            )
            if isinstance(result, Deferred):
                await backoff(result.after)
            elif not isinstance(result, Failed) or attempt == MAX_ATTEMPTS:
                return attempt, result
            else:
                attempt += 1

    async def check(self) -> Checked:
        """A no-op that reports the current version: this substrate has no schema to be
        behind. Reporting the version rather than `None` keeps `Database` uniform, so a
        caller never branches on which substrate it holds."""
        return Checked(known_version(), ())

    async def schema_version(self) -> str | None:
        return known_version()

    async def close(self) -> None:
        """Cancel each job that still runs, and wait until each has ended. Drop held jobs that
        have not started, and clear their `once_per` keys. Raises `OutlivedItsCancel`, which names
        each job that did not end within `CANCELLED_WITHIN_SECONDS` of its cancel, and
        `UsedFromAnotherEventLoop` on a second event loop."""
        _ = self.on_its_loop()
        self._drop_held()
        await cancelled_within(list(self._running), CANCELLED_WITHIN_SECONDS)
