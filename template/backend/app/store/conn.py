"""How a connection is named, and which schema it points at.

`Conn` is the whole surface `ddl.py` and `migrate.py` need, so `apply()` is drivable by a
fake in a test with no Postgres in it.

The schema is the other half. This project's DDL is written **unqualified** for legibility,
which is only safe because the schema is selected on the connection: one place to get right
rather than one per statement. It is set to this project's schema **alone**, never
`app, public` — with `public` on the path, `CREATE TABLE IF NOT EXISTS tasks` would find
some other component's `tasks` and skip, which is silent corruption rather than an error.
"""

import hashlib
import os
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, runtime_checkable
from urllib.parse import parse_qsl, urlsplit

type PasswordProvider = Callable[[], str | Awaitable[str]]

DEFAULT_SCHEMA = "app"
"""Never `public`. Two things sharing `public` collide on the first table name they agree on."""

SCHEMA_ENV = "DB_SCHEMA"

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,55}$")
"""56 characters, not Postgres' 63. `roles.py` derives `<schema>_owner` from this name,
and an identifier over 63 bytes is *truncated* rather than refused -- so two schemas long
enough to collide after truncation would silently share a role."""
_SETTING = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)?$")


class InvalidSchemaName(ValueError):
    """`DB_SCHEMA` is not a plain lowercase identifier.

    The name is interpolated into DDL — no driver parameterises an identifier — so it is
    validated at the boundary rather than escaped and hoped for.
    """


class InvalidSettingName(ValueError):
    """A setting name is not a lowercase SQL GUC identifier."""


@runtime_checkable
class Conn(Protocol):
    """The methods the schema work needs. asyncpg's `Connection` satisfies it."""

    async def execute(self, query: str, *args: Any) -> Any: ...

    async def fetchval(self, query: str, *args: Any) -> Any: ...


def resolve_schema(name: str | None = None) -> str:
    """The validated schema name: the argument, else `DB_SCHEMA`, else `app`."""
    resolved = name if name is not None else os.environ.get(SCHEMA_ENV, DEFAULT_SCHEMA)
    if not _IDENT.match(resolved):
        raise InvalidSchemaName(
            f"{SCHEMA_ENV}={resolved!r}: expected a lowercase identifier matching "
            f"{_IDENT.pattern} (letters, digits and underscore, 56 max so that "
            f"the role names derived from it fit in Postgres' 63)"
        )
    return resolved


def application_name(schema: str | None, *, serves_requests: bool) -> str:
    """What each connection of this process names itself to Postgres: the schema, then `web`
    for a process that answers HTTP requests or `worker` for one that does not."""
    return f"{resolve_schema(schema)} {'web' if serves_requests else 'worker'}"


def quote_ident(name: str) -> str:
    """Quote a validated identifier, so a schema named like a keyword still works."""
    return f'"{name}"'


def quote_literal(value: str) -> str:
    """Single-quote a string literal for SQL `SET LOCAL` under `standard_conforming_strings`."""
    if "\x00" in value:
        raise ValueError("SQL string literal cannot contain NUL bytes")
    return "'" + value.replace("'", "''") + "'"


def search_path_sql(schema: str | None = None) -> str:
    """`SET search_path` to this project's schema alone. See the module docstring for alone."""
    return f"SET search_path TO {quote_ident(resolve_schema(schema))}"


def local_search_path_sql(schema: str | None = None) -> str:
    """`SET LOCAL search_path` to this project's schema alone for the current transaction."""
    return f"SET LOCAL search_path TO {quote_ident(resolve_schema(schema))}"


type Setting = tuple[str, str]
"""A setting's name, and the value a transaction gives it."""


def _setting_name(name: str) -> str:
    if len(name) > 63 or _SETTING.fullmatch(name) is None:
        raise InvalidSettingName(name)
    return name


def local_setting_sql(name: str, value: str) -> str:
    """`SET LOCAL` for one validated GUC, literal-quoted without parameters."""
    return f"SET LOCAL {_setting_name(name)} = {quote_literal(value)}"


def local_settings_sql(settings: Sequence[Setting]) -> str:
    """One `SELECT set_config(name, value, true), ...` statement that sets each of `settings` for
    the current transaction, literal-quoted without parameters. For a direct connection only.
    Raises `InvalidSettingName` for a name that is not a setting's, and `ValueError` for no
    settings. `docs/adr/template/0040`."""
    if not settings:
        raise ValueError("a statement that sets settings needs at least one")
    calls = (
        f"set_config({quote_literal(_setting_name(name))}, {quote_literal(value)}, true)"
        for name, value in settings
    )
    return "SELECT " + ", ".join(calls)


def _target_key(dsn: str) -> tuple[str, int, str]:
    parsed = urlsplit(dsn.strip())
    host = (parsed.hostname or "").lower() or dict(parse_qsl(parsed.query)).get("host", "")
    return (host, parsed.port or 5432, parsed.path.lstrip("/"))


def same_target(first: str, second: str) -> bool:
    """Return whether two Postgres URIs target the same host, port, and database."""
    return _target_key(first) == _target_key(second)


def migration_lock(schema: str | None = None) -> int:
    """The advisory lock key that serialises migrations, derived from the schema name.

    Derived rather than a literal, and from the schema rather than the project, because an
    advisory lock key is global to the *database*: two deployments sharing one database are
    distinguished by their schema and nothing else, so keying the lock to a constant would
    make each one wait on the other's migration for no reason. Keying it to the schema also
    means the number cannot drift between releases, which is the property a literal is
    usually protecting.
    """
    digest = hashlib.sha256(f"{resolve_schema(schema)}.migrate".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)
