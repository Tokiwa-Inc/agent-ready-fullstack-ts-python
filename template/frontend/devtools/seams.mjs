#!/usr/bin/env node
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { CLOCK_READS } from "./clock-reads.mjs";
import { count, fail, ordering, sourceFiles } from "./gate.mjs";
import { lineOf, regions, withoutStringsAndComments } from "./scan.mjs";
import * as debt from "./seams.debt.mjs";

const SOURCE = /\.(?:ts|tsx|mts|cts|mjs|js|jsx)$/;
const SPECS = "e2e";
const TESTS = "tests";
const MOCKS = "src/mocks";
const CLOCK = "src/mocks/mock-clock.ts";
const DEBT_MODULE = "devtools/seams.debt.mjs";
const CLOCK_READS_MODULE = "devtools/clock-reads.mjs";
const TEMPLATE_CLOCK_READS = [
  "e2e/browser-frames.ts",
  "e2e/browser.spec.ts",
  "tests/api/read-budget.test.ts",
  "tests/api/read-cancellation.test.ts",
  "tests/event-reads.ts",
  "tests/first-draw.tsx",
  "tests/first-draws.test.tsx",
];
const WAITED = "onceDrawn";
const UNWAITED = new Set([
  "count",
  "all",
  "allInnerTexts",
  "allTextContents",
  "evaluateAll",
  "isVisible",
  "isHidden",
  "elementHandles",
  "$",
  "$$",
  "$eval",
  "$$eval",
]);
const UNWAITED_NAMED =
  /\.(?:count|all|allInnerTexts|allTextContents|evaluateAll|isVisible|isHidden|elementHandles|\$\$?|\$\$?eval)\s*\(/;
const BARE = new Set(["count", "all"]);
const ELAPSED = /\b(?:performance\.now|process\.(?:hrtime|cpuUsage))\b/g;
const HANG_GUARD = "HANG_GUARD_MS";
const EVENTUALLY = "tests/eventually.ts";
const OWN_BOUND =
  "gives a wait its own bound, so a loaded machine fails work that must succeed. Only the hang guard ends a wait";
const VITEST_TEST = /\b(?:it|test)(?:\.\w+)*\s*\(/g;
const NUMBER_OR_CONSTANT = /^(?:\d[\d_]*|[A-Z][A-Z\d_]*)$/;
const SPEC_FILE = /\.spec\.[cm]?[jt]sx?$/;
const DIRECT_PLAYWRIGHT =
  /(?:^|[;\n])[ \t]*(?:import|export)\b((?:\{[^}]*\}|[^;"'`{}])+)\bfrom\s*(["'])@playwright\/test\2/g;
const DYNAMIC_PLAYWRIGHT = /\b(?:import|require)\s*\(\s*(["'])@playwright\/test\1\s*\)/g;

const INSTANT =
  /\.(?:(?:count|isVisible|isHidden|isEnabled|isDisabled|isChecked|isEditable)\s*\(\s*\)|(?:textContent|innerText|innerHTML|inputValue|allTextContents|allInnerTexts|getAttribute|boundingBox)\s*\()/;

function holdsTests(file) {
  return file.startsWith(`${SPECS}/`) || file.startsWith(`${TESTS}/`);
}

function callAt(code, open) {
  const argumentsFound = [""];
  let depth = 1;
  let at = open;
  for (; at < code.length; at += 1) {
    if ("([{".includes(code[at])) depth += 1;
    if (")]}".includes(code[at])) depth -= 1;
    if (depth === 0) break;
    if (depth === 1 && code[at] === ",") argumentsFound.push("");
    else argumentsFound[argumentsFound.length - 1] += code[at];
  }
  return { passed: argumentsFound.map((argument) => argument.trim()), end: at };
}

function boundOfTest(code, match) {
  let call = callAt(code, match.index + match[0].length);
  if (/\.(?:each|for)\b/.test(match[0])) {
    const next = /^\s*\(/.exec(code.slice(call.end + 1));
    if (next === null) return undefined;
    call = callAt(code, call.end + 1 + next[0].length);
  }
  return call.passed[2];
}

function testBoundHits(file, code) {
  if (!holdsTests(file)) return [];
  return [...code.matchAll(VITEST_TEST)]
    .filter((match) => NUMBER_OR_CONSTANT.test(boundOfTest(code, match) ?? ""))
    .map((match) => ({ file, line: lineOf(code, match.index), said: OWN_BOUND }));
}

function argumentOf(rest) {
  let depth = 1;
  for (let at = 0; at < rest.length; at += 1) {
    if (rest[at] === "(") depth += 1;
    if (rest[at] === ")") depth -= 1;
    if (depth === 0) return rest.slice(0, at);
  }
  return rest;
}

const USAGE = `usage: node devtools/seams.mjs

Reads ${SPECS}/, ${TESTS}/ and ${MOCKS}/ under the working directory. A spec or a
test reads performance.now, process.hrtime or process.cpuUsage only in a file
that the gate or ${CLOCK_READS_MODULE} names. No spec and no test gives a wait or
itself a bound of its own: the hang guard of hang-guard.ts is the only one. A spec imports test
and expect from e2e/browser.ts or e2e/signed-in.ts, changes a mock answer and
moves mock time through e2e/mock.ts, and records pending direct Playwright test
debt in ${DEBT_MODULE}. The mock layer reads and waits on time only
through ${CLOCK}. See docs/frontend.md.`;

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
    applies: (file) => file.startsWith(`${SPECS}/`),
    pattern: /(["'`])networkidle\1/g,
    quoted: true,
    said: "takes a quiet network for a ready page, and a service worker or a later read starts after it",
  },
  {
    applies: (file) => file.startsWith(`${SPECS}/`) && !file.endsWith(".live.spec.ts"),
    pattern: /\b(?:page|context)\.route(?:FromHAR)?\s*\(/g,
    said: "routes a request around the mock layer, so a read inside a group of reads passes it by",
  },
  {
    applies: (file) => file.startsWith(`${SPECS}/`),
    pattern: /\b(?:if|while)\s*\(|\bexpect\s*\(\s*await\b/g,
    names: (rest) => INSTANT.test(argumentOf(rest)),
    said: "decides on what the page holds at one instant, so it passes or fails by how fast the page draws",
  },
  {
    applies: holdsTests,
    pattern: new RegExp(
      `\\b(?:timeout|testTimeout|hookTimeout|asyncUtilTimeout)\\b\\s*(?::(?!\\s*${HANG_GUARD}\\b)|[,}])`,
      "g",
    ),
    said: OWN_BOUND,
  },
  {
    applies: holdsTests,
    pattern:
      /\b(?:test|testInfo)(?:\.info\(\))?\.(?:setTimeout|slow)\s*\(|\.setDefault(?:Navigation)?Timeout\s*\(|\bAbortSignal\.timeout\s*\(|\bvi\.(?:waitUntil|setConfig)\s*\(/g,
    said: OWN_BOUND,
  },
  {
    applies: (file) => holdsTests(file) && file !== EVENTUALLY,
    pattern: /\bvi\.waitFor\s*\(/g,
    said: `bounds a wait at 1 s. Wait with eventually from ${EVENTUALLY}`,
  },
  {
    applies: holdsTests,
    pattern:
      /\bDate\.now\s*\(\s*\)\s*(?:[<>]=?|-\s*[a-z_$][\w$]*\b(?!\s*[.(]))|(?:(?<!=)[<>]=?|-)\s*Date\.now\s*\(/g,
    said: "bounds a time it reads from a clock, so a verdict on it moves with the machine and its load",
  },
  {
    applies: (file) => file.startsWith(`${MOCKS}/`) && file !== CLOCK,
    pattern: /\b(?:setTimeout|setInterval|Date\.now|performance\.now)\s*\(|\bnew Date\s*\(\s*\)/g,
    said: "reads or waits on the wall clock, which no test holds",
  },
];

function projectClockReads() {
  if (!(Array.isArray(CLOCK_READS) && CLOCK_READS.every((entry) => typeof entry === "string"))) {
    fail(`${CLOCK_READS_MODULE} must export CLOCK_READS as an array of strings.`);
  }
  return CLOCK_READS;
}

function clockReadHits(file, code, named) {
  const holds = file.startsWith(`${SPECS}/`) || file.startsWith(`${TESTS}/`);
  const hits = holds ? [...code.matchAll(ELAPSED)] : [];
  if (hits.length === 0) return [];
  named.add(file);
  if (TEMPLATE_CLOCK_READS.includes(file) || projectClockReads().includes(file)) return [];
  return hits.map((match) => ({
    file,
    line: lineOf(code, match.index),
    said: "times a step on a clock, so a verdict on it moves with the machine and its load",
  }));
}

function directPlaywrightSpecs() {
  const specs = debt.DIRECT_PLAYWRIGHT_SPECS;
  if (!(Array.isArray(specs) && specs.every((entry) => typeof entry === "string"))) {
    fail(`${DEBT_MODULE} must export DIRECT_PLAYWRIGHT_SPECS as an array of strings.`);
  }
  const seen = new Set();
  for (const entry of specs) {
    if (seen.has(entry)) {
      fail(`${DEBT_MODULE} names ${entry} twice in DIRECT_PLAYWRIGHT_SPECS.`);
    }
    seen.add(entry);
  }
  return seen;
}

function withoutComments(text) {
  let out = "";
  let cursor = 0;
  for (const region of regions(text)) {
    if (!region.comment) continue;
    out += text.slice(cursor, region.index);
    out += text.slice(region.index, region.end).replace(/[^\n]/g, " ");
    cursor = region.end;
  }
  return out + text.slice(cursor);
}

function importsTestNamed(namedList) {
  return namedList
    .split(",")
    .map((part) => part.trim())
    .some((spec) => {
      if (spec === "" || /^type\s+/.test(spec)) return false;
      const imported = spec
        .split(/\s+as\s+/)[0]
        ?.trim()
        .replace(/^(['"])(.*)\1$/, "$2");
      return imported === "test" || imported === "default";
    });
}

function importsPlaywrightTest(clause) {
  const trimmed = clause.trim();
  if (/^type(?:\s*[{*]|\s+(?!from\b)\w)/.test(trimmed)) return false;
  const open = trimmed.indexOf("{");
  if (open === -1) return true;
  if (trimmed.slice(0, open).trim() !== "") return true;
  const close = trimmed.indexOf("}", open + 1);
  if (close === -1) return true;
  return importsTestNamed(trimmed.slice(open + 1, close));
}

function staticPlaywrightHits(file, clean, code) {
  const hits = [];
  for (const match of clean.matchAll(DIRECT_PLAYWRIGHT)) {
    const startOffset = match[0].search(/(?:import|export)\b/);
    const start = match.index + startOffset;
    const fromOffset = match[0].lastIndexOf("from");
    const keyword = code.slice(start, start + 6);
    const valid =
      (keyword === "import" || keyword === "export") &&
      code.slice(match.index + fromOffset, match.index + fromOffset + 4) === "from" &&
      importsPlaywrightTest(match[1]);
    if (!valid) continue;
    hits.push({
      file,
      line: lineOf(clean, start),
      said: "imports test directly from @playwright/test instead of e2e/browser.ts or e2e/signed-in.ts",
    });
  }
  return hits;
}

function dynamicPlaywrightHits(file, clean, code) {
  const hits = [];
  for (const match of clean.matchAll(DYNAMIC_PLAYWRIGHT)) {
    const keyword = match[0].startsWith("import") ? "import" : "require";
    const inCodeCall =
      code.slice(match.index, match.index + keyword.length) === keyword &&
      (match.index === 0 || code[match.index - 1] !== ".");
    if (!inCodeCall) continue;
    hits.push({
      file,
      line: lineOf(clean, match.index),
      said: "imports @playwright/test dynamically instead of e2e/browser.ts or e2e/signed-in.ts",
    });
  }
  return hits;
}

function directPlaywrightTestImports(file, text, code) {
  const clean = withoutComments(text);
  return [...staticPlaywrightHits(file, clean, code), ...dynamicPlaywrightHits(file, clean, code)];
}

function inCode(text, rule, match) {
  const written = text.slice(match.index, match.index + match[0].length);
  if (!new RegExp(`^(?:${rule.pattern.source})$`).test(written)) return false;
  return rule.names === undefined || rule.names(text.slice(match.index + match[0].length));
}

function isPoll(node) {
  return (
    node.type === "CallExpression" &&
    node.callee.object?.name === "expect" &&
    node.callee.property?.name === "poll"
  );
}

function hasWaited(node) {
  let read = node;
  while (read.type === "ParenthesizedExpression") read = read.expression;
  return read.type === "AwaitExpression" && read.argument.callee?.name === WAITED;
}

function readsAtOnce(node) {
  if (node.type !== "CallExpression" || node.callee.type !== "MemberExpression") return false;
  const name = node.callee.property.name;
  if (!UNWAITED.has(name) || (BARE.has(name) && node.arguments.length > 0)) return false;
  return !hasWaited(node.callee.object);
}

function unwaitedReads(file, text) {
  if (!(file.startsWith(`${SPECS}/`) && UNWAITED_NAMED.test(text))) return [];
  const { parseSync } = createRequire(import.meta.url)("vite");
  const { program, errors } = parseSync(file, text);
  if (errors.length > 0) fail(`${file}: ${errors[0].message}`);
  const found = [];
  function visit(node, polled) {
    if (node === null || typeof node !== "object") return;
    const within = polled || isPoll(node);
    if (!within && readsAtOnce(node)) {
      found.push({
        file,
        line: lineOf(text, node.callee.property.start),
        said: `reads a set of elements without waiting for it, so a part not drawn yet answers as none. Assert it with toHaveText or toHaveCount, or read (await ${WAITED}(set))`,
      });
    }
    for (const child of Object.values(node)) visit(child, within);
  }
  visit(program, false);
  return found;
}

function staleDebt(allowed, scannedSpecs, directSpecFiles) {
  return [...allowed].sort().flatMap((entry) => {
    if (!scannedSpecs.has(entry)) {
      const reason = existsSync(entry) ? "not an e2e spec this gate reads" : "gone";
      return [`${entry} (${reason})`];
    }
    if (!directSpecFiles.has(entry)) {
      return [`${entry} (no longer imports test from @playwright/test)`];
    }
    return [];
  });
}

function reportFindings(found) {
  for (const one of found.sort(ordering)) {
    process.stderr.write(`${one.file}:${one.line}: ${one.said}\n`);
  }
  process.stderr.write(
    `\nFAIL: ${count(found.length, "line")} pass by the seams. A spec imports test and\n` +
      "expect from e2e/browser.ts or e2e/signed-in.ts, waits for what it decides on\n" +
      "with an assertion such as toHaveText or with expect.poll, waits for the app with\n" +
      "appHasBooted and requestsAreAnswered from e2e/browser.ts, reads a set of elements\n" +
      `through ${WAITED} from e2e/browser.ts, changes a mock answer with\n` +
      "mockChanges or mockChangesFromTheStart from e2e/mock.ts, and moves mock time\n" +
      `with mockTimePasses. The mock layer reads time with mockNow and waits with\n` +
      `mockAfter from ${CLOCK}, which every test holds. A spec or a test asserts\n` +
      "what happened and not how long it took. A read of a clock that decides no\n" +
      `verdict is named in ${CLOCK_READS_MODULE}.\n`,
  );
}

function reportStaleClockReads(stale) {
  process.stderr.write(
    `\nFAIL: remove these from CLOCK_READS in ${CLOCK_READS_MODULE}: ${stale.join(", ")}.\n` +
      "Each one reads no clock, or is gone.\n",
  );
}

function reportStaleDebt(stale) {
  process.stderr.write(
    `\nFAIL: remove these from DIRECT_PLAYWRIGHT_SPECS in ${DEBT_MODULE}: ${stale.join(", ")}.\n` +
      "The list only ever shrinks. An entry the gate no longer needs covers a spec that\n" +
      "already moved, or holds a name that matches nothing.\n",
  );
}

if (process.argv.length > 2) {
  if (process.argv.includes("--help")) {
    process.stdout.write(`${USAGE}\n`);
    process.exit(0);
  }
  fail(`seams takes no arguments\n\n${USAGE}`);
}
for (const folder of [SPECS, TESTS, MOCKS]) {
  if (!existsSync(folder)) fail(`${folder}/ does not exist under ${process.cwd()}`);
}

const allowedDirectSpecs = directPlaywrightSpecs();
const files = sourceFiles([SPECS, TESTS, MOCKS], {
  matches: (name) => SOURCE.test(name),
  skipped: () => false,
}).map((file) => file.replaceAll("\\", "/"));
const scannedSpecs = new Set(
  files.filter((file) => file.startsWith(`${SPECS}/`) && SPEC_FILE.test(file)),
);
const directSpecFiles = new Set();
const clockReadFiles = new Set();

const found = files.flatMap((file) => {
  const text = readFileSync(file, "utf8");
  const code = withoutStringsAndComments(text);
  const written = withoutComments(text);
  const ruleHits = RULES.filter((rule) => rule.applies(file)).flatMap((rule) =>
    [...(rule.quoted ? written : code).matchAll(rule.pattern)]
      .filter((match) => rule.quoted || inCode(text, rule, match))
      .map((match) => ({ file, line: lineOf(text, match.index), said: rule.said })),
  );
  const ruled = new Set(ruleHits.map((hit) => hit.line));
  ruleHits.push(
    ...unwaitedReads(file, text).filter((hit) => !ruled.has(hit.line)),
    ...clockReadHits(file, code, clockReadFiles),
    ...testBoundHits(file, code),
  );
  if (!scannedSpecs.has(file)) return ruleHits;
  const directHits = directPlaywrightTestImports(file, text, code);
  if (directHits.length === 0) return ruleHits;
  directSpecFiles.add(file);
  return allowedDirectSpecs.has(file) ? ruleHits : [...ruleHits, ...directHits];
});

const stale = staleDebt(allowedDirectSpecs, scannedSpecs, directSpecFiles);
const staleReads = projectClockReads().filter((entry) => !clockReadFiles.has(entry));
if (found.length > 0) reportFindings(found);
if (stale.length > 0) reportStaleDebt(stale);
if (staleReads.length > 0) reportStaleClockReads(staleReads);
if (found.length > 0 || stale.length > 0 || staleReads.length > 0) process.exit(1);

process.stdout.write(`seams: ${count(files.length, "file")}, none past the seams.\n`);
