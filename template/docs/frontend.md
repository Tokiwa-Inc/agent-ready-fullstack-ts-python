# Frontend

Everything `pnpm` touches. [AGENTS.md](../AGENTS.md) holds the rules nothing checks; this is the
detail behind them and behind the rules the gates enforce.

## Layout

```
frontend/
  src/api/            the contract: base.ts, client.ts, types.ts, schema.ts and parts.ts (generated)
  src/mocks/          the second implementation of that contract -- permanent, not a scaffold
  src/mocks/mock-clock.ts the only time the mock layer reads or waits on
  src/mocks/seam.ts   what a spec reaches in mock mode: the worker, http and the clock
  src/components/     UI; ui/ is vendored shadcn, primitives/ is yours
  src/index.css       the @theme block, and the theme utilities
  src/router.tsx      routes
  src/app-providers.tsx the providers around the router -- yours
  src/query-client.ts the query client
  src/client-events.ts reports a failure the browser saw to the backend's log
  src/missing-chunk.ts reloads the tab once when a deploy removed a chunk it asks for
  src/build.ts        reloads the tab at the next navigation once a new build is deployed
  tests/              mirrors src/
  tests/read-budgets.ts the reads each screen's first draw may send -- yours
  tests/signed-in.ts  how the read-budget test signs in -- yours
  e2e/                Playwright; *.live.spec.ts needs a running backend
  e2e/browser.ts      the shared runtime-error fixture and allowClientErrors
  e2e/runtime-errors.ts the runtime-error matcher and count rules
  e2e/page-state.ts     the focus and scroll positions that a failed spec attaches
  e2e/answered-requests.ts the requests a spec started that have no answer yet
  e2e/browser-frames.ts keeps the browser's own frames under a page clock
  e2e/page-clock.ts     refuses a page clock that comes after the page
  e2e/signed-in.ts    how a live spec signs in -- yours
  e2e/mock.ts         how a spec changes a mock answer and moves mock time
  devtools/           the frontend's own gates, and the scanner they share
  devtools/seams.debt.mjs specs that still import test from @playwright/test -- yours
  devtools/clock-reads.mjs your specs and tests that read a clock -- yours
```

`src/mocks/` is the fixture layer every component test runs against. Keep it when the backend
feels real enough.

**A test holds every clock it waits on.** The mock layer reads and waits on time only through
`src/mocks/mock-clock.ts`. Each component test and each end-to-end spec holds that clock, so a
mock move ends only when the test says so: `mockTimePasses(ms)` for one step, `mockMovesFinish()`
for every move. A spec reaches the clock through `mockTimePasses` in `e2e/mock.ts`, and finishes
each move with `mockChanges(page, (seam) => seam.moves.finish(), null)`. `make dev-frontend` runs
the clock on time.

**A spec changes a mock answer through MSW.** `mockChanges` runs a change on the open page, and
`mockChangesFromTheStart` runs it before the worker starts. The change calls
`seam.worker.use(seam.http.get(...))`. The worker answers `/reads` from its own handlers, so the
change reaches a read alone and a read inside a group. A change is sent to the page as text, so it
uses only `seam` and the value it is given. `pnpm run seams` refuses a replacement of
`window.fetch`, a sleep, a decision on what the page holds at one instant, a route in a mock
spec, and a timer or a clock read in `src/mocks/` outside the clock. [adr/template/0041](adr/template/0041-a-test-holds-the-mock-clock-and-changes-a-mock-answer-through-msw.md)
says why.

**A spec waits for the thing that it needs.** A quiet network is no such thing: a service worker
and a later read start after it. The mock seam is on `window.msw` only after the worker answers,
and `mockChanges` waits for it. A spec that needs the drawn app calls `appHasBooted`, and one that
needs the answers to its reads calls `requestsAreAnswered`, both from `e2e/browser.ts`.
`pnpm run seams` refuses `networkidle` in `e2e/`.

