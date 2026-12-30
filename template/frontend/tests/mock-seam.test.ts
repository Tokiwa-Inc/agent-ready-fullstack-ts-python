import type { SetupWorker } from "msw/browser";
import { describe, expect, it } from "vitest";
import { openTheMockSeam } from "@/mocks/seam";

describe("the mock seam", () => {
  it("runs each setup before the worker starts, and opens after the worker answers", async () => {
    const steps: string[] = [];
    let answers = () => {};
    window.mockSetups = [() => steps.push("setup")];

    const opened = openTheMockSeam(
      {} as SetupWorker,
      false,
      () =>
        new Promise<void>((resolve) => {
          steps.push("start");
          answers = resolve;
        }),
    );

    expect(steps).toEqual(["setup", "start"]);
    expect(window.msw).toBeUndefined();

    answers();
    await opened;

    expect(window.msw).toBeDefined();
  });
});
