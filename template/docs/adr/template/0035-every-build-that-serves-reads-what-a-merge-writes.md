# 0035. Every build that serves reads what a merge writes

Date: 2026-12-02

## Status

Accepted. [0003](0003-the-application-never-applies-ddl.md) keeps each migration additive, so two
releases can use one database schema. This decision does the same for the values in the rows and
in the jobs.

Superseded in part by
[0036](0036-a-build-keeps-a-stored-value-it-does-not-know-and-leaves-it-alone.md). A reader now keeps
what it does not know. `ReadOnly`, the read-only kinds and failures, `refs/serving/` and the two
releases for each value are gone. Locations, shapes, the catalog test and the one door stay.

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

- **A location is a place where one build writes a value and another build reads it.** A
  `Location` in `app/shapes.py` names it: a table, whose rows a model reads column by column; a
  JSON column, as `table.column`; or a value outside the database, by a name with a colon. It
  names the type that this build writes there, and with `read_as` each other model that reads
  part of it, as a `SELECT` of some columns does. `app/store/locations.py` declares the
  template's locations, and `app/locations.py` the project's. Either may name, in `INCLUDES`,
  modules whose locations count as its own, such as a module that a generator writes. A location that neither declares
  reads nothing, and a read as a model that its location does not declare raises.
- **A shape is the JSON Schema of what is written at a location, and of each way it is read.**
  `devtools/shapes.py export` writes one for each location, and one for the inputs of the jobs,
  to `shapes.json`, which `make openapi` regenerates and `make openapi-check` diffs. The writer
  schema is what the writer's type validates, less each read-only value, not the database: a
  `CHECK` constraint is never the source of a shape. A stored value reads back through the same
  type, and a custom serializer can hide that type in its serialization schema. Each reader schema is a validation schema. A table
  reads a column that it does not name, because a `SELECT` never sees it, so a table's readers
  are open at the row. Each is judged on every column that the writer of either build names, so
  a column that one build stops writing is judged, and a column of a joined table is not. A
  reader that reads no column of the writer, or two readers with one name, fail the export.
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
  unless the validation context is `FROM_STORAGE`, which only `Location.read` and
  `Location.read_json` set. So a request body,
  an ask for a job, and code refuse it, whichever way it arrives. Raising a read-only failure
  raises `RaisedReadOnly`, and asking for a read-only kind raises `AskedReadOnly`.
  `tests/failures/test_failing.py` refuses a read-only failure that `app/` names.
- **A read from storage can open a closed model.** `Location(..., extra="ignore")` reads a field
  that a model with `extra="forbid"` does not name: a field that a newer build added. A request
  still refuses it, and the reader schema of that location refuses no unknown property.
- **Every place that one build writes and another reads is named.**
  `tests/integration/test_locations.py` reads the catalog of a migrated database, and refuses a
  table or a JSON column that is not a location, not a column that a table's writer names, and
  not in a `READ_INTO_NO_MODEL`. It sees a column that a later migration adds. A project that
  adopts locations on a schema it already has lists each place it has not located yet in
  `NOT_LOCATED_YET`, which only shrinks, as each list of `tests/test_list_debt.py` does.
- **A location is the one door.** `tests/shapes/test_stored.py` refuses, in a module that makes a
  call that `tests/shapes/reads.py` names, a model that a location reads built by its class, and
  any model built by `model_validate`, `model_construct`, `model_copy` or `TypeAdapter`, or read
  through an adapter's `validate_python`, `validate_json` or `validate_strings`. The template names
  `fetch`, `fetchrow`, `fetchval` and `fetch_page`, and a project adds its own.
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
- **Find shapes from the calls that read.** A project that fetches rows in one module and builds
  models in another reads most of its columns where no check of the calls looks. Measured on one
  project, the calls covered 16 of its 51 JSON columns. The catalog lists every column, so the
  location is the unit, as a subject is in Confluent's registry.
- **Compare each commit with HEAD.** A pull request whose first commit reads a value and whose
  second writes it passes at each commit, and merges as one change that writes it.
- **Refuse a read-only value at each input from outside.** A route, a tool or an agent input that
  forgets the check writes the value, and nothing says so. A store read that forgets its location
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
- A location is a door. A module that reads rows can pass it a value that code made, and the
  read then accepts a read-only value. Nothing tells a row from such a value.
- A model that no location reads, built by its class in a module that reads rows, is not
  refused, and has no shape. A page built from rows that a location read is such a model.
- Code that makes a read-only value is refused when it runs, not when it is checked. A path that
  no test runs is refused first in production. A static check for code was the alternative, and
  the refusal at every build covers each way a value arrives.
- A JSON column that a module reads as a plain dict is still named, by the catalog test, but it
  is read without its location only if code does so outside the modules that `reads.py` covers.
- A model built from a row in a module that reads no rows, such as from `**row` passed in from
  another module, is not seen. An enum built from a string by its class, as `Kind(text)`, does
  not refuse a read-only value.
- The writer schema holds each value that its type accepts, which can be more than it writes. A
  field that gains a default looks like one that the writer may leave out, so the check reports
  it, and a later release that writes it with every row passes.
- A location under a new name is a new shape. It is compared with nothing, and so is a serving
  commit that has no `shapes.json`, or one whose `shapes.json` names no locations.
- A column that a table's model reads is judged only through that model. A column that a joined
  table gives a model that reads part of a table is judged at its own location, or nowhere.
- Every handler in `app/jobs.py` names the type of its input.
