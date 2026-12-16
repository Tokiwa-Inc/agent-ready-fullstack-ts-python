"""Durable work: what both substrates and the worker share.

A job is one unit of durable work. A request asks for it and answers `202`. On Postgres a worker
process claims it, as `app/worker.py` says. The memory substrate holds its rows in one process,
so it runs its own jobs. `app/jobs.py` maps each kind of job to its handler, and gives each
handler what it needs for the job's tenant. `docs/adr/template/0027`.

A job runs at least once, so a handler is idempotent. A handler that raises is tried again, up to
`MAX_ATTEMPTS` attempts, and the job is then dead.
"""

import hashlib
import json
import math
import re
from collections.abc import Awaitable, Callable, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import ClassVar, Final, final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter

from app import log
from app.audit_events import current_actor
from app.failing import AttemptsSpent, Internal, cause_of
from app.identity.shared import Actor
from app.models.failures import Failure
from app.models.jobs import JobState, JsonObject
from app.models.shared import Id, Name
from app.shapes import from_storage
from app.store import DatabaseUnavailable

JOB_INPUTS: Final = "jobs.input"
"""The input of a job, read as the input type of its kind's `Handler`. `devtools/shapes.py` builds
its shape from `app/jobs.py`."""

MAX_ATTEMPTS: Final = 5
"""The most attempts a job gets. A job whose last attempt fails is dead."""

ERROR_CLASS: Final = re.compile(r"^[A-Z][A-Za-z0-9]*$")
"""How a release before 0.76.0 stored the failure of a job: the name of the error's class."""

_OBJECT: Final = TypeAdapter(JsonObject)


@final
class Handler:
    """What runs a job of one kind: the type of its input, and `run`, the work. `run` gets the job's
    tenant and its input as `input`, and returns the job's outcome.

    An ask validates the input outside storage, so it raises `ValidationError` on any input that
    `input` refuses. A worker reads the input back with `from_storage`, at `JOB_INPUTS`, so it
    keeps a key that `input` does not name and accepts `Unknown` and `UnknownVariant`. An input
    that is not a JSON object raises `ValidationError` at the ask.

    `failed` gets the job's tenant, its input and its `Failure` when the job is dead, so the work
    can record the failure on what the job was moving. It runs in the transaction that marks the
    job dead, so it writes through the store of the job's tenant. It runs at least once, so a
    second run does what the first did.

    `input` and `run` are what the handler was given, for code that finds a handler by its work.
    """

    def __init__[I](
        self,
        input: type[I],
        run: Callable[[str, I], Awaitable[JsonObject]],
        *,
        failed: Callable[[str, I, Failure], Awaitable[None]] | None = None,
    ) -> None:
        adapter = TypeAdapter(input)
        self._failed: Callable[[str, JsonObject, Failure], Awaitable[None]] = (
            _no_report
            if failed is None
            else lambda tenant_id, value, failure: failed(
                tenant_id,
                from_storage(adapter, value, JOB_INPUTS),
                failure,
            )
        )
        self.input: object = input
        self.run: object = run
        self._written: Callable[[JsonObject], JsonObject] = lambda value: _OBJECT.validate_python(
            adapter.dump_python(adapter.validate_python(value), mode="json")
        )
        self._run: Callable[[str, JsonObject], Awaitable[JsonObject]] = lambda tenant_id, value: (
            run(tenant_id, from_storage(adapter, value, JOB_INPUTS))
        )

    def written(self, input: JsonObject) -> JsonObject:
        """`input`, asked for outside storage, as a job of this kind stores it."""
        return self._written(input)

    async def __call__(self, tenant_id: str, input: JsonObject) -> JsonObject:
        return await self._run(tenant_id, input)

    async def dead(self, tenant_id: str, input: JsonObject, failure: Failure) -> None:
        """Run `failed` for a job of this kind that is dead for `failure`. Raises `DeathRolledBack`
        when `failed` raises, so the transaction that marks the job dead rolls back. `LeaseLost` and
        `DatabaseUnavailable` raise as they are."""
        try:
            await self._failed(tenant_id, input, failure)
        except (LeaseLost, DatabaseUnavailable):
            raise
        except Exception as error:
            raise DeathRolledBack(f"failed of this kind raised {type(error).__name__}") from error


async def _no_report(_tenant_id: str, _input: JsonObject, _failure: Failure) -> None:
    return None


@final
class Retired:
    """A kind of job that this build no longer runs, in place of its `Handler` in `app/jobs.py`.
    A worker claims each job of the kind, and ends it dead with the cause `kind_retired` without
    running it. The `failed` of its old handler does not run. An ask of the kind raises
    `UnknownKind`. `make shapes-check` refuses a tree that drops a retired kind, or runs it
    again."""


Kinds = Mapping[str, Handler | Retired]
"""Each kind of job, and its handler, or `Retired` for a kind that this build no longer runs."""


class UnknownKind(LookupError):
    """A job was asked for with a kind that no handler runs."""


