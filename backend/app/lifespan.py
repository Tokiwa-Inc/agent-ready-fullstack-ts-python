"""What this process runs beside the app: the routes `build_routes` names, built before the first
request; one `Database`, verified before the first request and closed after the last; a
`LoopWatch` while it serves; the work `app.waits.beside` and `app.waits.SharedWork` started,
cancelled before the database closes; and the instruments that observe both.

`app/wiring.py` answers *what did this deployment configure*; this answers *what is this process
running*, and reads no variable. A `build_` function that reads none belongs here.
`docs/adr/template/0010`.

Verified, never applied: DDL is a release step (`make migrate`) and this process holds no
rights to it. A skipped release step is a failed startup rather than a failed request.
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Final

from fastapi import FastAPI
from fastapi.routing import RouteContext, iter_route_contexts

from app import log, reads
from app.admission import Policy
from app.environment import refuse_development_settings
from app.identity import principal_for
from app.identity.shared import resolved_without_a_credential
from app.loop_watch import LoopWatch
from app.store import Database
from app.waits import cancel_beside, waiting
from app.wiring import build, unauthenticated_is_acknowledged

CLOSED_WITHIN_SECONDS: Final = 5.0
"""How long the lifespan waits for the database to close at shutdown."""


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Refuse a production process carrying development settings, build the routes, then hold
    the `Database` on `app.state` for the life of the process. Logs what the process admits, and
    what a group of reads runs.
    Watches the event loop while it serves. Cancels the work beside the requests and the shared
    work, then closes the database, then the instruments."""
    refuse_development_settings()
    _ = await asyncio.to_thread(build_routes, app)
    database = build()
    checked = await database.check()
    log.serving(database.name, checked.version, checked.newer)
    _say_what_this_process_admits(app.state.admission_policy)
    _say_what_a_group_of_reads_runs(app.state.read_limits)
    await _say_what_this_deployment_authenticates(app, database.name)
    app.state.database = database
    instruments = app.state.instruments
    if instruments is not None:
        instruments.observe(database)
    try:
        with LoopWatch(None if instruments is None else instruments.loop_delay()):
            yield
    finally:
        await _stop(app, database)


async def _stop(app: FastAPI, database: Database) -> None:
    """Cancel the work beside the requests and the shared work, then close `database` within
    `CLOSED_WITHIN_SECONDS`, then the instruments. Each step runs when the one before it raises."""
    try:
        try:
            await cancel_beside()
        finally:
            async with waiting(CLOSED_WITHIN_SECONDS, on="database.close"):
                await database.close()
    finally:
        if app.state.instruments is not None:
            await asyncio.to_thread(app.state.instruments.shutdown)


def build_routes(app: FastAPI) -> list[RouteContext]:
    """Every route that `iter_route_contexts` yields for `app`, built, so that no request builds
    one. A route that `frontend()` adds to an included router is not among them: the first request
    that no other route matches builds it. Blocks: call it off the event loop."""
    return list(iter_route_contexts(app.routes))


def _say_what_this_process_admits(policy: Policy) -> None:
    """Log the admission `policy`: its numbers, and whether it refuses or only reports."""
    limits = policy.limits
    log.admission(
        in_flight=limits.in_flight,
        per_second=limits.per_second,
        burst=limits.burst,
        streams=limits.streams,
        enforced=policy.enforced,
    )


def _say_what_a_group_of_reads_runs(limits: reads.Limits) -> None:
    """Log what one `GET /reads` runs."""
    log.reads(
        part_bound_seconds=limits.part_bound_seconds,
        max_parts=limits.max_parts,
        part_concurrency=limits.part_concurrency,
    )


async def _say_what_this_deployment_authenticates(app: FastAPI, substrate: str) -> None:
    """Log whether the identity seam `app` serves with authenticates, at `WARNING` only when nobody
    has said that serving everybody is deliberate. The seam is `principal_for`, or what
    `app.dependency_overrides` puts in its place. `docs/adr/template/0004`."""
    resolver = app.dependency_overrides.get(principal_for, principal_for)
    principal = await resolved_without_a_credential(resolver)
    if principal is None:
        log.identity_verified()
    elif unauthenticated_is_acknowledged():
        log.identity_open_on_purpose(principal.tenant_id)
    else:
        log.identity_open(principal.tenant_id, substrate)
