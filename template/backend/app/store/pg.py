"""`Database` and `TaskStore` over asyncpg.

**The search path and bounds match the pooling mode.** In `direct` mode they are startup
parameters on the session. In `transaction` mode the wrapper omits startup parameters on pooled
connections; `ALTER ROLE ... SET` sets the role default while `SET LOCAL` sets `search_path`,
timeouts, tenant, and acting inside each transaction. `docs/adr/template/0039`.

**One statement sets the tenant and who acts.** On a direct connection it is one
`SELECT set_config(..., true)`. Behind a transaction pooler it is a `; `-joined `SET LOCAL` script,
which PgBouncer, Cloud SQL Managed Pooling, and AWS RDS Proxy do not pin. Both quote with
`quote_literal`. `docs/adr/template/0017`, `0039`, `0040`.

**A pooled connection carries no session state.** The pool sends nothing as a connection goes
back. `docs/adr/template/0040`.

**Each query of a block names its holder.** The connection that a block yields appends a query
comment. `docs/adr/template/0040`.

**The pool size comes from `budget.py`.** Direct mode reads Postgres `max_connections` once via
`server_limits` and checks the budget. Transaction mode uses the declared client pool size
(`DATABASE_POOL_SIZE`) without sizing from Postgres server limits, clears prepared statements
(`statement_cache_size=0`), and requires a direct `listen_dsn` for `LISTEN`.
`docs/adr/template/0022`, `0039`.

**A connection that ends while it is lent is `ConnectionLost`.** asyncpg names the end in several
ways: `ConnectionDoesNotExistError` during a statement, and an `InterfaceError` that says the
connection went back to the pool once it ended between statements. So the pool reads whether the
connection ended, and not the type of the error.

**Every wait has a bound.** A statement, an answer, a transaction left idle, and a wait for a
connection each raise once `Timeouts` says so. `docs/deployment.md` says why a platform's
request timeout is not one of them.

**No environment variable is read here.** The DSN, pooling mode, schema, and callbacks are
constructor arguments and `wiring.py` is the only reader, which is what lets one process hold
two of these at once — what the contract suite does.
"""

import asyncio
import json
import math
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Final, Literal
from uuid import UUID, uuid4

from anyio import CancelScope

from app import log, units
from app.audit_events import (
    AuditEventPage,
    RecordedAuditEvent,
    RequestEvent,
    current_actor,
)
from app.deployment import DIRECT_POOLING, TRANSACTION_POOLING
from app.locations import TASKS
from app.models.jobs import Job, JsonObject
from app.models.tasks import CreateTaskBody, Task, TaskPage, UpdateTaskBody
from app.store import (
    AuditEvents,
    Checked,
    Connections,
    DatabaseUnavailable,
    Jobs,
    NoSuchAuditEvent,
    TaskStore,
    TenantUnset,
    numbered,
)
from app.store.acting import acting, local_tenant_and_acting_sql, tenant_and_acting
from app.store.budget import ConnectionBudget, Draws, budgeted, pooled_budget, server_limits
from app.store.conn import (
    PasswordProvider,
    local_search_path_sql,
    local_setting_sql,
    local_settings_sql,
    quote_literal,
    resolve_schema,
    same_target,
)
from app.store.ddl import ACTING_GUCS, TENANT_GUC
from app.store.jobs import (
    Kinds,
    LeaseLost,
    asker,
    digest_of,
    encoded,
    fence,
    handler_of,
    refuse_another_input,
    refuse_another_tenant,
    stored_cause,
)
from app.store.loads import Loader, loader_of
from app.store.locations import AUDIT_EVENTS, JOBS
from app.store.migrate import check, schema_version
from app.store.paging import fetch_page
from app.store.query_comments import Commented
from app.store.timeouts import TIMEOUTS, Timeouts, milliseconds
from app.units import HOLDS, Holder, Need, Opened, Switched

_TASKS = "SELECT id, title, done, seq FROM tasks"
_TASKS_BEFORE = "SELECT id, title, done, seq FROM tasks WHERE seq < $1"
_SEQ_OF_TASK = "SELECT seq FROM tasks WHERE id = $1"

_VERSION_OF_TASKS = (
    "SELECT coalesce((SELECT version::text FROM read_versions WHERE source = 'tasks'), 'unwritten')"
)
_CREATE = "INSERT INTO tasks (id, tenant_id, title) VALUES ($1, $2, $3) RETURNING id, title, done"
_UPDATE = "UPDATE tasks SET done = $2 WHERE id = $1 RETURNING id, title, done"
_REMOVE = "DELETE FROM tasks WHERE id = $1 RETURNING id"
_RECORD = (
    "INSERT INTO audit_events (tenant_id, actor_issuer, actor_subject, actor_name, "
    "on_behalf_of_issuer, on_behalf_of_subject, on_behalf_of_name, method, route, status, "
    "resource_ids, fields, request_id, trace_id) "
    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, '{}', $12, $13)"
)
_AUDIT_EVENTS = (
    "SELECT seq, tenant_id, recorded_at, actor_issuer, actor_subject, actor_name, "
    "on_behalf_of_issuer, on_behalf_of_subject, on_behalf_of_name, action, outcome, "
    "resource_type, method, route, status, resource_ids, fields, request_id, trace_id "
    "FROM audit_events WHERE seq > $1"
)
_AN_AUDIT_EVENT = "SELECT EXISTS (SELECT 1 FROM audit_events WHERE seq = $1)"
_ASK_CLAIM = (
    "INSERT INTO job_claims (id, tenant_id, kind, key_digest) VALUES ($1, $2, $3, $4) "
    "ON CONFLICT (tenant_id, kind, key_digest) "
    "WHERE state = 'ready' AND key_digest IS NOT NULL "
    "DO UPDATE SET key_digest = EXCLUDED.key_digest RETURNING id"
)
_ASK_JOB = (
    "INSERT INTO jobs (id, tenant_id, kind, input, actor_issuer, actor_subject, actor_name, "
    "on_behalf_of_issuer, on_behalf_of_subject, on_behalf_of_name) "
    "VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7, $8, $9, $10) "
    "RETURNING id, kind, state, outcome, failure"
)
WAKE: Final = "SELECT pg_notify($1, '')"
_A_JOB = "SELECT id, kind, state, outcome, failure FROM jobs WHERE id = $1"
_A_WAITING_JOB = "SELECT id, kind, state, outcome, failure, input FROM jobs WHERE id = $1"
_HOLD_CLAIM = (
    "SELECT 1 FROM job_claims WHERE id = $1 AND token = $2 "
    "AND state = 'running' AND lease_ends > now() FOR KEY SHARE"
)


