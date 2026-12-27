"""The worker is a process of its own, and the web process never runs it.
`docs/adr/template/0027`."""

import asyncio
import contextlib
import math
import signal
import threading
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any, Final, cast, override
from uuid import uuid4

import pytest

from app import log
from app.identity.shared import Actor
from app.loops import DatabaseGone
from app.models.jobs import JsonObject
from app.store import Checked, Database, DatabaseUnavailable
from app.store.budget import Draws
from app.store.jobs import LEASES, Asked, Claim, Handler, Kinds, LeaseLost, Leases, Retention
from app.store.pg import ConnectionRefused, PostgresDatabase
from app.store.pg_jobs import JobClaims
from app.telemetry import Meters
from app.worker import SHUTDOWN, Shutdown, serve, work
from tests.bounds import STOPS, watched_bounds
from tests.clock import elapse, hold_the_thread
from tests.conftest import Logged

ONE_PROCESS: Final = Draws(instances=1, in_process={}, outside={})
WITHIN: Final = 15.0
"""The longest a test waits for a worker to end."""
ASKER: Final = Actor(issuer="a-test", subject="the-asker", name="The asker")
LONG_LEASES: Final = Leases(lease=60.0, renewal=20.0, retry=0.01)


class GoneClaims(JobClaims):
    """Claims whose database is gone: each loop of the worker raises `DatabaseGone` at once."""

    @override
    async def listen(self, woken: Callable[[], None]) -> None:
        raise DatabaseGone("the database is gone")

    @override
    async def claim(self, kinds: Iterable[str]) -> Claim | None:
        raise DatabaseGone("the database is gone")

    @override
    async def delete_ended(self, keep: float, page: int) -> int:
        raise DatabaseGone("the database is gone")


class FakeClaims(JobClaims):
    """In-memory `JobClaims` double for `app.worker`."""

    def __init__(
        self,
        database: PostgresDatabase,
        *,
        leases: Leases = LONG_LEASES,
        on_claim: Callable[[], Awaitable[Claim | None]] | None = None,
        on_asked: Callable[[Claim], Awaitable[Asked | None]] | None = None,
        on_renew: Callable[[Claim], Awaitable[float | None]] | None = None,
        on_done: Callable[[Claim, JsonObject], Awaitable[None]] | None = None,
        on_return: Callable[[Claim], Awaitable[None]] | None = None,
        ended_pages: tuple[int, ...] = (),
    ) -> None:
        super().__init__(database, leases)
        self._ended_pages: list[int] = list(ended_pages)
        self.deletes_asked: list[tuple[float, int]] = []
        self._on_claim: Callable[[], Awaitable[Claim | None]] | None = on_claim
        self._on_asked: Callable[[Claim], Awaitable[Asked | None]] | None = on_asked
        self._on_renew: Callable[[Claim], Awaitable[float | None]] | None = on_renew
        self._on_done: Callable[[Claim, JsonObject], Awaitable[None]] | None = on_done
        self._on_return: Callable[[Claim], Awaitable[None]] | None = on_return
        self.listened: int = 0
        self.claims_asked: int = 0
        self.returned_claims: list[Claim] = []
        self.done_claims: list[tuple[Claim, JsonObject]] = []
        self.again_claims: list[Claim] = []

    @override
    async def listen(self, woken: Callable[[], None]) -> None:
        self.listened += 1
        woken()
        _ = await asyncio.Event().wait()

    @override
    async def claim(self, kinds: Iterable[str]) -> Claim | None:
        self.claims_asked += 1
        if self._on_claim is None:
            return None
        return await self._on_claim()

    @override
    async def next_claim_within(self, kinds: Iterable[str]) -> float | None:
        return None

    @override
    async def delete_ended(self, keep: float, page: int) -> int:
        self.deletes_asked.append((keep, page))
        return self._ended_pages.pop(0) if self._ended_pages else 0

    @override
    async def asked(self, claim: Claim) -> Asked:
        if self._on_asked is not None and (asked := await self._on_asked(claim)) is not None:
            return asked
        return Asked(input={}, actor=ASKER)

    @override
    async def renew(self, claim: Claim) -> float:
        if self._on_renew is not None and (until := await self._on_renew(claim)) is not None:
            return until
        return time.monotonic() + self.leases.lease

    @override
    async def done(self, claim: Claim, outcome: JsonObject) -> None:
        if self._on_done is not None:
            await self._on_done(claim, outcome)
        self.done_claims.append((claim, outcome))

    @override
    async def again(self, claim: Claim) -> None:
        self.again_claims.append(claim)

    @override
    async def returned(self, claim: Claim) -> None:
        if self._on_return is not None:
            await self._on_return(claim)
        self.returned_claims.append(claim)


