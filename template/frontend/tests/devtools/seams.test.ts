import { spawnSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

let project = "";

function write(path: string, text: string) {
  mkdirSync(dirname(join(project, path)), { recursive: true });
  writeFileSync(join(project, path), `${text}\n`);
}

function run() {
  const finished = spawnSync("node", ["devtools/seams.mjs"], { cwd: project, encoding: "utf8" });
  return {
    status: finished.status,
    stderr: finished.stderr,
    reported: finished.stderr
      .split("\n")
      .filter((line) => /^(e2e|src)\/.*: /.test(line))
      .map((line) => line.split(": ")[0]),
  };
}

beforeEach(() => {
  project = mkdtempSync(join(tmpdir(), "seams-"));
  cpSync("devtools", join(project, "devtools"), { recursive: true });
  write("devtools/seams.debt.mjs", "export const DIRECT_PLAYWRIGHT_SPECS = [];");
  write(
    "e2e/tasks.spec.ts",
    'import { expect, test } from "./browser";\nawait expect(page.getByRole("alert")).toBeVisible();',
  );
  write("src/mocks/tasks.ts", "export const tasks = [];");
  write("tests/tasks.test.ts", "export const tasks = [];");
  write("devtools/clock-reads.mjs", "export const CLOCK_READS = [];");
});

afterEach(() => rmSync(project, { recursive: true, force: true }));

describe("the mock seams gate", () => {
  it("passes specs and mocks that keep to the seams", () => {
    expect(run()).toMatchObject({ status: 0, reported: [] });
  });

  it("refuses a spec that replaces window.fetch", () => {
    write("e2e/answers.spec.ts", "const sent = window.fetch;\nwindow.fetch = async () => sent();");
    expect(run()).toMatchObject({ status: 1, reported: ["e2e/answers.spec.ts:2"] });
  });

  it("refuses a spec that sleeps", () => {
    write("e2e/slow.spec.ts", "await page.waitForTimeout(500);");
    expect(run()).toMatchObject({ status: 1, reported: ["e2e/slow.spec.ts:1"] });
  });

  it("refuses a route in a mock spec, and keeps it for a live spec", () => {
    write("e2e/routed.spec.ts", 'await page.route("**/api/tasks", fulfil);');
    write("e2e/routed.live.spec.ts", 'await page.route("**/api/tasks", fulfil);');
    expect(run()).toMatchObject({ status: 1, reported: ["e2e/routed.spec.ts:1"] });
  });
});

describe("the seam for a quiet network", () => {
  it("refuses a spec that takes a quiet network for a ready page", () => {
    write(
      "e2e/idle.spec.ts",
      'await page.waitForLoadState("networkidle");\nawait page.goto("./", { waitUntil: "networkidle" });',
    );
    write("e2e/idle.live.spec.ts", "await page.waitForLoadState('networkidle');");
    expect(run()).toMatchObject({
      status: 1,
      reported: ["e2e/idle.live.spec.ts:1", "e2e/idle.spec.ts:1", "e2e/idle.spec.ts:2"],
    });
  });
});

describe("the seam for a decision at one instant", () => {
  it("refuses a spec that decides on what the page holds at one instant", () => {
    write(
      "e2e/instant.spec.ts",
      [
        "expect(await rows.count()).toBe(1);",
        "if (await dialog.isVisible()) await dialog.press('Escape');",
        "expect(await tip.textContent()).toBe(name);",
        "expect(await view.boundingBox()).toEqual(box);",
        "expect(",
        "  await link.getAttribute('href'),",
        ").toBe('/about');",
        "while (!(await rows.first().isEnabled())) await more.click();",
      ].join("\n"),
    );
    expect(run()).toMatchObject({
      status: 1,
      reported: [1, 2, 3, 4, 5, 8].map((line) => `e2e/instant.spec.ts:${line}`),
    });
  });

  it("keeps a spec that waits for what it decides on", () => {
    write(
      "e2e/waits.spec.ts",
      [
        "await expect(rows).toHaveCount(1);",
        "await expect.poll(() => view.boundingBox()).toEqual(box);",
        "const sizes = await view.boundingBox();",
        "expect(await page.evaluate(() => window.innerWidth)).toBe(375);",
        "if (browserName === 'webkit') await (await onceDrawn(rows)).count();",
      ].join("\n"),
    );
    expect(run()).toMatchObject({ status: 0, reported: [] });
  });
});

describe("the seam for a set that is not drawn yet", () => {
  it("refuses a read of a set of elements that waits for none of them", () => {
    write(
      "e2e/menu.spec.ts",
      [
        'const names = await page.getByRole("menuitem").allInnerTexts();',
        "const words = await headings.allTextContents();",
        "for (const card of await cards.all()) await card.click();",
        "const before = await rows",
        "  .count();",
        "const sizes = await rows.evaluateAll(widths);",
        "const shut = await panel.isHidden();",
        "const open = await panel.isVisible();",
      ].join("\n"),
    );
    expect(run()).toMatchObject({
      status: 1,
      reported: [1, 2, 3, 5, 6, 7, 8].map((line) => `e2e/menu.spec.ts:${line}`),
    });
  });

  it("keeps a set that is drawn or polled, and a call that only shares a name", () => {
    write(
      "e2e/drawn.spec.ts",
      [
        "const names = await (await onceDrawn(items)).allInnerTexts();",
        "for (const card of await (await onceDrawn(cards, lane)).all()) await card.click();",
        "await expect.poll(async () => (await rows.allTextContents()).join()).toBe(names);",
        "await Promise.all([one, two]);",
        "const total = stats.count(names);",
      ].join("\n"),
    );
    expect(run()).toMatchObject({ status: 0, reported: [] });
  });
});

describe("the mock layer seams", () => {
  it("refuses a mock that reads or waits on the wall clock, outside the mock clock", () => {
    write(
      "src/mocks/jobs.ts",
      "const at = Date.now();\nsetTimeout(done, 10);\nconst then = new Date();",
    );
    write("src/mocks/mock-clock.ts", "const at = Date.now();\nsetTimeout(run, ms);");
    expect(run()).toMatchObject({
      status: 1,
      reported: ["src/mocks/jobs.ts:1", "src/mocks/jobs.ts:2", "src/mocks/jobs.ts:3"],
    });
  });

  it("keeps a stamp that a mock parses, and words inside a string", () => {
    write("src/mocks/tasks.ts", 'const made = new Date("2026-01-01T00:00:00Z");');
    write(
      "e2e/words.spec.ts",
      'const said = "window.fetch = never";\nconst note = `import { test } from "@playwright/test"`;',
    );
    expect(run()).toMatchObject({ status: 0, reported: [] });
  });
});

describe("the seam for a verdict on a measured time", () => {
  it("refuses a spec or a test that times a step on a clock", () => {
    write("tests/fast.test.ts", "const started = performance.now();");
    write(
      "e2e/fast.spec.ts",
      "const used = process.cpuUsage();\nconst at = process.hrtime.bigint();",
    );
    expect(run()).toMatchObject({ status: 1 });
    expect(run().stderr).toContain("tests/fast.test.ts:1: times a step on a clock");
    expect(run().stderr).toContain("e2e/fast.spec.ts:2: times a step on a clock");
  });

  it("keeps a read in a file that the project names, and refuses a name that reads none", () => {
    write("tests/stamps.test.ts", "const stamp = performance.now();");
    write("devtools/clock-reads.mjs", 'export const CLOCK_READS = ["tests/stamps.test.ts"];');
    expect(run()).toMatchObject({ status: 0 });

    write("tests/stamps.test.ts", "const stamp = 1;");
    expect(run().stderr).toContain("remove these from CLOCK_READS");
    expect(run()).toMatchObject({ status: 1 });
  });
});

describe("the seam for a bound of a test's own", () => {
  it.each([
    "await expect(row).toBeVisible({ timeout: 15_000 });",
    "await row.click({ timeout: ANSWERED });",
    "await expect.poll(read, { timeout }).toBe(1);",
    "test.setTimeout(240_000);",
    "test.slow();",
    "page.setDefaultTimeout(5000);",
    "await vi.waitFor(() => expect(sent).toHaveLength(1));",
    "configure({ asyncUtilTimeout: 5000 });",
    "await fetch(url, { signal: AbortSignal.timeout(100) });",
    'it("draws", async () => { await drawn(); }, 10_000);',
    'it.each(rows)("draws %s", drawn, WITHIN);',
    "const deadline = Date.now() + 15_000;\nwhile (Date.now() < deadline) await read();",
    "expect(Date.now() - began).toBeLessThan(500);",
  ])("refuses %s", (source) => {
    write("tests/bounded.test.ts", source);
    expect(run()).toMatchObject({ status: 1 });
    expect(run().stderr).toContain("tests/bounded.test.ts:");
  });

  it("keeps the hang guard, a wait with no bound and a sleep that a fake server takes", () => {
    write(
      "tests/free.test.ts",
      [
        "configure({ asyncUtilTimeout: HANG_GUARD_MS });",
        'it("draws", async () => { await eventually(() => drawn()); });',
        "setTimeout(resolve, latency);",
        "vi.setSystemTime(Date.now() + 2000);",
        "const since = new Date(Date.now() - 60_000);",
        "await page.evaluate(() => Date.now());",
      ].join("\n"),
    );
    write("tests/eventually.ts", "return vi.waitFor(check, { timeout: HANG_GUARD_MS });");
    expect(run()).toMatchObject({ status: 0 });
  });
});

describe("the direct playwright test import seam", () => {
  it.each([
    ["named", 'import { expect, test } from "@playwright/test";'],
    ["aliased", 'import { test as base, expect } from "@playwright/test";'],
    ["multiline", 'import {\n  expect,\n  test,\n} from "@playwright/test";'],
    ["default", 'import playwright from "@playwright/test";'],
    ["namespace", 'import * as playwright from "@playwright/test";'],
    ["default with named", 'import playwright, { expect } from "@playwright/test";'],
    ["mixed type and runtime test", 'import { type Page, test } from "@playwright/test";'],
    ["aliased default", 'import { default as pw } from "@playwright/test";'],
    ["string named test", 'import { "test" as run } from "@playwright/test";'],
    ["re-export test", 'export { test } from "@playwright/test";'],
    ["dynamic import", 'const pw = await import("@playwright/test");'],
    ["require call", 'const pw = require("@playwright/test");'],
  ])("refuses direct @playwright/test test imports in specs (%s)", (_kind, source) => {
    write("e2e/nested/direct.live.spec.ts", source);
    expect(run()).toMatchObject({ status: 1, reported: ["e2e/nested/direct.live.spec.ts:1"] });
  });

  it("allows type-only, expect-only, and fixture helper imports from @playwright/test", () => {
    write("e2e/browser.ts", 'import { test as base } from "@playwright/test";');
    write("e2e/signed-in.ts", 'import { test as base } from "./browser";');
    write("e2e/helpers/pages.ts", 'import { test as base } from "@playwright/test";');
    write(
      "e2e/types-only.spec.ts",
      [
        'import type { Page } from "@playwright/test";',
        'import { type Page as BrowserPage, type test as PwTest, expect } from "@playwright/test";',
        'export type { Page as ExportedPage } from "@playwright/test";',
        "const selfUrl = import.meta.url",
        'import { expect as verify } from "@playwright/test";',
        'import { test } from "./signed-in";',
      ].join("\n"),
    );
    expect(run()).toMatchObject({ status: 0, reported: [] });
  });
});

describe("the direct playwright test debt list", () => {
  it("permits specs listed in DIRECT_PLAYWRIGHT_SPECS and refuses unlisted or stale entries", () => {
    write("e2e/legacy.spec.ts", 'import { expect, test } from "@playwright/test";');
    write(
      "devtools/seams.debt.mjs",
      'export const DIRECT_PLAYWRIGHT_SPECS = ["e2e/legacy.spec.ts"];',
    );
    expect(run()).toMatchObject({ status: 0, reported: [] });

    write("e2e/other.spec.ts", 'import { expect, test } from "@playwright/test";');
    expect(run()).toMatchObject({ status: 1, reported: ["e2e/other.spec.ts:1"] });

    write("e2e/legacy.spec.ts", 'import { expect, test } from "./browser";');
    const migrated = run();
    expect(migrated.status).toBe(1);
    expect(migrated.stderr).toContain(
      "e2e/legacy.spec.ts (no longer imports test from @playwright/test)",
    );
  });

  it("refuses missing, non-spec, or malformed DIRECT_PLAYWRIGHT_SPECS entries", () => {
    write("e2e/helper.ts", 'import { test as base } from "@playwright/test";');
    write(
      "devtools/seams.debt.mjs",
      'export const DIRECT_PLAYWRIGHT_SPECS = ["e2e/missing.spec.ts", "e2e/helper.ts"];',
    );
    const stale = run();
    expect(stale.status).toBe(1);
    expect(stale.stderr).toContain("e2e/missing.spec.ts (gone)");
    expect(stale.stderr).toContain("e2e/helper.ts (not an e2e spec this gate reads)");

    write("devtools/seams.debt.mjs", 'export const DIRECT_PLAYWRIGHT_SPECS = "bad";');
    expect(run()).toMatchObject({ status: 2 });

    write(
      "devtools/seams.debt.mjs",
      'export const DIRECT_PLAYWRIGHT_SPECS = ["e2e/tasks.spec.ts", "e2e/tasks.spec.ts"];',
    );
    expect(run()).toMatchObject({ status: 2 });
  });
});
