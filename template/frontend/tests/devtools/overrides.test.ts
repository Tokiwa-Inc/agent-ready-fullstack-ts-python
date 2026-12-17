import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const DEPENDENCY_KINDS = ["dependencies", "devDependencies", "optionalDependencies"];

function overrideNames(workspace: string): string[] {
  const block = workspace.match(/^overrides:\n((?: {2}.*\n|\n)*)/m)?.[1] ?? "";
  return [...block.matchAll(/^ {2}(['"]?)(@?[^'":\s]+?)(?:@[^'":\s]*)?\1:/gm)]
    .map((match) => match[2])
    .filter((name): name is string => name !== undefined);
}

function directDependencies(manifest: Record<string, unknown>): Set<string> {
  return new Set(DEPENDENCY_KINDS.flatMap((kind) => Object.keys((manifest[kind] ?? {}) as object)));
}

function overriddenDirectly(workspace: string, manifest: Record<string, unknown>): string[] {
  const direct = directDependencies(manifest);
  return overrideNames(workspace).filter((name) => direct.has(name));
}

describe("an override and a direct dependency", () => {
  it("never name the same package in this project", () => {
    const read = (path: string) =>
      readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");
    const manifest = JSON.parse(read("../../package.json"));

    expect(overriddenDirectly(read("../../pnpm-workspace.yaml"), manifest)).toEqual([]);
  });

  it("are found where the override names a range, a scope or a quote", () => {
    const workspace = [
      "overrides:",
      "  vite@<8: '^8.3.7'",
      "  '@scope/pkg': '^1.0.0'",
      '  "quoted": "^2.0.0"',
      "  transitive: '^3.0.0'",
      "",
      "allowBuilds:",
      "  msw: true",
      "",
    ].join("\n");
    const manifest = {
      dependencies: { "@scope/pkg": "^1.0.0" },
      devDependencies: { vite: "^8.4.2", quoted: "^2.0.0", msw: "^2.0.0" },
    };

    expect(overriddenDirectly(workspace, manifest).sort()).toEqual([
      "@scope/pkg",
      "quoted",
      "vite",
    ]);
  });
});
