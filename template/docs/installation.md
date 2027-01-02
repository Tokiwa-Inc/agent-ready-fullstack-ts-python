# Installation

Two toolchains, one per half.

## Prerequisites

**Node 24+ and pnpm**, for the frontend half:

```bash
brew install node                                     # macOS
corepack enable && corepack prepare pnpm@latest --activate
```

**uv**, for the backend half. It installs the Python the application runs on, so you do not
need a system Python of any particular version:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

`make`, `git`, `curl`, `perl` and `python3` complete the set; all five ship with the Xcode command line tools
on macOS and with build-essential and the base system on Debian and Ubuntu. `python3` is not
the application's Python — the one uv installs is. `devtools/dev.sh` and
`devtools/contract-test.sh` use it to put each half in a process group of its own, which is the
only way they can stop what they started. `devtools/gate.sh` uses `perl` to take the lock that
keeps two gates of one project from running at once, because macOS ships no `flock`.
`make install` uses `curl` to fetch a pinned gitleaks, checked against `devtools/gitleaks.sums`,
for the secret scan in the gate. It keeps the archive in `~/.cache/pinned`, so a second clone
downloads nothing. It makes one request for the release asset, with no retry and no second
address, so a cold install fails when GitHub releases are down.

## Install

Commit the project before you install it. `make install` activates the git hooks. The hooks need
a repository.

```bash
git init && git add . && git commit -m "Initial commit"
make install
```

`make install` activates the versioned git hooks, then runs `devtools/install.sh`. The script runs
`pnpm install` in `frontend/` and `uv sync --all-groups` in `backend/` (which installs the Python
version pinned in `backend/.python-version`), and fetches what the gate and the browser tiers
need. Each step downloads only what is absent. Run it again with nothing changed, and it
downloads nothing for the two halves or gitleaks. The template's own gate checks this before
each release. Nothing checks that Playwright skips a browser that it already holds.

A check fetches nothing ([adr/template/0045](adr/template/0045-a-check-fetches-nothing.md)).
The secret scan fails in a clone with no gitleaks, and names `make install`.

It also writes `frontend/pnpm-lock.yaml` and `backend/uv.lock`, which do not ship with the
template: a project generated today should resolve against today's registry rather than against
whichever day the template was last touched. **Commit both.** Without them the next clone
resolves its own, and two checkouts of the same commit build different trees — the kind of
difference that surfaces as a bug nobody can reproduce.

To work on one half only:

```bash
pnpm -C frontend install
cd backend && uv sync --all-groups
```

Neither half needs the other's toolchain to install, lint, test or build.

## Verify

```bash
make pre-commit
```

