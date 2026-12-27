# 0044. Every end-to-end spec runs through the runtime-error fixture

Date: 2026-12-15

## Status

Accepted.

## Context

An end-to-end spec asserts what it looks for on the screen. An uncaught error, a `console.error`,
a failed read or write, or a `CycleStopped` ([0024](0024-every-read-has-an-outside-cause.md))
can fire during the run while the element the spec waits for still renders. Without a fixture
that checks runtime errors at teardown, those bugs pass green.

`startClientEvents` in `src/client-events.ts` deduplicates events per page and drops events past
20 when sending to `POST /client-events`. A full-page reload also clears JavaScript memory in the
tab. A spec that inspects only `POST /client-events` or reads the tab after the test misses an
error before a reload or past the send cap.

Existing projects with many specs cannot migrate every direct `@playwright/test` import in one
commit. They need a template-owned seams rule paired with a project-owned list
([0015](0015-the-template-owns-the-mechanism-and-the-project-owns-its-list.md)) so new specs use
the fixture while existing debt shrinks over time.

## Decision

- **`startClientEvents` records every error `ClientEvent` into an inspectable test buffer.**
  `src/client-events.ts` pushes each sanitized error event into `window.clientEvents` (up to 200
  entries per document). It invokes `window.onClientEvent` before deduplicating or capping backend
  posts. `startFirstDraws` writes no `first_draw` event into this buffer or listener.
- **Every end-to-end spec imports `test` and `expect` from `e2e/browser.ts` or `e2e/signed-in.ts`.**
  `e2e/browser.ts` attaches `pageerror`, `console`, and `onClientEvent` via `page.exposeFunction`
  before navigation. At teardown, `RuntimeErrorGuard` in `e2e/runtime-errors.ts` fails the run
  if any unapproved error arrived. `e2e/signed-in.ts` composes `e2e/browser.ts` and re-exports
  `allowClientErrors` and `expect`.
- **The verdict does not depend on when teardown runs.** `finish` in `e2e/browser.ts` waits until
  each request that the page started has an answer (`e2e/answered-requests.ts`). A response that is
  an event stream is an answer, because its body does not end. Only then does `finish` judge the
  page. A spec that passes is torn down only through waits that survive a navigation, because a
  navigation destroys the document that an evaluation runs in. A request with no answer fails the
  spec by name. A spec that holds one on purpose names it with `leaveUnanswered`.
- **A spec that provokes an error on purpose allows that narrow error.** `allowClientErrors`
  requires a concrete string, non-global and non-sticky `RegExp`, predicate, or `ClientEvent`
  field rule. Each rule takes a positive integer `count` that defaults to `1`. A spec that refuses a
  request on purpose sets `count: "every"`, because the number of times the app asks again is
  timing and not behaviour. `count: "every"` allows each occurrence and requires none: the same
  read can travel alone or in a group, and only the group hides its console error. Empty or
  blanket rules raise an error at once.
- **`devtools/seams.mjs` refuses direct `test` imports from `@playwright/test` in `e2e/*.spec.ts`.**
  Type-only imports, `expect`-only imports, and fixture helpers stay allowed. Pending specs live in
  `DIRECT_PLAYWRIGHT_SPECS` in `devtools/seams.debt.mjs`, which `copier.yml` skips once it exists.
  `devtools/seams.mjs` fails when a listed entry disappears or finishes migrating.

## Considered options

- **Monkey-patch `window.fetch` or intercept `POST /client-events` in every spec.** Replacing
  `window.fetch` violates [0041](0041-a-test-holds-the-mock-clock-and-changes-a-mock-answer-through-msw.md)
  and breaks grouped `GET /reads` ([0029](0029-the-reads-that-start-in-one-task-are-one-request.md)).
  Waiting on `POST /client-events` alone misses duplicate events and events past the page cap. It
  also mixes error events with `first_draw` batches on the same endpoint.
- **Judge what arrived when teardown ran.** An answer that comes a moment later is then not judged,
  so one run of a tree passes and the next fails.
- **Refuse an unanswered request at once, without a wait.** A slow answer then fails the spec.
- **Wait for network idle.** It is a quiet period of a fixed length, and Playwright reports it only
  once for each document.
- **Check `window.clientEvents` only at teardown.** A reload or navigation wipes `window.clientEvents`,
  and a failing test that closes the page leaves no window to read. `page.exposeFunction` streams
  each `ClientEvent` to the Node guard across reloads before teardown runs.
- **Ignore `CycleStopped` or grouped `GET /reads` part failures unless React throws.** A part
  inside `GET /reads` answers its own `500` inside a `200` group response, and `CycleStopped`
  stops a silent read loop. Recording both in `src/client-events.ts` surfaces them in every spec.
- **One global switch to disable error checks per file or per spec.** A blanket switch hides new
  unrelated errors added later. Narrow per-test matchers and counts keep unexpected errors fatal.

## Consequences

- Every clean end-to-end spec fails at once when an unapproved `pageerror`, `console.error`, or
  error `ClientEvent` occurs anywhere in the test, including before a reload.
- The guard sees no work that the app has not started when the spec ends, such as a timer that has
  not fired. A spec asserts the result of that work, or the guard does not judge it.
- A spec that ends while a request is held fails, until it names that request.
- Adding a new spec that imports `test` from `@playwright/test` fails `make lint`.
- Downstream projects adopt the fixture incrementally by listing legacy specs in
  `devtools/seams.debt.mjs` and deleting entries as they migrate.
