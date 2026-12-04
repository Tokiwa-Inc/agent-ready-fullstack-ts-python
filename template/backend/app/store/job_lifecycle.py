"""Where a job and its claim can go from where they are. Each write of their states reads its move
here. `docs/adr/template/0027`.

A job:

| event | from | to |
|---|---|---|
| done | pending | done |
| died | pending | dead |

Its claim:

| event | from | to |
|---|---|---|
| claimed | ready, running | running |
| ready_again | running | ready |
| ended | running | ended |

A job is asked `pending`, and its claim `ready`. A worker claims a `ready` claim once its
`ready_at` passed, or a `running` claim once its lease ended. The attempt ends the job `done` or
`dead` and its claim `ended` in one transaction, or makes the claim `ready` again for a retry or a
deferral. `app/store/pg_jobs.py` takes the states of each write from these moves, and the
in-memory store moves a job by `job_moved`.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, cast

from app.models import JobState


@dataclass(frozen=True)
class Move:
    """What an event does: the states it leaves, and the state it arrives at."""

    leaves: frozenset[str]
    arrives: str


JobEvent = Literal["done", "died"]
"""What ended a job. `done` its attempt kept an outcome. `died` its last attempt failed."""

JOB_START: Final[JobState] = "pending"
"""The state a job is asked in."""

CLAIM_READY: Final = "ready"
"""The state of a claim that waits for its `ready_at`."""

CLAIM_RUNNING: Final = "running"
"""The state of a claim that a worker holds until its lease ends."""

JOB_DONE: Final = Move(frozenset({JOB_START}), "done")
JOB_DIED: Final = Move(frozenset({JOB_START}), "dead")
CLAIMED: Final = Move(frozenset({CLAIM_READY, CLAIM_RUNNING}), CLAIM_RUNNING)
READY_AGAIN: Final = Move(frozenset({CLAIM_RUNNING}), CLAIM_READY)
CLAIM_ENDED: Final = Move(frozenset({CLAIM_RUNNING}), "ended")

JOB_MOVES: Final[Mapping[JobEvent, Move]] = {"done": JOB_DONE, "died": JOB_DIED}
"""Each event of a job, and its move."""


class JobMoveRefused(ValueError):
    """A job or its claim is in no state the event leaves."""


def job_moved(state: JobState, event: JobEvent) -> JobState:
    """The state `event` moves a job in `state` to. Raises `JobMoveRefused` where `event` does not
    leave `state`."""
    move = JOB_MOVES[event]
    if state not in move.leaves:
        raise JobMoveRefused(f"a job that is {state} cannot move by {event}")
    return cast(JobState, move.arrives)