`make pre-commit` runs the commit gate. [development.md](development.md#the-gate) says what it
checks. CI or the release caller runs the full suite.

## Updating from the template

`.copier-answers.yml` records the template this project came from and the exact commit, which
is what lets a later template change reach a project generated months ago:

```bash
uvx --exclude-newer "7 days" copier@9.17.1 update
make install
make openapi
make lint
make schema
make pre-commit
```

Copier resolves against **tags**, so `update` brings you to the template's newest release
rather than whatever is on its default branch. It is a three-way merge against the commit you
generated from, so commit or stash first.

What to expect, because it is not all free:

- **Files you never touched update cleanly** — tooling, gates, `Makefile` targets, docs, ADRs.
- **Some files are yours after the first copy.** An update never changes them. `copier.yml` lists
  them under `_skip_if_exists`, which writes one only when it is missing. The lists in your test
  folders are under `_exclude` for an update, so an update never writes them, and you may move
  them with your tests. Each code module holds only your list; the module that reads it is the
  template's, and keeps updating. `docs/frontend.md`,
  `docs/backend.md` and `docs/development.md` are yours too: rewrite them with this project's
  detail. A later template change to one reaches only new projects.
- **A file you moved or deleted stops receiving the template's changes, and nothing says so.**
  Copier does not follow a move. It writes nothing for a file the project does not have at the
  template's path. After each update, list the files the template changed that this project
  lacks. Run this from the project root. `TEMPLATE` is a clone of the template. `OLD` and `NEW`
  are the `_commit` values in `.copier-answers.yml` before and after the update:

  ```bash
  git -C "$TEMPLATE" diff --name-only --diff-filter=d "$OLD" "$NEW" -- template/ \
    | sed -e 's|^template/||' -e 's|\.jinja$||' \
    | while read -r file; do [ -e "$file" ] || echo "$file"; done
  ```

  Port each change to a file you moved by hand. A file you deleted, or that an answer of yours
  excludes, appears too. So does a path whose name is a Jinja expression, such as the one that
  becomes `.copier-answers.yml`: Copier renders that name into another.
- **Stop receiving the example resource once you have replaced it.** Record the answer before
  you update: set `example_resource: false` in `.copier-answers.yml`, commit, then run the
  update. From then on an update leaves the example resource's own files alone, and does not
  re-add any you deleted. Everything else keeps updating. **Do not give the answer on the update
  itself**, with `--data example_resource=false` or at the prompt: Copier then deletes the
  example's files and `app/jobs.py`, your edits and your own kinds of job included.
  `.copier-answers.yml` says never to edit it by hand. This one edit is expected, and Copier
  keeps the value when it writes the file again.
- **Drop the GitHub workflow if your checks run somewhere else.** Answer once, on the update
  itself: `uvx --exclude-newer "7 days" copier@9.17.1 update --data github_ci=false`. On this
  question the update is meant to delete: it removes the workflow and
  `backend/tests/test_workflow.py`, even a workflow you edited, so commit first. A project
  generated before 0.33.0 keeps its `.github/`: delete it yourself. `docs/development.md` is
  yours, so remove what it says about the workflow too. A new project answers the same question on
  its first copy.
- **Stop receiving the identity stub once you authenticate.** Record the answer the same way:
  set `identity_stub: false` in `.copier-answers.yml`, commit, then update. An update then leaves
  `app/identity/__init__.py` and its tests alone, and still brings `app/identity/shared.py`. Given
  on the update itself, the answer deletes them. A project generated before 0.36.0 has its
  resolver in `app/identity.py`. With `identity_stub: false`, move that file to
  `app/identity/__init__.py` and commit before the update: a folder without `__init__.py` loses
  to a module of the same name. After the update, rename `tenant_for` to `principal_for`, return
  a `Principal`, and import `Unauthenticated` and the other shared names from
  `app.identity.shared`. With `identity_stub: true`, the update deletes `app/identity.py` and any
  edit in it.
- **Files you rewrote come back as conflicts.** The modules under `app/models/` and
  `app/routes/tenant/` are the first any real project replaces. You are porting a pattern rather than accepting a patch.
- **Regenerate the contract afterwards.** `openapi.json` and `frontend/src/api/schema.ts` are
  generated from your code, so an update never touches them. `make openapi` rewrites them.
- **Keep your own `.gitattributes` lines.** From 0.100.0 the template owns the root
  `.gitattributes`. If your project has one, the update can conflict in it. Keep the template's
  lines and yours. A line for the files of one directory can move to a `.gitattributes` in that
  directory, and then a later update does not conflict on it:
  [development.md](development.md#generated-files).
- **Regenerate the schema artifacts too.** `deploy/schema.sql` and `backend/.schema-baseline.json`
  are generated from your `ddl.py`, which by then holds your entries as well as the template's.
  A merged copy of either describes neither project, and `make pre-commit` says so. `make schema`
  rewrites both. Commit them with the update.
- **A uv exclusion table you already have can come in twice.** From 0.35.0
  `backend/pyproject.toml` ships an empty `[tool.uv.exclude-newer-package]`. The merge can keep
  both headers with no conflict, and uv then refuses the file. Keep one header and move your
  entries under it. `backend/tests/test_supply_chain.py` then refuses each entry that is not a
  timestamp inside the cool-off with a floor, and its message says what to do. Your own
  `docs/development.md` keeps the cool-off it states, so correct it by hand.
- **A rule the template adds can refuse code you already have.** From 0.39.0 `make lint` refuses a
  comment in a script as well as in source. From 0.41.0 it refuses a blocking call in an
  `async def`, by ruff's `ASYNC2` rules. `cd backend && python3 devtools/comments.py --strip --tree ..`
  removes the comments the check refuses, and no other text. It stops at the first comment it
  cannot remove without changing what the code does, names it, and leaves that file as it was.
  Remove that one by hand and run it again. Read the diff before you commit it:
  a reason that a comment held belongs in the commit message. `uv run ruff check --select ASYNC2`
  names each blocking call. Move it into a `def` or into `asyncio.to_thread`.
- **From 0.42.0 a write with no actor fails.** Postgres records every write to a table in
  `TENANT_TABLES`, and refuses one when nothing names an actor. A request names its principal's
  actor through `audit_events.serve`: if your identity dependency calls `log.name_principal`,
  call `audit_events.serve` instead. A resolver that writes before it has a principal runs that
  write inside `audit_events.acting_as`. Every worker loop, job and script that writes runs
  inside `audit_events.acting_as(actor)`. An app acting for a person names the person in
  `on_behalf_of`. Until each one does, its first write raises `a write to <table> names no
  actor`, and the loop stops. Your own Postgres tests and fixtures that write rows do the same.
  Store methods no longer take an actor, and record no audit event: delete the recording you
  added for 0.41.0, or each write records two events. `audit_event`, `absent`, `written`,
  `AuditEvent` and `app.store.TASKS` are gone. If you merged `app/store/pg.py`,
  `app/store/migrate.py` or `app/store/ddl.py` by hand, keep `setup=_name_who_acts` on
  `create_pool`, `MIGRATION_ACTING_SQL` in `apply`, and the audit entries. A tenant table with no
  primary key cannot be written: give it one. After the first
  `make migrate` on 0.42.0, an instance of an earlier release cannot write, so replace them all
  in the same release.
  [adr/template/0017](adr/template/0017-the-database-records-every-write-and-the-request-layer-every-request.md)
  says why.
- **From 0.43.0 test files in one worker share their modules and one jsdom window.**
  `frontend/vitest.config.ts` sets `isolate: false`. After each file, `frontend/tests/setup.ts`
  puts back the shared state that tests commonly change. Other state that a file changes now
  reaches the next file in its worker, for example a module-level cache or a listener on `window`.
  The file that changes it puts it back after its last test. If you merged
  `frontend/tests/setup.ts` by hand, take the template's `beforeAll` and the hook after the last
  test as they are: a registration at the top of the module accumulates once for each file. A test
  that fails only after the update can depend on what an earlier file left. Run
  `pnpm exec vitest run --maxWorkers=1 --sequence.shuffle --sequence.seed=<n>` with a few values of
  `<n>`: a failure that comes and goes with the seed depends on the order of the files.
- **From 0.44.0 `make install` and CI install through `devtools/install.sh`.** If your
  `Makefile` or a workflow of yours installs a half its own way, merge it into the script.
- **From 0.44.0 CI refuses a lockfile that does not match its manifest.** Before, `uv sync
  --frozen` did not compare `backend/uv.lock` with `backend/pyproject.toml`. Run
  `cd backend && uv lock` and commit the result before you push the update.
- **From 0.46.0 the event-loop limit is in seconds on the reference core.** On a machine faster
  than a Google Cloud E2 core, a step may use less CPU than before, so a test that passed can
  now fail. The error names the step, and the CPU it uses here and on the reference core.
  Outside the lifespan, do less of that work, or run it in another process. The 0.60.1 step says
  why a thread does not help. `measure_every_step` now takes the limit: if you merged
  `backend/tests/conftest.py` by hand, keep the template's call. A test of yours that holds the
  event loop past the limit holds `step_limit.seconds` and a margin.
- **From 0.47.0 only a test in `tests/started/` or in a tier may start the app.** Any other test
  that enters `with TestClient(create_app())` fails with `StartedOutsideItsFolder`, which names
  it. For a route test, mount its routers with `tests.routed.routed` and the `database` fixture:
  `TestClient(routed(tenant.router, database=database))`. Hand `routed` each other value your
  lifespan puts on `app.state`, by name. Override the `app_state` fixture to hold those values,
  in `tests/routes/conftest.py`: the route guarantee reads it there. With many routes under one
  requirement, mount only the resource router: `app = routed(database=database)`, then
  `app.include_router(tasks.router, dependencies=tenant.router.dependencies)`.
  Move a test of what the lifespan does to `tests/started/`. Move
  `test_a_production_process_on_memory_does_not_start` from your
  `tests/environment/test_environment.py` to `tests/started/test_environment.py`: an update
  brings neither file. In its new file, it calls `monkeypatch.delenv(ENVIRONMENT_ENV)` in place of
  the `unnamed` fixture. In `app/main.py`, put each requirement's router in `ROUTERS` and
  everything around a route in `assemble`, never in `create_app`. `create_server` now takes the
  app it mounts: `create_server(bundle, api)`. `docs/backend.md` is yours, so this release does
  not update it. From the template's copy, take the bullets that start "A route test starts
  nothing", "`create_app` adds nothing but the lifespan" and "A test that starts the app", and
  the `tests/routed.py` and `tests/started/` lines of the layout.
  [adr/template/0018](adr/template/0018-a-route-test-never-starts-the-app.md) says why.
- **From 0.48.0 `routed` builds the app for a set of routers once per process, and shares it.**
  Each test that asks for it gets a new `app.state` and no `dependency_overrides`. A test that
  changes what the app serves fails at its teardown with `SharedAppChanged`: it adds a route to
  the app or to a router the app includes, includes a router, adds a middleware or an exception
  handler, or sets an attribute of the app. Build that app with `tests.routed.assembled`, which
  takes the same arguments and builds a new app on each call. A test that mounts only a resource
  router, as the 0.47.0 step shows, mounts its requirement router with `routed` instead: the
  shared app builds those routes once. A test that asks `routed`
  twice for the same routers fails with `SharedTwiceInOneTest`, and a test that configures
  telemetry fails with `SharedWithTelemetry`. Build each of those apps with `assembled` too.
  Something that reads the state of a shared app after its test ended fails with
  `SharedPastItsTest`: ask for the app in a fixture that each test gets for itself. If you merged
  `backend/tests/conftest.py` by hand, take the template's `pytest_runtest_teardown`, which ends
  each share. Without it, the second test that asks `routed` for an app fails with
  `SharedTwiceInOneTest`. In
  `docs/backend.md`, take the template's bullets that start "A route test starts nothing" and
  "`routed` builds the app".
  [adr/template/0018](adr/template/0018-a-route-test-never-starts-the-app.md) says why.
- **From 0.52.0 a query client from `createQueryClient` must follow a router.** Call
  `followNavigations(router, queryClient)` after you create the client, as `src/main.tsx` does.
  Until then, the client refuses to mount a query over data. If you set defaults on that client,
  merge them: `setDefaultOptions` replaces the default `refetchOnMount`. A client of yours that
  `createQueryClient` does not make reads again on each mount. In `docs/frontend.md`, take the
  template's bullets that start "A read stays current" and "A second `useQuery` call".
  [adr/template/0020](adr/template/0020-a-read-is-current-until-the-next-navigation-focus-or-reconnect.md)
  says why.
- **From 0.53.0 `make lint` checks the startup count.** An update
  does not bring `backend/.startup-baseline.json`, so `make lint` fails until you record your
  own count. In `backend/`, run
  `uv run python devtools/startup.py --baseline .startup-baseline.json --update-baseline` and
  commit the file. `app/main.py` now imports `app.telemetry` inside `_instrument`, only when
  telemetry is configured. If you merged `assemble` by hand, take the template's.
  [deployment.md](deployment.md#a-cold-start) says why.
- **From 0.54.0 each wait in a request has a bound under the request budget.** Before you take
  the update, check the values your deployments set: a `DATABASE_STATEMENT_TIMEOUT` of 9 s or
  more, or a `DATABASE_ACQUIRE_TIMEOUT` of 10 s or more, now refuses to start. Then:
  - If you merged `assemble` in `app/main.py` by hand, take the template's `waits.instrument(app)`.
    Without it no request is marked, and `waiting` refuses nothing.
  - If you merged `app/lifespan.py` by hand, take `_stop`, which calls `cancel_beside()` before
    `database.close()`.
  - `make lint` now refuses every `asyncio.create_task`, `asyncio.ensure_future` and
    `BackgroundTasks` in the project. Move each before you wrap any call: a `waiting` in a task
    that one of them started raises, because the task is still in its request. Take 0.55.0 with
    this step, and move each to the home that the 0.55.0 step names.
  - Then wrap each call to a system outside the process, except Postgres, in `app.waits.waiting`.
  - Set your slow-request alert's threshold to `REQUEST_BUDGET_SECONDS`. On Cloud Run, run the
    service with CPU always allocated, or work beside the requests stalls after the `202`.
  - `app/waits.py` is one more file in the startup count. Record your count again, with the
    command in the 0.53.0 step.
  - In `docs/backend.md`, take the template's bullets that start "Each wait in a request", "Wrap
    the call into the port", "Start a wait past the budget" and "Postgres is not wrapped".
  [adr/template/0021](adr/template/0021-each-wait-in-a-request-has-a-bound-under-the-request-budget.md) says why.
- **From 0.55.0 `beside` ends with the result of its work, and `SharedWork` runs shared work.**
  Move each `asyncio.create_task`, `asyncio.ensure_future` and `BackgroundTasks` to one of four
  homes:
  - Work that runs past the request, such as a job, a `BackgroundTasks` task, or a build that a
    poll reads later: `app.waits.beside(work, name=...)`, and answer `202`. The task ends with
    the result of `work`. Drop the set that held its tasks.
  - Work that a caller awaits together: an `asyncio.TaskGroup`. Move an `asyncio.gather` without
    `return_exceptions=True` there too. ruff does not refuse it, but it leaves the others running
    after the first failure.
  - Work that several callers await at once, shielded so that one cancelled caller leaves it
    running: `shared: SharedWork[K, T] = SharedWork(name)` from `app.waits`, and
    `await shared.joined(key, start)`. Drop the dict that held the runs, and the
    `asyncio.shield`. Put the tenant, the actor and the arguments in the key. A `waiting` in it
    now has a bound under the budget, also when work outside a request starts it. Shorten a
    longer bound, or move that wait to `beside` and a poll.
  - A loop that the lifespan starts and stops in its own order: one module of yours, named in the
    `per-file-ignores` of `pyproject.toml` as `["TID251"]`, with its reason. The lifespan is not
    in a request, so the loop is not either. The entry also lets the module import `logging` and
    the other banned modules, so keep it to the loops.
  - Do not start a task with `loop.create_task` or `asyncio.Task`. ruff cannot see them, and the
    task is still in its request.
  - In `docs/backend.md`, take the template's bullets that start "Start a wait past the budget",
    "Share work", "The key names everything", "Shared work reports" and "Each task has one of
    four homes".
- **From 0.56.0 each pool is sized from the connection budget.**
  - Set `DATABASE_INSTANCES` in each deployment, or production refuses to start. It is the most
    processes that hold connections at once. Count the revision that drains during a rollout:
    on Cloud Run that is twice the most instances when a rollout overlaps them all.
  - In `app/connection_budget.py`, name each pool or connection that one process opens beside the
    template's pool in `IN_PROCESS`, and each holder that is not one of the processes in
    `OUTSIDE`. Size each of your own pools from its entry there.
  - When one of your own pools gets no connection, raise `DatabaseBusy` from `app.store`, with a
    `retry_after`. The request then answers the same `503`.
  - A loop or a worker that opens a connection meets `ConnectionRefused` and `AcquireTimedOut`
    too. Let it wait and try again. A loop that ends its process on one turns a full server into
    a restart.
  - A request that gets no connection answers `503` with `Retry-After`, and records no request
    event. Every route that verifies a credential declares it, so run `make openapi`.
  - `PostgresDatabase` takes `draws=` and no `max_size=`. A test that wants a pool of one passes
    `Draws(instances=1, in_process={}, outside={}, pool=1)`.
  - `app/connection_budget.py` and `app/store/budget.py` are two more files in the startup count.
    Record your count again, with the command in the 0.53.0 step.
  [adr/template/0022](adr/template/0022-the-connections-of-every-process-fit-inside-max-connections.md) says why.
- **From 0.57.0 each process admits each actor's requests within a bound.** An actor is the
  issuer and the subject that a credential names.
  - Set the numbers in `app/admission_limits.py`. Under the identity stub every request is one
    actor, so the numbers hold for everybody at once, in each process.
  - Keep `in_flight` under the template's pool, which the line `connections budgeted` names.
  - If your resolver reads the database, call `app.admission.admit(request, actor)` where it
    verifies the credential, before that read. `resolved_principal` admits the rest.
  - Make `in_flight` and `burst` each at least the largest read budget in
    `frontend/tests/read-budgets.ts`, plus the streams that screen opens. A draw sends its reads at
    once, and admission refuses rather than queues, so a screen over them gets a `429` on its own
    first draw.
  - A request over a bound answers `429` with `Retry-After`, and records no request event. Every
    route that verifies a credential declares it, so run `make openapi`.
  - A route whose response stays open, such as a stream, calls
    `app.admission.stream(request, principal.actor)` before it answers.
  - A route test that sends more requests at once than `LIMITS` admits gets a `429`.
  - `app/admission.py` and `app/admission_limits.py` are two more files in the startup count.
    Record your count again, with the command in the 0.53.0 step.
  [adr/template/0023](adr/template/0023-the-server-admits-each-actor-s-requests-within-a-bound.md) says why.
- **From 0.58.0 a read has an outside cause.** `pnpm conformance` refuses `invalidateQueries`,
  `refetchQueries` and `resetQueries` outside `src/query-client.ts`, `invalidateForServerEvent`
  outside `src/streams/`, and `mutate` or `mutateAsync` in a `useEffect`. It names each call.
  - A mutation that invalidates names the keys in `meta: { invalidates: [key] }`, and drops the
    call from its `onSuccess` or `onSettled`. The mutation cache invalidates them when it
    settles, and the mutation stays pending until the reads end, as an awaited call did.
  - A stream that invalidates moves under `src/streams/`, and calls
    `invalidateForServerEvent(queryClient, [key])`.
    Events merge until a read can start. Handle the returned promise's rejection at the stream boundary.
    Pass the query function's `signal` to each API read for cancellation and the event read budget.
    [adr/template/0030](adr/template/0030-server-events-merge-and-share-a-read-budget.md) defines this contract.
  - A mutation that an effect starts moves to the person's action, or to a listener the effect
    registers for that action. A mutation that starts after a read answered permits no read, so
    its invalidation stops with `CycleStopped`. That includes a write awaited after another write,
    and a write in a route's loader after it reads: send the writes in one `mutationFn`, or
    start them with no `await` between.
  - An effect that calls `.click()`, `requestSubmit()` or `dispatchEvent()` fails
    `pnpm conformance`. Do the work the input would start, from a real outside cause.
  - Any other invalidation reads in answer to the client's own cache. Remove it. If a screen
    then shows old data, find the outside cause it misses: a mutation, a server event or a
    backstop.
  - Run `pnpm -C frontend exec vitest run tests/first-draw.test.tsx tests/components`. A read
    with no outside cause fails with `CycleStopped`, which names the key.
  - `ApiError` takes a fourth argument, `retryAfterSeconds`. Pass `null` where you build one.
  - A query retries only `Unreached`: a request that never reached the server. A test that waited
    for a retry of a `5xx` now sees the error at once.
  - A `429` or `503` with `Retry-After` holds every request to the API until the wait ends. Each
    one fails with `Held`, and sends nothing. Any other refusal holds nothing.
  - If you merged `frontend/src/query-client.ts` or `frontend/tests/render.tsx` by hand, take the
    template's copy. `renderWithQuery` now builds the app's client.
  [adr/template/0024](adr/template/0024-every-read-has-an-outside-cause.md) says why.
- **From 0.59.0 a tab reloads into the deployed build at the next navigation.** Each build
  writes `frontend/dist/build.json`. Then:
  - Serve `build.json` with `cache-control: no-cache` from every host that serves the bundle.
    `app.serve` does. A host that caches it hides each new build from each open tab.
  - If you merged `src/main.tsx` or `vite.config.ts` by hand, take the template's
    `followTheDeployedBuild` call and its `name-the-build` plugin.
  - A client event can now have the kind `build`. If you filter client events by kind, add it.
  - In `docs/frontend.md`, take the template's line for `src/build.ts` and the bullet that starts
    "A tab runs the deployed build".
  [adr/template/0025](adr/template/0025-a-tab-learns-of-a-new-build-and-reloads-at-the-next-navigation.md)
  says why.
- **From 0.60.0 a deployment can replace each number of admission, and evaluate it.**
  - `ADMISSION_IN_FLIGHT`, `ADMISSION_PER_SECOND`, `ADMISSION_BURST` and `ADMISSION_STREAMS` each
    replace one field of `LIMITS`. With `ADMISSION_MODE=evaluate` the process admits a request
    over a bound and writes `admission would refuse`. The process refuses to start on a value
    that is not one.
  - A `429`'s `detail` now names the bound that refused it. A test that compared the whole
    sentence must compare its start instead.
  - `devtools/contract-test.sh` reads `devtools/contract-test.env`, which is yours, for the
    admission numbers of its backend. If your suite gets a `429`, run
    `ADMISSION_MODE=evaluate make test-contract`, read the count by bound at its end, and set
    `ADMISSION_BURST`, `ADMISSION_PER_SECOND` or `ADMISSION_IN_FLIGHT` in that file. Drop any
    switch you added to give the suite unbounded admission, and any edit you made to
    `contract-test.sh` for it.
  [adr/template/0023](adr/template/0023-the-server-admits-each-actor-s-requests-within-a-bound.md)
  says why.
- **From 0.60.1 the rules no longer send CPU work in a request to a thread.** A thread frees
  the event loop only for code that releases the interpreter lock. A thread also hides CPU work
  from the event-loop limit and from `event loop held`. In `docs/backend.md`, take the
  template's bullet that starts "A thread frees the event loop only", and the bullet that
  starts "A lifespan step holds the event loop". The update needs nothing else. To find a hold
  you hid this way, look for CPU work in a request that you moved into `asyncio.to_thread` or a
  `def` route. Do less of it, or run it in another process.
- **From 0.61.0 the pool times each wait for a connection.** `db.client.connection.wait_time`
  is a histogram in seconds. It holds the waits that ended in a connection or in
  `AcquireTimedOut`. `Pooled`
  in `app/store/__init__.py` now has `time_waits`. If a substrate of yours counts its
  connections, give it `time_waits`. Without it, the app refuses to start with telemetry on,
  and the error names `time_waits`.
- **From 0.62.0 every store read is a page.** `GET /tasks` answers `{tasks, next}`, newest
  first, and takes `after`, the id of the last task on the page before. A cursor that names no
  task answers `404`. `TaskStore.list` takes `after` and answers a page of at most `PAGE_MAX`
  rows, or `None`. `AuditEvents.list` takes `after` and answers a page, or raises
  `NoSuchAuditEvent`. `PAGE_MAX` is in `app.models`. Then:
  - Give each list of your own stores the same shape, and run your store contract suite.
  - Where your code read a whole list, read the page it answers. A test that needs the whole list
    reads it with `every_task` or `every_event` from `tests/pages.py`.
  - If you merged `src/components/task-list.tsx` or `src/mocks/` by hand, take the template's
    `useInfiniteQuery` and the paged mock store.
  - `tasksApi.list` takes `after`. Code that reads the `["tasks"]` cache holds
    `InfiniteData<TaskPage>`, not `Task[]`. A `page.route` in an e2e spec that answers
    `/api/tasks` answers `{tasks, next}`.
  - Run `make openapi`, and commit `openapi.json` and `frontend/src/api/schema.ts`.
  - In `docs/backend.md`, take the template's bullet that starts "A store read answers one page".
    In `docs/frontend.md`, take the bullet that starts "A list is read a page at a time".
  [adr/template/0026](adr/template/0026-every-store-read-is-a-page.md) says why.
- **From 0.63.0 work that outlives its request is a job that a worker process claims.** Before
  you take the update, list each `beside` your project starts, with its bound.
  - Run `make migrate`. It adds `job_claims` and `jobs`. `job_claims` is the second table that no
    policy scopes: it holds what a worker reads to claim the next job of any tenant, and no
    input and no outcome.
  - `beside` takes `within=`, under `REQUEST_BUDGET_SECONDS`. Move each `beside` whose work may
    take longer to a job: name its kind in `app/jobs.py`, with a handler that takes the store of
    the job's tenant and the job's input and returns the outcome. The route asks for it with
    `Database.jobs(tenant_id).ask(kind, input)`, through `JobsDep`, and answers `202` with the
    job. A screen reads `GET /jobs/{id}` with a `refetchInterval` until the job is not
    `pending`. A handler runs at least once, so make it idempotent. An input that `jsonb` cannot
    hold raises `UnstorableJson`: answer it with `UnstorableInput`, from `app.refusal`.
  - Give each remaining `beside` a `within=` under the budget.
  - ruff now refuses `asyncio.sleep`, `anyio.sleep` and `time.sleep`, in each module that
    `per-file-ignores` does not exempt from `TID251`. Wait through
    `app/pacing.py`: `every` for a loop on a period, `backoff` before a retry, `yield_now` for a
    turn of the loop, `poll_outside` for a system outside the process with no push. In a test,
    use `tests/clock.py`. A loop that sleeps to read rows your own system writes again waits on
    a wake: send `pg_notify` in the transaction that writes, and `LISTEN` for it.
  - Run `python -m app.worker` beside the web process, as a service of its own with the same
    environment. `docs/deployment.md` says how. Count its processes in `DATABASE_INSTANCES`. The
    development loop on Postgres is two processes, so an unset `DATABASE_INSTANCES` there is two.
  - `MemoryDatabase` and `PostgresDatabase` take `kinds=`, the map of `app/jobs.py`. A test that
    builds one passes it. A route test on memory waits for each job with
    `MemoryDatabase.drained()`.
  - Each process now holds `TEMPLATE_IN_PROCESS` beside its pool: the worker's `LISTEN`
    connection. The pool of each process is one connection smaller.
  - If you merged `devtools/dev.sh` or `devtools/contract-test.sh` by hand, take the template's
    worker. Run `make openapi`, and commit `openapi.json` and `frontend/src/api/schema.ts`.
  - In `docs/backend.md`, take the template's bullets that start "Make a wait past the budget a
    job", "Start short work the caller does not wait for" and "Each task has one of five homes".
    In `docs/development.md`, take the bullet that starts "`make dev` with a `DATABASE_URL`".
  [adr/template/0027](adr/template/0027-work-that-outlives-its-request-is-a-job-that-a-worker-process-claims.md) says why.
- **From 0.64.0 a read stays fresh while it is current, and the read guard counts each cause.**
  - The default `staleTime` is infinite while a read is current, and 0 after: until the next
    navigation, focus or reconnect, unless this tab invalidates the key. `fetchQuery`,
    `ensureQueryData` and `prefetchQuery` then answer from the cache, and a part with
    `refetchOnMount: true` reads nothing. A read after a person's input invalidates the key
    through a mutation, or calls `refetch()`.
  - A query with its own `staleTime` replaces the default. Combine it with `readIsCurrent` from
    `src/query-client.ts`, or a query that turns `enabled` over current data can be stopped.
  - A `focusout` is no longer a person's input. A save on blur is still the person's mutation,
    because the person pressed a key or a pointer before leaving the field.
  - If you patched `admit` in `src/query-client.ts` to keep the time of an earlier read, take the
    template's copy. A test that polls runs TanStack's timer: with the real clock, or with `Date`
    and the timers faked and advanced together.
  [adr/template/0024](adr/template/0024-every-read-has-an-outside-cause.md) says why.
- **From 0.65.0 a job's handler takes the job's tenant, and `PAGE_MAX` is in `app/models/shared.py`.**
  - `app/jobs.py` exports `kinds(database)` in place of `KINDS`. It returns the map of each kind
    to its handler. A handler takes the job's tenant and the job's input. Take each store in
    `kinds`, for that tenant, and hand it to the code that does the work:
    `lambda tenant_id, input: close_a_task(database.store(tenant_id), input)`. The update does
    not change `app/jobs.py`, so make the change by hand.
  - `MemoryDatabase` and `PostgresDatabase` take `kinds=kinds`, the function, and call it with
    themselves. `PostgresDatabase.kinds` holds the map, and `work` and `run` in `app/worker.py`
    read it there: drop the map from each call. `store_of_the_job` is gone, and `attempted`
    takes the tenant in place of a store.
  - `app/models/tasks.py` imports `PAGE_MAX` from `app.models.shared`. In
    `tests/models/layers.py`, give `tasks` the layer `shared`, or `tests/models/test_layering.py` names the import.
  - In `docs/backend.md`, take the template's bullet that starts "Make a wait past the budget a
    job".
  - With `example_resource: false`, an update neither writes nor changes `app/jobs.py`, as for
    the example's own files. Its first render imports `app.task_jobs`. If your `app/jobs.py`
    imports it, or you have no `app/jobs.py`, write one with
    `def kinds(database: Database) -> Kinds: return {}`, with `Database` from `app.store` and
    `Kinds` from `app.store.jobs`. Also take `PAGE_MAX` into `app/models/__init__.py` from
    `app.models.shared`, and import it from `app.models.shared` in your own `app/models/tasks.py`
    if you kept one. In your own `tests/routes/test_tenant_scoping.py`, take three things from the
    template's copy: `kinds` in `app/jobs.py` in `SCOPING_FUNCTIONS`, a `Site` named by its path
    under `app/`, and `test_a_job_obtains_a_store_only_for_the_tenant_of_the_job`.
  [adr/template/0027](adr/template/0027-work-that-outlives-its-request-is-a-job-that-a-worker-process-claims.md) says why.
- **From 0.67.0 the reads that start in one task are one request.**
  - Give each GET route that reads only the database `openapi_extra=PART`, from `app.reads`, and
    run `make openapi`. It writes `frontend/src/api/parts.ts`. Leave a route that waits on
    another system alone: `waiting` raises `PartWaitsOutside` in a part.
  - Each budget in `tests/read-budgets.ts` is now exact, and a budget above 1 names `because`.
    Run `pnpm -C frontend exec vitest run tests/first-draw.test.tsx`, and set each budget to the
    requests it reports. The test now waits for each render, so a screen with a slow render can
    count more reads than before.
  - `app/read_limits.py` is new, and yours. In `tests/models/layers.py`, give the new module
    `app/models/reads.py` the entry `"reads": frozenset()`, or `tests/models/test_layering.py` names it.
  - The contract suite sends each part of a group as a request of the rate. If
    `make test-contract` gets a `429`, run `ADMISSION_MODE=evaluate make test-contract` and raise
    `ADMISSION_BURST` in `devtools/contract-test.env`. The template's own suite needs 60.
  - In `docs/frontend.md`, take the template's bullet that starts "A screen's first draw is one
    request".
  - If you keep your own `tests/routes/test_guarantee.py`, add `("GET", "/reads")` to
    `PUBLIC_ROUTES`. Each part presents the credential of its group.
  - The process now refuses to start when `READS_MAX_PARTS`, 16, is more than `burst`, or when
    `READS_PART_CONCURRENCY`, 4, is more than `in_flight`. This includes a test that lowers
    `ADMISSION_IN_FLIGHT`. Raise the admission numbers in `app/admission_limits.py`, or lower
    the numbers in `app/read_limits.py`. `in_flight` no longer needs to hold a whole draw.
    Measure with `ADMISSION_MODE=evaluate` before you lower it.
  [adr/template/0029](adr/template/0029-the-reads-that-start-in-one-task-are-one-request.md) says why.
- **A custom CI must call `make suite` before promotion.** Take the new `gate-commit` and `suite`
  targets together. Keep the frontend Node, smoke and DOM selections from `vitest.config.ts`.
  `make pre-commit` now checks only the commit gate.
- **From 0.70.0 a loop outlasts a database outage, and `DatabaseBusy` is `DatabaseUnavailable`.**
  - Import and raise `DatabaseUnavailable` from `app.store` where you used `DatabaseBusy`.
  - The line `database busy` is now `database unavailable`, and it also names `cause`. Change
    each alert and each query on it.
  - A request whose connection ends answers `503` with `Retry-After`, not `500`. A transaction
    left idle past its bound now raises `ConnectionLost`, where it raised asyncpg's
    `InterfaceError`.
  - Run each loop that runs until its process stops through
    `app.loops.rounds(name, each_round)`, with one round as a function. Delete each catch of every
    error in it, and its `BLE001` entry in `per-file-ignores`. `tests/loops/test_every_loop_runs_through_rounds.py` names each `while True` with no `break` and no `return`.
  - `log.database_busy(refusal)` is now `log.database_unavailable(refusal, cause)`.
  - Inside `PostgresDatabase.connection()` and `scoped()`, an error of asyncpg or of the socket
    after which the connection ended raises `ConnectionLost`. A catch of an asyncpg error there
    that also expects a connection that ended catches `ConnectionLost` instead.
  - The worker no longer stops when its `LISTEN` connection ends, and `WakesLost` is gone.
    `JobClaims.listening`, a block, is now `JobClaims.listen`, which runs until its connection
    ends. `PostgresDatabase.dedicated` raises `ConnectionRefused` where a new connection does not
    open.
  - A step of an attempt that the database does not serve runs again until the lease would end.
    Watch the new line `attempt abandoned`. `Claim` has a new field, `held_until`, and
    `JobClaims.renew` returns the new one.
  [adr/template/0027](adr/template/0027-work-that-outlives-its-request-is-a-job-that-a-worker-process-claims.md) says why.

- **From 0.71.0 server events merge and share a client read budget.**
  - Keep event mapping in `src/streams/`. Continue to call `invalidateForServerEvent(client, keys)`.
  - Forward each query function's `signal` to every API read it starts. The signal carries
    cancellation and the event budget. Calls without it remain outside that budget.
  - Handle the returned invalidation promise's rejection. Do not block stream delivery while
    waiting for refresh completion. A terminal refresh failure or cancellation now rejects that promise.
    A canceled event cause can resume once on a later read. Another cancellation needs a new cause.
  - Events during an active read require a trailing read. Events during the trailing read
    remain pending. Repeated events no longer grant separate reads.
  - Configure event limits with the second argument to `createQueryClient` when measurements
    require it. Count admitted parts, retries, pages, and fallbacks alongside ordinary traffic.
    A client budget cannot enforce the actor limit across clients and tabs.
  - Stop `followNavigations` and clear the old query client when a session ends.
  [adr/template/0030](adr/template/0030-server-events-merge-and-share-a-read-budget.md) states the contract.

- **From 0.73.0 an update never writes the lists in your test folders.** These are
  `backend/tests/tiers.py`, `backend/tests/models/layers.py`, `frontend/tests/read-budgets.ts`,
  `frontend/tests/signed-in.ts` and `frontend/e2e/signed-in.ts`. If this project lacks one of
  them, copy it from the template before you update. The template's tests import each, and an
  update no longer writes one that is missing.
  [adr/template/0015](adr/template/0015-the-template-owns-the-mechanism-and-the-project-owns-its-list.md) says why.

- **From 0.74.0 the worker reports its pool and its event loop's delay.** It does so when
  `OTEL_EXPORTER_OTLP_ENDPOINT` is set. Give the worker the telemetry settings of the web process,
  with its own `OTEL_SERVICE_NAME`. `telemetry.meters` builds the same metrics for any other
  process that serves no request.

- **From 0.75.0 every GET route reads a page, a job can be asked for once per a key, and shared
  work stops when its last caller leaves.**
  - Copy `backend/tests/integration/filled.py` from the template before you update.
    `tests/integration/test_routes_read_pages.py` imports it, and an update does not write it.
    Rewrite it for this project. Fill more than `PAGE_MAX + 1` rows of the tenant in each of your
    tenant tables. Name a path that answers `200` for each of your GET routes. Make `reader`
    answer a principal that each route serves. The template's copy writes tasks and asks for a
    job of a kind in `tests/jobs_contract.py`. A project without the example writes its own rows.
    `make db-test` then fails on a route whose read fetches more than `PAGE_MAX + 1` rows.
  - Take the template's hash of `0040_job_claims` in `backend/.schema-baseline.json`. Keep
    `key_digest` in the `CREATE` of `job_claims` in `ddl.py`, and keep the entries `0209` and
    `0210`. Then run `make migrate`. It adds `key_digest` and its unique index to `job_claims`.
  - Stop the workers of the earlier release before you ask with `once_per`. Their claim leaves the
    digest of the key, and a retry of theirs can then break the unique index.
  - `Jobs.ask` takes `once_per`. A class of yours that implements `Jobs`, such as a double in a
    test, takes it too.
  - A run of `SharedWork` whose last caller is cancelled or times out is now cancelled. Work
    that must end without a caller is a job.
  [adr/template/0026](adr/template/0026-every-store-read-is-a-page.md),
  [0027](adr/template/0027-work-that-outlives-its-request-is-a-job-that-a-worker-process-claims.md)
  and [0021](adr/template/0021-each-wait-in-a-request-has-a-bound-under-the-request-budget.md)
  say why.

- **From 0.76.0 a stored failure reaches a person as a declared cause.** `Job.failure` is a
  `Failure`, `{cause, said}`, and no longer the name of an error class. A job row that holds a
  class name reads as a cause, so a rolling deploy and a rollback need nothing. After the update:
  - Add two lines to `LAYERS` in `backend/tests/models/layers.py`: `"failures": frozenset()`,
    and `"failures"` in the set of `"jobs"`.
  - Run `make openapi`. The backend loads three more files before it serves. If `make lint`
    refuses the startup count, record it as the message says.
  - `make test` names each response field that holds a failure as free text. Make each a
    `Failure`, or list it in `STILL_FREE_TEXT` in `backend/app/failures.py` and make it one later.
  - A field named `error` or `failure` in a response is a `Failure` from now on. Declare each
    cause in `backend/app/failures.py`, and raise it where the work fails.
  - The line `job dead` names `cause` and `error`, where it named `failure`. Change each alert
    that reads it.
  [adr/template/0031](adr/template/0031-a-stored-failure-reaches-a-person-as-a-declared-cause.md)
  says why.

- **From 0.77.0 a GET route that reads more than a page today is named until it reads a page.**
  Add `OVER_A_PAGE: dict[str, str] = {}` to `backend/tests/integration/filled.py`. Name each GET
  route template whose read fetches more than `PAGE_MAX + 1` rows, with its reason. Remove a
  route when it reads a page: the test fails on an entry whose route reads a page.
  [adr/template/0026](adr/template/0026-every-store-read-is-a-page.md) says why.

- **From 0.78.0 each of two checks has a list of what a project has not fixed yet.** Each list
  only shrinks.
  - Add `STILL_SAYS_A_CAUGHT_ERROR: Final[Mapping[str, int]] = {}` to `backend/app/failures.py`.
    `make test` names each module whose refusals say an error that their `except` caught. Fix
    each, or count it there as `"app/<path>.py": <count>`.
  - Add `NOT_FILLED_YET: dict[str, str] = {}` and `NOT_READ_YET: dict[str, str] = {}` to
    `backend/tests/integration/filled.py`. Name each tenant table that `filled` does not fill past
    a page yet, and each GET route that it answers no path for yet, each with its reason. A
    project without `filled.py` copies it from the template and lists what it does not reach.
  [adr/template/0026](adr/template/0026-every-store-read-is-a-page.md) and
  [adr/template/0031](adr/template/0031-a-stored-failure-reaches-a-person-as-a-declared-cause.md)
  say why.

- **From 0.80.0 every wait of `make migrate` has a bound.** It stops with `LockNotGrantedError`
  after ten minutes of waiting for one lock, and names each session that holds one. A statement
  that runs longer than ten minutes is cancelled. After the update:
  - Apply `deploy/roles.sql` again. It gives `<schema>_app` a statement bound and a bound on an
    idle transaction.
  - `Timeouts`, `TIMEOUTS` and `SMALLEST_BOUND` are in `app/store/timeouts.py`, not
    `app/store/pg.py`. Change each import of yours. If `make lint` refuses the startup count,
    record it as the message says.
  - Grant `pg_read_all_stats` to the login that runs `make migrate`, and give that login and
    every other login a server-side bound. [deployment.md](deployment.md#the-release-step) says
    how.

- **From 0.81.0 a GET route reads no more past a page than at one row.** After the update:
  - Give `filled` in `backend/tests/integration/filled.py` a third parameter, `rows: int`, and
    write `rows` rows to each table where it wrote `ROWS`.
  - Add `GROWS_WITH_ROWS: dict[str, str] = {}` and `MORE_THAN_ONE_CONNECTION: dict[str, str] = {}`
    there. `make db-test` names each GET route whose reads grow with its rows, and each that holds
    more than one connection at once. Name each in its list, with its reason. Remove it when its
    store methods read through `PostgresDatabase.loader`.
  - A loader outside a request and outside an attempt of a job raises `NotLoading`. A loop of
    yours that reads through one runs each round inside `app.store.loads.loading`.
  - If `make lint` refuses the startup count, record it as the message says.
  [adr/template/0032](adr/template/0032-a-request-s-reads-do-not-grow-with-its-rows.md) says why.

- **From 0.82.0 a project's own conformance rules live in `frontend/devtools/conformance.rules.mjs`.**
  The update writes the file with `RULES` empty, and never writes it again. If you changed
  `frontend/devtools/conformance.mjs`:
  - Move each rule you added into `RULES`. A pattern rule is `{ name, files, pattern, hint }`:
    `files` a RegExp with neither the `g` nor the `y` flag, and `pattern` one with `g` and
    without `y`. A code check is `{ name, hint, find }`, where `find(file, code, allow)` returns
    `{ index, text }` for each finding. `conformance.mjs` passes a code check only
    `conformance.allow`; a code check reads any other setting itself.
  - Replace `frontend/devtools/conformance.mjs` with the template's copy, from
    `template/frontend/devtools/conformance.mjs` at the tag you update to. Resolving the merge
    keeps the lines the update did not touch, your rules among them.
  - A template rule you removed comes back, and nothing turns it off. Fix what it finds, or
    from 0.83.0 record it as conformance debt.
  - In `docs/frontend.md`, take the template's bullet that starts "A rule of the project's own
    goes in".

- **From 0.83.0 a file may keep the conformance findings it had, and no more.** The update
  does not write `frontend/.conformance-debt.json`. After the update:
  - In `frontend/package.json`, take the template's `conformance` and `conformance:record`
    scripts, and make `lint` run `pnpm run conformance --tighten`. If you keep your own `lint`
    line in the merge, it never lowers the debt.
  - Run `pnpm -C frontend conformance:record` once, and commit
    `frontend/.conformance-debt.json`. Do this even when `pnpm conformance` passes: the file then
    names every rule, and a rule a later update brings fails as one the debt does not name yet.
  - A file past its count fails, and so does a new file with any finding. `pnpm lint` lowers
    each count as you fix code. Nothing raises one.
  - In `docs/development.md`, take the template's bullets that start "Nothing raises a
    conformance debt count" and "Record conformance debt", and in `docs/frontend.md` the one that starts "A
    finding the project had".

- **From 0.84.0 code outside a primitive gets its look from primitives and theme utilities.**
  Four rules are new: `text-outside-a-role`, `surface-outside-a-primitive`,
  `element-outside-a-primitive` and `spacing-off-the-scale`. The update adds
  `conformance.primitives` to `frontend/package.json`, the folder `src/components/primitives/`
  with a `Checkbox`, and the text roles `title`, `meta` and `failure` to `src/index.css`. After
  the update:
  - Add each folder of your own primitives to `conformance.primitives`. Every path must exist.
  - Define your text roles and other theme utilities with `@utility` in a theme file. A theme
    utility passes the three class rules. A raw `<button>` or `<input>` belongs in a
    primitive.
  - Run `pnpm -C frontend conformance:record` once, even when `pnpm conformance` passes, and
    commit `frontend/.conformance-debt.json`.
  - `spacing-off-the-scale` stays off until a theme file sets `--spacing: initial`,
    `--spacing-*: initial` or `--*: initial`.
  - In `docs/frontend.md`, take the template's bullets that start "Code outside a primitive",
    "The class rules read class strings" and "When the theme resets", and the lines for
    `src/components/` and `src/index.css` in the layout.

- **From 0.84.1 `@tailwindcss/vite` is a dev dependency.** It runs only in the build, as
  `@vitejs/plugin-react` does. The production audit then no longer reaches picomatch, whose
  GHSA-fc5q-39xc-vjpf has no fixed release. After the update, run `make install`. If the project
  added another build plugin to `dependencies`, move it too.

- **From 0.85.0 every committer runs the commit gate, and each commit-gate test takes less than
  0.5 seconds on the reference core.** `BUDGET` is now in seconds on the clock. After the
  update:
  - Give each agent that commits through an API a step that runs `make pre-commit` on the exact
    tree before it commits.
  - Find your commit-gate tests that take longer than the limit. Divide 0.5 by the number that
    `uv run python devtools/reference_core.py` prints in `backend/` to get the limit on this
    machine. `pytest --durations=0` and `vitest run --reporter=json` give each test's time. Move
    each test over the limit under `slow/` beside its subject.
  - The template moved its own slow tests under `slow/`. Where you changed a moved test, keep
    your change in the file where the test now lives. The read-budget test is now
    `frontend/tests/slow/first-draw.test.tsx`. `AGENTS.md` and `docs/frontend.md` name that path.
    `frontend/tests/devtools/debt-gate.ts` is new.
  - Set `BUDGET` in seconds on the clock, for the smallest machine that commits, such as an
    agent's sandbox. Run `make pre-commit` there on three different trees, because a tree that
    passed does not run again. Set `BUDGET` about a third above the largest. The `BUDGET` you had was in
    CPU-seconds, and does not carry over.
  - Have something other than the committer check each change before it merges. That check need
    not run the commit gate again. A check after merge only stops promotion.
  - `workload`, `cpu_seconds`, `WORKLOAD_RUNS` and `REFERENCE_WORKLOAD_SECONDS` moved from
    `backend/tests/event_loop.py` to `backend/devtools/reference_core.py`. Import them from
    there. `step_limit_on_this_machine` now calls `workload_seconds_here` from that module.
  - In `docs/development.md`, take the template's bullets that start "`make suite` runs all
    default tests", "Every committer runs the commit gate", "Something other than the
    committer", "Test requirements decide
    selection", "A commit-gate test takes less than", "Measure before moving a test" and
    "`BUDGET` in `devtools/gate.sh`". In `AGENTS.md`, take the bullets that start "An agent that
    commits through an API" and "A commit-gate test". In `CONTEXT.md`, take the "Reference core"
    entry and the last sentence of "Commit gate". Without the GitHub workflow, take the
    `README.md` paragraph that starts "Configure your CI".

- **From 0.86.0 a store call names who acts in the statement that sets the tenant.** The pool
  no longer has a `setup`. `scoped` takes its connection from `PostgresDatabase.lent()`, which
  names nobody. The first statement of its transaction, `SET_TENANT_AND_ACTING`, sets the tenant
  and the actor. A store call costs 5 round trips, not 6. `connection()` still names who acts for
  its session, so each transaction of your own keeps working. After the update:
  - If you changed `app/store/pg.py`, split your `connection()` in two. `lent()` holds its whole
    body, with no actor. `connection()` takes a connection from `lent()` and sends `SET_ACTING`.
    Keep what you added to the body in `lent()`. Remove `setup=` from `create_pool`.
  - If your `pg.py` still has `_not_lent`, move `InternalClientError` from it to
    `failed_on_a_connection`, and use `_refused_by_the_server` in its place. A pooled session
    that Postgres ended now raises it at its first statement, and not in `acquire`. Without the
    move, it reaches the client as a `500`. With it, it is `ConnectionLost`, a `503`. Each
    `except failed_on_a_connection()` of your own then catches it too. A test that expects
    `ConnectionRefused` for it from `acquire` fails: take the template's test in
    `tests/store/test_pg.py`.
  - A transaction of your own that sets the tenant on a connection from `connection()` can take
    `lent()`, and send `SET_TENANT_AND_ACTING` in place of its tenant statement, inside the
    transaction. Its values are the tenant and then
    `acting(current_actor(), log.current_request_id(), log.current_trace_id())`. It then saves a
    round trip.
  - A statement that writes no audited table, such as a health check, can take `lent()`.
  - `tests/integration/reading.py` now counts `lent()`. Change every test patch of
    `PostgresDatabase.connection` to patch `lent`, or it misses each connection that `lent()`
    lends directly. Each `connection()` then counts one more statement, `SET_ACTING`.

- **From 0.87.0 a GET request reads one snapshot, and sends each statement once.** After the
  update:
  - Add `REPEATS_A_STATEMENT: dict[str, str] = {}` to `backend/tests/integration/filled.py`.
    `make db-test` names each GET route that sends one statement text more than once in a
    request, with the code that sent it. Name each route in the list, with its reason. Remove it
    when it reads each thing once, or reads each item's fact through `PostgresDatabase.loader`.
  - In each Postgres store method of your own that only reads, take
    `self._database.reading(self._tenant_id)` in place of `scoped`. A read through `scoped` in a
    GET request takes a second connection and ends the snapshot. `make db-test` names the route
    in `MORE_THAN_ONE_CONNECTION`.
  - A store method that writes keeps `scoped`. In a GET request it writes on a second connection.
    Name each such route in `MORE_THAN_ONE_CONNECTION`, with its reason. `scoped` ends the
    snapshot even when it writes nothing, so a write that depends on a read reads through
    `reading`, and takes `scoped` only when it writes.
  - After a write of your own that does not go through `scoped`, such as one on `connection()`
    or `lent()`, call `PostgresDatabase.written(tenant_id)`. Otherwise the next read in a GET
    request does not see the write.
  - `reading` is READ ONLY in every request, so a store method that writes through it now fails,
    on Postgres. `make db-test` runs the store contract, which finds it.
  - A GET request now holds its connection from its first read until its response starts, a
    wait outside the database included. Check the pool of the connection budget, which the line
    `connections budgeted` names, against the GET requests that run at once. `now()` answers the
    same in the whole snapshot.
  - A value that a read answers in a snapshot is the same object each time. Find each store
    method that changes a list or a row that it read, and copy it first.
  - A read of your own that opens its own READ ONLY transaction on `lent()` can take `reading`
    in its place. The request then has one snapshot.
  - A read, or a wait for a loader turn, inside a `reading` block raises `ReadInsideARead` in a
    GET request on Postgres. The memory substrate does not see it. Search for `reading(` and
    `.load(` inside a `reading` block, and end the block before the second read starts.
  - A test of your own that patches `PostgresDatabase.scoped` to count reads no longer sees
    them. Patch `lent`, as `tests/integration/reading.py` does.
  [adr/template/0033](adr/template/0033-a-request-reads-one-snapshot-until-it-writes-and-sends-each-statement-once.md)
  says why.

- **From 0.88.0 the startup gate holds the installed packages, and `app` grows freely.** `app`
  is counted and shown, and no longer held to the tolerance. Run `make lint` once after the
  update, and commit `backend/.startup-baseline.json` if it changed. If the installed packages
  fell past the tolerance while `app` grew, `make lint` lowers the baseline. If they rose past
  it while `app` shrank, `make lint` fails and names the packages that grew: follow
  [A cold start](deployment.md#a-cold-start).
- **From 0.88.0 the tests that walk `app/` share one parse, `tests/source.py`.**
  `tests/test_source.py` refuses each `rglob` call and each import of `tests.source` under
  `slow/`. If you moved a test that walks `app/` under `slow/`, move it back beside its
  subject, and read the tree through `modules()` or `nodes()`. If you keep a copy of
  `tests/test_source.py` or `tests/devtools/test_startup_count.py` at another path, delete
  your copy. In `AGENTS.md`, take the bullet that starts "A commit-gate test". In
  `docs/development.md`, take the bullets that start "A commit-gate test" and "A test that
  walks `app/`".
- **From 0.89.0 each list of what the project has not fixed yet only shrinks.**
  `backend/.list-debt.json` holds what each list in `backend/app/failures.py` and
  `backend/tests/integration/filled.py` named when you recorded it. The update does not write
  the file, and `make test` fails until you do. After the update:
  - Shrink each list as far as you can first. The first record of a list is its only one: after
    it, `make test` fails on each entry the record does not hold, a new GET route or table
    included.
  - Run `make test`. It prints the file to write, from your lists as they are. Write it, and
    commit it.
  - If you moved `filled.py`, `backend/tests/test_list_debt.py` fails to import it. Point its
    import at yours, as you did in the tests that read each GET route.
  [adr/template/0026](adr/template/0026-every-store-read-is-a-page.md) says why.
- **From 0.90.0 the commit gate runs the live contract suite.** `make gate-commit` now runs
  `make test-contract`, which starts the backend and the dev server on `127.0.0.1`. After the
  update:
  - If your `Makefile` has its own `gate-commit:` line, add `test-contract` to it. If your
    `test-commit` target prints its own list of what did not run, remove the live contract
    suite from it.
  - If you keep your own `tests/test_commit_gate.py`, add `"test-contract"` to the targets that
    `gate-commit` expects, and delete the assert that `test-contract` is not reached.
  - If you merged `devtools/gate.sh` by hand, take the template's
    `unset DATABASE_URL CONTRACT_BASE_URL BACKEND_PORT FRONTEND_PORT` and its
    `test-contract   SKIPPED` line.
  - If you merged `devtools/contract-test.sh` or `frontend/vite.config.ts` by hand, take the
    template's `127.0.0.1` in place of `localhost`: the `--host` of vite, `base_url` and the
    proxy `target`.
  - If your live contract suite needs a browser or a database, it does not fit the commit gate.
    Move that part to a target of its own that `make suite` runs.
  - Run `make pre-commit` on the smallest machine that commits, on three different trees. If
    the largest run is above `BUDGET`, set `BUDGET` about a third above it.
  - In `docs/development.md`, take the template's bullets that start "The hook runs
    `make gate-commit`", "A commit-gate test takes less than", "The live contract suite serves
    and asks" and "The gate runner unsets". In `AGENTS.md`, take the bullet that starts "A
    commit-gate test". In `CONTEXT.md`, take the "Commit gate" entry.
  [adr/template/0014](adr/template/0014-the-gate-runs-once-per-tree-and-one-at-a-time.md) says why.
- **From 0.91.0 `pnpm conformance` runs three rules through Biome**, and `@biomejs/biome` is
  held to 2.6.7. The update does not write `frontend/.conformance-debt.json`, so the debt does not
  name the new rules, and `pnpm conformance` fails on each of their findings. After the update:
  - Run `pnpm -C frontend install`, and commit `frontend/pnpm-lock.yaml`.
  - If `frontend/biome.json` still holds `"recommended": true`, run
    `pnpm -C frontend exec biome migrate --write`. It writes `"preset": "recommended"` in its place.
  - Fix what you can. Then run `pnpm -C frontend conformance:record` once. It counts the
    findings of the new rules only, and you commit the file.
  [docs/frontend.md](frontend.md#conventions) says what each rule sees.

- **From 0.92.0 a response over its limit is sent and reported, and only the ceiling refuses.**
  A response between `RESPONSE_MAX_BYTES` and `RESPONSE_CEILING_BYTES` used to answer `500`. It
  is now sent, and `response over limit` names its route once in each process. After the update:
  - Set `RESPONSE_CEILING_BYTES` below the largest response your edge carries, if you have not.
    It is now the only size the app refuses.
  - Add an alert on the count of `response_over_limit: true` on `request completed`, by route.
  - The guard now holds a finite response up to `RESPONSE_CEILING_BYTES`, not up to
    `RESPONSE_MAX_BYTES`. Size instance memory for the ceiling times the requests in flight, or
    lower the ceiling.
  - A test that expected a `500` over `RESPONSE_MAX_BYTES` now gets the response. Assert the
    line, or send more than `RESPONSE_CEILING_BYTES`.
  - A part of `GET /reads` no longer shows `set-cookie` in its JSON headers. `/reads` sends
    each one as its own header, so the browser stores it. A client that read a cookie from a
    part's JSON headers must read the cookie instead. A group counts its parts in UTF-8 bytes.
  [adr/template/0028](adr/template/0028-every-finite-response-has-a-byte-bound.md) says why.

- **From 0.93.0 every successful answer has a largest size, and each first draw holds one row a
  page.**
  - `backend/tests/integration/filled.py` is yours, so add `UNBOUNDED_ANSWERS: dict[str, str] = {}`
    to it. Run `make test`: `tests/models/test_response_bounds.py` names each route whose answer
    has no largest size, with the path of the part that has no bound. Bound what you can, as
    `app/models/` does: `Id`, `Name` or `Annotated[str, at_most(n)]` on a string, `max_length` on
    a list. Name the rest in `UNBOUNDED_ANSWERS`, with a reason: the template names `GET /reads`,
    `GET /jobs/{id}` and `POST /tasks/{id}/close`. Record them: `tests/test_list_debt.py` prints
    the file to write.
  - `app/models/jobs.py` now imports `app.models.shared`. In `tests/models/layers.py`, which is
    yours, give `jobs` the layer `{"failures", "shared"}`.
  - `POST /tasks` refuses a title of more than `TITLE_MAX`, 500 characters, with a `422`, and so
    does the mock.
  - `readsOf` draws each screen at one row a page. `PAGE_MAX`, `pageRows()` and `pageAtMost()` are
    in `src/mocks/pages.ts`. In each mock of a list of yours, read the page size from `pageRows()`,
    not `PAGE_MAX`. `tests/api/pages.test.ts` names a mock that does not.
  - `tests/read-budgets.ts` is yours, so add `export const pagePaths: Record<string, string> = {};`
    to it. Give it a path to read for each paged route whose path takes a parameter: the test
    names each one.
  - `devtools/contract-test.sh` sets `RESPONSE_MAX_BYTES` to 1024 for its backend, so the live
    contract suite sends a response over its limit.
  - In `docs/frontend.md`, take the template's bullet that starts "A list is read a page at a
    time".
  [adr/template/0028](adr/template/0028-every-finite-response-has-a-byte-bound.md) and
  [adr/template/0019](adr/template/0019-the-gate-counts-the-reads-of-each-screen-s-first-draw.md)
  say why.

- **From 0.94.0 a page on Postgres stops at `PAGE_BYTES` as well as at `PAGE_MAX` rows.** A page of
  wide rows is shorter, and `next` reads the rest. `TaskStore` and `AuditEvents` already read
  through `fetch_page`. After the update:
  - A Postgres test of yours that expects a full page of wide rows now gets a shorter page. Read
    the list to its end with `tests/pages.py` instead.
  - To bound the bytes of a list of yours, read it with `fetch_page` from `app/store/paging.py`.
    Select the column you order by, and order by one column whose values are unique.
  - In `docs/backend.md`, take the template's bullet that starts "A store read answers one page".
  [adr/template/0026](adr/template/0026-every-store-read-is-a-page.md) says why.

- **From 0.95.0 every middleware in `app/` is plain ASGI.** `tests/main/test_middleware.py`
  fails on each `.middleware("http")` call and on each `BaseHTTPMiddleware` in `app/`. Before
  0.95.0 a part of `GET /reads` past its bound could leave its snapshot open when its connection
  went back to the pool, and asyncio logged `Resetting connection with an active transaction`.
  After the update, write each middleware of yours that the test names as a class with
  `__call__(scope, receive, send)`, and add it with `app.add_middleware` where the decorator was.
  `LogsRequests` in `app/log.py` is one to copy.
  [adr/template/0029](adr/template/0029-the-reads-that-start-in-one-task-are-one-request.md) says
  why.

- **From 0.96.0 `filename-export` checks each exported component**, not only one. Each must start
  with the file's name: `table.tsx` may export `Table` and `TableRow`. Before 0.96.0, a file that
  exported one matching component passed. Other components could hide behind that one. Each
  hidden component is now a finding. A file that exports only constants now passes. After the
  update:
  - `conformance:record` alone records nothing here, because the debt already names the rule.
    Run the two commands below. The first deletes `filename-export` and each of its counts from
    `frontend/.conformance-debt.json`. The second records the rule again. Commit the file.

    ```bash
    node -e 'const fs = require("fs"), f = "frontend/.conformance-debt.json", d = JSON.parse(fs.readFileSync(f));
      d.rules = d.rules.filter((r) => r !== "filename-export");
      for (const k in d.files) { delete d.files[k]["filename-export"]; if (Object.keys(d.files[k]).length === 0) delete d.files[k]; }
      fs.writeFileSync(f, JSON.stringify(d));'
    pnpm -C frontend conformance:record
    ```
  - In `docs/frontend.md`, take the template's bullet that starts "A component file is named for
    what it exports".
  [docs/frontend.md](frontend.md#conventions) says what the rule sees.

- **From 0.97.0 the store's page read is in `app/store/paging.py`**, not in `app/store/pages.py`.
  A project can then use `app/store/pages.py` for a module of its own. `Page`,
  `UnorderedPage` and `fetch_page` keep their names. After the update:
  - The update deletes `backend/app/store/pages.py` and `backend/tests/store/test_pages.py`, and
    changes the template's own imports. It deletes them even when you changed them. Before you
    commit the update, compare each old file with its new one, and move each line you added:

    ```bash
    git show HEAD:backend/app/store/pages.py | diff - backend/app/store/paging.py
    git show HEAD:backend/tests/store/test_pages.py | diff - backend/tests/store/test_paging.py
    ```
  - In each import of your own, change `app.store.pages` to `app.store.paging`, and
    `from app.store import pages` to `from app.store import paging`. A missed import fails, and
    names the module.

- **From 0.98.0 `handler-on-a-non-interactive-element` reports fewer elements.** An element
  passes when each handler on it needs no keyboard route, and
  [docs/frontend.md](frontend.md#conventions) says which handlers need none. The rule then reports
  fewer findings than your conformance debt holds, and `pnpm lint:check` fails until you lower the
  debt. Run `pnpm -C frontend lint`, and commit `frontend/.conformance-debt.json`. A container
  that the rule still reports for a key handler is a widget: give it that widget's role, or move
  the handler onto the control.

- **From 0.99.0 each unit of work holds one connection.** A request, an attempt of a job, a run of
  shared work and a task beside the requests each hold at most one, and each store call runs on
  it. A store that took a second connection inside a request now raises `BlockInsideABlock`, a
  `500`, where it could lock the pool before.
  [adr/template/0034](adr/template/0034-a-unit-of-work-holds-one-connection.md)
  says why. After the update:
  - Deploy with `UNIT_OF_WORK_MODE=evaluate` first. Each place that the template would refuse
    writes `unit of work would refuse`, with its route and code, and takes a second connection as
    before. Fix each place, then unset the variable.
  - Delete each call to `PostgresDatabase.written`. A write on `lent()` or `connection()` ends the
    snapshot before it runs, so the next read sees it.
  - `PostgresDatabase.pool()` is gone, and only `Pool` in `app/store/pg.py` takes a connection from
    asyncpg. Where you read on the asyncpg pool, read in a block of `lent()`. A test that replaced
    `PostgresDatabase.lent` to count connections replaces `Pool.taken` and `Pool.given_back`, as
    `tests/integration/reading.py` does.
  - `ReadInsideARead` is `BlockInsideABlock`, and `READ_METHODS` moved, both to
    `app/store/units.py`. `app/store/snapshots.py` keeps `Kept` and `SENT_EACH_TIME`, and nothing
    else: `Snapshots`, `SnapshotsPerRequest`, `snapshotted`, `reading`, `written`, `instrument`,
    `for_a_turn`, `refuse_inside_a_read` and the `Unit` type are gone. `loads.Reading` is the type
    of what `loader_of` runs each turn in. A test that opened a snapshot opens a unit:
    `units.unit(lambda: "GET /route", reads_a_snapshot=True)`, and `give_back()` in place of
    `end()`. The update deletes `backend/tests/store/test_snapshots.py`.
  - Delete `MORE_THAN_ONE_CONNECTION` from `tests/integration/filled.py`, and its key from
    `backend/.list-debt.json`. The update writes neither file, and `tests/test_list_debt.py`
    fails on the key until you delete it.
  - A substrate of yours that counts its connections gets `time_uses` beside `time_waits`.
  - `waits.in_shared_work` is gone. `connection held` names a unit that holds a connection past
    2 seconds; a worker whose jobs hold one longer sets `DATABASE_HELD_REPORTED_AFTER`.
  - Call each client of a system outside the process inside `app.waits.waiting`, which gives the
    connection back first. `tests/waits/test_the_only_door.py` names each line that does not.

- **From 0.104.0 `make lint` reads its source paths from `backend/pyproject.toml`.** codespell,
  ruff and basedpyright check each path in `include` under `[tool.basedpyright]`.
  `backend/devtools/lint.py` has no `SRC_PATHS` now. basedpyright runs one thread for each CPU,
  to a maximum of 6. If you changed `SRC_PATHS`, the update conflicts in `lint.py`. Take the
  template's lines in the conflict. Then make `include` hold the paths that your `SRC_PATHS` held.
  The three tools do not check a path that is not in `include`, and nothing reports it.

- **From 0.105.0 a unit of work holds a connection only while a block runs.** A wait between two
  blocks, of any kind, holds none. A GET or HEAD request still holds its connection until its
  response starts. [adr/template/0034](adr/template/0034-a-unit-of-work-holds-one-connection.md)
  says why. After the update:
  - A session setting outside a GET or HEAD request now ends with its block: the actor that
    `connection()` names, a `SET`, and a session advisory lock. Search for each one that a later
    block expects, and move both into one block.
  - A wait through `waits.waiting` inside a block now raises `HeldAcrossAWait` outside every unit
    too, as in the lifespan or a loop. End the block before the wait, and start a new block
    after it.
  - A test that counts the connections of a unit other than a GET or HEAD request counts one for
    each block.

- **From 0.106.0 the commit gate gives each tool its share of the CPUs, and it watches its
  memory.** `devtools/cpus.sh` reads the CPUs once. `backend/devtools/lint.py` takes `--cpus`,
  and fails without it. basedpyright now runs one thread for each CPU that it gets, to a
  maximum of 6. 0.105.0 gave it half of the machine's CPUs. `devtools/gate.sh` reports the
  gate's peak memory beside its time, and fails over the memory budget. On Linux it takes fewer
  CPUs when the machine has too little memory free. After the update:
  - A Makefile recipe of yours that runs `lint.py` passes `--cpus $(GATE_CPUS)`. A script of
    yours that runs it gets the count from its recipe, as an argument.
  - If you changed the basedpyright line in `lint.py`, the update conflicts there. Take the
    template's line.
  - A recipe of yours that runs jobs beside each other divides `GATE_CPUS` between them.
  - If you changed `BUDGET` in `gate.sh`, the update conflicts there. Keep your `BUDGET` and
    take the template's memory lines.
  - A project with the GitHub workflow runs `sh devtools/gate.sh` there after `make suite`. CI
    then fails on the time budget and on the memory budget too. If you changed that part of the
    workflow, the update conflicts there.
  - Run `make pre-commit` on the smallest machine that commits. It prints the peak. If the peak
    is over the budget, set `MEMORY_BUDGET_BASE_MIB` and `MEMORY_BUDGET_PER_CPU_MIB` in
    `devtools/gate.sh` a third above your largest run.

- **From 0.107.0 the opening of the pool has a bound of its own, `DATABASE_CONNECT_TIMEOUT`.**
  It bounds the connection that reads the server's limits, the pool's first connections, and
  each dedicated connection, such as the worker's `LISTEN` connection. It ships with 5 seconds.
  Before, `DATABASE_ACQUIRE_TIMEOUT` bounded the dedicated connections, and only asyncpg's own
  60 seconds bounded each of the pool's first connections. `DATABASE_ACQUIRE_TIMEOUT` still
  bounds a request's whole wait for a connection. That wait includes the opening of a connection
  that the pool adds. After the update:
  - If your database takes more than 5 seconds to open a connection, as with a cold proxy, set
    `DATABASE_CONNECT_TIMEOUT` higher. A process that does not open within it fails to start.
  - `Timeouts(...)` takes each bound by name only.

- **From 0.108.0 the event read budget holds a burst of reads.** It refills two reads each
  500 ms, as before. Unused reads accumulate up to the burst, 2 by default. So a third read now
  starts 250 ms after the second, not 500 ms.
  [adr/template/0030](adr/template/0030-server-events-merge-and-share-a-read-budget.md) says
  why. After the update:
  - An `EventReadPolicy` of yours names `burst`.
  - To send more reads of one event at once, raise `burst` in the policy you give
    `createQueryClient`. First check it against the admission `in_flight` in
    `app/admission_limits.py` and the tabs an actor keeps open, as ADR 0030 shows.

- **From 0.110.0 the gate refuses a value that a serving build cannot read.** `make openapi`
  writes `shapes.json`, and `make shapes-check` compares it with each serving commit.
  [adr/template/0035](adr/template/0035-every-place-that-one-build-writes-and-another-reads-has-a-location-and-a-shape.md)
  says why. 0.118.0 replaced the serving commits and read-only values.
  After the update:
  - Wrap each handler in `app/jobs.py` in `Handler(InputType, run)`, from `app.store.jobs`.
    `run` gets the input as `InputType`. For an input you have not typed yet, the type is
    `JsonObject`. basedpyright names each handler that is not wrapped.
  - In each module that reads rows, build each model with `app.shapes.stored(Model, value)`.
    `tests/shapes/test_stored.py` names each line that does not.
  - Run `make openapi`, and commit `shapes.json`. The first commit that holds it is the first
    that the check compares with.
  - Until 0.118.0: if your release deploys more than one build, push each serving commit to
    `refs/serving/<deployment>`.
  - Until 0.118.0: a new enum value, union variant, kind of job or failure takes two releases.
    Mark it read only in the first, and write it in the second.
  - If the main branch of `origin` is not `main` or `master`, run
    `git remote set-head origin --auto` once, so `origin/HEAD` names it. In CI, run it before
    the gate.
  - A job asked for `once_per` a key, that waits across the update, can refuse a repeated ask
    with `AskedAgainWithAnotherInput`: the update stores an input as its type writes it.

- **From 0.111.0 `app.shapes.stored` reads any type that a `TypeAdapter` takes,** such as
  `list[Model]`, `dict[str, int]` or an annotated union, and `shapes.json` names each shape by the
  name that the call to `stored` uses. Name a shape that is not a model, such as
  `Changes = list[Change]`, and read it with `stored(Changes, value)`. `tests/shapes/reads.py` is
  yours: add each call through which your code reads stored values, and
  `tests/shapes/test_stored.py` holds each module that makes one. An update never touches the
  file. A project updated from 0.110.0 does not have it: copy it from the template before
  `make pre-commit`. After the update, run `make openapi` and commit `shapes.json`.

- **From 0.112.0 a dead job can reach the work of its kind.** `Handler(input, run,
  failed=...)` takes `failed(tenant_id, input, failure)`, which runs in the transaction that marks
  the job dead. Use it where a job moves a record, so the record does not wait for ever after the
  job dies. Write only through the store of the job's tenant, and keep it idempotent: when it
  raises, the death rolls back, and the job dies again later with the cause `attempts_spent`.
  `JobClaims.dead` takes the report to run as a third argument.
  [adr/template/0027](adr/template/0027-work-that-outlives-its-request-is-a-job-that-a-worker-process-claims.md)
  says how.

- **From 0.113.0 a read from storage can open a closed model.** `stored(shape, value,
  extra="ignore")` reads a field that a model with `extra="forbid"` does not name, and
  `shapes.json` then publishes that shape's reader as open. Give `extra` as a literal.
  `stored_json(shape, text)` reads JSON text, in place of `stored(shape, json.loads(text))`. A
  function of yours named `stored` is no longer taken for a read: only a name bound to
  `app.shapes.stored` or `app.shapes.stored_json` is. Run `make openapi` after the update.

- **From 0.114.0 a `Location` names each place one build writes and another reads.**
  `app.shapes.stored` and `stored_json` are gone. `app/locations.py` is yours: declare there a
  `Location` for each table that a model reads, each JSON column, and each value outside the
  database that a build reads, with the type written there and, in `read_as`, each other model
  that reads part of it. Read through it: `TASKS.read(row)`, `BLUEPRINT.read_json(text)`,
  `TASKS.read(row, as_=ListedTask)`. Name each table or JSON column that no build reads into a
  model in `READ_INTO_NO_MODEL`. `tests/integration/test_locations.py` names each one you missed,
  and `tests/shapes/test_stored.py` each build of a located model that skips its location. A
  project updated from 0.113.0 does not have `app/locations.py`: an update writes it, with the
  example's `TASKS`, unless the project declined the example. Then copy it from the template and
  declare your own tables in place of `TASKS`. `shapes.json` is now keyed by location, so
  `make openapi` rewrites it whole, and the first commit after the update compares with nothing.

- **From 0.115.0 an older build serves beside a newer entry that changes none of its tables.**
  `applied_once` records the tables each entry changes, and `check` refuses only a newer entry
  that changes a table the build creates.
  [adr/template/0003](adr/template/0003-the-application-never-applies-ddl.md) says why. After the
  update:
  - `Database.check()` returns `Checked`. Read `.version` where you used the string.
  - Run `make schema`, and commit `deploy/schema.sql`. The next `make migrate` adds the column.
  - The first release after the update still has the window: the build that serves it refuses
    any newer entry.
  - An entry that `app/store/changes.py` cannot read refuses every older build. Where your own
    code writes such an entry, give what it changes in `DECLARED_CHANGES` in `app/store/ddl.py`.

- **From 0.115.1 the commit gate counts its memory through the machine's memory cgroup, where
  one exists.** It records the anonymous memory that the cgroup gained while the gate ran: v2
  `memory.stat` `anon`, else v1 `total_rss` or `rss`, else v1 `memory.usage_in_bytes`, which is
  what a gVisor sandbox has. Without a cgroup, as on macOS, it sums the resident memory of the
  gate's processes as before. The report names which it counted. Summed resident memory counts a
  page once for each process that maps it, and a gVisor sandbox read 5963 MiB for a gate that
  Docker reads at 4161. If you merged `devtools/gate.sh` by hand, take the template's
  `report_the_memory`, which reads `gate-commit-peak.source` beside the peak.

- **From 0.115.2 `app/locations.py` can include a generated module's locations, and the
  storage-read check refuses an adapter's reads.** `INCLUDES: Final = (module,)` in
  `app/locations.py` makes each `Location` of `module` count, so a generator writes them in a
  module of its own. `tests/shapes/test_stored.py` now refuses `validate_python`,
  `validate_json` and `validate_strings` in a module that reads rows: read through the location.
  `NOT_LOCATED_YET` in `app/locations.py` lists each table and JSON column that a model reads and
  no location names yet. On an update, copy it into your `app/locations.py`, fill it from the
  names `tests/integration/test_locations.py` reports, and add it to `backend/.list-debt.json`.
  From then on it only shrinks.
  `shapes.json` now names its format. A serving commit whose `shapes.json` is of a release before
  0.114.0 is compared with nothing, and says so: 0.114.0 to 0.115.1 failed on it with a
  `KeyError`. Run `make openapi` after the update.

- **From 0.116.0 the fixed-count test sends each write route a request too.** An update does not
  write `backend/tests/integration/filled.py`, so add two names to it. `writes(database,
  tenant_id)` answers a `Sent` from `tests/integration/sent.py` for each write route, keyed
  `METHOD /path`, in the order to send them. The template's
  `template/backend/tests/integration/filled.py`, at the tag that you update to, holds an example.
  `NOT_WRITTEN_YET: dict[str, str] = {}` names each write route that `writes` sends nothing yet.
  Add `"NOT_WRITTEN_YET": []` to `backend/.list-debt.json` once it names all it needs to, as the
  test prints. A write route whose reads grow with its rows, or that sends one statement twice,
  goes in `GROWS_WITH_ROWS` or `REPEATS_A_STATEMENT` as `METHOD /path`, with its reason.

- **From 0.117.0 every request reads one snapshot until it writes, as a GET request did.**
  - A request of any method now holds its connection from its first read until its response
    starts. Size the pool for every request that runs at once, not only the GET requests.
  - A read before a write sees the data as it was at the first read of its snapshot. A write that
    must act on the current value checks it in its own statement, as an `UPDATE … WHERE` does.
    It can also read the value inside `scoped`.
  - A wait in a write route that does not go through `app.waits.waiting` now holds the
    connection. `connection held` names each one.
  - Write routes have lists of their own. Add `WRITES_GROW_WITH_ROWS: dict[str, str] = {}` and
    `WRITES_REPEAT_A_STATEMENT: dict[str, str] = {}` to `backend/tests/integration/filled.py`.
    Move each `METHOD /path` entry of `GROWS_WITH_ROWS` and `REPEATS_A_STATEMENT` to them, and
    remove it from `backend/.list-debt.json`.
  - `app.store.units.READ_METHODS` is gone. Remove each import of it.
  - Move each write route that `writes` can now send out of `NOT_WRITTEN_YET`. Name each one that
    fails in the two lists, with its reason. Then record both lists in `backend/.list-debt.json`
    once, as `make test` prints.

- **From 0.118.0 a read from storage keeps what it does not know, and nothing is read only.**
  [adr/template/0036](adr/template/0036-a-build-keeps-a-stored-value-it-does-not-know-and-leaves-it-alone.md)
  says why. After the update:
  - These are gone: `ReadOnly`, `UnheldValue`, `READ_ONLY`, `Extra`, `app.shapes.read_first` and
    `app.shapes.written`, `read_only` on a `Handler` or a failure, `AskedReadOnly`,
    `RaisedReadOnly`, `read_only_causes` and `read_only_sentences`. Remove each use. A value that
    you marked read only is now a value that the build writes.
  - `Location(..., extra=...)` is gone: every read keeps a key that its model does not name.
    Remove the argument. A model that must write such a key back declares `extra="allow"`.
  - `FROM_STORAGE` moved from `app.shapes` to `app.opened`. `Open`, `OpenUnion` and `Unknown` are
    there too.
  - `JOB_INPUTS` moved from `app.store.locations` to `app.store.jobs`.
  - `Failure.cause` is a `StoredCause`, which is `Open[Cause]`. Code that reads it handles
    `Unknown`.
  - `make shapes-check` compares with the merge base on main only. Delete the refs under
    `refs/serving/`, and the step of your release that moves them.
  - When the check refuses a new value of a closed enum or union, open the field that it names
    with `Open` or `OpenUnion`, and release that first. Each `match` on it then handles
    `Unknown`.
  - A read that keeps an unknown value writes the INFO line `unknown value read`.

- **From 0.119.0 the unit of work is not in the store.** `app/store/units.py` is now
  `app/units.py`, and `app/store/snapshots.py` is now `app/snapshots.py`. The store imports
  `app.waits`, and `app.waits` now imports nothing of the store. After the update:
  - The update deletes `backend/app/store/units.py` and `backend/app/store/snapshots.py`. It
    deletes them even when you changed them. Before you commit the update, compare each old file
    with its new one, and move each line you added:

    ```bash
    git show HEAD:backend/app/store/units.py | diff - backend/app/units.py
    git show HEAD:backend/app/store/snapshots.py | diff - backend/app/snapshots.py
    ```
  - If you have your own `backend/app/units.py` or `backend/app/snapshots.py`, rename yours
    before the update.
  - In each import of your own, change `app.store.units` to `app.units`, and
    `from app.store import units` to `from app import units`. Do the same for `snapshots`. Split
    an import that names `units` or `snapshots` with other names of `app.store`. Change each
    string that names `app.store.units` or `app.store.snapshots`, such as a `monkeypatch` target.
    A missed import fails, and names the module.

- **From 0.120.0 an end of a job that changes no row raises `JobMoveRefused`.** Each write of
  `jobs.state` and `job_claims.state` names the states it moves from, as
  `app/store/job_lifecycle.py` declares them. Before, a write that found the job in no such state
  changed nothing and passed. The worker writes the ERROR line `job move refused`, and the lease
  ends. If you edited `app/store/pg_jobs.py`, take its states from `app.store.job_lifecycle`.

- **From 0.121.0 a kind of job that you stop running is `Retired()`.** Put `Retired()`, from
  `app.store.jobs`, in place of its `Handler` in `app/jobs.py`, and keep it. A worker ends each
  job of it dead with the cause `kind_retired`, and does not run it. Its `failed` does not run, so
  clear each record that such a job was moving. An ask of it raises `UnknownKind`.
  `make shapes-check` refuses a tree that drops a kind or a retired kind, or runs a retired kind
  again: give new work a new kind. Code that reads `app.store.jobs.Kinds` gets
  `Handler | Retired`.

- **From 0.122.0 `app/snapshots.py` is `app/read_snapshots.py`.** A project can then hold its own
  `app/snapshots.py` or `app/snapshots/` for something else. After the update:
  - The update deletes `backend/app/snapshots.py`, or `backend/app/store/snapshots.py` if you
    update from before 0.119.0. It deletes the old file even when you changed it. Before you
    commit the update, compare the old file with the new file, and move each line you added:

    ```bash
    git show HEAD:backend/app/snapshots.py | diff - backend/app/read_snapshots.py
    git show HEAD:backend/app/store/snapshots.py | diff - backend/app/read_snapshots.py
    ```
  - If you update from before 0.119.0, do not rename your own `app/snapshots.py` or
    `app/snapshots/`, as the 0.119.0 note says. Only `app/units.py` can collide.
  - Change `from app import snapshots` and `from app.store import snapshots` to
    `from app import read_snapshots`, and each `snapshots.` that uses it. Change `app.snapshots`
    and `app.store.snapshots` to `app.read_snapshots`. Change each string that names one of them,
    such as a `monkeypatch` target.

- **From 0.123.0 a build serves beside every newer entry.** `app/store/changes.py`,
  `DECLARED_CHANGES` and `SchemaTooNewError` are gone. `make shapes-check` is the rule for what
  an older build can serve beside:
  [adr/template/0003](adr/template/0003-the-application-never-applies-ddl.md). After the update:
  - Delete each `DECLARED_CHANGES` entry and each import of `SchemaTooNewError` or
    `app.store.changes`. A missed import fails, and names the module.
  - Run `make schema`, and commit `deploy/schema.sql`.
  - Keep the column `applied_once.changes`. A build from 0.115.0 to 0.122.0 reads it, and refuses
    a newer key whose value is `NULL` or names one of its tables. Each release step now writes the
    empty array into it for every key, so such a build serves beside each entry that this version
    applied. Code of your own that writes `applied_once` writes the empty array too.

- **From 0.124.0 each image runs the upgrade probe it carries.** `devtools/upgrade-check.sh`
  runs `/app/upgrade/probe.py` in an image that holds it, and `FIXTURE/probe.py` in one that
  does not. After the update:
  - Copy the probe into the release image: `COPY backend/tests/fixtures/upgrade /app/upgrade`.
  - Have the seed record each row it writes, and have `check` read those rows back rather than
    a list of its own. A newer probe can know a value that an older seed never wrote.
  - An image from before the copy runs `FIXTURE/probe.py`, and the runner names it. That ends
    once every build that serves carries its probe.

- **From 0.125.0 the work that a write starts does not grow with the tenant's rows.**
  [adr/template/0037](adr/template/0037-the-work-that-a-write-starts-does-not-grow-with-the-tenant-s-rows.md)
  says why. The commit gate counts the jobs that each write route asks and that each attempt of
  a job asks. `make db-test` counts the statements of each attempt. After the update:
  - Add to `backend/tests/integration/filled.py`: `WRITES_ASK_MORE_JOBS`,
    `ATTEMPTS_ASK_MORE_JOBS`, `ATTEMPTS_GROW_WITH_ROWS` and `NOT_ATTEMPTED_YET`, each
    `dict[str, str] = {}`, and `attempts`, as the template's copy writes it. A missed name fails,
    and names it.
  - Give `attempts` an input for each kind in `app/jobs.py`. `kinds(database)` builds each
    handler, so a handler that calls a system outside the process gets its double as your route
    tests give it to a job: install it with an autouse fixture. Name a kind in
    `NOT_ATTEMPTED_YET` only while that system has no double yet, and name the missing double in
    the reason.
  - If your lifespan puts values on `app.state`, override the `app_state` fixture in
    `backend/tests/asks/conftest.py`, as in `backend/tests/routes/conftest.py`.
  - Run `make test` and `make db-test`. Name each write route and each kind that fails in its
    list, with its reason. Then record the four lists in `backend/.list-debt.json` once, as
    `make test` prints.
  - Fix each loop of your own that asks a job for each row of a tenant in a round. Ask one job
    for each tenant, `once_per` the tenant, and do the work for each row inside its attempt. No
    list names a loop. Test a round with `tests.asks.counted.asks_of` for one tenant, and assert
    at most one ask.
  - `MemoryDatabase.drained` raises `JobsStillAsking` when jobs still run after a chain of
    `LONGEST_CHAIN` jobs, each asked by the one before.

- **From 0.126.0 the commit gate runs on every CPU that `devtools/cpus.sh` counts.**
  `devtools/gate.sh` no longer reads `MemAvailable`, and it no longer takes fewer CPUs when
  memory is short. The memory budget stays, and the gate still fails over it. After the update:
  - On a machine with less free memory than the budget for all its CPUs, the gate now starts a
    worker for each CPU. It can run out of memory. Give the machine more memory, or set
    `cpu.max` on its cgroup. `devtools/cpus.sh` reads it.
  - If you changed the memory lines in `devtools/gate.sh`, the update can conflict there.
    Delete the `MEMORY_HEADROOM_MIB=` and `MACHINE_MEMORY=` lines, and the whole block from
    `if [ -e "$MACHINE_MEMORY" ]` to its closing `fi`. Keep your own budgets and your own
    `memory_budget` line.

- **From 0.128.0 the client types an open enum as `string`.** `Open[E]` publishes `E`'s values
  and a branch that `x-unknown` marks, which admits any string. After the update:
  - Run `make openapi`, and commit `openapi.json`, `shapes.json` and `src/api/schema.ts`.
  - Run `make lint`. TypeScript names each `Record` or `Map` lookup by an open field, and each
    `switch` on one that ends in a `never` check or returns from each case. Handle a value that
    the frontend does not know in each one.
  - Find each `===` or ternary on an open field by hand. Code that takes the other branch as the
    other known value compiles, and is wrong for a value that a later build wrote.
  - A type of yours taken from an open field in `schema.ts`, such as `Failure["cause"]`, is now
    `string`. A `Record` keyed by it no longer needs an entry for each known value. Write the
    known values in the table itself.
  - If a request body or parameter holds an `Open` type, `test_no_request_holds_an_open_type`
    fails and names it. Type that request with the known type.
  - A schema of your own that marks an enum with `x-open` takes the same form: use `opened` from
    `app/opened.py`, as `Said` in `app/models/failures.py` does.

- **From 0.129.1 the branch of an open enum for a value this build does not know has a
  `maxLength`.** In 0.128.0 and 0.129.0 it had none, so each answer that holds a `Failure` failed
  `test_response_bounds.py`. After the update:
  - Run `make openapi`, and commit `openapi.json` and `shapes.json`.
  - If you named a route in `UNBOUNDED_ANSWERS` for this, remove it, and its entry in
    `backend/.list-debt.json`. `test_every_route_that_unbounded_answers_names_is_still_unbounded`
    names each one.
  - A schema of your own that writes the `x-unknown` branch by hand gets no bound. Use `opened`
    from `app/opened.py` instead.

- **From 0.130.0 a tier that waits on a container fails at once where Docker does not
  answer.** `observe-test`, `test-contract-db` and `db-test` start their container through
  `devtools/with-container.sh`. Before, a recipe without Docker went on into a wait that never
  ended, and a TERM did not stop it. After the update:
  - If you fixed these recipes in the `Makefile` by hand, the update conflicts there. Take the
    template's side.
  - If you added steps to `test-contract-db`, such as a seed or a role, move them into
    `devtools/contract-test-db.sh`. Taking the template's side drops them from the `Makefile`.
  - `test_no_recipe_starts_a_container_it_waits_on_itself` names each recipe of yours that
    starts a detached container. Move each one onto `devtools/with-container.sh`. Its usage line
    names its arguments. A one-shot `docker run` that ends with its own command can stay.
  - If you changed the traps in `devtools/dev.sh` or `devtools/contract-test.sh`, the update can
    conflict there. Keep the three lines: `trap cleanup EXIT`, `trap 'exit 130' INT` and
    `trap 'exit 143' TERM`.

- **From 0.131.0 `MemoryDatabase` binds to one event loop and adds opt-in held jobs.**
  `MemoryDatabase` raises `UsedFromAnotherEventLoop` when `asked`, `drained`, `close`, or
  `on_its_loop()` runs on a second event loop. `MemoryDatabase(..., hold_jobs=True)` and
  `database.hold_jobs()` hold asked jobs until `MemoryDatabase.drained()` runs. Before you take
  this update into an existing project, check your tests for calls from a second event loop. After
  the update:
  - Move each `asyncio.run(...)` call, and each `async def` test that awaits a `TestClient`'s
    database directly, onto `client.portal.call(...)`.
  - Call `database.hold_jobs()` in route-test `client` fixtures, or pass `hold_jobs=True` when you
    build `MemoryDatabase`. `tests/routes/test_tasks.py` and `tests/test_routed.py` show the
    pattern. Add `client.portal.call(database.drained)` where a test expects a job to finish before
    the next request. Keep `hold_jobs=False` where a test reads a job while it runs.
  - Close `MemoryDatabase` through `client.portal.call(database.close)` in route-test fixture
    teardown. That drops held jobs and checks the event loop.
  - Call `database.on_its_loop()` from any memory store of yours that keeps `asyncio` locks or
    listeners.
  - In `docs/backend.md`, take the template's bullet that starts "Make a wait past the budget a
    job".
  [adr/template/0027](adr/template/0027-work-that-outlives-its-request-is-a-job-that-a-worker-process-claims.md)
  says why.

- **From 0.132.0 each pytest worker in `make db-test` clones each test's database from one
  session template instead of running `apply_schema` per test.** `devtools/db-test.sh` also passes
  `--no-sync`, disables `fsync`, `synchronous_commit`, `full_page_writes`, `jit`, and
  `autovacuum`, and sets `max_wal_size=2GB` and `checkpoint_timeout=1h` on the throwaway server.
  After the update:
  - If you pass `TEST_DATABASE_URL`, connect as a superuser (capable of creating and dropping
    databases and roles, terminating sessions, and bypassing row-level security). A role without
    `CREATEDB` (such as one scoped to one existing database) now fails.
  - Any test of yours that sets `ALTER ROLE ... CONNECTION LIMIT` on `provisioned.app` must
    restore `CONNECTION LIMIT -1` in `finally`, because tests in one worker share that role.
  - Any query of `pg_stat_activity` that filters by `provisioned.app` must also filter by
    `datname = current_database()`.
  - If you moved `backend/tests/integration/conftest.py`, Copier does not follow the move; port
    the template database fixture to your copy by hand.

- **From 0.133.0 `SIGTERM` and `SIGINT` return active claims whose handlers stop without spending
  attempts.** Non-listening processes stop reserving `TEMPLATE_IN_PROCESS`.
  `tests/store/test_schema.py::test_every_entry_is_additive` now refuses `ALTER TABLE ... ADD
  COLUMN ... NOT NULL` with no `DEFAULT` or `GENERATED` value.
  After the update:
  - `wiring.build_draws()` and `wiring.build()` default to `listens=False`. Any custom worker
    entrypoint calling `JobClaims.listen()` must pass `listens=True` or explicit `draws` to
    `wiring.build()`.
  - `app/loops.py::rounds` returns `None` rather than `Never` and accepts `stop: asyncio.Event | None`.
  - Give any new `NOT NULL` column in `app/store/ddl.py` a `DEFAULT` or `GENERATED` value. Every
    entry is checked on its own, so a later repair entry does not clear an earlier entry. If a
    shipped entry already ran without a default, exempt that shipped key in `tests/store/test_schema.py`
    instead of editing shipped SQL.
  - Keep `Shutdown` bounds (`drain + cancel + return_within + close`) inside your platform's
    stop window. Default `Shutdown` sums to 7.5 s inside Cloud Run's 10 s `SIGTERM`-to-`SIGKILL`
    window.

- **From 0.134.0 `tests/conftest.py` refuses blocking subprocess calls on a running event loop.**
  `refuse_blocking_subprocess()` from `tests/event_loop.py` raises `BlockingSubprocessOnEventLoop`
  when `subprocess.run`, `subprocess.call`, `subprocess.check_call`, `subprocess.check_output`,
  `subprocess.Popen.wait`, `subprocess.Popen.communicate`, `os.system` or `os.popen` runs on a
  thread with a running event loop, including through synchronous helpers. After the update:
  - Move blocking subprocess calls and synchronous helpers (such as `_git()`) out of `async def`
    tests into sync tests or sync fixtures, `await asyncio.to_thread(...)`, or
    `await asyncio.create_subprocess_exec(...)`.
  - In `app/`, run subprocesses in an `async def` via `await asyncio.create_subprocess_exec(...)`
    or `await asyncio.to_thread(...)` inside `app.waits.waiting` (or move long work to a job in
    `app/jobs.py` when it may exceed the request budget).
  - If you merged `backend/tests/conftest.py` by hand, keep `refuse_blocking_subprocess()` beside
    `measure_every_step(STEP_LIMIT)`.
  - `docs/backend.md` is yours, so copy the updated bullet starting "A call that waits without
    `await`".

- **From 0.135.0 `make lint` refuses `asyncio.gather`.** Ruff `TID251` bans `asyncio.gather` in
  `app/`, `tests/` and `devtools/`. Unawaited calls schedule unstructured tasks, bare calls orphan
  siblings on the first error, and `return_exceptions=True` catches `BaseException` (including
  `CancelledError`) into return values that a caller can drop. After the update:
  - Replace `await asyncio.gather(...)` with `async with asyncio.TaskGroup() as group:`, starting
    each coroutine with `group.create_task(...)`.
  - Where siblings must continue after an expected failure, catch that failure inside a per-item
    helper inside `asyncio.TaskGroup` rather than passing `return_exceptions=True`.
  - Where waiting on existing `asyncio.Task` objects, replace `await asyncio.gather(*tasks)` with
    `await asyncio.wait(tasks)` followed by `task.result()` for each task.
  - `docs/backend.md` is yours, so copy the updated bullet starting "Each task has one of five
    homes".

- **From 0.136.0 `make test-e2e` serves `frontend/dist-e2e/` and accepts `E2E_PREBUILT=1`, and
  `make openapi` exports OpenAPI and shapes in parallel.** `make build-e2e` writes the mock E2E
  bundle into `frontend/dist-e2e/` with `VITE_CACHE_DIR=node_modules/.vite-e2e`, so CI can
  prebuild it beside `make build` without colliding on `frontend/dist/` or `node_modules/.vite`.
  `E2E_PREBUILT=1 make test-e2e` skips the rebuild only when `frontend/dist-e2e/index.html` is
  present. After the update:
  - If you merged `frontend/biome.json`, `frontend/devtools/gate.mjs`, `.gitignore` or
    `Makefile` by hand, keep `!dist-e2e/**`, `dist-e2e` in `SKIP_DIRS`, `dist-e2e/`,
    `frontend/dist-e2e` in `clean`, and `build-e2e`.
  - If you merged `frontend/vite.config.ts` or `frontend/playwright.config.ts` by hand, keep
    `cacheDir: process.env.VITE_CACHE_DIR ?? "node_modules/.vite"` and the `E2E_PREBUILT` +
    `dist-e2e` wiring.
  - `docs/development.md` is yours, so copy the updated bullet starting "`make build-e2e`
    prebuilds the mock E2E bundle" if you document the tiers.

- **From 0.137.0 the store layer supports external transaction poolers (`DATABASE_POOLING=transaction`).**
  Every scoped transaction sets `app.tenant_id` and `ACTING_GUCS` with `SET LOCAL` and
  `quote_literal` in one Simple Query round trip. `PostgresDatabase.connection()` and `SET_ACTING`
  are gone, replaced by `unscoped(readonly=...)` and `lent()`. `PostgresDatabase` defaults to
  `min_size=0` and `idle_lifetime=60.0`. `roles.py` and `deploy/roles.sql` emit
  `ALTER ROLE ... SET search_path`. `ConnectionBudget.limits` and `ConnectionBudget.per_process`
  now accept `None` (`ServerLimits | None`, `int | None`). After the update:
  - Replace each `database.connection()` call with `database.scoped(...)`, `database.unscoped()`,
    or `async with database.lent() as conn, conn.transaction():`.
  - Remove imports of `SET_ACTING` and `SET_TENANT_AND_ACTING`. Use `local_tenant_and_acting_sql`
    from `app.store.acting`, or `local_setting_sql` and `local_search_path_sql` from
    `app.store.conn`.
  - Add the `pool-test` `Tier` entry for `tests/pooling` in `backend/tests/tiers.py` (which
    Copier excludes on update, while `backend/pyproject.toml` updates `norecursedirs`).
  - Re-run `make roles` if you commit `deploy/roles.sql`, and apply `ALTER ROLE ... SET search_path`
    to existing databases.
  - Handle `None` on `ConnectionBudget.limits` and `ConnectionBudget.per_process` if custom code
    reads `database.budget()`.
  - `docs/backend.md` and `docs/development.md` are yours, so copy the updated bullet starting
    "A unit of work holds one connection" from `docs/backend.md` and the `make pool-test` notes
    from `docs/development.md`.
  - Run `make pool-test` beside `make db-test` after changing `app/store/` or `deploy/`.
  [adr/template/0039](adr/template/0039-transaction-pooling-keeps-sessions-unpinned.md) says why.

- **From 0.138.0 a read retries after the wait the server asks for, and a screen draws an error with
  `Failed`.** The default `retry` in `src/query-client.ts` retries a `429` or `503` that names a
  `Retry-After`, `Held` included, after that wait, up to three times. Each refusal of
  `app/refusal.py` says what happened in plain words, so `openapi.json` and `schema.ts` change.
  `ApiError` in `src/api/client.ts` takes `(message, { status, requestId, retryAfterSeconds,
  said })`, where `said` is the sentence the server declared. `pnpm conformance` refuses
  `error-message-on-a-screen`: the `message` of an error, a failure or a reason in a `.tsx`
  file. After the update:
  - Run `make openapi` and commit the contract artifacts.
  - Pass the object form to each `new ApiError(...)` in your code and tests.
  - Draw each failed read with `<Failed error={query.error} tryAgain={query.refetch} />` from
    `src/components/primitives/failed.tsx`, and each failed write with
    `<Failed error={mutation.error} />`. To move screen by screen, run
    `pnpm -C frontend conformance:record` once, and commit `.conformance-debt.json`.
  - Reword each refusal in `app/errors.py` and each cause in `app/failures.py` that
    `test_every_sentence_a_person_reads_is_written_in_words` names. Say what happened in plain
    words, and give no instruction: `Failed` offers the action.
  - A test that waits on a `429` or `503` with `Retry-After` now sees the read pending through
    its tries. Set `retry: false` on that query in the test to see the failure at once.
  - `docs/frontend.md` is yours, so copy the updated bullets starting "A failure shows its
    `said`" and "A refusal that names a wait holds every request".

- **From 0.139.0 a pooled connection carries no session state, and each block names its
  holder.** The pool sends nothing as a connection goes back: asyncpg's reset is gone. On a
  direct connection, one `set_config` statement sets the tenant and who acts.
  `db.client.connection.wait_time` and `use_time` carry `app.connection.holder`: the route, the
  job, `loop <name>` from `app.loops.rounds`, or `unnamed`. Each direct connection sends
  `application_name` as `<schema> web` or `<schema> worker`. After the update:
  - Pass `check_each_return=True` to each `PostgresDatabase` that your own Postgres tests build.
    `a_postgres_database` in `tests/integration/conftest.py` already does. A unit that leaves
    session state then fails with `SessionStateKept`, which names the state. Move that work to a
    connection of its own, or make it last one transaction (`SET LOCAL`,
    `pg_advisory_xact_lock`).
  - A callback that you give `time_waits` or `time_uses` now takes `(seconds, holder)`.
  - Name each loop by what it does: the name you give `rounds` is what `app.connection.holder`
    says.
  - `docs/backend.md` is yours, so copy the updated bullet starting "A unit of work holds one
    connection".
  [adr/template/0040](adr/template/0040-a-pooled-connection-carries-no-session-state.md) says why.

- **From 0.140.0 each query of a block carries a query comment.** The connection that `lent`,
  `unscoped`, `reading` and `scoped` yield appends `/*application='<name>',route='<holder>'*/` to
  each query, so Cloud SQL Query Insights with `record_application_tags` groups load by holder.
  After the update:
  - A test that compares the exact text of a query that a block sent now sees the comment.
    Compare the start of the text, or strip the comment.
  - Use only the yielded connection inside a block: a query on another connection carries no
    comment.
  - A holder names an HTTP method outside the standard set as `_OTHER`.
- **From 0.141.0 `app/request_units.py` holds the unit of work of each HTTP request, and
  `application_name` is in `app/store/conn.py`.** `UnitPerRequest`, `instrument` and `METHODS`
  moved from `app/units.py`, which no longer imports FastAPI directly. `application_name` moved from
  `app/wiring.py`. After the update:
  - Call `request_units.instrument(app)` where you called `units.instrument(app)`.
  - Import `application_name` from `app.store.conn`.
  - If you listed `app/units.py` over a file-length cap, drop the entry.
- **From 0.142.0 every test holds the mock clock, and a spec changes a mock answer through MSW.**
  `src/mocks/mock-clock.ts` is the only time the mock layer reads or waits on. `tests/setup.ts`
  holds it before each component test, and `pnpm build:e2e` builds an end-to-end bundle that holds
  it. `e2e/mock.ts` changes a mock answer with `worker.use` and moves mock time. `pnpm run seams`,
  which `make lint` runs, refuses each other way. After the update:
  - Move each timer and each read of the time in `src/mocks/` to `mockAfter` and `mockNow`.
  - A spec or a component test that waited for a mock move to end on its own now calls
    `mockTimePasses(ms)` or finishes every move.
  - Replace each `window.fetch` wrapper, each `waitForTimeout` and each `page.route` in a spec that
    is not `*.live.spec.ts` with `mockChanges` or `mockChangesFromTheStart`.
  - If you build the end-to-end bundle by hand, use `pnpm build:e2e`, not `pnpm build:mock`.

- **From 0.143.0 a first draw reads only bounded parts, in one round.** A bounded part is a part
  that answers a page, or whose largest size fits the default limit. `openapi.json` names each largest size as
  `x-largest-size`, and `make openapi` writes the bounded parts to `BOUNDED_PARTS` in
  `src/api/parts.ts`. `tests/slow/first-draw.test.tsx` now also fails a screen that reads in more
  rounds than its budget, or reads a path that is no bounded part. After the update:
  - Run `make openapi`, and commit `openapi.json` and `src/api/parts.ts`.
  - Run `pnpm -C frontend exec vitest run tests/slow/first-draw.test.tsx`. For each screen that
    fails, record what it reads today in `tests/read-budgets.ts`, which is yours: `rounds` when it
    has more than one, and `notBoundedParts` with each path the failure names. Say why in
    `because`. Then make each screen's list shorter, one screen at a time.
  - If you build the app with `FastAPI(...)` outside `assemble`, its `openapi.json` names no
    largest size. Build it with `assemble`.
  [adr/template/0019](adr/template/0019-the-gate-counts-the-reads-of-each-screen-s-first-draw.md)
  says why.

- **From 0.144.0 the browser reports how each screen's first draw went.** `measureFirstDraws` in
  `src/first-draws.ts` measures each navigation, and `POST /client-events` takes a `first_draw`
  event beside the failures. With telemetry on, the web process adds it to
  `app.first_draw.duration`, `app.first_draw.requests`, `app.first_draw.rounds` and
  `app.first_draw.size`, named by `app.screen`. After the update:
  - Run `make openapi`, and commit `openapi.json` and `src/api/schema.ts`.
  - If you merged `src/main.tsx` by hand, take the template's call to `measureFirstDraws`.
  - A test that reads `events[0].error` of a posted batch narrows the event first: a batch may
    now hold a `first_draw`.
  [adr/template/0012](adr/template/0012-traces-and-metrics-leave-over-otlp-to-a-collector-the-deployment-owns.md)
  says why the browser reports through the backend.

- **From 0.145.0 a part can answer `304` to a caller that holds its version.** `GET /tasks`
  declares `conditional(tasks_version)`. `read_versions` holds a version for each tenant and
  source, and a trigger on each table in `VERSIONED_TABLES` sets it to a new random value in
  the writing transaction. `GET /reads` takes `version` beside `part`. `request` in `src/api/client.ts` keeps the
  answer of each versioned part and sends its version. Each `ETag` names `service.version` in
  `OTEL_RESOURCE_ATTRIBUTES`: set it on each deployment with more than one instance. After the update:
  - Run `make schema`, and commit `deploy/schema.sql` and `backend/.schema-baseline.json`. Then
    run `make migrate` on each database: the release step creates `read_versions` and the
    triggers.
  - Give each other `TaskStore` you wrote a `version` method.
  - Run `make openapi`, and commit `openapi.json` and `src/api/schema.ts`.
  - To make one of your own parts conditional, add its table to `VERSIONED_TABLES`, and give
    the route `dependencies=[conditional(version)]` with a version that uses `of_tenant`.
  [adr/template/0042](adr/template/0042-a-part-answers-304-to-a-caller-that-holds-its-version.md)
  says why.

- **From 0.146.0 each part names the sources it reads, and a server event can name sources.**
  `sources(...)` in `app/reads.py` adds `x-source` to a part, and `make openapi` writes `SOURCES`
  to `src/api/parts.ts`. `invalidateSourcesForServerEvent` makes stale each query that read a part
  of a source, whatever its key. After the update:
  - Run `make openapi`, and commit `openapi.json` and `src/api/parts.ts`.
  - Add `NOT_SOURCED_YET: dict[str, str] = {}` to `backend/tests/integration/filled.py`, and
    `"NOT_SOURCED_YET": []` to `backend/.list-debt.json`. Both files are yours, so the update
    writes neither.
  - Run `backend/tests/reads/test_sources.py`. Give each part it names `sources(...)`, or name the
    part in `NOT_SOURCED_YET` with a reason, and in `backend/.list-debt.json`.
  - A stream that keeps a map from tables to query keys can call
    `invalidateSourcesForServerEvent` instead, and drop the map.
  [adr/template/0030](adr/template/0030-server-events-merge-and-share-a-read-budget.md) says why.

- **From 0.147.0 a round of a first draw is a step of cause.** `readsOf` holds each answer until
  the draw is quiet. A read that needs no answer then stays in its round when its component mounts
  within that quiet. A budget's `rounds` is the same on each run. After the update, run
  `tests/slow/first-draw.test.tsx`. Lower each `rounds` it reports as too high. A `reads` can rise:
  a child that found its data in the cache from an answer before now sends a read of its own while
  that answer is held. A read that no handler in `src/mocks/` answers now fails the draw too.
  - With `example_resource: false`, the update deletes `frontend/e2e/mock.spec.ts`, also when you
    edited it. Keep your copy with `git show HEAD:frontend/e2e/mock.spec.ts > frontend/e2e/mock.spec.ts`
    before you commit the update.
  - The first-draw names moved from `app/telemetry.py` to `app/first_draw_meters.py`:
    `SCREEN`, `SCREENS_AT_MOST`, `OTHER_SCREEN` and each `FIRST_DRAW_*`. Import them from there.

- **From 0.147.1 a first draw runs in a tab without focus.** No poll fires inside a counted draw,
  so a screen with a `refetchInterval` counts the same on each run. If you raised a budget for a
  poll tick, lower it. A query with `refetchIntervalInBackground` still polls, and its draw does
  not settle.

- **From 0.148.0 the release step runs each entry once.** `make migrate` skips each key that
  `applied_once` holds. After the update:
  - An entry that repairs what a later state changed, by running again, now runs once. Move that
    work out of `ddl.py`, or key a new entry for it.
  - A backfill entry fills only the rows that exist when it runs. Check that no older build still
    writes a row without the value.
  [adr/template/0043](adr/template/0043-the-release-step-runs-each-entry-once.md) says why.

- **From 0.149.0 a worker deletes each job that ended more than 7 days ago, with its claim.**
  The update writes `backend/app/job_retention.py`, which is yours.
  - Before you deploy, set `RETENTION.keep`, in seconds, longer than the longest time a reader
    needs an ended job. A reader that takes "no job" to mean "never asked" asks again after
    `keep`. After `keep`, `GET /jobs/{id}` answers `404`.
  - The release step builds the index `job_claims_ended_idx`. It holds a write lock on
    `job_claims` while it builds.
  - The first rounds delete the backlog at `page × pages` jobs each `period`, oldest first.
    A job that ended before the update is aged from the time its last attempt became ready, so
    it can go up to that attempt's run time early.
  - A test double of `JobClaims` that `work` runs needs `delete_ended`.
  - A foreign key of yours to `jobs` makes each delete of a job it references fail, and the
    worker stops. Drop it, or give it `ON DELETE CASCADE` or `ON DELETE SET NULL`.
  [adr/template/0027](adr/template/0027-work-that-outlives-its-request-is-a-job-that-a-worker-process-claims.md) says why.

- **From 0.150.0 a part of `GET /reads` that raises answers its own `500` in its group.** The
  other parts answer, and the group answers `200`. The ERROR line `part failed` names the route
  and holds the traceback.
  - If you alert on `5xx` at the edge, also alert on `part failed`. The edge does not count the
    `500` of a part.
  - A test that expects a part that raises to fail its group now gets that part's `500`.
  [adr/template/0029](adr/template/0029-the-reads-that-start-in-one-task-are-one-request.md) says why.

- **From 0.151.0 each wait for a task that a cancel ends has a bound.** `cancelled_within` in
  `app/waits.py` cancels tasks, waits at most a bound, and raises `OutlivedItsCancel` naming
  each task still running. A cancel of the worker from outside now ends within
  `Shutdown.cancel`, and `attempt outlived cancel` or `renewal outlived cancel` names what runs
  on. Before, a handler that caught its cancel held the stop until the process was killed.
  After the update:
  - `tests/waits/test_each_wait_for_every_task_has_a_bound.py` refuses, under `app/`, an
    `asyncio.wait` for every task with no `timeout`, and an `await` of a task after its cancel.
    Wait on a task you cancelled through `cancelled_within`.
  - `MemoryDatabase.drained` raises `JobsStillRunning` when jobs do not end within 30 s, and
    `MemoryDatabase.close` raises `OutlivedItsCancel` for a job that does not end within 5 s of
    its cancel. A test that hung there now fails.
  - A test must not order two concurrent steps with `elapse`. Wait on an event the other step
    sets.

- **From 0.152.0 raw controls, scroll containers, literal geometry, ad-hoc z-index and inline
  presentation styles belong in primitives.** Five rules are new in `devtools/composition.mjs`:
  `control-outside-a-primitive`, `scroll-or-viewport-outside-a-primitive`, `arbitrary-geometry`,
  `z-index-outside-a-primitive` and `inline-presentation-style`. After the update:
  - Run `pnpm -C frontend conformance:record` once, even when `pnpm conformance` passes, and
    commit `frontend/.conformance-debt.json`.
  - Add any custom shell or primitive path to `conformance.primitives` in `frontend/package.json`
    so screens keep using shared layout and control primitives.
  - Take the template's bullets in `AGENTS.md` and `docs/frontend.md`.

- **From 0.154.0 every end-to-end spec runs through the runtime-error fixture.**
  `frontend/e2e/browser.ts` fails teardown on any unapproved `pageerror`, `console.error`, or
  error `ClientEvent`, and `devtools/seams.mjs` refuses direct `test` imports from
  `@playwright/test`. After the update:
  - Update `frontend/e2e/signed-in.ts` to import `test` from `./browser` and re-export
    `allowClientErrors` and `expect`.
  - Migrate existing `frontend/e2e/*.spec.ts` files to `./browser` or `./signed-in`, or list
    pending specs in `DIRECT_PLAYWRIGHT_SPECS` in `frontend/devtools/seams.debt.mjs`.
  - Add `allowClientErrors(page, ...)` to any spec that provokes errors on purpose.
  - Take the new bullet in `docs/frontend.md`.
  [adr/template/0044](adr/template/0044-every-end-to-end-spec-runs-through-the-runtime-error-fixture.md)
  says why.

- **From 0.154.1 a cancelled Postgres connection ends its authentication.**
  The usual `make install` updates asyncpg to 0.32 in `backend/uv.lock`. Commit that lock.
  The pool still opens up to `min_size` connections at startup and can close all idle
  connections. The driver now calls the startup count `init_size`.

- **From 0.154.2 a spec allows a refusal it provokes with `count: "every"`.** How often the app
  asks again after a refusal is timing, so an exact `count` fails on a slow machine. A rule with
  `count: "every"` allows each occurrence and requires none; 0.154.3 removed the check of 0.154.2
  that the error happened at least once, because the same read can travel alone or in a group, and
  only the group hides its console error. Change each `count: n` that a spec gives to a refused
  read. `e2e/browser.spec.ts` and `e2e/client-events.live.spec.ts` no longer assert an event's
  `route`: the router has matched no route at the moment of a very early error.

- **From 0.155.0 `app/models/__init__.py` imports nothing.** Python runs a package `__init__`
  before any module inside it, so a re-export made one import load every shape. This is a major
  change, and it is a minor while the version starts with `0.`. After the update:
  - Replace each `from app.models import X` with an import from the module that defines `X`:
    `from app.models.tasks import Task`. A name that a module of the package defines is the only
    name the package may give.
  - Empty `app/models/__init__.py` of its imports, and take `tests/models/test_layering.py` and
    `tests/models/test_lean_packages.py`. `test_lean_packages.py` fails on each import that is
    left.
  - Run `make lint`: it sorts the new imports.
  [adr/template/0007](adr/template/0007-the-models-are-a-layering-written-down.md) says why.

- **From 0.155.1 a spec waits for a console error before it closes the page.** A page that closes
  while a console message is in flight can lose the message, and has crashed the headless
  browser of the worker. `e2e/browser.spec.ts` shows the wait with `waitForEvent("console")`.

- **From 0.155.4 a failed end-to-end spec attaches its page state.** `e2e/browser.ts` attaches
  `page-state` to each spec that fails: the URL, the focused element, and the scroll position of
  each element that scrolls. The accessibility snapshot in `error-context` holds neither, and a
  flake that a CI rerun hides leaves nothing else. Take `e2e/page-state.ts`. A CI runner that
  prints `error-context` of a failed spec prints `page-state` beside it.

- **From 0.156.0 the complexity check compares each half to an absolute ceiling and reads no
  baseline.** The snapshot drift check failed on the sum of every merge since the snapshot, and
  the merge that crossed the line paid for all of them. This is a major change, and it is a minor
  while the version starts with `0.`. After the update:
  - Delete `backend/.complexity-baseline.json` and `frontend/.complexity-baseline.json`. The
    update does not touch them, and nothing reads them.
  - Delete `tolerance` from `[tool.complexity]` in `backend/pyproject.toml` and from `complexity`
    in `frontend/package.json`. Both scripts refuse the key.
  - Delete the `complexity:baseline` script from `frontend/package.json`, and `--tighten-baseline`
    from its `lint` script. `devtools/lint.py` no longer passes the flag.
  - Set `complexity.origin` in `frontend/package.json` once, to the density you accept as the start
    of the ceiling. The check prints that density when it is missing and the codebase has 200
    functions or more. Copy the `origin` from your old baseline to keep the old ceiling.

- **From 0.156.1 the commit gate counts the memory of its own processes only.** It no longer
  reads the memory cgroup. A cgroup holds other processes too, so a neighbor that freed memory
  made the gate read low, and a neighbor that allocated made it read high. After the update:
  - Take `devtools/watch-memory.pl`. `WATCH_MEMORY_CGROUP_ROOT` and `WATCH_MEMORY_OWN_CGROUPS`
    do nothing now, and the source `cgroup` is gone.
  - If you merged `devtools/gate.sh` by hand, take the template's `report_the_memory`.

- **From 0.157.0 an end-to-end spec is judged after each request it started has an answer.**
  A spec that ends with a request that has no answer fails, and the failure names the request.
  After the update, add `leaveUnanswered(page, ...)` from `e2e/browser.ts` to each spec or helper
  that holds a request on purpose. `make test-e2e` finds them.

- **From 0.158.0 a page clock in an end-to-end spec leaves frames to the browser.** `runFor`
  moves the time that a frame reads, and it does not draw a frame. An update needs no step.

- **From 0.159.0 the floor of `@playwright/test` is 1.65.0.** The Chromium of an earlier release
  crashes during a test run of an app that has a service worker, as the mock mode has. After the
  update:
  - Run `make install` and commit `frontend/pnpm-lock.yaml`.
  - If a CI image or a devcontainer installs browsers at a version it names, set the version that
    the lock holds. An image that keeps the old browser keeps the crash.

- **From 0.160.0 `MemoryDatabase` holds each job until the caller runs it, and three checks
  refuse a test that orders work by time.** A job that started by itself ran beside the test, so
  an assertion saw its writes or not by chance. This is a major change, and it is a minor while
  the version starts with `0.`. After the update:
  - A test that reads what a job wrote now finds it unwritten. Run the job first:
    `await database.drained()`, or `client.portal.call(database.drained)` with a `TestClient`.
  - A test that acts while a job runs, as beside a worker process, hangs or finds the job
    `pending`. Build its substrate with `MemoryDatabase(..., hold_jobs=False)`, and wait for a
    signal of the job.
  - Pass `hold_jobs=False` where your own code serves from `MemoryDatabase`, as `app/wiring.py`
    does. A server that holds its jobs never runs them.
  - `hold_jobs=True` and `database.hold_jobs()` in a test now change nothing on a new substrate.
    Remove them.
  - `test_no_test_takes_a_timeout_for_a_signal` in `tests/test_gate.py` refuses a test that expects
    `subprocess.TimeoutExpired`. Wait for a line that the child process writes, then act.
  - `devtools/seams.mjs` refuses a spec that decides on what the page holds at one instant, such
    as `expect(await rows.count())`. Use an assertion that waits, such as `toHaveCount`,
    `toHaveText` or `toBeEnabled`, or `expect.poll`.
  [adr/template/0027](adr/template/0027-work-that-outlives-its-request-is-a-job-that-a-worker-process-claims.md)
  says why.

- **From 0.161.0 a check fetches nothing.** `devtools/offline.env` cuts the network for the
  commit gate, and the CI workflow reads it for each check after the install. `openapi-typescript` is
  in `frontend/devtools/openapi`, a workspace package in the lockfile. After the update:
  - Run `make install`. Commit `frontend/pnpm-lock.yaml`. When `CI` sets a frozen lockfile,
    CI fails until you do.
  - If `frontend/pnpm-workspace.yaml` has `packages` of your own, keep them and add
    `devtools/openapi`.
  - Run `make db-images` before `make db-test` or `make pool-test` with Docker. Add that step to
    each pipeline that runs a database tier.
  - A step of your own that downloads in the commit gate now fails. Move the download into
    `devtools/install.sh`.
  [adr/template/0045](adr/template/0045-a-check-fetches-nothing.md) says why.

- **From 0.184.0 no clock ends a part of `GET /reads` in a test.** A loaded machine did not answer
  a part within 0.5 s, and a test that expected the answer failed. After the update:
  - A test of yours that waits for the bound of a part to run out now hangs. Call
    `end_this_part_s_bound` from `tests/bounds.py` in the route of that part.
  - Delete each longer part bound that your tests set so that every part answers.
  - If a script of yours serves `app.main:app` to a test suite, serve `tests.served:app`.
  - If you merged `backend/tests/conftest.py` by hand, call `hold_part_bounds()` beside
    `refuse_shortened_bounds()`.
  [adr/template/0048](adr/template/0048-a-test-gives-no-deadline-to-work-that-must-succeed.md)
  says why.

- **From 0.179.0 `tests/test_deadlines.py` refuses a command that sleeps a length before its
  next step,** such as `sleep 2; touch ran`. The sleep gives other work that long to happen. After
  the update, make each such command wait for a file that the other work writes. Where the sleep
  only gives a fault the time to show, so that load cannot fail the test, name the test in
  `backend/devtools/deadlines.py`.
  [adr/template/0048](adr/template/0048-a-test-gives-no-deadline-to-work-that-must-succeed.md)
  says why.
- **From 0.178.0 `MemoryDatabase.drained` has no bound of its own.** It failed a test after 30 s
  while its jobs still ran, on a machine with other work. The hang guard of
  [adr/template/0048](adr/template/0048-a-test-gives-no-deadline-to-work-that-must-succeed.md)
  now covers it. `JobsStillRunning` and `DRAINED_WITHIN_SECONDS` are gone. After the update:
  - Delete each import of those two names.
  - Do not call `drained` under `app/`.
    `tests/waits/test_each_wait_for_every_task_has_a_bound.py` refuses it.
- **From 0.177.0 anyio's pytest plugin is off.** It ran a test with `pytest.mark.anyio` on a
  different loop from its async fixtures. `asyncio_mode = "auto"` already runs each async test.
  This is a major change, and it is a minor while the version starts with `0.`. After the update,
  delete each `pytest.mark.anyio` and each `anyio_backend` fixture. `--strict-markers` also refuses
  a mark that nothing registers: register each one of yours under `markers`.
- **From 0.176.0 an end-to-end spec makes its first `page.clock` call before `page.goto`.** A page
  could not clear a timer that it started before a later call, so the timer fired anyway and a spec
  failed on some runs. A later first call now fails each run, and the failure names the call. After
  the update, move `await page.clock.install()` above the first navigation in each spec that the
  failure names. `make test-e2e` finds them.

- **From 0.172.0 a test refuses an asyncio primitive used on a second event loop.** A lock binds to
  a loop only when a use contends, so a test that drove one store from two loops passed until the
  machine was loaded. `bind_every_primitive()` in `tests/event_loop.py` binds each lock, semaphore,
  event and queue at its first use. This is a major change, and it is a minor while the version
  starts with `0.`. After the update:
  - A test that reads or writes the app's store from the test's loop while a `TestClient` is open
    runs that call on the client's loop: `client.portal.call(...)`.
  - `tests/test_loop_bound_state.py` refuses a module of `app/` that keeps a primitive for the life
    of the process. Make it where the work starts, or keep it in a `weakref.WeakValueDictionary`.
  - If you merged `backend/tests/conftest.py` by hand, call `bind_every_primitive()` beside
    `refuse_blocking_subprocess()`.
- **From 0.183.0 a backstop read is the read that TanStack's interval timer starts.** Before,
  `src/query-client.ts` compared `Date` with the spacing, and stopped a correct poll with
  `CycleStopped` when the clock of its timer was behind. After the update:
  - A `refetch()` with no outside cause fails with `CycleStopped`, also after a whole spacing. If
    a part of yours polls with its own timer, use `refetchInterval`.
  - A test of yours that moves `Date` and calls `refetch()` to act as a poll fails. Fake
    `setInterval` and `clearInterval`, and advance the timers.
  - `src/query-client.ts` calls `timeoutManager.setTimeoutProvider`. If you set your own provider,
    join the two.

- **From 0.170.1 the throwaway test server keeps autovacuum on.** With it off, the catalog rows
  of each dropped table stayed for the whole run, and tests that make tables got slower one after
  another. `devtools/db-test.sh` and `devtools/pool-test.sh` no longer set `autovacuum=off`. After
  the update, remove `autovacuum=off` from each script of your own that starts a test server.

- **From 0.169.0 one hang guard is the only bound on a test, in both halves.** A runner's own
  patience failed work that still moved: 5 s for an assertion, 1 s for `vi.waitFor`, 30 s for a
  browser spec. This is a major change, and it is a minor while the version starts with `0.`.
  After the update:
  - `pnpm run seams` names each bound of a spec or a test of yours. Delete each `timeout`,
    `test.setTimeout` and `test.slow`. Replace `vi.waitFor` with `eventually` from
    `tests/eventually.ts`.
  - A Vitest or Playwright config of your own imports `HANG_GUARD_MS` from `hang-guard.ts` for
    each bound.
  - `tests/test_deadlines.py` names each comparison of yours that bounds a measured time. No list
    names an exception. Assert what happened. For a wait that something else must end, use
    `watched_bounds` and `ran_out_by_itself`. For a time in a window, compare it with a reading
    before the call and one after it.
  - The same check reads the Python and the shell that a string of a test holds, which a child
    process runs: a `timeout=`, `curl --max-time` or `--retry`, a loop that counts its sleeps, and
    `timeout`. Delete each one. Name a string that only a check reads in `devtools/deadlines.py`.
  [adr/template/0048](adr/template/0048-a-test-gives-no-deadline-to-work-that-must-succeed.md)
  says why.

- **From 0.168.0 a test gives no deadline to work that must succeed.** A loaded machine passed
  such a deadline while the work still moved. `timeout` in `backend/pyproject.toml` is the one
  hang guard. This is a major change, and it is a minor while the version starts with `0.`. After
  the update:
  - `tests/test_deadlines.py` names each deadline of a test of yours. Delete it, and wait for
    what the test needs. Name one that must stay in `backend/devtools/deadlines.py`.
  - A test of yours that runs longer than 600 s now fails. Set `--timeout` for that run.
  [adr/template/0048](adr/template/0048-a-test-gives-no-deadline-to-work-that-must-succeed.md)
  says why.

- **From 0.167.0 a test shortens no time constant of the app that bounds a wait.** Before, only a
  `*_WITHIN_SECONDS` or `*_BUDGET_SECONDS` constant was refused. Now each time constant is a bound,
  unless its name says `EVERY` or `PAUSE`.
  [adr/template/0046](adr/template/0046-a-test-ends-a-bound-and-never-shortens-it.md) says why.
  `TICK_SECONDS` and `LOOK_SECONDS` in `app/loop_watch.py` are now `TICK_EVERY_SECONDS` and
  `LOOK_EVERY_SECONDS`. This is a major change, and it is a minor while the version starts with
  `0.`. After the update:
  - A test that shortens a bound fails with `ShortenedBound`. End the one wait with
    `tests/bounds.py`.
  - A constant of yours that is a period or a delay must say `EVERY` or `PAUSE`.

- **From 0.163.0 a component test gets each mock answer late, one at a time.** A mock that answered
  at once let a test pass while its screen still loaded. `tests/answers.ts` now holds each answer,
  and `tests/setup.ts` installs it. This is a major change, and it is a minor while the version
  starts with `0.`. After the update:
  - A test that clicks a control which is still disabled does nothing. Wait for
    `toBeEnabled`, then click.
  - A test that asserts before a read is back reads an old screen. Wait for the state that the
    test needs.
  - A test that renders a part without its router, or without another provider that it needs,
    can now draw that part. Render it with the provider.
  - Your own `setup` file needs the two lines: `answerOneAtATime()` after `server.listen`, and the
    `answersOnTheWay()` assertion after each test.
- **From 0.166.0 a test judges the work of an event loop step, not its CPU time.** A step that
  runs more than `HELD_WORK` calls and loop turns fails. CPU time fails only a gross hold, past
  `HELD_SECONDS`. This is a major change, and it is a minor while the version starts with `0.`.
  After the update:
  - A test that held the loop to prove the limit, with `step_limit.seconds`, now states its own
    limit: call `measure_every_step(StepLimit(...))`, and restore `step_limit` after the test.
  - `StepLimit.workload_seconds`, `StepLimit.on_the_reference_core` and
    `step_limit_on_this_machine` are gone. A project that passes the calibration to pytest-xdist
    workers removes that code.
  - A step that now fails does more than `HELD_WORK` of Python work. Do less of it, run it in
    another process, or, in a test or a fixture, run it in `asyncio.to_thread`.
  - `tests/test_clock_reads.py` refuses each function of yours in `tests/` that reads a clock. Where
    the read decides a verdict, count calls, rows or bytes, or wait for an event. Name each other
    one, with its reason, in `devtools/clock_reads.py`.
  - `pnpm run seams` refuses `performance.now`, `process.hrtime` and `process.cpuUsage` in your
    `tests/` and `e2e/`. Name a file whose read decides no verdict in
    `devtools/clock-reads.mjs`.
  - A test of yours that reads the stack of a running thread runs inside `uncounted()`, in
    `tests/event_loop.py`.
  - In `CONTEXT.md`, take the entries "Step work" and "Gross hold".

- **From 0.165.1 a gate test reads a clock that the test moves.** A commit gate test failed on a
  loaded machine, because its verdict followed the real clock or a fixed wait. After the update, a
  test of your own that calls `a_clone_with_a_gate` follows two rules:
  - The gate reads the time from `gate_clock(clone)`. Write seconds to that file. A `sleep` in the
    recipe moves no time. `a_clock_the_test_moves` is gone.
  - A recipe that must hold something until another process sees it waits for a signal from that
    process.

- **From 0.182.0 an end-to-end spec reads a set of elements only after it draws.** `count()`,
  `all()`, `allInnerTexts()`, `allTextContents()` and `evaluateAll()` wait for no element, so a
  spec that read a menu before it opened read nothing. After the update, `pnpm run seams` names
  each such read in your `e2e/`. Assert the set with `toHaveText` or `toHaveCount`, or read
  `(await onceDrawn(set))` from `e2e/browser.ts`.

**If you deleted an entry from `ddl.py`, read this before updating.** Deleting one used to be
silent. It is not any more: every database that applied that entry reports a key your build no
longer carries. The `serving` log line names the key, and `make schema` refuses to forget it.
Either put the entry back, or, if you are certain no database ever ran it, delete its row from
`applied_once` and its line from `backend/.schema-baseline.json` in the same commit.
Deleting the demo `tasks` entries after migrating a database with them is the usual way into
this. [docs/schema.md](schema.md) says what the baseline is and why it refuses.

If you never intend to take template updates, delete `.copier-answers.yml` and the question
stops arising. That is a legitimate choice; making it deliberately is the point.
