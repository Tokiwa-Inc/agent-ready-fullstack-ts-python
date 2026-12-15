import { QueryObserver } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter } from "@tanstack/react-router";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API_BASE_URL } from "@/api/base";
import { ApiError, request } from "@/api/client";
import type { ClientEvent, ClientEvents } from "@/api/types";
import { BuildNotLoaded } from "@/build";
import { type RecordClientEvent, startClientEvents, startFirstDraws } from "@/client-events";
import { server } from "@/mocks/node";
import { createQueryClient, followNavigations } from "@/query-client";
import { router } from "@/router";

const CANARY = "canary-6f1e2d-alice@example.com";
const REQUEST_ID = "0f8c2c1b9d2e4b6f8a1c3e5d7f9b0a2c";

function capturePosts(): ClientEvents[] {
  const posted: ClientEvents[] = [];
  server.use(
    http.post(`${API_BASE_URL}/client-events`, async ({ request: postedRequest }) => {
      posted.push((await postedRequest.json()) as ClientEvents);
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return posted;
}

async function settled(posted: ClientEvents[], count: number): Promise<void> {
  await expect.poll(() => posted.length).toBe(count);
}

const A_FAILED_QUERY = {
  kind: "query",
  route: expect.any(String),
  error: "ApiError",
  status: 404,
  request_id: REQUEST_ID,
};

function refusal(said: string, status: number): ApiError {
  return new ApiError(said, { status, requestId: REQUEST_ID, retryAfterSeconds: null, said });
}

let record: RecordClientEvent;
const cleanups: Array<() => void> = [];

beforeEach(async () => {
  await router.load();
  record = startClientEvents();
});

afterEach(() => {
  for (const cleanup of cleanups.splice(0)) cleanup();
  delete window.onClientEvent;
});

describe("client events", () => {
  it("reports a failed request by its route template, its status and the id it answered with", async () => {
    const posted = capturePosts();

    record("query", refusal("Not found", 404));

    await settled(posted, 1);
    expect(posted[0]).toEqual({ events: [A_FAILED_QUERY] });
    expect(Object.keys(router.routesById)).toContain(posted[0]?.events[0]?.route);
  });

  it("never sends what an error says, only what it is", async () => {
    const posted = capturePosts();

    record("uncaught", new TypeError(CANARY));

    await settled(posted, 1);
    expect(posted[0]?.events[0]).toMatchObject({ error: "TypeError" });
    expect(JSON.stringify(posted)).not.toContain(CANARY);
  });

  it("reports a thrown value that is not an error by its type", async () => {
    const posted = capturePosts();

    record("uncaught", CANARY);

    await settled(posted, 1);
    expect(posted[0]?.events[0]).toMatchObject({ error: "string", status: null, request_id: null });
  });

  it("sends the same failure once per page", async () => {
    const posted = capturePosts();

    record("mutation", refusal("Task not found", 404));
    record("mutation", refusal("Task not found", 404));
    record("query", refusal("Task not found", 404));

    await settled(posted, 2);
  });

  it("sends at most one page's worth of distinct failures", async () => {
    const posted = capturePosts();

    for (let status = 400; status < 430; status += 1) {
      record("query", refusal("refused", status));
    }

    await settled(posted, 20);
  });
});

describe("client event delivery failures", () => {
  it("says in the console, and nowhere else, that a client event could not be delivered", async () => {
    const refusals: unknown[] = [];
    server.use(
      http.post(`${API_BASE_URL}/client-events`, () => {
        refusals.push(null);
        return HttpResponse.json({ detail: "refused" }, { status: 422 });
      }),
    );
    const said = vi.spyOn(console, "error").mockImplementation(() => undefined);

    record("uncaught", new TypeError(CANARY));

    await expect.poll(() => said.mock.calls.length).toBe(1);
    expect(refusals).toHaveLength(1);
    said.mockRestore();
  });
});

describe("client event test buffer", () => {
  it("buffers every emitted error event and notifies the listener without leaking messages", async () => {
    const posted = capturePosts();
    const notified: ClientEvent[] = [];
    window.onClientEvent = (event) => notified.push(event);

    record("uncaught", new TypeError(CANARY));
    record("caught", new ReferenceError(CANARY));
    record("query", refusal(CANARY, 500));
    record("mutation", refusal(CANARY, 404));
    record("build", new BuildNotLoaded(CANARY));

    await settled(posted, 5);
    expect(window.clientEvents).toHaveLength(5);
    expect(notified).toEqual(window.clientEvents);
    expect(window.clientEvents?.map((event) => [event.kind, event.error, event.status])).toEqual([
      ["uncaught", "TypeError", null],
      ["caught", "ReferenceError", null],
      ["query", "ApiError", 500],
      ["mutation", "ApiError", 404],
      ["build", "BuildNotLoaded", null],
    ]);
    expect(JSON.stringify(window.clientEvents)).not.toContain(CANARY);
  });

  it("records duplicates and events past the page send cap into the test buffer", async () => {
    const posted = capturePosts();
    const notified: ClientEvent[] = [];
    window.onClientEvent = (event) => notified.push(event);

    for (let index = 0; index < 25; index += 1) {
      record("query", refusal("refused", 400 + index));
    }
    record("query", refusal("refused", 400));

    await settled(posted, 20);
    expect(window.clientEvents).toHaveLength(26);
    expect(notified).toHaveLength(26);

    startClientEvents();
    expect(window.clientEvents).toEqual([]);
  });

  it("caps the in-page buffer at two hundred events while notifying every event", async () => {
    const posted = capturePosts();
    const notified: ClientEvent[] = [];
    window.onClientEvent = (event) => notified.push(event);

    for (let index = 0; index < 210; index += 1) {
      record("query", refusal("refused", 400 + (index % 30)));
    }

    await settled(posted, 20);
    expect(window.clientEvents).toHaveLength(200);
    expect(notified).toHaveLength(210);
  });
});

describe("query client errors in the test buffer", () => {
  it("records CycleStopped and grouped GET /reads per-part 500s into the test buffer", async () => {
    const posted = capturePosts();
    server.use(
      http.get(`${API_BASE_URL}/tasks`, () =>
        HttpResponse.json(
          { detail: CANARY },
          { status: 500, headers: { "x-request-id": REQUEST_ID } },
        ),
      ),
      http.get(`${API_BASE_URL}/jobs/1`, () => HttpResponse.json({ id: "1", state: "done" })),
    );
    const memoryRouter = createRouter({
      routeTree: createRootRoute(),
      history: createMemoryHistory(),
    });
    const client = createQueryClient(record);
    client.mount();
    const stop = followNavigations(memoryRouter, client);
    cleanups.push(() => {
      stop();
      client.unmount();
    });

    const requests: string[] = [];
    const onStart = ({ request: started }: { request: Request }) => {
      requests.push(new URL(started.url).pathname);
    };
    server.events.on("request:start", onStart);
    cleanups.push(() => server.events.removeListener("request:start", onStart));

    await Promise.allSettled([
      client.fetchQuery({
        queryKey: ["tasks"],
        queryFn: ({ signal }) => request("/tasks", { signal }),
      }),
      client.fetchQuery({
        queryKey: ["jobs", "1"],
        queryFn: ({ signal }) => request("/jobs/1", { signal }),
      }),
    ]);

    const cycleObserver = new QueryObserver(client, {
      queryKey: ["cycle"],
      queryFn: async () => "ok",
    });
    const unsubscribe = cycleObserver.subscribe(() => undefined);
    cleanups.push(unsubscribe);
    await expect.poll(() => cycleObserver.getCurrentResult().status).toBe("success");
    await cycleObserver.refetch();

    await settled(posted, 2);
    expect(requests).toContain(`${API_BASE_URL}/reads`);
    expect(window.clientEvents).toEqual([
      { kind: "query", route: "/", error: "ApiError", status: 500, request_id: REQUEST_ID },
      { kind: "query", route: "/", error: "CycleStopped", status: null, request_id: null },
    ]);
    expect(JSON.stringify(window.clientEvents)).not.toContain(CANARY);
  });
});

describe("first draws", () => {
  const DRAW = {
    kind: "first_draw" as const,
    route: "/",
    requests: 1,
    rounds: 1,
    bytes: 10,
    milliseconds: 100,
  };

  it("holds draws, and sends them as one batch when the batch is full", async () => {
    const posted = capturePosts();
    const notified: ClientEvent[] = [];
    window.onClientEvent = (event) => notified.push(event);
    const send = startFirstDraws(window);

    for (let draw = 0; draw < 20; draw += 1) send(DRAW);

    await settled(posted, 1);
    expect(posted[0]?.events).toHaveLength(20);
    expect(window.clientEvents).toEqual([]);
    expect(notified).toEqual([]);
  });

  it("sends the draws it holds when the page is hidden", async () => {
    const posted = capturePosts();
    const send = startFirstDraws(window);
    send(DRAW);

    window.dispatchEvent(new Event("pagehide"));

    await settled(posted, 1);
    expect(posted[0]?.events).toEqual([DRAW]);
    expect(window.clientEvents).toEqual([]);
  });
});
