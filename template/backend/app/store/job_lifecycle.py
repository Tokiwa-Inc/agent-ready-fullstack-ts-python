"""Each move of a job and of its claim: the states it leaves, and the state it arrives at. Each
write of `jobs.state` and `job_claims.state` takes its states from a move here, so it names the
states it leaves and changes no row in another state. `docs/adr/template/0027` and
`docs/adr/template/0036`.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, cast

from app.models.jobs import JobState


@dataclass(frozen=True)
class Move:
    """A change of state that a write makes: the states it leaves, and the state it arrives at."""

    leaves: frozenset[str]
    arrives: str


JobEvent = Literal["done", "died"]
"""The name of a move that ends a job. `done` keeps an outcome. `died` keeps a failure."""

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
