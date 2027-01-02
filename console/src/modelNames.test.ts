import ts from "typescript";
import { expect, test } from "vitest";

// Outside Configuration a person reads a model by its name alone, which display.ts writes (modelName). They never
// read the harness profile it runs on, nor the pair the records name it by, harness:<profile>/<engine>:<model>. This
// test fails a file that reads a pair's parts itself, and one that writes the word "profile" where a person reads it.

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// Configuration's own pages show the profiles, and display.ts holds the one function that reads a pair.
const MAY = /^features\/config\/|^display\.ts$/;
// The tests, and the worlds only they draw, hold pairs as the services send them.
const FIXTURES = /\.test\.|(^|\/)test[A-Z]\w*\.tsx?$/;

// The files outside Configuration that write "profile", each with why no person reads a harness profile's name there.
// This list never grows: a new page names a model with modelName and links to Configuration with ConfigLink.
const WRITES_PROFILE: Record<string, string> = {
  "code/languages.ts": "the shell's .profile file, whose code a block colors",
  "features/admin/ScaleMemory.tsx": "its link to Harness profiles, drawn by ConfigLink for those who can open it",
  "features/tasks/Remedies.tsx": "its link to Harness profiles, drawn by ConfigLink for those who can open it",
  "features/help/topics.ts": "the sysadmin's topic on it, which HelpPage.test.tsx keeps from everyone else",
};

// Each place in a file's source that reads a pair's parts or writes "profile", as "file:line what". It reads the
// strings, the templates, the text of a page and the patterns, and leaves out comments and the files a line imports.
function offenders(file: string, source: string): string[] {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, file.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const found: string[] = [];
  const visit = (node: ts.Node) => {
    const written =
      ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node) || ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node) || ts.isJsxText(node) || ts.isRegularExpressionLiteral(node);
    if (written && !ts.isImportDeclaration(node.parent)) {
      const line = tree.getLineAndCharacterOfPosition(node.getStart()).line + 1;
      if (node.text.includes("harness:")) found.push(`${file}:${line} reads a pair`);
      if (/\bprofiles?\b/i.test(node.text)) found.push(`${file}:${line} writes profile`);
    }
    ts.forEachChild(node, visit);
  };
  visit(tree);
  return found;
}

const scanned = Object.entries(sources)
  .map(([path, text]) => [path.replace("/src/", ""), text] as const)
  .filter(([file]) => !MAY.test(file) && !FIXTURES.test(file));

test("outside Configuration, no file reads a pair's parts itself or writes a harness profile for a person", () => {
  const found = scanned.flatMap(([file, text]) => offenders(file, text)).filter((line) => !(line.endsWith("writes profile") && line.split(":")[0] in WRITES_PROFILE));
  expect(found, "name the model with modelName of display.ts, and link to Configuration with ConfigLink").toEqual([]);
});

test("each file listed as writing profile still does, and the list holds no other", () => {
  const writes = new Set(scanned.flatMap(([file, text]) => offenders(file, text)).filter((line) => line.endsWith("writes profile")).map((line) => line.split(":")[0]));
  expect(Object.keys(WRITES_PROFILE).filter((file) => !writes.has(file)), "take the file off the list").toEqual([]);
  expect(Object.keys(WRITES_PROFILE).length).toBeLessThanOrEqual(4);
});

test("the scan finds each way a file reads a pair or writes a profile, and leaves a comment and a model's name alone", () => {
  const source = [
    'const a = pair.replace(/^harness:/, "");',
    'const b = pair.startsWith("harness:") ? pair.split("/")[1] : pair;',
    "const c = <Text>{model}, profile {profile}</Text>;",
    "const d = `on the ${name} profile`;",
    'const e = <Anchor title="Harness profiles">Open</Anchor>;',
    "// A comment may say harness:pi-lean/claude:opus and profile.",
    "const f = <Text>{modelName(pair)}</Text>;",
    "const g = step.profile;",
  ].join("\n");
  expect(offenders("a.tsx", source)).toEqual([
    "a.tsx:1 reads a pair",
    "a.tsx:2 reads a pair",
    "a.tsx:3 writes profile",
    "a.tsx:4 writes profile",
    "a.tsx:5 writes profile",
  ]);
});