**A spec reads a set of elements only after it draws.** `count()`, `all()`, `allInnerTexts()`,
`allTextContents()` and `evaluateAll()` wait for no element. A part that is not drawn yet answers
as an empty set. A menu can open one frame after its click. Assert the set with `toHaveText` or
`toHaveCount`, or read `(await onceDrawn(set))` from `e2e/browser.ts`. Where the set can be
empty, pass the element that draws with it: `onceDrawn(set, card)`. `onceDrawn` waits for one
element, so a set that arrives in parts needs `toHaveCount`. `pnpm run seams` refuses every other
such read in `e2e/`, except inside `expect.poll`.

**One hang guard bounds each test and each wait.** `HANG_GUARD_MS` in `hang-guard.ts` is the
value of `testTimeout`, `hookTimeout` and `expect.poll` in Vitest, of the patience of Testing
Library, and of `timeout` and `expect.timeout` in Playwright. A test outside the page waits with
`eventually` from `tests/eventually.ts`, because `vi.waitFor` ends after 1 s. `pnpm run seams`
refuses a `timeout` of its own, `test.setTimeout`, `test.slow`, `vi.waitFor` and a number as the
third argument of a test. To fail soon while you write a test, pass `--testTimeout` to Vitest or
`--timeout` to Playwright.
[adr/template/0048](adr/template/0048-a-test-gives-no-deadline-to-work-that-must-succeed.md)

**A spec or a test asserts what happened, not how long it took.** `pnpm run seams` refuses
`performance.now`, `process.hrtime` and `process.cpuUsage` in `tests/` and `e2e/`, except in the
files that `devtools/seams.mjs` or `devtools/clock-reads.mjs` names. A name is for a read that
decides no verdict.
[adr/template/0047](adr/template/0047-a-test-judges-the-work-of-a-step-and-not-its-time.md) says why.

**Every end-to-end spec runs through `e2e/browser.ts` or `e2e/signed-in.ts`.** `startClientEvents`
records each error `ClientEvent` into `window.clientEvents` and notifies `window.onClientEvent`,
keeping `first_draw` events separate. The `page` fixture attaches listeners before navigation and
fails teardown on any unexpected `pageerror`, `console.error`, or error `ClientEvent`. A spec that
provokes an error on purpose allows that narrow error with `allowClientErrors(page, ...)`.
`pnpm run seams` refuses direct `test` imports from `@playwright/test` in `e2e/*.spec.ts` unless
listed in `DIRECT_PLAYWRIGHT_SPECS` in `devtools/seams.debt.mjs`.
[adr/template/0044](adr/template/0044-every-end-to-end-spec-runs-through-the-runtime-error-fixture.md)
says why.

At teardown the fixture waits until each request that the page started has an answer. Only then does
it judge the page. So the verdict does not depend on how fast an answer comes, and a page that
navigates as the spec ends does not break the teardown. A request with no answer fails the spec, and
the failure names it. A spec that holds a request on purpose names it with
`leaveUnanswered(page, ...)`.

A page clock in a spec replaces the timers and the dates. It does not replace frames or idle
callbacks: the browser still runs them in its own order, after scroll events. `runFor` therefore
moves the time that a frame reads, and it does not draw a frame.

A spec makes its first call to `page.clock` before `page.goto`. A page cannot clear a timer that it
started before that call: Playwright's `clearTimeout` then does nothing, and the timer fires later.
The fixture of `e2e/browser.ts` refuses a later first call.

Test files in one worker share their modules and one jsdom window. `vitest.config.ts` sets
`isolate: false`. Without it, each file loads again the modules that `tests/setup.ts` imports.
When a worker runs many files, that load is most of the CPU the tests use. `tests/setup.ts`
itself still runs once for each file. A registration it makes on a shared module therefore goes
in `beforeAll` and comes off after the file's last test, or it accumulates once for each file.
After each file, `tests/setup.ts` puts back the shared state that tests commonly change. A file
that changes other shared state puts it back after its last test.

