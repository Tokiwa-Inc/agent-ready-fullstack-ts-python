"""The example resource's one kind of job: close a task. `example_resource` covers this module
with the example, and `app/jobs.py` names its kind."""

from typing import Final

from pydantic import BaseModel

from app.models.jobs import JsonObject
from app.models.shared import Id
from app.models.tasks import UpdateTaskBody
from app.store import TaskStore

CLOSE_A_TASK: Final = "close a task"


class TaskToClose(BaseModel):
    """The input of a job that closes a task."""

    id: Id


async def close_a_task(store: TaskStore, input: TaskToClose) -> JsonObject:
    """Mark the task `input.id` done. The outcome says whether the task was there."""
    closed = await store.update(input.id, UpdateTaskBody(done=True))
    return {"closed": closed is not None}
