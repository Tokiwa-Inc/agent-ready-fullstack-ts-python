# 0035. Every build that serves reads what a merge writes

Date: 2026-12-02

## Status

Accepted. [0003](0003-the-application-never-applies-ddl.md) keeps each migration additive, so two
releases can use one database schema. This decision does the same for the values in the rows and
in the jobs.

## Context

Two builds run at once. A deployment replaces its processes one at a time. A worker of the old
build claims a job that the new build asked for. A project with one deployment for each customer
serves several commits for weeks. So a value that a merge writes reaches a build that was
released before it.

A project generated from this template merged two such values in one change: a new key in a
file that its worker reads, and a new value of a stored enum. The worker of the build in
production refused the key, and its jobs failed until the next release. In two weeks of that
project's history, 20 merges wrote 44 values that the build before them could not read: new enum
values, new variants of a union, new properties on closed models, and narrower bounds.

Every check before a merge runs the candidate alone. `devtools/upgrade-check.sh` runs the
previous image against the new one, but after the merge, and on data that a person picks.

One pydantic model is both the reader and the writer. So a value added to a model is read and
written by the same release, and no release reads it first.

## Decision

- **A shape is the JSON Schema of a value that one build writes and another build reads.** Each
  name that `app.shapes.stored` reads in `app/` has one: a model, or any type that a
  `TypeAdapter` takes, such as `list[Model]` or an annotated union, and the jobs have one: each kind, and
  the type of its input. `devtools/shapes.py export` writes them to `shapes.json`, which
  `make openapi` regenerates and `make openapi-check` diffs. A shape has a reader schema, the
  model's validation schema, and a writer schema, its serialization schema.
- **`make shapes-check` refuses an unreadable value before the merge.** It compares `shapes.json`
  with the copy at each serving commit, in both directions: the serving build reads what this
  tree writes, and this tree reads what the serving build wrote. `unreadable_values` in
  `devtools/unreadable.py` judges each pair, and raises `UnjudgedKeyword` on a reader keyword it
  cannot judge. The commit gate and the full suite run it.
- **The project names the commits it serves.** Each ref under `refs/serving/` names one, and the
  merge base of HEAD and the main branch of `origin` is always one. The release moves
  `refs/serving/<deployment>` after a deployment serves a new build. A commit stays on the list
  until no build of it runs and no job that it asked for waits. CI fetches the refs. With no
  `origin` remote, the merge base is HEAD.
- **A release adds a value read first, and writes it later.** `ReadOnly(*values)` on a type
  names values that this build reads and does not write. `read_only = True` on a failure, and
  `Handler(..., read_only=True)` on a kind of job, do the same. The writer schema leaves each one
  out, so the release that reads it first passes the check. A later release removes the marker
  and writes the value, once every serving commit reads it.
- **A read-only value is refused everywhere but a read from storage.** Its validator refuses it
  unless the validation context is `FROM_STORAGE`, which only `stored` sets. So a request body,
  an ask for a job, and code refuse it, whichever way it arrives. Raising a read-only failure
  raises `RaisedReadOnly`, and asking for a read-only kind raises `AskedReadOnly`.
  `tests/failures/test_failing.py` refuses a read-only failure that `app/` names.
- **A read from storage can open a closed model.** `stored(shape, value, extra="ignore")`, and
  `stored_json` the same way, read a field that a model with `extra="forbid"` does not name: a
  field that a newer build added. A request still refuses it. The export reads the literal `extra`
  at the call site, and the reader schema of that shape then refuses no unknown property. One name
  has one reading: two calls that read one name with two `extra` fail the export. A call counts
  as a read when its name binds `stored` or `stored_json` of `app.shapes`, so a project's own
  function named `stored` is not one.
- **A module that reads stored values builds each model through `stored`.**
  `tests/shapes/test_stored.py` refuses a model class, `model_validate`, `model_construct`,
  `model_copy` or `TypeAdapter` in a module that makes a call that `tests/shapes/reads.py`
  names. The template names `fetch`, `fetchrow`, `fetchval` and `fetch_page`, and a project adds
  its own. So the build reads its own stored values, read-only values and all, and each shape
  that it reads from storage is in `shapes.json`.
- **A job validates its input twice.** `Handler(input, run)` in `app/store/jobs.py` validates an
  ask outside storage, and stores the input as its type dumps it. A worker validates the stored
  input with `FROM_STORAGE`, and `run` gets it as `input`.
- **A request is refused a read-only value, and a response can carry one.** The validation
  schema that a model publishes leaves each read-only value out, so a client or an agent is not
  told to send it. The serialization schema keeps it, because a response can carry a value that
  the build read from storage, so a client's types hold it from the release that reads it first.
  Both name the values under `x-read-only`. `app.shapes.read_first` and `app.shapes.written` give
  the reader schema and the writer schema from either.

## Considered options

- **Run the previous build against new data after the merge only.** `upgrade-check.sh` does
  this, and stays as the last check. It finds an unreadable value after the merge, and only in
  the data that somebody chose.
- **Compare each commit with HEAD.** A pull request whose first commit reads a value and whose
  second writes it passes at each commit, and merges as one change that writes it.
- **Refuse a read-only value at each input from outside.** A route, a tool or an agent input that
  forgets the check writes the value, and nothing says so. A store read that forgets `stored`
  refuses the value, and says so.
- **Fail a test that writes a read-only value other than back to its row.** The serializer cannot
  see where a value came from, so this needs a flag on each value. It also fails only on the
  paths that a test runs.
- **Confluent's rules for schema evolution.** They refuse an optional property added to an open
  model. Every writer here is a model that the project owns, and an open model only passes an
  unknown property through.
- **Read an unknown value as `Unrecognized`.** This fits only a value that a reader passes
  through and never branches on. A later release can add it for such values.
- **Generate values from the writer schema and validate them with the reader model.** This finds
  the same unreadable values, but takes minutes for a large shape, and its library does not run
  on the current release of `hypothesis`.

## Consequences

- Each new value takes two releases. With several serving commits, the second release waits for
  the oldest of them.
- A new property on a closed model has no marker. The release that reads it first opens the
  model, with `extra="ignore"`, or reads it from storage with `extra`, and a later release adds
  the property.
- A model that `extra` opens drops the field it did not name from its dump. A build that reads
  such a value and writes it back loses the field that a newer build added.
- While a value is read only, a request that sends back a value that it read is refused. A
  `PATCH` sends only the fields that change.
- `make shapes-check` does not compare responses. A tab of a build older than the one that reads
  a value first can still meet that value.
- `stored` is a door. A module that reads rows can pass it a value that code made, and `stored`
  then accepts a read-only value. Nothing tells a row from such a value.
- Code that makes a read-only value is refused when it runs, not when it is checked. A path that
  no test runs is refused first in production. A static check for code was the alternative, and
  the refusal at every build covers each way a value arrives.
- A stored JSON value that a module reads as a plain dict, and never builds into a model, has no
  shape, and the check does not see it.
- A model built from a row in a module that reads no rows, such as from `**row` passed in from
  another module, is not seen. An enum built from a string by its class, as `Kind(text)`, does
  not refuse a read-only value.
- A model that `stored` reads under a new class name is a new shape. It is compared with nothing,
  and so is a serving commit that has no `shapes.json`.
- Every handler in `app/jobs.py` names the type of its input.
