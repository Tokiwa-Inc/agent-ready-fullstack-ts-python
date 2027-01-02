# Context

The glossary: what a word means here, and which words to avoid because they mean something
else. The template writes the terms below. Add yours the moment two people use two words for
one thing, which is earlier than it feels.

The terms above the first `## Context:` section belong to one bounded context, the base context.
The `##` sections that hold them are topics in the base context.

A project that adds a second domain model adds a `## Context: <name>` section at the end of this
file. The first line of that section names the paths that hold the domain model's code. Inside
those paths, a term that the section defines has the meaning that the section gives it. No
`_Avoid_` line outside the section applies to that term. Every other term keeps its meaning from
the base context. When two contexts give one word two meanings, each entry names the other
context. A log line, a commit message or a decision record that concerns both contexts names the
context of each term that has two meanings.

## Tenancy

**Tenant**:
The isolation boundary. One tenant's rows are invisible to every other, enforced by a
row-level security policy rather than by application code. What a tenant *is* — a customer, an
organisation, a workspace, a single user — is your product's decision and the template is
deliberately ignorant of it.
_Avoid_: customer, account, org, workspace — **unless you rename `tenant_id` to match**. See
below; that rename is free today and a migration later.

**Sentinel tenant**:
The value `"default"`, carried by every row in a deployment that has not wired up
authentication. A named constant rather than a null or an empty string, so the eventual move
to real tenancy is an unambiguous `UPDATE ... WHERE tenant_id = 'default'`.
_Avoid_: anonymous, public, system, null tenant.

**Sentinel principal**:
The sentinel tenant, and an actor with issuer `sentinel`, subject `default` and name
`Unauthenticated`. What the identity stub resolves every request to.
_Avoid_: anonymous user, guest.

**Identity seam**:
`principal_for` in `app/identity/__init__.py`: the one place that decides who a request is.
Every tenant route reaches it through its router.
_Avoid_: auth hook, middleware.

**Resolver**:
A function that can stand in the identity seam: the identity stub, a test's double, or the
project's own. It returns a principal or raises `Unauthenticated`.
_Avoid_: authenticator, provider.

**Principal**:
Who a request is: a tenant and an actor, resolved together from one credential. It decides
what the request may see. Only a resolver builds one.
_Avoid_: user, caller, identity, session.

**Actor**:
Who acted: a person, or an app acting for itself or for a person. Named by an issuer and a
subject together, because a subject alone is unique only within its issuer. It records, and it
is the key of admission. It decides nothing about what a request may see.
_Avoid_: user (an actor may be an app), author, owner.

**Audit event**:
Who changed which rows, and who made which request: a row event or a request event. Never a
value a row holds. It outlives the row and the tenant it records.
_Avoid_: audit log entry, history, log line (a log line is lossy; an audit event is not).

**Row event**:
One statement's writes to one tenant's rows, recorded by a Postgres trigger in the same
transaction: the actor, the action, the ids of the rows, and the names of the columns changed.
_Avoid_: change log, history.

**Request event**:
One request a principal made, recorded before its response leaves: the actor, the method, the
route, the values of its path parameters, and the status. It names no table and no action.
_Avoid_: access log (a log line is lossy; a request event is not).

**Owner role**:
`<schema>_owner`. Owns the schema and every table in it and applies the DDL. `NOLOGIN` —
nothing serves traffic as it, and `make migrate` reaches it with `SET ROLE`.
_Avoid_: admin, root, superuser (a superuser is a different thing and **bypasses every
policy**).

**Application role**:
`<schema>_app`. What the running application connects as. DML only, no `CREATE`, no
`BYPASSRLS`, and no write access to the migration ledger.
_Avoid_: user, service account, client.

**Release step**:
Applying the schema, as an action taken *before* a new version serves traffic and by something
that is not the application. `make migrate` is it.
_Avoid_: auto-migrate, startup migration, boot migration — the application does none of these,
by design.

**Newer entry**:
An entry that the migration ledger holds and this build does not carry. A build serves beside
it. `make shapes-check` decides before the merge whether the build can. `docs/adr/template/0003`.
_Avoid_: unknown key, future migration.

## Development and production