@dataclass(frozen=True)
class _FakeMeters(Meters):
    on_shutdown: Callable[[], None]

    @override
    def observe(self, database: Database) -> None:
        return None

    @override
    def loop_delay(self) -> Callable[[float], None]:
        return lambda _delay: None

    @override
    def shutdown(self) -> None:
        self.on_shutdown()


class _FakeDatabase(PostgresDatabase):
    def __init__(
        self,
        *,
        on_listen: asyncio.Event | None = None,
        on_close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(
            dsn="postgresql://nowhere.invalid/app", draws=ONE_PROCESS, kinds=lambda _: {}
        )
        self._on_listen: asyncio.Event | None = on_listen
        self._on_close: Callable[[], Awaitable[None]] | None = on_close
        self.terminated: bool = False

    @override
    async def check(self) -> Checked:
        return Checked(version="0001", newer=())

    @override
    async def listen_connection(self) -> Any:
        if self._on_listen is not None:
            self._on_listen.set()
        raise ConnectionRefused("database unavailable for test", retry_after=10)

    @override
    async def dedicated(self) -> Any:
        raise ConnectionRefused("database unavailable for test", retry_after=10)

    @override
    @asynccontextmanager
    async def lent(self) -> AsyncGenerator[Any]:
        yield await self.dedicated()

    @override
    @asynccontextmanager
    async def unscoped(self, *, readonly: bool = False) -> AsyncGenerator[Any]:
        _ = readonly
        yield await self.dedicated()

    @override
    async def close(self) -> None:
        if self._on_close is not None:
            await self._on_close()

    @override
    def terminate(self) -> None:
        self.terminated = True


class DrainSignals(FakeClaims):
    """`FakeClaims` whose `LISTEN` sets `drain_began` when the stop cancels it, as the drain
    begins."""

    def __init__(
        self, database: PostgresDatabase, *, on_claim: Callable[[], Awaitable[Claim | None]]
    ) -> None:
        super().__init__(database, on_claim=on_claim)
        self.drain_began: asyncio.Event = asyncio.Event()

    @override
    async def listen(self, woken: Callable[[], None]) -> None:
        try:
            await super().listen(woken)
        finally:
            self.drain_began.set()


def _claim() -> Claim:
    return Claim(
        id=str(uuid4()),
        tenant_id="default",
        kind="work",
        token=uuid4(),
        attempts=1,
        held_until=time.monotonic() + 30.0,
    )


def _fake_database(
    run_handler: Callable[[str, JsonObject], Awaitable[JsonObject]],
) -> PostgresDatabase:
    def kinds(_database: PostgresDatabase) -> Kinds:
        return {"work": Handler(JsonObject, run_handler)}

    return PostgresDatabase(dsn="postgresql://nowhere.invalid/app", draws=ONE_PROCESS, kinds=kinds)


def _claim_once(
    issued: Claim, *, on_claim: Callable[[], None] | None = None
) -> Callable[[], Awaitable[Claim | None]]:
    given = False

    async def claim() -> Claim | None:
        nonlocal given
        if given:
            return None
        given = True
        if on_claim is not None:
            on_claim()
        return issued

    return claim


async def _stop_after_start(
    claims: FakeClaims,
    started: asyncio.Event,
    stop: asyncio.Event,
    *,
    ends: tuple[float, ...] = (STOPS.drain,),
    after_stop: Callable[[], Awaitable[None]] | None = None,
) -> list[float]:
    """Run a worker under `STOPS`, stop it once `started`, end each bound in `ends` as soon as
    the worker waits for it, and return the bounds that ended."""

    async def trigger() -> None:
        _ = await started.wait()
        bounds.at_once(*ends)
        stop.set()
        if after_stop is not None:
            await after_stop()

    with watched_bounds() as bounds:
        async with asyncio.timeout(WITHIN), asyncio.TaskGroup() as group:
            _ = group.create_task(work(claims, at_once=1, stop=stop, shutdown=STOPS))
            _ = group.create_task(trigger())
    return bounds.ran_out


async def test_a_worker_whose_database_is_gone_stops_with_database_gone() -> None:
    database = PostgresDatabase(
        dsn="postgresql://nowhere.invalid/app", draws=ONE_PROCESS, kinds=lambda _: {}
    )

    with pytest.raises(DatabaseGone, match="the database is gone"):
        await work(GoneClaims(database), at_once=2)


@pytest.mark.parametrize(
    "fields",
    [
        {"drain": -0.1},
        {"drain": math.inf},
        {"drain": math.nan},
        {"cancel": 0.0},
        {"return_within": 0.0},
        {"close": -1.0},
        {"cancel": math.inf},
    ],
)
def test_shutdown_refuses_invalid_bounds(fields: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="Shutdown"):
        _ = Shutdown(**fields)


def test_shutdown_allows_zero_drain() -> None:
    assert Shutdown(drain=0.0).drain == 0.0


async def test_a_worker_whose_stop_is_already_set_claims_nothing() -> None:
    async def noop(_tenant_id: str, _input: JsonObject) -> JsonObject:
        return {}

    claims = FakeClaims(_fake_database(noop))
    stop = asyncio.Event()
    stop.set()

    await work(claims, at_once=2, stop=stop)

    assert (claims.listened, claims.claims_asked) == (0, 0)


async def _until_logged(logged: Logged, message: str) -> list[dict[str, Any]]:
    """Each line logged until a line with `message`, within 5 s."""
    lines: list[dict[str, Any]] = []
    async with asyncio.timeout(5.0):
        while not any(line["message"] == message for line in lines):
            await elapse(0.01)
            lines.extend(logged())
    return lines


async def _one_retention_round(
    ended_pages: tuple[int, ...], retention: Retention, logged: Logged
) -> tuple[FakeClaims, list[dict[str, Any]]]:
    async def noop(_tenant_id: str, _input: JsonObject) -> JsonObject:
        return {}

    log.configure(None)
    claims = FakeClaims(_fake_database(noop), ended_pages=ended_pages)
    stop = asyncio.Event()
    working = asyncio.get_running_loop().create_task(
        work(claims, at_once=1, stop=stop, retention=retention)
    )
    try:
        lines = await _until_logged(logged, "ended jobs deleted")
    finally:
        stop.set()
        await working
    return claims, [line for line in lines if line["message"] == "ended jobs deleted"]


ROUND: Final = Retention(keep=60.0, period=3600.0, page=2, pages=3)


async def test_a_retention_round_deletes_no_more_than_its_pages(logged: Logged) -> None:
    claims, deleted = await _one_retention_round((2, 2, 2, 2), ROUND, logged)

    assert claims.deletes_asked == [(60.0, 2)] * 3
    assert [line["count"] for line in deleted] == [6]


async def test_a_retention_round_ends_at_its_first_short_page(logged: Logged) -> None:
    claims, deleted = await _one_retention_round((2, 1, 2), ROUND, logged)

    assert claims.deletes_asked == [(60.0, 2)] * 2
    assert [line["count"] for line in deleted] == [3]


async def test_a_claim_acquired_while_stopping_is_returned_without_running(
    logged: Logged,
) -> None:
    log.configure(None)
    ran = False
    stop = asyncio.Event()
    issued = _claim()

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        nonlocal ran
        ran = True
        return {}

    claims = FakeClaims(_fake_database(handler), on_claim=_claim_once(issued, on_claim=stop.set))

    await work(claims, at_once=1, stop=stop)

    assert not ran
    assert claims.returned_claims == [issued]
    assert [line["job"] for line in logged() if line["message"] == "claim returned"] == [issued.id]


async def test_an_in_flight_attempt_stopped_gracefully_returns_its_claim(
    logged: Logged,
) -> None:
    log.configure(None)
    started, stop = asyncio.Event(), asyncio.Event()
    issued = _claim()

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        _ = await asyncio.Event().wait()
        return {}

    claims = FakeClaims(_fake_database(handler), on_claim=_claim_once(issued))
    await _stop_after_start(claims, started, stop)

    assert claims.returned_claims == [issued]
    assert claims.done_claims == []
    assert [line["job"] for line in logged() if line["message"] == "claim returned"] == [issued.id]


async def test_an_attempt_that_outlives_cancel_does_not_return_its_claim(
    logged: Logged,
) -> None:
    log.configure(None)
    started, release, finished, stop = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    issued = _claim()

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        try:
            try:
                _ = await asyncio.Event().wait()
            except asyncio.CancelledError:
                _ = await release.wait()
            return {}
        finally:
            finished.set()

    claims = FakeClaims(_fake_database(handler), on_claim=_claim_once(issued))
    try:
        _ = await _stop_after_start(claims, started, stop, ends=(STOPS.drain, STOPS.cancel))
    finally:
        release.set()
        _ = await finished.wait()

    assert claims.returned_claims == []
    assert [line["job"] for line in logged() if line["message"] == "attempt outlived cancel"] == [
        issued.id
    ]


async def test_an_attempt_that_finishes_during_drain_commits_done() -> None:
    started, finish, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    issued = _claim()

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        _ = await finish.wait()
        return {"ended": True}

    claims = DrainSignals(_fake_database(handler), on_claim=_claim_once(issued))

    async def release_finish() -> None:
        _ = await claims.drain_began.wait()
        finish.set()

    _ = await _stop_after_start(claims, started, stop, ends=(), after_stop=release_finish)

    assert claims.done_claims == [(issued, {"ended": True})]
    assert claims.returned_claims == []


async def test_an_attempt_that_fails_during_drain_marks_again() -> None:
    started, finish, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    issued = _claim()

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        _ = await finish.wait()
        raise RuntimeError("handler failed")

    claims = DrainSignals(_fake_database(handler), on_claim=_claim_once(issued))

    async def release_finish() -> None:
        _ = await claims.drain_began.wait()
        finish.set()

    await _stop_after_start(
        claims,
        started,
        stop,
        ends=(),
        after_stop=release_finish,
    )

    assert claims.again_claims == [issued]
    assert claims.returned_claims == []


async def test_return_claim_is_bounded_when_database_is_unavailable(
    logged: Logged,
) -> None:
    log.configure(None)
    started, stop = asyncio.Event(), asyncio.Event()
    issued = _claim()

    async def unavailable_return(_claim: Claim) -> None:
        raise DatabaseUnavailable("down", retry_after=3600)

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        _ = await asyncio.Event().wait()
        return {}

    claims = FakeClaims(
        _fake_database(handler),
        on_claim=_claim_once(issued),
        on_return=unavailable_return,
    )
    ran_out = await _stop_after_start(claims, started, stop)

    assert ran_out == [STOPS.drain]
    assert claims.returned_claims == []
    assert [line["job"] for line in logged() if line["message"] == "attempt abandoned"] == [
        issued.id
    ]


async def test_return_claim_is_bounded_when_returned_hangs(logged: Logged) -> None:
    log.configure(None)
    started, stop = asyncio.Event(), asyncio.Event()
    issued = _claim()

    async def hang_return(_claim: Claim) -> None:
        _ = await asyncio.Event().wait()

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        _ = await asyncio.Event().wait()
        return {}

    claims = FakeClaims(
        _fake_database(handler),
        on_claim=_claim_once(issued),
        on_return=hang_return,
    )
    ran_out = await _stop_after_start(
        claims, started, stop, ends=(STOPS.drain, STOPS.return_within)
    )

    assert ran_out == [STOPS.drain, STOPS.return_within]
    assert claims.returned_claims == []
    assert [line["job"] for line in logged() if line["message"] == "attempt abandoned"] == [
        issued.id
    ]


async def _set_on(ready: asyncio.Event, stop: asyncio.Event) -> None:
    _ = await ready.wait()
    stop.set()


async def test_return_claim_propagates_inner_timeout_error() -> None:
    started, stop = asyncio.Event(), asyncio.Event()
    issued = _claim()

    async def timeout_return(_claim: Claim) -> None:
        raise TimeoutError("inner timeout")

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        _ = await asyncio.Event().wait()
        return {}

    claims = FakeClaims(
        _fake_database(handler),
        on_claim=_claim_once(issued),
        on_return=timeout_return,
    )
    trigger = asyncio.get_running_loop().create_task(_set_on(started, stop))
    try:
        with watched_bounds() as bounds, pytest.raises(ExceptionGroup) as caught:
            bounds.at_once(STOPS.drain)
            await work(claims, at_once=1, stop=stop, shutdown=STOPS)
    finally:
        if not trigger.done():
            _ = trigger.cancel()
        _ = await asyncio.wait([trigger])
    [err] = caught.value.exceptions
    assert isinstance(err, TimeoutError) and str(err) == "inner timeout"


def _hold_handler(
    started: asyncio.Event,
    release: asyncio.Event,
    finished: asyncio.Event,
    *,
    error: BaseException | None = None,
    first_cancel: asyncio.Event | None = None,
) -> Callable[[str, JsonObject], Awaitable[JsonObject]]:
    async def run(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        try:
            try:
                _ = await asyncio.Event().wait()
            except asyncio.CancelledError as cancelled:
                if first_cancel is not None:
                    first_cancel.set()
                _ = await release.wait()
                if error is not None:
                    raise error from cancelled
            return {}
        finally:
            finished.set()

    return run


async def _cancel_during_settle(
    claims: FakeClaims,
    started: asyncio.Event,
    renew_started: asyncio.Event,
    first_cancel: asyncio.Event,
) -> None:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    with watched_bounds() as bounds:
        worker_task = loop.create_task(work(claims, at_once=1, stop=stop, shutdown=STOPS))
        _ = await started.wait()
        _ = await renew_started.wait()
        bounds.at_once(STOPS.drain)
        stop.set()
        _ = await first_cancel.wait()
        _ = worker_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker_task


async def test_external_cancel_during_settle_aborts_renewer_cleanly() -> None:
    started, renew_started, release, finished = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    renew_cancelled, first_cancel = asyncio.Event(), asyncio.Event()
    issued = _claim()
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    loop_errors: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))

    async def trap_renew(_claim: Claim) -> float:
        renew_started.set()
        try:
            _ = await asyncio.Event().wait()
            return 0.0
        except asyncio.CancelledError:
            renew_cancelled.set()
            raise

    claims = FakeClaims(
        _fake_database(_hold_handler(started, release, finished, first_cancel=first_cancel)),
        leases=Leases(renewal=0.005, retry=0.01),
        on_claim=_claim_once(issued),
        on_renew=trap_renew,
    )
    try:
        await _cancel_during_settle(claims, started, renew_started, first_cancel)
    finally:
        release.set()
        _ = await finished.wait()
        loop.set_exception_handler(previous_handler)

    assert renew_cancelled.is_set()
    assert claims.returned_claims == []
    assert loop_errors == []


