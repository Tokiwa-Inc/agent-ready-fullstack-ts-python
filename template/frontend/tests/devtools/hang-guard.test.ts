import { describe, expect, it } from "vitest";
import { HANG_GUARD_MS } from "../../hang-guard.ts";
import mocked from "../../playwright.config";
import live from "../../playwright.live.config";
import vitest from "../../vitest.config";

describe("the hang guard", () => {
  it("is the only bound on a test and on each wait of a vitest run", () => {
    expect(vitest.test).toMatchObject({
      testTimeout: HANG_GUARD_MS,
      hookTimeout: HANG_GUARD_MS,
      expect: { poll: { timeout: HANG_GUARD_MS } },
    });
  });

  it.each([
    ["playwright.config.ts", mocked],
    ["playwright.live.config.ts", live],
  ])("is the only bound on a test and on each wait of %s", (_name, config) => {
    expect(config).toMatchObject({
      timeout: HANG_GUARD_MS,
      expect: { timeout: HANG_GUARD_MS },
    });
  });
});
