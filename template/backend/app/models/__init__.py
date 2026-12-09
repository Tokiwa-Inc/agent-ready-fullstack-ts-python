"""The shapes the contract is made of. Change one and run `make openapi`.

Import every shape as `from app.models import X`. The modules are layered: `shared` imports
nothing, and `LAYERS` in `tests/models/layers.py` says what each other module may import.
`docs/adr/template/0007`.
"""

from app.models.client_events import (
    MAX_CLIENT_EVENTS as MAX_CLIENT_EVENTS,
    MAX_DRAW_MILLISECONDS as MAX_DRAW_MILLISECONDS,
    MAX_DRAWN_BYTES as MAX_DRAWN_BYTES,
    MAX_DRAWN_REQUESTS as MAX_DRAWN_REQUESTS,
    ClientEvent as ClientEvent,
    ClientEvents as ClientEvents,
    ErrorName as ErrorName,
    FirstDraw as FirstDraw,
    RequestId as RequestId,
    RouteId as RouteId,
    Status as Status,
)
from app.models.failures import (
    SAID as SAID,
    Cause as Cause,
    Failure as Failure,
    Said as Said,
    StoredCause as StoredCause,
)
from app.models.jobs import (
    Job as Job,
    JobState as JobState,
    JsonObject as JsonObject,
)
from app.models.reads import (
    AnsweredPart as AnsweredPart,
    LeftBecause as LeftBecause,
    LeftPart as LeftPart,
    Reads as Reads,
)
from app.models.shared import (
    ID_MAX as ID_MAX,
    NAME_MAX as NAME_MAX,
    PAGE_BYTES as PAGE_BYTES,
    PAGE_MAX as PAGE_MAX,
    ErrorBody as ErrorBody,
    Id as Id,
    Name as Name,
    at_most as at_most,
)
from app.models.tasks import (
    TITLE_MAX as TITLE_MAX,
    CreateTaskBody as CreateTaskBody,
    Task as Task,
    TaskPage as TaskPage,
    Title as Title,
    UpdateTaskBody as UpdateTaskBody,
)
