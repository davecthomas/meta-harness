import ts from "typescript";
import { expect, test } from "vitest";

// display.ts writes every number, amount, percentage, date, time and duration the console shows, so one value reads
// the same on every page and in the locale the services write in. This test fails any other file that writes one
// itself.

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// The calls that write a number or a date in a locale of their own.
const FORMATS = new Set(["toFixed", "toLocaleString", "toLocaleDateString", "toLocaleTimeString"]);

// Each place in a file's source that writes a value itself, as "file:line what". It finds a call to toFixed or a
// toLocale... method, any use of Intl, a "$" written right before a value or a "%" right after one (in a template,
// in a page's text or with +), and a "$" or "%" on its own, as a dollar input's prefix or a percent's suffix is. It
// also finds a range written as it was stored: a `.from`, " to " and a `.to` with no function around them, which
// shows a person "2026-12-15 to 2026-12-21".
function copies(file: string, source: string): string[] {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, file.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const found: string[] = [];
  const at = (node: ts.Node, what: string) => found.push(`${file}:${tree.getLineAndCharacterOfPosition(node.getStart()).line + 1} ${what}`);
  const added = (node: ts.Node) => ts.isBinaryExpression(node.parent) && node.parent.operatorToken.kind === ts.SyntaxKind.PlusToken;
  const named = (node: ts.Node | undefined, name: string) => !!node && ts.isPropertyAccessExpression(node) && node.name.text === name;
  const visit = (node: ts.Node) => {
    if (ts.isTemplateExpression(node)) {
      node.templateSpans.forEach((span, i) => {
        if (named(span.expression, "from") && span.literal.text === " to " && named(node.templateSpans[i + 1]?.expression, "to")) at(span, "a range as stored");
      });
    } else if (ts.isJsxElement(node) || ts.isJsxFragment(node)) {
      node.children.forEach((child, i) => {
        const [between, last] = [node.children[i + 1], node.children[i + 2]];
        if (ts.isJsxExpression(child) && named(child.expression, "from") && between && ts.isJsxText(between) && between.text.trim() === "to" && last && ts.isJsxExpression(last) && named(last.expression, "to")) {
          at(child, "a range as stored");
        }
      });
    }
    if (ts.isPropertyAccessExpression(node) && FORMATS.has(node.name.text) && ts.isCallExpression(node.parent) && node.parent.expression === node) {
      at(node, node.name.text);
    } else if (ts.isIdentifier(node) && node.text === "Intl") {
      at(node, "Intl");
    } else if ((ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isJsxText(node)) && node.text.endsWith("$")) {
      at(node, "$ before a value");
    } else if ((ts.isTemplateMiddle(node) || ts.isTemplateTail(node) || ts.isJsxText(node)) && /^\s*%/.test(node.text)) {
      at(node, "% after a value");
    } else if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      const parent = node.parent as ts.BinaryExpression;
      if (node.text.endsWith("$") && added(node) && parent.left === node) at(node, "$ before a value");
      else if (node.text.startsWith("%") && added(node) && parent.right === node) at(node, "% after a value");
      else if (node.text === "$" || node.text === "%") at(node, `"${node.text}" on its own`);
    }
    ts.forEachChild(node, visit);
  };
  visit(tree);
  return found;
}

test("every number, amount, percentage, date and time the console shows comes from display.ts", () => {
  const found = Object.entries(sources)
    .filter(([path]) => !/\.test\./.test(path) && path !== "/src/display.ts")
    .flatMap(([path, text]) => copies(path.replace("/src/", ""), text))
    .sort();
  expect(found, "write the value with a function of display.ts, and add one there if none says it").toEqual([]);
});

test("the scan finds each way a file writes a value itself", () => {
  const source = [
    "const a = <Text>${n} spent</Text>;",
    "const b = `budget $${n}`;",
    'const c = "$" + n;',
    "const d = <Text>{share}% done</Text>;",
    "const e = `${share}%`;",
    'const f = share + "% done";',
    'const g = <NumberInput prefix="$" />;',
    'const h = <NumberInput prefix={"$"} suffix={percent ? "%" : undefined} />;',
    "const i = n.toFixed(2);",
    "const j = n.toLocaleString();",
    'const k = new Date(at).toLocaleDateString("en-US");',
    "const l = new Date(at).toLocaleTimeString();",
    "const m = new Intl.NumberFormat().format(n);",
    "const o = `Cost from ${costs.from} to ${costs.to}`;",
    "const p = <Text>{costs.from} to {costs.to}</Text>;",
  ].join("\n");
  expect(copies("a.tsx", source)).toEqual([
    "a.tsx:1 $ before a value",
    "a.tsx:2 $ before a value",
    "a.tsx:3 $ before a value",
    "a.tsx:4 % after a value",
    "a.tsx:5 % after a value",
    "a.tsx:6 % after a value",
    'a.tsx:7 "$" on its own',
    'a.tsx:8 "$" on its own',
    'a.tsx:8 "%" on its own',
    "a.tsx:9 toFixed",
    "a.tsx:10 toLocaleString",
    "a.tsx:11 toLocaleDateString",
    "a.tsx:12 toLocaleTimeString",
    "a.tsx:13 Intl",
    "a.tsx:14 a range as stored",
    "a.tsx:15 a range as stored",
  ]);
});

test("the scan leaves alone a value display.ts writes and text that only holds a sign", () => {
  const source = [
    "const a = <Text>{money(n)} spent</Text>;",
    "const b = `${percent(share)} done`;",
    "const c = <Text>Costs in US dollars ($), shares in percent (%)</Text>;",
    "const d = `${n} runs`;",
    "const e = /^\\$/.test(text);",
    "const f = String(n);",
    "const g = `Cost from ${dateRange(costs.from, costs.to)}`;",
    "const h = `Status ${p.from} → ${p.to}`;",
  ].join("\n");
  expect(copies("a.tsx", source)).toEqual([]);
});
