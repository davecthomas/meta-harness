import { bundledLanguages } from "shiki/langs";
import { expect, test } from "vitest";
import { fileShown, outputBlock, outputText, callParts } from "../toolCalls";
import { readDiff } from "./diff";
import { ANSI, DIFF, languageOfPath } from "./languages";
import { fencedParts, type Part } from "./parts";

const languageIn = (parts: Part[]) => parts.flatMap((part) => (typeof part === "string" ? [] : [part.block.language]))[0] ?? "";
const fence = (line: string) => languageIn(fencedParts(`Do this:\n${line}\nx = 1\n${line.slice(0, 3)}\nDone.`));
const printed = (command: string) => languageOfPath(fileShown("bash", { command }));
const output = (text: string, file = "") => outputBlock(outputText(text), file).language;
const diffOf = (headers: string) => readDiff(`${headers}\n@@ -1 +1 @@\n-a\n+b`).at(-1)!.language;

test.each<[string, string, string]>([
  ["a file by its ending", languageOfPath("src/app/main.py"), "py"],
  ["an ending in capitals", languageOfPath("SRC/MAIN.PY"), "py"],
  ["an ending Shiki has no alias for", languageOfPath("include/list.h"), "cpp"],
  ["a file by its whole name", languageOfPath("deploy/Makefile"), "make"],
  ["a file named for what it builds", languageOfPath("Dockerfile.dev"), "docker"],
  ["a file whose name says nothing", languageOfPath("bin/go"), ""],
  ["a command", languageIn(callParts("bash", { command: "npm test" })), "shellscript"],
  ["a call with no command or file", languageIn(callParts("update_plan", { steps: [1] })), "json"],
  ["a file tool, whose line is words", languageIn(callParts("read", { path: "a.py" })), ""],
  ["the output of a read", languageOfPath(fileShown("read", { path: "console/src/App.tsx" })), "tsx"],
  ["the output of a command that prints a file", printed("cat src/a.rs"), "rs"],
  ["some of a file's lines, after a cd", printed("cd /workspace && sed -n '1,80p' src/a.go"), "go"],
  ["the end of a file", printed("tail -n 20 conf/app.yml"), "yml"],
  ["two files, which are not one", printed("cat a.py b.js"), ""],
  ["a file sent on to another command", printed("cat a.py | wc -l"), ""],
  ["a command that names a file and prints something else", printed("wc -l a.py"), ""],
  ["output with escape codes, whatever file it is of", output("\x1b[32mPASSED\x1b[0m", "a.py"), ANSI],
  ["output with a diff's headers", output("--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b"), DIFF],
  ["output with plus signs and no diff in it", output("+++ done\n+1"), ""],
  ["a named code block", fence("```python"), "python"],
  ["a code block with more after its name", fence("```ts title=\"a.ts\""), "ts"],
  ["a code block fenced with tildes", fence("~~~sh"), "sh"],
  ["a code block with no name", fence("```"), ""],
  ["a diff's changed file", diffOf("--- a/src/x.rs\n+++ b/src/x.rs"), "rs"],
  ["a diff's new file", diffOf("--- /dev/null\n+++ b/src/x.tsx"), "tsx"],
  ["a diff's deleted file", diffOf("--- a/src/x.sql\n+++ /dev/null"), "sql"],
])("the language of %s", (_what, found, language) => {
  expect(found).toBe(language);
});

test("every language the tables name is one Shiki has", async () => {
  const [source] = Object.values(import.meta.glob("./languages.ts", { query: "?raw", import: "default", eager: true })) as string[];
  const tables = source.slice(source.indexOf("const ENDINGS"), source.indexOf("// The language of a file"));
  const names = [...tables.matchAll(/: "([\w-]+)"/g)].map((found) => found[1]);
  expect(names.length).toBeGreaterThan(50);
  expect(names.filter((name) => !Object.hasOwn(bundledLanguages, name))).toEqual([]);
});
