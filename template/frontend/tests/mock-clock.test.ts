import { describe, expect, it } from "vitest";
import {
  mockAfter,
  mockMovesFinish,
  mockMovesWaiting,
  mockNow,
  mockTimePasses,
} from "@/mocks/mock-clock";

describe("the mock clock in a test", () => {
  it("runs no move until the test passes its time, and then runs each in order", () => {
    const ran: string[] = [];
    const start = mockNow();
    mockAfter(200, () => ran.push("second"));
    mockAfter(100, () => ran.push("first"));

    expect(ran).toEqual([]);
    mockTimePasses(150);
    expect(ran).toEqual(["first"]);
    expect(mockNow() - start).toBe(150);
    expect(mockMovesWaiting()).toBe(1);
    mockTimePasses(50);
    expect(ran).toEqual(["first", "second"]);
  });

  it("finishes every move, and each move that a move starts", () => {
    const ran: string[] = [];
    mockAfter(60_000, () => {
      ran.push("build");
      mockAfter(30_000, () => ran.push("merge"));
    });

    mockMovesFinish();

    expect(ran).toEqual(["build", "merge"]);
    expect(mockMovesWaiting()).toBe(0);
  });

  it("cancels a move that has not run", () => {
    const ran: string[] = [];
    const cancel = mockAfter(100, () => ran.push("cancelled"));

    cancel();
    mockMovesFinish();

    expect(ran).toEqual([]);
  });
});
