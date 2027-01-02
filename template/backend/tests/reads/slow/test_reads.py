import asyncio

import pytest
from fastapi.testclient import TestClient

from app import reads
from app.main import ROUTERS
from app.read_limits import LIMITS
from app.store import Database
from tests.bounds import SHIPPED_PART_BOUND, watched_bounds
from tests.reads.test_reads import WIDGETS, parts_of, unanswering_router
from tests.routed import assembled


async def test_the_shipped_bound_ends_a_part_that_never_answers(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reads, "part_bound", SHIPPED_PART_BOUND)
    app = await asyncio.to_thread(
        assembled, *ROUTERS, WIDGETS, unanswering_router(), database=database
    )

    with watched_bounds() as bounds:
        parts = await asyncio.to_thread(parts_of, TestClient(app), "/unanswered")

    assert parts == [{"kind": "left", "reason": "timed out"}]
    assert bounds.ran_out_by_itself(LIMITS.part_bound_seconds)