**Development loop**:
A process started with `APP_ENV=development`: `make dev`, the contract suite, the tests. The
only process that may run on the in-memory substrate.
_Avoid_: local, dev mode, debug.

**Production**:
Any process whose `APP_ENV` is unset or `production`. Unset is production on purpose, so a
deployment that forgets the variable is checked.
_Avoid_: prod, live, deployed.

**Build identity**:
The file name of the bundle's entry chunk, such as `assets/index-<hash>.js`. Its hash changes
with any code or style the bundle carries. `build.json` names the deployed one, and a tab knows
its own from `import.meta.url`.
_Avoid_: version, release (a release is a tag of the template), `service.version` (the
backend's, set by the deployment).

**Build not loaded**:
A tab that reloaded into the deployed build and still runs another one, because the host served
an old `index.html`. The tab reports it once as `BuildNotLoaded`, a client event of the kind
`build`.
_Avoid_: stale host, failed reload (the reload ran; the host answered with the old build).

**Location**:
A place where one build writes a value and another build reads it: a table, a JSON column, or a
value outside the database. A `Location` in `app/locations.py` or `app/store/locations.py` names
it, with the type written there and each model that reads it. A read keeps a key that the model
does not name. `docs/adr/template/0035` and `docs/adr/template/0036`.
_Avoid_: column registry, subject, channel.

**Shape**:
The JSON Schema of what a build writes at one location, and of each way it reads it. The inputs
of the jobs have one too. `shapes.json` holds them. `docs/adr/template/0035`.
_Avoid_: contract (the contract is `openapi.json`), schema (the database schema is `ddl.py`).

**Unreadable value**:
A value that one build writes and another build refuses when it reads it. `make shapes-check`
names each one between this tree and the merge base on main, in both directions.
_Avoid_: incompatibility, breaking change, gap.

**Open**:
Of a stored enum or union: its reader keeps a value or a variant that it does not know, as
`Unknown` or `UnknownVariant`, writes it back unchanged, and does not act on it. `Open[E]` and
`OpenUnion[U]` in `app/opened.py` make one. `docs/adr/template/0036`.
_Avoid_: tolerant, lenient, forward-compatible.

## Routes

**Requirement**:
What a caller must present before a route's handler runs: nothing, or a tenant. Each one is a
module or package under `app/routes/`, and its router carries it.
_Avoid_: surface, access level, guard.

**Example resource**:
`tasks`: the one resource the template ships, so every layer has something real to carry. A
project replaces it, then records `example_resource: false` in `.copier-answers.yml` so
`copier update` stops bringing it.
_Avoid_: demo, sample, worked example.

**Refusal**:
A way a route answers no. Each one is a class that carries its status and its sentence: the
project's in `app/errors.py`, and the ones the template's own code answers in `app/refusal.py`.
_Avoid_: error response, exception (an exception is how a refusal is raised, not what it is).

**Identity stub**:
`principal_for` in `app/identity/__init__.py` as the template ships it: every request resolves
to the sentinel principal. A project that authenticates replaces it, then records
`identity_stub: false` in `.copier-answers.yml` so `copier update` stops bringing it. What every
resolver shares, `app/identity/shared.py`, is not the stub, and an update brings it either way.
_Avoid_: fake auth, no-auth mode.

## Tests

**Route test**:
A test of the HTTP contract of a requirement or a resource: the requirement, the refusals and
their `detail`, the statuses and the bodies. It starts nothing. It usually mounts its routers
with `tests.routed.routed`.
_Avoid_: API test, integration test (`tests/integration/` is a tier).

**Shared app**:
The app `tests.routed.routed` builds once for a set of routers in each test process. It is shared
with one test at a time, which may change its `app.state` and `dependency_overrides` and nothing
else. A test that changes its app builds it with `tests.routed.assembled`.
_Avoid_: cached app, fixture app.

**Started app**:
The app `create_app` builds, with its lifespan run. Only a test in `tests/started/` or in a tier
starts it.
_Avoid_: end-to-end (that is the browser tier, `make test-e2e`), full app, real app.

**Screen**:
A route with no children: what a person sees at one path. `screens` in `tests/first-draw.tsx`
lists them.
_Avoid_: page, view.

**Section**:
A piece of a screen that reads its own data, such as a list or a panel the person opens.
_Avoid_: part (a part is a route), widget.

**First draw**:
What a screen sends from the start of the visit until the router is idle and no request is open.
A section the person opens later is not in it.
_Avoid_: initial load, page load.

**Read budget**:
The GET requests to the API that a screen's first draw sends, in how many rounds, each path it
reads that is no bounded part, and the most it may send again on a focus. `tests/read-budgets.ts`
holds one for each screen. A budget above 1, or with `rounds` or `notBoundedParts`, names its
reason.
_Avoid_: request limit, quota.

**Round**:
One step of cause in a first draw. A read that needs no other read's answer is in round 1. A read
is in the round after the latest round it needs an answer from. The gate measures it by holding
each answer until the draw is quiet. The browser estimates it from when each answer arrived. A
budget allows one round unless it names more.
_Avoid_: waterfall, wave, hop.

**Part**:
A GET route that declares `PART`, so that its read may go out in a group. A part reads only the
database.
_Avoid_: fragment, sub-request.

**Bounded part**:
A part that answers a page, or whose largest size fits the default limit. A first draw reads only
bounded parts.
`BOUNDED_PARTS` in `src/api/parts.ts` names them.
_Avoid_: safe part, small part.

**Conditional part**:
A part that answers its read version as an `ETag`, and `304` with no body to a caller whose
`If-None-Match` names it. `conditional` in `app/conditional.py`. `docs/adr/template/0042`.
_Avoid_: cached part, etag route.

**Read version**:
A value that changes in the transaction that changes what a conditional part answers, and only
then, to a value never used before. It names the tenant, and its `ETag` names the build.
`read_versions` holds it for each tenant and source.
_Avoid_: revision, sequence, generation.

**Source**:
A stored record class or a stored summary that a part reads. A part names its sources in
`x-source`. A server event names a source, and each query whose read that answered last, or read
that runs now, reached a part that names it goes stale.
_Avoid_: table, topic, channel.

**Group of reads**:
One `GET /reads`: the reads of parts that `request` held until its timer of 0 ms fired, each
answered as its route answers it alone. A part that cannot answer in its group leaves it, and
goes out alone.
_Avoid_: batch, coalescer, screen read, backend for frontend.

**Outside cause**:
What may start a read in the browser: a navigation, a focus, a reconnect, a person's input, a
person's mutation, a server event or a backstop. A navigation, a focus, a reconnect and an input
each permit one read of each query key. A person's mutation and a server event permit one read of
the keys they name. A backstop permits the poll that an interval starts for a `refetchInterval`.
`src/query-client.ts` checks each read against them.
_Avoid_: trigger, reason.

**Cycle**:
A query key that reads again with no outside cause since its last read: the browser answering
its own cache. `src/query-client.ts` stops it with `CycleStopped`.
_Avoid_: loop, storm, refetch loop.

**Server event**:
A message from the server that says which data changed. A stream under `src/streams/` passes its
query keys to `invalidateForServerEvent`.
_Avoid_: push, notification.

**Request budget**:
How long a request may take: `REQUEST_BUDGET_SECONDS` in `app/waits.py`. The deployment's
slow-request alert uses it as its threshold. Each wait in a request on a system outside the
process has a bound under it.
_Avoid_: request timeout, deadline.

**Limit**:
The size a finite response is expected to stay under: `RESPONSE_MAX_BYTES`, or the size a route
declares with `response_limits.allow`. A response over its limit is sent and reported.
`docs/adr/template/0028`.
_Avoid_: budget, bound, maximum.

**Ceiling**:
The size no finite response passes: `RESPONSE_CEILING_BYTES`. The guard refuses a response past it.
_Avoid_: hard limit, cap.

**Largest size**:
The most bytes an answer can take, worked out from its schema before the app runs. `openapi.json`
names it as `x-largest-size` on each operation whose answers fit the default limit. The gate holds
it under the default limit.
`docs/adr/template/0028`.
_Avoid_: worst case, maximum size.

**Page**:
At most `PAGE_MAX` rows of a list, and `next`: the cursor where the page after it starts, or
`None` on the last page. On Postgres a page also stops at `PAGE_BYTES`, and always holds its first
row, so one wide row can pass it. Every list a store answers is a page. `docs/adr/template/0026`.
_Avoid_: batch, chunk, slice. A screen is never a page.

**Set read**:
One statement that reads one fact for many keys, and answers one value for each key, as
`= ANY($1)` does. A `SetRead` in `app/store/loads.py`. `docs/adr/template/0032`.
_Avoid_: batch, bulk read, multi-get.

**Loader**:
What reads the keys that the items of one request ask for in one turn of the event loop: each set
read of the turn once, one after another, in one block of the unit of work. It
keeps nothing past the turn.
`PostgresDatabase.loader` answers the loader of a tenant in a request, or in an attempt of a job.
_Avoid_: DataLoader, batcher, identity map, cache.

**Snapshot**:
A transaction, READ ONLY and REPEATABLE READ, on the connection of an HTTP request's unit of work.
It opens at the first read, and each read points it at the tenant that the read names. It keeps each
answer of each tenant, so a statement with the same arguments reaches the database once in it. It
ends before the response starts, before a block that does not read it, before a wait, and when a
read in it fails in the database. The next read opens a new one.
`PostgresDatabase.reading` lends it. `docs/adr/template/0033`.
_Avoid_: cache, identity map, read transaction, session.

**Unit of work**:
What one request, one attempt of a job, one run of shared work, or one task of work beside the
requests does on the database. It holds at most one connection of each database at a time, and
only while a block runs. An HTTP request holds its connection between blocks, until it ends,
its response starts, or it waits through `app.waits.waiting`, `SharedWork.joined` or
`reads.answer`. Each store call is one block. `app/units.py` holds it.
`docs/adr/template/0034`.
_Avoid_: session, transaction (a block may open one), request scope.

**Block**:
One use of the database by a unit of work: `lent`, `unscoped`, `reading` or `scoped` of
`PostgresDatabase`. The blocks of a unit run one at a time. A block takes a connection when it
starts and gives it back when it ends, except in an HTTP request.
_Avoid_: lend, checkout, unit.

**Transaction pooling**:
Running the backend behind an external transaction pooler (`DATABASE_POOLING=transaction`) with
transaction-local session settings and a separate direct URL (`DATABASE_LISTEN_URL`) for worker
`LISTEN`. `docs/adr/template/0039`.
_Avoid_: session pinning, pool sharing.

**Connection budget**:
The share of the server's `max_connections` that each process may hold, and the template's pool
inside it. Each web process and each worker gets one. `app/store/budget.py` calculates it from
`DATABASE_INSTANCES` and `app/connection_budget.py`.
_Avoid_: pool size (the pool is one holder inside the share), connection limit.

**Admission**:
What a process admits for one actor: requests at once, requests at a rate after a burst, and
streams open at once. It enforces, or with `ADMISSION_MODE=evaluate` it only reports.
`app/admission.py` refuses a request over a bound with a `429`, and `app/admission_limits.py`
holds the numbers.
_Avoid_: rate limit (the edge's limit is per address), throttle, quota.

**Durable work**:
Work that outlives the request that asks for it, and outlives the process that starts it. A
worker runs it from Postgres. On the in-memory substrate the backend runs it, and it ends with
that process. `docs/adr/template/0027`.
_Avoid_: background work, async work.

**Failure**:
Why some work failed, as a person reads it: a cause that a class in `app/failures.py` or
`app/failing.py` declares, and the sentence of that cause. A row stores the cause. A response
carries a `Failure`. The error itself goes to the log.
_Avoid_: error, message, reason (for a failure that is stored or answered).

**Job**:
One unit of durable work: a kind, an input, the actor that asked, and an outcome or a failure.
Its state is `pending`, `done` or `dead`. `app/jobs.py` maps each kind to its handler: the type
of its input, and the work, which runs at least once. A job waits for its first claim until a worker claims it. On the memory substrate,
it waits until it starts. While it waits, an ask of its kind `once_per` its key returns it.
On Postgres, a worker deletes a job that ended, with its claim, once `Retention.keep` has passed.
_Avoid_: task (the example resource is a task), queue item, message.

**Lease**:
A worker's claim on a job, for a time. A claim takes a job and a new lease token, and counts one
attempt. Each transaction of the job holds the claim, and fails with `LeaseLost` when the lease
ended or another worker claimed the job.
_Avoid_: lock (a lease ends on its own), reservation.

**Retired kind**:
A kind of job that the build no longer runs. `Retired()` stands in place of its handler, and
stays. A worker ends each job of it dead with the cause `kind_retired`, and an ask of it is
refused.
_Avoid_: removed kind, deprecated kind.

**Move**:
A change of the state of a job or its claim: the states it leaves, and the state it arrives at.
A write that makes a move names the states it leaves, and raises `JobMoveRefused` when it
changes no row.
_Avoid_: transition.

**Worker**:
The process that `python -m app.worker` starts. It claims jobs and serves no request. In
`docs/frontend.md`, a worker is a process of vitest or the mock service worker, which are other
things.
_Avoid_: background process, consumer.

**Loop**:
A task that runs one round again and again until its process stops, or until `stop` is set. Each
loop runs through `app.loops.rounds`, which waits out a database outage within
`UNAVAILABLE_WITHIN_SECONDS`. The event loop is another thing.
_Avoid_: background loop, poller, daemon.

**Database outage**:
A time when the database does not serve a unit of work: no connection comes in time, a new one
does not open, or a lent one ends. The store raises `DatabaseUnavailable` for each. A request
answers `503`, an attempt of a job is deferred, and a loop waits.
_Avoid_: blip, busy (a busy pool is one cause), down.

**Work beside the requests**:
A task that `app.waits.beside` started, for work the caller does not wait for. It runs outside
every request, as a unit of work of its own, ends within the request budget, ends with its
process, and the lifespan cancels it at shutdown. Work whose loss matters is a job.
_Avoid_: background task (FastAPI's `BackgroundTasks` run inside the request).

**Shared work**:
Work that several callers await at once, which `app.waits.SharedWork` runs one run at a time for
each key. A run is one execution of it, and a unit of work of its own, except a turn of a
loader. A cancelled caller does not stop a run for the others. The last caller to leave cancels
the run. A run is in a request, whoever starts it. `cancel_beside` cancels a run at shutdown.
_Avoid_: single-flight, dedupe.

**Conformance debt**:
The findings of each rule that each frontend file had when the project recorded the rule.
`frontend/.conformance-debt.json` holds it, and a file may keep no more. Nothing raises a count:
`make lint` lowers one, and `pnpm conformance:record` adds counts only for a rule the debt does
not name yet.
_Avoid_: budget (a read budget is something else), baseline (a baseline is recorded again),
allowlist, waiver.

**List debt**:
The entries that each list in `app/failures.py` and `tests/integration/filled.py` named when the
project recorded the list. Each such list names what the project has not fixed yet.
`backend/.list-debt.json` holds the list debt. A list may name no more. Nothing raises the list
debt. The first record of a list is its only record. The project lowers the list debt when a
list shrinks.
_Avoid_: baseline (a baseline is recorded again), allowlist, waiver.

**Primitive**:
A component of the project's own that owns how a control or a surface looks: a button, a field,
a card. `conformance.primitives` names the folders of the primitives. A primitive may own its
text, surface, layout geometry, scroll or viewport bounds, `z-index`, inline styles and raw
controls (`<button>`, `<input>`, `<select>`, `<textarea>`, `<dialog>`, `<table>`). It is held
to the theme like any other code.
_Avoid_: vendored component (shadcn writes those into `src/components/ui/`, and the conformance
and comment gates skip them), base component, atom.

**Theme utility**:
A class a theme file defines with `@utility`. A theme utility passes the conformance rules on
text, radius, shadow and spacing, whatever its name.
_Avoid_: custom class, helper class.

**Text role**:
A theme utility that sets how one kind of text looks: its size, colour, weight and family, such
as `title`, `meta` or `failure`. Code outside a primitive styles its text only through one.
_Avoid_: text style, typography class.

**Startup count**:
The files of `app` and of the installed packages that the backend loads before it serves,
without telemetry. `backend/.startup-baseline.json` holds it. The startup gate in `make lint`
holds the installed packages to it. It shows the count of `app` and does not hold it.
_Avoid_: import count, module count, cold start.

## Logs

**Log line**:
One JSON object on stdout. Each one the application writes is a function in `app/log.py` or
`app/log_lines.py`, and its parameters are the only fields it may carry.
_Avoid_: log message (the `message` is one field of a line), log entry, event.

**Client event**:
A failure the browser saw, sent to `POST /client-events` and written to the log as a log line
whose `source` is `client`. Named, never described: a kind, a route template, an error class.
_Avoid_: telemetry, beacon, crash report.

**Request id**:
The `X-Request-ID` a response carries and every log line written while serving it. A client
may send one that is a uuid; anything else is replaced.
_Avoid_: correlation id, trace id (a trace id is OpenTelemetry's, and a different thing).

**Query comment**:
The SQLCommenter comment that the connection of a block appends to each query it sends: the
process as `application`, and the holder as `route`. `app/store/query_comments.py` builds it.
_Avoid_: tag, SQL comment.

**Span attribute**:
A field on a span. Only the ones in `SPAN_ATTRIBUTES` in `app/telemetry.py` leave the process;
the rest are dropped and named once in the log.
_Avoid_: tag, label (a label is a metric's).

**Collector**:
The OpenTelemetry Collector the deployment runs beside the application. It receives OTLP and
decides where traces and metrics go; the application never names a destination.
_Avoid_: agent, exporter (an exporter is one of the Collector's parts), sink.

**Trace id**:
OpenTelemetry's id for one trace, on every span and on every log line written inside a
sampled one. It
crosses services; a request id does not.
_Avoid_: correlation id.

## Renaming `tenant_id`

Almost no product's users say "tenant"; they say org, workspace, team or account. If yours
does, rename the column now — while the only rows are the demo's. `grep -r tenant_id` finds
every place it has to change: the schema and its policy, the identity stub, and the setting
the policy reads. After you have real data it is a migration, a backfill and a policy rewrite,
so this is a day-one decision or a never decision.

The concept is what the template is sure of. The word is yours.

## Decisions

`docs/adr/` holds the architectural decisions, as its README defines them.
`docs/adr/template/` holds the ones that came with the template — the store's two substrates,
forced tenant isolation, why the application never applies DDL — and `copier update` keeps
them there. Yours go in `docs/adr/` itself, numbered from `0001`. Each file's name is the
decision it records, so the directory listing is the index. Its
[README](docs/adr/README.md) says what belongs there and how to write one.

## Unfinished work

**Follow-up**:
Work that a merged change left half-finished. Each follow-up is one file in `todo/`, and the
change that finishes it deletes that file.
_Avoid_: entry, task (each one already names something else here), ticket, issue (each one names
an item in an issue tracker, and a follow-up is a file in the repository).

## Verification

**Commit gate**: `make gate-commit`, run by the hook through `make pre-commit`.
It checks static rules, the selected local tests and the live contract suite.
Its pass record certifies only this gate.
Every committer runs it, an agent that commits through an API included.

**Live contract suite**: the contract suite against the real backend, through the dev proxy.
`make test-contract` runs it. The same suite against the mock handlers is a frontend test.

**Reference core**: one core of a Cloud Build `E2_HIGHCPU_32` machine.
`backend/devtools/reference_core.py` names it. The time limit of a commit-gate test is on the
reference core.
_Avoid_: reference machine.

**Step work**: the calls and loop turns that one step of an event loop runs. The tests fail a step
past `HELD_WORK` in `backend/tests/event_loop.py`. The speed of the machine
and its load add nothing to it.
_Avoid_: step cost, step budget.

**Hang guard**: the one bound on a test. It ends a test that will never end by itself. It is
not a budget, and no work that must succeed has a shorter bound of the test's own.
_Avoid_: patience, test timeout.

**Gross hold**: a step that uses more than `HELD_SECONDS` of CPU. It is far past what load or a
slow machine makes of a step that passes, so the tests fail it.
_Avoid_: slow step (a step that waits is slow and holds nothing).

**Full suite**: `make suite`, run by CI or a release caller.
It runs the full default gate and the frontend build. It does not include opt-in tiers.
