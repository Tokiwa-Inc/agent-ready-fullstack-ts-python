from fastapi import APIRouter, Response

from app.conditional import conditional, of_tenant
from app.deps import JobsDep, PrincipalDep, StoreDep
from app.errors import NoSuchTask, responses
from app.models.jobs import Job
from app.models.tasks import CreateTaskBody, Task, TaskPage, UpdateTaskBody
from app.reads import PART, sources
from app.refusal import UnstorableInput
from app.store.jobs import UnstorableJson
from app.task_jobs import CLOSE_A_TASK

router = APIRouter()


async def tasks_version(store: StoreDep, principal: PrincipalDep) -> str:
    """The version of this tenant's tasks, which `GET /tasks` answers as its `ETag`."""
    return of_tenant(principal.tenant_id, await store.version())


@router.get(
    "/tasks",
    responses=responses(NoSuchTask),
    openapi_extra=PART | sources("tasks"),
    dependencies=[conditional(tasks_version)],
)
async def list_tasks(store: StoreDep, after: str | None = None) -> TaskPage:
    page = await store.list(after)
    if page is None:
        raise NoSuchTask
    return page


@router.post("/tasks", status_code=201)
async def create_task(store: StoreDep, body: CreateTaskBody) -> Task:
    return await store.create(body)


@router.patch("/tasks/{id}", responses=responses(NoSuchTask))
async def update_task(store: StoreDep, id: str, body: UpdateTaskBody) -> Task:
    updated = await store.update(id, body)
    if updated is None:
        raise NoSuchTask
    return updated


@router.delete("/tasks/{id}", status_code=204, responses=responses(NoSuchTask))
async def delete_task(store: StoreDep, id: str) -> Response:
    if not await store.remove(id):
        raise NoSuchTask
    return Response(status_code=204)


@router.post("/tasks/{id}/close", status_code=202, responses=responses(UnstorableInput))
async def close_task(jobs: JobsDep, id: str) -> Job:
    try:
        return await jobs.ask(CLOSE_A_TASK, {"id": id})
    except UnstorableJson as refused:
        raise UnstorableInput from refused
