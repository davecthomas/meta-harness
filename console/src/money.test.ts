import ts from "typescript";
import { expect, test } from "vitest";
import { dollarHours, moneyText, usd, usdAsSet, usdShort, usdTick, usdWhole } from "./money";

test("money reads as dollars and cents, alone and inside a sentence", () => {
  expect(usd("30.0000")).toBe("$30.00");
  expect(usd(0.8271)).toBe("$0.83");
  expect(usd(null)).toBe("$0.00");
  expect(usd(2512.5)).toBe("$2,512.50");
  expect(
    moneyText("run 2 needs about $3.1140076, and goal g-7bd41fcd41c3 has spent $31.3457854 of its $30.0000 budget, which leaves $0.8271 for each of its 2 running tasks"),
  ).toBe("run 2 needs about $3.11, and goal g-7bd41fcd41c3 has spent $31.35 of its $30.00 budget, which leaves $0.83 for each of its 2 running tasks");
  expect(moneyText("costs $5 a run, or $1.50")).toBe("costs $5.00 a run, or $1.50");
  expect(moneyText(null)).toBeNull();
});

test("a whole amount drops its cents, a month's cost rounds to the dollar, and an admin's price keeps its digits", () => {
  expect(usdShort("4")).toBe("$4");
  expect(usdShort("4.5")).toBe("$4.50");
  expect(usdShort(4.999)).toBe("$5");
  expect(usdShort("")).toBe("$0");
  expect(usdWhole(1234.4)).toBe("$1,234");
  expect(usdAsSet("0.7231")).toBe("$0.7231");
  expect(usdAsSet("1250.5")).toBe("$1,250.5");
  expect(usdShort("1250")).toBe("$1,250");
  expect(dollarHours(1234.5)).toBe("1,235");
  expect(usdTick(20, 40)).toBe("$20");
  expect(usdTick(0.5, 2)).toBe("$0.50");
  expect(dollarHours(123.4)).toBe("123");
  expect(dollarHours(12.34)).toBe("12.3");
  expect(dollarHours(1.234)).toBe("1.23");
});

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// Each place in a file's source that writes a dollar sign right before a value: "$${x}" in a template, "${x}" in a
// page's text, or "$" + x.
function dollarsWritten(file: string, source: string): string[] {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, file.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const found: string[] = [];
  const visit = (node: ts.Node) => {
    const beforeValue =
      ((ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isJsxText(node)) && node.text.endsWith("$")) ||
      ((ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) && node.text.endsWith("$") &&
        ts.isBinaryExpression(node.parent) && node.parent.operatorToken.kind === ts.SyntaxKind.PlusToken && node.parent.left === node);
    if (beforeValue) found.push(`${file}:${tree.getLineAndCharacterOfPosition(node.getStart()).line + 1}`);
    ts.forEachChild(node, visit);
  };
  visit(tree);
  return found;
}

test("every dollar amount the console writes comes from money.ts", () => {
  const found = Object.entries(sources)
    .filter(([path]) => !/\.test\./.test(path) && path !== "/src/money.ts")
    .flatMap(([path, text]) => dollarsWritten(path.replace("/src/", ""), text))
    .sort();
  expect(found, "write the amount with usd, usdShort, usdWhole, usdAsSet or usdTick (money.ts)").toEqual([]);
});

test("the scan finds a dollar sign written before a value", () => {
  expect(dollarsWritten("a.tsx", "const a = <Text>${n.toFixed(2)} spent</Text>;")).toEqual(["a.tsx:1"]);
  expect(dollarsWritten("a.ts", "const a = `budget $${n}`;\nconst b = `${x} and $${n}`;\nconst c = \"$\" + n;")).toEqual(["a.ts:1", "a.ts:2", "a.ts:3"]);
  expect(dollarsWritten("a.tsx", "const a = <NumberInput prefix=\"$\" />;\nconst b = `${n} runs`;\nconst c = <Text>{usd(n)}</Text>;")).toEqual([]);
});
