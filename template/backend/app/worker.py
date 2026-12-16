"""The worker process: `python -m app.worker`. It claims jobs from Postgres, runs each through the
handler `app/jobs.py` names, and serves no request. The web process, `app.main:app`, starts no
job loop. `docs/adr/template/0027`.

`AT_ONCE` slots each claim one job at a time, and a slot that claims one wakes the others to look
again. A slot that finds no job waits until a job is asked for, which `pg_notify` tells it, until
a job that failed is ready or a lease ends, or until `SWEEP_SECONDS` pass. While a handler runs,
its slot renews the lease. A lease that ends stops the attempt, and the fence keeps the attempt
from writing anything after that. A handler that the database does not serve makes its job ready
again after the refusal's `Retry-After`, and the attempt does not count.

SIGTERM and SIGINT begin a graceful stop under `Shutdown`. `LISTEN` stops and idle slots exit.
Active handlers drain for `Shutdown.drain`, then receive cancel while lease renewal continues. Claims
returned on clean cancel keep their `ready_at`, wake waiting workers, and do not count an attempt.
Handlers that outlive `Shutdown.cancel`, and hard kills (`SIGKILL`, OOM), leave leases to expire. The
next claim then counts the attempt.

Each `Retention.period`, the worker deletes the jobs that ended more than `Retention.keep` ago,
as `RETENTION_ACTOR`, and the line `ended jobs deleted` counts them. `app/job_retention.py` holds
the project's numbers.

Each slot, the `LISTEN` connection and the deletes are loops of `app.loops.rounds`. In a
database outage each waits and runs again, and the `LISTEN` connection opens again and wakes the
slots to look. A step of an attempt that the database does not serve runs again until the lease
would end. When the database stays unavailable past `UNAVAILABLE_WITHIN_SECONDS`, the worker
stops with `DatabaseGone`.

The memory substrate runs its own jobs, in the web process, so this process refuses it.
"""

import asyncio
import contextlib
import functools
import math
import signal
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from app import log, units
from app.audit_events import acting_as
from app.environment import refuse_development_settings
from app.failing import AttemptsSpent, KindRetired
from app.identity.shared import Actor
from app.job_retention import RETENTION
from app.loop_watch import LoopWatch
from app.loops import DatabaseGone, rounds, wait_or_stop
from app.models.failures import Failure
from app.models.jobs import JsonObject
from app.pacing import every
from app.store import DatabaseUnavailable
from app.store.job_lifecycle import JobMoveRefused
from app.store.jobs import (
    MAX_ATTEMPTS,
    RETENTION_ACTOR,
    Asked,
    Claim,
    DeathRolledBack,
    Deferred,
    Failed,
    Handler,
    LeaseLost,
    Retention,
    Retired,
    attempted,
    fenced,
)
from app.store.loads import loading
from app.store.pg import PostgresDatabase
from app.store.pg_jobs import JobClaims
from app.waits import OutlivedItsCancel, cancelled_within
from app.wiring import TelemetrySettings, build, build_service_version, build_telemetry

if TYPE_CHECKING:
    from app.telemetry import Meters

AT_ONCE: Final = 4
"""How many jobs one worker process runs at once."""

SWEEP_SECONDS: Final = 30.0
"""The longest a slot with no job waits before it looks again, with no wake."""


@dataclass(frozen=True, kw_only=True)
class Shutdown:
    """How long each phase of a graceful stop waits, in seconds."""

    drain: float = 2.0
    cancel: float = 2.0
    return_within: float = 2.0
    close: float = 1.5

    def __post_init__(self) -> None:
        if not (math.isfinite(self.drain) and self.drain >= 0):
            raise ValueError(f"{self} holds a drain time that is not zero or above")
        positive = (self.cancel, self.return_within, self.close)
        if not all(math.isfinite(seconds) and seconds > 0 for seconds in positive):
            raise ValueError(f"{self} holds a time that is not above zero")