**A component test gets each mock answer late, one at a time.** `tests/answers.ts` holds each answer for
8 turns of the event loop, each after the modules that still load. A mock that answers at once
lets a test pass while its screen still loads: it clicks a control that is disabled, or it
asserts before a read is back. The click does nothing, and the assertion reads an old screen.
So a test waits for the state it needs, such as an enabled control or a text. The delay counts
turns and not time, so it does not change with the load on the machine. Only a harness that
schedules the answers itself runs under `answeringAtOnce`.

## Reading server state

The rules are in [AGENTS.md](../AGENTS.md). This is how the project meets them today.

- **A read stays current until the next navigation, focus or reconnect.** A `useQuery` call that
  mounts, or turns `enabled`, reads again only when its data arrived before the last navigation,
  focus or reconnect, or when this tab invalidated it. The default `staleTime` says the same:
  infinite while the read is current. `followNavigations` notes each of these events, by answers
  rather than by time. `src/main.tsx` calls it once. A navigation that starts while another one
  loads, such as a redirect, starts no new period. `router.invalidate()` counts as a navigation. A
  tab that regains focus reads again every mounted query. Without a stream, these reads are the only
  way a tab learns of a write it did not make. Another person, another tab and a job outside a
  request make such writes. With a fixed `staleTime`, the screen shows their change late. The screen
  does not show that it is late. A section that opens without a navigation can show data as old as
  the last navigation, focus or reconnect. `tests/query-client.test.tsx` holds this.
  [adr/template/0020](adr/template/0020-a-read-is-current-until-the-next-navigation-focus-or-reconnect.md)
  says why.
- **The query cache holds the only copy of server data.** Compute what a screen shows from its
  queries, in the render. Never copy server data into `useState`, a context or a store. A copy
  needs code that keeps it in step with the server. When two reads disagree for a moment, that
  code and the reads can start each other again: a **Cycle**. Show that an action is in progress
  with `useMutationState` or the mutation's own `isPending`, not with a flag in state. A value
  the person types is state of its own, and it is not a copy.
- **Two reads can disagree, and a render plans for it.** Each request reads its own **Snapshot**.
  Each part of one `GET /reads` is a request of its own
  ([adr/template/0029](adr/template/0029-the-reads-that-start-in-one-task-are-one-request.md)).
  A server event reads its queries again a few at a time
  ([adr/template/0030](adr/template/0030-server-events-merge-and-share-a-read-budget.md)). A value
  that a job derives after a write comes later than the write. So one read can name a row that
  another read does not hold yet. A render that throws on that row draws the error screen, and the
  screen stays broken until the person loads it again. So a render draws only the rows that both
  reads hold, and shows that a read is still coming. Where a read gives the version of each source
  it was derived from, the render compares it with the version of its own read of that source, and
  shows that the value waits for its source until the two agree. This is the condition that
  "Fail loudly" in `AGENTS.md` allows: the design plans for it, the screen names it, and the screen
  shows it. A throw stays right for a fact about the code. Each screen that combines reads has a
  component test whose mock answers one read only after the other, and expects the screen to draw.
  [adr/template/0038](adr/template/0038-each-query-keeps-its-own-copy-and-a-render-plans-for-two-reads-that-disagree.md)
  says why the template keeps this in place of one replica at one version, and when to reopen it.
- **A second `useQuery` call of a key shares the read only when it mounts.** A call that turns
  `enabled`, or changes its key, reads again. Give a child the data of the screen's query.
