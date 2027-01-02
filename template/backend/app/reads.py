"""Reads in a group: `GET /reads` answers each of its parts as the part's own route answers it
alone.

The template owns this module and updates it. The numbers are the project's, in
`app/read_limits.py`, and a deployment may replace each one: `wiring.build_reads`.
`docs/adr/template/0029`.

**A part is a GET route that declares it**, with `openapi_extra=PART`. `openapi.json` names it
with `x-part`, and the frontend sends only those paths in a group.

**Each part is a request of its own, in this process.** It passes every middleware the app has,
so it is admitted, recorded, logged and bounded as it would be alone. It carries the credential
and the request id of its group. It is a unit of work of its own, which takes its own connection
and gives it back. The group gives its own connection back before its parts start. So a group
holds at most `part_concurrency` connections, and none between parts.

**A part may name the read version its caller holds.** `versions` holds one validator for each
path, or an empty string for a path whose caller holds none. A part gets its validator as its own
`If-None-Match`, so a conditional part answers `304` in the group as it does alone.
`docs/adr/template/0042`.

**A part that cannot answer in its group leaves it**, and the client sends it again, alone: a part
past `part_bound_seconds`, a path that is not a part, a part past `max_parts`, and a part whose
answer does not fit under the ceiling of the response. `part left its group` names each one.

**A part that raises answers the `500` it answers alone**, in its group, and the group answers
`200`. `part failed` names its route and holds the traceback.
"""

import asyncio
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, get_args
from urllib.parse import unquote

from fastapi import FastAPI, Request, Response
from fastapi.routing import APIRoute, iter_route_contexts
from starlette.routing import Match
from starlette.types import Message, Scope

from app import log, response_limits, units, waits
from app.models.reads import AnsweredPart, LeftBecause, LeftPart
from app.refusal import GroupTooLarge, VersionsUnmatched

_X_PART: Final = "x-part"

PART: Final = {_X_PART: True}
"""The `openapi_extra` of a GET route that may answer in a group. A route declares it alone, or
merged into its own `openapi_extra`."""

_X_SOURCE: Final = "x-source"


def sources(*names: str) -> dict[str, list[str]]:
    """The `openapi_extra` that names each stored source a part reads, merged with `PART`:
    `openapi_extra=PART | sources("tasks")`. A server event about a source reads each part that
    names it again. Raises `ValueError` on no name, or a name twice. `docs/adr/template/0030`."""
    if not names or len(set(names)) != len(names):
        raise ValueError(f"a part names each of its sources once, and at least one: {names}")
    return {_X_SOURCE: sorted(names)}


GROUP_REASON: Final = "a group of reads holds the answer of each of its parts"

VALIDATOR_AT_MOST: Final = 200
"""The most characters of one validator in `versions`."""

PATHS_AT_MOST: Final = 256
"""The most paths one `GET /reads` names. A group past it is refused with `422`."""

_CARRIED: Final = ("asgi", "http_version", "scheme", "server", "client")

_NOT_CARRIED: Final = (b"content-length", b"x-request-id", b"if-none-match")

_ENVELOPE: Final = (b'{"parts":[', b"]}")

_NOT_IN_A_PART: Final = (b"content-length", b"set-cookie", b"set-cookie2")
"""The headers a part's answer never carries. `answer` sends each `set-cookie` of a part on the
response of `/reads` instead."""


@dataclass(frozen=True)
class Limits:
    """What one `GET /reads` runs: each part within `part_bound_seconds`, at most `max_parts`
    parts, and `part_concurrency` parts at once."""

    part_bound_seconds: float
    max_parts: int
    part_concurrency: int

    def __post_init__(self) -> None:
        if min(self.max_parts, self.part_concurrency) < 1 or not (
            math.isfinite(self.part_bound_seconds) and self.part_bound_seconds > 0
        ):
            raise ValueError(
                f"{self} reads nothing: each count is at least one, and the bound is above zero"
            )
        if self.longest_seconds() >= waits.REQUEST_BUDGET_SECONDS:
            raise ValueError(
                f"{self} may take {self.longest_seconds()} s, and a request has a bound under "
                f"{waits.REQUEST_BUDGET_SECONDS} s"
            )

    def longest_seconds(self) -> float:
        """The longest a group of `max_parts` parts takes, `part_concurrency` at a time."""
        return math.ceil(self.max_parts / self.part_concurrency) * self.part_bound_seconds


