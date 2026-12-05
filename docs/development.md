# Development

[AGENTS.md](../AGENTS.md) holds the rules nothing checks. This is the root of the tree, the gate,
generated files, follow-ups, the tiers, the comment ban, how to work in one half, and how a script
stops what it started. [frontend.md](frontend.md) and [backend.md](backend.md) hold the two halves.

## The two halves

Each half installs, lints, tests and builds without the other's toolchain: `pnpm` runs in
`frontend/`, `uv` in `backend/`, and `make` at the root fans out to both. There is no root
`package.json`, and `pnpm install` at the root is meant to fail.

```
openapi.json          the contract -- generated from the backend, committed
Makefile              the interface across both halves
CONTEXT.md            the vocabulary
docs/adr/             architectural decisions, as its README defines them;
                      template/ holds the ones that came with the template
todo/                 follow-ups -- one file for each, and no index
frontend/             everything pnpm touches
backend/              everything uv touches
deploy/               schema.sql and roles.sql -- generated from app/store/
```

- **The `Makefile` exports what `docker compose` reads.** Compose reads `DB_PORT`,
  `APP_DB_PASSWORD` and the others from its environment, and a make variable is not in it. Do not
  put `VAR=value` in front of the recipe line instead: a password that holds a quote or a space
  breaks the command. The `DATABASE_URL` that `make db` prints does not percent-encode the
  password.
- **`make dev` with a `DATABASE_URL` starts three processes:** the backend, the worker
  (`python -m app.worker`) and the frontend. Ctrl-C stops each. Without a `DATABASE_URL` it
  starts no worker, because the in-memory substrate runs each job in the backend. A job asked for
  on Postgres stays `pending` while no worker runs.
- **The `Makefile` sets `UV_EXCLUDE_NEWER` as well as `backend/pyproject.toml`.** `uvx` runs
  outside the project and does not read the pyproject.
- **`make install` fetches what the gate and the browser tiers need.** It arms the hooks first,
  so a lost network costs a download and never leaves the clone without its gate. Then it runs
  `devtools/install.sh`, which installs both halves and fetches gitleaks, the pinned
  openapi-typescript and Chromium. CI runs the same script. The gate
  needs gitleaks and openapi-typescript. Without them, the first commit needs the network, and
  fails without one on a check that is not about the network. Both browser tiers need Chromium.
  Neither tier fetches it, so `make test-e2e` runs in a sandbox with no network. The cost is a
  browser download on the first `make install` and after each change to the Playwright version,
  even for a developer who never runs a browser tier. Run `make install` again after `make upgrade`, or the browser tiers find
  no browser. `E2E_BROWSERS` in the `Makefile` names the browsers it fetches. A project that runs
  the browser tiers on more than Chromium widens it there, and names each in the `projects` of
  `frontend/playwright.config.ts`.

## The gate

- **The hook runs `make gate-commit` through `make pre-commit`.** It checks secrets, lint,
  types and contract artifacts. It runs backend tests outside `tests/started/`, the frontend
  Node and smoke projects, and the live contract suite. Both halves exclude directories named
  `slow` at any depth.
  It names the checks that `make suite` adds. CI or the release caller runs them, not you.
- **`make suite` runs all default tests and builds the frontend.** It includes the started
  app, slow tests, every frontend test and the live contract suite. It does not select the opt-in tiers below.
  The GitHub workflow runs it on pull requests and pushes.
- **Every committer runs the commit gate.** The hook runs only where a committer installed it. A
  commit through an API, a web editor or `--no-verify` runs no hook. A coding agent that commits
  through an API runs `make pre-commit` on the exact tree before it commits.
- **Something other than the committer checks a change before it merges.** That check need not
  run the commit gate again. It runs what the commit gate leaves out. The GitHub
  workflow runs `make suite` on each pull request.
- **`make pre-commit` records one pass per tree.** A matching pass returns before the project lock.
  After locking, a waiter reads the tree and pass again. It reuses a matching pass.
  The record certifies only the commit gate. It does not certify the full suite.
  [adr/template/0014](adr/template/0014-the-gate-runs-once-per-tree-and-one-at-a-time.md) defines
  the execution stages and the lock.
- **Test requirements decide selection.** `frontend/vitest.config.ts` keeps Node tests separate
  from DOM setup. Its smoke project keeps fast API, component and first-draw checks in the
  commit gate. All other frontend test files enter the DOM project. New backend tests enter the
  default run unless an explicit tier excludes them. A test that starts the app belongs under
  `tests/started/`. Timing reports identify costly tests; timing never silently deselects one.
