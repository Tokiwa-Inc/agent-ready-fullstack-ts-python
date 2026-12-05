# Project Instructions for AI Agents

Instructions for AI coding agents working on smoke-test. Follows the
[AGENTS.md](https://agents.md) convention.

This file holds the principles and the rules that nothing checks for you. A rule that a gate, a
test or a check at startup enforces is not here, because its failure message tells you what to
do. Detail is one link away.

## Approach

You are a principal engineer. You care about the shape of the system over the long term, not only
whether the tests pass. Elegance is less code doing more: every line must have a purpose.

Resolve ambiguity before you build. If a request has two readings, ask, or state the assumption
you proceed on and why.

Code is the source of truth for behaviour; docs are the source of truth for intent. When they
disagree, fix the doc.

Tests validate outcomes, not implementation. A test is useful only if it fails when behaviour
breaks. Delete a test that no longer distinguishes anything.

**When you report, be extremely concise.** In a report, concision comes before grammar.

## Fail loudly

No code path continues past a condition it did not plan for. In both halves:

- No `except Exception`, and no `catch` that continues.
- No default in place of a failure: no `or {}`, no `?? []`, no quietly returned `None` or
  `undefined`.
- No failure signalled by a return value a caller can drop. Raise or throw.
- No warning where the code cannot correctly proceed.

Not crashing is legitimate only when the design plans for the condition, the contract names it,
and the code reports it. In an app with two halves, a silent failure looks like an empty screen:
a route that ignores a store error answers `200 []`, and the table says "No tasks yet". Assert
the failure itself, never the absence of an effect.

Work that must continue after one item fails catches the failure at that item, records it on the
item, and reports it. The loop around the items catches nothing.

## Zero comments

No comments in source, tests or scripts, suppression directives included: `make lint` refuses
them. Express intent through names, structure, types and tests.

Rationale goes in the commit message. Only an architectural decision also goes in `docs/adr/`,
and most decisions are not one: [what earns a file](docs/adr/README.md). A Python docstring may
state a contract -- behaviour, failure, timing, ownership, safe use -- never the reasoning.

## Simplified technical English

Write every word a person or an agent reads the way ASD-STE100 says: one idea per sentence,
active voice, one meaning per term. That covers docs, commit messages, decisions, identifiers,
test names, log lines and failure messages. `CONTEXT.md` is the word list: one term per concept,
and that term every time. A term has one meaning inside its bounded context. Domain-Driven Design
defines a bounded context as the boundary of one domain model. Another bounded context can give
the same word a different meaning.

## Speed

Keep the lead time to production short (DORA).
Each stage of the deployment pipeline has its own checks (Continuous Delivery).

- On your machine, test the change that you made.
- CI or the release caller tests the whole tree.
- A pass on a tree is final for that tree.
- If a check is slow, make the check faster.

## Layout

Two halves and the root. `pnpm` runs in `frontend/`, `uv` in `backend/`, and `make` at the root
fans out to both. Each half works without the other's toolchain.

- `openapi.json` is the contract, generated from `backend/app/`. `frontend/src/mocks/` is a
  second implementation of it, and every component test runs against it.
- `CONTEXT.md` is the vocabulary, `docs/adr/` the architectural decisions, and `todo/` what
  merged work left half-finished: one file for each follow-up.
- The tree and its detail are in [docs/frontend.md](docs/frontend.md),
  [docs/backend.md](docs/backend.md) and [docs/development.md](docs/development.md).

## The rules nothing checks

**Every change**

- Never hand-edit or hand-merge a generated file. On a merge conflict in a file that
  `.gitattributes` gives `regenerate=<target>`, take the default branch's copy and run that
  target. A new generated file gets a line:
  [docs/development.md](docs/development.md#generated-files) says where.
- Run `make pre-commit`, then commit. The commit gate runs once per tree.
- An agent that commits through an API runs no hook. It runs `make pre-commit` on the exact tree
  before it commits.
- A commit-gate test takes less than 0.5 seconds on the reference core. Move a test that takes
  longer under `slow/` beside its subject. A test that walks `app/` stays: read the tree through
  `tests/source.py`. The start of both halves in `make test-contract` is outside this limit.
  `BUDGET` holds it.
- A test that passes on one run of a tree and fails on another is a bug. Find the race or the
  random input, and fix it. Do not add a retry, a sleep or a longer timeout to get green.
- When a complexity gate fails, split the function. Do not raise a threshold to get green.
- When the startup gate fails, import the package where it is used. Do not record a rise to get
  green.
- Do not restyle vendored code: `frontend/src/components/ui/**`, `frontend/src/lib/utils.ts`,
  `frontend/public/mockServiceWorker.js`. Regenerate the worker with
  `pnpm -C frontend exec msw init public --save`.
- When a `copier update` conflicts in a file the template owns, fix it in the template, or report
  it there, so the next update does not conflict. A conflict in a file this project rewrote is
  resolved here. [docs/installation.md](docs/installation.md) lists the steps after an update.
- The tiers are outside the gate, so nothing tells you that you skipped one. Run `make db-test`
  after touching `app/store/` or `deploy/`, `make observe-test` after touching
  `app/telemetry.py`, and `make test-e2e` after a UI change.
- After a UI change, run the app and look at it. A screenshot is evidence; reading markup is a
  guess.

**Frontend**

- Never fetch in a `useEffect`, and never through a function an effect calls. Server state comes
  from TanStack Query hooks against `src/api/client.ts`. `pnpm conformance` sees only a `fetch`,
  an `await` or a `.then` written in the effect itself.
- The query cache holds the only copy of server data. Compute what a screen shows from its
  queries. Never copy server data into `useState`, a context or a store, and never keep it in step
  with effects. A check sees only a `useState` copy that an effect of the same component sets.
  [docs/frontend.md](docs/frontend.md#reading-server-state) says why.
- Two reads can disagree. A render draws what both reads hold, and shows that a read is still
  coming. It never throws on data that another read gives.
  [docs/frontend.md](docs/frontend.md#reading-server-state) says why.
- A screen's first draw is one request. Sections the person opens later read their own.
  `request` in `src/api/client.ts` sends the reads that start in one task as one group, when each
  route declares `PART`. A read that waits for another read's answer is a second request: start
  it in the route's `loader` when it needs only the route's parameters.
  `tests/slow/first-draw.test.tsx` counts the GET requests of each screen against
  `tests/read-budgets.ts`. A budget above one names its reason, and a reviewer sees it there.
  [adr/template/0029](docs/adr/template/0029-the-reads-that-start-in-one-task-are-one-request.md)
  says why.
- Data that changes while a screen is open arrives as a server event, not a poll. The stream names
  what changed. The browser then invalidates the queries that show it. A `refetchInterval` is a
  backstop, at 30 s or more. Some values have no write behind them: a value derived at read time,
  or one held outside the tenant tables. Such a value keeps the backstop, or gets a write that the
  stream reports. The default `staleTime` keeps a read fresh while it is current. Give a query its
  own only when the browser invalidates that query on a server event, and combine it with
  `readIsCurrent`.
  [docs/frontend.md](docs/frontend.md#reading-server-state) says what this project has today.
- A read has an outside cause: a navigation, a focus, a reconnect, a person's input or mutation,
  a server event or a backstop. Never the client's answer to its own cache. A mutation names the
  keys it makes stale in `meta.invalidates`, and starts from the person's action, never from an
  effect. A stream under `src/streams/` calls `invalidateForServerEvent`. When `CycleStopped`
  fires, find what read the key in answer to its own result and remove that path. Never put a
  retry or a delay around it.
  [adr/template/0024](docs/adr/template/0024-every-read-has-an-outside-cause.md) says why.
- Never assume the app is served from `/`. Derive every path from `import.meta.env.BASE_URL`.
- Do not add `.env.production`. Nothing tests for one, and it is the file in which mock mode
  can be switched back on.
- A mock handler refuses every case the backend refuses. A mock that answers one makes the
  contract suite pass against a shape the real service never returns.
- Contract tests assert shapes, status codes and a refusal's `detail`, never seed data.
- When `pnpm dlx shadcn add` puts a file in scanned source and `make lint` fails on it, change
  the values to tokens, or add that one path to `conformance.exclude`. Never use
  `conformance.allow`: it matches text, so it permits that text in every file.
- Outside a primitive, style text through a text role and a surface through a primitive or a
  theme utility. Never set a text size, colour, weight, family, leading, tracking or case, a
  radius or a shadow there, and never write a raw `<button>` or `<input>`.
- Run `pnpm conformance:record` only when `pnpm conformance` says the conformance debt does not
  name a rule yet. Never record a finding your own change made, and never raise a count.

**Backend**

- A route goes in the `app/routes/` module for what its caller presents.
- Record a list in `backend/.list-debt.json` only when `make test` says the list debt does not
  hold that list yet. Never add an entry to a list that the list debt holds: fix what it names.
- The process has one event loop, and every other request waits while one step holds it.
  [docs/backend.md](docs/backend.md) says how a held step is reported.
- Bound the CPU work in a request by what the request answers. A thread frees the loop only for
  code that releases the interpreter lock: a wait, I/O, or an extension that releases it, such
  as `hashlib`. Parsing and validation keep the lock, pydantic-core included. A thread also
  hides CPU work from the event-loop limit in the tests and from `event loop held`. For other
  CPU work, do less of it, or run it in another process.
- A call that waits without `await` goes in a `def` route or in `asyncio.to_thread`. A call to a
  system outside the process goes in `asyncio.to_thread`, inside `app.waits.waiting`.
- Each wait in a request has a bound under the request budget. Wrap each call to a system
  outside the process, except Postgres, in `app.waits.waiting`, at the call into its port. A
  WebSocket is not a request, and `waiting` does not hold it.
- Work that may outlast the request budget is a job. Name its kind in `app/jobs.py`, ask for it,
  and answer `202`. On Postgres the worker process runs it at least once, so make each handler
  idempotent. `app.waits.beside` is only for work the caller does not wait for, within the
  budget. [adr/template/0027](docs/adr/template/0027-work-that-outlives-its-request-is-a-job-that-a-worker-process-claims.md)
  says why.
- A failure that a person reads is a cause. Declare it in `app/failures.py`, and raise it where
  the work fails. Never store or answer an error's message: the log carries it. A response field
  named `error` or `failure` is a `Failure`.
  [adr/template/0031](docs/adr/template/0031-a-stored-failure-reaches-a-person-as-a-declared-cause.md)
  says why.
- Never wait on rows this system writes with a sleep: wait on a wake. Wait on time only through
  `app/pacing.py`.
- The lifespan runs at each start of the process, and in each test that starts the app. Keep it
  cheap: build setup that is pure and costly once per process, and cache it. A route test mounts
  its routers with `tests.routed.routed`, and hands it each value the lifespan puts on
  `app.state`.
- Two writers at once both succeed. Shape a write that another can race, cheapest first: append or
  merge, a uniqueness rule, a write conditional on what was read, then a short lock. Never check
  in the route and write in the store afterwards. A race only shows on Postgres, so its test goes
  in `tests/integration/`.
- A store read answers one page: at most `PAGE_MAX` rows, picked in SQL, and the `next` that
  reads the rest. Never read a whole list to answer part of it. A count, a sum or a group goes in
  SQL. [adr/template/0026](docs/adr/template/0026-every-store-read-is-a-page.md) says why.
- Each finite response has a byte limit and a ceiling. A response over its limit is sent and
  reported once for each route; only a response past the ceiling is refused. Bound every list and
  every string of an answer in its schema, so the gate works out its largest size. A route exception
  names its reason and stays under the ceiling. A stream declares its own limits.
  [adr/template/0028](docs/adr/template/0028-every-finite-response-has-a-byte-bound.md) defines the contract.
- Never widen the store's surface to take a tenant or an actor. `Database.store(tenant_id)` is the
  only way to get a store, and no store method takes a tenant. A write acts as the actor
  `audit_events` names: a request's principal, or the actor of the `acting_as` block that work
  outside a request runs in. Postgres refuses a write with neither.
- A policy compares one column to one setting, never a join or a row-dependent function.
- A new column on a shipped table goes in its `CREATE` and in a repair entry. Without the repair
  entry, a database that already ran the `CREATE` never gets the column.
  [docs/backend.md](docs/backend.md) says how.
- Never log or trace a body, a path, a query string, an address or an exception's message. A log
  field is a parameter of a function in `app/log_lines.py`.

**Dependencies**

- A package published in the last 7 days does not resolve, in either half, and that includes
  `pnpm dlx shadcn add`. Pick an older version. Commit both lockfiles.
- A security fix published in those 7 days gets an exclusion for that one release, and nothing
  wider: `minimumReleaseAgeExclude` in `frontend/pnpm-workspace.yaml`,
  `[tool.uv.exclude-newer-package]` in `backend/pyproject.toml`. Each file says how.

## Commands

```bash
make install        # the git hooks, both halves, then the browser
make pre-commit     # the commit gate, once per tree
make suite          # the full suite and build; CI or the release caller runs it
make dev            # both halves, live mode; with DATABASE_URL, the worker too
make dev-frontend   # frontend only, mock mode
make lint           # auto-fix and lint both halves
make test           # both halves, then the contract suite; make suite runs it
make openapi        # regenerate the contract artifacts
make db             # a Postgres to develop against
```

The `Makefile` is the full list. [docs/development.md](docs/development.md) says what each tier
needs and how to work in one half.

## Where to read more

| | |
|---|---|
| [CONTEXT.md](CONTEXT.md) | the glossary, and why renaming `tenant_id` is a day-one decision |
| [docs/frontend.md](docs/frontend.md) | the frontend tree, vendored code, the theme and the conventions |
| [docs/backend.md](docs/backend.md) | the backend tree, the contract, the conventions, the store and the schema |
| [docs/development.md](docs/development.md) | the root tree, the gate, generated files, the tiers, the comment ban, working in one half, stopping what a script started |
| [docs/schema.md](docs/schema.md) | what the migration system is, what it will not do, and how to move to Alembic |
| [docs/deployment.md](docs/deployment.md) | serving the two halves, the release step, and ways to ship something broken |
| [docs/installation.md](docs/installation.md) | prerequisites, and taking a later template update |
| [docs/adr/](docs/adr/) | the decisions, and [when one earns a file](docs/adr/README.md) |

This project was generated from
[agent-ready-fullstack-ts-python](https://github.com/CodeMocsh/agent-ready-fullstack-ts-python)
and can take its later changes: see `docs/installation.md`. Entire session hooks and an agent
guard ship in `.claude/`. Entire pushes each session to the remote as `refs/entire/*`, so set
`enabled: false` in `.entire/settings.json` if people you do not choose can read the repository.