- **A screen's first draw is one request.** `request` in `src/api/client.ts` holds each GET to a
  part, and sends the ones that start in one task as one `GET /reads`. Each call gets the answer
  it would get alone. A GET route is a part when it declares `openapi_extra=PART`, and
  `make openapi` writes the parts to `src/api/parts.ts`. Each read of a first draw is a bounded
  part: a part that answers a page, or whose largest size fits the default limit. A read that needs
  another read's answer is a second round. Its budget names `rounds`, each path that is no bounded
  part in `notBoundedParts`, and the reason in `because`. A read that needs only the
  route's parameters starts in the route's `loader`, in the same task as the others. A section the
  person opens later mounts its own query when it opens. `tests/slow/first-draw.test.tsx` draws each
  screen and expects its requests, rounds and paths that are no bounded part to equal
  `tests/read-budgets.ts`, then counts again on a focus.
  [adr/template/0029](adr/template/0029-the-reads-that-start-in-one-task-are-one-request.md)
  and
  [adr/template/0019](adr/template/0019-the-gate-counts-the-reads-of-each-screen-s-first-draw.md)
  say why.
- **A read again of an unchanged part costs no rows.** `request` holds the answer of each part
  that names a version, and sends that version with its next read. A `304` answers a new copy of
  the kept body.
  [adr/template/0042](adr/template/0042-a-part-answers-304-to-a-caller-that-holds-its-version.md)
  says why.
- **A server event names the sources that changed.** A stream under `src/streams/` calls
  `invalidateSourcesForServerEvent` with them. Each query whose read reaches a part of them goes
  stale, whatever its key, and a shown query reads again. A query reaches a part only through the
  signal its `queryFn` gets: pass that signal to `request`. A read of a GET route that is no part
  names no source: name its key with `invalidateForServerEvent`.
  [adr/template/0030](adr/template/0030-server-events-merge-and-share-a-read-budget.md) says why.
- **A list is read a page at a time.** `TaskList` reads the first page, newest first, in its
  first draw. It reads the page that `next` names when the person clicks "Load more". After a
  read of a page fails, "Load more" reads every page again from the first. A focus, and a
  mutation of the key, read again each page the screen holds, one after another. The read budget
  counts only the first draw, so it does not count these. A list read never asks for every row.
  `src/mocks/store.ts` pages as the backend does. `PAGE_MAX` in `src/mocks/pages.ts` is the
  `maxItems` of `TaskPage.tasks` in `openapi.json`. A mock of a list reads `pageRows()` from that
  module. Each first draw holds one row a page, so a screen that reads every page by itself fails
  its read budget. [adr/template/0026](adr/template/0026-every-store-read-is-a-page.md) says why.
