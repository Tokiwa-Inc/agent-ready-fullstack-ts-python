# 0038. A screen draws server data from one replica at one version

Date: 2026-12-05

## Status

Proposed. Not adopted. Each query keeps its own copy of server data, and the rule "Two reads can
disagree, and a render plans for it" in [frontend.md](../../frontend.md) holds. This record says
what one replica gives, what it costs, and when it is worth the cost. A prototype on the example
app measured each claim. It is on the branch `CodeMocsh/one-client-store-prototype`.

## Context

Each TanStack Query entry is its own copy of server data, from its own moment. Each part of one
`GET /reads` reads its own snapshot
([0029](0029-the-reads-that-start-in-one-task-are-one-request.md),
[0033](0033-a-request-reads-one-snapshot-until-it-writes-and-sends-each-statement-once.md)). A server
event reads its queries again, a few at a time
([0030](0030-server-events-merge-and-share-a-read-budget.md)). So two reads of one screen can
answer from two moments. A project generated from this template had 11 screens that threw in that
case. The rule in `frontend.md` stops the throw: a render draws what both reads hold. The screen can
still show two moments, for as long as one read is late.

A sync engine gives the browser one store at one version. The server sends an ordered log of
changes. The browser applies each change to the store, and every view reads the store. Linear,
Figma, Asana, Replicache, Zero and TanStack DB each describe a form of it. The template lacks three
things that such a store needs:

- **A version in commit order for each tenant.** `seq` in `audit_events` comes from a sequence, and
  a sequence does not follow commit order.
- **A change log with the new state of each row, that a stream sends from any version.** A row
  event of [0017](0017-the-database-records-every-write-and-the-request-layer-every-request.md)
  names the keys and the columns. It does not hold the values.
- **A version on each read and on each row.** Without it, the browser cannot tell an older read
  from a newer one.

## Decision

This is the design that the prototype holds. A project that adopts it follows these rules. The
prototype holds the server's rules in `src/mocks/ledger.ts`. It does not change the backend.

- **The server keeps one version for each tenant.** Each write transaction adds 1 to the tenant's
  version, and stamps each row that it writes with that version. A snapshot reads the version in
  the same transaction, so `at` is exactly the version that the snapshot sees.
- **Each read answers `at`, and each row its `version`.** A list read also names the range of its
  order key that it covers. The browser then removes a row inside that range that the read does
  not hold.
- **A server event carries the rows it changed.** `GET /changes?after=<version>` is a stream. Each
  frame is `{version, changes}`, one frame for each write transaction, in version order. The
  stream reads the change log through row-level security, as the actor that opened it. It resumes
  from any version that the log still holds. `followChanges` in `src/streams/follow.ts` reads it.
- **One replica holds the rows at one version.** `Replica` in `src/replica/replica.ts` keeps each
  row by its kind and id, with its version and its deletions. Its first read sets its base, and
  opens the stream at that base. It applies one event in one step, so every view changes in the
  same render. It holds a read that is newer than itself until the events before that read arrive.
  It merges an older read row by row, and keeps a row whose version is higher. It refuses a read
  that is older than its base: the query fails with `ReadOlderThanTheBase`.
- **Reads still go through TanStack Query.** A query function writes its answer into the replica.
  The query cache keeps only the cursor and the status. So
  [0019](0019-the-gate-counts-the-reads-of-each-screen-s-first-draw.md),
  [0024](0024-every-read-has-an-outside-cause.md) and 0029 apply as they are. The render reads the
  replica, never the query data.
- **What it replaces.** 0030 reads a query again for each event that names it. Under this design
  an event reads nothing, and the event read budget stays only for an event too large to carry its
  rows. A mutation needs no `meta.invalidates` when the stream carries its write. The rule "The
  query cache holds the only copy of server data" becomes "the replica holds the only copy that a
  screen draws". 0029 stays. A part still reads its own snapshot, and the replica reconciles the
  parts.
- **What stays.** A value that a job derives after a write still comes later than the write. Its row
  version is the version of the job's write, not of its sources. So the rule in `frontend.md`
  stays for derived values: a render draws what both hold, and compares the versions of the
  sources where a read gives them.
- **A project moves one screen at a time.** First the server: the tenant version, the row
  `version` column with its repair entry, the change log and the stream route. Then the contract:
  `at` and `version` in `openapi.json`, and a ledger in `src/mocks/` that answers them. Then each
  screen: its query function writes into the replica, and its render reads the replica. A screen
  that has not moved keeps its own queries and its invalidation. A kind leaves
  `invalidateForServerEvent` when no screen reads it from the query cache.

## Considered options

The prototype rendered the template at 0.127.0 and changed the example. Its test watches the DOM
after each commit, and fails on one frame where the job says "closed" and its task's row does not,
or the reverse. Each replica test fails when its mechanism is removed: the hold, the row version,
or one event in one step.