async def test_an_outside_cancel_in_a_stalled_drain_ends_work_within_the_cancel_bound(
    logged: Logged,
) -> None:
    log.configure(None)
    started, release, finished, stop = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    issued = _claim()
    claims = DrainSignals(
        _fake_database(_hold_handler(started, release, finished)), on_claim=_claim_once(issued)
    )
    with watched_bounds() as bounds:
        bounds.at_once(STOPS.cancel)
        worker_task = asyncio.get_running_loop().create_task(
            work(claims, at_once=1, stop=stop, shutdown=replace(STOPS, drain=SHUTDOWN.drain))
        )
        _ = await started.wait()
        stop.set()
        _ = await claims.drain_began.wait()
        hold_the_thread(SHUTDOWN.drain)
        _ = worker_task.cancel()
        try:
            done, _ = await asyncio.wait((worker_task,), timeout=WITHIN)
        finally:
            release.set()
            _ = await finished.wait()

    assert worker_task in done
    assert worker_task.cancelled()
    assert [line["job"] for line in logged() if line["message"] == "attempt outlived cancel"] == [
        issued.id
    ]


def _renew_until_released(
    renew_started: asyncio.Event, release: asyncio.Event
) -> Callable[[Claim], Awaitable[float | None]]:
    async def renew(_claim: Claim) -> float:
        renew_started.set()
        try:
            _ = await asyncio.Event().wait()
        except asyncio.CancelledError:
            _ = await release.wait()
            raise
        return 0.0

    return renew


