// Created by the meta-harness in run t-8428d41a637b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";

// Every state is said in words: a status badge, status icon or state dot with no text and no accessible name
// would show a state by color or shape alone. This reads the console's source and fails such an element.

const ALL = import.meta.glob<string>("/src/**/*.tsx", { query: "?raw", import: "default", eager: true });
const SOURCES = Object.entries(ALL).filter(([path]) => !path.endsWith(".test.tsx"));
const read = (name: string): string => ALL[`/src/components/${name}`] ?? "";

// The opening tag of each element of a kind: from "<Kind" to the ">" that closes it, past braces and strings.
function tags(source: string, kind: string): { tag: string; after: string }[] {
  const found: { tag: string; after: string }[] = [];
  const open = new RegExp(`<${kind}(?=[\\s>/])`, "g");
  for (let m = open.exec(source); m; m = open.exec(source)) {
    let depth = 0;
    let i = m.index + m[0].length;
    for (; i < source.length; i++) {
      const c = source[i];
      if (c === "{") depth++;
      else if (c === "}") depth--;
      else if (c === ">" && depth === 0 && source[i - 1] !== "=") break;
    }
    found.push({ tag: source.slice(m.index, i + 1), after: source.slice(i + 1) });
  }
  return found;
}

const named = (tag: string) => /\baria-label=/.test(tag) || /\baria-labelledby=/.test(tag);

// What a non-self-closing element holds, up to its closing tag.
function inside(after: string, kind: string): string {
  const end = after.indexOf(`</${kind}>`);
  return end < 0 ? "" : after.slice(0, end).trim();
}

function unsaid(kind: string): string[] {
  const bad: string[] = [];
  for (const [file, source] of SOURCES) {
    for (const { tag, after } of tags(source, kind)) {
      const selfClosing = tag.endsWith("/>");
      if (!named(tag) && (selfClosing || inside(after, kind) === "")) bad.push(`${file}: ${tag.slice(0, 80)}`);
    }
  }
  return bad;
}

test("a badge carries text or a name", () => {
  expect(SOURCES.flatMap(([, source]) => tags(source, "Badge")).length).toBeGreaterThan(10);
  expect(unsaid("Badge")).toEqual([]);
});

test("a state dot or indicator carries text or a name", () => {
  expect([...unsaid("ColorSwatch"), ...unsaid("Indicator")]).toEqual([]);
});

test("a status icon and a state label say their state in words", () => {
  const icon = read("StatusIcon.tsx");
  expect(icon).toMatch(/role="img"\s+aria-label=\{words\.label\}/);
  const label = read("StateLabel.tsx");
  expect(label).toMatch(/aria-label=\{says\}/);
  expect(label).toMatch(/\{children\}/);
  const badge = read("ui.tsx");
  expect(badge).toMatch(/<Badge[^>]*aria-label=[\s\S]*\{words\.label\}\s*<\/Badge>/);
});

test("a status icon or badge is always given a status", () => {
  const bad: string[] = [];
  for (const [file, source] of SOURCES) {
    for (const kind of ["StatusIcon", "StatusBadge", "StateLabel"]) {
      for (const { tag } of tags(source, kind)) {
        if (!/\b(status|state)=/.test(tag)) bad.push(`${file}: ${tag.slice(0, 80)}`);
      }
    }
  }
  expect(bad).toEqual([]);
});