class AcquireTimedOut(DatabaseUnavailable):
    """No connection came to a request within `Timeouts.acquire`: every one stayed in use, or a
    new one did not open in time."""


class ConnectionRefused(DatabaseUnavailable):
    """A new connection did not open: the server holds as many as it allows, it is starting or
    stopping, or nothing answers at its address."""


class ConnectionLost(DatabaseUnavailable):
    """A lent connection ended during a unit of work: the server stopped or ended the session, or
    the network dropped it. The unit may have committed. A transaction left idle past
    `Timeouts.idle_in_transaction` ends this way too."""


class ListenRequiresDirectConnection(RuntimeError):
    """`LISTEN`/`NOTIFY` needs a direct `listen_dsn` distinct from `dsn` in transaction pooling."""


type Pooling = Literal["direct", "transaction"]
DEFAULT_IDLE_LIFETIME: Final = 60.0


class SessionStateKept(RuntimeError):
    """A connection went back to the pool keeping state past its transaction, which the message
    names. `docs/adr/template/0040`."""


_SCOPE_SETTINGS: Final = ", ".join(quote_literal(name) for name in (TENANT_GUC, *ACTING_GUCS))

_SESSION_STATE: Final = f"""SELECT array_remove(ARRAY[
  (SELECT 'setting ' || string_agg(name, ', ') FROM pg_settings
     WHERE source = 'session' AND setting IS DISTINCT FROM reset_val),
  (SELECT 'setting ' || string_agg(name, ', ') FROM unnest(ARRAY[{_SCOPE_SETTINGS}]) AS name
     WHERE coalesce(current_setting(name, true), '') <> ''),
  (SELECT 'role ' || current_user WHERE current_user <> session_user),
  (SELECT 'LISTEN ' || string_agg(channel, ', ') FROM pg_listening_channels() AS channel),
  (SELECT 'advisory lock ' || count(*) FROM pg_locks
     WHERE locktype = 'advisory' AND pid = pg_backend_pid() HAVING count(*) > 0),
  (SELECT 'cursor ' || string_agg(name, ', ') FROM pg_cursors WHERE name <> ''),
  (SELECT 'prepared statement ' || string_agg(name, ', ') FROM pg_prepared_statements
     WHERE from_sql),
  (SELECT 'temporary table ' || string_agg(relname, ', ') FROM pg_class
     WHERE relnamespace = pg_my_temp_schema())
], NULL)"""


async def _send_nothing(_conn: Any) -> None:
    """Send nothing as a connection goes back. asyncpg still rolls back a transaction left open,
    first."""


async def _refuse_session_state(conn: Any) -> None:
    """Raise `SessionStateKept` when the connection going back keeps session state. One statement
    for each return: what a test of the store runs, and no deployment."""
    kept = await conn.fetchval(_SESSION_STATE)
    if kept:
        raise SessionStateKept(f"a connection went back to the pool keeping {'; '.join(kept)}")


def _validate_listen_config(
    listen_dsn: str | None, listen_password: PasswordProvider | None
) -> None:
    if listen_dsn == "":
        raise ValueError("listen_dsn cannot be empty")
    if listen_password is not None and listen_dsn is None:
        raise ValueError("listen_password requires listen_dsn")


def _validate_pool_config(
    pooling: Pooling,
    min_size: int,
    draws: Draws,
    idle_lifetime: float,
    listen_dsn: str | None,
    listen_password: PasswordProvider | None,
) -> None:
    if pooling not in (DIRECT_POOLING, TRANSACTION_POOLING):
        raise ValueError(f"unknown pooling mode: {pooling!r}")
    if pooling == TRANSACTION_POOLING and draws.pool is None:
        raise ValueError("transaction pooling requires a positive draws.pool")
    if min_size < 0:
        raise ValueError(f"min_size must be non-negative, got {min_size!r}")
    if not math.isfinite(idle_lifetime) or idle_lifetime < 0:
        raise ValueError(f"idle_lifetime must be non-negative and finite, got {idle_lifetime!r}")
    _validate_listen_config(listen_dsn, listen_password)


def _build_transaction_prefix(pooling: Pooling, schema: str, timeouts: Timeouts) -> tuple[str, ...]:
    if pooling == DIRECT_POOLING:
        return ()
    return (
        local_search_path_sql(schema),
        local_setting_sql("statement_timeout", milliseconds(timeouts.statement)),
        local_setting_sql(
            "idle_in_transaction_session_timeout",
            milliseconds(timeouts.idle_in_transaction),
        ),
    )


