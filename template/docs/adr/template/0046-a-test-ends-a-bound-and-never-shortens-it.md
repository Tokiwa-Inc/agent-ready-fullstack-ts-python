# 0046. A test ends a bound and never shortens it

Date: 2026-12-27

## Status

Accepted.

## Context

A bound is how long one wait of the app may last. A test of a wait must see the wait end.
The shipped bounds last seconds, so tests shortened them.

A short bound does not cover only the wait under test. It also covers work that must succeed:
the first connection, the return of a connection, a lease renewal, the return of a claim. On a
loaded machine that work does not end in time, and the test fails. The next run passes.

One case was also a defect of the app. asyncpg gives a connection that goes back to the pool the
bound of its `acquire`, unless the caller gives one. So a test that shortened the wait for a
connection also shortened the return of each connection.

## Decision

- **A test keeps each bound of the app at the shipped length, or longer.**
  `tests/bounds.py` refuses a shorter `Timeouts`, `Leases`, `Shutdown`, `MigrationBounds` or
  `Limits` where it is built. `tests/conftest.py` refuses a shorter constant bound when the test
  ends.
- **A time constant of the app is a bound unless its name says it is not.** `bound_constants` in
  `tests/bounds.py` reads each constant of `app` whose name says a time: `SECONDS`, `S`, `MS`,
  `MILLISECONDS`, `WITHIN`, `TIMEOUT`, `AFTER` or `FOR`. A name that says `EVERY` is a period. A
  name that says `PAUSE` is a delay before the next try.
- **A test can set a bound to zero or less.** No work ends within it, at any load.
- **A test ends a timer of the event loop on a signal.** `watched_bounds` records each timer that
  an event loop arms. The test ends the timer of one bound, after it sees what it waits for.
- **A test ends a wait of Postgres with Postgres.** It sets `statement_timeout` or
  `idle_in_transaction_session_timeout` on the one session, just before the statement or the idle
  time that must end. It ends a lease with a write to `job_claims`.
- **A test of a bound asserts which bound ran out,** not how long the work took.
- **The pool gives the return of a connection the bound of an answer.** `Pool.given_back` passes
  `Timeouts.answer` to asyncpg.

## Considered options

- **A longer timeout, or a retry.** The test still races the machine, only less often.
- **Run the suite with a slow database or a slow event loop.** It finds only the races that are
  shorter than the delay, and each run takes many times longer.
- **A virtual clock for the event loop.** It cannot know when Postgres or a thread is idle.
- **A check of the names that end `_WITHIN_SECONDS` or `_BUDGET_SECONDS` only.** A bound with
  another name, such as `CALL_SECONDS` or `FETCH_WITHIN`, is shortened and nothing says so.

## Consequences

- A test of a wait names the bound that it ends, and takes no time that depends on the machine.
- A new type that holds a bound must be added to `tests/bounds.py`. A constant follows its name.
- A period or a pause must say so in its name, or no test can shorten it.
- A guard against a hang, such as `asyncio.timeout` around a whole step, is not a bound of the
  app. Nothing checks it, and work must end inside it.
- Three things are outside the check: a `within=` argument of one call, a process that a test
  starts, and a deadline that code computes from a clock without a timer.
