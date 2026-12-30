import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { API_BASE_URL } from "@/api/base";
import { ApiError, clientEventsApi, Held, request, Unreached } from "@/api/client";
import { server } from "@/mocks/node";

const REQUEST_ID = "0f8c2c1b9d2e4b6f8a1c3e5d7f9b0a2c";
const AN_HOUR_MS = 3_600_000;
const LONG_DAYS: Record<string, string> = {
  Mon: "Monday",
  Tue: "Tuesday",
  Wed: "Wednesday",
  Thu: "Thursday",
  Fri: "Friday",
  Sat: "Saturday",
  Sun: "Sunday",
};

function refusedWithRetryAfter(
  path: string,
  status: number,
  retryAfter: string,
  served: Record<string, string> = {},
): () => number {
  let reached = 0;
  server.use(
    http.get(`${API_BASE_URL}${path}`, () => {
      reached += 1;
      return HttpResponse.json(
        { detail: "Too many requests" },
        { status, headers: { "retry-after": retryAfter, "x-request-id": REQUEST_ID, ...served } },
      );
    }),
  );
  return () => reached;
}

describe("the api client", () => {
  it("gives a refused request the status and request id the backend answered with, and says what was refused when the detail is not a sentence", async () => {
    server.use(
      http.post(
        `${API_BASE_URL}/client-events`,
        () =>
          new HttpResponse(
            JSON.stringify({ detail: [{ loc: ["body"], msg: "refused", type: "value_error" }] }),
            {
              status: 422,
              headers: { "content-type": "application/json", "x-request-id": REQUEST_ID },
            },
          ),
      ),
    );

    const refused = clientEventsApi.record({ events: [] });

    await expect(refused).rejects.toBeInstanceOf(ApiError);
    await expect(refused).rejects.toMatchObject({
      status: 422,
      requestId: REQUEST_ID,
      message: "POST /client-events failed with 422",
      said: null,
    });
  });

  it("sends the headers a caller passes, alongside its own content type", async () => {
    const sent: Headers[] = [];
    server.use(
      http.get(`${API_BASE_URL}/echo`, ({ request: received }) => {
        sent.push(received.headers);
        return HttpResponse.json({});
      }),
    );

    await request("/echo", { headers: { "x-caller": "kept" } });

    expect(sent.map((headers) => [headers.get("x-caller"), headers.get("content-type")])).toEqual([
      ["kept", "application/json"],
    ]);
  });
});

let day = 0;

function onADayOfItsOwn(): void {
  day += 1;
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(Date.UTC(2000, 0, day));
}

describe("a wait the server asked for", () => {
  beforeEach(onADayOfItsOwn);

  afterEach(() => {
    vi.useRealTimers();
  });

  it.each([
    [429, "/held-429"],
    [503, "/held-503"],
  ])(
    "holds every request to the API after a %i with Retry-After, without sending it, until the wait ends",
    async (status, path) => {
      const reached = refusedWithRetryAfter(path, status, "2");

      await expect(request(path)).rejects.toMatchObject({
        status,
        retryAfterSeconds: 2,
        said: "Too many requests",
      });
      const held = request("/elsewhere", { method: "POST" });
      await expect(held).rejects.toBeInstanceOf(Held);
      await expect(held).rejects.toMatchObject({
        status,
        requestId: null,
        said: "Too many requests",
        message: `POST /elsewhere was not sent: the server answered ${status} and asked every request to wait 2 s more`,
      });
      expect(reached()).toBe(1);

      vi.setSystemTime(Date.now() + 2000);
      await expect(request(path)).rejects.not.toBeInstanceOf(Held);
      expect(reached()).toBe(2);
    },
  );

  it("sends a client event while every other request waits", async () => {
    refusedWithRetryAfter("/held-events", 429, "60");
    await expect(request("/held-events")).rejects.toBeInstanceOf(ApiError);

    await expect(
      clientEventsApi.record({
        events: [{ kind: "query", route: null, error: "Held", status: 429, request_id: null }],
      }),
    ).resolves.toBeUndefined();
  });
});

