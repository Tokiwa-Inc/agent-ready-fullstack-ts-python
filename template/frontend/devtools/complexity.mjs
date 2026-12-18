#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { assertResolves, excluded, fail, nonBlankLines, section, sourceFiles } from "./gate.mjs";

const DEFAULTS = {
  cap: 15,
  ceilingFactor: 1.25,
  minFunctions: 200,
};

const FLOOR = 1;

const RULE = "lint/complexity/noExcessiveCognitiveComplexity";
const SCORE = /Excessive complexity of (\d+) detected/;
const SOURCE = /\.(?:ts|tsx|mts|cts|mjs|js)$/;
const GENERATED = /\.(?:d|test|spec)\.(?:ts|tsx|mts|cts|mjs|js)$/;

const USAGE = `usage: node devtools/complexity.mjs <paths...> [options]

  --origin <n>          density the ceiling is a multiple of; complexity.origin in package.json
  --cap <n>             per-function contribution ceiling for the metric
  --ceiling-factor <n>  multiple of the origin that density never exceeds
  --min-functions <n>   skip the ceiling below this many functions
  --exclude <pattern>   skip a path; repeatable, and trailing /** is optional

See docs/development.md for what to do when a threshold is crossed.`;

function measurable(name) {
  return SOURCE.test(name) && !GENERATED.test(name);
}

function measurementConfig() {
  const dir = mkdtempSync(join(tmpdir(), "complexity-"));
  const path = join(dir, "biome.json");
  writeFileSync(
    path,
    JSON.stringify({
      files: {
        includes: [
          "**",
          "!**/*.d.ts",
          "!**/*.test.ts",
          "!**/*.test.tsx",
          "!**/*.spec.ts",
          "!**/*.spec.tsx",
        ],
      },
      formatter: { enabled: false },
      assist: { enabled: false },
      linter: {
        enabled: true,
        rules: {
          preset: "none",
          complexity: {
            noExcessiveCognitiveComplexity: {
              level: "error",
              options: { maxAllowedComplexity: FLOOR },
            },
          },
        },
      },
    }),
  );
  return path;
}

function runBiome(paths, config) {
  const args = ["lint", "--config-path", config, "--reporter=json", "--max-diagnostics=none"];
  try {
    return execFileSync("biome", [...args, ...paths], {
      encoding: "utf8",
      maxBuffer: 256 * 1024 * 1024,
      stdio: ["ignore", "pipe", "ignore"],
    });
  } catch (error) {
    if (error.code === "ENOENT") fail("biome was not found on PATH; run this through pnpm.");
    if (!error.stdout) fail(`biome produced no output (exit ${error.status}).`);
    return error.stdout;
  }
}

function scores(paths, cap) {
  const parsed = JSON.parse(runBiome(paths, measurementConfig()));
  let matched = 0;
  let offered = 0;
  let sum = 0;
  for (const diagnostic of parsed.diagnostics) {
    if (diagnostic.category !== RULE) continue;
    offered++;
    const found = SCORE.exec(diagnostic.message ?? "");
    if (!found) continue;
    matched++;
    sum += Math.min(Number(found[1]), cap) - FLOOR;
  }
  if (offered !== matched) {
    fail("biome's complexity message format changed; this parser needs updating.");
  }
  return { functions: matched, sum };
}

function measure(paths, config) {
  const files = sourceFiles(paths, {
    matches: measurable,
    skipped: (path) => excluded(path, config.exclude),
  });
  if (files.length === 0) fail(`no source files under ${paths.join(", ")}`);
  const lines = files.reduce((total, file) => total + nonBlankLines(file), 0);
  const { functions, sum } = scores(files, config.cap);
  return {
    files: files.length,
    lines,
    functions,
    sum,
    density: Number(((sum / lines) * 1000).toFixed(3)),
  };
}

