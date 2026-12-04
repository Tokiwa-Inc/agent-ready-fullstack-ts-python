"""How this project fills a tenant, where each GET route reads it, what each write route is sent,
and who sends each request, for `tests/integration/test_routes_read_pages.py` and
`tests/integration/test_routes_read_a_fixed_count.py`. The project owns this module: a new project
gets it once, and an update never writes it. `docs/adr/template/0015`, `0026`, `0032` and
`0033`.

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
`NOT_FILLED_YET` names each tenant table that `filled` does not fill past a page yet,
`NOT_READ_YET` each GET route that it answers no path for yet, and `NOT_WRITTEN_YET` each write
route that `writes` sends nothing yet. `UNBOUNDED_ANSWERS` names each route whose answer has no
largest size yet. Each list only shrinks.
`tests/test_list_debt.py` fails on an entry that `backend/.list-debt.json` does not hold, and on
an entry that the file holds and the list no longer names.
"""

from app.audit_events import acting_as
from app.identity.shared import Actor, Principal
from app.models import PAGE_MAX, CreateTaskBody, JsonObject
from app.store import Database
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


def reader(tenant_id: str) -> Principal:
    """The principal that sends each request in `tenant_id`."""
    return Principal(tenant_id=tenant_id, actor=READS)
