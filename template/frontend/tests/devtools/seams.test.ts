import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

const SCRIPT = resolve("devtools/seams.mjs");

let project = "";

function write(path: string, text: string) {
  mkdirSync(dirname(join(project, path)), { recursive: true });
  writeFileSync(join(project, path), `${text}\n`);
}

function run() {
  const finished = spawnSync("node", [SCRIPT], { cwd: project, encoding: "utf8" });
  return {
    status: finished.status,
    reported: finished.stderr
      .split("\n")
      .filter((line) => /^(e2e|src)\//.test(line))
      .map((line) => line.split(": ")[0]),
  };
}

describe("the mock seams gate", () => {
  beforeEach(() => {
    project = mkdtempSync(join(tmpdir(), "seams-"));
    write("e2e/tasks.spec.ts", 'await expect(page.getByRole("alert")).toBeVisible();');
    write("src/mocks/tasks.ts", "export const tasks = [];");
  });

  afterEach(() => rmSync(project, { recursive: true, force: true }));

  it("passes specs and mocks that keep to the seams", () => {
    expect(run()).toEqual({ status: 0, reported: [] });
  });

  it("refuses a spec that replaces window.fetch", () => {
    write("e2e/answers.spec.ts", "const sent = window.fetch;\nwindow.fetch = async () => sent();");
    expect(run()).toEqual({ status: 1, reported: ["e2e/answers.spec.ts:2"] });
  });

  it("refuses a spec that sleeps", () => {
    write("e2e/slow.spec.ts", "await page.waitForTimeout(500);");
    expect(run()).toEqual({ status: 1, reported: ["e2e/slow.spec.ts:1"] });
  });

  it("refuses a route in a mock spec, and keeps it for a live spec", () => {
    write("e2e/routed.spec.ts", 'await page.route("**/api/tasks", fulfil);');
    write("e2e/routed.live.spec.ts", 'await page.route("**/api/tasks", fulfil);');
    expect(run()).toEqual({ status: 1, reported: ["e2e/routed.spec.ts:1"] });
  });

  it("refuses a mock that reads or waits on the wall clock, outside the mock clock", () => {
    write(
      "src/mocks/jobs.ts",
      "const at = Date.now();\nsetTimeout(done, 10);\nconst then = new Date();",
    );
    write("src/mocks/mock-clock.ts", "const at = Date.now();\nsetTimeout(run, ms);");
    expect(run()).toEqual({
      status: 1,
      reported: ["src/mocks/jobs.ts:1", "src/mocks/jobs.ts:2", "src/mocks/jobs.ts:3"],
    });
  });

  it("keeps a stamp that a mock parses, and words inside a string", () => {
    write("src/mocks/tasks.ts", 'const made = new Date("2026-01-01T00:00:00Z");');
    write("e2e/words.spec.ts", 'const said = "window.fetch = never";');
    expect(run()).toEqual({ status: 0, reported: [] });
  });
});
