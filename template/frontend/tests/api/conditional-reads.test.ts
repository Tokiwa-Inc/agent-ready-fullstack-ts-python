import { HttpResponse, http } from "msw";
import { afterEach, expect, it } from "vitest";
import { API_BASE_URL } from "@/api/base";
import { request } from "@/api/client";
import { server } from "@/mocks/node";

const PAGE = { tasks: [{ id: "1", title: "Held", done: false }], next: null };

function nextTask(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 1));
}

function sentRequests(): () => { url: string; validator: string | null }[] {
  const sent: { url: string; validator: string | null }[] = [];
  const started = ({ request: started }: { request: Request }) => {
    const url = new URL(started.url);
    sent.push({
      url: `${url.pathname}${decodeURIComponent(url.search)}`,
      validator: started.headers.get("if-none-match"),
    });
  };
  server.events.on("request:start", started);
  return () => {
    server.events.removeListener("request:start", started);
    return sent;
  };
}

function tasksAtVersion(etag: string): void {
  server.use(
    http.get(`${API_BASE_URL}/tasks`, ({ request: asked }) =>
      asked.headers.get("if-none-match") === etag
        ? new HttpResponse(null, { status: 304, headers: { etag } })
        : HttpResponse.json(PAGE, { headers: { etag } }),
    ),
  );
}

afterEach(async () => {
  server.use(http.get(`${API_BASE_URL}/tasks`, () => HttpResponse.json(PAGE)));
  await request("/tasks");
  server.resetHandlers();
});

it("sends the version it keeps, and answers a 304 with its own copy of the kept answer", async () => {
  tasksAtVersion('"v1"');
  const first = await request<typeof PAGE>("/tasks");
  const sent = sentRequests();

  const second = await request<typeof PAGE>("/tasks");

  expect(sent()).toEqual([{ url: "/api/tasks", validator: '"v1"' }]);
  expect(second).toEqual(first);
  expect(second).not.toBe(first);
});

it("names the version it keeps of each part in a group, and none for a part it keeps nothing of", async () => {
  tasksAtVersion('"v1"');
  await request("/tasks");
  await nextTask();
  server.use(
    http.get(`${API_BASE_URL}/reads`, () =>
      HttpResponse.json({
        parts: [
          { kind: "answered", status: 304, headers: { etag: '"v1"' }, body: "" },
          {
            kind: "answered",
            status: 404,
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ detail: "Job not found" }),
          },
        ],
      }),
    ),
  );
  const sent = sentRequests();

  const [tasks, job] = await Promise.allSettled([request("/tasks"), request("/jobs/none")]);

  expect(sent().map((one) => one.url)).toEqual([
    '/api/reads?part=/tasks&part=/jobs/none&version="v1"&version=',
  ]);
  expect(tasks).toEqual({ status: "fulfilled", value: PAGE });
  expect(job).toMatchObject({ status: "rejected", reason: { status: 404 } });
});

it("forgets a kept answer once its route answers with no version", async () => {
  tasksAtVersion('"v1"');
  await request("/tasks");
  server.use(http.get(`${API_BASE_URL}/tasks`, () => HttpResponse.json(PAGE)));
  await request("/tasks");
  const sent = sentRequests();

  await request("/tasks");

  expect(sent()).toEqual([{ url: "/api/tasks", validator: null }]);
});