- **A burst costs more than its requests.** Each query that a draw or a focus starts reaches the
  backend at the same moment. An instance serves the ones it takes in turn.
  [deployment.md](deployment.md#a-burst-of-requests) says what that costs on a host that adds
  instances.
- **A read has an outside cause.** `src/query-client.ts` checks each read against the outside
  causes. A navigation, a focus, a reconnect and a person's input each permit one read of each
  key. A person's mutation and a server event permit one read of the keys they name. A key that
  reads again with no cause fails with `CycleStopped`, which names the key. The screen draws it, a
  client event reports it, and nothing retries it. `TaskList` names its key in each mutation's
  `meta.invalidates`, and the mutation cache invalidates it. A stream under `src/streams/` calls
  `invalidateForServerEvent`. `pnpm conformance` refuses an invalidation anywhere else, and a
  mutation that an effect starts.
  [adr/template/0024](adr/template/0024-every-read-has-an-outside-cause.md) says why.
- **Server events merge.** `invalidateForServerEvent` marks matching queries stale. It waits for
  an active read before it starts a trailing read. Events during the trailing read remain pending.
  Inactive queries stay stale until they mount. Completion and reconnect events use the same function.
  An ordinary read canceled before its answer may resume once under the same cause.
  A second cancellation needs a new cause. Mutation grants do not gain a spare continuation.
  Read completion alone permits no read. The returned promise settles when pending active reads settle.
  Handle its rejection at the stream boundary. The query cache also reports query failures.
- **Event reads share a budget.** Pass each query function's `signal` to every API read it starts.
  `tasksApi.list(after, signal)` shows the contract. The transport keeps signaled reads in groups.
  Each event read request, retry, page, and fallback uses one read of the client's budget.
  The budget holds a burst of reads, 2 by default, and refills two each 500 ms. A larger burst
  sends more reads of one event at once. Size it to your admission `in_flight` and your tabs, as
  ADR 0030 says.
  Duplicate paths may consume extra budget before the transport merges them.
  The default policy lives in `src/api/read-budget.ts`. Pass a policy as the second argument to
  `createQueryClient` when deployment measurements require different limits.
  The interval also sets the minimum time between event refreshes of one query.
  Navigation, focus, reconnect and input release reads already waiting for event admission.
  Those reads consume that outside cause. Later events keep the event budget.
  Reads without an event cause do not use the event budget.
  Calls that omit the signal do not use it either. Test actual admitted parts across the whole screen.
  The budget belongs to one query client. It cannot reserve capacity across tabs or actors.
  Keep capacity for other traffic in the server admission limit.
  A canceled refresh rejects with `EventReadCanceled`. Stopping the client rejects with
  `EventRefreshStopped`. A stream may handle these lifecycle reasons without reporting a failure.
  Other errors, including transport aborts, remain failures.
  An admitted event read can resume once after cancellation. A wait canceled before admission
  keeps its allowance. Canceling an admitted continuation needs a new cause.
  Removing the query discards its pending refresh.
  Stop `followNavigations` and clear the old query client when a session ends.
  [adr/template/0030](adr/template/0030-server-events-merge-and-share-a-read-budget.md) states the contract.
- **A failure shows its `said`, and nothing else.** A `Failure` holds a `cause` and the sentence
  the backend declares for it. Pick a mark or a tone by `cause`. Never show an error's own text.
  Draw a failed read or write with the `Failed` primitive. It shows the sentence the server
  declared, or words of its own when the server said none. Give it a retry action only when
  the action is safe to repeat. Use `failureText` in a control that already announces the error.
  Use `LocalRefusal` for instructions the client writes for a person. Never wrap a diagnostic in it.
  The `CRITICAL_SURFACE` primitive gives a group of failure controls its background and corners.
  [adr/template/0031](adr/template/0031-a-stored-failure-reaches-a-person-as-a-declared-cause.md).
- **An open field can hold a value that this build does not know.** A later build wrote it.
  `schema.ts` types the field as `string`. Show such a value as one from a newer version, and act
  on none.
  [adr/template/0036](adr/template/0036-a-build-keeps-a-stored-value-it-does-not-know-and-leaves-it-alone.md).
- **A refusal that names a wait holds every request.** `request` in `src/api/client.ts` reads
  `Retry-After` and refuses every request to the API itself with `Held` until the wait ends. A
  client event still goes out. A read that never reached the server is retried, and so is a read
  that the server asked to wait, after that wait.
- **This project has no stream yet.** A mutation invalidates the keys it made stale, in the tab
  that wrote it. Another tab sees the change when it mounts the screen or regains focus. A screen that
  must show another writer's change sooner needs a stream. A `refetchInterval` under 30 s is not a
  substitute.
- **A backstop is a timed read again.** It catches what a stream did not say. It is never the
  way a screen learns of a change.

## Vendored and generated code — do not tidy

- `src/components/ui/**`, `src/lib/utils.ts` and `public/mockServiceWorker.js` were written by a
  tool. You may change what they *do*; do not reformat them, strip their comments, or restyle
  them to match house rules.
- `src/api/schema.ts` is regenerate-only, like `openapi.json`. A hand edit is a bug.
- `pnpm dlx shadcn add` does not put everything in `src/components/ui`. A block, a chart, a hook
  or a lib file lands in ordinary scanned source and fails `make lint` in shadcn's idiom.
  [AGENTS.md](../AGENTS.md) says what to do.

## Conventions

- **The theme is the only place a colour, a type size or a spacing step is defined.** A hex
  literal, a palette step like `bg-blue-500`, a `text-[13px]`, a `p-[7px]` or an opacity
  modifier like `bg-primary/80` fails `pnpm conformance`. Add a token to `src/index.css`.
  A font size, family, line height or letter spacing is a token too: `pnpm conformance` refuses
  one in a `style={{}}` attribute or a raw declaration in a stylesheet.
- **Icon stroke comes from `--icon-stroke`**, not from the call site.
- **A rule of the project's own goes in `devtools/conformance.rules.mjs`**, never in
  `devtools/conformance.mjs`. The template owns `conformance.mjs`, and an update changes it.
  `RULES` holds two kinds of rule, each with a `name` in kebab-case and a `hint` that says what
  to do instead. Both see the `.ts`, `.tsx` and `.css` files under `src`, except tests (`.test.*`
  and `.spec.*`), `.d.ts` files, the theme files and `conformance.exclude`.
  - A pattern rule, `{ name, files, pattern, hint }`. `files` is a RegExp with neither the `g`
    nor the `y` flag, tested against the path of each file. `pattern` is a RegExp with the `g`
    flag and without the `y` flag. It runs over each line as written, strings and comments
    included, and must match at least one character.
  - A code check, `{ name, hint, find }`. It sees only the `.ts` and `.tsx` files.
    `find(file, code, allow)` gets the code with its strings and comments blanked, and
    `conformance.allow`. It returns `{ index, text }` for each finding. A code check reads any
    other setting itself.

  `pnpm conformance` refuses to run any rule when one has another shape, or takes the name of a
  rule that already exists. A template rule has no switch to turn it off.
- **Code outside a primitive gets its look from primitives and theme utilities.** Outside the
  paths in `conformance.primitives`, `pnpm conformance` refuses a text size, a text colour the
  theme names, a font weight or family, `leading-*`, `tracking-*` and `uppercase`. It also
  refuses `rounded-*`, `shadow-*`, raw `<button>`, `<input>`, `<select>`, `<textarea>`, `<dialog>`
  and `<table>` elements, viewport or scroll utilities (`h-screen`, `h-dvh`, `overflow-*-auto`),
  arbitrary width, height, size or grid tracks without a `--*` variable, numeric or literal
  `z-index` utilities above zero, and inline presentation styles (`color`, `background*`,
  `border*`, `padding*`, `margin*`, `gap`, `zIndex`, `fontWeight`, `textTransform`). Use a
  primitive, or a theme utility: a class a theme file defines with `@utility`, such as `title`,
  `meta` or `failure` in `src/index.css`. A theme utility passes the class rules whatever its
  name. A primitive is still held to the theme.
- **The class rules read class strings, not code.** A class counts in any string in a `.ts` or `.tsx`
  file, so a sentence in a string that says "rounded" counts too. A stylesheet outside the theme
  files is not read for these rules.
- **When the theme resets the spacing scale, a `p-`, `m-`, `gap-` or `space-` step is one the
  theme names.** After `--spacing: initial` (or `--spacing-*: initial`, or `--*: initial`),
  Tailwind generates nothing for any other step of these, and drops it without an error.
  `pnpm conformance` refuses it. `px`, `auto` and a theme variable stay allowed, while bare scale
  steps on `w-`, `h-`, `size-` and `inset-` pass without an arbitrary literal.
- **A finding the project had before a rule existed is conformance debt.**
  `.conformance-debt.json` counts it, by file and rule. A file past its count fails, and so does
  a new file with any finding. `pnpm lint` lowers a count the tree no longer needs, and deletes
  the entry of a file that is gone. A renamed file loses its entry: put its counts under the new
  path. `pnpm conformance:record` counts only the rules the debt does not name yet.
- **A `useEffect` does not fetch.** Server state comes from TanStack Query hooks against
  `src/api/client.ts`. Effects are for synchronising with something outside React.
  `pnpm conformance` refuses a `fetch`, an `await` or a `.then` written in an effect.
- **Some conformance rules run through Biome.** `BIOME_CHECKS` in `devtools/biome-checks.mjs`
  names them. `biome.json` leaves them off, so `biome ci` does not refuse them, and the
  conformance debt counts their findings as it counts the others. `conformance.allow` does not
  apply to them. `react-compiler` sees a setter that an effect calls, a function of the
  component that calls one, and a function whose name starts with `set`. It does not see a
  function from a context or a prop that sets state somewhere else. No check sees that copy.
  `AGENTS.md` forbids it.

  `handler-on-a-non-interactive-element` reports an element whose handler a keyboard cannot
  reach. It reads only the handlers that Biome reads. A reported element passes when each of
  those handlers needs no keyboard route. `onLoad` and `onError` on an `img` or an `iframe`
  answer the resource, not a person. `onFocus` and `onBlur` need no route on any element: an
  element that cannot take focus gets a focus event only from a focused control inside it. A
  hover handler, such as `onMouseEnter`, needs no route beside `onFocus` or `onBlur` on the same
  element. Give the focus handler the effect of the hover handler. A click, a key handler or a
  mouse move keeps the element reported: a container that handles keys is a widget, and says so
  with that widget's role. A spread attribute also keeps it reported, because it can hold any
  handler. The check finds the element with the parser that Vite ships.

  `@biomejs/biome` is held to one version, because a patch release can change what a nursery
  rule finds.
- **A component file is named for what it exports**, in kebab-case: `task-list.tsx` exports
  `TaskList`. The file name is how anything finds a component without reading it, so each
  exported component starts with the file's name. A family shares it: `table.tsx` may export
  `Table` and `TableRow`. The name continues at a capital or a digit, so `tab.tsx` may not export
  `TableRow`. The match ignores case, so `github-screen.tsx` may export `GitHubScreen`. A name in
  capitals only, such as `UNIT`, is a constant and is not checked. To fix a finding, stop
  exporting the component if nothing outside the file uses it. Otherwise give it the file's name
  as a prefix, or move it to its own file.
- **Export a function, not an arrow.** `export function load()`, never
  `export const load = () => …`. A declaration names itself; an assignment does not.
- **A file holds no more non-blank lines than `complexity.maxFileLines`**, JSX included, and
  `pnpm file-length` refuses one past it. Split by what the parts require of a caller. A file
  that must stay whole goes in `complexity.overCap` by name. Biome's own file-length rule cannot
  see JSX and is not the gate.
- Use the `@/` alias for anything under `src/`. TypeScript is `strict`, plus
  `noUncheckedIndexedAccess` and `exactOptionalPropertyTypes`.
- **The worker registration, `src/api/base.ts` and the router basepath all derive from
  `import.meta.env.BASE_URL`**, so the app works under any path prefix.
- **There is no `.env.production`.** Production mode loads no env file, so mock mode is off
  because nothing turns it on. `public/` is copied into every build whatever the mode, so the
  `strip-mock-worker` plugin in `vite.config.ts` covers what no mode can; without it a production
  deploy ships `mockServiceWorker.js` to its own origin.
- **A tab runs the deployed build.** The `name-the-build` plugin in `vite.config.ts` writes
  `build.json` into each build. `src/build.ts` reads it on a focus and when a navigation to
  another path starts, and reloads the tab at the next such navigation when it names another
  build. The development loop does not read it. Do not reload in the middle of what the person
  does: a navigation is the safe moment.
  [adr/template/0025](adr/template/0025-a-tab-learns-of-a-new-build-and-reloads-at-the-next-navigation.md)
  says why.
- **Record a failure through the function `startClientEvents` returns**, never through
  `console`, which biome refuses in `src/`. A client event names a kind, a route template and an
  error class, and never carries a message: an error's message is where a user's input ends up.
- The agent guard blocks writes to any `.env*` file. If one needs to change, say so and let a
  human edit it.
