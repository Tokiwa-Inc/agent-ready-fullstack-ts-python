import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { act, render } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import type { FirstDraw } from "@/api/types";
import {
  countsAsARead,
  drawOf,
  MOST_MILLISECONDS,
  measureFirstDraws,
  roundsOf,
  type Timing,
} from "@/first-draws";

function timing(startTime: number, responseEnd: number, encodedBodySize = 0): Timing {
  return { name: "http://localhost/api/tasks", startTime, responseEnd, encodedBodySize };
}

test("reads that start before any answer are one round, and a read after an answer is the next", () => {
  expect(roundsOf([])).toBe(0);
  expect(roundsOf([timing(0, 10), timing(1, 12)])).toBe(1);
  expect(roundsOf([timing(0, 10), timing(11, 20), timing(21, 30)])).toBe(3);
  expect(roundsOf([timing(0, 10), timing(5, 40), timing(11, 20)])).toBe(2);
});

test("a draw holds its reads, its rounds, the bytes of its answers and the time to its last answer", () => {
  const draw = drawOf("/tasks", 100, 150, [timing(120, 300, 2000), timing(310, 420, 500)]);

  expect(draw).toEqual({
    kind: "first_draw",
    route: "/tasks",
    requests: 2,
    rounds: 2,
    bytes: 2500,
    milliseconds: 320,
  });
});

test("a draw that reads nothing lasts until its route resolves", () => {
  expect(drawOf("/about", 100, 180, []).milliseconds).toBe(80);
});

test("a draw past a bound the backend sets reports the bound", () => {
  expect(drawOf("/slow", 0, 10 * MOST_MILLISECONDS, []).milliseconds).toBe(MOST_MILLISECONDS);
});

test("a read counts when it reaches the API, and not when it posts a client event", () => {
  const api = new URL("https://api.example.com/");
  const read = (name: string) => countsAsARead({ ...timing(0, 1), name }, api, ["/client-events"]);

  expect(read("https://api.example.com/tasks?after=1")).toBe(true);
  expect(read("https://api.example.com/client-events")).toBe(false);
  expect(read("https://elsewhere.example.com/tasks")).toBe(false);
  expect(
    countsAsARead({ ...timing(0, 1), name: "http://h/apiary" }, new URL("http://h/api"), []),
  ).toBe(false);
});

function Reading({ name }: { name: string }) {
  const read = useQuery({
    queryKey: [name],
    queryFn: () => new Promise<string>((resolve) => setTimeout(() => resolve(name), 30)),
  });
  return <p>{read.data ?? "loading"}</p>;
}

function appAt(path: string) {
  const root = createRootRoute();
  const first = createRoute({
    getParentRoute: () => root,
    path: "/",
    component: () => <Reading name="first" />,
  });
  const second = createRoute({
    getParentRoute: () => root,
    path: "/second",
    component: () => <Reading name="second" />,
  });
  return createRouter({
    routeTree: root.addChildren([first, second]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
}

test("each navigation sends one draw of its screen, once its reads have been quiet", async () => {
  const router = appAt("/");
  const queryClient = new QueryClient();
  const sent: FirstDraw[] = [];
  const asked: number[] = [];
  const heldWhenSent: unknown[] = [];
  const stop = measureFirstDraws({
    router,
    queryClient,
    timings: {
      since: (start) => {
        asked.push(start);
        return [timing(start + 1, start + 2, 10)];
      },
      forget: () => undefined,
    },
    now: () => performance.now(),
    send: (draw) => {
      sent.push(draw);
      heldWhenSent.push(queryClient.getQueryData([draw.route === "/" ? "first" : "second"]));
    },
  });
  try {
    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    );
    await vi.waitFor(() => expect(sent).toHaveLength(1), { timeout: 2000 });
    act(() => router.history.push("/second"));
    await vi.waitFor(() => expect(sent).toHaveLength(2), { timeout: 2000 });

    expect(sent.map((draw) => [draw.route, draw.requests, draw.rounds, draw.bytes])).toEqual([
      ["/", 1, 1, 10],
      ["/second", 1, 1, 10],
    ]);
    expect(heldWhenSent).toEqual(["first", "second"]);
    expect(asked[0]).toBe(0);
    expect(asked[1]).toBeGreaterThan(0);
  } finally {
    stop();
  }
});

test("a navigation before the draw is quiet sends that draw, and starts the next one then", async () => {
  const router = appAt("/");
  const queryClient = new QueryClient();
  const sent: FirstDraw[] = [];
  const stop = measureFirstDraws({
    router,
    queryClient,
    timings: { since: () => [], forget: () => undefined },
    now: () => performance.now(),
    send: (draw) => sent.push(draw),
  });
  try {
    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    );
    await vi.waitFor(() => expect(router.state.status).toBe("idle"));
    act(() => router.history.push("/second"));
    await vi.waitFor(() => expect(sent).toHaveLength(2), { timeout: 2000 });

    expect(sent.map((draw) => draw.route)).toEqual(["/", "/second"]);
  } finally {
    stop();
  }
});
