"""What both substrates and the worker share: the delay before a retry, the JSON a job may hold,
and how an attempt ends. `docs/adr/template/0027`."""

import math
from collections.abc import Callable
from dataclasses import replace
from typing import get_args

import pytest
from pydantic import ValidationError

from app.failing import AttemptsSpent
from app.identity.shared import Actor
from app.models.jobs import Job, JobState, JsonObject
from app.opened import Unknown
from app.store import DatabaseUnavailable
from app.store.job_lifecycle import JOB_MOVES, JOB_START, JobEvent, JobMoveRefused, job_moved
from app.store.jobs import (
    Asked,
    Deferred,
    Failed,
    Handler,
    Leases,
    Retention,
    UnstorableJson,
    attempted,
    encoded,
    stored_cause,
)
from app.store.locations import JOBS

ASKED = Asked(input={}, actor=Actor(issuer="a-test", subject="the-asker", name="The asker"))


def test_the_delay_before_a_retry_doubles_with_each_attempt() -> None:
    leases = Leases(lease=30.0, renewal=10.0, retry=5.0)

    assert [leases.retry_in(attempt) for attempt in (1, 2, 3, 4)] == [5.0, 10.0, 20.0, 40.0]


@pytest.mark.parametrize(
    ("lease", "renewal", "retry"), [(30.0, 30.0, 5.0), (30.0, 0.0, 5.0), (30.0, 10.0, -1.0)]
)
def test_leases_that_end_before_their_renewal_or_hold_no_time_are_refused(
    lease: float, renewal: float, retry: float
) -> None:
    with pytest.raises(ValueError, match="Leases"):
        _ = Leases(lease=lease, renewal=renewal, retry=retry)


RETAINED = Retention(keep=60.0, period=1.0, page=1, pages=1)


@pytest.mark.parametrize(
    "made",
    [
        lambda: replace(RETAINED, keep=0.0),
        lambda: replace(RETAINED, keep=math.inf),
        lambda: replace(RETAINED, period=-1.0),
        lambda: replace(RETAINED, period=math.nan),
        lambda: replace(RETAINED, page=0),
        lambda: replace(RETAINED, pages=0),
    ],
)
def test_a_retention_that_keeps_no_time_or_deletes_no_job_is_refused(
    made: Callable[[], Retention],
) -> None:
    with pytest.raises(ValueError, match="Retention"):
        _ = made()


@pytest.mark.parametrize(
    "value",
    [
        {"ratio": math.nan},
        {"ratio": math.inf},
        {"names": ["a\x00b"]},
        {"a\x00b": 1},
        {"half": "\ud800"},
        {"half": "\udfff"},
    ],
)
def test_json_that_jsonb_cannot_hold_is_refused(value: JsonObject) -> None:
    with pytest.raises(UnstorableJson):
        _ = encoded(value)


def test_a_backslash_and_a_u_are_not_the_character_u_0000() -> None:
    assert encoded({"text": "\\u0000"}) == '{"text": "\\\\u0000"}'


def test_a_character_past_the_surrogates_is_stored() -> None:
    assert encoded({"text": "\U0001f600"}) == '{"text": "\\ud83d\\ude00"}'


async def test_an_attempt_the_database_did_not_serve_is_deferred_by_the_refusal() -> None:
    async def unavailable(_tenant_id: str, _input: JsonObject) -> JsonObject:
        raise DatabaseUnavailable("the connection ended", retry_after=7)

    assert await attempted(
        Handler(JsonObject, unavailable), "a-tenant", ASKED, job="1", kind="unavailable", attempt=1
    ) == Deferred(7)


async def test_an_attempt_that_answers_what_cannot_be_stored_fails() -> None:
    async def answers_nan(_tenant_id: str, _input: JsonObject) -> JsonObject:
        return {"ratio": math.nan}

    assert await attempted(
        Handler(JsonObject, answers_nan), "a-tenant", ASKED, job="1", kind="nan", attempt=1
    ) == Failed(cause="internal", error="UnstorableJson")


async def test_an_attempt_that_raises_a_declared_failure_fails_with_its_cause() -> None:
    async def spent(_tenant_id: str, _input: JsonObject) -> JsonObject:
        raise AttemptsSpent

    assert await attempted(
        Handler(JsonObject, spent), "a-tenant", ASKED, job="1", kind="spent", attempt=1
    ) == Failed(cause="attempts_spent", error="AttemptsSpent")


@pytest.mark.parametrize(
    ("stored", "cause"),
    [
        ("attempts_spent", "attempts_spent"),
        ("internal", "internal"),
        ("AttemptsSpent", "attempts_spent"),
        ("ValueError", "internal"),
        ("ChildFailed", "internal"),
    ],
)
def test_a_stored_failure_reads_as_its_cause(stored: str, cause: str) -> None:
    assert stored_cause(stored) == cause


def test_a_stored_cause_that_a_later_build_declares_reads_as_unknown() -> None:
    row = {"id": "1", "kind": "a kind", "state": "dead", "outcome": None}

    read = JOBS.read({**row, "failure": {"cause": "a_later_cause"}}, as_=Job)

    assert read.failure is not None
    assert read.failure.cause == Unknown("a_later_cause")


@pytest.mark.parametrize("stored", ["ChildFailed: node 'review' failed", ""])
def test_a_stored_failure_that_is_no_cause_and_no_class_name_raises(stored: str) -> None:
    row = {"id": "1", "kind": "a kind", "state": "dead", "outcome": None}

    with pytest.raises(ValidationError, match="is not a declared cause"):
        _ = JOBS.read({**row, "failure": {"cause": stored_cause(stored)}}, as_=Job)


def test_the_moves_of_a_job_name_every_state_a_job_reads_as() -> None:
    named = {JOB_START} | {move.arrives for move in JOB_MOVES.values()}

    assert named == set(get_args(JobState))


@pytest.mark.parametrize("ended", ["done", "dead"])
@pytest.mark.parametrize("event", get_args(JobEvent))
def test_an_ended_job_does_not_move_again(ended: JobState, event: JobEvent) -> None:
    with pytest.raises(JobMoveRefused):
        _ = job_moved(ended, event)
