# 0037. The work that a write starts does not grow with the tenant's rows

Date: 2026-12-05

## Status

Accepted.

## Context

[0032](0032-a-request-s-reads-do-not-grow-with-its-rows.md) counts the statements of each
request, in a tenant of one row and in a tenant past a page. It does not count a loop of the
process, an attempt of a job, or work beside the requests. It counts statements, and not the jobs
that a request asks.

A project generated from this template had the same defect twice in that gap. Each time, a loop
heard a write and asked one job for each row of the tenant. In the first case, one file of its
contract tests went from 15.6 s to 222 s. In the second, a file went from 15 s to 142 s. The ask is
one statement. Its cost comes later, in a worker, so no count of the request saw it. Only a time
budget in CI found each one, after the build was published. A time that grows looks like noise,
so the builders did not act on it.

The test of 0032 needs Postgres, so it runs in `make db-test`, outside the commit gate. A builder's
own commit did not run it.

## Decision

- **The work that a write starts does not grow with the tenant's rows.** That work is the
  statements of the request, the jobs that it asks, the jobs that those jobs ask, and the
  statements of each attempt.
- **A write asks one job, and the work for each row runs inside its attempt.** A job for each row
  is the defect, even when `once_per` gives each ask to a job that waits.
- **A loop only hears a write and asks.** A round asks at most one job for each tenant, `once_per`
  the tenant. The work for each row runs inside the attempt of that job, where the checks below
  count it. A loop is not named in any list. `tests.asks.counted.asks_of` counts the asks of one
  round for one tenant, so a project's test of its loop asserts at most one.
- **Each check uses two tenants and one count, and no clock.** Each fills a tenant with one row and
  a tenant with `ROWS`, with `filled` in `tests/integration/filled.py`, and compares the counts.
  - `tests/asks/test_writes_ask_a_fixed_count.py` sends each write route the request of `writes`,
    on the memory substrate. It counts each call of `Jobs.ask`, an ask that `once_per` takes
    included, and the asks of each job that runs, through each chain. The commit gate runs it.
  - `tests/asks/test_attempts_ask_a_fixed_count.py` runs one attempt of each kind in
    `app/jobs.py`, on the memory substrate, with the input that `attempts` names. It counts the
    asks of the attempt, and runs no job that it asks. The commit gate runs it.
  - `tests/integration/test_attempts_read_a_fixed_count.py` runs the same attempts on Postgres,
    as a worker runs one, and counts statements and connections as 0032 does.
- **The memory substrate runs each job that it is asked for, so its count of asks is exact.**
  `MemoryDatabase.drained` waits through each chain of jobs. It raises `JobsStillAsking` when jobs
  still run after `LONGEST_CHAIN` jobs, each asked by the one before. So a job that asks itself
  again fails the test, and does not stop it.
- **A list names each write and each kind whose work grew when the project recorded the list.**
  Each entry has its reason, and stays until its work does not grow. `WRITES_ASK_MORE_JOBS`,
  `ATTEMPTS_ASK_MORE_JOBS` and `ATTEMPTS_GROW_WITH_ROWS` in `tests/integration/filled.py` have
  the rules of `GROWS_WITH_ROWS` in 0032. The asks and the statements have separate lists. Each
  check sees only its own count, and it fails on a listed entry that meets its rule.
  `NOT_ATTEMPTED_YET` names each kind that `attempts` gives no input yet. A kind belongs there
  only while a system outside the process that its handler calls has no double. Its reason names
  that double. Each list only shrinks, by the list debt of
  [0026](0026-every-store-read-is-a-page.md). The template ships each list empty.
- **Each check holds itself to its purpose.** Each plants a write or a kind that does work for
  each row, and one that does not, and asserts that the check finds the first only. The check of
  writes finds a job for each row that is two jobs away from the write.

## Considered options

- **Count the asks in the Postgres test of 0032.** A builder's commit does not run it. The memory
  substrate sees each ask at once, and a commit runs it.
- **A list of loops, with one round of each for the test.** `app.loops.rounds` keeps no list,
  and a loop that hears a write is the project's. A loop that asks one job for each tenant puts
  the work in an attempt, which the checks count with no list.
- **Count the jobs that are written, not the asks.** An ask that `once_per` takes into a job that
  waits writes no job, and a loop that asks one for each row still costs a statement for each.
- **A time budget for each check.** A clock is noisy on a sandbox of two CPUs and on a laptop. The
  tier budgets stay, for work that no count covers.
- **Count the whole chain of an attempt.** A kind that asks a kind that grows then grows too, and
  the list names a kind that does nothing wrong. Each kind's attempt is counted alone.

## Consequences

- A project gives `attempts` an input for each new kind, or names it in `NOT_ATTEMPTED_YET`.
- An attempt here holds no claim, so its count leaves out the statement that holds the claim in
  each transaction. It is one statement for each transaction, so a count that grows still grows.
- An attempt runs as the actor `READS`, outside a request. A handler that reads the actor that
  asked sees `READS`.
- The checks do not see a loop that a project does not test with `asks_of`. A review finds it.
- Work that a timer starts, such as a sweep, is not a write, and the rule does not cover it.
