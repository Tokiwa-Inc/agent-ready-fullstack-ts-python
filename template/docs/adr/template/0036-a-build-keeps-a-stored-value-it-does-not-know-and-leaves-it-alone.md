# 0036. A build keeps a stored value it does not know, and leaves it alone

Date: 2026-12-04

## Status

Accepted. Supersedes the coordination in [0035](0035-every-build-that-serves-reads-what-a-merge-writes.md):
`ReadOnly`, the two releases for each new value, and the comparison with `refs/serving/`. Locations,
`shapes.json` and the one door stay.

## Context

Data outlives code. A build meets values that a later build wrote: in a rolling deploy, after a
rollback, when an older worker claims a newer job, and when it reads a file that a merge changed.

0035 made each reader closed, and checked each writer against each reader that may still run. A
check before a merge cannot know which builds run: the deployment decides that. So 0035 asked the
project to list its serving commits, and each new value took two releases. A merge then waited on
a deploy. A project generated from this template never moved a serving ref.

Protobuf, Avro and the tolerant-reader pattern solve this in the reader: a reader keeps what it
does not know. Then a build reads every later value, and no check needs to know what serves.

## Decision

- **A read from storage keeps an unknown key.** `Location.read`, and a worker's read of a job's
  input, read with `extra="allow"`. A model with `extra="forbid"` reads the key too. A model with
  `extra="allow"` writes the key back in its dump. Any other model leaves it out of its dump, so a
  response never carries it.
- **A stored enum is open when `Open[E]` types it.** From storage, it reads a string that `E` does
  not hold as `Unknown(value)`, and a dump writes the string back unchanged.
- **A stored union is open when `OpenUnion[U]` types it.** `U` has a discriminator. From storage, it
  reads an object whose tag `U` does not name as `UnknownVariant`, which holds the object as it was
  stored. An object with no tag, or a known tag and a body that its variant refuses, still fails.
- **Only storage gives an unknown value.** A request, an ask for a job and code still refuse one,
  because only `from_storage` in `app/shapes.py` validates with a `StorageRead` context. Otherwise
  a client could store any string in an open enum, and every build would leave it alone forever.
- **Each unknown value read is reported.** `from_storage` writes the line `unknown value read`
  for each one, with the location, the field and the type, and never the value. A later build
  and a wrong row look the same to the reader, so the line makes the wrong row visible.
- **A build reads any value, and writes only what it knows.** The write holds this, not the read.
  A write that moves an item names, in its own statement, the values that it moves from, so it
  refuses an item in a value that this build does not know. A worker claims only the kinds it runs,
  as `kind = ANY(...)` in `app/store/pg_jobs.py`, so a job of another kind waits for a build that
  runs it. A failure's cause is open, and a cause that this build does not know says `Internal`'s
  sentence.
- **basedpyright is a second net.** A `match` on an open value that forgets `Unknown` fails the
  type check, and so does a lookup table keyed by the known values. An `==` or an `in` does not:
  `Unknown` fails it, and the code falls through. So the conditional write is the guarantee.
- **A merge refuses only a breaking change.** `make shapes-check` in `devtools/shapes.py` compares
  `shapes.json` with the merge base of HEAD and main, both ways, with `unreadable_values`. A
  published schema marks an open enum or union with `x-open`, and every reader is open at every
  object. So the build at the merge base accepts a new key, enum value or variant, and an addition
  passes. A removed key that a reader needs, a changed type, a narrower bound, or a value added to
  a closed enum or union fails, and the message says to open it.
- **This tree knows every value that main writes.** The check reads main's values as if this
  tree's enums and unions were closed. A value or a kind of job that this tree removes would sit
  in storage, and every later build would leave it alone. So a removal fails.

## Considered options

- **Closed readers, and a check against each build that serves (0035).** It needs a list of the
  builds that serve, which only the deployment has, and two releases for each value. A merge waits
  on a deploy.
- **Closed readers, and deploy every build in order.** Then the builds that overlap are always one
  build and the one before it, which the merge check compares. A release can then never skip a
  build, and a rollback of more than one build is not covered.
- **The same check in the release, against the revisions that serve.** It keeps closed readers and
  the two releases, and moves the wait from the merge to the release.
- **Read an unknown value as `Unknown` only where no reader branches on it.** 0035 rejected
  `Unrecognized` for a value that a reader branches on. A branch that falls through does no harm
  while the write that it leads to refuses the value, so the branch is no reason to stay closed.
- **Accept an unknown value from any input.** A request could then write a value that no build
  writes, and nothing would say so.

## Consequences

- One release adds a value to an open enum or union. A rollback to a build that predates the value
  keeps the value and does not act on it.
- A closed enum stays closed until a value is added to it. The merge check then refuses the
  addition. Opening it is a release of its own: the check compares with main and cannot see what
  serves, so the opened reader must serve before the value is written.
- Each write that moves an item from one value to another names the values it moves from. A write
  that sets a value whatever the current one is can move an item that a later build owns.
- Each `match` on a stored open enum names what it does with `Unknown`. Most leave the item alone.
- A model that a later build widened is read with the key it does not name. It writes the key back
  only if it declares `extra="allow"`. A build that builds a new value from a stored one copies the
  key only where it dumps the stored one.
- A response can carry `Unknown` as its string. A client's types still name only the known values,
  and `x-open` tells a reader of `openapi.json` that more can arrive.
- `make shapes-check` does not compare responses. A tab of an older build can still meet a value
  that a newer build wrote.
