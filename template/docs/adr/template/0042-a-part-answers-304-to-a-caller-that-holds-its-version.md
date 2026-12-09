# 0042. A part answers 304 to a caller that holds its version

Date: 2026-12-09

## Status

Accepted.

## Context

A screen reads again on each navigation, focus and reconnect
([0020](0020-a-read-is-current-until-the-next-navigation-focus-or-reconnect.md)). Most of those
reads find nothing changed. Each one still reads every row of its page from the database and
sends every byte to the browser. In a project generated from this template, one screen sent
about 1 MB on each read and used three times the server time of any other route.

HTTP already has the answer: an `ETag` on the answer, an `If-None-Match` on the next request,
and `304` with no body when nothing changed. These things make it harder here.

- A group of reads is one request
  ([0029](0029-the-reads-that-start-in-one-task-are-one-request.md)). Its parts share one set of
  headers, so the browser's own cache cannot send a version for each part.
- The version must change in the transaction that changes the rows. A value that a reader can
  see before the write commits, or after a later write commits, gives a stale `304`. A sequence
  is such a value: `nextval` is not transactional, and `max(seq)` can stay the same after a
  write with a lower number commits.
- Two tenants can have the same version, and so can two databases, or one database before and
  after a restore.
- A deploy can change what a route answers while its rows stay the same.

## Decision

- **A conditional part declares a version.** `conditional(version)` in `app/conditional.py` is a
  dependency of the route. `version` is itself a dependency, and the project writes it. It reads
  a value in the request's snapshot ([0033](0033-a-request-reads-one-snapshot-until-it-writes-and-sends-each-statement-once.md)),
  before the route reads its rows. When the request's `If-None-Match` names it, the route answers
  `304` with no body and reads no rows. Otherwise the answer carries it as `ETag`, with
  `Cache-Control: no-store`: the client keeps the answer, and the browser keeps none. `*` matches
  no version.
  `tests/reads/test_conditional.py` holds this.
- **The version changes in the writing transaction, to a value never used before.**
  `read_versions` holds one row for each tenant and source. A statement-level trigger on each table
  in `VERSIONED_TABLES` sets it to a new random value, in the transaction that writes the rows, for
  each tenant whose rows the statement wrote. `TaskStore.version` reads it. A counter would start
  again after a reset or a restore, and answer an old version for new rows.
  `tests/store_contract.py` holds this on both substrates.
- **An `ETag` names its tenant and its build.** `of_tenant` puts a digest of the tenant in the
  version, so a tab that changes tenant never gets a `304` for another tenant's rows. `etag_of`
  puts the deployment's `service.version` in each `ETag`, so a deploy changes each one. With no
  `service.version`, each process names a value of its own.
- **A group carries a version for each part.** `GET /reads` takes `version` beside `part`: one
  validator of visible ASCII for each path, or an empty string. `app/reads.py` gives each part its validator as
  its own `If-None-Match`, and never the group's. A part answers `304` inside the group.
- **The client keeps the answer that each version names.** `request` in `src/api/client.ts`
  keeps the body and the `ETag` of each answer that has one, for at most `VERSIONED_AT_MOST` paths
  and `VERSIONED_CHARACTERS_AT_MOST` characters, and drops the path read longest ago first.
  It sends the version with the next read of the path. On a `304` it answers a new copy of the
  kept body, so each query keeps its own copy
  ([0038](0038-each-query-keeps-its-own-copy-and-a-render-plans-for-two-reads-that-disagree.md)).
  An answer with no `ETag` drops what the client kept for the path.

## Considered options

- **The browser's HTTP cache.** It revalidates a lone request by itself. It cannot see a part
  inside a group, and a group is how a first draw reads.
- **A sequence as the version.** It is the cheapest to read, and it gives a stale `304`, as the
  context says.
- **`max(updated_at)` of the rows.** A row that is deleted does not change it, and two writes in
  one clock tick do not either.
- **A hash of the answer.** The route then reads every row to work it out, and the database
  saves nothing.

## Consequences

- Each write to a versioned table also writes one row of `read_versions`. Two transactions that
  write the same tenant's source wait for each other on that row. A transaction that writes two
  versioned tables, or one table in two statements, can now deadlock with another, where before it
  only waited. Measure it before a table with many writers at once joins `VERSIONED_TABLES`.
- A deployment with no `service.version` and more than one instance answers `304` only when the
  read reaches the instance that answered the version.
- A version is as coarse as its source. Any write to a tenant's tasks changes the version of
  every page of them, so a read after an unrelated write reads again. It is never stale.
- A route whose answer depends on more than its source and its tenant needs a version that says
  so. `conditional` cannot tell.
- `TRUNCATE` fires no row trigger. A step that truncates a versioned table truncates
  `read_versions` in the same transaction.
- Before the first write after the migration, each database answers `unwritten`. A database
  wiped and filled again by hand, with no write through the app, answers it again.
- Each version a group names adds to its URL. A group whose URL passes the server's limit is
  refused.
- The client keeps up to `VERSIONED_CHARACTERS_AT_MOST` characters of answers in memory, for the life
  of the tab.