- **Keep expensive tests beside their subject, under `slow/`.** For example, a costly route
  test belongs in `backend/tests/routes/slow/`. An expensive component test belongs in
  `frontend/tests/components/slow/`. Create that directory only when it has a test. Do not
  create a `fast/` directory. Ordinary tests keep their current selection. Moving a Node test
  under `slow/` keeps its Node environment. Moving a DOM test keeps its DOM environment.
  Preserve fixture scope and imports when moving a test. Add `__init__.py` to a new Python
  test package. Do not add `slow` to `norecursedirs` or a full-run exclusion.
- **A commit-gate test takes less than 0.5 seconds on the clock, on the reference core.** Its
  setup counts. A test that takes longer moves under `slow/`, unless it walks `app/`. This rule
  keeps the commit gate fast enough for every committer, a coding agent in a small sandbox
  included. To find the limit
  on this machine, divide 0.5 by the number that `uv run python devtools/reference_core.py`
  prints in `backend/`. `pytest --durations=0` and `vitest run --reporter=json` give the time of
  each test. No test holds this rule. It does not cover the start of both halves in
  `make test-contract`. `BUDGET` holds that.
- **A test that walks `app/` stays in the commit gate.** It reads `app/` through
  `tests/source.py`, which parses every module once per process. Then each further test costs
  only its own walk. A test under `slow/` runs only in the full suite, not in the commit gate.
  `tests/test_source.py` refuses each `rglob` call and each import of `tests.source` under
  `slow/`.
- **Measure before moving a test.** Optimize unnecessary setup first. Use repeated runs with
  the same dependencies to compare CPU and elapsed time. A measured duration never moves a test
  by itself. A person moves it.
- **`BUDGET` in `devtools/gate.sh` limits the whole commit gate, in seconds on the clock.** Many
  fast tests can still take too long together. The clock starts after the lock. `BUDGET` is sized
  for the smallest machine that commits, such as a cloud sandbox with two vCPUs. Set it from
  three runs there, each on a new tree, with a third more as margin. A laptop usually finishes
  inside it.
- **Tools never size themselves to the machine.** The gate reads the CPUs once and gives each
  tool its share.
- **The gate's peak memory has a budget, as its time does.** Raise it only in a commit that says
  what grew and why.
- **A release caller must bind the result to its source revision.** Install from lockfiles,
  provide a Git checkout for repository checks, and stop promotion on a failed or missing result.
  Select additional tiers for the deployment's requirements. Assign an owner for failures.
  A post-merge check can block deployment but cannot keep a broken change out of `main`.
- **`devtools/gate.sh` unsets git's local environment first.** git runs the hook with `GIT_DIR`
  and `GIT_INDEX_FILE` set to this repository. A test that runs `git init` in a temporary
  directory then reinitialises this repository instead. Keep the `unset`.
- **`make hooks` writes a shim, and does not set `core.hooksPath`.** It writes one shim per file
  in `.githooks/` into git's hooks directory, so the hook body stays under version control. Every
  worktree shares `core.hooksPath`, and the key turns off the hooks that other tools installed.
  `make hooks` moves a hook that was there first to `<name>.local`, then `<name>.local.2`, and
  the shim runs each one before this project's hook. It finds every slot already taken before it
  moves one, so a new hook never replaces a chained one. It refuses a `core.hooksPath` that
  points anywhere else, and compares the two paths after it resolves them: macOS reaches `/var`
  as `/private/var`.
- **`make secrets` is in the gate.** gitleaks reads the tree the gate certifies. Remove a finding
  and rotate the secret. When it is no secret at all, put its fingerprint in `.gitleaksignore`.
- **No test skips itself.** A test that needs a daemon or a browser goes in a tier declared in
  `backend/tests/tiers.py`. Everything else mirrors the source it covers. A skip exits 0 and
  looks like a pass, so `test_gate.py` fails on one.
- **A complexity threshold is a reviewable decision.** Raising one, or recording a baseline
  upward, is not the way to green. `make lint` lowers a stale baseline for you, and records again
  one that the codebase moved by changing size rather than shape; either change belongs in your
  commit.
- **Nothing raises a conformance debt count.** `frontend/.conformance-debt.json` counts, for
  each file and rule, the findings the project had when it recorded the rule. A file may keep
  that many and no more. A new file starts with none. `make lint` lowers a count the tree no
  longer needs. Fix the code. Do not raise a count.
- **Record conformance debt only for a rule that is new to it.** An update or a new project rule
  can bring a rule the debt does not name yet. Then run `pnpm conformance:record` once, by name,
  and commit what it writes. Never record a finding your own change made: fix the code.
