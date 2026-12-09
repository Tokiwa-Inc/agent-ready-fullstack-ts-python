"""The query comment: the SQLCommenter comment that the connection of a block appends to each
query it sends, naming the process and the holder. `docs/adr/template/0040`."""

from collections.abc import Mapping
from typing import Any, final
from urllib.parse import quote

from app import units


def query_comment(pairs: Mapping[str, str]) -> str:
    """`/*key='value',...*/` in SQLCommenter's form: keys sorted, and each value URL-encoded with
    no character left as it is, so that no value ends the comment."""
    joined = ",".join(f"{key}='{quote(value, safe='')}'" for key, value in sorted(pairs.items()))
    return f"/*{joined}*/"


def with_comment(query: str, comment: str) -> str:
    """`query`, a space and `comment`, or `query` alone when it already ends in a comment."""
    return query if query.rstrip().endswith("*/") else f"{query} {comment}"


@final
class Commented:
    """The connection that a block yields. Each query it sends through `execute`, `executemany`,
    `fetch`, `fetchrow`, `fetchval`, `fetchmany`, `cursor`, `prepare` or `copy_from_query` carries
    a query comment: the holder as `route`, as `app.units.holder_name` gives it, and
    `application` when the process has one. Every other attribute is the connection's own, and
    sends no comment."""

    def __init__(self, conn: Any, application: str | None) -> None:
        self._conn: Any = conn
        self._application: str | None = application

    def _commented(self, query: str) -> str:
        pairs = {"route": units.holder_name()}
        if self._application is not None:
            pairs["application"] = self._application
        return with_comment(query, query_comment(pairs))

    async def execute(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return await self._conn.execute(self._commented(query), *args, **kwargs)

    async def executemany(self, command: str, args: Any, **kwargs: Any) -> Any:
        return await self._conn.executemany(self._commented(command), args, **kwargs)

    async def fetch(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return await self._conn.fetch(self._commented(query), *args, **kwargs)

    async def fetchrow(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return await self._conn.fetchrow(self._commented(query), *args, **kwargs)

    async def fetchval(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return await self._conn.fetchval(self._commented(query), *args, **kwargs)

    async def fetchmany(self, query: str, args: Any, **kwargs: Any) -> Any:
        return await self._conn.fetchmany(self._commented(query), args, **kwargs)

    async def prepare(self, query: str, **kwargs: Any) -> Any:
        return await self._conn.prepare(self._commented(query), **kwargs)

    async def copy_from_query(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return await self._conn.copy_from_query(self._commented(query), *args, **kwargs)

    def cursor(self, query: str, *args: Any, **kwargs: Any) -> Any:
        return self._conn.cursor(self._commented(query), *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)
