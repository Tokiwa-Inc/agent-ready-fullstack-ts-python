"""What a worker does to the jobs on Postgres: claim one, hold its lease, and end it.

`job_claims` holds what a claim reads, for every tenant, and no policy scopes it. A claim takes
the next job that is ready, or a job whose lease ended, with `FOR UPDATE SKIP LOCKED`, and sets a
new token. Every transaction of the job then holds that claim with `FOR KEY SHARE`, inside
`app.store.jobs.fenced`, so a worker whose lease ended writes nothing.
`docs/adr/template/0027`.
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any
from uuid import UUID, uuid4

from app.models.jobs import JsonObject
from app.store.job_lifecycle import (
    CLAIM_ENDED,
    CLAIM_READY,
    CLAIM_RUNNING,
    CLAIMED,
    JOB_DIED,
    JOB_DONE,
    READY_AGAIN,
    JobMoveRefused,
)
from app.store.jobs import LEASES, Asked, Claim, LeaseLost, Leases, encoded
from app.store.locations import JOBS
from app.store.pg import (
    WAKE,
    ConnectionLost,
    PostgresDatabase,
    actor_of,
    failed_on_a_connection,
    wakes,
)


def _among(states: frozenset[str]) -> str:
    return ", ".join(f"'{one}'" for one in sorted(states))


_CLAIM = (
    f"UPDATE job_claims SET state = '{CLAIMED.arrives}', token = $1, "
    "lease_ends = now() + make_interval(secs => $2), attempts = attempts + 1, "
    "key_digest = NULL "
    "WHERE id = (SELECT id FROM job_claims WHERE kind = ANY($3::text[]) AND ("
    f"(state = '{CLAIM_READY}' AND ready_at <= now()) "
    f"OR (state = '{CLAIM_RUNNING}' AND lease_ends <= now())) "
    "ORDER BY ready_at LIMIT 1 FOR UPDATE SKIP LOCKED) "
    "RETURNING id, tenant_id, kind, attempts"
)
_RENEW = (
    "UPDATE job_claims SET lease_ends = now() + make_interval(secs => $3) "
    f"WHERE id = $1 AND token = $2 AND state = '{CLAIM_RUNNING}' AND lease_ends > now() "
    "RETURNING id"
)
_ASKED = (
    "SELECT input, actor_issuer, actor_subject, actor_name, on_behalf_of_issuer, "
    "on_behalf_of_subject, on_behalf_of_name FROM jobs WHERE id = $1"
)
_DONE = (
    f"UPDATE jobs SET state = '{JOB_DONE.arrives}', outcome = $2::jsonb "
    f"WHERE id = $1 AND state IN ({_among(JOB_DONE.leaves)})"
)
_DEAD = (
    f"UPDATE jobs SET state = '{JOB_DIED.arrives}', failure = $2 "
    f"WHERE id = $1 AND state IN ({_among(JOB_DIED.leaves)})"
)
_ENDED = (
    f"UPDATE job_claims SET state = '{CLAIM_ENDED.arrives}', token = NULL, lease_ends = NULL, "
    f"ready_at = now() WHERE id = $1 AND state IN ({_among(CLAIM_ENDED.leaves)})"
)
_AGAIN = (
    f"UPDATE job_claims SET state = '{READY_AGAIN.arrives}', token = NULL, lease_ends = NULL, "
    "ready_at = now() + make_interval(secs => $2), attempts = attempts - $3 "
    f"WHERE id = $1 AND state IN ({_among(READY_AGAIN.leaves)})"
)
_RETURNED = (
    f"UPDATE job_claims SET state = '{READY_AGAIN.arrives}', token = NULL, lease_ends = NULL, "
    "ready_at = LEAST(ready_at, now()), attempts = attempts - 1 "
    f"WHERE id = $1 AND token = $2 AND state IN ({_among(READY_AGAIN.leaves)}) "
    "AND lease_ends > now() "
    "RETURNING id"
)
_NEXT = (
    "SELECT extract(epoch FROM min(next) - now()) FROM ("
    f"SELECT ready_at AS next FROM job_claims WHERE state = '{CLAIM_READY}' "
    "AND kind = ANY($1::text[]) UNION ALL "
    f"SELECT lease_ends FROM job_claims WHERE state = '{CLAIM_RUNNING}' AND lease_ends > now() "
    "AND kind = ANY($1::text[])) AS later"
)


_ENDED_PAGE = (
    f"SELECT id, tenant_id FROM job_claims WHERE state = '{CLAIM_ENDED.arrives}' "
    "AND ready_at < now() - make_interval(secs => $1) ORDER BY ready_at LIMIT $2"
)
_DELETE_JOBS = (
    "DELETE FROM jobs WHERE id IN (SELECT id FROM jobs WHERE id = ANY($1::uuid[]) "
    "FOR UPDATE SKIP LOCKED)"
)
_DELETE_CLAIMS = (
    f"DELETE FROM job_claims WHERE id = ANY($1::uuid[]) AND state = '{CLAIM_ENDED.arrives}' "
    "AND NOT EXISTS (SELECT 1 FROM jobs WHERE jobs.id = job_claims.id)"
)


class JobClaims:
    """The jobs of every tenant in one schema, as a worker claims them. `asked`, `done`, `dead`,
    `again` and `deferred` run inside `app.store.jobs.fenced`, and raise `LeaseLost` when the
    claim is no longer this attempt's. They raise `JobMoveRefused` when the job or its claim is in
    no state the move leaves, and write nothing. `returned` runs on `unscoped()`, fences itself on
    the claim's token and active lease, and raises `LeaseLost` when the move writes no row."""

    def __init__(self, database: PostgresDatabase, leases: Leases = LEASES) -> None:
        self.database: PostgresDatabase = database
        self.leases: Leases = leases

    async def claim(self, kinds: Iterable[str]) -> Claim | None:
        """The next job of one of `kinds` that is ready, or whose lease ended, with a new lease
        that ends after `Leases.lease`. `None` when no such job is there. Each claim counts one
        attempt."""
        token = uuid4()
        asked_at = time.monotonic()
        async with self.database.unscoped() as conn:
            row = await conn.fetchrow(_CLAIM, token, self.leases.lease, list(kinds))
        if row is None:
            return None
        return Claim(
            id=str(row["id"]),
            tenant_id=row["tenant_id"],
            kind=row["kind"],
            token=token,
            attempts=row["attempts"],
            held_until=asked_at + self.leases.lease,
        )

    async def renew(self, claim: Claim) -> float:
        """Move the end of the lease of `claim` to `Leases.lease` from now, and return a time on
        this process's `time.monotonic` clock at or before that end. Raises `LeaseLost` when the
        lease already ended, or another worker claimed the job."""
        asked_at = time.monotonic()
        async with self.database.unscoped() as conn:
            renewed = await conn.fetchval(_RENEW, UUID(claim.id), claim.token, self.leases.lease)
        if renewed is None:
            raise LeaseLost(f"attempt {claim.attempts} of job {claim.id} lost its lease")
        return asked_at + self.leases.lease

    async def asked(self, claim: Claim) -> Asked:
        """What the tenant of `claim` asked: the job's input, and the actor that asked."""
        async with self.database.scoped(claim.tenant_id) as conn:
            row = await conn.fetchrow(_ASKED, UUID(claim.id))
        return JOBS.read({"input": json.loads(row["input"]), "actor": actor_of(row)}, as_=Asked)

    async def done(self, claim: Claim, outcome: JsonObject) -> None:
        """End the job of `claim` with `outcome`."""
        async with self.database.scoped(claim.tenant_id) as conn:
            await _moved(conn, _DONE, claim, encoded(outcome))
            await _moved(conn, _ENDED, claim)

    async def dead(self, claim: Claim, cause: str, report: Callable[[], Awaitable[None]]) -> None:
        """End the job of `claim` as dead, for `cause`, and await `report` in the same transaction.
        When `report` raises, the transaction rolls back and the job is not dead."""
        async with self.database.scoped(claim.tenant_id) as conn:
            await _moved(conn, _DEAD, claim, cause)
            await _moved(conn, _ENDED, claim)
            await report()

    async def again(self, claim: Claim) -> None:
        """Make the job of `claim` ready again, after `Leases.retry_in` its attempts."""
        async with self.database.scoped(claim.tenant_id) as conn:
            await _moved(conn, _AGAIN, claim, self.leases.retry_in(claim.attempts), 0)

    async def deferred(self, claim: Claim, after: float) -> None:
        """Make the job of `claim` ready again after `after` seconds, and do not count the
        attempt."""
        async with self.database.scoped(claim.tenant_id) as conn:
            await _moved(conn, _AGAIN, claim, after, 1)

    async def returned(self, claim: Claim) -> None:
        """Make the job of `claim` ready again without counting the attempt, keep its place in
        the queue, and wake the workers. Raises `LeaseLost` when the lease already ended, or
        another worker claimed or ended the job."""
        async with self.database.unscoped() as conn:
            moved = await conn.fetchval(_RETURNED, UUID(claim.id), claim.token)
            if moved is None:
                raise LeaseLost(f"attempt {claim.attempts} of job {claim.id} lost its lease")
            await conn.execute(WAKE, wakes(self.database.schema))

    async def delete_ended(self, keep: float, page: int) -> int:
        """Delete at most `page` jobs that ended more than `keep` seconds ago, each with its claim,
        oldest first, and return how many claims it deleted. The end of a job sets the `ready_at`
        of its claim to the time it ended. One transaction for each tenant in the page deletes its
        jobs, then each ended claim of the page that no job references. A job that another
        transaction holds stays, and its claim with it. Runs inside `acting_as`, so the audit event
        of each delete names who deleted it."""
        async with self.database.unscoped(readonly=True) as conn:
            rows = await conn.fetch(_ENDED_PAGE, keep, page)
        by_tenant: dict[str, list[UUID]] = {}
        for row in rows:
            by_tenant.setdefault(row["tenant_id"], []).append(row["id"])
        deleted = 0
        for tenant_id, ids in by_tenant.items():
            async with self.database.scoped(tenant_id) as conn:
                _ = await conn.execute(_DELETE_JOBS, ids)
                deleted += _count(await conn.execute(_DELETE_CLAIMS, ids))
        return deleted

    async def next_claim_within(self, kinds: Iterable[str]) -> float | None:
        """The seconds until a job of one of `kinds` is ready, or a lease of one ends: the next
        claim that time alone makes possible. Zero or less when a job is ready now. `None` when
        none is coming."""
        async with self.database.unscoped(readonly=True) as conn:
            seconds = await conn.fetchval(_NEXT, list(kinds))
        return None if seconds is None else float(seconds)

    async def listen(self, woken: Callable[[], None]) -> None:
        """Call `woken` once the `LISTEN` connection opens, and each time a job is asked for in this
        schema. That connection is its own, outside the pool, and
        `app.store.budget.TEMPLATE_IN_PROCESS` counts it. Returns when it ends after it heard for
        `retry_after` seconds or more. Raises `ConnectionRefused` when it does not open, and
        `ConnectionLost` when it ends sooner."""
        conn: Any = await self.database.listen_connection()
        opened = time.monotonic()
        ended = asyncio.Event()

        def heard(*_: object) -> None:
            woken()

        def lost(_: object) -> None:
            ended.set()

        conn.add_termination_listener(lost)
        try:
            await self._listening(conn, heard)
            woken()
            _ = await ended.wait()
        finally:
            conn.remove_termination_listener(lost)
            await conn.close()
        if time.monotonic() - opened < self.database.retry_after:
            raise self._lost(f"ended within {self.database.retry_after} s of opening")

    async def _listening(self, conn: Any, heard: Callable[..., None]) -> None:
        try:
            await conn.add_listener(wakes(self.database.schema), heard)
        except failed_on_a_connection() as failed:
            if not conn.is_closed():
                raise
            raise self._lost(f"ended before it listened: {type(failed).__name__}") from failed

    def _lost(self, how: str) -> ConnectionLost:
        return ConnectionLost(f"the LISTEN connection {how}", retry_after=self.database.retry_after)


async def _moved(conn: Any, statement: str, claim: Claim, *values: object) -> None:
    """Run the move `statement` on the job of `claim`. Raises `JobMoveRefused` where the job or
    its claim is in no state the move leaves, so the statement wrote no row."""
    if await conn.execute(statement, UUID(claim.id), *values) != "UPDATE 1":
        raise JobMoveRefused(f"job {claim.id} or its claim is in no state the move leaves")


def _count(status: str) -> int:
    """The number of rows that the command status `status` of a `DELETE` names."""
    return int(status.removeprefix("DELETE "))