class DeathRolledBack(RuntimeError):
    """The `failed` of a handler raised, so the job is not dead: the transaction that marked it
    dead rolled back. The error that `failed` raised is the cause of this one."""


class AskedByNobody(RuntimeError):
    """A job was asked for outside a request and outside `acting_as`, so no actor asked."""


class UnstorableJson(ValueError):
    """An input or an outcome holds a value that a `jsonb` column cannot hold: a number that is
    not finite, the character U+0000, or a surrogate code point, U+D800 to U+DFFF."""


class AskedAgainWithAnotherInput(ValueError):
    """A job was asked for `once_per` a key while a job of the same kind and key waited for its
    first claim, and the input of the ask is not the input of that job."""


class LeaseLost(RuntimeError):
    """A transaction of a job found that the job's claim is no longer this attempt's. The
    transaction rolls back."""


class NotTheJobsTenant(RuntimeError):
    """A job used a tenant that is not the job's own. No substrate opens a transaction for it."""


@dataclass(frozen=True)
class Leases:
    """How long a worker holds a claim, in seconds, and when a failed job is tried again.

    The worker renews a lease every `renewal`. A lease that nobody renews for `lease` ends, and
    another worker can claim the job. A job that failed attempt `n` is ready again after
    `retry * 2 ** (n - 1)`.
    """

    lease: float = 30.0
    renewal: float = 10.0
    retry: float = 5.0

    def __post_init__(self) -> None:
        if min(self.lease, self.renewal, self.retry) <= 0:
            raise ValueError(f"{self} holds a time that is not above zero")
        if self.renewal >= self.lease:
            raise ValueError(f"{self} renews a lease no sooner than it ends")

    def retry_in(self, attempts: int) -> float:
        """How long a job that failed its attempt number `attempts` waits before it is ready."""
        return self.retry * 2 ** (attempts - 1)


LEASES: Final = Leases()


@dataclass(frozen=True, kw_only=True)
class Retention:
    """How long a job that ended stays, and how fast a worker deletes the jobs past it, in
    seconds and in jobs.

    A worker deletes a job that is `done` or `dead`, with its claim, once it ended `keep` seconds
    ago. After that, `Jobs.read` answers `None` for it. Each `period`, a worker deletes at most
    `pages` pages of `page` jobs, oldest first. Each page is one short transaction for each tenant
    in it. The memory substrate keeps each job until its process ends.
    """

    keep: float
    period: float
    page: int
    pages: int

    def __post_init__(self) -> None:
        if min(self.keep, self.period) <= 0 or not math.isfinite(self.keep + self.period):
            raise ValueError(f"{self} holds a time that is not a positive number of seconds")
        if min(self.page, self.pages) < 1:
            raise ValueError(f"{self} deletes no job in a round")


RETENTION_ACTOR: Final = Actor(issuer="worker", subject="retention", name="The worker's retention")
"""Who a worker acts as when it deletes the jobs past `Retention.keep`. The audit event of each
delete names it."""


@dataclass(frozen=True)
class Claim:
    """One attempt of one job: the job, its tenant and kind, the token of this attempt's lease,
    and the number of this attempt."""

    id: str
    tenant_id: str
    kind: str
    token: UUID
    attempts: int
    held_until: float
    """A time on this process's `time.monotonic` clock at or before the end of the lease."""


class Asked(BaseModel):
    """What the job's tenant asked: the input, and the actor that asked."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    input: JsonObject
    actor: Actor


class JobRow(BaseModel):
    """A row of `jobs`, as this build writes it: what `Job` and `Asked` each read part of."""

    id: Id
    kind: Name
    state: JobState
    input: JsonObject
    actor: Actor
    outcome: JsonObject | None
    failure: Failure | None


@dataclass(frozen=True)
class Failed:
    """An attempt whose handler raised, or returned an outcome that cannot be stored. `cause` is
    the cause the error declares, and `error` names its class."""

    cause: str
    error: str


@dataclass(frozen=True)
class Deferred:
    """An attempt that the database did not serve. It does not count, and the job is ready again
    after `after` seconds, as the refusal asked."""

    after: float


@dataclass(frozen=True)
class InAJob:
    """The job that runs in this context: its id, its tenant and its kind."""

    id: str
    tenant_id: str
    kind: str


_IN_A_JOB: ContextVar[InAJob | None] = ContextVar("in_a_job", default=None)
_FENCE: ContextVar[Claim | None] = ContextVar("fence", default=None)


@contextmanager
def in_a_job(job: InAJob) -> Generator[InAJob]:
    """Inside the block, on every substrate, a use of a tenant that is not the job's raises
    `NotTheJobsTenant`."""
    token = _IN_A_JOB.set(job)
    try:
        yield job
    finally:
        _IN_A_JOB.reset(token)


@contextmanager
def fenced(claim: Claim) -> Generator[Claim]:
    """Inside the block, the job of `claim` runs in `in_a_job`. Each transaction on Postgres first
    holds `claim`, and raises `LeaseLost` when the claim is no longer this attempt's."""
    token = _FENCE.set(claim)
    try:
        with in_a_job(InAJob(id=claim.id, tenant_id=claim.tenant_id, kind=claim.kind)):
            yield claim
    finally:
        _FENCE.reset(token)


