from typing import Annotated, ClassVar, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_CLIENT_EVENTS: Final = 20

MAX_DRAWN_REQUESTS: Final = 1000
"""The most requests, and the most rounds, one first draw may report."""

MAX_DRAWN_BYTES: Final = 2**30
"""The most bytes the answers of one first draw may report."""

MAX_DRAW_MILLISECONDS: Final = 600_000
"""The longest one first draw may report: ten minutes."""

RouteId = Annotated[str, Field(max_length=200, pattern=r"^[A-Za-z0-9_$./(){}-]+$")]
ErrorName = Annotated[str, Field(max_length=100, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")]
RequestId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Status = Annotated[int, Field(ge=100, le=599)]


class ClientEvent(BaseModel):
    """One failure the browser saw, named rather than described. No field takes free text:
    the route is the router's template and the error is its class name."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    kind: Literal["uncaught", "caught", "query", "mutation", "build"]
    route: RouteId | None
    error: ErrorName
    status: Status | None
    request_id: RequestId | None


class FirstDraw(BaseModel):
    """How one screen's first draw went in the browser: the requests to the API it sent, writes
    included, in how many rounds, the bytes of their answers, and the time from the start of the
    navigation to the last answer. The browser reports a value past a bound as the bound.
    Anybody can post one: read it as a report, never as a measure of what the server did."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    kind: Literal["first_draw"]
    route: RouteId
    requests: Annotated[int, Field(ge=0, le=MAX_DRAWN_REQUESTS)]
    rounds: Annotated[int, Field(ge=0, le=MAX_DRAWN_REQUESTS)]
    bytes: Annotated[int, Field(ge=0, le=MAX_DRAWN_BYTES)]
    milliseconds: Annotated[int, Field(ge=0, le=MAX_DRAW_MILLISECONDS)]


class ClientEvents(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    events: Annotated[
        list[Annotated[ClientEvent | FirstDraw, Field(discriminator="kind")]],
        Field(min_length=1, max_length=MAX_CLIENT_EVENTS),
    ]
