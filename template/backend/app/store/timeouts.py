"""The bounds on each wait on Postgres, and how Postgres reads a bound."""

from dataclasses import dataclass
from typing import Final

SMALLEST_BOUND: Final = 0.001


@dataclass(frozen=True, kw_only=True)
class Timeouts:
    """How long each wait may last, in seconds, before it raises. Each is at least a
    millisecond, because Postgres reads a bound of zero as no bound at all."""

    statement: float = 5.0
    """Postgres cancels a statement that runs longer, and asyncpg raises `QueryCanceledError`."""

    idle_in_transaction: float = 10.0
    """Postgres ends a session that holds a transaction open and sends nothing. Its locks go
    with it."""

    acquire: float = 5.0
    """A request that finds every connection in use waits this long, then `AcquireTimedOut`."""

    connect: float = 5.0
    """Opening the pool's first connections, or a dedicated connection, takes at most this long,
    then `ConnectionRefused`. A connection that the pool adds while a request waits opens within
    that request's `acquire` instead."""

    held: float = 2.0
    """A connection still lent this long after it was taken is named in `connection held`."""

    def __post_init__(self) -> None:
        bounds = (self.statement, self.idle_in_transaction, self.acquire, self.connect, self.held)
        if min(bounds) < SMALLEST_BOUND:
            raise ValueError(f"{self} holds a bound under a millisecond, which Postgres ignores")

    @property
    def answer(self) -> float:
        """How long asyncpg waits for any answer before it raises `TimeoutError`. A second
        longer than `statement`, so Postgres reports a slow statement first. A connection that
        goes back to the pool has as long. asyncpg would give it `acquire`, which bounds a wait
        for a connection and not the answers of one."""
        return self.statement + 1.0


TIMEOUTS: Final = Timeouts()


def milliseconds(seconds: float) -> str:
    """A bound in seconds, as the number of milliseconds a Postgres setting reads."""
    return str(round(seconds * 1000))
