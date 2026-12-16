import { describe, expect, it } from "vitest";
import { RuntimeErrorGuard } from "../e2e/runtime-errors";
import type { ClientEvent } from "../src/api/types";

const EVENT_QUERY: ClientEvent = {
  kind: "query",
  route: "/",
  error: "ApiError",
  status: 500,
  request_id: "0f8c2c1b9d2e4b6f8a1c3e5d7f9b0a2c",
};

const EVENT_CYCLE: ClientEvent = {
  kind: "query",
  route: "/",
  error: "CycleStopped",
  status: null,
  request_id: null,
};

const EVENT_CAUGHT: ClientEvent = {
  kind: "caught",
  route: "/",
  error: "TypeError",
  status: null,
  request_id: null,
};

describe("runtime error guard recording", () => {
  it("passes when no errors occur", () => {
    const guard = new RuntimeErrorGuard();
    expect(() => guard.assertClean()).not.toThrow();
  });

  it("fails on unapproved pageerror, console.error, and client events", () => {
    const guard = new RuntimeErrorGuard();
    guard.recordPageError(new TypeError("cannot read property"));
    guard.recordConsoleError("Failed to load resource: status of 500");
    guard.recordClientEvent(EVENT_CYCLE);
    guard.recordClientEvent(EVENT_QUERY);
    guard.recordClientEvent(EVENT_CAUGHT);
    guard.recordClientEvent({
      kind: "mutation",
      route: "/",
      error: "ApiError",
      status: 404,
      request_id: null,
    });
    guard.recordClientEvent({
      kind: "build",
      route: "/",
      error: "BuildNotLoaded",
      status: null,
      request_id: null,
    });

    expect(() => guard.assertClean()).toThrow(/Unexpected runtime errors during the spec:/);
    expect(guard.unexpected().pageErrors).toEqual(["TypeError: cannot read property"]);
    expect(guard.unexpected().consoleErrors).toEqual(["Failed to load resource: status of 500"]);
    expect(guard.unexpected().clientEvents).toHaveLength(5);
  });
});

describe("runtime error guard allowances", () => {
  it("allows matching narrow errors up to their permitted count", () => {
    const guard = new RuntimeErrorGuard();
    guard.allow({
      pageErrors: ["cannot read"],
      consoleErrors: [{ matches: /status of 500/, count: 2 }],
      clientEvents: [{ kind: "query", error: "ApiError", status: 500 }],
    });
    guard.allow({
      clientEvents: [
        { matches: (event) => event.kind === "caught" && event.error === "TypeError", count: 1 },
      ],
    });

    guard.recordPageError(new TypeError("cannot read property"));
    guard.recordConsoleError("Failed to load resource: status of 500 (a)");
    guard.recordConsoleError("Failed to load resource: status of 500 (b)");
    guard.recordClientEvent(EVENT_QUERY);
    guard.recordClientEvent(EVENT_CAUGHT);

    expect(() => guard.assertClean()).not.toThrow();
  });

  it("allows every occurrence of an error that the spec provokes, and refuses one that never came", () => {
    const guard = new RuntimeErrorGuard();
    guard.allow({
      consoleErrors: [{ matches: /status of 403/, count: "every" }],
      clientEvents: [{ kind: "query", error: "ApiError", status: 500, count: "every" }],
    });

    for (let refused = 0; refused < 7; refused += 1) {
      guard.recordConsoleError("Failed to load resource: status of 403");
      guard.recordClientEvent(EVENT_QUERY);
    }
    expect(() => guard.assertClean()).not.toThrow();

    const silent = new RuntimeErrorGuard();
    silent.allow({ consoleErrors: [{ matches: /status of 403/, count: "every" }] });
    expect(() => silent.assertClean()).toThrow(/never happened:\n- \/status of 403\//);
  });

  it("formats empty and error-prefixed page errors clearly", () => {
    const guard = new RuntimeErrorGuard();
    guard.recordPageError(new TypeError(""));
    guard.recordPageError(new SyntaxError("SyntaxError: unexpected token"));

    expect(guard.unexpected().pageErrors).toEqual(["TypeError", "SyntaxError: unexpected token"]);
  });

  it("fails when an error exceeds its allowed count or misses the matcher", () => {
    const guard = new RuntimeErrorGuard();
    guard.allow({
      consoleErrors: [{ matches: /status of 500/, count: 1 }],
      clientEvents: [{ kind: "query", error: "ApiError", status: 500 }],
    });

    guard.recordConsoleError("status of 500");
    guard.recordConsoleError("status of 500");
    guard.recordClientEvent(EVENT_QUERY);
    guard.recordClientEvent(EVENT_CYCLE);

    expect(guard.unexpected()).toEqual({
      pageErrors: [],
      consoleErrors: ["status of 500"],
      clientEvents: [EVENT_CYCLE],
    });
    expect(() => guard.assertClean()).toThrow(/CycleStopped/);
  });
});

describe("runtime error guard allowance validation", () => {
  it("refuses empty, invalid, or global-regex allowances", () => {
    const guard = new RuntimeErrorGuard();

    expect(() => guard.allow({})).toThrow(/at least one rule/);
    expect(() => guard.allow({ pageErrors: [] })).toThrow(/at least one rule/);
    expect(() => guard.allow({ pageErrors: [""] })).toThrow(/must not be empty/);
    expect(() => guard.allow({ consoleErrors: [/500/g] })).toThrow(/global or sticky/);
    expect(() => guard.allow({ consoleErrors: [/500/y] })).toThrow(/global or sticky/);
    expect(() => guard.allow({ consoleErrors: [{ matches: 123 as never, count: 1 }] })).toThrow(
      /string, RegExp, or function/,
    );
    expect(() => guard.allow({ consoleErrors: [{ matches: "500", count: 0 }] })).toThrow(
      /positive integer or "every"/,
    );
    expect(() => guard.allow({ consoleErrors: [{ matches: "500", count: 1.5 }] })).toThrow(
      /positive integer or "every"/,
    );
    expect(() => guard.allow({ clientEvents: [{}] })).toThrow(/name at least one field/);
    expect(() => guard.allow({ clientEvents: [{ count: 1 }] })).toThrow(/name at least one field/);
    expect(() => guard.allow({ clientEvents: [{ kind: "query", count: 0 }] })).toThrow(
      /positive integer or "every"/,
    );
    expect(() =>
      guard.allow({
        clientEvents: [{ matches: () => true, kind: "query" } as never],
      }),
    ).toThrow(/cannot combine matches/);
  });
});