def _outlived(lines: list[dict[str, Any]]) -> dict[str, list[str]]:
    return {
        message: [line["job"] for line in lines if line["message"] == message]
        for message in ("attempt outlived cancel", "renewal outlived cancel")
    }


async def test_an_outside_cancel_names_an_attempt_and_a_renewal_that_outlive_it(
    logged: Logged,
) -> None:
    log.configure(None)
    started, renew_started, release, finished = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    issued = _claim()
    claims = FakeClaims(
        _fake_database(_hold_handler(started, release, finished)),
        leases=Leases(renewal=0.005, retry=0.01),
        on_claim=_claim_once(issued),
        on_renew=_renew_until_released(renew_started, release),
    )
    with watched_bounds() as bounds:
        worker_task = asyncio.get_running_loop().create_task(
            work(claims, at_once=1, shutdown=STOPS)
        )
        _ = await started.wait()
        _ = await renew_started.wait()
        bounds.at_once(STOPS.cancel)
        _ = worker_task.cancel()
        try:
            done, _ = await asyncio.wait((worker_task,), timeout=WITHIN)
        finally:
            release.set()
            _ = await finished.wait()

    assert worker_task in done
    assert worker_task.cancelled()
    assert _outlived(logged()) == {
        "attempt outlived cancel": [issued.id],
        "renewal outlived cancel": [issued.id],
    }


