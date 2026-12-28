# 0027. Work that outlives its request is a job that a worker process claims

Date: 2026-11-06

## Status

Accepted. It replaces the rule of
[0021](0021-each-wait-in-a-request-has-a-bound-under-the-request-budget.md) that sends work past
the request budget to `beside`. It amends
[0022](0022-the-connections-of-every-process-fit-inside-max-connections.md), and it makes one
exemption to [0002](0002-tenant-isolation-is-forced-and-always-on.md).

## Context

0021 sends a wait past the request budget to `beside`. `beside` starts a task in the memory of
the process that served the request. 0021 states the cost: the work ends with its process, and
its result is lost. It leaves the record of the work to the project.

A project generated from this template measured the cost in production, from 2026-11-05 to
2026-11-06, on instances of one vCPU:

- 2,162 s of event-loop holds had no request in flight, and 121 s had one. The holders were the
  project's long work: parses, a recursive scrub of JSON, and the merge of what a reading wrote.
- A cheap read with no hold near it answered in 0.12 s at p99. A cheap read that overlapped a
  hold answered in 0.42 s at p50 and in 6.3 s at p99. 24% took more than 1 s.
- The CPU of that work made the platform start instances for load, and the load alert fired.
- `asyncio.to_thread` did not help, because the parser holds the GIL.

The same project used `beside` for six kinds of work. Their bounds were 120 s, 300 s, 1,800 s
and 3,600 s, a wait of about 48 s on a sandbox, and image builds of several minutes. No bound
was between 10 s and 120 s.

An audit of the project found three kinds of coupling to the memory of one process. Each works
in one process, and each fails when a second process does the work:

- A long job in `beside`. An instance swap ends it, and the instance that serves pages pays its
  CPU.
- A wait that reads the project's own rows again and again, every 0.2 s, 1 s or 5 s, for a write
  that another process makes.
- A result that a request reads from the memory of the process that made it.

More CPU for the same process does not help. One event loop uses one core.

## Decision

- **A job is one unit of durable work.** It is a row in Postgres, and a worker process claims
  it. A request that asks for work past the request budget writes the job in its own
  transaction, answers `202` with the job, and does nothing more. `app/store/jobs.py`,
  `app/store/pg_jobs.py` and `app/worker.py` hold the mechanism. The project's `app/jobs.py`
  maps each kind of job to its handler, as
  [0015](0015-the-template-owns-the-mechanism-and-the-project-owns-its-list.md) says. The
  template ships that map with the one kind of the example resource, `close a task`, which
  `app/task_jobs.py` holds and `POST /tasks/{id}/close` asks for. That first render imports the
  example, so `copier.yml` excludes `app/jobs.py` with the example on an update. A project that
  declines the example writes its own map.
- **Two tables hold a job.** `job_claims` holds only what a claim, a sweep and an ask `once_per`
  a key read: the id, the tenant, the kind, the state, the lease token, the end of the lease, the
  attempts, the time the job is ready, and the digest of its key. `jobs` is a tenant table. It
  holds the input, the actor that asked, and the outcome. `jobs` references `job_claims` on
  `(id, tenant_id)`, so a claim cannot name the job of another tenant.
- **An input and an outcome are JSON that `jsonb` can hold.** `encoded` refuses a number that is
  not finite, the character U+0000 and a surrogate code point with `UnstorableJson`, on both
  substrates. A route answers
  it with `UnstorableInput`, a `422`. An outcome that cannot be stored fails its attempt.
- **`job_claims` is the second exemption from isolation.** A worker claims the next job of any
  tenant, so the claim cannot be scoped to a tenant before it is made. `EXEMPT_FROM_ISOLATION` in
  `tests/store/test_schema.py` names it, and a test asserts that it has only the columns above.
  The application role can read every tenant id, every job kind and the SHA-256 digest of each
  key, never the key. It cannot read an input or
  an outcome. `job_claims` has no audit trigger, because it is not a tenant table. The writes
  of a job to every other tenant table are audited. An insert or update of `jobs` records no
  event ([0017](0017-the-database-records-every-write-and-the-request-layer-every-request.md)).
- **A claim takes one row with `FOR UPDATE SKIP LOCKED`, and sets a new lease token.** It takes a
  job that is ready, or a job whose lease has ended. So a job that a dead worker held runs again.
  Each claim counts one attempt. The worker renews the lease while the handler runs. An attempt is
  one unit of work, and each renewal is one of its own
  ([0034](0034-a-unit-of-work-holds-one-connection.md)), so a renewal waits for no block of the
  handler.