- **Nothing raises the list debt.** `backend/.list-debt.json` holds what each list in
  `app/failures.py` and `tests/integration/filled.py` named when the project recorded the list.
  A list may name no more. `make test` fails on an entry that the file does not hold. It also
  fails on an entry that the file holds and the list no longer names. Then remove the entry from
  the file in the same commit. An update can bring a list that the file does not hold yet. Record
  that list once: `make test` prints what to write.
- **So is a startup baseline.** `make lint` fails when the startup count rises past what
  `backend/.startup-baseline.json` allows, and names the packages that grew.
  [deployment.md](deployment.md#a-cold-start) says why the count costs, and how to record a
  rise.

## Generated files

`.gitattributes` names each committed file that a `make` target writes, and that target:
`regenerate=<target>`. A generated file is one that its target writes from the tree alone. It
also carries `linguist-generated`, so GitHub folds its diff. The schema baseline and the
conformance debt do not: a reviewer reads each change to them.

- **Resolve a conflict in one by its target, never by hand.** Take the default branch's copy of
  each conflicted file. When you merge the default branch into yours, that copy is
  `git checkout --theirs -- <file>`. Run `make <target>` once for each target, then the gate.
  The default branch's schema baseline lacks each entry that only your branch recorded, and
  `make schema` adds it. The default branch's conformance debt can owe a finding that your branch
  fixed, and `make conformance-debt` lowers that count. When the gate then fails, the targets
  cannot resolve this conflict. Either the source conflicts too, or your branch raised the debt.
  Merge that change by hand.
- **A file with no `regenerate=` has no mechanical resolution.** Merge it by hand.
- **The default branch's attributes decide.** A tool that resolves conflicts must read them from
  the default branch's tree: `git check-attr --source=<default branch> regenerate -- <file>`.
  Then a branch cannot add a line that resolves its own conflict.
- **A new generated file gets a line.** The root `.gitattributes` belongs to the template, and
  your line there can conflict on a later `copier update`. Put it in a `.gitattributes` in the
  file's own directory, such as `backend/app/generated/.gitattributes`. git reads each one, with
  paths relative to its directory. `make openapi-check` compares each file that carries
  `regenerate=openapi`.

## Follow-ups

`todo/` holds what merged work left half-finished. Each follow-up is one file,
`todo/<what-is-left>.md`. The file name is the title in lower case, with hyphens between the
words. A decision record's file name is made the same way, after its number. The file holds
`# <the title>` and then the body.

- **There is no index, no order and no number.** Two branches that each add a follow-up add two
  files, and git merges them without a conflict. A shared list or an index file puts each
  branch's edit on the same lines again. A number makes two branches take the same number,
  and one of them must renumber.
- **The change that finishes a follow-up deletes its file.** git holds the text.
- **The template ships no file in `todo/`.** So `copier update` never conflicts there. A
  `README.md` in `todo/` is the project's own, and it is not a follow-up.

## The tiers

`make test-e2e`, `make test-e2e-live`, `make db-test` and `make observe-test` are deliberately
outside the gate. Each needs something fetched or started first, and people skip a gate that
needs a browser or a daemon.

`ci.yml` runs `db-test` in a job of its own after a push. Nothing runs the others, so nothing
tells you that you did not run them: `test-e2e` after a UI change, `observe-test` after touching
`app/telemetry.py`. Run `db-test` yourself after touching `app/store/` or `deploy/` too, because
a failure after a push reaches you late.

- **`make test-contract-db` runs the contract suite on Postgres, as `app_app`.** A superuser
  bypasses row-level security, so a run on the superuser's connection passes against a database
  with no policy in force. Keep the application role.
- **`make db-test` uses `TEST_DATABASE_URL` when it is set**, and starts no server.
- **Without a running Docker, `make db-test` starts a server from `initdb` and `pg_ctl`.** It
  finds them on `PATH`, or in the folder that `pg_config --bindir` names, because Debian keeps
  them off `PATH`. The server runs the Postgres version you installed, not the one in
  `DB_TEST_IMAGE`, and the first line `make db-test` prints names that version. It listens only
  on a Unix socket in a folder under `/tmp`, not under `$TMPDIR`, because `$TMPDIR` can be long
  and a socket path longer than about 100 bytes fails.
- **Each tier's container takes an ephemeral port and a name that holds the shell's PID.** With a
  fixed port or name, two checkouts that run a tier at once fail, or one deletes the other's
  database.
- **The `Makefile` runs its recipes in bash.** dash runs an `EXIT INT TERM` trap only after the
  foreground command returns. On Ctrl-C it never returns, and the container leaks.

## The comment ban

`make lint` fails on any comment token under `frontend/{src,tests,e2e,devtools}`, and on any
comment in a Python file, shell script, Perl script, `Makefile` or `.githooks/` hook that git
sees anywhere in the project. `frontend/devtools/comments.mjs` and `backend/devtools/comments.py`
are the two gates. A script's heredoc body is data, and the gate does not read it. A script that
ends inside a quote or a heredoc is refused, because the gate cannot tell where its comments are.

- **Suppressions are refused too:** `biome-ignore`, `@ts-expect-error`, `@ts-ignore`, `# noqa`,
  `# type: ignore`. A suppression is a threshold decision taken silently, where the check fails.
  Make it a fix in the code, or a reviewable line in `biome.json`, `tsconfig.json` or
  `pyproject.toml`. ruff's `BLE` refuses `except Exception`, and the one place a blind catch is
  right carries a line under `per-file-ignores`.
- **Shebangs and TypeScript `///` directives are not comments.** They are executable
  directives, and neither gate reads them.
- **A Python docstring is not a comment.** It is a string bound to the symbol, reachable through
  `help()`. A module, class or function may carry one. `/** */` is a comment token, JSDoc
  included.
- **Config files may carry comments** where the format offers no other way to explain a rule.
  That includes `frontend/*.config.ts`. Vendored and generated code is out of scope entirely.

## Working in one half

The commands in `AGENTS.md` cover the common cases, and the `Makefile` is the full list: the
tiers, the migration targets and the per-half variants. `make observe` starts Grafana, Tempo and
Prometheus and prints the `OTEL_*` variables to export.

`BACKEND_PORT`, `FRONTEND_PORT` and `PREVIEW_PORT` move every server, so a second checkout can run
at the same time. `make test-contract` takes two free ports unless you set them. The gate runner
unsets them, so the gate does not fail while another checkout serves on 8000 or 5173.

Each half also works with its own tools: `pnpm -C frontend test:watch`,
`pnpm -C frontend add some-package`, `cd backend && uv run pytest -q tests/routes/`,
`cd backend && uv add some-package`.

## Stopping what a script started

`devtools/dev.sh` and `devtools/contract-test.sh` start servers and must stop them. Each rule
below fails only later, as a server that holds its port.

- **Stop a process group, not a pid.** `uv run` and `pnpm` exec a launcher that starts the server
  as a child. A kill of the launcher's pid leaves the server running. `own_group` makes the group
  with `os.setsid()`, because dash turns `set -m` off when no terminal is attached. `setsid`
  refuses with `EPERM` in a process that already leads its group. The assertion after the
  `except` is what keeps that refusal from hiding an ungrouped process.
- **Write `kill -TERM "-$pid"`, never `kill -TERM -- "-$pid"`.** dash's `kill` refuses `--` and
  sends nothing. bash, which is `/bin/sh` on macOS, accepts it, so the leak shows only on Linux.
  Never add a single-pid kill after the group kill: it hides both failures.
- **Send `TERM`, wait a second, then send `KILL`.** uvicorn's `--reload` supervisor does not
  always exit after its worker, and `uv run` waits for it.
- **Give every health probe `--max-time`.** A server that listens and never replies holds an
  unbounded `curl` past the deadline. An app that fails to import does this under `--reload`.
- **`dev.sh` runs vite in the foreground, without `exec`.** `exec` discards the cleanup trap, and
  the backend keeps its port after vite exits. `set -m` gives vite the terminal, so its keyboard
  shortcuts work.
- **`contract-test.sh` takes both ports in one process.** Two separate requests can return the
  same port, and the gate then fails at random.
- **The live contract suite serves and asks on `127.0.0.1`, never on `localhost`.** That
  covers vite, its proxy to the backend and the suite's requests. Where `/etc/hosts` gives
  `localhost` both `::1` and `127.0.0.1`, vite listens on `::1` alone. Node's `fetch` connects to
  `127.0.0.1`, and every contract test fails with `ECONNREFUSED`. The health probe uses `curl`,
  which tries `::1`, so the probe passes and the suite then fails. A Docker container on its
  default network has that `/etc/hosts`.
- **The gate runner unsets `DATABASE_URL`, `CONTRACT_BASE_URL`, `BACKEND_PORT` and
  `FRONTEND_PORT`.** With `DATABASE_URL` set, the live contract suite runs on that database and
  deletes its tasks. With `CONTRACT_BASE_URL` or a port set, the suite can run against a
  `make dev` that is running, and delete its tasks.
