# 0030. Server events merge and share a read budget

Date: 2026-11-08

## Status

Accepted.

## Context

An event names state that changed. It does not require a separate copy of that state.
Repeated invalidation can cancel a query without canceling its transport.
The browser then sends reads whose answers the query cache no longer uses.
Grouping reads from one browser task does not merge events from later tasks.
One active read per query still permits excessive traffic when reads finish quickly.
One event can also change many query keys.

## Decision

`src/event-refresh.ts` keeps one pending change and one shared completion promise per query.
It waits for an active read before it starts another read.
A new observer can consume a pending event cause while respecting the same spacing policy.
An event after the next read starts leaves a pending change for a trailing read.
An event during the trailing read does the same.
A full read that answers, with data or a failure, covers every change before it started,
whatever its cause. A canceled read covers nothing.
Overlapping keys match each query once.
An inactive query stays stale and holds one event permit for its next read.
A next-page read does not consume the event cause for a full refresh.
If pagination cancels a mount refresh with no pending drain, the query stays stale.
The next full read consumes its remaining permit.
Removing a query discards its pending work.

A server event may name the stored sources that changed instead of query keys.
Each part names its sources with `sources(...)` in `app/reads.py`, and `openapi.json` carries them
as `x-source`. `make openapi` writes `SOURCES` in `src/api/parts.ts`: the parts that read each
source. `src/api/part-readers.ts` records which query read which part, from the signal of the read.
`invalidateSourcesForServerEvent` in `src/query-client.ts` makes each such query stale, whatever its
key: one whose read that answered last reached a part of the source, or whose read that runs now has
sent one. A query that reaches no part of the source is left. A `queryFn` passes its own signal to
`request`, or its reads reach no part. A
read of a GET route that is no part names no source, so a stream names its key. A source that no
part names fails at once. `make openapi` fails on an `x-source` on any operation but a part's GET,
or one that is not a list of distinct names. `tests/reads/test_sources.py` fails on a part
that names no source, unless `NOT_SOURCED_YET` names it. `tests/source-events.test.ts` holds this.

`src/query-client.ts` spends one event permit when a read starts.
It does not accumulate permits for repeated events.
Completing a read grants no permit.
A failed refresh rejects the completion promise when no newer event remains.
A newer event can cause another read after a failure. The query cache reports the failure.
The existing bounded retry policy still applies to a request that never reached the server.

`src/api/read-budget.ts` holds a separate budget for each query client.
Its policy is a bucket of reads. It refills `readsPerInterval` reads each `intervalMs`, up to
`burst` reads. An event read starts when the bucket holds a read, and waits for a refill when it
does not. Unused capacity accumulates up to the burst, and no further.
The default burst is 2 reads. Every tab of an actor gets one event at the same moment.
Server admission counts each part of those reads against the actor.
One tab's event group has the smaller of `burst` and `part_concurrency` parts in flight at once.
`part_concurrency` is 4, in `app/read_limits.py`. The tabs together must stay within `in_flight`,
which is 8. With a burst of 2, four tabs fit. With a burst of 4 or more, two tabs fit.
`in_flight` stays under the database pool, as ADR 0023 says, so a project cannot raise it freely.
A project that knows its tabs and its `in_flight` raises `burst` to fit them.
When the budget is full, one event that makes up to `burst` queries stale sends their reads at
once. The transport groups the reads of part paths. A storm of events averages the refill rate.
The interval also spaces the event refreshes of each query.
An independent outside cause releases reads already waiting for event admission. Navigation,
focus, reconnect and input must not wait behind old event traffic. Those queued reads now have
that outside cause. This does not add budget for later events, or start a read by itself.
A read that a person's mutation starts takes any pending event permit for that key.
It uses the mutation grant without waiting for event capacity.
A later mount of an inactive key still uses the event budget.
`createQueryClient` accepts a policy as its second argument.
The default policy leaves capacity below the reported platform incident rate for other work.
It is a starting policy, not proof of sufficient capacity for a deployment.

Each query function forwards its `AbortSignal` to each API read.
The transport charges requests before grouping. Each retry, page, and fallback also uses the budget.
Duplicate paths can consume extra budget before grouping merges them.
Reads without an event cause and calls without the signal remain outside this event budget.
The server still enforces actor admission across clients and tabs.

`src/api/client.ts` keeps signaled reads eligible for grouping.
Canceling one consumer rejects that consumer and preserves the other consumers.
Canceling every consumer aborts shared transport.
Consumers remain attached until their response bodies finish.
Event groups from different query clients stay separate.
Cancellation does not become `Unreached` and does not trigger a network retry.
Explicit cancellation without a newer cause rejects the refresh promise, even with old cached data.
A replacement read can complete the same pending refresh. A newer event remains a cause.
Its event cause can resume once after an admitted read is canceled. Canceling that admitted
continuation needs a new cause. A wait canceled before budget admission retains its allowance;
it has sent no read. Continuation identity distinguishes that retained cause from a newer event.
Removing the query discards its pending refresh instead of reporting cancellation.
Stopping `followNavigations` aborts pending event work and its scoped transport.
It restores active event queries to idle without reporting cancellation as a query failure.
Session teardown also clears the old query client.

Streams own event mapping. Completion and reconnect supply explicit causes through the same API.
Streams handle the returned promise's rejection.
`tests/event-refresh.test.ts` checks final state, concurrency, failures, and aggregate event reads.
`tests/event-refresh-replaced.test.ts` checks an event read that a read of another cause replaces.
`tests/api/read-cancellation.test.ts` checks shared cancellation and fallback accounting.
`tests/api/read-budget.test.ts` checks the burst, the refill and the outside cause.

## Considered options

- `cancelRefetch: false` alone loses changes that occur during a read.
- A timer without a pending change can lose final completion or create reads without a cause.
- One active read per query does not limit fast reads or changes across many keys.
- Counting outer HTTP requests hides the admission cost of grouped parts.
- A sliding window with no burst sends the reads of one event two at a time. One event that makes
  12 queries stale then kept a screen waiting 2.5 s.
- One grant for each server event, whatever its reads, lets a storm of events send reads at the
  rate of the events times their queries. 16 queries and an event every 50 ms sent 32 reads a
  second, above the default server admission.
- A default burst of 8 or 16 lets one event send many reads at once from each tab. Three tabs
  of one actor then have 12 parts in flight, over the `in_flight` of 8. The server answers some
  parts `429`, the client does not retry them, and every request of the tab waits.
- A client budget cannot enforce a shared actor limit across tabs and processes.

## Consequences

Event refresh can wait behind other event reads.
An event that makes more queries stale than the burst sends the rest at the refill rate.
Projects must forward query signals and measure all admitted traffic under their server limits.
Local tests prove the mechanism. Platform integration tests must prove event mapping and deployment capacity.
