"""Each kind of job this project runs, and its handler. The project owns this module: the
template writes it once and an update never touches it, so add your own kinds here.

A request asks for a job with `Database.jobs(tenant_id).ask(kind, input)` and answers `202`.
On Postgres the worker process, `python -m app.worker`, runs it. The memory substrate runs it in
the process that asked. `app/store/jobs.py` is the mechanism, and `docs/adr/template/0027` says
why.

A `Handler` names the type of a job's input, and the work: it gets the job's tenant and the
job's input as that type, and returns the outcome. Its `failed` hears of a job that is dead, and
records the failure on what the job was moving. `kinds` is the one place a job's tenant
becomes a store, as `deps.get_store` is for a request. A handler runs at least once, so a second
run on the same input does what the first did. A handler that raises is tried again, up to
`MAX_ATTEMPTS` attempts.

To stop running a kind, put `Retired()` in place of its `Handler`, and keep it. A worker ends
each job of it that waits.
"""

from app.store import Database
from app.store.jobs import Handler, Kinds
from app.task_jobs import CLOSE_A_TASK, TaskToClose, close_a_task


def kinds(database: Database) -> Kinds:
    """Each kind of job, and the handler that runs it, on `database`."""
    return {
        CLOSE_A_TASK: Handler(
            TaskToClose,
            lambda tenant_id, input: close_a_task(database.store(tenant_id), input),
        ),
    }