def _driver() -> Any:
    """asyncpg, declared as the untyped boundary it is and imported where it is needed.

    It ships no annotations, so every `Connection` and `Pool` reached through it is unknown to
    the type checker. Saying `Any` once, here, is what keeps that from becoming a suppression
    at each call site — and `AGENTS.md` bans the spelling of a suppression outright.

    Imported inside the function so that importing this module costs nothing on a process that
    never opens a connection. A project that deletes asyncpg still starts without telemetry;
    with telemetry, `app.telemetry` imports asyncpg through its instrumentation.
    """
    import asyncpg

    return asyncpg


async def _returned(pool: Any, conn: Any, within: float) -> None:
    """Give `conn` back to `pool`. A connection the pool cannot reset is ended, its slot opens a
    new one, and the line `connection not reset` names the driver's error. The unit of work it
    served stands."""
    try:
        with CancelScope(shield=True):
            await pool.release(conn, timeout=within)
    except failed_on_a_connection() as failed:
        log.connection_not_reset(type(failed).__name__)


def _who_acts() -> tuple[str, ...]:
    return acting(current_actor(), log.current_request_id(), log.current_trace_id())


def _refused_by_the_server() -> tuple[type[BaseException], ...]:
    """What a new connection raises when it does not open: the server refuses it, a session ends
    before the pool lends it, or the socket does not connect. A wrong password, missing role, or
    missing database is none of these: no retry fixes it."""
    asyncpg = _driver()
    return (
        asyncpg.TooManyConnectionsError,
        asyncpg.CannotConnectNowError,
        asyncpg.AdminShutdownError,
        asyncpg.CrashShutdownError,
        asyncpg.PostgresConnectionError,
        OSError,
    )


def failed_on_a_connection() -> tuple[type[BaseException], ...]:
    """What a statement raises from the driver or the socket. Each is `ConnectionLost` when the
    connection ended with it. The first statement on a pooled session that Postgres ended before
    the driver read its end raises `InternalClientError`."""
    asyncpg = _driver()
    return (
        asyncpg.PostgresError,
        asyncpg.InterfaceError,
        asyncpg.InternalClientError,
        OSError,
    )


def _ended_but_still_lent(conn: Any) -> bool:
    """Whether Postgres ended this pooled connection while the pool still lends it. One the pool
    took back is detached, with `_con` set to `None`, and is not."""
    return conn._con is not None and conn.is_closed()


def _ended(conn: Any) -> bool:
    """Whether this lent connection ended. asyncpg detaches a lent connection that ends between
    statements, so a detached one ended too."""
    return conn._con is None or conn.is_closed()


def _task(row: Any) -> Task:
    return TASKS.read({"id": str(row["id"]), "title": row["title"], "done": row["done"]})


def actor_of(row: Any) -> dict[str, object]:
    """The fields of the actor that the `actor_*` and `on_behalf_of_*` columns of `row` name, for
    a read of the row to build. The actor it acted for is `None` when all three of its columns are
    null."""
    acted_for = (
        row["on_behalf_of_issuer"],
        row["on_behalf_of_subject"],
        row["on_behalf_of_name"],
    )
    return {
        "issuer": row["actor_issuer"],
        "subject": row["actor_subject"],
        "name": row["actor_name"],
        "on_behalf_of": None
        if acted_for == (None, None, None)
        else dict(zip(("issuer", "subject", "name"), acted_for, strict=True)),
    }


def _recorded(row: Any) -> RecordedAuditEvent:
    return AUDIT_EVENTS.read(
        {
            "tenant_id": row["tenant_id"],
            "recorded_at": row["recorded_at"],
            "actor": actor_of(row),
            "action": row["action"],
            "outcome": row["outcome"],
            "resource_type": row["resource_type"],
            "method": row["method"],
            "route": row["route"],
            "status": row["status"],
            "resource_ids": tuple(row["resource_ids"]),
            "fields": tuple(row["fields"]),
            "request_id": row["request_id"],
            "trace_id": row["trace_id"],
        },
    )


def _no_such_event(after: str | None) -> NoSuchAuditEvent:
    return NoSuchAuditEvent(f"no audit event {after!r} in this tenant")


def _as_id(id: str) -> UUID | None:
    """The path parameter as a uuid, or `None` when it is not one.

    `id` arrives from a URL and the column is `uuid`, so an unparsable value would otherwise
    reach the driver and come back as a 500. A task that cannot exist is a 404 — the same
    answer the in-memory substrate gives, which is why the contract suite asserts it.
    """
    try:
        return UUID(id)
    except ValueError:
        return None


