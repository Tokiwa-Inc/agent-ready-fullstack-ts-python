# agent-ready-fullstack-ts-python

The shared language of this repo. It exists because "agent-ready-fullstack-ts-python" names
three different things depending on who is speaking — the thing you run, the tree it copies,
and the project you end up with — and because the project it produces has two of everything,
which doubles the number of words that can be used loosely.

This file is a glossary. It carries no implementation detail and no decisions; those live in
commit messages and `docs/adr/`.

This file is the word list for this repo outside `template/`. `template/CONTEXT.md` is the word
list for everything under `template/`.

## Language

**Generator**:
[Copier](https://copier.readthedocs.io/) driven by this repo's `copier.yml`. This repo ships
no generator code of its own; the questions, their validators, and `_subdirectory: template`
are the whole of it.
_Avoid_: scaffolder, tool, script

**Template**:
The inert tree in `template/`. It is not a working project and cannot be built, linted, or
tested in place; it only becomes any of those once rendered.
_Avoid_: boilerplate, skeleton, starter

**Generated project**:
The output of running the generator — a real project on a user's disk, no longer coupled
to this repo. It records the answers it was rendered from in `.copier-answers.yml`, which
is what `copier update` reads. It is fine to call one "the app"; `app/` is only ever a
directory name.
_Avoid_: rendered template, output, instance

**Example resource**:
`tasks`, the one resource the template ships so every layer of a generated project has
something real to carry. The store, the schema and the frontend are built on it, so a copy
always includes it; `example_resource: false`, recorded before an update, only stops
`copier update` bringing it.
_Avoid_: demo, sample, worked example

**Half**:
One of the two independently-operable stacks of the generated project, `frontend/` or
`backend/`. Each can be installed, linted, tested, and built without the other's toolchain
present.
_Avoid_: app, side, package, workspace, service

**Contract artifact**:
A committed file derived from backend code that encodes the contract: `openapi.json` and
`frontend/src/api/schema.ts`. Never hand-edited; changed only by `make openapi`. The
opposite of vendored code, which a tool wrote but you own and may edit.
_Avoid_: generated types, the schema, spec files

**Agent-ready layer**:
The portion of the template that is deliberately stack-independent: the `AGENTS.md`
*Approach* and *Zero comments* sections, the Entire session-tracking hooks, the agent
guard, and the one-check-script contract the pre-commit hook calls.
_Avoid_: agent tooling, agent setup, the Claude layer

**Vendored code**:
Third-party source that lands inside a generated project's own tree rather than in
`node_modules` — shadcn components and the Mock Service Worker script. It is committed but
not authored here, so the rules that govern authored source do not reach it.
_Avoid_: generated code, copied code, third-party code

**Complexity sum**:
The total of every callable's complexity score across a half, before any division. The
frontend caps each contribution at 15 and subtracts a floor of 1; the backend takes ruff's
cyclomatic count whole. It is the numerator of the figure the ceiling reads. The room that the
check prints is the sum that the ceiling allows, minus this sum.
_Avoid_: total complexity, complexity total, the total, mass, branching

**Over-cap entry**:
A file named in `complexity.overCap`, which the frontend file-length gate does not refuse for
being past `complexity.maxFileLines`. An entry is valid only while its file is read by the gate
and is still past the cap, so the list only gets shorter. Vendored and generated files go in
`complexity.exclude` instead.
_Avoid_: exemption, exempt file, allowlist, waiver

**Mock mode**:
A generated project's frontend running with its Mock Service Worker handlers intercepting
network calls, so the frontend half is fully usable with no backend behind it. A build-time
flag rather than a branch through the application: `VITE_ENABLE_MSW` decides whether the
worker starts, and the only other thing that may read it is the line of UI saying which
half is answering. No feature behaves differently between the modes.
_Avoid_: mocking, offline mode, dev mode

**Live mode**:
The frontend running with MSW off, requests answered by the backend half.
_Avoid_: real mode, connected mode, integrated mode, backend mode
