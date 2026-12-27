import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import serve
from app.audit_events import acting_as
from app.identity.shared import SENTINEL_PRINCIPAL, SENTINEL_TENANT
from app.main import ROUTERS
from app.models.shared import PAGE_MAX
from app.models.tasks import CreateTaskBody
from app.response_limits import CEILING_BYTES, DEFAULT_BYTES
from app.store import Database
from app.waits import REQUEST_BUDGET_SECONDS
from tests.bounds import watched_bounds
from tests.pages import every_event
from tests.responses.doubles import unfinished_router
from tests.routed import assembled


async def test_a_full_page_of_large_rows_still_answers_a_complete_page(database: Database) -> None:
    store = database.store(SENTINEL_TENANT)
    with acting_as(SENTINEL_PRINCIPAL.actor):
        for _ in range(PAGE_MAX + 1):
            await store.create(CreateTaskBody.model_construct(title="界" * 2000))
    app = await asyncio.to_thread(assembled, *ROUTERS, database=database)
    client = TestClient(app)

    response = await asyncio.to_thread(client.get, "/tasks")

    assert response.status_code == 200
    assert len(response.content) <= DEFAULT_BYTES
    assert len(response.json()["tasks"]) == PAGE_MAX
    assert response.json()["next"] is not None
    assert all(task["title"] == "界" * 2000 for task in response.json()["tasks"])


async def test_a_refused_read_records_the_status_the_client_received(database: Database) -> None:
    store = database.store(SENTINEL_TENANT)
    with acting_as(SENTINEL_PRINCIPAL.actor):
        await store.create(CreateTaskBody.model_construct(title="x" * (CEILING_BYTES + 1)))
    app = await asyncio.to_thread(assembled, *ROUTERS, database=database)
    client = TestClient(app)

    response = await asyncio.to_thread(client.get, "/tasks")
    events = await every_event(database.audit_events(SENTINEL_TENANT))
    requests = [event for event in events if event.method == "GET"]

    assert response.status_code == 500
    assert [event.status for event in requests] == [500]
    assert requests[0].request_id == response.headers["x-request-id"]


@pytest.mark.parametrize("one_origin", [False, True])
async def test_a_buffer_timeout_records_the_final_status(
    database: Database, tmp_path: Path, one_origin: bool
) -> None:
    app = await asyncio.to_thread(assembled, unfinished_router(), database=database)
    (tmp_path / "index.html").write_text("shell")
    server = serve.create_server(tmp_path, app) if one_origin else app
    client = TestClient(server)

    with watched_bounds() as bounds:
        bounds.at_once(REQUEST_BUDGET_SECONDS)
        response = await asyncio.to_thread(
            client.get, "/api/unfinished" if one_origin else "/unfinished"
        )
    events = await every_event(database.audit_events(SENTINEL_TENANT))

    assert response.status_code == 500
    assert [event.status for event in events if event.method == "GET"] == [500]