- **Every transaction of a job holds its claim until it commits.** Inside `fenced(claim)`,
  `PostgresDatabase.scoped` runs a `SELECT ... FOR KEY SHARE` on the row in `job_claims` first,
  with the token of this attempt and a lease that has not ended. When no row
  matches, the transaction raises `LeaseLost` and rolls back. While the lock is held, the
  `FOR UPDATE` of a claim skips the row, so a check at the start of the transaction is enough. A
  renewal does not wait for the lock, because it updates no key. This is the fence. A worker that
  was slow writes nothing after another worker claims the job.
- **A handler gets the job's tenant and input, and `app/jobs.py` scopes what it uses.** The
  mechanism knows the claim and no store, so it names no type of the project's. `kinds(database)`
  in `app/jobs.py` builds each handler, and is the one place a job's tenant becomes a store, as
  `deps.get_store` is for a request. `tests/routes/test_tenant_scoping.py` allows a store only
  from those two. Each `Database` is built with `kinds`, and calls it with itself: the memory
  substrate runs the handlers, and `Jobs.ask` refuses a kind with none. The mechanism runs the
  handler in `acting_as` the actor in `jobs`, and puts the fence in each transaction of the job.
  So [0017](0017-the-database-records-every-write-and-the-request-layer-every-request.md)
  records each write of a job under the actor that asked for it. A job uses only its own
  tenant: on every substrate, a use of another tenant raises `NotTheJobsTenant`, and no
  transaction opens. It is a defect in the handler, not a lost lease, so the attempt fails as a
  handler that raises fails.
- **Each end of an attempt is a fenced write.** The transaction that writes the outcome or the
  failure to `jobs` also marks the claim `ended`, and the one that makes a job ready again
  clears its token. A worker whose lease ended can do none of them.
- **A dead job reaches the work of its kind in the transaction that marks it dead.** The `failed`
  of `Handler` gets the job's tenant, its input and its `Failure`, so the work records the
  failure on what the job was moving. A record does not then wait for ever for a job that is
  dead. The writes of `failed` through the store of the job's tenant join the transaction
  ([0034](0034-a-unit-of-work-holds-one-connection.md)), so the death and the record commit
  together. When `failed` raises, both roll back: the worker logs `job failed` and makes the job
  ready again, and the next claim finds its attempts spent and runs `failed` again. On the
  memory substrate, the error ends the job's task. A job of a retired kind has no handler, so it
  dies with no `failed`, and the project clears what the job was moving.
- **A job runs at least once.** A handler is idempotent, and so is its `failed`.
- **An ask `once_per` a key joins the job of that key that waits for its first claim.**
  `Jobs.ask(kind, input, once_per=key)` writes the digest of the key in `job_claims`. A unique
  index on the tenant, the kind and the digest, where the state is `ready`, holds one such job for
  each key. A second ask while that job waits returns it. The job keeps its input and the actor
  that asked first. The claim clears the digest. So an ask after the claim writes a new job, and a
  write during the run is not lost. The new job can run at the same time as the first, on another
  slot or another worker, so its handler reads the rows when it runs. A job that is ready again
  after an attempt also takes no ask. An ask with another input raises
  `AskedAgainWithAnotherInput`, because the job would drop that input. The key names everything
  the input holds. So many writes that change one derived value ask for one derivation, which is
  how [0026](0026-every-store-read-is-a-page.md) says such a value is derived. On the memory
  substrate, a job waits for its first claim until it starts.
- **A job that fails `MAX_ATTEMPTS` times is dead.** Its `failure` is the cause that the last
  error declares, or `internal`. The line `job dead` names the job, the cause and the class of the
  last error. A job that fails fewer times is ready again after `Leases.retry_in`, which doubles
  with each attempt. A claim past `MAX_ATTEMPTS` ends the job dead with the cause
  `attempts_spent`: its last attempt ended with no outcome, as when its lease ended or a killed
  worker stopped. [0031](0031-a-stored-failure-reaches-a-person-as-a-declared-cause.md).
- **A worker deletes a job that ended once `Retention.keep` has passed, with its claim.** Ended
  rows otherwise grow without bound, and each query over open claims that misses an index reads
  them all. One window holds for `done` and `dead`: the claim does not say which, and a page of
  kept rows would stop the deletes behind it. The end of a job sets its claim's `ready_at` to the
  time it ended, so a job that waited long in the queue still stays `keep` after its end. Each page is one
  transaction for each tenant in it, because `jobs` is a tenant table, and the deletes run as
  `RETENTION_ACTOR`, so the audit trigger names them. After `keep`, `Jobs.read` answers `None`.
  A reader that needs a job longer reads a record of its own, or the project raises `keep` in
  `app/job_retention.py`. An ask `once_per` a key reads only claims that are `ready`, so a delete
  changes no ask. The memory substrate deletes nothing.