class PostgresTaskStore:
    """`TaskStore` against a pool, scoped to one tenant. Constructed per request and cheap.

    Every statement runs inside a transaction that has set the tenant. Nothing here filters by
    `tenant_id` in SQL: the policy does it, which is the point — a `WHERE` clause somebody
    forgets is a promise, and a forced policy is a mechanism.
    """

    def __init__(self, database: "PostgresDatabase", tenant_id: str) -> None:
        self._database: PostgresDatabase = database
        self._tenant_id: str = tenant_id

    async def list(self, after: str | None) -> TaskPage | None:
        async with self._database.reading(self._tenant_id) as conn:
            if after is None:
                page = await fetch_page(conn, _TASKS, "seq DESC")
            else:
                parsed = _as_id(after)
                seq = None if parsed is None else await conn.fetchval(_SEQ_OF_TASK, parsed)
                if seq is None:
                    return None
                page = await fetch_page(conn, _TASKS_BEFORE, "seq DESC", seq)
        tasks = [_task(row) for row in page.rows]
        return TaskPage(tasks=tasks, next=tasks[-1].id if page.more else None)

    async def version(self) -> str:
        async with self._database.reading(self._tenant_id) as conn:
            return await conn.fetchval(_VERSION_OF_TASKS)

    async def create(self, body: CreateTaskBody) -> Task:
        async with self._database.scoped(self._tenant_id) as conn:
            return _task(await conn.fetchrow(_CREATE, uuid4(), self._tenant_id, body.title))

    async def update(self, id: str, body: UpdateTaskBody) -> Task | None:
        parsed = _as_id(id)
        if parsed is None:
            return None
        async with self._database.scoped(self._tenant_id) as conn:
            row = await conn.fetchrow(_UPDATE, parsed, body.done)
            return None if row is None else _task(row)

    async def remove(self, id: str) -> bool:
        parsed = _as_id(id)
        if parsed is None:
            return False
        async with self._database.scoped(self._tenant_id) as conn:
            return await conn.fetchval(_REMOVE, parsed) is not None


class PostgresAuditEvents:
    """`AuditEvents` against a pool, scoped to one tenant by the same policy as its rows."""

    def __init__(self, database: "PostgresDatabase", tenant_id: str) -> None:
        self._database: PostgresDatabase = database
        self._tenant_id: str = tenant_id

    async def record(self, event: RequestEvent) -> None:
        acted_for = event.actor.on_behalf_of
        async with self._database.scoped(self._tenant_id) as conn:
            await conn.execute(
                _RECORD,
                self._tenant_id,
                event.actor.issuer,
                event.actor.subject,
                event.actor.name,
                None if acted_for is None else acted_for.issuer,
                None if acted_for is None else acted_for.subject,
                None if acted_for is None else acted_for.name,
                event.method,
                event.route,
                event.status,
                list(event.resource_ids),
                event.request_id,
                event.trace_id,
            )

    async def list(self, after: str | None) -> AuditEventPage:
        seq = 0 if after is None else numbered(after)
        if seq is None:
            raise _no_such_event(after)
        async with self._database.reading(self._tenant_id) as conn:
            if after is not None and not await conn.fetchval(_AN_AUDIT_EVENT, seq):
                raise _no_such_event(after)
            page = await fetch_page(conn, _AUDIT_EVENTS, "seq", seq)
        return AuditEventPage(
            events=tuple(_recorded(row) for row in page.rows),
            next=str(page.rows[-1]["seq"]) if page.more else None,
        )


def _job(row: Any) -> Job:
    outcome = row["outcome"]
    failure = row["failure"]
    return JOBS.read(
        {
            "id": str(row["id"]),
            "kind": row["kind"],
            "state": row["state"],
            "outcome": None if outcome is None else json.loads(outcome),
            "failure": None if failure is None else {"cause": stored_cause(failure)},
        },
        as_=Job,
    )


def wakes(schema: str) -> str:
    """The channel on which a job that is asked for in `schema` wakes the workers."""
    return f"{schema}_jobs"


class PostgresJobs:
    """`Jobs` against a pool, scoped to one tenant. A job is two rows: its claim in `job_claims`,
    which no policy scopes, and the job in `jobs`, which the policy scopes."""

    def __init__(self, database: "PostgresDatabase", tenant_id: str) -> None:
        self._database: PostgresDatabase = database
        self._tenant_id: str = tenant_id

    async def ask(self, kind: str, input: JsonObject, *, once_per: str | None = None) -> Job:
        actor = asker()
        written = encoded(handler_of(self._database.kinds, kind).written(input))
        digest = None if once_per is None else digest_of(once_per)
        acted_for = actor.on_behalf_of
        id = uuid4()
        async with self._database.scoped(self._tenant_id) as conn:
            claimed: UUID = await conn.fetchval(_ASK_CLAIM, id, self._tenant_id, kind, digest)
            if claimed != id:
                waiting = await conn.fetchrow(_A_WAITING_JOB, claimed)
                refuse_another_input(kind, waiting["input"], written)
                return _job(waiting)
            row = await conn.fetchrow(
                _ASK_JOB,
                id,
                self._tenant_id,
                kind,
                written,
                actor.issuer,
                actor.subject,
                actor.name,
                None if acted_for is None else acted_for.issuer,
                None if acted_for is None else acted_for.subject,
                None if acted_for is None else acted_for.name,
            )
            await conn.execute(WAKE, wakes(self._database.schema))
        return _job(row)

    async def read(self, id: str) -> Job | None:
        parsed = _as_id(id)
        if parsed is None:
            return None
        async with self._database.reading(self._tenant_id) as conn:
            row = await conn.fetchrow(_A_JOB, parsed)
        return None if row is None else _job(row)


def _refuse_unset(tenant_id: str) -> None:
    if tenant_id.strip() == "":
        raise TenantUnset(
            "an unset tenant matches no rows under the policy, which is indistinguishable "
            "from a tenant that owns none; refused here instead"
        )