def part_bound(seconds: float) -> asyncio.Timeout:
    """The bound of one part, from its turn: a part that it ends leaves its group. The test suites
    replace it, so no clock ends a part of theirs. `docs/adr/template/0048`."""
    return asyncio.timeout(seconds)


def instrument(app: FastAPI, limits: Limits) -> None:
    """Keep `limits` on `app.state.read_limits`, for `answer` and for the lifespan."""
    app.state.read_limits = limits


@dataclass(frozen=True)
class _Outcome:
    answer: AnsweredPart | LeftPart
    route: str | None
    cookies: tuple[bytes, ...] = ()


async def answer(request: Request, paths: Sequence[str], versions: Sequence[str]) -> Response:
    """The answer of each part `paths` names, in their order, under the ceiling of the response.
    Each part gets the validator at its index in `versions` as its `If-None-Match`. Raises
    `VersionsUnmatched` when `versions` is neither empty nor as long as `paths`.
    A part that raises answers the `500` that the app sends for it alone, and writes `part failed`.
    Sends each `set-cookie` of each part that answered as a header of the group, in order. Writes one `part left its group` line for each route and
    reason of the parts that left. Raises `GroupTooLarge` when the ceiling cannot name each path
    as a part that left."""
    if versions and len(versions) != len(paths):
        raise VersionsUnmatched
    validators = list(versions) if versions else [""] * len(paths)
    limits: Limits = request.app.state.read_limits
    ceiling = response_limits.ceiling_of(request)
    if sum(map(len, _ENVELOPE)) + len(paths) * _LEFT_AT_MOST > ceiling:
        raise GroupTooLarge
    response_limits.allow(request, max_bytes=ceiling, reason=GROUP_REASON)
    await units.return_the_connection("the parts of a group of reads")
    at_once = asyncio.Semaphore(limits.part_concurrency)
    async with asyncio.TaskGroup() as group:
        tasks = [
            group.create_task(
                _part(request, path, validators[index], limits.part_bound_seconds, at_once)
            )
            for index, path in enumerate(paths[: limits.max_parts])
        ]
    past_the_cap = [_Outcome(_left("past the cap"), None) for _ in paths[limits.max_parts :]]
    outcomes = _within([task.result() for task in tasks] + past_the_cap, ceiling)
    left = Counter(
        (outcome.route, outcome.answer.reason)
        for outcome in outcomes
        if isinstance(outcome.answer, LeftPart)
    )
    for (route, reason), parts in left.items():
        log.part_left(route=route, reason=reason, parts=parts)
    body = b",".join(outcome.answer.model_dump_json().encode() for outcome in outcomes)
    opening, closing = _ENVELOPE
    response = Response(opening + body + closing, media_type="application/json")
    response.raw_headers.extend(
        (b"set-cookie", cookie) for outcome in outcomes for cookie in outcome.cookies
    )
    return response


async def _part(
    request: Request, path: str, validator: str, bound_seconds: float, at_once: asyncio.Semaphore
) -> _Outcome:
    scope = _scope_of(request, path, validator)
    route = _part_route(request.app, scope)
    if route is None:
        return _Outcome(_left("not a part"), None)
    held = _Held()
    async with at_once:
        bound = part_bound(bound_seconds)
        try:
            async with bound:
                with waits.in_a_part():
                    await request.app(scope, _no_body, held.send)
        except Exception as failed:
            if isinstance(failed, TimeoutError) and bound.expired():
                return _Outcome(_left("timed out"), route)
            if not held.failed_whole():
                raise
            log.part_failed(route=route, error=failed)
    return _Outcome(held.answered(), route, tuple(held.cookies))


