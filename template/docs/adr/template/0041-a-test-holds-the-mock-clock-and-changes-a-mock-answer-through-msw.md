# 0041. A test holds the mock clock and changes a mock answer through MSW

Date: 2026-12-09

## Status

Accepted.

## Context

`AGENTS.md` says that a test that passes on one run of a tree and fails on another is a bug. It
gave no way to keep an end-to-end spec from waiting on time it does not control, or from
changing an answer that a group of reads ([0029](0029-the-reads-that-start-in-one-task-are-one-request.md))
then carries past it.

A project generated from this template ran its mock moves, such as a build or a merge, on the
wall clock in its end-to-end specs, while its component tests held the same clock. Its suite of
1151 specs was run with each move at its time, then at 0 ms, then at 60 s. 12 specs failed at
0 ms. Each asserted a state that lasted only while a move ran. 110 specs, in 40 files, failed at
60 s. Each passed only because a move ended on its own. At 0 ms the suite took 14% less time.

The same project named a spec flaky about 40 times in two days. 17 of those were one spec whose
page-wide text matched a second element about 230 ms after the first. One was a spec that
replaced `window.fetch` to change the answer of one read. When that read was inside a group of
reads, the change did not apply. 17 files in that project replaced `window.fetch`, each in its
own way. 4 of them changed a read that a group can carry.

## Decision

- **The mock layer reads and waits on time only through `src/mocks/mock-clock.ts`.** `mockNow`
  is its time, and `mockAfter` starts a mock move. `devtools/seams.mjs` refuses `setTimeout`,
  `setInterval`, `Date.now`, `performance.now` and `new Date()` elsewhere under `src/mocks/`.
- **Every test holds the mock clock.** `tests/setup.ts` holds it before each component test. The
  end-to-end bundle that `pnpm build:e2e` builds holds it from its start. A held clock runs no
  move until the test passes its time with `mockTimePasses(ms)`, or finishes each move with
  `mockMovesFinish`. `make dev-frontend` keeps the wall clock, so a person sees a move end after
  its time.
- **A spec changes a mock answer with `worker.use`.** In mock mode, `src/mocks/seam.ts` puts the
  worker, `http`, `HttpResponse` and the clock on `window.msw`. `mockChanges` in `e2e/mock.ts`
  runs a change on the open page. `mockChangesFromTheStart` runs it before the worker starts. The
  answer of `/reads` comes from the worker's own handlers, so a change reaches a read alone and a
  read inside a group.
- **A page clock leaves frames to the browser.** Playwright's `page.clock` replaces
  `requestAnimationFrame` with a timer, and each of its methods does so. A frame can then run
  between a scroll and its scroll event, which no browser does. `e2e/browser-frames.ts` keeps the
  browser's frames and idle callbacks, and gives each frame the time of the clock.
  `e2e/browser.spec.ts` holds this.
- **`devtools/seams.mjs` refuses every other way.** In `e2e/` it refuses a replacement of
  `window.fetch` and `waitForTimeout`. In a spec that is not `*.live.spec.ts` it refuses
  `page.route`, `context.route` and `routeFromHAR`. A live spec has no mock layer, so it routes.

## Considered options

- **Playwright's `page.clock`.** It replaces each timer of the browser context, including
  `requestAnimationFrame`, so a spec must move time for every delay of the app as well as for the
  mock. Its documentation does not say that it reaches a service worker. It stays the tool for a
  spec about time itself, such as a relative stamp.
- **`@msw/playwright`.** Its handlers run in the Playwright process through `page.route`, so a
  change is a plain function and the clock is a plain call. The handlers of `src/mocks/` import
  `import.meta.env`, which only Vite gives. The package is below 1.0, its 0.7 needs MSW 3, and it
  documents no server-sent events. It is the next step when those change.
- **A wrapper of `window.fetch` that knows about groups.** It works, but it repeats the answer of
  `/reads` that the worker already gives, and each spec still writes its own wrapper.
- **A longer timeout, or a retry.** Each one hides the race and keeps the spec.
- **A random delay on each mock answer, from a seed.** It finds a race sooner, but only by
  making more runs fail. Holding the clock removes the race.

## Consequences

- A spec that asserts a state in the middle of a move sees it until the spec ends the move.
- A spec that needs a move to end says so. A move never ends on its own in a test.
- The suite does not wait on the length of a mock move.
- A mock that needs time imports the clock. A spec that needs a different answer writes a handler.