SHUTDOWN: Final = Shutdown()


class WorkerNeedsPostgres(RuntimeError):
    """The worker was started on the memory substrate, whose jobs only the web process can see."""


class _StopNow(Exception):
    pass


class _TimedOut(Exception):
    pass


class _Stuck:
    pass


async def _within[T](within: float, step: Callable[[], Awaitable[T]]) -> T:
    bound = asyncio.timeout(within)
    try:
        async with bound:
            return await step()
    except TimeoutError as waited:
        if not bound.expired():
            raise
        raise _TimedOut from waited


async def work(
    claims: JobClaims,
    *,
    at_once: int = AT_ONCE,
    sweep: float = SWEEP_SECONDS,
    stop: asyncio.Event | None = None,
    shutdown: Shutdown = SHUTDOWN,
    retention: Retention = RETENTION,
) -> None:
    """Claim and run the jobs of each kind of `claims.database`, `at_once` at a time, and delete
    the jobs past `retention`, until `stop` is set or this task is cancelled. A cancel of this
    task cancels each attempt and waits at most `shutdown.cancel` for it to end:
    `log.attempt_outlived_cancel` names each attempt that runs on, as a graceful stop does, and
    `log.renewal_outlived_cancel` each lease renewal. Raises
    `DatabaseGone` when the database stays unavailable past `UNAVAILABLE_WITHIN_SECONDS`."""
    wake = asyncio.Event()
    stopping = asyncio.Event() if stop is None else stop
    cancel_attempts = asyncio.Event()
    try:
        async with asyncio.TaskGroup() as group:
            listening = group.create_task(
                rounds("listen", lambda: claims.listen(wake.set), stop=stopping)
            )
            slots = [
                group.create_task(
                    rounds(
                        f"slot {slot}",
                        lambda: _claim_and_run(
                            claims, wake, sweep, stopping, cancel_attempts, shutdown
                        ),
                        stop=stopping,
                    )
                )
                for slot in range(at_once)
            ]
            _ = group.create_task(
                rounds(
                    "retention",
                    lambda: _delete_ended(claims, retention, stopping),
                    stop=stopping,
                )
            )
            if stop is not None:
                _ = group.create_task(
                    _coordinate_stop(stopping, wake, cancel_attempts, listening, slots, shutdown)
                )
    except* DatabaseGone as gone:
        first = gone.exceptions[0]
        raise first from first.__cause__


async def _delete_ended(claims: JobClaims, retention: Retention, stopping: asyncio.Event) -> None:
    deleted = 0
    with acting_as(RETENTION_ACTOR):
        for _ in range(retention.pages):
            page = await claims.delete_ended(retention.keep, retention.page)
            deleted += page
            if page < retention.page or stopping.is_set():
                break
    if deleted:
        log.ended_jobs_deleted(count=deleted, keep_seconds=retention.keep)
    await wait_or_stop(retention.period, stopping)


async def _coordinate_stop(
    stopping: asyncio.Event,
    wake: asyncio.Event,
    cancel_attempts: asyncio.Event,
    listening: asyncio.Task[None],
    slots: list[asyncio.Task[None]],
    shutdown: Shutdown,
) -> None:
    _ = await stopping.wait()
    wake.set()
    _ = listening.cancel()
    if slots and shutdown.drain > 0:
        _ = await asyncio.wait(slots, timeout=shutdown.drain)
    cancel_attempts.set()


async def _claim_and_run(
    claims: JobClaims,
    wake: asyncio.Event,
    sweep: float,
    stopping: asyncio.Event,
    cancel: asyncio.Event,
    shutdown: Shutdown,
) -> None:
    wake.clear()
    claim = await claims.claim(claims.database.kinds.keys())
    if claim is None:
        await _wait_for_job(claims, wake, stopping, sweep)
    else:
        wake.set()
        await run(claims, claim, stopping=stopping, cancel=cancel, shutdown=shutdown)


