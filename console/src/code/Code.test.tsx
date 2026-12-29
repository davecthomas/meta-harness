import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { beforeEach, expect, test } from "vitest";
import { theme } from "../theme";
import { CodeBlock } from "./Code";
import { codePart } from "./parts";
import { colorOf, colorsHere } from "./testColors";

let colors: ReturnType<typeof colorsHere>;
beforeEach(() => {
  colors = colorsHere();
});

const page = (block: React.ReactNode, scheme: "light" | "dark" = "dark") => <MantineProvider theme={theme} forceColorScheme={scheme}>{block}</MantineProvider>;
const shown = () => screen.getByTestId("code");

test("code shows at once as plain text, then in its colors, and says the same in both", async () => {
  const text = "def f():\n    return 'a'  # done";
  render(page(<CodeBlock data-testid="code" language="python" text={text} />));
  expect(shown().textContent).toBe(text);
  expect(shown().querySelector("span")).toBeNull();

  await colors.colored();
  expect(shown().textContent).toBe(text);
  const drawn = ["def", "f", "return", "'a'", "# done"].map((words) => colorOf(words));
  expect(drawn.every(Boolean)).toBe(true);
  expect(new Set(drawn).size).toBeGreaterThan(3);
});

test("a string over several lines is one string, and a line that stays plain is whole", async () => {
  render(page(<CodeBlock data-testid="code" language="py" text={'"""one\ntwo\n"""\nx'} />));
  await colors.colored();
  expect(colorOf("two")).toBe(colorOf('"""one'));
  expect(colorOf("two")).not.toBe("");
  expect(shown().textContent).toBe('"""one\ntwo\n"""\nx');
});

test("a language Shiki does not have, and code that names none, stay plain", async () => {
  render(page(<><CodeBlock data-testid="code" language="nonesuch" text="def f(): 1" /><CodeBlock text="def f(): 1" /></>));
  await colors.colored();
  expect(shown().querySelector("span")).toBeNull();
  expect(colors.asked).toEqual(["def f(): 1"]);
});

test("the same block shown again is colored at once and asked for once", async () => {
  const block = <CodeBlock data-testid="code" language="py" text="return 1" />;
  const { unmount } = render(page(block));
  await colors.colored();
  unmount();
  render(page(block));
  expect(colorOf("return")).not.toBe("");
  expect(colors.asked).toEqual(["return 1"]);
});

test("a theme that changes never leaves the other theme's colors, before its own arrive or after", async () => {
  const block = <CodeBlock data-testid="code" language="py" text="return 1" />;
  const { rerender } = render(page(block, "dark"));
  await colors.colored();
  const dark = colorOf("return");
  expect(dark).not.toBe("");
  rerender(page(block, "light"));
  expect(colorOf("return")).toBe("");
  await colors.colored();
  expect(colorOf("return")).not.toBe("");
  expect(colorOf("return")).not.toBe(dark);
  // Back again, its colors are kept.
  rerender(page(block, "dark"));
  expect(colorOf("return")).toBe(dark);
});

test("a diff's line keeps its marker and its tint, and its code takes its file's colors", async () => {
  const diff = "--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return 'a'\n";
  render(page(<CodeBlock data-testid="code" language="diff" text={diff} />));
  const lines = () => [...shown().querySelectorAll<HTMLElement>(".code-line")];
  const before = lines().map((line) => line.style.background);
  // The line break at the end draws no empty line after the last one.
  expect(before.slice(2)).toEqual(["var(--code-hunk)", "", "var(--code-removed)", "var(--code-added)"]);

  await colors.colored();
  expect(lines().map((line) => line.style.background)).toEqual(before);
  expect(lines()[4].textContent).toBe("-    return 1\n");
  expect(lines()[5].textContent).toBe("+    return 'a'\n");
  for (const line of [lines()[4], lines()[5]]) expect(colorOf("return", line)).not.toBe("");
  expect(colorOf("'a'", lines()[5])).not.toBe("");
  // Every character of the diff is on the page: what a person approves is what they read.
  expect(shown().textContent).toBe(diff);
});

test("a diff with no hunk is colored whole, and the words after a diff start on the next line", async () => {
  render(page(<CodeBlock data-testid="code" language="diff" text={"-a\n+b"} />));
  await colors.colored();
  expect(shown().textContent).toBe("-a\n+b");
  expect(colorOf("+b")).not.toBe(colorOf("-a"));
  expect(shown().querySelector(".code-line")).toBeNull();
});

test("the text before a line of code stays on the page, plain, also before a line of a diff", async () => {
  const part = (language: string, text: string) => ({ ...codePart(language, text), before: text.split("\n").map((_line, i) => `a:${i}:`) });
  render(page(<CodeBlock data-testid="code" parts={[part("py", "return 1\n\nx = 2"), "\n", part("diff", "@@ -1 +1 @@\n-a\n+b")]} />));
  await colors.colored();
  expect(shown().textContent).toBe("a:0:return 1\na:1:\na:2:x = 2\na:0:@@ -1 +1 @@\na:1:-a\na:2:+b");
  expect(colorOf("return", shown())).not.toBe("");
  expect([...shown().querySelectorAll("span")].some((el) => el.textContent!.includes("a:"))).toBe(false);
});

// Every block of code is drawn by code/Code.tsx, so a new one is colored and none is drawn two ways. These show words.
const WORDS: Record<string, string> = {
  "components/Terminal.tsx": "the rest of a line, whose code it draws with Parts",
  "features/goals/SpecView.tsx": "a goal's document, as its author wrote it",
  "features/plan/ReviewFindings.tsx": "a passage of a goal's document",
  "features/tasks/FailureGroups.tsx": "a recorded error",
  "features/tasks/Timeline.tsx": "a run's prompt",
};
const sources = import.meta.glob("/src/**/*.tsx", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

test("only the shared piece draws a block of code", () => {
  const drawing = Object.entries(sources)
    .filter(([path, text]) => !/\.test\./.test(path) && /<Code\s[^>]*\bblock\b|<pre\b/.test(text))
    .map(([path]) => path.replace("/src/", ""))
    .filter((path) => path !== "code/Code.tsx")
    .sort();
  expect(drawing, "draw the code with CodeBlock (code/Code.tsx), or name the file here with the words it shows").toEqual(Object.keys(WORDS).sort());
});
