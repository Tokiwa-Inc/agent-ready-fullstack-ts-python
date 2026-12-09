# 0019. The gate counts the reads of each screen's first draw

Date: 2026-10-30

## Status

Accepted.

## Context

`AGENTS.md` says that a screen's first draw is one request. A screen that breaks the rule still
works on a laptop. On a host that adds instances, the reads of one draw reach the backend in the
same moment. A tab that regains focus sends them again.
[deployment.md](../../deployment.md#a-burst-of-requests) says what that costs.

In a project generated from this template, bursts of this kind started new instances, and a
request that waited for one waited the whole cold start. Each screen was fixed after its
incident, and nothing stopped the next screen.

A count of requests did not hold the draw to one request. In the same project, a home screen took
5.6 s in production. Its budget allowed four requests, and it sent them one after another: four
round trips, each after the last answer. One answer was 570 KB, to draw two numbers. It held every
task the tenant ever closed.

The reads of a draw are not visible in the source. A child mounts after its parent's response
and then starts its own query. A lazy route loads its component first. A `beforeLoad` reads
before anything renders. Only a draw shows all of them.

## Decision

- **Each screen has a read budget.** `tests/read-budgets.ts` gives each screen the path it
  visits and the GET requests to the API that its first draw sends. A budget above 1 names
  `because`, and the type of `ReadBudget` asks for it. A screen is a route
  with no children. The project owns the file, and an update does not touch it. A screen that
  only redirects names in `lands` the screen its visit draws. The budget then counts that whole
  draw. A screen behind sign-in never lands on the sign-in screen: `signedIn` signs it in.
- **The budgets name every screen and nothing else.** `tests/first-draw.test.tsx` fails when the
  paths in `tests/read-budgets.ts` differ from the screens that `src/router.tsx` serves. A new
  screen fails the gate until it has a budget.
- **A draw is counted in vitest, against `src/mocks/`.** `readsOf` in `tests/first-draw.tsx`
  builds a new router at the path, with the options of `src/router.tsx`, and a new query client
  from `src/query-client.ts`. The new query client replaces one in the router's context. It
  counts from before the router loads, so a `beforeLoad` read counts. Each check first flushes
  React in `act`. The draw has settled when the router is idle, no query fetches, and no request
  is open, for 150 ms after such a flush. A child that mounts after a response therefore counts,
  also after a render that React slices.
- **The count is exact, and one URL is read once.** The first draw fails when it sends more requests
  or fewer than its budget. The count is the same on each run
  ([0020](0020-a-read-is-current-until-the-next-navigation-focus-or-reconnect.md)), so a change that
  removes a read changes its budget too. It fails when it reads one URL, its query included, in two
  requests. `readsOf` lists the parts of each `GET /reads`.
  [0029](0029-the-reads-that-start-in-one-task-are-one-request.md) sends the reads that start in one
  task as one request.
- **A first draw reads only bounded parts.** A bounded part is a part that answers a page, or whose
  largest size fits the default limit ([0028](0028-every-finite-response-has-a-byte-bound.md)).
  `make openapi` writes them to `BOUNDED_PARTS` in `src/api/parts.ts`, from `openapi.json`: a page
  has a `next`, and a largest size is the `x-largest-size` of the operation. Each lone read of a first draw and each part of
  each `GET /reads` must be one. A budget names each path that is not one in `notBoundedParts`, and
  says why in `because`. The list is exact. A path the draw starts to read fails until the budget
  names it, so a new one shows in the project's own file, where a reviewer sees it, as a higher
  `reads` does. A path the draw stops reading fails until the budget drops it. `openapi.json` names
  no largest size over the default limit.
- **A first draw is one round.** `readsOf` holds the answer of each read until the draw has
  started no request for 150 ms, then answers them all at once. A read that starts after that is
  in the next round. So a round is one step of cause: a read that needs no answer stays in its
  round when its component mounts within that quiet, and a read that needs one is in the next
  round however fast the mock answers. A read that the client cancels while its answer is held
  still counts, and no longer holds the draw open. A read that no handler in `src/mocks/` answers
  fails the draw. A first draw that reads has one round, and one that reads nothing has none. A
  budget names more in `rounds`, and says why in `because`.
  A count of requests alone passes a chain of reads that each wait for the last.
- **Production measures each first draw.** The browser reports each navigation's requests,
  rounds, bytes and time as a `first_draw` event, and the backend adds it to its metrics
  ([0012](0012-traces-and-metrics-leave-over-otlp-to-a-collector-the-deployment-owns.md)). The
  gate counts the draw against mocks. Only production shows how long it takes.
- **A draw holds one row a page.** `readsOf` calls `pageAtMost(1)` from `src/mocks/pages.ts`
  before it draws. A screen that reads the next page by itself then reads one page for each row,
  and its count passes its budget, whatever the seed holds. At `PAGE_MAX` rows a page, the seed
  fits one page, and the same screen passes. Each mock of a list reads `pageRows()`.
  `tests/api/pages.test.ts` reads each list in `PAGES` of `src/api/parts.ts` at one row a page,
  and fails on a mock that answers more. A list whose path takes a parameter is read at the path
  that `pagePaths` in `tests/read-budgets.ts` gives it, and the test fails on one with none.
- **A draw has the providers the app has.** `src/main.tsx` and `readsOf` both put the router
  inside `AppProviders` from `src/app-providers.tsx`, inside the query client's provider. The
  project owns that file. A provider that the project adds there is in each draw too.
- **`signedIn` wraps each draw.** `signedIn` in `tests/signed-in.ts` wraps each draw, and
  gets the path of the screen. The project owns the file. A screen such as a sign-in screen is
  drawn signed out. A project that signs in stores a credential before the draw, and removes it
  in a `finally`. `tests/setup.ts` clears the browser storage only after each file, so a draw
  that throws would otherwise leave the credential for the next draw.
- **A draw runs in a tab without focus.** TanStack Query runs no `refetchInterval` there, so a
  poll never adds a read or a round to a count, however long the held answers make a draw. A
  query with `refetchIntervalInBackground` still polls, and its draw does not settle.
- **A focus reads within the same budget.** After the first draw, `readsOf` reports a focus to
  TanStack Query, takes the focus away again, and counts again. The focus may send fewer requests
  than the budget.
- **A draw that fails is a failure, not a count.** An error in a route, in a render or in a
  query fails the test with that error. A request that no handler in `src/mocks/` answers, or
  that a handler answers with a status of 400 or more, fails it with the method and the path. A
  visit that draws the not-found screen fails it too.
- **A stream is not a read.** `streams` in `tests/read-budgets.ts` lists patterns of the paths
  that hold a stream open. `readsOf` does not count those requests, and does not wait for them.
  A stream's handler in `src/mocks/` answers with a body that stays open. A handler that never
  answers fails `tests/setup.ts`, which waits for each request a test starts.
- **`devtools/check_template.sh` holds the count to its purpose.** It adds a second query to
  `TaskList` that waits for the first answer, and expects the test to fail on the count. With a
  budget of two reads, it expects the same draw to fail on its rounds, and a read that starts
  40 ms later and needs no answer to pass in one round. It drops `/tasks` from
  `BOUNDED_PARTS`, and expects the draw to fail on that path. 0029 names its other mutations.

## Considered options

- **Refuse each route in `UNBOUNDED_ANSWERS` on a first draw.** That list holds a route for a
  string with no `maxLength` the same as for a list that grows with each row. Most of its routes
  answer one row. A page is bounded by `PAGE_BYTES` whatever its strings are.
- **Work out the largest size again in the frontend.** Two walkers of one schema can disagree.
  `openapi.json` carries the size that the backend worked out.
- **A helper that each route's `loader` calls with its reads.** It sets how a screen is written,
  not what its draw sends. The count checks the draw.
- **A Playwright spec that visits each route.** It counts in a real browser. The gate runs no
  browser, so the spec would run nowhere.
- **A conformance rule that allows a fetching query only in a route or in `src/api/`.** It
  controls where a query is written, not how many requests a draw sends. A hook in `src/api/`
  that a child calls passes the rule and sends the same request.
- **A component that reads the cache and never fetches.** With no data in the cache it waits
  for ever, and shows nothing. Give a child the data of the screen's query instead.

## Consequences

- A new screen needs an entry in `tests/read-budgets.ts`, and a screen with parameters needs
  data in `src/mocks/` for the path it visits.
- A screen must draw in jsdom. A browser API that jsdom does not have needs a stand-in in the
  setup of the tests.
- A budget above one is visible in one file, with its reason. A reviewer sees it.
- A read that is not a GET does not count. A screen that reads with a POST is outside the budget.
- A screen is a route with no children. A parent route that draws at its own path, with no index
  route, has no budget.
- A child that waits more than 150 ms of quiet before it reads, for example behind a slow
  `React.lazy`, counts in a later round, or not at all once the last round is answered.
- A read that starts after the answers of a round, but does not use them, counts in the next
  round. Each round adds 150 ms to the draw in the gate.
- The count does not see a section the person opens later. Such a section reads its own data, and
  the rule allows that.