async def _wait_for_job(
    claims: JobClaims, wake: asyncio.Event, stopping: asyncio.Event, sweep: float
) -> None:
    if stopping.is_set():
        return
    coming = await claims.next_claim_within(claims.database.kinds.keys())
    within = sweep if coming is None else min(sweep, max(coming, 0.0))
    await _woken(wake, stopping, within)


async def _woken(wake: asyncio.Event, stopping: asyncio.Event, within: float) -> None:
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(within), asyncio.TaskGroup() as group:
            woke = group.create_task(wake.wait())
            stopped = group.create_task(stopping.wait())
            woke.add_done_callback(lambda _: stopped.cancel())
            stopped.add_done_callback(lambda _: woke.cancel())


class AttemptAbandoned(RuntimeError):
    """The database did not serve a step of an attempt before the attempt's lease would end."""


@dataclass
class _Held:
    until: float


async def run(
    claims: JobClaims,
    claim: Claim,
    *,
    stopping: asyncio.Event | None = None,
    cancel: asyncio.Event | None = None,
    shutdown: Shutdown = SHUTDOWN,
) -> None:
    """Run one attempt of the job `claim` holds, and end the job, make it ready again, or return
    the claim on graceful stop. A lost lease stops the attempt, and `log.lease_lost` names it. A
    step the database does not serve before the lease would end stops it too, and
    `log.attempt_abandoned` names it: the lease ends, and the next claim runs the job again. An end
    that finds the job or its claim in no state it leaves stops it as well, and
    `log.job_move_refused` names it. A job of a kind that is `Retired` ends dead with the cause
    `kind_retired`, and does not run."""
    held = _Held(claim.held_until)
    try:
        try:
            asked = await _asked(claims, claim, held, stopping)
            await _attempt(claims, claim, held, asked, stopping, cancel, shutdown)
        except _StopNow:
            await _return_claim(claims, claim, held, shutdown.return_within)
    except LeaseLost:
        log.lease_lost(kind=claim.kind, job=claim.id, attempt=claim.attempts)
    except (AttemptAbandoned, _TimedOut):
        log.attempt_abandoned(kind=claim.kind, job=claim.id, attempt=claim.attempts)
    except JobMoveRefused as refused:
        log.job_move_refused(kind=claim.kind, job=claim.id, attempt=claim.attempts, error=refused)


async def _asked(
    claims: JobClaims,
    claim: Claim,
    held: _Held,
    stopping: asyncio.Event | None,
) -> Asked:
    async with units.unit(lambda: f"job {claim.kind}", reads_a_snapshot=False):
        with fenced(claim):
            asked = await _served(held, lambda: claims.asked(claim), stopping)
    if stopping is not None and stopping.is_set():
        raise _StopNow
    return asked


async def _served[T](
    held: _Held,
    step: Callable[[], Awaitable[T]],
    stop: asyncio.Event | None = None,
    *,
    on_stop: type[BaseException] = _StopNow,
) -> T:
    while True:
        if stop is not None and stop.is_set():
            raise on_stop
        try:
            return await step()
        except DatabaseUnavailable as unavailable:
            log.database_unavailable(type(unavailable).__name__, unavailable.cause)
            if time.monotonic() + unavailable.retry_after >= held.until:
                raise AttemptAbandoned("the lease ends before the database serves") from unavailable
            await wait_or_stop(unavailable.retry_after, stop)


async def _return_step(claims: JobClaims, claim: Claim, held: _Held) -> None:
    async with units.unit(lambda: f"return of job {claim.kind}", reads_a_snapshot=False):
        await _served(held, lambda: claims.returned(claim))


async def _return_claim(claims: JobClaims, claim: Claim, held: _Held, within: float) -> None:
    deadline = min(held.until, time.monotonic() + within)
    await _within(within, lambda: _return_step(claims, claim, _Held(deadline)))
    log.claim_returned(kind=claim.kind, job=claim.id, attempt=claim.attempts)


