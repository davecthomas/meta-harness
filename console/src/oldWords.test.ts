import ts from "typescript";
import { expect, test } from "vitest";

// An issue's plan and its build show on one page, so the console has no name for a planning run as a page of its own,
// and an issue in planning is never one with no task. This test fails a file whose text brings an old name back.
const OLD = /no task yet|planner task|plan review task/i;

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// Each old name in the text a file's code holds, as "file:line". A comment is no text a person reads.
function found(file: string, source: string): string[] {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, file.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const out: string[] = [];
  const visit = (node: ts.Node) => {
    const text = ts.isStringLiteralLike(node) || ts.isTemplateHead(node) || ts.isTemplateMiddleOrTemplateTail(node) || ts.isJsxText(node) ? node.text : "";
    if (OLD.test(text.replace(/\s+/g, " "))) out.push(`${file}:${tree.getLineAndCharacterOfPosition(node.getStart()).line + 1}`);
    ts.forEachChild(node, visit);
  };
  visit(tree);
  return out;
}

test("no text says an issue has no task yet, or names a planner task or a plan review task", () => {
  const all = Object.entries(sources).filter(([path]) => path !== "/src/oldWords.test.ts").flatMap(([path, text]) => found(path.replace("/src/", ""), text));
  expect(all, 'say "has not started" or "planning run"').toEqual([]);
});

test("the scan finds an old name in each kind of text, and leaves a comment alone", () => {
  const source = [
    'const a = "Planner task";',
    "const b = `${ref} has no task yet`;",
    "const c = <Text>Open the planner\n task</Text>;",
    "const d = `Plan review task`;",
    "// the planner task",
    'const e = "has not started";',
  ].join("\n");
  expect(found("a.tsx", source)).toEqual(["a.tsx:1", "a.tsx:2", "a.tsx:3", "a.tsx:5"]);
});
