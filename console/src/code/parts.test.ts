import { expect, test } from "vitest";
import { readDiff } from "./diff";
import { codePart, fencedParts, textOf } from "./parts";

// Text goes to the page in parts, and no part may change what it says.
test.each([
  "Plain words.",
  "Before\n```python\nx = 1\n\ny = 2\n```\nAfter",
  "```js\nlet a;\n```",
  "```js\nlet a;\n```\n```py\nb = 1\n```\n",
  "An open fence\n```js\nlet a;",
  "An empty one\n```js\n```\nend",
  "```\nno name\n```\nthen `code` and ```code``` in a line\n~~~\nx\n~~~",
])("a text's fenced code leaves every character where it was: %j", (text) => {
  expect(textOf(fencedParts(text))).toBe(text);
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