async def _dead(
    claims: JobClaims,
    claim: Claim,
    held: _Held,
    *,
    cause: str,
    error: str,
    report: Callable[[Failure], Awaitable[None]],
    stop: asyncio.Event | None = None,
) -> None:
    failure = Failure(cause=cause)
    try:
        await _served(
            held,
            lambda: claims.dead(claim, cause, lambda: report(failure)),
            stop,
            on_stop=AttemptAbandoned,
        )
    except DeathRolledBack as rolled_back:
        log.job_failed(kind=claim.kind, job=claim.id, attempt=claim.attempts, error=rolled_back)
        await _served(held, lambda: claims.again(claim), stop, on_stop=AttemptAbandoned)
        return
    log.job_dead(
        kind=claim.kind,
        job=claim.id,
        attempts=min(claim.attempts, MAX_ATTEMPTS),
        cause=cause,
        error=error,
    )


async def _unreported(_failure: Failure) -> None:
    return None


async def _finish(
    stopping: asyncio.Event | None,
    cancel: asyncio.Event | None,
    shutdown: Shutdown,
    held: _Held,
    step: Callable[[_Held, asyncio.Event | None], Awaitable[None]],
) -> None:
    if stopping is None or not stopping.is_set():
        await step(held, cancel)
        return
    bounded = _Held(min(held.until, time.monotonic() + shutdown.return_within))
    await _within(shutdown.return_within, lambda: step(bounded, None))


@asynccontextmanager
async def _in_attempt(claim: Claim, actor: Actor) -> AsyncGenerator[None]:
    async with units.unit(lambda: f"job {claim.kind}", reads_a_snapshot=False):
        with fenced(claim), acting_as(actor), loading():
            yield


async def _run_handler(
    claim: Claim, asked: Asked, handler: Handler
) -> JsonObject | Failed | Deferred:
    async with _in_attempt(claim, asked.actor):
        return await attempted(
            handler,
            claim.tenant_id,
            asked,
            job=claim.id,
            kind=claim.kind,
            attempt=claim.attempts,
        )


async def _finish_attempt(
    claims: JobClaims,
    claim: Claim,
    held: _Held,
    result: JsonObject | Failed | Deferred,
    report: Callable[[Failure], Awaitable[None]],
    stop: asyncio.Event | None = None,
) -> None:
    if isinstance(result, Deferred):
        await _served(
            held, lambda: claims.deferred(claim, result.after), stop, on_stop=AttemptAbandoned
        )
    elif not isinstance(result, Failed):
        await _served(held, lambda: claims.done(claim, result), stop, on_stop=AttemptAbandoned)
        log.job_done(kind=claim.kind, job=claim.id, attempt=claim.attempts)
    elif claim.attempts >= MAX_ATTEMPTS:
        await _dead(
            claims, claim, held, cause=result.cause, error=result.error, report=report, stop=stop
        )
    else:
        await _served(held, lambda: claims.again(claim), stop, on_stop=AttemptAbandoned)


async def _attempt(
    claims: JobClaims,
    claim: Claim,
    held: _Held,
    asked: Asked,
    stopping: asyncio.Event | None,
    cancel: asyncio.Event | None,
    shutdown: Shutdown,
) -> None:
    handler = claims.database.kinds[claim.kind]
    if isinstance(handler, Retired):
        async with _in_attempt(claim, asked.actor):
            await _finish(
                stopping,
                cancel,
                shutdown,
                held,
                lambda end_held, stop: _dead(
                    claims,
                    claim,
                    end_held,
                    cause=KindRetired.cause,
                    error=KindRetired.__name__,
                    report=_unreported,
                    stop=stop,
                ),
            )
        return

    def report(failure: Failure) -> Awaitable[None]:
        return handler.dead(claim.tenant_id, asked.input, failure)

    if claim.attempts > MAX_ATTEMPTS:
        async with _in_attempt(claim, asked.actor):
            await _finish(
                stopping,
                cancel,
                shutdown,
                held,
                lambda end_held, stop: _dead(
                    claims,
                    claim,
                    end_held,
                    cause=AttemptsSpent.cause,
                    error=AttemptsSpent.__name__,
                    report=report,
                    stop=stop,
                ),
            )
        return
    result = await _renewing(
        claims, claim, held, _run_handler(claim, asked, handler), cancel, shutdown
    )
    if isinstance(result, _Stuck):
        return
    async with _in_attempt(claim, asked.actor):
        await _finish(
            stopping,
            cancel,
            shutdown,
            held,
            lambda end_held, stop: _finish_attempt(claims, claim, end_held, result, report, stop),
        )


