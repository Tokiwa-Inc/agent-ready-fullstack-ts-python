"""The routes that may answer without resolving a tenant.

Which ones is a list in the route guarantee's test, rather than a mark here.
`docs/adr/template/0004` says why an exemption is a list and never a decorator.
"""

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from app import log, reads
from app.deps import database_of
from app.models.client_events import ClientEvent, ClientEvents
from app.models.reads import Reads
from app.refusal import GroupTooLarge, VersionsUnmatched, responses

router = APIRouter()


@router.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    """That this process is answering, for whatever decides whether to route to it.

    Liveness rather than readiness: the lifespan verifies the substrate and refuses to start
    without it. Out of the schema because the frontend never calls it, and `openapi.json`
    describes the API rather than the infrastructure around it.
    """
    return {"status": "ok"}


@router.get("/ready", include_in_schema=False)
async def ready(request: Request) -> dict[str, str]:
    """That this process can serve: its substrate answers and its schema is the one it was built
    for. Raises otherwise, which a readiness probe reads as not ready."""
    await database_of(request).check()
    return {"status": "ready"}


@router.post("/client-events", status_code=204)
async def record_client_events(request: Request, body: ClientEvents) -> Response:
    """Failures the browser saw, written to this process's log, and first draws, added to its
    metrics when telemetry is on. Public, and so untrusted: no event takes free text.
    `docs/adr/template/0011` and `docs/adr/template/0019`."""
    first_draws = request.app.state.first_draws
    for event in body.events:
        if isinstance(event, ClientEvent):
            log.client_event(event)
        elif first_draws is not None:
            first_draws(event)
    return Response(status_code=204)


@router.get("/reads", response_model=Reads, responses=responses(GroupTooLarge, VersionsUnmatched))
async def read_parts(
    request: Request,
    part: Annotated[list[str], Query(min_length=1, max_length=reads.PATHS_AT_MOST)],
    version: Annotated[
        list[Annotated[str, Query(max_length=reads.VALIDATOR_AT_MOST, pattern=r"^[!-~]*$")]],
        Query(default_factory=list, max_length=reads.PATHS_AT_MOST),
    ],
) -> Response:
    """The answer of each `part`, in order, as its route answers it alone. Requires nothing
    itself: each part carries the credential of this request to its own route. A part that cannot
    answer in the group answers `left`. `version` names the read version the caller holds of each
    part, or an empty string for none. `docs/adr/template/0029` and `docs/adr/template/0042`."""
    return await reads.answer(request, part, version)