def _scope_of(request: Request, path: str, validator: str) -> Scope:
    parent = request.scope
    root = parent.get("root_path", "")
    route_path, _, query = path.partition("?")
    headers = [(name, value) for name, value in parent["headers"] if name not in _NOT_CARRIED]
    request_id = log.current_request_id()
    if request_id is not None:
        headers.append((b"x-request-id", request_id.encode()))
    if validator:
        headers.append((b"if-none-match", validator.encode("latin-1")))
    return {
        **{key: parent[key] for key in _CARRIED if key in parent},
        "type": "http",
        "method": "GET",
        "root_path": root,
        "path": root + unquote(route_path),
        "raw_path": (root + route_path).encode(),
        "query_string": query.encode(),
        "headers": headers,
        "state": {},
    }


def _part_route(app: FastAPI, scope: Scope) -> str | None:
    for context in iter_route_contexts(app.routes):
        match, _ = context.matches(scope)
        if match is Match.FULL:
            route = context.original_route
            declared = (
                isinstance(route, APIRoute)
                and route.openapi_extra is not None
                and route.openapi_extra.get(_X_PART) is True
            )
            return context.path if declared else None
    return None


async def _no_body() -> Message:
    return {"type": "http.request", "body": b"", "more_body": False}


class _Held:
    """One part's response, held whole."""

    def __init__(self) -> None:
        self._status: int | None = None
        self._headers: dict[str, str] = {}
        self._body: bytearray = bytearray()
        self._complete: bool = False
        self.cookies: list[bytes] = []
        """Each `set-cookie` the part sent, in order."""

    async def send(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self._status = message["status"]
            self.cookies = [
                value for name, value in message.get("headers", []) if name.lower() == b"set-cookie"
            ]
            self._headers = {
                name.decode("latin-1").lower(): value.decode("latin-1")
                for name, value in message.get("headers", [])
                if name.lower() not in _NOT_IN_A_PART
            }
        elif message["type"] == "http.response.body":
            self._body.extend(message.get("body", b""))
            self._complete = not message.get("more_body", False)

    def failed_whole(self) -> bool:
        """Whether the part sent a whole `500`: what the app's server-error handling sends before
        it raises the error again."""
        return self._status == 500 and self._complete

    def answered(self) -> AnsweredPart:
        if self._status is None or not self._complete:
            raise RuntimeError("a part of GET /reads ended without its whole response")
        return AnsweredPart(
            kind="answered",
            status=self._status,
            headers=self._headers,
            body=self._body.decode("utf-8"),
        )


def _left(reason: LeftBecause) -> LeftPart:
    return LeftPart(kind="left", reason=reason)


def _bytes(answer: AnsweredPart | LeftPart) -> int:
    """The bytes of `answer` as the group sends it: UTF-8, not characters."""
    return len(answer.model_dump_json().encode())


_LEFT_AT_MOST: Final = max(_bytes(_left(reason)) + 1 for reason in get_args(LeftBecause))


def _within(outcomes: Sequence[_Outcome], ceiling: int) -> list[_Outcome]:
    """`outcomes`, with each answer that does not fit under `ceiling` replaced by a part that left
    as too large. Each later outcome keeps room to leave."""
    room = ceiling - sum(map(len, _ENVELOPE))
    kept: list[_Outcome] = []
    for index, outcome in enumerate(outcomes):
        later = (len(outcomes) - index - 1) * _LEFT_AT_MOST
        size = _bytes(outcome.answer) + 1
        if isinstance(outcome.answer, AnsweredPart) and size + later > room:
            outcome = _Outcome(_left("too large"), outcome.route)
            size = _bytes(outcome.answer) + 1
        room -= size
        kept.append(outcome)
    return kept