- **A graceful stop returns active claims without counting an attempt.** On `SIGTERM` or `SIGINT`,
  `app/worker.py` stops claiming and stops `LISTEN`. Active handlers drain for `Shutdown.drain`,
  then receive cancel for `Shutdown.cancel` while lease renewal continues. Claims acquired during
  stop, and claims whose handlers exit cleanly on cancel, return to `ready` through
  `JobClaims.returned`. `JobClaims.returned` fences on the claim token and active lease, keeps
  `ready_at` (`LEAST(ready_at, now())`), and wakes waiting workers through `pg_notify`. Handlers
  that outlive `Shutdown.cancel` log `attempt outlived cancel` and keep no lease past expiry, just as
  `SIGKILL` and OOM kills do. Failing jobs still end as `attempts_spent`. Default `Shutdown` sums
  to 7.5 s. Pool and meter shutdown run within `Shutdown.close`. When either passes its bound,
  `stop timed out` names it. When closing the database passes its bound, remaining pool connections
  terminate.
- **An attempt that the database does not serve does not count.** It got no connection, or its
  connection ended. `attempted` answers `Deferred`, the line `database unavailable` names the
  refusal, and the job is ready again after the refusal's `Retry-After`.
- **A step of an attempt that the database does not serve runs again until the lease would
  end.** A step is the read of what the job asked, or a write that ends the attempt. It runs
  again after the refusal's `Retry-After`. The worker knows when the lease ends from the time it
  asked for the claim and for each renewal. When the lease would end first, the line
  `attempt abandoned` names the attempt, the lease ends, and the next claim counts.
- **A wait on the work of another process is a wake, never a loop of sleeps.** The write of a
  job sends `pg_notify` in its own transaction, so the wake comes only after the commit. The
  worker hears it through `LISTEN`, and a slot that claims a job wakes the others to look again.
  A slot with no job also wakes when a failed job is ready again or a lease ends, which
  `next_claim_within` reads. `SWEEP_SECONDS` bounds every wait. When the `LISTEN` connection
  ends, it opens again, and wakes each slot to look for the jobs it did not hear. This is
  [0024](0024-every-read-has-an-outside-cause.md) on the backend: each read has an outside
  cause.
- **Each loop runs through `app.loops.rounds`, and outlasts a database outage within a bound.**
  Each slot of the worker and the `LISTEN` connection are loops. A round that raises
  `DatabaseUnavailable` waits its `Retry-After` and runs again, and the line
  `loop waits for the database` names the loop. When rounds raise it for
  `UNAVAILABLE_WITHIN_SECONDS`, 300 s, with no round ending between, the loop raises
  `DatabaseGone` and the process stops, so that its platform starts it again. Any other error
  stops the process at once. A round raises `DatabaseUnavailable` only when the database served it
  nothing. A slot's round raises it only from its claim, or from the read of when the next
  claim is due. A `LISTEN` connection that heard for the
  refusal's `Retry-After` or more and then ended ends its round, and the next round opens it
  again at once. One that ends sooner raises `ConnectionLost`. A restart of Postgres, an HA
  failover and a maintenance window each end within about a minute, and the one restart a
  project generated from this template measured took 32 s.
  `tests/loops/` refuses a `while True` with no exit outside `app/loops.py` and `app/pacing.py`.
- **`GET /jobs/{id}` answers the state of a job:** `pending`, `done` with its outcome, or `dead`
  with its failure. The browser learns that a job ended by reading it again. A screen that
  shows a job reads it with a `refetchInterval` while the job is `pending`. The template ships no
  stream. A project with a stream sends a server event when a job ends.
- **The web process and the worker process have one entry point each.** `app.main:app` serves
  requests. `python -m app.worker` claims jobs and serves no request. No variable chooses a
  role. The web process starts no job loop: `test_the_web_process_loads_no_job_loop` builds the
  app and asserts that it loads neither `app.worker` nor `app.store.pg_jobs`.
- **`make dev` and `make test-contract-db` run two processes on Postgres.** Each starts the
  worker beside the backend when `DATABASE_URL` is set. `make dev-backend` starts the backend
  alone. The template's own gate runs each of these on Postgres:
  - `make test-contract-db`: the live contract suite, through the dev proxy, with a worker
    beside the backend. Its job test asks for a job through the API, and reads its outcome
    through the API. Without the worker it fails.
  - `make db-test`: `test_a_task_closes_through_a_job_that_the_worker_process_ends` serves the
    app in the test and starts `python -m app.worker` beside it, and
    `test_a_worker_in_another_process_ends_a_job_that_this_process_asked_for` does the same
    with no example.
  The other live contract runs are on the memory substrate, which runs its own jobs. On a
  machine with no Docker, the gate runs neither, and says so. In a project that declined the
  example, only the second test crosses a process.
