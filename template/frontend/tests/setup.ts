import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, beforeEach, expect, vi } from "vitest";
import { resetMockState } from "@/mocks/handlers";
import { holdMockMoves, runMockMovesOnTime } from "@/mocks/mock-clock";
import { server } from "@/mocks/node";
import { HANG_GUARD_MS } from "../hang-guard.ts";
import { answerOneAtATime, answersOnTheWay } from "./answers.ts";
import { eventually } from "./eventually.ts";
import { releaseEveryHeldRequest } from "./held.ts";

const againstLiveBackend = process.env.CONTRACT_TARGET === "live";

configure({ asyncUtilTimeout: HANG_GUARD_MS });

window.scrollTo = () => undefined;

const inFlight = new Map<string, string>();

function settled({ requestId }: { requestId: string }): void {
  inFlight.delete(requestId);
}

beforeAll(() => {
  if (!againstLiveBackend) {
    server.events.on("request:start", ({ request, requestId }) => {
      inFlight.set(requestId, `${request.method} ${request.url}`);
      if (request.signal.aborted) settled({ requestId });
      else request.signal.addEventListener("abort", () => settled({ requestId }), { once: true });
    });
    server.events.on("request:end", settled);
    server.events.on("request:unhandled", settled);
    server.events.on("unhandledException", settled);
    server.listen({ onUnhandledRequest: "error" });
    answerOneAtATime();
  }
});

beforeEach(() => {
  if (!againstLiveBackend) holdMockMoves();
});

afterEach(async () => {
  cleanup();
  if (!againstLiveBackend) {
    releaseEveryHeldRequest();
    try {
      await eventually(() => {
        expect(
          [...inFlight.values()],
          "a request this test started is still unanswered; hold one on purpose with heldUntilTheTestEnds",
        ).toEqual([]);
        expect(answersOnTheWay(), "an answer this test asked for has not arrived").toBe(0);
      });
    } finally {
      inFlight.clear();
      server.resetHandlers();
      resetMockState();
    }
  }
});

afterAll(() => {
  runMockMovesOnTime();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  localStorage.clear();
  sessionStorage.clear();
  delete window.clientEvents;
  delete window.onClientEvent;
  window.history.replaceState(null, "", "/");
  if (!againstLiveBackend) {
    server.close();
    server.events.removeAllListeners();
  }
});