def fence() -> Claim | None:
    """The claim each transaction holds here, and `None` outside a job."""
    return _FENCE.get()


def refuse_another_tenant(tenant_id: str) -> None:
    """Raise `NotTheJobsTenant` inside a job of a tenant that is not `tenant_id`."""
    job = _IN_A_JOB.get()
    if job is not None and job.tenant_id != tenant_id:
        raise NotTheJobsTenant(
            f"job {job.id} of the kind {job.kind!r} used another tenant. A job reads and "
            "writes only the tenant its handler gets."
        )


def handler_of(kinds: Kinds, kind: str) -> Handler:
    """The handler of `kind`. Raises `UnknownKind` when no handler runs it, or it is retired."""
    handler = kinds.get(kind)
    if isinstance(handler, Retired):
        raise UnknownKind(f"the kind {kind!r} is retired, and no handler runs it")
    if handler is None:
        raise UnknownKind(f"no handler runs the kind {kind!r}. Name it in app/jobs.py.")
    return handler


def asker() -> Actor:
    """The actor that asks for a job here. Raises `AskedByNobody` where nothing names one."""
    actor = current_actor()
    if actor is None:
        raise AskedByNobody(
            "a job was asked for with no actor. Ask in a request, or inside "
            "app.audit_events.acting_as(actor)."
        )
    return actor


def digest_of(key: str) -> bytes:
    """The SHA-256 digest of `key`, which `job_claims` holds in place of the key. Raises
    `ValueError` on an empty key."""
    if key == "":
        raise ValueError("a job asked for once per a key names no key")
    return hashlib.sha256(key.encode()).digest()


def refuse_another_input(kind: str, waiting: str, asked: str) -> None:
    """Raise `AskedAgainWithAnotherInput` when `asked`, the encoded input of an ask, is not
    `waiting`, the encoded input of the job of `kind` that the ask joins."""
    if json.loads(waiting) != json.loads(asked):
        raise AskedAgainWithAnotherInput(
            f"a job of {kind!r} with this key waits for its first claim with another input. "
            f"Put everything the input holds in the key."
        )


def encoded(value: JsonObject) -> str:
    """`value` as JSON that a `jsonb` column can hold. Raises `UnstorableJson` on a number that is
    not finite, on the character U+0000, and on a surrogate code point."""
    try:
        text = json.dumps(value, allow_nan=False)
    except ValueError as error:
        raise UnstorableJson("a value holds a number that is not finite") from error
    if _holds_unstorable_text(value):
        raise UnstorableJson("a value holds the character U+0000 or a surrogate code point")
    return text


_UNSTORABLE_TEXT: Final = re.compile("[\x00\ud800-\udfff]")


def _holds_unstorable_text(value: JsonValue) -> bool:
    if isinstance(value, str):
        return _UNSTORABLE_TEXT.search(value) is not None
    if isinstance(value, dict):
        return any(
            _holds_unstorable_text(key) or _holds_unstorable_text(held)
            for key, held in value.items()
        )
    if isinstance(value, list):
        return any(_holds_unstorable_text(held) for held in value)
    return False


async def attempted(
    handler: Handler, tenant_id: str, asked: Asked, *, job: str, kind: str, attempt: int
) -> JsonObject | Failed | Deferred:
    """The outcome of one attempt of `handler`: the outcome, `Failed` when the handler raises or
    returns an outcome that cannot be stored, or `Deferred` when the database did not serve it.
    `log.job_failed` names each failure. `LeaseLost` and a cancellation raise."""
    try:
        outcome = await handler(tenant_id, asked.input)
        _ = encoded(outcome)
    except LeaseLost:
        raise
    except DatabaseUnavailable as unavailable:
        log.database_unavailable(type(unavailable).__name__, unavailable.cause)
        return Deferred(after=unavailable.retry_after)
    except Exception as error:
        log.job_failed(kind=kind, job=job, attempt=attempt, error=error)
        return Failed(cause=cause_of(error), error=type(error).__name__)
    return outcome


def stored_cause(failure: str) -> str:
    """The cause of the failure that `jobs.failure` holds. A class name that a release before
    0.76.0 stored reads as `attempts_spent` for `AttemptsSpent`, and as `internal` for any other.
    Any other text is the cause as it is. A read of it as a `Failure` keeps a cause that no class
    declares as `Unknown`, and refuses text that `CAUSE` does not spell. `docs/adr/template/0031`."""
    if ERROR_CLASS.fullmatch(failure) is None:
        return failure
    return AttemptsSpent.cause if failure == AttemptsSpent.__name__ else Internal.cause
