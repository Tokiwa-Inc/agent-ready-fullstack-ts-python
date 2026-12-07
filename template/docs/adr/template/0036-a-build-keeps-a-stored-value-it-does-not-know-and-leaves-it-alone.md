# 0036. A build keeps a stored value it does not know, and leaves it alone

Date: 2026-12-04

## Status

Accepted. [0035](0035-every-place-that-one-build-writes-and-another-reads-has-a-location-and-a-shape.md)
names the locations and shapes that this decision reads.

## Context

A build meets values that a later build wrote: in a rolling deploy, after a rollback, when an
older worker claims a newer job, and when it reads a file that a merge changed.

A closed reader refuses such a value. A check before a merge can keep a closed reader safe only if
it compares the merge with each build that runs. The deployment decides which builds run, and a
merge cannot see it. A closed reader also makes each new value take two releases: one that reads
it, and one that writes it.

Protobuf, Avro and the tolerant-reader pattern solve this in the reader: a reader keeps what it
does not know. Then a build reads every later value, and no check needs to know what runs.

## Decision

- **A read from storage keeps an unknown key.** `Location.read` and `from_storage` in
  `app/shapes.py` read with `extra="allow"`, so a model with `extra="forbid"` reads the key too.
  A model with `extra="allow"` writes the key back in its dump. Any other model leaves it out of
  its dump, so a response never carries it.
- **A stored enum is open when `Open[E]` types it.** `app/opened.py` holds `Open`. From storage,
  `Open[E]` reads a string that `E` does not hold as `Unknown(value)`, and a dump writes the
  string back unchanged. `E` is a `Literal`, an `Enum`, or a type whose validator refuses a value
  with the error type `NOT_HELD`. A string that `E` refuses for another reason still fails.
- **A stored union is open when `OpenUnion[U]` types it.** `U` has a discriminator, or
  `OpenUnion` raises `UnopenableType`. From storage, it reads an object whose tag `U` does not
  name as `UnknownVariant`, which holds the object as it was stored. An object with no tag, or a
  known tag and a body that its variant refuses, still fails.
- **Only storage gives an unknown value.** A request, an ask for a job and code still refuse one,
  because only `Location.read`, `Location.read_json` and `from_storage` validate with the
  context `FROM_STORAGE`. A
  client cannot store a value that no build writes. Code can pass on an `Unknown` that it read.
- **Each unknown value or variant that a read keeps is reported.** `Location.read` and
  `from_storage` write the line `unknown value read` for each one, with the location and the
  path, and never the value. A value that a later build wrote and a wrong row read the same, and
  the line shows both. A kept key writes no line.
- **A build reads any value, and writes only what it knows.** The write holds this, not the read.
  A write that moves an item names, in its own statement, the values that it moves from, so it
  refuses an item in a value that this build does not know. A worker claims only the kinds it
  declares, as `kind = ANY(...)` in `app/store/pg_jobs.py`, so a job of another kind waits for a
  build that declares it. A kind that a build stops running stays declared as `Retired()`, and
  its worker ends each job of it. A failure's cause is open, as `StoredCause` in
  `app/models/failures.py`, and a cause that this build does not know says `Internal`'s sentence.
- **basedpyright also checks a branch.** A `match` on an open value that forgets `Unknown` fails
  `reportMatchNotExhaustive`. A lookup in a table keyed by the known values fails
  `reportArgumentType`. An `==` or an `in` does not: `Unknown` fails it, and the code goes on to the next branch. So the write is
  what refuses the value.
- **A published open enum admits each value of up to `UNKNOWN_MAX` characters.** `Open[E]`
  publishes `E`'s values and a branch that `x-unknown` marks, which admits any string of at most
  `UNKNOWN_MAX` characters. So the client in `frontend/src/api/schema.ts` types the field as
  `string`. TypeScript then refuses a lookup by the field in a table keyed by the known values,
  because the entry can be missing. A request holds no open type, because it refuses such a
  value. `test_no_request_holds_an_open_type` in `tests/shapes/test_open.py` holds that. An
  `OpenUnion` publishes only its known variants. The bound keeps an answer that holds an open
  enum inside its byte bound. A stored value over `UNKNOWN_MAX` still reads, as a string stored
  before its `at_most` bound does ([0028](0028-every-finite-response-has-a-byte-bound.md)).
