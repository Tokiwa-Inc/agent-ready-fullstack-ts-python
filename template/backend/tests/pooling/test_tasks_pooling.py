"""Transaction pooling conformance for the example tasks resource."""

import asyncio
from typing import Any

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.audit_events import acting_as
from app.deps import PrincipalDep, admitted, database_of, resolved_principal
from app.identity.shared import Actor, Principal
from app.main import create_app
from app.models.tasks import CreateTaskBody, UpdateTaskBody
from app.store.ddl import TENANT_GUC
from app.store.pg import PostgresDatabase
from tests.pages import every_event, every_task
from tests.pooling.conftest import PooledEnv

SUITE_ACTOR = Actor(issuer="pooling-test", subject="runner", name="Pooling suite")
TENANTS = ("acme", "globex", "initech", "umbrella")


async def _principal_from_header(request: Request) -> Principal:
    tenant = request.headers["X-Tenant-Id"]
    return admitted(
        request,
        Principal(
            tenant_id=tenant,
            actor=Actor(issuer="pooling-test", subject=f"{tenant}-user", name="User"),
        ),
    )


async def _snapshot_read(db: PostgresDatabase, tenant: str) -> tuple[str, str | None, list[str]]:
    async with db.reading(tenant) as conn:
        schema = str(await conn.fetchval("SELECT current_schema()"))
        guc = await conn.fetchval("SELECT current_setting($1, true)", TENANT_GUC)
        titles = [str(row["title"]) for row in await conn.fetch("SELECT title FROM tasks")]
        return schema, guc, titles


def _attach_snapshot_switch_route(app: FastAPI) -> None:
    @app.get("/_test/snapshot-switch")
    async def snapshot_switch(request: Request, _principal: PrincipalDep) -> dict[str, Any]:
        db = database_of(request)
        assert isinstance(db, PostgresDatabase)
        schema_a, tenant_a, titles_a = await _snapshot_read(db, "acme")
        schema_b, tenant_b, titles_b = await _snapshot_read(db, "globex")
        _, tenant_back, titles_back = await _snapshot_read(db, "acme")
        return {
            "schemas": [schema_a, schema_b],
            "tenants": [tenant_a, tenant_b, tenant_back],
            "titles": [titles_a, titles_b, titles_back],
        }


async def test_concurrent_multitenant_task_crud_through_pgbouncer(
    pooled_database: PostgresDatabase,
) -> None:
    async def run_tenant(tenant: str, count: int) -> None:
        with acting_as(SUITE_ACTOR):
            store = pooled_database.store(tenant)
            for idx in range(count):
                created = await store.create(CreateTaskBody(title=f"{tenant}-{idx}"))
                updated = await store.update(created.id, UpdateTaskBody(done=True))
                assert updated is not None and updated.done is True
        tasks = await every_task(pooled_database.store(tenant))
        assert len(tasks) == count
        assert all(task.title.startswith(f"{tenant}-") and task.done for task in tasks)

    async with asyncio.TaskGroup() as group:
        for tenant in TENANTS:
            _ = group.create_task(run_tenant(tenant, 3))

    for tenant in TENANTS:
        events = await every_event(pooled_database.audit_events(tenant))
        assert len(events) == 6


def test_http_task_routes_and_snapshot_switching_through_pgbouncer(
    pooled_app_env: None,
    pooled_env: PooledEnv,
) -> None:
    _ = pooled_app_env
    app = create_app()
    _attach_snapshot_switch_route(app)
    app.dependency_overrides[resolved_principal] = _principal_from_header
    try:
        with TestClient(app) as client:
            for tenant in ("acme", "globex"):
                created = client.post(
                    "/tasks",
                    json={"title": f"{tenant}-only"},
                    headers={"X-Tenant-Id": tenant},
                )
                assert created.status_code == 201
                listing = client.get("/tasks", headers={"X-Tenant-Id": tenant})
                assert listing.status_code == 200
                assert [t["title"] for t in listing.json()["tasks"]] == [f"{tenant}-only"]

            switched = client.get("/_test/snapshot-switch", headers={"X-Tenant-Id": "acme"})
            assert switched.status_code == 200
            payload = switched.json()
            assert payload["schemas"] == [pooled_env.schema, pooled_env.schema]
            assert payload["tenants"] == ["acme", "globex", "acme"]
            assert payload["titles"] == [["acme-only"], ["globex-only"], ["acme-only"]]
    finally:
        app.dependency_overrides.clear()
