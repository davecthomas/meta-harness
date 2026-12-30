import ts from "typescript";
import { expect, test } from "vitest";
import { fileUrl } from "./codeHost";

// codeHost.ts builds every link to a file on the code host, so each one opens at its line. This test fails any other
// file that builds one itself.

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// Each place in a file's source that builds an address with a file's part in it, "/blob/", as "file:line". A fixed
// address, written whole with no value in it, is not built.
function built(file: string, source: string): string[] {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, file.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const found: string[] = [];
  const visit = (node: ts.Node) => {
    const inTemplate = ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node);
    const added = (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) && ts.isBinaryExpression(node.parent) && node.parent.operatorToken.kind === ts.SyntaxKind.PlusToken;
    if ((inTemplate || added) && node.text.includes("/blob/")) found.push(`${file}:${tree.getLineAndCharacterOfPosition(node.getStart()).line + 1}`);
    ts.forEachChild(node, visit);
  };
  visit(tree);
  return found;
}

test("a link to a file opens at its lines, and a file GitHub renders opens as its lines", () => {
  const at = "https://github.com/o/r/blob/abc123";
  expect(fileUrl("o/r", "abc123", "src/exports.py", 12)).toBe(`${at}/src/exports.py#L12`);
  expect(fileUrl("o/r", "abc123", "docs/specs/voice-routes-tasks.md", 25, 28)).toBe(`${at}/docs/specs/voice-routes-tasks.md?plain=1#L25-L28`);
  expect(fileUrl("o/r", "abc123", "docs/Exports.RST", 3, 3)).toBe(`${at}/docs/Exports.RST?plain=1#L3`);
  expect(fileUrl("o/r", "abc123", "docs/a b#1.md")).toBe(`${at}/docs/a%20b%231.md?plain=1`);
  expect(fileUrl("o/r", "abc123", "Makefile", null, 4)).toBe(`${at}/Makefile`);
});

test("every link to a file on the code host comes from codeHost.ts", () => {
  const found = Object.entries(sources)
    .filter(([path]) => !/\.test\./.test(path) && path !== "/src/codeHost.ts")
    .flatMap(([path, text]) => built(path.replace("/src/", ""), text))
    .sort();
  expect(found, "link to a file with fileUrl of codeHost.ts").toEqual([]);
});

test("the scan finds each way a file builds such a link, and leaves a fixed address alone", () => {
  const source = [
    "const a = `https://github.com/${repo}/blob/${sha}/${path}`;",
    "const b = `${host}/blob/main/${path}#L${line}`;",
    'const c = "https://github.com/" + repo + "/blob/" + sha;',
    'const d = "https://github.com/o/r/blob/main/LICENSE";',
    "const e = fileUrl(repo, sha, path, line);",
    "const f = await answer.blob();",
  ].join("\n");
  expect(built("a.tsx", source)).toEqual(["a.tsx:1", "a.tsx:2", "a.tsx:3"]);
});
