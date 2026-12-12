import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { gate, NO_PROJECT_RULES } from "./harness";

const INTERPOLATION = "$" + "{";
const conformance = gate("conformance.mjs", "layout-composition");

function run(name: string, lines: string[], args: string[] = []) {
  const result = conformance.run(name, lines, NO_PROJECT_RULES, args);
  const rules = result.lines.map((line) => line.split(/\s{2,}/)[1]);
  return { status: result.status, rules };
}

describe("the composition rules on raw controls outside primitives", () => {
  beforeEach(conformance.open);

  afterEach(conformance.close);

  it("refuses select, textarea, dialog, and table in markup", () => {
    const bad = [
      "export function BadControls() {",
      "  return (",
      "    <div>",
      "      <select><option>a</option></select>",
      "      <textarea />",
      "      <dialog />",
      "      <table><tbody /></table>",
      "    </div>",
      "  );",
      "}",
    ];
    const { status, rules } = run("bad-controls.tsx", bad);
    expect(rules).toEqual([
      "control-outside-a-primitive",
      "control-outside-a-primitive",
      "control-outside-a-primitive",
      "control-outside-a-primitive",
    ]);
    expect(status).toBe(1);
  });

  it("allows forms, string literals, TypeScript generics, and custom tags", () => {
    const good = [
      "type Cell = { name: string };",
      "const DOCS = '<select> <table> <textarea> <dialog>';",
      "export function GoodControls({ rows }: { rows: Array<table> }) {",
      "  void rows;",
      "  return (",
      "    <form>",
      "      <table-view />",
      "      <span>{DOCS}</span>",
      "    </form>",
      "  );",
      "}",
    ];
    const { status, rules } = run("good-controls.tsx", good);
    expect(rules).toEqual([]);
    expect(status).toBe(0);
  });
});

describe("the composition rules on scroll and viewport classes outside primitives", () => {
  beforeEach(conformance.open);

  afterEach(conformance.close);

  it("refuses viewport locks and scroll containers including inside interpolations", () => {
    const bad = [
      "export function BadScroll({ wide }: { wide: boolean }) {",
      `  const cls = \`h-screen min-h-dvh ${INTERPOLATION}wide ? 'max-sm:overflow-x-auto' : '!overflow-auto'}\`;`,
      `  return <div className={\`${INTERPOLATION}cls} overflow-y-auto\`} />;`,
      "}",
    ];
    const { status, rules } = run("bad-scroll.tsx", bad);
    expect(rules).toEqual([
      "scroll-or-viewport-outside-a-primitive",
      "scroll-or-viewport-outside-a-primitive",
      "scroll-or-viewport-outside-a-primitive",
      "scroll-or-viewport-outside-a-primitive",
      "scroll-or-viewport-outside-a-primitive",
    ]);
    expect(status).toBe(1);
  });

  it("allows flex height and clipping utilities", () => {
    const good = [
      "export function GoodScroll() {",
      "  return <div className='h-full min-h-0 overflow-hidden overflow-visible' />;",
      "}",
    ];
    const { status, rules } = run("good-scroll.tsx", good);
    expect(rules).toEqual([]);
    expect(status).toBe(0);
  });
});

describe("the composition rules on arbitrary geometry outside primitives", () => {
  beforeEach(conformance.open);

  afterEach(conformance.close);

  it("refuses literal arbitrary width, height, size, and grid tracks", () => {
    const bad = [
      "export function BadGeometry() {",
      "  return (",
      "    <div className='w-[240px] max-w-[65ch] min-h-[200px] size-[18px] md:grid-cols-[12rem_1fr]' />",
      "  );",
      "}",
    ];
    const { status, rules } = run("bad-geometry.tsx", bad);
    expect(rules).toEqual([
      "arbitrary-geometry",
      "arbitrary-geometry",
      "arbitrary-geometry",
      "arbitrary-geometry",
      "arbitrary-geometry",
    ]);
    expect(status).toBe(1);
  });

  it("allows theme variables in brackets and standard scale classes", () => {
    const good = [
      "export function GoodGeometry() {",
      "  return (",
      "    <div className='w-96 max-w-prose min-h-12 w-[var(--col)] max-w-[var(--measure)] grid-cols-[repeat(var(--columns),minmax(0,1fr))]' />",
      "  );",
      "}",
    ];
    const { status, rules } = run("good-geometry.tsx", good);
    expect(rules).toEqual([]);
    expect(status).toBe(0);
  });
});

