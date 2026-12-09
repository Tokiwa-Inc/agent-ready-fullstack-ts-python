import { QueryObserver } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import { request } from "@/api/client";
import { invalidateSourcesForServerEvent } from "@/query-client";
import { client, serveEventReads, server, stops } from "./event-reads.ts";

serveEventReads();

function reading(value: ReturnType<typeof client>, key: string, path: string) {
  const observer = new QueryObserver(value, {
    queryKey: [key],
    queryFn: ({ signal }) => request<number>(path, { signal }),
    retry: false,
  });
  stops.push(observer.subscribe(() => undefined));
  return observer;
}

it("reads again each query that read a part of the named source, whatever its key", async () => {
  const value = client();
  const named = reading(value, "a-screen-of-its-own", "/tasks?after=3");
  await vi.advanceTimersByTimeAsync(160);
  server.version = 1;

  const read = invalidateSourcesForServerEvent(value, ["tasks"]);
  await vi.advanceTimersByTimeAsync(1000);
  await read;

  expect(named.getCurrentResult().data).toBe(1);
});

it("reads again a query whose first read is still running when the event lands", async () => {
  const value = client();
  const named = reading(value, "still-reading", "/tasks");
  await vi.advanceTimersByTimeAsync(50);
  server.version = 1;

  const read = invalidateSourcesForServerEvent(value, ["tasks"]);
  await vi.advanceTimersByTimeAsync(1000);
  await read;

  expect(named.getCurrentResult().data).toBe(1);
});

it("refuses a source whose name only an object's prototype holds", async () => {
  await expect(invalidateSourcesForServerEvent(client(), ["toString"])).rejects.toThrow(
    "no part names the source toString",
  );
});

it("leaves a query that read no part of the named source", async () => {
  const value = client();
  const jobs = reading(value, "a-job", "/jobs/1");
  await vi.advanceTimersByTimeAsync(160);
  server.version = 1;

  const read = invalidateSourcesForServerEvent(value, ["tasks"]);
  await vi.advanceTimersByTimeAsync(1000);
  await read;

  expect(jobs.getCurrentResult().data).toBe(0);
  expect(server.starts).toHaveLength(1);
});

it("refuses a source that no part names", async () => {
  const value = client();

  await expect(invalidateSourcesForServerEvent(value, ["nothing-reads-this"])).rejects.toThrow(
    "no part names the source nothing-reads-this",
  );
});
