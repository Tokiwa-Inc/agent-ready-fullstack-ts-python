"""Each HTTP request is one unit of work of `app.units`, named by its method and the template of
its route. `docs/adr/template/0034`, `0040`."""

import functools
from typing import Final

from fastapi import FastAPI, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import log
from app.units import unit

METHODS: Final = frozenset(
    {"CONNECT", "DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT", "TRACE"}
)
"""The HTTP methods a holder names as they are. Any other is `_OTHER`, as OpenTelemetry names it."""


class UnitPerRequest:
    """The middleware `instrument` adds."""

    def __init__(self, app: ASGIApp) -> None:
        self._app: ASGIApp = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        request = Request(scope)

        @functools.cache
        def route() -> str:
            method = request.method if request.method in METHODS else "_OTHER"
            return f"{method} {log.route_answering(request)}"

        async with unit(route, reads_a_snapshot=True) as opened:

            async def giving_back(message: Message) -> None:
                if message["type"] == "http.response.start":
                    await opened.finish()
                await send(message)

            await self._app(scope, receive, giving_back)


def instrument(app: FastAPI) -> None:
    """Make each HTTP request that `app` serves one unit of work, which gives its connection
    back before its response starts. A block after that, as in a body that streams, runs on a
    connection of its own. Each request reads through a snapshot until it writes. A part of
    `GET /reads` is a request of its own, so it is a unit of its own. Call it after
    `request_events.instrument`, so the request event uses the connection that the request
    holds."""
    app.add_middleware(UnitPerRequest)
