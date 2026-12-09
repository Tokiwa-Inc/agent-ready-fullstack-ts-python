import { describe, expect, it } from "vitest";
import { API_BASE_URL } from "@/api/base";
import { clientEventsApi } from "@/api/client";
import { againstLiveBackend } from "./target";

const DECLARED = {
  kind: "uncaught",
  route: "/",
  error: "TypeError",
  status: null,
  request_id: null,
};

const DRAWN = {
  kind: "first_draw",
  route: "/_signed/(group)/{-$opt}",
  requests: 1000,
  rounds: 1000,
  bytes: 2 ** 30,
  milliseconds: 600_000,
};

function postClientEvents(body: unknown): Promise<Response> {
  return fetch(`${API_BASE_URL}/client-events`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

const REFUSED: [string, unknown][] = [
  ["a kind nobody declared", { events: [{ ...DECLARED, kind: "debug" }] }],
  ["free text in the route", { events: [{ ...DECLARED, route: "/widgets/a sentence" }] }],
  ["a route past its length", { events: [{ ...DECLARED, route: `/${"a".repeat(200)}` }] }],
  ["free text as the error name", { events: [{ ...DECLARED, error: "a sentence" }] }],
  ["an error name past its length", { events: [{ ...DECLARED, error: "E".repeat(101) }] }],
  ["a status that is not one", { events: [{ ...DECLARED, status: 42 }] }],
  ["a status that is not a whole number", { events: [{ ...DECLARED, status: 404.5 }] }],
  ["free text as the request id", { events: [{ ...DECLARED, request_id: "not-an-id" }] }],
  ["a field nobody declared", { events: [{ ...DECLARED, message: "anything" }] }],
  ["a field left out", { events: [{ kind: "uncaught", route: "/", error: "TypeError" }] }],
  ["an empty batch", { events: [] }],
  ["a batch past its cap", { events: Array.from({ length: 21 }, () => DECLARED) }],
  ["a batch field nobody declared", { events: [DECLARED], note: "anything" }],
  ["a first draw past its requests", { events: [{ ...DRAWN, requests: 1001 }] }],
  ["a first draw past its bytes", { events: [{ ...DRAWN, bytes: 2 ** 30 + 1 }] }],
  ["a first draw past its time", { events: [{ ...DRAWN, milliseconds: 600_001 }] }],
  ["a first draw with no route", { events: [{ ...DRAWN, route: null }] }],
];

describe(`client events contract (${againstLiveBackend ? "live backend" : "mock handlers"})`, () => {
  it("accepts a client event with no body in return", async () => {
    await expect(
      clientEventsApi.record({ events: [{ ...DECLARED, kind: "uncaught" }] }),
    ).resolves.toBeUndefined();
  });

  it("accepts every field at its fullest", async () => {
    const fullest = {
      kind: "mutation",
      route: "/widgets/$id",
      error: "ApiError",
      status: 599,
      request_id: "0f8c2c1b9d2e4b6f8a1c3e5d7f9b0a2c",
    };
    expect((await postClientEvents({ events: [fullest] })).status).toBe(204);
  });

  it("accepts a first draw at each of its bounds, beside a failure", async () => {
    expect((await postClientEvents({ events: [DRAWN, DECLARED] })).status).toBe(204);
  });

  it.each(REFUSED)("refuses %s", async (_case, body) => {
    expect((await postClientEvents(body)).status).toBe(422);
  });
});
