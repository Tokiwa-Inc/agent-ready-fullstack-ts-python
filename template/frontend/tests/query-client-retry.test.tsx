import { type QueryClient, QueryObserver, type QueryObserverOptions } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter } from "@tanstack/react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError, Unreached } from "@/api/client";
import { createQueryClient, followNavigations } from "@/query-client";
import { eventually } from "./eventually";

const AS_READ = "the tasks as this tab read them";
const BUSY = { status: 503, requestId: null, retryAfterSeconds: 1, said: "The service is busy" };

let client: QueryClient;
let reads: number;
const unsubscribes: Array<() => void> = [];

function aRead(key: string, answer: () => string, options: Partial<QueryObserverOptions> = {}) {
  const read = new QueryObserver(client, {
    queryKey: [key],
    queryFn: async () => {
      reads += 1;
      return answer();
    },
    ...options,
  });
  unsubscribes.push(read.subscribe(() => undefined));
  return read;
}

beforeEach(() => {
  client = createQueryClient(vi.fn());
  client.mount();
  const router = createRouter({ routeTree: createRootRoute(), history: createMemoryHistory() });
  unsubscribes.push(followNavigations(router, client));
  reads = 0;
});

afterEach(() => {
  for (const unsubscribe of unsubscribes.splice(0)) unsubscribe();
  client.unmount();
});

it.each([
  [
    "a refusal",
    () => new ApiError("Task not found", { ...BUSY, status: 404, said: "Task not found" }),
  ],
  ["an answer it cannot read", () => new SyntaxError("Unexpected token < in JSON")],
  [
    "a 503 that names no wait",
    () => new ApiError("The service is busy", { ...BUSY, retryAfterSeconds: null }),
  ],
])("retries a read that never reached the server, and not %s", async (_answer, answer) => {
  const unanswered = aRead(
    "unanswered",
    () => {
      if (reads === 1) throw new Unreached("GET /tasks did not reach the server");
      return AS_READ;
    },
    { retryDelay: 0 },
  );
  await eventually(() => expect(unanswered.getCurrentResult().data).toBe(AS_READ));
  const refused = aRead(
    "refused",
    () => {
      throw answer();
    },
    { retryDelay: 0 },
  );
  await eventually(() => expect(refused.getCurrentResult().isError).toBe(true));
  expect(refused.getCurrentResult().error?.name).toBe(answer().name);
  expect(reads).toBe(3);
});

it("reads again after a wait the server asked for, and answers", async () => {
  const asked = aRead("asked", () => {
    if (reads === 1) throw new ApiError("The service is busy", { ...BUSY, retryAfterSeconds: 0 });
    return AS_READ;
  });
  await eventually(() => expect(asked.getCurrentResult().data).toBe(AS_READ));
  expect(reads).toBe(2);
});

it("fails a read the server keeps asking to wait after three more tries", async () => {
  const asked = aRead("asked", () => {
    throw new ApiError("The service is busy", { ...BUSY, retryAfterSeconds: 0 });
  });
  await eventually(() => expect(asked.getCurrentResult().isError).toBe(true));
  expect(asked.getCurrentResult().error).toBeInstanceOf(ApiError);
  expect(reads).toBe(4);
});

it("waits the seconds the server named before a read asks again", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
  try {
    const asked = aRead("asked", () => {
      if (reads === 1) throw new ApiError("The service is busy", { ...BUSY, retryAfterSeconds: 7 });
      return AS_READ;
    });
    await vi.advanceTimersByTimeAsync(6999);
    expect(reads).toBe(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(reads).toBe(2);
    expect(asked.getCurrentResult().data).toBe(AS_READ);
  } finally {
    vi.useRealTimers();
  }
});
