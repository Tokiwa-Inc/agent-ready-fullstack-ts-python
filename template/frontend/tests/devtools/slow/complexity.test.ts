import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, join, resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

const SCRIPT = resolve("devtools/complexity.mjs");
const BIN = resolve("node_modules/.bin");

const MINIMUM = 200;

function branching(total: number) {
  return Array.from(
    { length: total },
    (_, index) =>
      `export function f${index}(a: number, b: number) {\n  if (a > 0) {\n    if (b > 0) {\n      return 1;\n    }\n  }\n  return 0;\n}`,
  );
}

function flat(total: number) {
  return Array.from(
    { length: total },
    (_, index) => `export function f${index}(a: number, b: number) {\n  return a + b;\n}`,
  );
}

let project = "";

function run(source: string[], complexity: Record<string, unknown> = {}, args: string[] = []) {
  writeFileSync(join(project, "src", "many.ts"), `${source.join("\n")}\n`);
  writeFileSync(join(project, "package.json"), JSON.stringify({ complexity }));
  const finished = spawnSync("node", [SCRIPT, "src", ...args], {
    cwd: project,
    encoding: "utf8",
    env: { ...process.env, PATH: `${BIN}${delimiter}${process.env.PATH}` },
  });
  return { status: finished.status, stdout: finished.stdout, stderr: finished.stderr };
}

function measuredDensity(source: string[]) {
  const { stdout } = run(source);
  return Number(/density ([\d.]+)/.exec(stdout)?.[1]);
}

describe("the complexity ceiling", () => {
  beforeEach(() => {
    project = mkdtempSync(join(tmpdir(), "complexity-"));
    mkdirSync(join(project, "src"));
  });

  afterEach(() => rmSync(project, { recursive: true, force: true }));

  it("passes under the ceiling and says how much room is left", () => {
    const density = measuredDensity(branching(MINIMUM));
    const { status, stdout } = run(branching(MINIMUM), { origin: density });
    expect(stdout).toMatch(/ceiling [\d.]+ {3}room [\d.]+ density, \d+ complexity points/);
    expect(status).toBe(0);
  });

  it("refuses a density above the ceiling, and names the origin", () => {
    const density = measuredDensity(branching(MINIMUM));
    const { status, stderr } = run(branching(MINIMUM), { origin: density / 2 });
    expect(stderr).toContain("above the ceiling");
    expect(stderr).toContain(`the origin of ${density / 2}`);
    expect(status).toBe(1);
  });

  it("takes the factor of the ceiling from the settings", () => {
    const density = measuredDensity(branching(MINIMUM));
    const loose = run(branching(MINIMUM), { origin: density / 2, ceilingFactor: 2 });
    const tight = run(branching(MINIMUM), { origin: density, ceilingFactor: 0.5 });
    expect([loose.status, tight.status]).toEqual([0, 1]);
  });

  it("stands down below the minimum number of functions", () => {
    const { status, stdout } = run(branching(MINIMUM - 1), { origin: 0.001 });
    expect(stdout).toContain(`under ${MINIMUM} functions`);
    expect(status).toBe(0);
  });

  it("refuses a missing origin at the minimum, and prints the density to set", () => {
    const density = measuredDensity(branching(MINIMUM));
    const { status, stderr } = run(branching(MINIMUM));
    expect(stderr).toContain("complexity.origin is not set");
    expect(stderr).toContain(`"origin": ${density}`);
    expect(status).toBe(1);
  });

  it("counts only the functions that branch, so a flat codebase stands down", () => {
    const { status, stdout } = run(flat(MINIMUM));
    expect(stdout).toContain("functions 0");
    expect(stdout).toContain(`under ${MINIMUM} functions`);
    expect(status).toBe(0);
  });

  it("refuses the tolerance setting that the check no longer reads", () => {
    const { status, stderr } = run(branching(MINIMUM), { tolerance: 0.02, origin: 1 });
    expect(stderr).toContain("complexity.tolerance is not a setting any more");
    expect(status).toBe(2);
  });

  it("refuses an origin that is not above zero", () => {
    const { status, stderr } = run(branching(MINIMUM), { origin: 0 });
    expect(stderr).toContain("origin must be above zero");
    expect(status).toBe(2);
  });
});
