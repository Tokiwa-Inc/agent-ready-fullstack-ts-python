#!/usr/bin/env node
import { existsSync, readFileSync } from "node:fs";
import { count, fail, ordering, sourceFiles } from "./gate.mjs";
import { lineOf, withoutStringsAndComments } from "./scan.mjs";

const SOURCE = /\.(?:ts|tsx|mts|cts|mjs|js|jsx)$/;
const SPECS = "e2e";
const MOCKS = "src/mocks";
const CLOCK = "src/mocks/mock-clock.ts";

const USAGE = `usage: node devtools/seams.mjs

Reads ${SPECS}/ and ${MOCKS}/ under the working directory. A spec changes a mock
answer and moves mock time through e2e/mock.ts. The mock layer reads and waits on
time only through ${CLOCK}. See docs/frontend.md.`;

const RULES = [
  {
    applies: (file) => file.startsWith(`${SPECS}/`),
    pattern: /\bwindow\.fetch\s*=(?!=)/g,
    said: "replaces window.fetch, so a read inside a group of reads passes it by",
  },
  {
    applies: (file) => file.startsWith(`${SPECS}/`),
    pattern: /\bwaitForTimeout\s*\(/g,
    said: "sleeps, so it passes or fails by how fast the machine is",
  },
  {
    applies: (file) => file.startsWith(`${SPECS}/`) && !file.endsWith(".live.spec.ts"),
    pattern: /\b(?:page|context)\.route(?:FromHAR)?\s*\(/g,
    said: "routes a request around the mock layer, so a read inside a group of reads passes it by",
  },
  {
    applies: (file) => file.startsWith(`${MOCKS}/`) && file !== CLOCK,
    pattern: /\b(?:setTimeout|setInterval|Date\.now|performance\.now)\s*\(|\bnew Date\s*\(\s*\)/g,
    said: "reads or waits on the wall clock, which no test holds",
  },
];

if (process.argv.length > 2) {
  if (process.argv.includes("--help")) {
    process.stdout.write(`${USAGE}\n`);
    process.exit(0);
  }
  fail(`seams takes no arguments\n\n${USAGE}`);
}
for (const folder of [SPECS, MOCKS]) {
  if (!existsSync(folder)) fail(`${folder}/ does not exist under ${process.cwd()}`);
}

const files = sourceFiles([SPECS, MOCKS], {
  matches: (name) => SOURCE.test(name),
  skipped: () => false,
});
function inCode(text, rule, match) {
  const written = text.slice(match.index, match.index + match[0].length);
  return new RegExp(`^(?:${rule.pattern.source})$`).test(written);
}

const found = files.flatMap((file) => {
  const text = readFileSync(file, "utf8");
  const code = withoutStringsAndComments(text);
  return RULES.filter((rule) => rule.applies(file)).flatMap((rule) =>
    [...code.matchAll(rule.pattern)]
      .filter((match) => inCode(text, rule, match))
      .map((match) => ({ file, line: lineOf(code, match.index), said: rule.said })),
  );
});

if (found.length > 0) {
  for (const one of found.sort(ordering)) {
    process.stderr.write(`${one.file}:${one.line}: ${one.said}\n`);
  }
  process.stderr.write(
    `\nFAIL: ${count(found.length, "line")} pass by the mock seams. A spec changes a mock\n` +
      "answer with mockChanges or mockChangesFromTheStart from e2e/mock.ts, which call\n" +
      "worker.use, so the answer reaches a read alone and a read inside a group. A spec\n" +
      "moves mock time with mockTimePasses. The mock layer reads time with mockNow and waits\n" +
      `with mockAfter from ${CLOCK}, which every test holds.\n`,
  );
  process.exit(1);
}

process.stdout.write(`seams: ${count(files.length, "file")}, none past the mock seams.\n`);
