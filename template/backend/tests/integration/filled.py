"""How this project fills a tenant, where each GET route reads it, what each write route is sent,
what each attempt of a job is given, and who sends each request, for
`tests/integration/test_routes_read_pages.py`, `tests/integration/test_routes_read_a_fixed_count.py`
and the tests of `docs/adr/template/0037`. The project owns this module: a new project gets it
once, and an update never writes it. `docs/adr/template/0015`, `0026`, `0032`, `0033` and `0037`.

`filled` writes `rows` rows of the tenant to each table in `TENANT_TABLES`, and answers the path
that the tests read for each GET route in `openapi.json`: a route template as the key, and a path
that answers `200` as the value. The tests fill one tenant with `ROWS` and one with a single row.
A table or a route that it does not cover fails the test, and the failure names it. `reader`
answers the principal of each request. `writes` answers what the tests send to each write route
in `openapi.json`, in each tenant after `filled`. `OVER_A_PAGE` names each GET route whose read may
fetch more than a page until it reads a page. `GROWS_WITH_ROWS` names each GET route whose reads
may grow with its rows, and `REPEATS_A_STATEMENT` each that may send one statement more than once
in a request. `WRITES_GROW_WITH_ROWS` and `WRITES_REPEAT_A_STATEMENT` do the same for write
routes.
`attempts` answers the input of one attempt of each kind of job in `app/jobs.py`, for
`tests/asks/test_attempts_ask_a_fixed_count.py` and
`tests/integration/test_attempts_read_a_fixed_count.py`. `WRITES_ASK_MORE_JOBS` names each write
route that may ask more jobs past a page than at one row, `ATTEMPTS_ASK_MORE_JOBS` each kind whose
attempt may, and `ATTEMPTS_GROW_WITH_ROWS` each kind whose attempt may send more statements.
`docs/adr/template/0037`.
`NOT_FILLED_YET` names each tenant table that `filled` does not fill past a page yet,
`NOT_READ_YET` each GET route that it answers no path for yet, `NOT_WRITTEN_YET` each write
route that `writes` sends nothing yet, and `NOT_ATTEMPTED_YET` each kind that `attempts` answers
no input for yet. `UNBOUNDED_ANSWERS` names each route whose answer has no largest size yet. Each
list only shrinks.
`tests/test_list_debt.py` fails on an entry that `backend/.list-debt.json` does not hold, and on
an entry that the file holds and the list no longer names.
"""

from app.audit_events import acting_as
from app.identity.shared import Actor, Principal
from app.models.jobs import JsonObject
from app.models.shared import PAGE_MAX
from app.models.tasks import CreateTaskBody
from app.store import Database
from app.task_jobs import CLOSE_A_TASK
from tests.integration.sent import Sent

FILLS: Actor = Actor(issuer="a-test", subject="the-filler", name="The filler")
"""Who writes the rows. A tenant table takes a write only from an actor."""

ROWS = PAGE_MAX + 2
"""How many rows each table gets in the tenant past a page: one past what a page read fetches."""

READS: Actor = Actor(issuer="a-test", subject="the-reader", name="The reader")
"""Who sends each request."""

OVER_A_PAGE: dict[str, str] = {}
"""Each GET route template whose read fetches more than `PAGE_MAX + 1` rows, and the reason. The
test fails on a route that the list names and that reads a page, and on a reason that is empty.
Remove a route when it reads a page."""

GROWS_WITH_ROWS: dict[str, str] = {}
"""Each GET route template whose statements or connections at `ROWS` rows are more than at one
row, and the reason. The test fails on a route that the list names and that reads no more past a
page than at one row, and on a reason that is empty. Remove a route when its reads do not grow
with its rows."""

REPEATS_A_STATEMENT: dict[str, str] = {}
"""Each GET route template that sends the same statement text to the database more than once in
one request, and the reason. The test fails on a route that the list names and that sends each
statement once, and on a reason that is empty. Remove a route when it sends each statement once.
"""

NOT_FILLED_YET: dict[str, str] = {}
"""Each tenant table that `filled` leaves at one page or less, and the reason. The test fails on a
table that the list names and that `filled` fills past a page, and on a reason that is empty.
Remove a table when `filled` fills it."""

UNBOUNDED_ANSWERS: dict[str, str] = {
    "GET /reads": "a group answers its parts as text, and app.reads.answer holds it to the ceiling",
    "GET /jobs/{id}": "a job's outcome is any JSON its handler returns",
    "POST /tasks/{id}/close": "it answers the job, whose outcome is any JSON its handler returns",
}
"""Each route, as `METHOD /path`, whose successful answer has no largest size in its schema, or one
over the default limit, and the reason. `tests/models/test_response_bounds.py` fails on a route
that the list names and whose answer fits, and on a reason that is empty. Remove a route when its
schema bounds its answer."""

