import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test } from "vitest";
import type { MhEvent } from "../api";
import { colorOf, colorsHere } from "../code/testColors";
import { describe, type Line } from "../terminal";
import { Terminal } from "./Terminal";

beforeEach(() => window.localStorage.clear());
afterEach(() => window.localStorage.clear());

const prompt = (position: number, template: string, detail: string): Line =>
  ({ position, kind: "info", text: `10:00:00 prompt (${template})`, detail });
const turn = (position: number, n: number): Line => ({ position, kind: "turn", text: `── turn ${n} ──` });

const openOf = (template: string) => screen.getByText(`10:00:00 prompt (${template})`).closest("details")!.open;

test("a run's prompt shows expanded at the top of its run, with its full text", () => {
  render(<Terminal lines={[prompt(1, "repo-task-v1", "Fix the bug."), turn(2, 1)]} />);
  const log = screen.getByRole("log");
  expect(log.firstElementChild!.tagName).toBe("DETAILS");
  expect(openOf("repo-task-v1")).toBe(true);
  expect(log.querySelector("details pre")!.textContent).toBe("Fix the bug.");
});

test("a collapsed prompt stays collapsed as the run's output grows", () => {
  const first = [prompt(1, "repo-task-v1", "Fix the bug."), turn(2, 1)];
  const { rerender } = render(<Terminal lines={first} />);
  fireEvent.click(screen.getByText("10:00:00 prompt (repo-task-v1)"));
  expect(openOf("repo-task-v1")).toBe(false);

  rerender(<Terminal lines={[...first, turn(3, 2), turn(4, 3)]} />);
  expect(openOf("repo-task-v1")).toBe(false);

  // Opened again, it stays open.
  fireEvent.click(screen.getByText("10:00:00 prompt (repo-task-v1)"));
  expect(openOf("repo-task-v1")).toBe(true);
});

test("a collapsed prompt stays collapsed for its run in another terminal, and other runs' prompts do not", () => {
  const lines = [prompt(1, "repo-task-v1", "Fix the bug."), turn(2, 1), prompt(5, "review-v1", "Review it."), turn(6, 1)];
  render(<Terminal lines={lines} />);
  fireEvent.click(screen.getByText("10:00:00 prompt (repo-task-v1)"));
  cleanup();

  // The same run's prompt, shown again (a reload, a tile): still collapsed. The review run's is its own.
  render(<Terminal lines={lines} />);
  expect(openOf("repo-task-v1")).toBe(false);
  expect(openOf("review-v1")).toBe(true);
  cleanup();

  // A fix run that starts later shows its prompt expanded.
  render(<Terminal lines={[...lines, prompt(9, "fix-v1", "Fix the findings.")]} />);
  expect(openOf("fix-v1")).toBe(true);
});

// A run's events as the terminal's lines. The clock is in the reader's own time zone, so a line is compared after it.
const lineOf = (position: number, event_type: string, payload: Record<string, unknown>): Line =>
  describe({ position, event_id: `e-${position}`, event_type, time_utc: "2026-11-07T20:00:01Z", source: "run", actor: null, run_id: "t-1:run-1", task_id: "t-1", payload } as MhEvent)!;
const said = (position: number) => screen.getByRole("log").children[position - 1].textContent!.replace(/^\S+( [AP]M)?\s/, "");
const drawn = (position: number) => screen.getByRole("log").children[position - 1] as HTMLElement;

test("a command, a file read and the model's code show as plain text, then in their colors on the same lines", async () => {
  const colors = colorsHere();
  const python = "import re\n\n\ndef f():\n    return 'a'\n\n\nclass A:\n    pass";
  const lines = [
    lineOf(1, "model_text", { text: "I add this:\n```python\nreturn 1\n```\nThen I run it." }),
    lineOf(2, "tool_call", { tool: "bash", tool_call_id: "c1", args: { command: "for f in *.py; do echo \"$f\"; done" } }),
    lineOf(3, "tool_result", { tool: "bash", tool_call_id: "c1", output: "import re" }),
    lineOf(4, "tool_call", { tool: "read", tool_call_id: "c2", args: { path: "src/a.py" } }),
    lineOf(5, "tool_result", { tool: "read", tool_call_id: "c2", output: python }),
  ];
  render(<Terminal lines={lines} />);
  const before = lines.map((line) => said(line.position));
  expect(before[0]).toBe("I add this:\n```python\nreturn 1\n```\nThen I run it.");
  expect(before[1]).toBe('$ for f in *.py; do echo "$f"; done');
  expect(drawn(1).querySelector("span")).toBeNull();

  await colors.colored();
  expect(lines.map((line) => said(line.position))).toEqual(before);
  expect(colorOf("return", drawn(1))).not.toBe("");
  expect(colorOf("for", drawn(2))).not.toBe("");
  // The output of a command that prints no one file stays plain: its words do not say what it is.
  expect(drawn(3).querySelector("span")).toBeNull();
  expect(colorOf("def", drawn(5))).not.toBe("");
  // The folded lines are the same block of code as the ones above them.
  expect(colorOf("class", drawn(5).querySelector("pre")!)).toBe(colorOf("def", drawn(5)));
  expect(colors.asked.filter((text) => text === python)).toHaveLength(1);
});

