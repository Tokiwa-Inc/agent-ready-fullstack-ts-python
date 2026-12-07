# 0033. A request reads one snapshot until it writes, and sends each statement once

Date: 2026-11-21

## Status

Accepted. It replaces a considered option of
[0032](0032-a-request-s-reads-do-not-grow-with-its-rows.md) for the reads of a request: a cache
of each value for the whole request.
[0034](0034-a-unit-of-work-holds-one-connection.md) puts the snapshot on
the one connection of the request's unit of work, and points it at each tenant that a read names.

## Context

A project generated from this template served 8,464 requests in one day at a median of 0.47 s.
Its busiest screen made 63 transactions in one request. The database used about 20% of its CPU,
and each round trip took about 3.7 ms. So the cost was the round trips, not the work of the
database.

The project counted the statements of four GET routes on Postgres, at 1 row and at 10:

| Route | All statements | Statements that read | After an exact repeat is kept | Statement texts |
|---|---|---|---|---|
| `/board` | 45 → 153 | 23 → 77 | 13 → 40 | 11 |
| `/boards` | 53 → 323 | 27 → 162 | 19 → 91 | 10 |
| `/standings` | 75 → 165 | 49 → 121 | 44 → 98 | 18 |
| `/track` | 48 → 48 | 38 → 38 | 30 → 30 | 17 |

Three facts follow:

- About half of the statements set the tenant and who acts. Each store call was one transaction,
  and each one set them again.
- The same statement with the same arguments ran up to 4 times in one request. Keeping each
  answer removes 10% to 48% of the statements that read.
- What remains past the number of statement texts is a read for each item, which 0032 answers
  with a loader.

0032 refused a cache for the request, because a write must clear what it changed, and nothing
could check that each writer clears it. It left one unit of work for the request to a decision of
its own.

A request that writes reads the same thing again too. The same project counted its write routes
on Postgres:

| Route | One transaction for each read: statements / connections | One snapshot until each write |
|---|---|---|
| `POST …/comments` | 11 / 4 | 10 / 1 |
| `POST …/comments/{id}/resolve` | 9 / 3 | 9 / 1 |
| `POST …/tasks/{id}/runs`, which starts a build | 73 / 25 | 40 / 5 |

The start read the same project, source and integration rows 5 times each, in 25 transactions.
In production one start sent about 790 statements and took 4.4 s to 6.3 s.

## Decision

- **A store method that only reads takes `PostgresDatabase.reading`. A store method that writes
  takes `scoped`.** `reading` is a READ ONLY transaction, so a write through it fails in
  Postgres, in every request and in every test on Postgres. Inside `app.store.jobs.fenced` it is
  not READ ONLY, because Postgres refuses the `FOR KEY SHARE` that holds the claim in a READ ONLY
  transaction.
- **In an HTTP request, `reading` lends one snapshot, on the connection of the request's unit of
  work.** A request that writes reads it too. `app/units.py` opens it at the first read: one
  transaction, READ ONLY and REPEATABLE READ, of the tenant that the read names. Each read of the
  snapshot sees the same data. A read of another tenant points the snapshot at that tenant
  ([0034](0034-a-unit-of-work-holds-one-connection.md)).
- **Each read of a snapshot runs on its one connection, one at a time.** A read waits until the
  read before it ends. The items of a page in one `asyncio.TaskGroup` share the connection, so
  the reads of the snapshot hold one connection.
- **A snapshot keeps each answer, for each tenant.** `Kept` in `app/read_snapshots.py` answers a
  `fetch`, `fetchrow` or `fetchval` that it already answered: the same method, statement text and
  arguments, each argument with its type. A list, tuple, set or dict is an argument by what it
  holds. An argument that cannot be kept, such as a `bytearray`, raises `TypeError`. The keep is at
  the connection, so no store method can escape it. A statement that calls a function whose answer
  changes in a transaction, as `SENT_EACH_TIME` names (`clock_timestamp()`, `random()`, an advisory
  lock), goes to the database each time.
- **A snapshot ends before the response starts.** The request event of
  [0017](0017-the-database-records-every-write-and-the-request-layer-every-request.md) is a write,
  so it ends the snapshot on the same connection. `UnitPerRequest` gives the connection back at
  `http.response.start`, which ends a snapshot that no event ended. A read after the start runs
  alone.
- **A write in a request ends the snapshot before it runs.** `scoped`, `unscoped()` and
  `lent()` each end it, on the connection of the unit. The next read opens a new snapshot, which
  sees the write and keeps nothing from the old one. A write inside a read raises
  `BlockInsideABlock`.
- **A read that fails in the database ends the snapshot.** One of `failed_on_a_connection()`, or a
  cancel, ends it. The failure raises in its caller only. The next read opens a new snapshot. So
  an item that catches its own failure, as `AGENTS.md` says, does not make the reads of other
  items fail. Another failure, such as a `404` that the code of the read raises, keeps the
  snapshot.
- **An attempt of a job reads no snapshot.** Each of its blocks is a transaction of its own. An
  attempt waits on other things than the database between its blocks, for minutes
  ([0034](0034-a-unit-of-work-holds-one-connection.md)), and a snapshot would hold its connection
  for the whole wait.
- **A loader turn reads on the snapshot. Other shared work and work beside the requests read
  alone.** A loader is for one request
  ([0032](0032-a-request-s-reads-do-not-grow-with-its-rows.md)), so its turn runs in the unit of
  work of its callers. A run of other shared work can be joined by another request, and can
  outlive this one, so it is a unit of its own, which reads no snapshot. The end of a snapshot
  waits for the read in flight, so no read uses the connection after it goes back to the pool.