NOT_SOURCED_YET: dict[str, str] = {}
"""Each part, as `GET /path`, that names no source yet, and the reason. A server event reads no
such part again. `tests/reads/test_sources.py` fails on a part with no source that the list does
not name, and on a listed part that names one. Remove a part when it names its sources."""

NOT_READ_YET: dict[str, str] = {}
"""Each GET route template that `filled` answers no path for, and the reason. The test reads no
such route. It fails on a route that the list names and that `filled` answers a path for, and on
a reason that is empty. Remove a route when `filled` answers its path."""

WRITES_GROW_WITH_ROWS: dict[str, str] = {}
"""Each write route, as `METHOD /path`, whose statements or connections at `ROWS` rows are more
than at one row, and the reason. It has the rules of `GROWS_WITH_ROWS`."""

WRITES_REPEAT_A_STATEMENT: dict[str, str] = {}
"""Each write route, as `METHOD /path`, that sends the same statement text to the database more
than once in one request, and the reason. It has the rules of `REPEATS_A_STATEMENT`."""

NOT_WRITTEN_YET: dict[str, str] = {}
"""Each write route, as `METHOD /path`, that `writes` sends nothing, and the reason. The test sends
nothing to such a route. It fails on a route that the list names and that `writes` sends a request
to, and on a reason that is empty. Remove a route when `writes` sends it a request."""

WRITES_ASK_MORE_JOBS: dict[str, str] = {}
"""Each write route, as `METHOD /path`, that asks more jobs at `ROWS` rows than at one row, and
the reason. The jobs that those jobs ask count, through each chain. The test fails on a route that
the list names and that asks no more past a page than at one row, and on a reason that is empty.
Remove a route when its asks do not grow with its rows."""

ATTEMPTS_ASK_MORE_JOBS: dict[str, str] = {}
"""Each kind of job whose attempt asks more jobs at `ROWS` rows than at one row, and the reason.
It has the rules of `WRITES_ASK_MORE_JOBS`."""

ATTEMPTS_GROW_WITH_ROWS: dict[str, str] = {}
"""Each kind of job whose attempt sends more statements or takes more connections at `ROWS` rows
than at one row, and the reason. It has the rules of `GROWS_WITH_ROWS`."""

NOT_ATTEMPTED_YET: dict[str, str] = {}
"""Each kind of job that `attempts` answers no input for, and the reason. A kind belongs here
only while a system outside the process that its handler calls has no double yet: the reason
names that double. The tests run no attempt of such a kind. They fail on a kind that the list
names and that `attempts` answers an input for, and on a reason that is empty. Remove a kind
when `attempts` answers its input."""

A_KIND = "answers who asked"
"""A kind of job in `tests.jobs_contract.contract_kinds`. Nothing runs it here."""


async def filled(database: Database, tenant_id: str, rows: int) -> dict[str, str]:
    """Write `rows` rows of `tenant_id` to each tenant table, and answer the path of each GET
    route."""
    with acting_as(FILLS):
        store = database.store(tenant_id)
        for n in range(rows):
            _ = await store.create(CreateTaskBody(title=f"task {n}"))
        jobs = database.jobs(tenant_id)
        asked = [await jobs.ask(A_KIND, {"n": n}) for n in range(rows)]
    return {"/tasks": "/tasks", "/jobs/{id}": f"/jobs/{asked[0].id}"}


async def writes(database: Database, tenant_id: str) -> dict[str, Sent]:
    """What the tests send to each write route, as `METHOD /path`, in `tenant_id` after `filled`.
    The tests send each in this order, and each must answer a `2xx`. Each is made before the first
    is sent, so each names a row that `filled` wrote."""
    page = await database.store(tenant_id).list(None)
    assert page is not None
    task = page.tasks[0].id
    caught: JsonObject = {
        "kind": "caught",
        "route": None,
        "error": "Error",
        "status": None,
        "request_id": None,
    }
    return {
        "POST /tasks": Sent("/tasks", {"title": "a written task"}),
        "PATCH /tasks/{id}": Sent(f"/tasks/{task}", {"done": True}),
        "POST /tasks/{id}/close": Sent(f"/tasks/{task}/close"),
        "POST /client-events": Sent("/client-events", {"events": [caught]}),
        "DELETE /tasks/{id}": Sent(f"/tasks/{task}"),
    }


async def attempts(database: Database, tenant_id: str) -> dict[str, JsonObject]:
    """The input of one attempt of each kind of job in `app/jobs.py`, in `tenant_id` after
    `filled`. The tests run each in this order, as the actor `READS`, and each must end with an
    outcome. Each is made before the first runs, so each names a row that `filled` wrote."""
    page = await database.store(tenant_id).list(None)
    assert page is not None
    return {CLOSE_A_TASK: {"id": page.tasks[0].id}}


def reader(tenant_id: str) -> Principal:
    """The principal that sends each request in `tenant_id`."""
    return Principal(tenant_id=tenant_id, actor=READS)
