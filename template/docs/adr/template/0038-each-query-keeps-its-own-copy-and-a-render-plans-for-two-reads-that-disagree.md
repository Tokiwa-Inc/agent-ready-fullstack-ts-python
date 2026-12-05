# 0038. Each query keeps its own copy, and a render plans for two reads that disagree

Date: 2026-12-05

## Status

Accepted.

## Context

Each TanStack Query entry is its own copy of server data, from its own moment. Each part of one
`GET /reads` reads its own snapshot
([0029](0029-the-reads-that-start-in-one-task-are-one-request.md),
[0033](0033-a-request-reads-one-snapshot-until-it-writes-and-sends-each-statement-once.md)). A server
event reads its queries again, a few at a time
([0030](0030-server-events-merge-and-share-a-read-budget.md)). A value that a job derives after a
write comes later than the write. So two reads of one screen can answer from two moments.

A project generated from this template had 11 screens that threw in that case. The error screen
stayed until the person loaded the page again. Two screens did not recover until a job ran again.

A sync engine removes the two moments between two reads. The browser keeps one replica at one
version, and the server sends an ordered log of changes. A derived value still comes later than
its sources: its row has the version of the job's write. So a render plans for that case either
way. The template lacks three things that a replica needs:

- **A version in commit order for each tenant.** `seq` in `audit_events` comes from a sequence, and
  a sequence does not follow commit order.
- **A change log with the new state of each row.** A row event of
  [0017](0017-the-database-records-every-write-and-the-request-layer-every-request.md) names the
  keys and the columns. It does not hold the values.
- **A version on each read and on each row.** Without it, the browser cannot tell an older read
  from a newer one.

## Decision

- **Each query keeps its own copy of server data.** The query cache holds the only copy. A render
  computes what a screen shows from its queries. The rule "The query cache holds the only copy of
  server data" in [frontend.md](../../frontend.md) holds it. A copy outside the cache and its reads
  can start each other again. `CycleStopped` in `src/query-client.ts` stops that read.
- **Two reads can disagree, and a render plans for it.** A render draws only the rows that both
  reads hold, and shows that a read is still coming. Where a read gives the versions of its
  sources, the render compares them and shows that the value waits for its source. This is the
  condition that "Fail loudly" in `AGENTS.md` allows. The rule "Two reads can disagree, and a
  render plans for it" in `frontend.md` holds it. The example screen reads one query, so the rule
  binds a project's own screens. Each screen that combines reads has a component test whose mock
  answers one read after the other.
- **A server event and a mutation read again.** `invalidateForServerEvent` in
  `src/query-client.ts` reads again each query that an event names, under the budget of 0030. A
  mutation reads again the keys of its `meta.invalidates`.

## Considered options

- **One replica at one version.** A prototype on the example resource, rendered at template 0.127.0,
  measured it. Two rows drawn on one screen never showed two moments, across a server event or
  across two parts of one group. An event cost 0 reads in place of one part for each query it
  names. A mutation cost 0 reads in place of 1. A replica of our own added 1.5 kB of gzip to
  141.8 kB. On TanStack DB it added 80.1 kB. The cost is on the server. A counter for each tenant
  makes the tenant's write transactions take turns. A tenant's writes per second are then at most
  one over the time that each write holds the counter. On Postgres 17, with `pgbench` on a laptop,
  where a write is an insert in one transaction, and its time includes its wait for the counter:

  | Writers at once | Plain insert | Counter for one tenant | Counter for each of 100 tenants |
  |---|---|---|---|
  | 1 | 842 a second | 642 a second | 537 a second |
  | 8 | 3,955 a second | 975 a second, 8 ms for each write | 2,896 a second |
  | 32 | 6,394 a second | 783 a second, 41 ms for each write | 5,101 a second |

  A write that holds the counter for 20 ms let 8 writers do 33 writes a second. A slow write makes
  every other write of the tenant wait, and each waiting request holds a connection
  ([0034](0034-a-unit-of-work-holds-one-connection.md)). The change log also needs a retention
  rule. A tab whose version the log no longer holds reads every loaded query again. The stream
  counts against the streams of
  [0023](0023-the-server-admits-each-actor-s-requests-within-a-bound.md). While the stream is late,
  a newer read waits, and that wait needs a bound. Each list read must name the range of its order
  key that it covers. A list whose filter only the server can compute needs the server to name its
  ids. Figma's LiveGraph and Asana's LunaDb keep a copy for each query, and read it again on
  invalidation, as this record does. Only Linear is reported to keep one version for the whole
  client, and no primary source confirms it.
- **A version from snapshot ids in place of a counter.** `pg_current_snapshot()` takes no lock. The
  browser then compares a change with a snapshot by the visibility rule, not by one number. The
  stream must hold back each change until every earlier transaction has ended. Nobody measured it.
  Measure it first when this record opens again.
- **A version on each read, with today's cache.** A screen sees that two reads disagree, and does
  not prevent it. To agree, the older read reads again. Under steady writes the new answer is newer
  again, so it can chase without end.
- **One snapshot for each `GET /reads`.** `pg_export_snapshot` holds the exporting connection until
  the last part imports it. That is the pool lock that 0034 forbids. It does not help an event or a
  derived value.
- **TanStack DB.** At 1.0 rc. A sync transaction is atomic inside one collection, and nothing is
  atomic across collections. The prototype got one moment only because one collection held every
  kind. It brings no version order and no permissions. It adds joins, and an on-demand mode that
  pushes a filter, an order and a limit down to the read.
- **Zero.** It needs `zero-cache`, a Node service with a persistent disk. Its permissions live in
  its queries, not in row-level security. Its query and mutation endpoints are TypeScript in
  practice. It does not fit Cloud Run or a Python backend.
- **Replicache.** Its repository was archived on 2026-06-10. A pull answers all the data of a
  client, and every store read is a page ([0026](0026-every-store-read-is-a-page.md)).
- **ElectricSQL.** A shape is one table, and its log has no transaction boundaries, so two shapes
  have no common version. It reads through replication, so it does not apply row-level security.
  It needs a persistent disk, and its docs advise against Cloud Run. Its cloud service is winding
  down.

## Consequences

- A screen can show two moments for as long as one read is late. It does not throw.
- A derived value can lag its sources until its job runs. The screen shows that it waits.
- A server event costs one read of each query it names, and a mutation costs one read.
- Reopen this record when a project measures event reads past the event read budget, or `429`
  answers on those reads. Reopen it when a screen combines reads that must agree and one route
  cannot answer them together, or when writes must work offline.