describe("the composition rules on z-index classes outside primitives", () => {
  beforeEach(conformance.open);

  afterEach(conformance.close);

  it("refuses numeric and literal arbitrary z-index classes", () => {
    const bad = [
      "export function BadZ() {",
      "  return <div className='z-10 z-50 -z-10 max-sm:z-20 z-[999]' />;",
      "}",
    ];
    const { status, rules } = run("bad-z.tsx", bad);
    expect(rules).toEqual([
      "z-index-outside-a-primitive",
      "z-index-outside-a-primitive",
      "z-index-outside-a-primitive",
      "z-index-outside-a-primitive",
      "z-index-outside-a-primitive",
    ]);
    expect(status).toBe(1);
  });

  it("allows base and theme-variable z-index classes", () => {
    const good = [
      "export function GoodZ() {",
      "  return <div className='z-0 z-auto z-[var(--z-overlay)]' />;",
      "}",
    ];
    const { status, rules } = run("good-z.tsx", good);
    expect(rules).toEqual([]);
    expect(status).toBe(0);
  });
});

describe("the composition rules on inline presentation styles outside primitives", () => {
  beforeEach(conformance.open);

  afterEach(conformance.close);

  it("refuses inline background, spacing, radius, zIndex, and fontWeight styles", () => {
    const bad = [
      "export function BadStyle({ fill }: { fill: string }) {",
      "  return (",
      "    <div",
      "      style={{ background: fill, paddingLeft: 12, borderRadius: 4, zIndex: 20, fontWeight: 600 }}",
      "    />",
      "  );",
      "}",
    ];
    const { status, rules } = run("bad-style.tsx", bad);
    expect(rules).toEqual([
      "inline-presentation-style",
      "inline-presentation-style",
      "inline-presentation-style",
      "inline-presentation-style",
      "inline-presentation-style",
    ]);
    expect(status).toBe(1);
  });

  it("allows dynamic geometry styles and delegates fontSize to inline-type-declaration", () => {
    const mixed = [
      "import type { CSSProperties } from 'react';",
      "export function MixedStyle() {",
      "  return (",
      "    <>",
      "      <div style={{ width: '50%', left: '10%', top: 4, transform: 'translateX(0)', '--columns': 3 } as CSSProperties} />",
      "      <p style={{ fontSize: 13 }} />",
      "    </>",
      "  );",
      "}",
    ];
    const { status, rules } = run("mixed-style.tsx", mixed);
    expect(rules).toEqual(["inline-type-declaration"]);
    expect(status).toBe(1);
  });
});

describe("the composition rules on primitive exemptions for layout rules", () => {
  beforeEach(conformance.open);

  afterEach(conformance.close);

  it("exempts primitives from all five layout rules while keeping theme and spacing rules", () => {
    const primitive = [
      "export function Probe() {",
      "  return (",
      "    <section className='overflow-y-auto h-screen w-[240px] z-50 bg-blue-500 p-4'>",
      "      <select><option>a</option></select>",
      "      <span style={{ paddingLeft: 12 }} />",
      "    </section>",
      "  );",
      "}",
    ];
    const { status, rules } = run("probe.tsx", primitive, [
      "--primitive",
      conformance.at("tree/probe.tsx"),
    ]);
    expect(rules).toEqual(["palette-utility"]);
    expect(status).toBe(1);
  });
});