- **The memory substrate runs its own jobs on one event loop.** `MemoryDatabase` holds its rows in
  the memory of one process, so no other process can claim them. `asked`, `drained`, `close`, and
  `on_its_loop` bind to one event loop. A call from a second event loop raises
  `UsedFromAnotherEventLoop`. It runs the handler in `app/jobs.py`. By default, `MemoryDatabase`
  holds each job until `drained()` runs it. A job that started by itself ran on the caller's own
  event loop, so which of the two went first depended on how many turns of the loop each took,
  and a test failed on one run and passed on the next. `app/wiring.py` builds the substrate of a
  server with `hold_jobs=False`, which starts each job after the write that asks for it, and
  `database.hold_jobs()` holds the later ones. No variable chooses this. The caller that builds
  the substrate does. `tests/store/test_jobs_contract.py` holds `MemoryDatabase` to one event
  loop and held jobs.
- **`JobsContract` in `tests/jobs_contract.py` holds the contract once.** Each binding runs it,
  as `TaskStoreContract` does for the stores. `tests/worker/test_worker.py` verifies worker stop
  coordination and claim return. What only Postgres keeps, the lease, the wake and the fence, is in
  `tests/integration/test_jobs_on_postgres.py`.
- **`DATABASE_INSTANCES` counts the worker processes too.** Each listening process holds
  `TEMPLATE_IN_PROCESS` in `app/store/budget.py` beside the template's pool: the worker's
  `LISTEN` connection. `app/worker.py` passes `listens=True` to `wiring.build`; non-listening
  processes reserve none. In the development loop on Postgres, an unset `DATABASE_INSTANCES` is two.
- **The worker accepts a longer bound on a statement.** `build(serves_requests=False)` skips the
  rule of 0021 that refuses a bound whose answer reaches `REQUEST_BUDGET_SECONDS`, which is a
  rule of the web process.
- **`beside(work, name=..., within=...)` takes a bound under `REQUEST_BUDGET_SECONDS`.** `beside`
  is for work that the caller does not wait for, not for work that is long. Work that may take
  longer is a job. A bound that is not under the budget raises `BesideOutlastsTheBudget`, whose
  message names `app/jobs.py`, and one that is not a finite positive number raises
  `ValueError`. Past
  its bound, the work is cancelled and fails with `WaitTimedOut`. The message of
  `WaitOutlastsTheRequest` names jobs too.
- **ruff refuses a bare sleep.** `asyncio.sleep`, `anyio.sleep` and `time.sleep` are in
  `banned-api`, and each message names the helpers in `app/pacing.py`. The ban holds in each
  module that `per-file-ignores` does not exempt from `TID251`. A test waits on time through
  `tests/clock.py`: `elapse` and `hold_the_thread`. Each helper names why it waits:
  - `every(period)` for a periodic loop;
  - `backoff(...)` for a retry inside one call, with a bound;
  - `yield_now()` to give the event loop a turn;
  - `poll_outside(check, period=..., within=..., on=...)` for a system outside the process that
    has no push, inside `waiting`, so its bound is under the budget in a request.
  No helper waits on rows that this system writes. That wait is a wake.
- **The template's own gate plants a `beside` with no bound and a loop of sleeps**, and expects
  the lint to fail on each.

## Considered options

- **Keep long work in `beside`, and let the project record it.** That is 0021 today. The project
  that measured the cost rebuilt the record for each kind of work, and still lost the work at
  each swap of an instance.
- **The mechanism hands each handler the store of the job's tenant.** That was 0.63.0 and 0.64.0, through
  `store_of_the_job`. The mechanism then names `TaskStore`, a type of the example. A project
  without the example has no such type, and a handler that needs several stores gets one.
- **A library as the Postgres adapter: `procrastinate` or `pgqueuer`.** Neither has a fence for
  each claim. `procrastinate` 3.10.0 ends a job by its id and its state, and it names the holder
  by worker, not by claim. `pgqueuer` 1.6.0 deletes a finished job by its id, with no check of
  the holder. In both, a slow worker ends a job that another worker took. Neither owns the
  transactions of the handler, so neither can check a fence in them. Each keeps the input in the
  table that a claim reads. Each brings a schema and migrations of its own, outside `ddl.py` and
  the release step. `procrastinate` needs psycopg, a second driver beside asyncpg. With our own
  lease beside either, two records name the holder of a job.