class Pool:
    """The pool of one `PostgresDatabase`, and the one place that takes a connection from asyncpg
    and gives it back. A unit of work of `app/units.py` holds what it lends.

    It reports who holds each connection it lent. Past `Timeouts.held`, `log.connection_held`
    names the holder of a connection still lent. When no connection comes within
    `Timeouts.acquire`, `log.acquire_timed_out` names each holder, and counts the connections
    that go back to the pool and the ones that open.
    """

    def __init__(
        self,
        *,
        dsn: str,
        schema: str,
        draws: Draws,
        min_size: int,
        timeouts: Timeouts,
        pooling: Pooling = DIRECT_POOLING,
        idle_lifetime: float = DEFAULT_IDLE_LIFETIME,
        listen_dsn: str | None = None,
        password: PasswordProvider | None = None,
        listen_password: PasswordProvider | None = None,
        application_name: str | None = None,
        check_each_return: bool = False,
    ) -> None:
        clean_dsn = dsn.strip()
        clean_listen_dsn = None if listen_dsn is None else listen_dsn.strip()
        _validate_pool_config(
            pooling, min_size, draws, idle_lifetime, clean_listen_dsn, listen_password
        )
        self._dsn: str = clean_dsn
        self._schema: str = schema
        self.draws: Draws = draws
        self._min_size: int = min_size
        self._timeouts: Timeouts = timeouts
        self._pooling: Pooling = pooling
        self._idle_lifetime: float = idle_lifetime
        self._listen_dsn: str | None = clean_listen_dsn
        self._password: PasswordProvider | None = password
        self._listen_password: PasswordProvider | None = listen_password
        self._application_name: str | None = application_name
        self._returned: Callable[[Any], Awaitable[None]] = (
            _refuse_session_state if check_each_return else _send_nothing
        )
        self._transaction_prefix: tuple[str, ...] = _build_transaction_prefix(
            pooling, schema, timeouts
        )
        self._budget: ConnectionBudget | None = None
        self._pool: Any = None
        self._opening: asyncio.Lock = asyncio.Lock()
        self._waited: Callable[[float, str], None] | None = None
        self._used: Callable[[float, str], None] | None = None
        self._holders: dict[Holder, tuple[Any, asyncio.TimerHandle]] = {}
        """The asyncpg pool that lent each holder its connection, and the report of its hold."""
        self._terminated: bool = False

    @property
    def ends(self) -> tuple[type[BaseException], ...]:
        return failed_on_a_connection()

    @property
    def retry_after(self) -> int:
        return math.ceil(self._timeouts.acquire)

    def budget(self) -> ConnectionBudget:
        if self._budget is None:
            raise RuntimeError("the pool has not opened, so it has no budget yet")
        return self._budget

    def _server_settings(self) -> dict[str, str]:
        named = (
            {} if self._application_name is None else {"application_name": self._application_name}
        )
        return {
            **named,
            "search_path": self._schema,
            "statement_timeout": milliseconds(self._timeouts.statement),
            "idle_in_transaction_session_timeout": milliseconds(self._timeouts.idle_in_transaction),
        }

    def transaction_prefix(self) -> tuple[str, ...]:
        """`SET LOCAL` schema and timeout statements prepended to each transaction when pooled."""
        return self._transaction_prefix

    def _connection_options(
        self,
        password: PasswordProvider | None,
        *,
        pooled: bool,
        for_pool: bool = False,
    ) -> dict[str, Any]:
        from app.store.finishing import FinishingConnection

        options: dict[str, Any] = {
            "timeout": self._timeouts.connect,
            "command_timeout": self._timeouts.answer,
            "connection_class": FinishingConnection,
        }
        if password is not None:
            options["password"] = password
        if for_pool:
            options["reset"] = self._returned
        if pooled:
            options["statement_cache_size"] = 0
            return options
        options["server_settings"] = self._server_settings()
        return options

    def _pool_kwargs(self, budget: ConnectionBudget) -> dict[str, Any]:
        return {
            "dsn": self._dsn,
            "min_size": 0,
            "init_size": min(self._min_size, budget.pool),
            "max_size": budget.pool,
            "max_inactive_connection_lifetime": self._idle_lifetime,
            **self._connection_options(
                self._password,
                pooled=self._pooling == TRANSACTION_POOLING,
                for_pool=True,
            ),
        }

    async def _budgeted(self) -> ConnectionBudget:
        """The budget under the server's limits in direct mode, or declared pool size in
        transaction pooling mode."""
        if self._pooling == TRANSACTION_POOLING:
            budget = pooled_budget(self.draws)
        else:
            conn = await self.dedicated()
            try:
                limits = await server_limits(conn)
            finally:
                await conn.close()
            budget = budgeted(limits, self.draws)
        log.connections_budgeted(
            max_connections=None if budget.limits is None else budget.limits.max_connections,
            reserved=None if budget.limits is None else budget.limits.reserved,
            outside=dict(self.draws.outside),
            instances=self.draws.instances,
            in_process=dict(self.draws.in_process),
            pool=budget.pool,
            pooling=self._pooling,
        )
        return budget

    def _refuse_terminated(self) -> None:
        if self._terminated:
            raise RuntimeError("the pool was terminated")

    async def opened(self) -> Any:
        """The asyncpg pool, created on first use and sized from the connection budget. Callers
        that arrive before it exists get the same one. Raises `RuntimeError` when the pool was
        terminated, `OverBudget` when the draws do not fit, and `ConnectionRefused` when a
        connection does not open within `Timeouts.connect` or the server refuses it."""
        self._refuse_terminated()
        if self._pool is None:
            async with self._opening:
                self._refuse_terminated()
                if self._pool is None:
                    budget = await self._budgeted()
                    created = await self._created(budget)
                    if self._terminated:
                        created.terminate()
                        self._refuse_terminated()
                    self._budget = budget
                    self._pool = created
        return self._pool

    async def _created(self, budget: ConnectionBudget) -> Any:
        """The asyncpg pool with its first connections open. Raises `ConnectionRefused` when they
        do not open within `Timeouts.connect`, or the server refuses one. Then the connections
        that opened end."""
        pool = _driver().create_pool(**self._pool_kwargs(budget))
        try:
            async with asyncio.timeout(self._timeouts.connect):
                return await pool
        except _refused_by_the_server() as refused:
            pool.terminate()
            raise self.refused(refused) from refused

    async def taken(self, holder: Holder) -> Any:
        """A connection from the pool, which `holder` holds until `given_back`. Raises
        `AcquireTimedOut` when none comes within `Timeouts.acquire`, and `ConnectionRefused`
        when a new one does not open. Each tells the client to ask again after
        `Timeouts.acquire`. Raises `RuntimeError` when what holds `holder` holds a connection of
        this pool already.

        A wait that ends in a connection or in `AcquireTimedOut` goes to the recorder that
        `time_waits` set, if any. When the pool grows, the wait includes opening a new
        connection. A refusal and a cancelled wait go to no recorder."""
        if any(lent.owner is holder.owner for lent in self._holders):
            raise RuntimeError(f"a unit of work took more than {HOLDS} connection of one database")
        pool = await self.opened()
        started = time.monotonic()
        try:
            conn = await pool.acquire(timeout=self._timeouts.acquire)
        except TimeoutError as waited:
            self._record(self._waited, started, holder)
            self._report_holders(pool, started)
            raise AcquireTimedOut(
                f"no connection within {self._timeouts.acquire}s: all {self.budget().pool} "
                f"stayed in use, or a new one did not open in time",
                retry_after=self.retry_after,
            ) from waited
        except _refused_by_the_server() as refused:
            raise self.refused(refused) from refused
        self._record(self._waited, started, holder)
        self._holders[holder] = (
            pool,
            asyncio.get_running_loop().call_later(self._timeouts.held, self._report_held, holder),
        )
        return conn

    async def given_back(self, conn: Any, holder: Holder) -> None:
        """Give `conn` back to the pool, or end it when Postgres ended it while it was lent. A
        connection the pool cannot reset is ended, as `_returned` says. The time from `taken`
        goes to the recorder that `time_uses` set, if any."""
        lent_by, report = self._holders[holder]
        holder.releasing = True
        try:
            if _ended_but_still_lent(conn):
                conn.terminate()
            else:
                await _returned(lent_by, conn, self._timeouts.answer)
        finally:
            holder.releasing = False
            holder.released = time.monotonic()
            report.cancel()
            del self._holders[holder]
            if self._used is not None:
                self._used(holder.released - holder.acquired, holder.name())

    def lost(self, conn: Any, failed: BaseException) -> BaseException | None:
        if not _ended(conn):
            return None
        return ConnectionLost(
            f"the connection ended during the unit of work: {type(failed).__name__}",
            retry_after=self.retry_after,
        )

    def _report_held(self, holder: Holder) -> None:
        now = time.monotonic()
        log.connection_held(
            pool=self._schema,
            route=holder.unit(),
            function=holder.function,
            line=holder.line,
            held_ms=holder.held_ms(now),
            idle_ms=holder.idle_ms(now),
        )

    def _report_holders(self, pool: Any, started: float) -> None:
        now = time.monotonic()
        log.acquire_timed_out(
            pool=self._schema,
            waited_ms=round((now - started) * 1000, 1),
            holders=[holder.held(now) for holder in self._holders],
            releasing=sum(holder.releasing for holder in self._holders),
            opening=_opening(pool),
        )

    def refused(self, refused: BaseException) -> ConnectionRefused:
        return ConnectionRefused(
            f"a new connection did not open: {type(refused).__name__}",
            retry_after=self.retry_after,
        )

    async def _open_connection(
        self, dsn: str, password: PasswordProvider | None, *, pooled: bool
    ) -> Any:
        self._refuse_terminated()
        kwargs: dict[str, Any] = {
            "dsn": dsn,
            **self._connection_options(password, pooled=pooled),
        }
        try:
            conn = await _driver().connect(**kwargs)
        except _refused_by_the_server() as refused:
            raise self.refused(refused) from refused
        if self._terminated:
            conn.terminate()
            self._refuse_terminated()
        return conn

    async def dedicated(self) -> Any:
        return await self._open_connection(
            self._dsn,
            self._password,
            pooled=self._pooling == TRANSACTION_POOLING,
        )

    async def listen_connection(self) -> Any:
        """A direct Postgres connection outside the pool for `LISTEN`/`NOTIFY`."""
        if self._pooling == TRANSACTION_POOLING and (
            self._listen_dsn is None or same_target(self._listen_dsn, self._dsn)
        ):
            raise ListenRequiresDirectConnection(
                "LISTEN/NOTIFY requires a direct Postgres connection; set DATABASE_LISTEN_URL "
                "or pass listen_dsn in transaction pooling mode."
            )
        dsn = self._listen_dsn if self._listen_dsn is not None else self._dsn
        password = self._listen_password if self._listen_dsn is not None else self._password
        return await self._open_connection(dsn, password, pooled=False)

    def connections(self) -> Connections:
        pool = self._pool
        if pool is None:
            most = 0 if self._budget is None else self._budget.pool
            return Connections(pool=self._schema, used=0, idle=0, max_size=most)
        idle = pool.get_idle_size()
        return Connections(
            pool=self._schema,
            used=pool.get_size() - idle,
            idle=idle,
            max_size=pool.get_max_size(),
        )

    def time_waits(self, record: Callable[[float, str], None]) -> None:
        self._waited = record

    def time_uses(self, record: Callable[[float, str], None]) -> None:
        self._used = record

    def _record(
        self, recorder: Callable[[float, str], None] | None, started: float, holder: Holder
    ) -> None:
        if recorder is not None:
            recorder(time.monotonic() - started, holder.name())

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    def terminate(self) -> None:
        self._terminated = True
        for _, report in self._holders.values():
            report.cancel()
        if self._pool is not None:
            self._pool.terminate()
            self._pool = None