async def test_a_graceful_stop_names_an_attempt_and_a_renewal_that_outlive_it(
    logged: Logged,
) -> None:
    log.configure(None)
    started, renew_started, release, finished, stop = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    issued = _claim()
    claims = FakeClaims(
        _fake_database(_hold_handler(started, release, finished)),
        leases=Leases(renewal=0.005, retry=0.01),
        on_claim=_claim_once(issued),
        on_renew=_renew_until_released(renew_started, release),
    )
    with watched_bounds() as bounds:
        working = asyncio.get_running_loop().create_task(
            work(claims, at_once=1, stop=stop, shutdown=STOPS)
        )
        _ = await started.wait()
        _ = await renew_started.wait()
        bounds.at_once(STOPS.drain, STOPS.cancel)
        stop.set()
        try:
            async with asyncio.timeout(WITHIN):
                await working
        finally:
            release.set()
            _ = await finished.wait()

    assert claims.returned_claims == []
    assert _outlived(logged()) == {
        "attempt outlived cancel": [issued.id],
        "renewal outlived cancel": [issued.id],
    }


def _ignores_each_cancel(
    started: asyncio.Event, release: asyncio.Event, finished: asyncio.Event
) -> Callable[[str, JsonObject], Awaitable[JsonObject]]:
    async def run(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        try:
            while not release.is_set():
                with contextlib.suppress(asyncio.CancelledError):
                    _ = await release.wait()
            return {}
        finally:
            finished.set()

    return run


async def test_an_outside_cancel_after_a_stop_left_an_attempt_reports_it_once(
    logged: Logged,
) -> None:
    log.configure(None)
    started, renew_started, release, finished, stop = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    issued = _claim()
    claims = FakeClaims(
        _fake_database(_ignores_each_cancel(started, release, finished)),
        leases=Leases(renewal=0.005, retry=0.01),
        on_claim=_claim_once(issued),
        on_renew=_renew_until_released(renew_started, release),
    )
    with watched_bounds() as bounds:
        worker_task = asyncio.get_running_loop().create_task(
            work(claims, at_once=1, stop=stop, shutdown=replace(STOPS, drain=0.0))
        )
        _ = await started.wait()
        _ = await renew_started.wait()
        bounds.at_once(STOPS.cancel)
        stop.set()
        try:
            lines = await _until_logged(logged, "attempt outlived cancel")
            _ = worker_task.cancel()
            done, _ = await asyncio.wait((worker_task,), timeout=WITHIN)
        finally:
            release.set()
            _ = await finished.wait()
    lines.extend(logged())

    assert worker_task in done
    assert _outlived(lines)["attempt outlived cancel"] == [issued.id]


def _blocking_meters(release: threading.Event) -> _FakeMeters:
    def block() -> None:
        _ = release.wait(timeout=WITHIN)

    return _FakeMeters(meter_provider=cast(Any, None), on_shutdown=block)


async def _serve_until_sigterm(
    database: PostgresDatabase,
    meters: Meters | None,
    ready: asyncio.Event,
) -> None:
    async def send_sigterm() -> None:
        _ = await ready.wait()
        signal.raise_signal(signal.SIGTERM)

    async with asyncio.TaskGroup() as group:
        _ = group.create_task(serve(database, meters))
        _ = group.create_task(send_sigterm())


async def test_serve_bounds_meters_and_database_close(logged: Logged) -> None:
    log.configure(None)
    release = threading.Event()
    ready = asyncio.Event()
    meters = _blocking_meters(release)

    async def hang_close() -> None:
        _ = await asyncio.Event().wait()

    database = _FakeDatabase(on_listen=ready, on_close=hang_close)
    with watched_bounds() as bounds:
        bounds.at_once(SHUTDOWN.close)
        try:
            await _serve_until_sigterm(database, meters, ready)
        finally:
            release.set()

    assert [line["what"] for line in logged() if line["message"] == "stop timed out"] == [
        "meters",
        "database",
    ]
    assert database.terminated


async def test_serve_propagates_inner_timeout_error_from_close() -> None:
    ready = asyncio.Event()

    async def inner_timeout() -> None:
        raise TimeoutError("inner close timeout")

    database = _FakeDatabase(on_listen=ready, on_close=inner_timeout)
    with pytest.raises(ExceptionGroup) as caught:
        await _serve_until_sigterm(database, None, ready)
    assert any(isinstance(exc, TimeoutError) for exc in caught.value.exceptions)
    assert not database.terminated


async def test_lease_renewal_continues_during_drain_and_cancel() -> None:
    started, unwinding, finish_unwind, stop = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    issued = _claim()
    renewals: list[float] = []

    async def record_renew(_claim: Claim) -> float:
        renewals.append(time.monotonic())
        return time.monotonic() + LEASES.lease

    claims = FakeClaims(
        _fake_database(_unwinds_once_released(started, unwinding, finish_unwind)),
        leases=Leases(renewal=0.01, retry=0.01),
        on_claim=_claim_once(issued),
        on_renew=record_renew,
    )
    with watched_bounds() as bounds:
        working = asyncio.get_running_loop().create_task(
            work(claims, at_once=1, stop=stop, shutdown=STOPS)
        )
        _ = await started.wait()
        stop.set()
        async with asyncio.timeout(WITHIN):
            await _twice_more(renewals)
            assert not unwinding.is_set()
            await bounds.run_out(STOPS.drain)
            _ = await unwinding.wait()
            await _twice_more(renewals)
            finish_unwind.set()
            await working

    assert claims.returned_claims == [issued]


def _unwinds_once_released(
    started: asyncio.Event, unwinding: asyncio.Event, release: asyncio.Event
) -> Callable[[str, JsonObject], Awaitable[JsonObject]]:
    async def run(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        try:
            _ = await asyncio.Event().wait()
        except asyncio.CancelledError:
            unwinding.set()
            _ = await release.wait()
            raise
        return {}

    return run


async def _twice_more(seen: list[float]) -> None:
    before = len(seen)
    while len(seen) < before + 2:
        await elapse(0.01)


async def test_attempt_returning_a_value_on_cancel_commits_done() -> None:
    started, stop = asyncio.Event(), asyncio.Event()
    issued = _claim()

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        try:
            _ = await asyncio.Event().wait()
        except asyncio.CancelledError:
            return {"completed": True}
        return {}

    claims = FakeClaims(_fake_database(handler), on_claim=_claim_once(issued))
    await _stop_after_start(claims, started, stop)

    assert claims.done_claims == [(issued, {"completed": True})]
    assert claims.returned_claims == []


async def test_attempt_raising_lease_lost_on_cancel_logs_lease_lost(logged: Logged) -> None:
    log.configure(None)
    started, stop = asyncio.Event(), asyncio.Event()
    issued = _claim()

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        try:
            _ = await asyncio.Event().wait()
        except asyncio.CancelledError as cancelled:
            raise LeaseLost("lost on cancel") from cancelled
        return {}

    claims = FakeClaims(_fake_database(handler), on_claim=_claim_once(issued))
    await _stop_after_start(claims, started, stop)

    assert claims.returned_claims == []
    assert [line["job"] for line in logged() if line["message"] == "lease lost"] == [issued.id]


async def test_asked_unavailable_wakes_immediately_on_stop_and_returns_claim(
    logged: Logged,
) -> None:
    log.configure(None)
    asked_failed, stop = asyncio.Event(), asyncio.Event()
    issued = _claim()

    async def unavailable_asked(_claim: Claim) -> Asked | None:
        asked_failed.set()
        raise DatabaseUnavailable("down", retry_after=25)

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        return {}

    claims = FakeClaims(
        _fake_database(handler),
        on_claim=_claim_once(issued),
        on_asked=unavailable_asked,
    )
    began = time.monotonic()
    _ = await _stop_after_start(claims, asked_failed, stop, ends=())

    assert time.monotonic() - began < 25
    assert claims.returned_claims == [issued]
    assert [line["job"] for line in logged() if line["message"] == "claim returned"] == [issued.id]


async def test_finish_attempt_is_bounded_when_stopping_and_database_hangs(
    logged: Logged,
) -> None:
    log.configure(None)
    started, finish, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    issued = _claim()

    async def hang_done(_claim: Claim, _outcome: JsonObject) -> None:
        _ = await asyncio.Event().wait()

    async def handler(_tenant_id: str, _input: JsonObject) -> JsonObject:
        started.set()
        _ = await finish.wait()
        return {"ended": True}

    async def finish_after_stop() -> None:
        finish.set()

    claims = FakeClaims(
        _fake_database(handler),
        on_claim=_claim_once(issued),
        on_done=hang_done,
    )
    ran_out = await _stop_after_start(
        claims, started, stop, ends=(STOPS.return_within,), after_stop=finish_after_stop
    )

    assert ran_out == [STOPS.return_within]
    assert claims.done_claims == []
    assert [line["job"] for line in logged() if line["message"] == "attempt abandoned"] == [
        issued.id
    ]


async def test_stuck_attempt_raising_lease_lost_later_logs_lease_lost(logged: Logged) -> None:
    log.configure(None)
    started, release, finished, stop = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    issued = _claim()
    handler = _hold_handler(started, release, finished, error=LeaseLost("expired later"))
    claims = FakeClaims(_fake_database(handler), on_claim=_claim_once(issued))
    try:
        _ = await _stop_after_start(claims, started, stop, ends=(STOPS.drain, STOPS.cancel))
    finally:
        release.set()
        _ = await finished.wait()
    lines = await _until_logged(logged, "lease lost")

    assert [line["job"] for line in lines if line["message"] == "lease lost"] == [issued.id]


async def test_external_cancel_when_renewer_fails_logs_job_failed(logged: Logged) -> None:
    log.configure(None)
    started, renew_started, release, finished = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    issued = _claim()
    first_cancel = asyncio.Event()

    async def fail_renew_on_cancel(_claim: Claim) -> float:
        renew_started.set()
        try:
            _ = await asyncio.Event().wait()
            return 0.0
        except asyncio.CancelledError as cancelled:
            raise RuntimeError("late renewer failure") from cancelled

    claims = FakeClaims(
        _fake_database(_hold_handler(started, release, finished, first_cancel=first_cancel)),
        leases=Leases(renewal=0.005, retry=0.01),
        on_claim=_claim_once(issued),
        on_renew=fail_renew_on_cancel,
    )
    try:
        await _cancel_during_settle(claims, started, renew_started, first_cancel)
    finally:
        release.set()
        _ = await finished.wait()

    assert [line["job"] for line in logged() if line["message"] == "job failed"] == [issued.id]