- **A fence checked in each statement, or at the end of the job.** A claim can commit between the
  check and the commit of the write. The lock held until the commit closes that gap.
- **One process with a role that runs both, for the development loop and the tests.** Nothing
  crosses a process there. Each coupling that the audit found passes every test and fails in
  production.
- **Two processes in one container.** They share the vCPU, so the contention stays. The platform
  scales on CPU, so the work of a job starts instances for requests. Each instance brings its
  own worker, and the budget of 0022 grows with them.
- **A queue outside Postgres**, such as Cloud Tasks, Redis or SQS. The job is then not written in
  the transaction that asks for it. A crash between the two loses the job, or runs it for a
  write that rolled back. It is one more system, and one more credential.
- **A role with `BYPASSRLS` for the worker, or a `SECURITY DEFINER` claim function.** Each one
  undoes a test of 0002 that asserts its absence. The exemption of one table with no input and
  no outcome is smaller.
- **A claim that loops over the tenants, scoped to each.** The list of tenants is itself a read
  across tenants, and the worker waits on the slowest tenant.
- **On the memory substrate, a job that stays `pending`, and a start line that says so.** A job
  that never runs looks like a job that is slow. A start line is a warning where the code
  cannot correctly proceed.
- **On the memory substrate, refuse to write a job.** `make test` and `make dev` with no
  `DATABASE_URL` then cannot run a route that asks for a job.
- **A ceiling for `beside` above the request budget.** No measured use of `beside` had a bound
  between 10 s and 120 s. Shutdown spends the 10 s after `SIGTERM` on `CANCELLED_WITHIN_SECONDS`
  and `CLOSED_WITHIN_SECONDS`, so work beside the requests past that is cancelled at each swap.
- **`to_thread` for the CPU of a job.** A parser that holds the GIL holds the loop still.
- **A worker that stops at the first lost connection,** until 0.70.0. A restart of Postgres, a
  failover or a weekly maintenance then stops every worker at once. Each attempt in flight waits
  for its lease to end, and runs its handler again.
- **A catch of every error in each loop.** It hides each bug as well as each outage. A project
  generated from this template did this in three loops.
- **A health check that stops a worker that cannot reach the database.** The worker serves no
  request, so a probe needs a port of its own. The bound in the process does the same with no
  port.
- **A loop that waits for the database with no bound.** A proxy beside the process that stopped
  comes back only with a new instance, and a loop that waits forever never gets one.
- **A retry inside the store, on a connection that ended.** The store cannot know whether the
  unit committed. Only the owner of the unit knows whether it is idempotent.

## Consequences

- A deployment runs one more process that is always on. It claims jobs while nobody has the app
  open. The platform's CPU allocation that is always on moves from the web process to the
  worker.
- When the worker is down, jobs wait. A deployment needs an alert on the age of the oldest job
  that is ready.
- The CPU of a job moves to the worker. It does not get smaller. A held loop in the worker delays
  the renewal of each lease it holds, and a hold past the lease ends the attempt with
  `LeaseLost`. So `loop_watch` runs in the worker, and the lease is longer than its worst hold.
- The application role reads every tenant id and every job kind in `job_claims`.
- Only a process that listens reserves `TEMPLATE_IN_PROCESS` in its share; the web process does not.
- Nothing checks that a handler is idempotent. A review does.
- A job asked for `once_per` a key runs as the actor that asked first. A later ask that it takes
  records no actor of its own on the job.
- A round and a step of an attempt run again after a connection ended, and its transaction may
  have committed. So each is idempotent. When the write that ends a job committed and its connection
  then ended, the write runs again, finds the claim ended, and the line `lease lost` names the
  attempt. It writes nothing, and the line `job done` is not written.
- A loop with an exit passes `tests/loops/`: a `while not stopped:`, or a retry that returns
  once the database serves. A review checks that a loop with no end runs through `rounds`, and
  that a retry has a bound.
- A job's input is one row in `jobs`, read whole. Keep it small: a handler reads large data
  through the store, in pages, as [0026](0026-every-store-read-is-a-page.md) says.
- On the memory substrate one process serves requests and runs jobs. Its development loop does
  not show a coupling to the memory of one process. The loop on Postgres does.
- Nothing checks that a `poll_outside` waits on a system outside the process. A review does.
- A project that runs long work in `beside` moves each kind to `app/jobs.py`. The upgrade step in
  `docs/installation.md` lists the moves, and the bound refuses each one that is left.
