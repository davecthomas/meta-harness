import { expect, test } from "vitest";
import { readDiff } from "./diff";
import { outputParts, outputText, type Shown } from "../toolCalls";
import { codePart, markdownParts, textOf, type Part } from "./parts";

// Text goes to the page in parts, and no part may change what it says.
test.each([
  "Plain words.",
  "Before\n```python\nx = 1\n\ny = 2\n```\nAfter",
  "```js\nlet a;\n```",
  "```js\nlet a;\n```\n```py\nb = 1\n```\n",
  "An open fence\n```js\nlet a;",
  "An empty one\n```js\n```\nend",
  "```\nno name\n```\nthen `code` and ```code``` in a line\n~~~\nx\n~~~",
  "# One\n\n- **two**\n  ```toml\n  a = 1\n  ```\n\n",
  "",
])("a Markdown text's parts leave every character where it was: %j", (text) => {
  expect(textOf(markdownParts(text))).toBe(text);
});

test("the words around a fenced block are Markdown, and neither of its fences is in them", () => {
  const blocks = markdownParts("# One\n```toml\na = 1\n```\nTwo\n```\nx\n```\n```js\n```").map((part) => (typeof part === "string" ? part : [part.block.language, part.block.text]));
  expect(blocks.filter((part) => part !== "\n")).toEqual([["markdown", "# One"], "```toml", ["toml", "a = 1"], "```", ["markdown", "Two\n```\nx\n```\n```js\n```"]]);
});

const NONE: Shown = { file: "", numbered: false };
const code = (parts: Part[]) => parts.flatMap((part) => (typeof part === "string" ? [] : [[part.block.language, part.block.text]]));
const GREP = "src/a-1-b.py-6-\"\"\"One\nsrc/a-1-b.py:7:two\"\"\"\nsrc/a-1-b.py:9:x = {1: 2}\n--\nconsole/b.tsx:12:<b>a:3:b</b>\nconsole/b.tsx-13-\nLICENSE:3:The words";

test("lines grep numbered are their files' code, and lines next to each other are one block", () => {
  const parts = outputParts(outputText(GREP), NONE);
  expect(textOf(parts)).toBe(GREP);
  expect(code(parts)).toEqual([["py", "\"\"\"One\ntwo\"\"\""], ["py", "x = {1: 2}"], ["", "--"], ["tsx", "<b>a:3:b</b>\n"], ["", "The words"]]);
  expect(textOf([parts[0]])).toBe("src/a-1-b.py-6-\"\"\"One\nsrc/a-1-b.py:7:two\"\"\"");
});

test("a folder's own number is not a line's, and the next line of another file is another block", () => {
  const text = "lib-1.2-3-x/a.py-6-x = 1\nlib-1.2-3-x/a.py:7:y = 2\nb.ts:8:let z";
  expect(code(outputParts(outputText(text), NONE))).toEqual([["py", "x = 1\ny = 2"], ["ts", "let z"]]);
});

test("lines around a match keep their file's language when the match itself was cut away", () => {
  expect(code(outputParts(outputText("src/a-1-b.py-6-x = 1\nsrc/a-1-b.py-7-y = 2"), NONE))).toEqual([["py", "x = 1\ny = 2"]]);
});

test("the lines of one file grep numbered take the file from the command", () => {
  const text = "3-def f():\n4:    return 1\n--\n17:x = 2";
  const parts = outputParts(outputText(text), { file: "a.py", numbered: true });
  expect(textOf(parts)).toBe(text);
  expect(code(parts)).toEqual([["py", "def f():\n    return 1"], ["", "--"], ["py", "x = 2"]]);
  // A command that prints the file itself gives its lines whole, whatever they start with.
  expect(code(outputParts(outputText("3: a\n4: b"), { file: "a.yml", numbered: false }))).toEqual([["yml", "3: a\n4: b"]]);
});

test.each<[string, unknown, Shown | null]>([
  ["a line that names no place", "a.py:1:x = 1\nBinary file b matches", NONE],
  ["a checker's messages, which have a column", "a.py:1:5: E501 line too long\na.py:2:1: F401 unused", NONE],
  ["files with no known language", "LICENSE:1:a\nbin/go:2:b", NONE],
  ["numbers with no file", "1:x = 1\n2:y = 2", NONE],
  ["a failed call, whose output is its error", "a.py:1: error: no such name", null],
])("%s leaves an output plain", (_what, text, shown) => {
  expect(code(outputParts(outputText(text), shown))).toEqual([["", text]]);
});

test("the last line of an output the harness cut may be too short to name its place", () => {
  const cut = (preview: string) => code(outputParts(outputText({ truncated: true, chars: 900, preview }), NONE));
  expect(cut("a.py:1:x = 1\na.p")).toEqual([["py", "x = 1"], ["", "a.p"]]);
  expect(cut("a.py:1:x = 1\na.p\na.py:3:y")).toEqual([["", "a.py:1:x = 1\na.p\na.py:3:y"]]);
});

test("an output's first lines and the rest of them are cut from the same blocks", () => {
  const out = outputText(GREP);
  const [first, rest] = [outputParts(out, NONE, 0, 2, "  "), outputParts(out, NONE, 1)];
  const lines = GREP.split("\n");
  expect(textOf(first)).toBe(lines.slice(0, 2).map((line) => `  ${line}`).join("\n"));
  expect(textOf(rest)).toBe(lines.slice(1).join("\n"));
  expect(code(first)[0]).toEqual(code(rest)[0]);
  expect(textOf(outputParts(out, NONE, 3, 4))).toBe("--");
});

test("an output's escape codes are never shown, whatever they do", () => {
  const text = "\x1b]0;title\x07\x1b[1;31mFAILED\x1b[0m a.py\x1b[K\n\x1b[2Aok";
  expect(textOf([codePart("ansi", text, 0, Infinity, "  ")])).toBe("  FAILED a.py\n  ok");
});

const SHOW = `commit 1f2e
    Say hello

diff --git a/a.py b/a.py
index 1..2 100644
--- a/a.py
+++ b/a.py
@@ -1,3 +1,3 @@ def f():
 x = 1
--- not a header
+y = 2

\\ No newline at end of file
diff --git a/b.ts b/b.ts
--- a/b.ts
+++ b/b.ts
@@ -9 +9 @@
-let a;
+let b;
- a list, after the diff`;

test("a diff's lines keep every character, and a hunk ends where its header says", () => {
  const lines = readDiff(SHOW);
  expect(lines.map((line) => line.mark + line.text).join("\n")).toBe(SHOW);
  expect(lines.filter((line) => line.kind !== "words").map((line) => [line.kind, line.language, line.hunk])).toEqual([
    ["hunk", "", 1], ["ctx", "py", 1], ["del", "py", 1], ["add", "py", 1], ["ctx", "py", 1],
    ["hunk", "", 2], ["del", "ts", 2], ["add", "ts", 2],
  ]);
  expect(lines.at(-1)).toMatchObject({ kind: "words", text: "- a list, after the diff" });
});