def _report_late_failure(claim: Claim, task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if isinstance(error, LeaseLost):
        log.lease_lost(kind=claim.kind, job=claim.id, attempt=claim.attempts)
    elif error is not None:
        log.job_failed(kind=claim.kind, job=claim.id, attempt=claim.attempts, error=error)


def _left_running(
    claim: Claim,
    task: asyncio.Task[Any],
    seconds: float,
    outlived: Callable[..., None],
    left: set[asyncio.Task[Any]],
) -> None:
    outlived(kind=claim.kind, job=claim.id, attempt=claim.attempts, seconds=seconds)
    task.add_done_callback(functools.partial(_report_late_failure, claim))
    left.add(task)


async def _stop(task: asyncio.Task[Any], within: float) -> None:
    await cancelled_within((task,), within)
    if not task.cancelled():
        _ = task.result()


async def _stop_renewer(
    claim: Claim, renewer: asyncio.Task[None], within: float, left: set[asyncio.Task[Any]]
) -> None:
    try:
        await _stop(renewer, within)
    except OutlivedItsCancel:
        _left_running(claim, renewer, within, log.renewal_outlived_cancel, left)


async def _abort(
    claim: Claim,
    running: asyncio.Task[Any],
    renewer: asyncio.Task[None],
    stopper: asyncio.Task[Any],
    within: float,
    left: set[asyncio.Task[Any]],
) -> None:
    tasks = tuple(task for task in (running, renewer, stopper) if task not in left)
    try:
        await cancelled_within(tasks, within)
    except OutlivedItsCancel as outlived:
        if stopper in outlived.still:
            raise
        if running in outlived.still:
            _left_running(claim, running, within, log.attempt_outlived_cancel, left)
        if renewer in outlived.still:
            _left_running(claim, renewer, within, log.renewal_outlived_cancel, left)
    for task in tasks:
        if task.done():
            _report_late_failure(claim, task)


async def _settle[T](
    claim: Claim,
    running: asyncio.Task[T],
    renewer: asyncio.Task[None],
    within: float,
    left: set[asyncio.Task[Any]],
    *,
    stopped: bool,
) -> T | _Stuck:
    cancelled_for_stop = False
    if not running.done():
        cancelled_for_stop = stopped
        try:
            await cancelled_within((running,), within)
        except OutlivedItsCancel:
            _left_running(claim, running, within, log.attempt_outlived_cancel, left)
            await _stop_renewer(claim, renewer, within, left)
            return _Stuck()
    if not running.cancelled():
        _ = running.exception()
    await _stop_renewer(claim, renewer, within, left)
    if cancelled_for_stop and running.cancelled():
        raise _StopNow
    return running.result()


async def _renewing[T](
    claims: JobClaims,
    claim: Claim,
    held: _Held,
    attempt: Coroutine[Any, Any, T],
    cancel: asyncio.Event | None,
    shutdown: Shutdown,
) -> T | _Stuck:
    loop = asyncio.get_running_loop()
    running = loop.create_task(attempt, name=f"attempt {claim.attempts} of job {claim.id}")
    renewer = loop.create_task(_renew(claims, claim, held), name=f"renewal of job {claim.id}")
    stopper = loop.create_task(
        (asyncio.Event() if cancel is None else cancel).wait(), name=f"stop of job {claim.id}"
    )
    left: set[asyncio.Task[Any]] = set()
    try:
        done, _ = await asyncio.wait(
            (running, renewer, stopper), return_when=asyncio.FIRST_COMPLETED
        )
        await _stop(stopper, shutdown.cancel)
        return await _settle(
            claim, running, renewer, shutdown.cancel, left, stopped=stopper in done
        )
    except asyncio.CancelledError:
        await _abort(claim, running, renewer, stopper, shutdown.cancel, left)
        raise


async def _renew(claims: JobClaims, claim: Claim, held: _Held) -> None:
    async for _ in every(claims.leases.renewal):
        try:
            async with units.unit(lambda: f"renewal of job {claim.kind}", reads_a_snapshot=False):
                held.until = await claims.renew(claim)
        except DatabaseUnavailable as unavailable:
            log.database_unavailable(type(unavailable).__name__, unavailable.cause)


async def _main() -> None:
    refuse_development_settings()
    log.configure(build_service_version())
    database = build(serves_requests=False, listens=True)
    if not isinstance(database, PostgresDatabase):
        raise WorkerNeedsPostgres(
            "DATABASE_URL is unset. The memory substrate runs its own jobs in the web process, "
            "and no other process can see them. Set DATABASE_URL, or run no worker."
        )
    await serve(database, _meters(build_telemetry()))


async def serve(
    database: PostgresDatabase,
    meters: "Meters | None",
    *,
    shutdown: Shutdown = SHUTDOWN,
) -> None:
    """Check the schema, then claim and run jobs until SIGTERM or SIGINT. With `meters`, report
    the pool, each wait for a connection and how late the event loop ran. Stop `meters`, then
    close `database` within `shutdown.close`. When either passes its bound, `log.stop_timed_out`
    names it. When closing `database` passes its bound, remaining connections terminate."""
    try:
        if meters is not None:
            meters.observe(database)
        checked = await database.check()
        log.serving(database.name, checked.version, checked.newer)
        log.working(
            substrate=database.name,
            schema=database.schema,
            kinds=tuple(database.kinds),
            at_once=AT_ONCE,
        )
        await _until_stopped(JobClaims(database), meters, shutdown)
    finally:
        deadline = time.monotonic() + shutdown.close
        try:
            await _stop_meters(meters, shutdown.close / 2)
        finally:
            await _close_database(database, max(deadline - time.monotonic(), 0.001))


async def _stop_meters(meters: "Meters | None", within: float) -> None:
    if meters is None:
        return
    try:
        await _within(within, lambda: asyncio.to_thread(meters.shutdown))
    except _TimedOut:
        log.stop_timed_out(what="meters", seconds=within)


async def _close_database(database: PostgresDatabase, within: float) -> None:
    try:
        await _within(within, database.close)
    except _TimedOut:
        log.stop_timed_out(what="database", seconds=within)
        database.terminate()


def _meters(settings: TelemetrySettings | None) -> "Meters | None":
    """The meters that `settings` names, or `None` without settings. Imports `app.telemetry`
    only with settings."""
    if settings is None:
        return None
    from app import telemetry

    return telemetry.meters(settings, telemetry.otlp_metrics(settings))


async def _until_stopped(
    claims: JobClaims, meters: "Meters | None", shutdown: Shutdown = SHUTDOWN
) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    stopping = (signal.SIGTERM, signal.SIGINT)
    for sig in stopping:
        loop.add_signal_handler(sig, stop.set)
    try:
        with LoopWatch(None if meters is None else meters.loop_delay()):
            await work(claims, stop=stop, shutdown=shutdown)
    finally:
        for sig in stopping:
            _ = loop.remove_signal_handler(sig)


def main() -> None:
    """Run the worker until SIGTERM or SIGINT."""
    asyncio.run(_main())


if __name__ == "__main__":
    main()
