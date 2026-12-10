import type { QueryClient } from "@tanstack/react-query";
import type { AnyRouter } from "@tanstack/react-router";
import type { FirstDraw } from "@/api/types";

export type Timing = Pick<
  PerformanceResourceTiming,
  "name" | "startTime" | "responseEnd" | "encodedBodySize"
>;

export type Timings = {
  since: (start: number) => readonly Timing[];
  forget: (before: number) => void;
};

export type FirstDrawSources = {
  router: AnyRouter;
  queryClient: QueryClient;
  timings: Timings;
  now: () => number;
  send: (draw: FirstDraw) => void;
};

export const QUIET_MS = 150;

export const LONGEST_DRAW_MS = 60_000;

export const MOST_REQUESTS = 1000;

export const MOST_BYTES = 2 ** 30;

export const MOST_MILLISECONDS = 600_000;

export const ROUTE_ID = /^[A-Za-z0-9_$./(){}-]{1,200}$/;

export function roundsOf(timings: readonly Timing[]): number {
  const ordered = [...timings].sort((one, other) => one.startTime - other.startTime);
  const placed: { end: number; round: number }[] = [];
  for (const timing of ordered) {
    const before = placed.filter((earlier) => earlier.end <= timing.startTime);
    placed.push({
      end: timing.responseEnd,
      round: 1 + Math.max(0, ...before.map((earlier) => earlier.round)),
    });
  }
  return Math.max(0, ...placed.map((one) => one.round));
}

export function drawOf(
  route: string,
  started: number,
  resolved: number,
  timings: readonly Timing[],
): FirstDraw {
  const ended = Math.max(resolved, ...timings.map((timing) => timing.responseEnd));
  const bytes = timings.reduce((sum, timing) => sum + timing.encodedBodySize, 0);
  return {
    kind: "first_draw",
    route,
    requests: Math.min(MOST_REQUESTS, timings.length),
    rounds: Math.min(MOST_REQUESTS, roundsOf(timings)),
    bytes: Math.min(MOST_BYTES, bytes),
    milliseconds: Math.min(MOST_MILLISECONDS, Math.round(ended - started)),
  };
}

function screenOf(router: AnyRouter): string {
  const screen = router.state.matches.at(-1);
  if (screen === undefined) throw new Error("a first draw resolved no route");
  if (!ROUTE_ID.test(screen.routeId)) {
    throw new Error(`the route id ${screen.routeId} is no route a first draw can name`);
  }
  return screen.routeId;
}

export function measureFirstDraws({
  router,
  queryClient,
  timings,
  now,
  send,
}: FirstDrawSources): () => void {
  let started = 0;
  let drawing = true;
  let resolved: number | undefined;
  let quiet: ReturnType<typeof setTimeout> | undefined;
  let longest: ReturnType<typeof setTimeout> | undefined;

  const finish = () => {
    clearTimeout(quiet);
    clearTimeout(longest);
    if (resolved === undefined) throw new Error("a first draw finished before its route resolved");
    const ended = now();
    const read = timings.since(started).filter((timing) => timing.responseEnd <= ended);
    send(drawOf(screenOf(router), started, resolved, read));
    timings.forget(ended);
    drawing = false;
    resolved = undefined;
  };
  const settle = () => {
    clearTimeout(quiet);
    if (resolved !== undefined && queryClient.isFetching() === 0) {
      quiet = setTimeout(finish, QUIET_MS);
    }
  };
  const stops = [
    router.subscribe("onBeforeLoad", () => {
      if (resolved !== undefined) finish();
      if (!drawing) started = now();
      drawing = true;
    }),
    router.subscribe("onResolved", () => {
      resolved = now();
      clearTimeout(longest);
      longest = setTimeout(finish, LONGEST_DRAW_MS);
      settle();
    }),
    queryClient.getQueryCache().subscribe(settle),
  ];
  return () => {
    clearTimeout(quiet);
    clearTimeout(longest);
    for (const stop of stops) stop();
  };
}

export function countsAsARead(entry: Timing, api: URL, skipped: readonly string[]): boolean {
  const asked = new URL(entry.name);
  const base = api.pathname.replace(/\/+$/, "");
  if (asked.origin !== api.origin || !asked.pathname.startsWith(`${base}/`)) return false;
  return !skipped.includes(asked.pathname.slice(base.length));
}

export function apiTimings(api: URL, skipped: readonly string[]): Timings {
  let seen: PerformanceResourceTiming[] = [];
  let floor = 0;
  const take = (entries: PerformanceEntryList) => {
    const counted = (entries as PerformanceResourceTiming[]).filter(
      (entry) =>
        entry.initiatorType === "fetch" &&
        entry.startTime >= floor &&
        countsAsARead(entry, api, skipped),
    );
    seen = [...seen, ...counted].slice(-MOST_REQUESTS);
  };
  const observer = new PerformanceObserver((list) => take(list.getEntries()));
  observer.observe({ type: "resource", buffered: true });
  return {
    since: (start) => {
      take(observer.takeRecords());
      return seen.filter((timing) => timing.startTime >= start);
    },
    forget: (before) => {
      floor = before;
      seen = seen.filter((timing) => timing.startTime >= before);
    },
  };
}
