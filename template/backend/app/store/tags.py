"""The SQLCommenter tag on each query of a block: the process and the holder, so the database's
own tools group their load by the code that sent it. `docs/adr/template/0040`."""

from collections.abc import Mapping
from typing import Any, final
from urllib.parse import quote

from app import units


def sql_comment(tags: Mapping[str, str]) -> str:
    """`/*key='value',...*/` in SQLCommenter's form: keys sorted, and each value URL-encoded with
    no character left as it is, so that no value ends the comment."""
    pairs = ",".join(f"{key}='{quote(value, safe='')}'" for key, value in sorted(tags.items()))
    return f"/*{pairs}*/"


def tagged(query: str, comment: str) -> str:
    """`query`, a space and `comment`, or `query` alone when it already ends in a comment."""
    return query if query.rstrip().endswith("*/") else f"{query} {comment}"


@final
class Tagged:
    """The connection that a block yields. Each query it sends carries the holder as `route`, as
    `app.units.holder_name` gives it, and `application` when the process has one. Every other
    attribute is the connection's own."""

    def __init__(self, conn: Any, application: str | None) -> None:
        self._conn: Any = conn
        self._application: str | None = application

    def _tagged(self, query: str) -> str:
        tags = {"route": units.holder_name()}
        if self._application is not None:
            tags["application"] = self._application
        return tagged(query, sql_comment(tags))

    async def execute(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return await self._conn.execute(self._tagged(query), *args, **kwargs)

    async def executemany(self, command: str, args: Any, **kwargs: Any) -> Any:
        return await self._conn.executemany(self._tagged(command), args, **kwargs)

    async def fetch(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return await self._conn.fetch(self._tagged(query), *args, **kwargs)

    async def fetchrow(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return await self._conn.fetchrow(self._tagged(query), *args, **kwargs)

    async def fetchval(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return await self._conn.fetchval(self._tagged(query), *args, **kwargs)

    async def prepare(self, query: str, **kwargs: Any) -> Any:
        return await self._conn.prepare(self._tagged(query), **kwargs)

    def cursor(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return self._conn.cursor(self._tagged(query), *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)