- **A merge refuses only a breaking change.** `make shapes-check`, in `devtools/shapes.py`,
  compares `shapes.json` with the merge base of HEAD and main, both ways, with
  `unreadable_values`. A published schema marks an open enum or union with `x-open`, and each
  reader keeps a key at each object. So the build at the merge base reads a new key, and a new
  value or variant of an open type. The check judges no branch that `x-unknown` marks: a reader
  judges an added value by `x-open`, and a build writes back only the unknown values that it
  read. A removed key that a reader needs, a changed type, a narrower bound, or a value added to
  a closed enum or union fails. For an added value or variant, the line names the field to open.
- **This tree knows each value that main writes.** `knowing_each_value` in `devtools/shapes.py`
  removes `x-open` from this tree's readers before the check compares them with main's writer.
  Each build after this one would leave alone a value or a kind of job that this tree removes. So
  a removal fails. A kind of job leaves through `Retired()`, which the reader keeps, and a tree
  that drops a retired kind or runs it again fails: an old worker would end the new jobs.

## Considered options

- **Closed readers, and a check against each build that runs.** It needs a list of the builds
  that run, which only the deployment has, and two releases for each value. A merge waits on a
  deploy.
- **Closed readers, and deploy every build in order.** Then the builds that overlap are always one
  build and the one before it, which the merge check compares. A release can then never skip a
  build, and a rollback of more than one build is not covered.
- **The same check in the release, against the revisions that run.** It keeps closed readers and
  the two releases, and moves the wait from the merge to the release.
- **Open only a value that no reader branches on.** A branch that does not know the value does no
  harm while the write that it leads to refuses the value.
- **Publish the branch that `x-unknown` marks only in serialization mode.** `openapi.json` holds one
  schema for each model, in validation mode,
  [0008](0008-the-spec-describes-what-the-service-actually-does.md). The client would then see
  the branch only for a model that sets `json_schema_mode_override="serialization"`.
- **A branch for an unknown tag in an open union.** TypeScript narrows a union on its tag. A
  branch whose tag is any string matches each tag, so the client could read no known variant
  without a guard.
- **Accept an unknown value from any input.** A request could then write a value that no build
  writes, and nothing would say so.
- **Turn any string that the type refuses into `Unknown`.** A date that does not parse would then
  read as a later value, and be written back.

## Consequences

- One release adds a value to an open enum or union. A rollback to a build that predates the value
  keeps the value and does not act on it.
- A closed enum or union stays closed until somebody opens it. The merge check refuses a value
  that is added to a closed one. Opening it is a release of its own. The check compares with
  main and cannot see what runs. Every active revision and running job must run the opened reader
  before any build writes the new value.
- Each write that moves an item from one value to another names the values it moves from. A write
  that sets a value whatever the current one is can move an item that a later build owns.
- Each `match` on a stored open enum names what it does with `Unknown`.
- A model that a later build widened is read with the key it does not name. It writes the key back
  only if it declares `extra="allow"`. Over a multi-release rollout, a build without
  `extra="allow"` strips newer fields when it rewrites a whole JSON column. Declare `extra="allow"`
  or run partial SQL updates instead.
- A response can carry `Unknown` as its string, and the client's type says so. The client's
  types no longer name the known values of an open enum. A table keyed by them names them
  itself, and each lookup in it handles a missing entry.
- A response can carry `UnknownVariant`, and the client's type names only the known variants.
  `x-open` tells a reader of `openapi.json` that more can arrive.
- `make shapes-check` does not compare responses. A tab of an older build can still meet a value
  that a newer build wrote.
- The check refuses each merge that removes a value from a stored enum while main's type holds it.
  A value stays in the type after the code stops writing it.
