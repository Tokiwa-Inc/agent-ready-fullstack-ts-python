# 0035. Every place that one build writes and another reads has a location and a shape

Date: 2026-12-02

## Status

Accepted. [0003](0003-the-application-never-applies-ddl.md) keeps each migration additive, so two
releases can use one database schema. This decision does the same for the values in the rows and
in the jobs.
[0036](0036-a-build-keeps-a-stored-value-it-does-not-know-and-leaves-it-alone.md) says how a
reader treats a value that it does not know, and what `make shapes-check` refuses.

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

One pydantic model is both the reader and the writer. A check that compares two builds needs the
schema of each place that they share.

## Decision

- **A location is a place where one build writes a value and another build reads it.** A
  `Location` in `app/shapes.py` names it: a table, whose rows a model reads column by column; a
  JSON column, as `table.column`; or a value outside the database, by a name with a colon. It
  names the type that this build writes there, and with `read_as` each other model that reads
  part of it, as a `SELECT` of some columns does. `app/store/locations.py` declares the
  template's locations, and `app/locations.py` the project's. Either may name, in `INCLUDES`,
  modules whose locations count as its own, such as a module that a generator writes. A
  location that neither declares reads nothing, and a read as a model that its location does
  not declare raises.
- **A shape is the JSON Schema of what is written at a location, and of each way it is read.**
  `devtools/shapes.py export` writes one for each location, and one for the inputs of the jobs,
  to `shapes.json`, which `make openapi` regenerates and `make openapi-check` diffs. The writer
  schema is what the writer's type validates, not the database: a `CHECK` constraint is never
  the source of a shape. A stored value reads back through the same type, and a custom
  serializer can hide that type in its serialization schema. Each reader schema is a validation
  schema, and keeps a key that it does not name, as a read from storage does. A table's reader
  is judged on every column that the writer of either build names, so a column that one build
  stops writing is judged, and a column of a joined table is not. A reader that reads no column
  of the writer, or two readers with one name, fail the export.
- **Every place that one build writes and another reads is named.**
  `tests/integration/test_locations.py` reads the catalog of a migrated database, and refuses a
  table or a JSON column that is not a location, not a column that a table's writer names, and
  not in a `READ_INTO_NO_MODEL`. It sees a column that a later migration adds. A project that
  adopts locations on a schema it already has lists each place it has not located yet in
  `NOT_LOCATED_YET`, which only shrinks, as each list of `tests/test_list_debt.py` does.
- **A location is the one door.** `tests/shapes/test_stored.py` refuses, in a module that makes a
  call that `tests/shapes/reads.py` names, a model that a location reads built by its class, and
  any model built by `model_validate`, `model_construct`, `model_copy` or `TypeAdapter`, or read
  through an adapter's `validate_python`, `validate_json` or `validate_strings`, or through
  `from_storage`. The template names
  `fetch`, `fetchrow`, `fetchval` and `fetch_page`, and a project adds its own.
- **A job validates its input twice.** `Handler(input, run)` in `app/store/jobs.py` validates an
  ask outside storage, and stores the input as its type dumps it. A worker reads the stored
  input with `app.shapes.from_storage`, and `run` gets it as `input`.

## Considered options

- **Run the previous build against new data after the merge only.** `upgrade-check.sh` does
  this, and stays as the last check. It finds an unreadable value after the merge, and only in
  the data that somebody chose.
- **Find shapes from the calls that read.** A project that fetches rows in one module and builds
  models in another reads most of its columns where no check of the calls looks. Measured on one
  project, the calls covered 16 of its 51 JSON columns. The catalog lists every column, so the
  location is the unit, as a subject is in Confluent's registry.
- **Confluent's rules for schema evolution.** They refuse an optional property added to an open
  model. Every writer here is a model that the project owns, and an open model only passes an
  unknown property through.
- **Generate values from the writer schema and validate them with the reader model.** This finds
  the same unreadable values, but takes minutes for a large shape, and its library does not run
  on the current release of `hypothesis`.

## Consequences

- A location is a door. A module that reads rows can pass it a value that code made, and the
  read then keeps a value that it does not know. Nothing tells a row from such a value.
- A model that no location reads, built by its class in a module that reads rows, is not
  refused, and has no shape. A page built from rows that a location read is such a model.
- A JSON column that a module reads as a plain dict is still named, by the catalog test, but it
  is read without its location only if code does so outside the modules that `reads.py` covers.
- A model built from a row in a module that reads no rows, such as from `**row` passed in from
  another module, is not seen.
- The writer schema holds each value that its type accepts, which can be more than it writes. A
  field that gains a default looks like one that the writer may leave out, so the check reports
  it, and a later release that writes it with every row passes.
- A location under a new name is a new shape. It is compared with nothing, and so is a commit
  that has no `shapes.json`, or one whose `shapes.json` names no locations.
- A column that a table's model reads is judged only through that model. A column that a joined
  table gives a model that reads part of a table is judged at its own location, or nowhere.
- Every handler in `app/jobs.py` names the type of its input.