- **A read in a task that a read started, or a wait for a loader turn inside a read, raises
  `BlockInsideABlock`.** The first read holds the connection until it ends, so the second would wait
  for ever. A read of the same tenant inside a read, in the same task, uses the outer read.
- **A route sends each statement text once in a request, on Postgres.** The snapshot answers an
  exact repeat of a read. A repeat that reaches the database is a read for each item, a read
  again after a write, or a write sent twice.
  `tests/integration/test_routes_read_a_fixed_count.py` records the text of each statement that
  reaches the database, skipping `SET LOCAL` bookkeeping ([0039](0039-transaction-pooling-keeps-sessions-unpinned.md)),
  and the code that sent it. It fails on a route that sends one text more than once, at one row or past a page, and names
  the route, the text and each sender. `REPEATS_A_STATEMENT` in `tests/integration/filled.py`
  names each GET route that did so when the project recorded it, with its reason, by the rules of
  `GROWS_WITH_ROWS`. `WRITES_REPEAT_A_STATEMENT` does the same for write routes. The template
  ships both empty.
- **The test holds itself to its purpose.** A route that reads the first page twice sends what a
  route that reads it once sends. A route that reads each item alone, and one that reads each at
  once, repeat a statement.

## Considered options

- **A snapshot for GET and HEAD requests only.** A request that writes reads the same thing
  again, as the numbers above show. A write ends the snapshot, so a request still sees the writes
  that it made.
- **One transaction for the whole request that writes.** It would make the request atomic. It
  would also hold each row lock that a write takes until the response starts. A wait through
  `waits.waiting` must give the connection back, so it would commit in the middle of the request.
  A snapshot holds no lock.
- **A snapshot for each attempt of a job.** An attempt waits between its blocks on a backoff, an
  event or a workspace, for minutes. The worker of 0034 timed out on such waits.
- **A snapshot for each tenant that the request reads.** Each snapshot holds its connection until
  the response starts. So a request holds one connection for each tenant it reads. A request that
  reads more tenants than the pool lends waits on itself until `Timeouts.acquire`, and answers
  `503`. A route that reads one row of each tenant answers `503` on each request once the tenants
  outnumber the connections that the pool lends.
- **Keep each answer for each store method and its arguments.** It also saves the work of Python
  on each repeated call. Each store method must then say how its arguments key it, and a new
  method escapes the keep until it does. The keep at the connection saves the round trips, which
  are the cost. A project can keep a value above it later.
- **Lend the snapshot only to the task that opened it.** A loader turn runs in its own task, so
  its reads could not use the snapshot, and each item that reads at once needs a snapshot of its
  own.
- **Read the snapshot in each run of shared work.** A request that joins a run of shared work
  that another request started would read the other request's snapshot, without its own writes.
  The other request's response would also wait for the run's read.
- **Keep a snapshot past a write in the request.** A route that asks for a job and then reads it
  would not see the job.
- **A failure ends every later read of the request.** An item that catches its failure would
  make every later item fail with a failure that is not its own.
- **Count the store calls of each request on the memory substrate.** The kept answer makes a
  repeated store call free on Postgres, so the count would name calls that cost nothing. The
  count is at the connection, as in 0026 and 0032.
- **Name a statement by its text with the values left out.** asyncpg sends the values apart from
  the text, so the text already leaves them out.

## Consequences

- A request sends 2 round trips to open its snapshot, `BEGIN` and the `SET LOCAL` tenant/acting script,
  one for each statement that it does not keep, and one to end it, `COMMIT`. A store call in a
  snapshot costs one round trip, where it cost 5 before
  [0034](0034-a-unit-of-work-holds-one-connection.md) and 4 after it.
- A request holds its connection from its first read until its response starts, where it gave it
  back between store calls. A wait through `waits.waiting` gives it back, and the next read opens a
  new snapshot. Another wait holds it. Past `Timeouts.idle_in_transaction`, Postgres ends the
  session, and the next read raises `ConnectionLost`, a `503`. Size the pool for the requests that
  run at once.
- The wait for the connection of a snapshot has no bound of its own. It lasts as long as the
  reads ahead of it: each `reading` block, and each loader turn, which may send several
  statements.
- `now()` answers the same in the whole snapshot, where it changed with each store call.
- A function of the project's own whose answer changes in a transaction answers the same each
  time in a snapshot. `SENT_EACH_TIME` does not name it.
- A value that a kept read answers is the same object each time. Code that changes it changes
  the next answer.
- A read that a project sends with `execute`, a cursor or a prepared statement is not kept.
- `scoped` ends the snapshot before it runs, even when it writes nothing. A conditional write
  reads through `reading` first, and takes `scoped` only to write.
- A read before a write sees the data as it was at the first read of the snapshot. A write that
  must act on the current value checks it in its own statement, as an `UPDATE … WHERE` does, or
  reads it inside `scoped`.
- A loader turn of more than `PAGE_MAX` keys for one set read sends its statement once for each
  `PAGE_MAX` keys, and the test names it as a repeat.
- A snapshot that fails to end at the start of the response fails the request with a `500`: the
  response has started, so it cannot become the `503` of `ConnectionLost`.
- The memory substrate has no snapshot. A route test on it does not see a read that repeats, a
  write through `reading`, or a block that `BlockInsideABlock` refuses.
- A project adds `REPEATS_A_STATEMENT` and `WRITES_REPEAT_A_STATEMENT` to `filled` when it
  updates. The update does not write `tests/integration/filled.py`.
- A read of a second tenant in a request points the snapshot at that tenant: one statement
  each time the tenant changes. Reads of several tenants at once take turns on the one connection.
- A read of a second tenant inside a read of the snapshot raises `BlockInsideABlock`.
- Each part of `GET /reads` is a request of its own, so it has a snapshot of its own. Two parts
  of one group may see different data.
