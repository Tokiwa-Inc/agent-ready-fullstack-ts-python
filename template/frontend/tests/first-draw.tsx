import { focusManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRouter,
  RouterProvider,
  rootRouteId,
} from "@tanstack/react-router";
import { act, getConfig, render } from "@testing-library/react";
import { getResponse, HttpResponse, http, RequestHandler } from "msw";
import { API_BASE_URL } from "@/api/base";
import { patternOf } from "@/api/client";
import { BOUNDED_PARTS } from "@/api/parts";
import { AppProviders } from "@/app-providers";
import { server } from "@/mocks/node";
import { pageAtMost } from "@/mocks/pages";
import { createQueryClient, followNavigations } from "@/query-client";
import { router } from "@/router";
import { answeringAtOnce } from "./answers.ts";

export type ReadBudget =
  | { visit: string; reads: 1; rounds?: never; notBoundedParts?: never; lands?: string }
  | {
      visit: string;
      reads: number;
      rounds?: number;
      notBoundedParts?: readonly string[];
      because: string;
      lands?: string;
    };

export type DrawnRead = { line: string; urls: string[]; round: number };

export type Reads = { landed: string; firstDraw: DrawnRead[]; afterFocus: DrawnRead[] };

type AppRouter = typeof router;

type RequestEvent = { request: Request; requestId: string };

type ResponseEvent = RequestEvent & { response: Response };

const QUIET_MS = 150;

const FLUSH_MS = 20;

const BOUNDED = BOUNDED_PARTS.map(patternOf);

export function roundsOf(reads: readonly DrawnRead[]): number {
  return Math.max(0, ...reads.map((read) => read.round));
}

export function roundsIn(budget: ReadBudget): number {
  if ("rounds" in budget && budget.rounds !== undefined) return budget.rounds;
  return Math.min(1, budget.reads);
}

export function notBoundedPartsIn(budget: ReadBudget): string[] {
  if (!("notBoundedParts" in budget) || budget.notBoundedParts === undefined) return [];
  return [...budget.notBoundedParts].sort();
}

export function notBoundedPartsOf(reads: readonly DrawnRead[]): string[] {
  const paths = reads.flatMap((read) => read.urls.map((url) => url.replace(/\?.*$/s, "")));
  return [...new Set(paths.filter((path) => !BOUNDED.some((part) => part.test(path))))].sort();
}

export function screens(): string[] {
  return Object.values(router.routesById)
    .filter((route) => route.children === undefined)
    .map((route) => route.fullPath);
}

function contextFor(queryClient: QueryClient): AppRouter["options"]["context"] {
  return Object.fromEntries(
    Object.entries(router.options.context ?? {}).map(([name, value]) => [
      name,
      value instanceof QueryClient ? queryClient : value,
    ]),
  ) as AppRouter["options"]["context"];
}

function failureOf(visited: AppRouter, visit: string, failures: unknown[]): unknown {
  const [first] = failures;
  if (first !== undefined) {
    return first;
  }
  const { matches } = visited.state;
  const failed = matches.find((match) => match.status === "error");
  if (failed !== undefined) {
    return failed.error;
  }
  if (matches.some((match) => match.status === "notFound")) {
    return new Error(`${visit} draws the not-found screen`);
  }
  return undefined;
}

function flushed(): Promise<void> {
  return act(() => new Promise<void>((resolve) => setTimeout(resolve, FLUSH_MS)));
}

function phaseOf(
  visited: AppRouter,
  queryClient: QueryClient,
  recorder: Recorder,
): "waiting" | "idle" | "busy" {
  const { size } = recorder.open;
  if (recorder.held() > 0 && size === recorder.held()) return "waiting";
  const idle =
    visited.state.status === "idle" &&
    !visited.state.isLoading &&
    queryClient.isFetching() === 0 &&
    size === 0;
  return idle ? "idle" : "busy";
}

async function settled(
  visited: AppRouter,
  visit: string,
  queryClient: QueryClient,
  recorder: Recorder,
  failures: unknown[],
): Promise<void> {
  const patience = getConfig().asyncUtilTimeout;
  const started = performance.now();
  let begun = -1;
  let quietSince = started;
  for (;;) {
    await flushed();
    const failure = failureOf(visited, visit, failures);
    if (failure !== undefined) {
      throw failure;
    }
    const phase = phaseOf(visited, queryClient, recorder);
    const now = performance.now();
    if (recorder.begun() !== begun || phase === "busy") {
      begun = recorder.begun();
      quietSince = now;
    }
    if (now - quietSince >= QUIET_MS) {
      if (phase === "idle") return;
      recorder.release();
      quietSince = now;
    }
    if (now - started > patience) {
      throw new Error(
        `the draw did not settle: router ${visited.state.status}, ` +
          `${queryClient.isFetching()} queries fetching, open: ${[...recorder.open.values()].join(", ")}`,
      );
    }
  }
}

type Recorder = {
  open: Map<string, string>;
  begun: () => number;
  held: () => number;
  release: () => void;
  takeReads: () => DrawnRead[];
  stop: () => void;
};

function readOf(url: URL, api: string, round: number): DrawnRead {
  const relative = url.href.slice(api.length);
  const parts = url.searchParams.getAll("part");
  if (url.pathname === new URL(`${api}/reads`).pathname) {
    return { line: `GET ${url.pathname} [${parts.join(", ")}]`, urls: parts, round };
  }
  return { line: `GET ${url.pathname}${url.search}`, urls: [relative], round };
}

