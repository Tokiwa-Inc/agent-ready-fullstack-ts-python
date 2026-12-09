"""A conditional part: a GET route that answers its read version as an `ETag`, and `304` with no
body when the caller already holds that version. `docs/adr/template/0042`.

The version comes from the project: a dependency that answers a value read in the request's
snapshot, which changes in the transaction that changes what the route answers. Two callers whose
answers can differ never share a version: `of_tenant` puts the tenant in it. The `ETag` also names
the build, so a deploy that changes what a route answers changes each `ETag`. The dependency runs
before the route, so a `304` reads no rows. In a group of reads, the client sends each part's
version as that part's `If-None-Match`: `app.reads` carries it. A conditional answer is never
stored by the browser: the client keeps it.
"""

import hashlib
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Final
from uuid import uuid4

from fastapi import Depends, FastAPI, Request, Response

ETAG: Final = "etag"

IF_NONE_MATCH: Final = "if-none-match"

NOT_STORED: Final = {"cache-control": "no-store"}


class NotModified(Exception):
    """The caller holds the version the route would answer."""

    def __init__(self, etag: str) -> None:
        super().__init__(etag)
        self.etag: str = etag


def of_tenant(tenant_id: str, version: str) -> str:
    """`version` of what `tenant_id` reads, as no other tenant's version can be."""
    return f"{hashlib.sha256(tenant_id.encode()).hexdigest()[:16]}.{version}"


def etag_of(build: str, version: str) -> str:
    """The `ETag` of `version` in `build`: a strong validator."""
    return f'"{hashlib.sha256(build.encode()).hexdigest()[:12]}.{version}"'


def named_versions(header: str | None) -> frozenset[str]:
    """Each validator an `If-None-Match` names, weak or strong."""
    if header is None:
        return frozenset()
    return frozenset(one.strip().removeprefix("W/") for one in header.split(",") if one.strip())


def conditional(version: Callable[..., Awaitable[str]]) -> Any:
    """The dependency of a conditional part, from `version`, itself a dependency. Raises
    `NotModified` when the request's `If-None-Match` names the version, and otherwise sets
    `ETag` and `Cache-Control: no-store` on the response."""

    async def check(
        request: Request, response: Response, current: Annotated[str, Depends(version)]
    ) -> None:
        etag = etag_of(request.app.state.build_identity, current)
        if etag in named_versions(request.headers.get(IF_NONE_MATCH)):
            raise NotModified(etag)
        response.headers[ETAG] = etag
        response.headers.update(NOT_STORED)

    return Depends(check)


async def _not_modified(_request: Request, refusal: Exception) -> Response:
    if not isinstance(refusal, NotModified):
        raise TypeError(f"{type(refusal).__name__} reached the handler of NotModified")
    return Response(status_code=304, headers={ETAG: refusal.etag, **NOT_STORED})


def instrument(app: FastAPI, service_version: str | None) -> None:
    """Answer `NotModified` as `304`, with the version and no body. Each `ETag` names
    `service_version`, or a value of this process alone when the deployment names none: then a
    `304` matches only on the instance that answered the version."""
    app.state.build_identity = service_version if service_version is not None else uuid4().hex
    app.add_exception_handler(NotModified, _not_modified)
