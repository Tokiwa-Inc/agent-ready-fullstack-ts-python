#!/usr/bin/env node
import { readFileSync, writeFileSync } from "node:fs";
import { fail } from "./gate.mjs";

const USAGE = `usage: node devtools/parts.mjs <openapi.json> <out.ts>

Writes the path of each GET operation that carries "x-part": true, sorted, as PARTS, the
maxItems of the part parameter of GET /reads as PATHS_AT_MOST, and the path of each GET
operation that answers a page, one with a next, sorted, as PAGES, the path of each part that
answers a page or names its x-largest-size, sorted, as BOUNDED_PARTS, and the parts that name each
source in x-source, sorted, as SOURCES.`;

const [spec, out, ...rest] = process.argv.slice(2);
if (spec === undefined || out === undefined || rest.length > 0) fail(USAGE);

const { paths, components } = JSON.parse(readFileSync(spec, "utf8"));
if (typeof paths !== "object" || paths === null) fail(`${spec} has no paths`);

const parts = Object.entries(paths)
  .filter(([, operations]) => operations.get?.["x-part"] === true)
  .map(([path]) => path)
  .sort();

const schemas = components?.schemas;
const answered = (operation) => {
  const schema = operation?.responses?.["200"]?.content?.["application/json"]?.schema;
  const name = schema?.$ref?.split("/").at(-1);
  return name === undefined ? schema : schemas[name];
};
const pages = Object.entries(paths)
  .filter(([, operations]) => answered(operations.get)?.properties?.next !== undefined)
  .map(([path]) => path)
  .sort();

const bounded = parts.filter(
  (path) => pages.includes(path) || Number.isInteger(paths[path].get["x-largest-size"]),
);

const sources = new Map();
for (const [path, operations] of Object.entries(paths)) {
  for (const [method, operation] of Object.entries(operations)) {
    const named = operation?.["x-source"];
    if (named === undefined) continue;
    if (method !== "get" || !parts.includes(path)) {
      fail(`${spec} names x-source on ${method.toUpperCase()} ${path}, which is no part`);
    }
    const names = Array.isArray(named) ? named : [];
    if (
      names.length === 0 ||
      new Set(names).size !== names.length ||
      !names.every((one) => typeof one === "string" && one !== "")
    ) {
      fail(`${spec} gives GET ${path} an x-source that is not a list of distinct source names`);
    }
    for (const source of names) sources.set(source, [...(sources.get(source) ?? []), path].sort());
  }
}

const named = paths["/reads"]?.get?.parameters?.find((parameter) => parameter.name === "part");
const most = named?.schema?.maxItems;
if (!Number.isInteger(most)) fail(`${spec} gives GET /reads no maxItems for its part parameter`);

writeFileSync(
  out,
  `export const PARTS: readonly string[] = ${JSON.stringify(parts)};\n` +
    `export const PATHS_AT_MOST = ${most};\n` +
    `export const PAGES: readonly string[] = ${JSON.stringify(pages)};\n` +
    `export const BOUNDED_PARTS: readonly string[] = ${JSON.stringify(bounded)};\n` +
    `export const SOURCES: Readonly<Record<string, readonly string[]>> = ${JSON.stringify(Object.fromEntries([...sources].sort()))};\n`,
);