def _opening(pool: Any) -> int:
    """The slots of `pool` that a wait took from its queue and that are not lent yet: each opens
    a connection, or hands one over. It reads the holders of asyncpg's pool."""
    queued = set(pool._queue._queue)
    return sum(1 for slot in pool._holders if slot._in_use is None and slot not in queued)


class PostgresDatabase:
    """The pool, the schema, and the lifecycle. Each store reaches the pool through a block of
    the running unit of work: `lent`, `unscoped`, `reading` or `scoped`.
    `docs/adr/template/0034`, `0039`."""

    name: str = "postgres"

    def __init__(
        self,
        *,
        dsn: str,
        draws: Draws,
        kinds: Callable[["PostgresDatabase"], Kinds],
        schema: str | None = None,
        min_size: int = 0,
        timeouts: Timeouts = TIMEOUTS,
        enforced: bool = True,
        pooling: Pooling = DIRECT_POOLING,
        idle_lifetime: float = DEFAULT_IDLE_LIFETIME,
        listen_dsn: str | None = None,
        password: PasswordProvider | None = None,
        listen_password: PasswordProvider | None = None,
        application_name: str | None = None,
        check_each_return: bool = False,
    ) -> None:
        """`application_name` names this process to Postgres on each direct connection.
        `check_each_return` asks Postgres, as each connection goes back, whether it keeps
        session state, and raises `SessionStateKept` when it does: one statement for each
        return, for a test of the store and no deployment. Raises `ValueError` for
        `check_each_return` in transaction pooling."""
        if check_each_return and pooling == TRANSACTION_POOLING:
            raise ValueError("check_each_return needs direct pooling: the pooler owns the session")
        self.schema: str = resolve_schema(schema)
        self.pooling: Final[Pooling] = pooling
        self._application_name: Final = application_name
        self._pool: Final = Pool(
            dsn=dsn,
            schema=self.schema,
            draws=draws,
            min_size=min_size,
            timeouts=timeouts,
            pooling=pooling,
            idle_lifetime=idle_lifetime,
            listen_dsn=listen_dsn,
            password=password,
            listen_password=listen_password,
            application_name=application_name,
            check_each_return=check_each_return,
        )
        self.enforced: Final = enforced
        """Whether a block that the unit of work cannot run on its one connection raises
        `BlockInsideABlock`, or takes a connection of its own and `log.unit_would_refuse` names
        it."""
        self.kinds: Kinds = kinds(self)
        """Each kind of job, and the handler that `kinds` built for it."""

    def budget(self) -> ConnectionBudget:
        """The budget the pool opened under. Raises `RuntimeError` before the pool first opens."""
        return self._pool.budget()

    @property
    def draws(self) -> Draws:
        """The connection draws this database budgets from."""
        return self._pool.draws

    @property
    def retry_after(self) -> int:
        """The whole seconds after which a unit of work that met `DatabaseUnavailable` runs
        again: `Timeouts.acquire`, rounded up."""
        return self._pool.retry_after

    async def dedicated(self) -> Any:
        """A connection of its own, outside the pool and its budget. The caller closes it. Raises
        `ConnectionRefused` when it does not open."""
        return await self._pool.dedicated()

    async def listen_connection(self) -> Any:
        """A direct Postgres connection outside the pool for `LISTEN`/`NOTIFY`. Raises
        `ListenRequiresDirectConnection` in transaction pooling when no direct `listen_dsn` was
        configured, and `ConnectionRefused` when it does not open."""
        return await self._pool.listen_connection()

    def connections(self) -> Connections:
        """The pool's connections now. Before the pool opens and after it closes, none in use.
        Before it first opens, a size of none. Safe to call from another thread, as a metric
        reader does."""
        return self._pool.connections()

    def time_waits(self, record: Callable[[float, str], None]) -> None:
        self._pool.time_waits(record)

    def time_uses(self, record: Callable[[float, str], None]) -> None:
        self._pool.time_uses(record)

    def store(self, tenant_id: str) -> TaskStore:
        _refuse_unset(tenant_id)
        return PostgresTaskStore(self, tenant_id)

    def audit_events(self, tenant_id: str) -> AuditEvents:
        _refuse_unset(tenant_id)
        return PostgresAuditEvents(self, tenant_id)

    def jobs(self, tenant_id: str) -> Jobs:
        _refuse_unset(tenant_id)
        return PostgresJobs(self, tenant_id)

    def loader(self, tenant_id: str) -> Loader:
        """The loader of `tenant_id` in this request, or in this attempt of a job. Each of its
        turns reads in one block of `reading`. Raises `NotLoading` outside both, and
        `NotTheJobsTenant` as `scoped` does. `docs/adr/template/0032`."""
        _refuse_unset(tenant_id)
        refuse_another_tenant(tenant_id)
        return loader_of((self, tenant_id), lambda: self.reading(tenant_id))

    def lent(self) -> AbstractAsyncContextManager[Any]:
        """A connection in a block of the unit of work, with no transaction of the unit's open on
        it: the snapshot ends first. Outside an HTTP request, the connection goes back to the pool
        when the block ends. It names nobody: for a block that names who acts in its own
        transaction, or for work that writes no audited table.

        Raises `AcquireTimedOut` when no connection comes within `Timeouts.acquire`,
        `ConnectionRefused` when a new one does not open, and `ConnectionLost` when the block
        fails because the connection ended. Each tells the client to ask again after
        `Timeouts.acquire`. Raises `BlockInsideABlock` as `app.units.Held.refusal` says."""
        return self._block(Need("bare"))

    def unscoped(self, *, readonly: bool = False) -> AbstractAsyncContextManager[Any]:
        """An explicit transaction without tenant scoping, for job claims and schema checks."""
        return self._block(
            Need("read" if readonly else "write"),
            lambda conn: self._unscoped_transaction(conn, readonly=readonly),
        )

    @asynccontextmanager
    async def _unscoped_transaction(self, conn: Any, *, readonly: bool) -> AsyncGenerator[Any]:
        async with conn.transaction(readonly=readonly):
            if prefix := self._pool.transaction_prefix():
                await conn.execute("; ".join(prefix))
            yield conn

    def reading(self, tenant_id: str) -> AbstractAsyncContextManager[Any]:
        """A connection inside a READ ONLY transaction that has set `tenant_id`, which every
        statement that only reads tenant data runs in. In an HTTP request, the request's
        snapshot: one REPEATABLE READ transaction for the request, in which each answer is kept,
        and which sets `tenant_id` before a read of it. Otherwise, a transaction of its own.
        Inside `app.store.jobs.fenced`, the transaction is not READ ONLY, and holds the claim as
        `scoped` does.

        A write raises `ReadOnlySQLTransactionError`. Raises `NotTheJobsTenant` as `scoped` does,
        and otherwise as `lent` raises. `docs/adr/template/0033`."""
        refuse_another_tenant(tenant_id)
        alone = Need("read", tenant_id)

        def transaction(conn: Any) -> AbstractAsyncContextManager[Any]:
            return self._transaction(conn, tenant_id, readonly=fence() is None)

        if not units.reads_a_snapshot():
            return self._block(alone, transaction)

        async def switched(conn: Any) -> None:
            await self._set_scope(conn, tenant_id, with_prefix=False)

        return self._block(
            Need("snapshot", tenant_id),
            lambda conn: self._snapshot(conn, tenant_id),
            switched=switched,
            alone=(alone, transaction),
        )

    def scoped(self, tenant_id: str) -> AbstractAsyncContextManager[Any]:
        """A connection inside a transaction that has set `tenant_id`, which every statement
        that writes tenant data runs in. One statement sets the tenant and who acts, for the
        transaction. In an HTTP request, the snapshot ends before it, so the next read opens a new
        one that sees the write.

        Inside `app.store.jobs.fenced`, the transaction first holds the claim with
        `FOR KEY SHARE` until it ends, so no worker can claim the job while it runs. Raises
        `LeaseLost`, and rolls back, when the claim is no longer this attempt's. Raises
        `NotTheJobsTenant` inside `app.store.jobs.in_a_job` for another tenant, before it takes a
        connection. Raises as `lent` raises."""
        refuse_another_tenant(tenant_id)
        return self._block(
            Need("write", tenant_id),
            lambda conn: self._transaction(conn, tenant_id, readonly=False),
        )

    def _block(
        self,
        need: Need,
        opened: Opened | None = None,
        *,
        switched: Switched | None = None,
        alone: tuple[Need, Opened] | None = None,
    ) -> AbstractAsyncContextManager[Any]:
        return self._commenting(
            units.block(
                self,
                self._pool,
                need,
                opened,
                switched=switched,
                alone=alone,
                enforced=self.enforced,
            )
        )

    @asynccontextmanager
    async def _commenting(self, block: AbstractAsyncContextManager[Any]) -> AsyncGenerator[Any]:
        async with block as conn:
            yield Commented(conn, self._application_name)

    async def _set_scope(self, conn: Any, tenant_id: str, *, with_prefix: bool = True) -> None:
        if self.pooling == DIRECT_POOLING:
            await conn.execute(local_settings_sql(tenant_and_acting(tenant_id, _who_acts())))
            return
        prefix = self._pool.transaction_prefix() if with_prefix else ()
        await conn.execute(local_tenant_and_acting_sql(tenant_id, _who_acts(), prefix=prefix))

    @asynccontextmanager
    async def _snapshot(self, conn: Any, tenant_id: str) -> AsyncGenerator[Any]:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            await self._set_scope(conn, tenant_id)
            yield conn

    @asynccontextmanager
    async def _transaction(
        self, conn: Any, tenant_id: str, *, readonly: bool
    ) -> AsyncGenerator[Any]:
        async with conn.transaction(readonly=readonly):
            await self._set_scope(conn, tenant_id)
            claim = fence()
            if claim is not None and (
                await conn.fetchval(_HOLD_CLAIM, UUID(claim.id), claim.token) is None
            ):
                raise LeaseLost(f"attempt {claim.attempts} of job {claim.id} lost its lease")
            yield conn

    async def check(self) -> Checked:
        async with self.unscoped(readonly=True) as conn:
            return await check(conn, self.schema)

    async def schema_version(self) -> str | None:
        async with self.unscoped(readonly=True) as conn:
            return await schema_version(conn, self.schema)

    async def close(self) -> None:
        await self._pool.close()

    def terminate(self) -> None:
        """Close every connection of the pool at once without waiting for lent ones to come back.
        Later attempts to open connections on this database raise `RuntimeError`."""
        self._pool.terminate()