type Holder = {
  count: () => number;
  releases: () => number;
  release: () => void;
  drop: (requestId: string) => void;
  newDraw: () => void;
};

function holdAnswers(api: string, open: Map<string, string>, failures: unknown[]): Holder {
  let held = new Map<string, () => void>();
  let releases = 0;
  const holding = http.get(/.*/, async ({ request, requestId }) => {
    if (request.url.startsWith(api) && open.has(requestId)) {
      await new Promise<void>((resolve) => held.set(requestId, resolve));
    }
    const others = server
      .listHandlers()
      .filter((handler): handler is RequestHandler => handler instanceof RequestHandler)
      .filter((handler) => handler !== holding);
    const answer = await getResponse(others, request);
    if (answer !== undefined) return answer;
    failures.push(
      new Error(`no handler in src/mocks answers GET ${new URL(request.url).pathname}`),
    );
    return HttpResponse.error();
  });
  server.use(holding);
  return {
    count: () => held.size,
    releases: () => releases,
    release: () => {
      const answering = [...held.values()];
      held = new Map();
      releases += 1;
      for (const answer of answering) answer();
    },
    drop: (requestId) => {
      held.get(requestId)?.();
      held.delete(requestId);
    },
    newDraw: () => {
      releases = 0;
    },
  };
}

function recordRequests(streams: readonly RegExp[], failures: unknown[]): Recorder {
  const api = new URL(API_BASE_URL, window.location.href).href;
  const open = new Map<string, string>();
  const reads: DrawnRead[] = [];
  const holder = holdAnswers(api, open, failures);
  let begun = 0;
  const pathOf = (request: Request) => `${request.method} ${new URL(request.url).pathname}`;

  const started = ({ request, requestId }: RequestEvent) => {
    if (streams.some((stream) => stream.test(new URL(request.url).pathname))) {
      return;
    }
    open.set(requestId, pathOf(request));
    const abandoned = () => {
      open.delete(requestId);
      holder.drop(requestId);
    };
    if (request.signal.aborted) abandoned();
    else request.signal.addEventListener("abort", abandoned, { once: true });
    begun += 1;
    if (request.method === "GET" && request.url.startsWith(api)) {
      reads.push(readOf(new URL(request.url), api, holder.releases() + 1));
    }
  };
  const ended = ({ requestId }: { requestId: string }) => {
    open.delete(requestId);
  };
  const unanswered = ({ request }: RequestEvent) => {
    failures.push(new Error(`no handler in src/mocks answers ${pathOf(request)}`));
  };
  const answered = ({ request, response }: ResponseEvent) => {
    if (response.status >= 400) {
      failures.push(new Error(`${pathOf(request)} answered ${response.status}`));
    }
  };
  const ending = ["request:end", "request:unhandled", "unhandledException"] as const;

  server.events.on("request:start", started);
  server.events.on("request:unhandled", unanswered);
  server.events.on("response:mocked", answered);
  for (const event of ending) {
    server.events.on(event, ended);
  }
  return {
    open,
    begun: () => begun,
    held: holder.count,
    release: holder.release,
    takeReads: () => {
      holder.newDraw();
      return reads.splice(0);
    },
    stop: () => {
      holder.release();
      server.events.removeListener("request:start", started);
      server.events.removeListener("request:unhandled", unanswered);
      server.events.removeListener("response:mocked", answered);
      for (const event of ending) {
        server.events.removeListener(event, ended);
      }
    },
  };
}

export function readsOf(visit: string, streams: readonly RegExp[]): Promise<Reads> {
  return answeringAtOnce(() => readsAsDrawn(visit, streams));
}

async function readsAsDrawn(visit: string, streams: readonly RegExp[]): Promise<Reads> {
  pageAtMost(1);
  const failures: unknown[] = [];
  const queryClient = createQueryClient((_kind, error) => failures.push(error));
  const defaults = queryClient.getDefaultOptions();
  queryClient.setDefaultOptions({ ...defaults, queries: { ...defaults.queries, retry: false } });
  const visited = createRouter({
    ...router.options,
    history: createMemoryHistory({ initialEntries: [visit] }),
    context: contextFor(queryClient),
  });
  const stopFollowing = followNavigations(visited, queryClient);
  const recorder = recordRequests(streams, failures);
  try {
    focusManager.setFocused(false);
    const drawn = render(
      <QueryClientProvider client={queryClient}>
        <AppProviders>
          <RouterProvider router={visited} />
        </AppProviders>
      </QueryClientProvider>,
      { onCaughtError: (error) => failures.push(error) },
    );
    try {
      await settled(visited, visit, queryClient, recorder, failures);
      const firstDraw = recorder.takeReads();
      focusManager.setFocused(true);
      focusManager.setFocused(false);
      await settled(visited, visit, queryClient, recorder, failures);
      const landed = visited.state.matches.at(-1);
      if (landed === undefined || landed.routeId === rootRouteId) {
        throw new Error(`${visit} matches no screen`);
      }
      return { landed: landed.fullPath, firstDraw, afterFocus: recorder.takeReads() };
    } finally {
      drawn.unmount();
    }
  } finally {
    recorder.stop();
    stopFollowing();
    focusManager.setFocused(undefined);
  }
}