test("an output takes the file of the newest call with its id, and a failed read's error names none", async () => {
  const colors = colorsHere();
  render(<Terminal lines={[
    lineOf(1, "tool_call", { tool: "read", tool_call_id: "c", args: { path: "notes" } }),
    lineOf(2, "tool_result", { tool: "read", tool_call_id: "c", output: "return 1" }),
    lineOf(3, "tool_call", { tool: "read", tool_call_id: "c", args: { path: "a.py" } }),
    lineOf(4, "tool_result", { tool: "read", tool_call_id: "c", output: "return 1" }),
    lineOf(5, "tool_result", { tool: "read", tool_call_id: "c", output: "return 1", is_error: true }),
  ]} />);
  await colors.colored();
  expect([2, 4, 5].map((position) => Boolean(colorOf("return", drawn(position))))).toEqual([false, true, false]);
});

test("escape codes color an output and never show, and its other words keep the line's color", async () => {
  const colors = colorsHere();
  render(<Terminal lines={[lineOf(1, "tool_result", { tool: "bash", tool_call_id: "c", is_error: true, output: "a.py \u001b[32mPASSED\u001b[0m\nb.py \u001b[1;31mFAILED\u001b[0m" })]} />);
  expect(said(1)).toBe("  a.py PASSED\n  b.py FAILED");
  await colors.colored();
  expect(said(1)).toBe("  a.py PASSED\n  b.py FAILED");
  expect(colorOf("PASSED")).not.toBe("");
  expect(colorOf("FAILED")).not.toBe(colorOf("PASSED"));
  expect(colorOf("a.py")).toBe("");
});

test("a diff in an output is drawn line by line in its file's colors, over the first lines and the folded ones", async () => {
  const colors = colorsHere();
  const diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,3 +1,3 @@\n import re\n-return 1\n+return 2\n x = 'a'";
  render(<Terminal lines={[lineOf(1, "tool_result", { tool: "bash", tool_call_id: "c", output: diff })]} />);
  await colors.colored();
  const [removed, added] = ["-return 1", "+return 2"].map((words) => [...drawn(1).querySelectorAll<HTMLElement>(".code-line")].find((line) => line.textContent!.trim() === words)!);
  expect(removed.style.background).toBe("var(--code-removed)");
  expect(added.style.background).toBe("var(--code-added)");
  expect(added.closest("pre")).not.toBeNull();
  expect(colorOf("return", removed)).not.toBe("");
  expect(colorOf("return", added)).toBe(colorOf("return", removed));
  expect(drawn(1).querySelector("summary")!.textContent).toMatch(/-return 1\n {2}… 2 more lines$/);
});

test("the model's words, an answer and a run's prompt are Markdown, and plain words look as they did", async () => {
  const colors = colorsHere();
  const text = "# What changed\n\nThe `Talk` button **throbs**, see [it](http://x):\n- one\n```hcl\na = \"b\"\n```\n```\n# no name\n```\nDone.";
  render(<Terminal lines={[
    lineOf(1, "model_text", { text }),
    lineOf(2, "turn_finished", { text }),
    lineOf(3, "task_question_answered", { answer: text }),
    lineOf(4, "run_prompt", { template: "repo-task-v1", prompt: text }),
    lineOf(5, "model_text", { text: "Need to install deps." }),
  ]} />);
  await colors.colored();
  for (const at of [1, 2, 3, 4]) {
    const within = at === 4 ? drawn(at).querySelector("pre")! : drawn(at);
    expect(within.textContent!.endsWith(text), `line ${at}`).toBe(true);
    expect(["# What changed", "`Talk`", "-", '"b"'].map((words) => colorOf(words, within)), `line ${at}`).not.toContain("");
    expect([...within.querySelectorAll("span")].filter((el) => el.style.fontWeight === "700").map((el) => el.textContent), `line ${at}`).toEqual(["# What changed", "**throbs**"]);
    // A block whose fence has no name is code of no language, not a heading, and what comes after it is words again.
    expect(colorOf("# no name", within), `line ${at}`).toBe("");
    expect(colorOf("Done.", within), `line ${at}`).toBe("");
  }
  expect(said(5)).toBe("Need to install deps.");
  expect([...drawn(5).querySelectorAll("span")].every((el) => !el.getAttribute("style"))).toBe(true);
});

test("lines grep numbered take their file's colors, from the command or from the output, and their numbers stay plain", async () => {
  const colors = colorsHere();
  const one = "3:return 1\n4-return 2";
  const several = "a.py:3:return 1\nb.ts:9:let a = 1";
  render(<Terminal lines={[
    lineOf(1, "tool_call", { tool: "bash", tool_call_id: "c1", args: { command: "grep -n -A1 return a.py" } }),
    lineOf(2, "tool_result", { tool: "bash", tool_call_id: "c1", output: one }),
    lineOf(3, "tool_call", { tool: "bash", tool_call_id: "c2", args: { command: "grep -c return a.py" } }),
    lineOf(4, "tool_result", { tool: "bash", tool_call_id: "c2", output: one }),
    lineOf(5, "tool_result", { tool: "bash", output: several }),
    lineOf(6, "tool_result", { tool: "bash", output: several, is_error: true }),
  ]} />);
  await colors.colored();
  expect([2, 4, 5, 6].map((position) => said(position))).toEqual([one, one, several, several].map((text) => text.replace(/^/gm, "  ")));
  expect([2, 4, 5, 6].map((position) => Boolean(colorOf("return", drawn(position))))).toEqual([true, false, true, false]);
  expect(colorOf("let", drawn(5))).toBe(colorOf("return", drawn(5)));
  // No span holds the number, so it has the color of the line around it.
  expect([...drawn(5).querySelectorAll("span")].some((el) => el.textContent!.includes("3:"))).toBe(false);
});