describe("a Retry-After the client reads", () => {
  beforeEach(onADayOfItsOwn);

  afterEach(() => {
    vi.useRealTimers();
  });

  it.each([
    ["IMF-fixdate", (at: Date) => at.toUTCString()],
    [
      "RFC 850",
      (at: Date) => {
        const [day, rest] = at.toUTCString().split(", ") as [string, string];
        const [date, month, year, time] = rest.split(" ") as [string, string, string, string];
        return `${LONG_DAYS[day]}, ${date}-${month}-${year.slice(2)} ${time} GMT`;
      },
    ],
    [
      "asctime",
      (at: Date) => {
        const [day, rest] = at.toUTCString().split(", ") as [string, string];
        const [date, month, year, time] = rest.split(" ") as [string, string, string, string];
        return `${day} ${month} ${String(Number(date)).padStart(2, " ")} ${time} ${year}`;
      },
    ],
  ])("reads a Retry-After that names an HTTP date in the %s form", async (_form, written) => {
    const server = Date.now() - AN_HOUR_MS;
    refusedWithRetryAfter("/held-until", 503, written(new Date(server + 30_000)), {
      date: new Date(server).toUTCString(),
    });

    await expect(request("/held-until")).rejects.toMatchObject({ retryAfterSeconds: 30 });
  });

  it.each([
    "soon",
    "2000-01-01T00:00:30Z",
    "1.5",
    "Mon, 32 Jan 2000 00:00:00 GMT",
    "Sat, 01 Jan 2000 99:99:99 GMT",
  ])("refuses a Retry-After of %s as the refusal it came with, and holds nothing", async (said) => {
    refusedWithRetryAfter("/held-badly", 429, said);
    server.use(http.get(`${API_BASE_URL}/not-held`, () => HttpResponse.json({ ok: true })));

    const refused = request("/held-badly");
    await expect(refused).rejects.toBeInstanceOf(ApiError);
    await expect(refused).rejects.toMatchObject({
      status: 429,
      message: `Too many requests. Its Retry-After "${said}" is neither a number of seconds nor an HTTP date`,
    });
    await expect(request("/not-held")).resolves.toEqual({ ok: true });
  });
});

describe("a Retry-After date and the response's own Date", () => {
  beforeEach(onADayOfItsOwn);

  afterEach(() => {
    vi.useRealTimers();
  });

  it("counts an HTTP date from the response's Date when the server's clock is ahead", async () => {
    const server = Date.now() + AN_HOUR_MS;
    refusedWithRetryAfter("/held-ahead", 503, new Date(server + 30_000).toUTCString(), {
      date: new Date(server).toUTCString(),
    });

    await expect(request("/held-ahead")).rejects.toMatchObject({ retryAfterSeconds: 30 });
  });

  it.each<[string, Record<string, string>, string]>([
    ["no Date", {}, "the response has no Date to count from"],
    ["a Date that is not one", { date: "today" }, 'the response\'s Date "today" is not one'],
  ])("holds nothing for an HTTP date in a response with %s", async (_case, served, why) => {
    const said = new Date(Date.now() + 30_000).toUTCString();
    refusedWithRetryAfter("/held-undated", 429, said, served);
    server.use(http.get(`${API_BASE_URL}/not-held`, () => HttpResponse.json({ ok: true })));

    await expect(request("/held-undated")).rejects.toMatchObject({
      status: 429,
      message: `Too many requests. Its Retry-After "${said}" is an HTTP date, and ${why}`,
    });
    await expect(request("/not-held")).resolves.toEqual({ ok: true });
  });
});

describe("the length of a wait", () => {
  beforeEach(onADayOfItsOwn);

  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps the longer wait when a later refusal asks for a shorter one", async () => {
    refusedWithRetryAfter("/held-long", 429, "60");
    refusedWithRetryAfter("/held-short", 503, "2");
    await expect(request("/held-long")).rejects.toMatchObject({ retryAfterSeconds: 60 });
    await expect(request("/held-short", undefined, { whileHeld: "sends" })).rejects.toMatchObject({
      retryAfterSeconds: 2,
    });

    vi.setSystemTime(Date.now() + 2000);

    await expect(request("/held-short")).rejects.toBeInstanceOf(Held);
  });

  it("holds nothing for a refusal other than 429 or 503 that names a wait", async () => {
    refusedWithRetryAfter("/moved", 500, "60");
    server.use(http.get(`${API_BASE_URL}/not-held`, () => HttpResponse.json({ ok: true })));

    await expect(request("/moved")).rejects.toMatchObject({ status: 500, retryAfterSeconds: 60 });
    await expect(request("/not-held")).resolves.toEqual({ ok: true });
  });
});

describe("a request that never reaches the server", () => {
  it("fails as Unreached", async () => {
    server.use(http.get(`${API_BASE_URL}/unreachable`, () => HttpResponse.error()));

    await expect(request("/unreachable")).rejects.toBeInstanceOf(Unreached);
  });
});
