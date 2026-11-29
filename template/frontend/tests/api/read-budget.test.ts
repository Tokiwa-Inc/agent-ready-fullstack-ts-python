import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ReadBudget } from "@/api/read-budget";
import { createQueryClient } from "@/query-client";

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

function startsOf(budget: ReadBudget) {
  const signal = new AbortController().signal;
  const starts: number[] = [];
  const read = () =>
    budget.wait(signal).then(() => {
      starts.push(performance.now());
    });
  return { starts, read };
}

it("starts a burst of reads at once, then one read for each refill", async () => {
  const { starts, read } = startsOf(
    new ReadBudget({ intervalMs: 500, readsPerInterval: 2, burst: 3 }),
  );
  const reads = Promise.all(Array.from({ length: 5 }, read));
  await vi.advanceTimersByTimeAsync(1);
  expect(starts).toEqual([0, 0, 0]);
  await vi.advanceTimersByTimeAsync(499);
  await reads;
  expect(starts).toEqual([0, 0, 0, 250, 500]);
});

it("keeps no more unused capacity than the burst", async () => {
  const { starts, read } = startsOf(
    new ReadBudget({ intervalMs: 500, readsPerInterval: 2, burst: 3 }),
  );
  await vi.advanceTimersByTimeAsync(10_000);
  const reads = Promise.all(Array.from({ length: 4 }, read));
  await vi.advanceTimersByTimeAsync(1);
  expect(starts).toEqual([10_000, 10_000, 10_000]);
  await vi.advanceTimersByTimeAsync(249);
  await reads;
  expect(starts).toEqual([10_000, 10_000, 10_000, 10_250]);
});

it.each([
  { intervalMs: 0, readsPerInterval: 1, burst: 1 },
  { intervalMs: Number.NaN, readsPerInterval: 1, burst: 1 },
  { intervalMs: 500, readsPerInterval: 0, burst: 1 },
  { intervalMs: 500, readsPerInterval: 1.5, burst: 1 },
  { intervalMs: 500, readsPerInterval: 1, burst: 0 },
  { intervalMs: 500, readsPerInterval: 1, burst: 1.5 },
])("refuses an invalid event policy when creating the client: %j", (policy) => {
  expect(() => createQueryClient(vi.fn(), policy)).toThrow("Event reads need a positive interval");
});

it("releases queued reads for an outside cause without granting capacity to later events", async () => {
  const budget = new ReadBudget({ intervalMs: 500, readsPerInterval: 2, burst: 2 });
  const { starts, read } = startsOf(budget);
  const first = Promise.all([read(), read()]);
  await vi.advanceTimersByTimeAsync(1);
  await first;
  const waiting = Array.from({ length: 4 }, read);
  budget.outsideCause();
  await Promise.all(waiting);
  const next = read();
  await vi.advanceTimersByTimeAsync(248);
  expect(starts).toHaveLength(6);
  await vi.advanceTimersByTimeAsync(2);
  await next;
  expect(starts).toHaveLength(7);
});