| | One cache entry for each query (today) | Replica with a store of its own | Replica on a TanStack DB collection |
|---|---|---|---|
| An event, its second read late | Two moments drawn | One moment | One moment |
| One group, two parts from two snapshots | Two moments drawn | One moment | One moment |
| A newer read before its events | Not tested | Held, one moment | Held, one moment |
| An older read after an event | Not tested | Event kept | Event kept |
| Reads of a first draw (`TaskList`) | 1 | 1 | 1 |
| Reads for an event that names 2 queries | 1 group of 2 parts, and a trailing read when it lands during a read | 0 | 0 |
| Reads after a person's mutation | 1 | 0 | 0 |
| JavaScript, gzip, whole app | 141.8 kB | +1.5 kB | +80.1 kB |
| Lines in the browser: replica, reads, stream | 0 | 307 | 358 |

The server side was measured on Postgres 17, with `pgbench` on a laptop. A write is an insert in
one transaction.

| Writers at once | Plain insert | Version for one tenant | Version for each of 100 tenants |
|---|---|---|---|
| 1 | 842 a second | 642 a second | 537 a second |
| 8 | 3,955 a second | 975 a second, 8 ms each | 2,896 a second |
| 32 | 6,394 a second | 783 a second, 41 ms each | 5,101 a second |

A write transaction that holds the tenant's version for 20 ms let 8 writers do 33 writes a second.

- **One cache entry for each query, and the floor rule.** Today's design. It draws two moments
  while one read is late, and it does not throw. An event costs a read of each query it names.
- **The same, with a version on each read.** A screen compares the versions of its reads, and
  shows that a read is behind. It sees two moments and does not prevent them. To agree, the older
  read reads again. Under steady writes the second answer is newer again, so it can chase without
  end.
- **One snapshot for each `GET /reads`.** `pg_export_snapshot` holds the exporting connection until
  the last part imports it. That is the pool lock that
  [0034](0034-a-unit-of-work-holds-one-connection.md) forbids. It does not help an event or a
  derived value.
- **TanStack DB.** MIT. `@tanstack/db` is at 1.0.0-rc.1.7. A sync transaction is atomic inside one
  collection, and nothing is atomic across collections. The prototype got one moment only
  because one collection holds every kind. It brings no version order and no permissions, so the
  replica's rules stay ours. It adds a query engine with joins, and an on-demand mode that pushes
  `where`, `orderBy` and `limit` down to the read. It costs 78 kB of gzip in the `tanstack` chunk.
- **Zero.** Apache-2.0, at 1.12. It needs `zero-cache`, a Node service with a persistent disk, and
  logical replication. Its permissions live in its queries, not in row-level security. Its query
  and mutation endpoints are TypeScript in practice. It does not fit Cloud Run or a Python backend.
- **Replicache.** Apache-2.0, in maintenance mode, and its repository was archived on 2026-06-10.
  A pull answers the whole view of a client. Every store read is a page
  ([0026](0026-every-store-read-is-a-page.md)), so the two do not fit.
- **ElectricSQL.** Apache-2.0. A shape is one table, and its log has no transaction boundaries, so
  two shapes have no common version. It reads through replication, so it does not apply
  row-level security. It needs a persistent disk, and its docs advise against Cloud Run. Its cloud
  service is winding down.
- **A version from snapshot ids in place of a counter.** `pg_current_snapshot()` takes no lock.
  The browser then compares a change with a snapshot by the visibility rule, not by one number,
  and the stream must hold back each change until every earlier transaction has ended. Electric
  takes its order from the write-ahead log instead. Measure this option first if a tenant's writes
  outgrow the counter.

Figma's LiveGraph left an ordered log for invalidation and a fresh read of each query. Asana's
LunaDb keeps each subscription apart, and is eventually consistent. Only Linear is reported to keep
one version for the whole client, and no primary source confirms it.

## Consequences

If a project adopts this design:

- Two views of one row never disagree, also while a read is late. A second view of a loaded row
  costs no read. An event and a person's mutation cost no read.
- Each write transaction of a tenant waits for the one before it to commit. The tenant's writes per
  second are at most one over the time that each holds the version. A slow write then makes every
  other write of the tenant wait, and each waiting request holds a connection
  ([0034](0034-a-unit-of-work-holds-one-connection.md)).
- The change log grows with each write and needs a retention rule. A tab whose version the log no
  longer holds reads every loaded query again.
- The stream is held open, so it counts against the streams of
  [0023](0023-the-server-admits-each-actor-s-requests-within-a-bound.md), and declares its limits
  under [0028](0028-every-finite-response-has-a-byte-bound.md). While the stream is late, a newer
  read waits. That wait needs a bound, and a read of the log after it.
- Each list read names the range it covers, and the browser repeats the order key of each list it
  shows. A list whose filter only the server can compute needs the server to say which ids it
  covers.
- Rows reach the screen one render before the query's status. A test that reads a status at once,
  such as `hasNextPage`, waits for it.
- A rule for who reads which row inside a tenant applies to the log too, once for each stream.

The template does not adopt it yet. The rule in `frontend.md` already stops the throw. What remains
is a moment that lasts one read. The cost falls on every write and every list of every project.
Reopen it when a project measures event reads past the event read budget, or `429` answers from
them. Reopen it when a screen combines reads that must agree, and one route cannot answer them
together, or when writes must work offline.