function settings(flags) {
  const stored = section("complexity");
  if ("tolerance" in stored) {
    fail(
      "complexity.tolerance is not a setting any more. The check compares density to the\n" +
        "ceiling alone. Remove the key from package.json.",
    );
  }
  const resolved = { exclude: [], origin: null, ...DEFAULTS, ...stored, ...flags };
  const numbers = resolved.origin === null ? DEFAULTS : { ...DEFAULTS, origin: null };
  for (const [key, value] of Object.entries(numbers)) {
    if (typeof resolved[key] !== "number" || !Number.isFinite(resolved[key])) {
      fail(`${key} must be a number${value === null ? "" : ` (default ${value})`}.`);
    }
  }
  if (resolved.origin !== null && !(resolved.origin > 0)) fail("origin must be above zero.");
  if (!Array.isArray(resolved.exclude)) fail("exclude must be an array of path patterns.");
  assertResolves(resolved.exclude, "complexity.exclude");
  return resolved;
}

const FLAG_NAMES = new Map([
  ["--cap", "cap"],
  ["--ceiling-factor", "ceilingFactor"],
  ["--min-functions", "minFunctions"],
  ["--origin", "origin"],
]);

const VALUE_FLAGS = new Set(["--exclude", ...FLAG_NAMES.keys()]);

function applyValueFlag(arg, value, out) {
  if (arg === "--exclude") out.exclude.push(value);
  else out.flags[FLAG_NAMES.get(arg)] = Number(value);
}

function parseArgs(argv) {
  const out = { paths: [], flags: {}, exclude: [] };
  for (let index = 0; index < argv.length; index++) {
    const arg = argv[index];
    if (arg === "--help" || arg === "-h") {
      process.stdout.write(`${USAGE}\n`);
      process.exit(0);
    } else if (VALUE_FLAGS.has(arg)) applyValueFlag(arg, argv[++index], out);
    else if (arg.startsWith("-")) fail(`unknown option ${arg}\n\n${USAGE}`);
    else out.paths.push(arg);
  }
  if (out.exclude.length > 0) out.flags.exclude = out.exclude;
  if (out.paths.length === 0) fail(`no paths given\n\n${USAGE}`);
  return out;
}

function report(now) {
  process.stdout.write(
    `functions ${now.functions}   source lines ${now.lines}   density ${now.density}\n`,
  );
}

function refuseMissingOrigin(now) {
  process.stderr.write(
    `\nFAIL: complexity.origin is not set, and this codebase has ${now.functions} functions,\n` +
      "enough for the ceiling to mean something. The ceiling is a multiple of the density\n" +
      "the project started at. Set that density once, by hand, in package.json:\n" +
      `  "complexity": { "origin": ${now.density} }\n` +
      "No script writes it, and raising it is a decision that lands in a diff for review.\n",
  );
  return 1;
}

function refuseAboveCeiling(now, origin, ceilingFactor, ceiling) {
  process.stderr.write(
    `\nFAIL: density ${now.density} is above the ceiling of ${ceiling.toFixed(3)} ` +
      `(${ceilingFactor}x the origin of ${origin}).\n` +
      "Functions are fattening past the absolute limit. Split the functions that\n" +
      "score highest. Raising the origin is a decision that lands in a diff for\n" +
      "review, so it is not the way to make a build green.\n",
  );
  return 1;
}

function checkCeiling(now, config) {
  if (now.functions < config.minFunctions) {
    process.stdout.write(
      `under ${config.minFunctions} functions: density is too twitchy to gate on, so the\n` +
        "per-function gates carry this alone.\n",
    );
    return 0;
  }
  if (config.origin === null) return refuseMissingOrigin(now);
  const ceiling = config.origin * config.ceilingFactor;
  const roomDensity = ceiling - now.density;
  const roomPoints = Math.floor((roomDensity * now.lines) / 1000);
  process.stdout.write(
    `ceiling ${ceiling.toFixed(3)}   room ${roomDensity.toFixed(3)} density, ` +
      `${roomPoints} complexity points\n`,
  );
  if (roomDensity >= 0) return 0;
  return refuseAboveCeiling(now, config.origin, config.ceilingFactor, ceiling);
}

function main(argv) {
  const { paths, flags } = parseArgs(argv);
  const config = settings(flags);
  const now = measure(paths, config);
  report(now);
  return checkCeiling(now, config);
}

process.exit(main(process.argv.slice(2)));
