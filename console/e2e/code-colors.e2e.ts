import { expect, test, type Locator, type Page } from "@playwright/test";
import { serve } from "./world";

// Code takes its colors from a worker in the built console (src/code). jsdom has no worker, so only a real browser can
// say that the worker starts under the page's content policy, fetches a language's grammar and answers, and that the
// colors move nothing.

const NOW = "2026-12-02T10:00:00Z";
const PYTHON = "import re\n\n\ndef total(rows):\n    # Skips the header.\n    return sum(rows[1:])\n\n\nclass Export:\n    pass";
const DIFF = "diff --git a/src/export.py b/src/export.py\n--- a/src/export.py\n+++ b/src/export.py\n@@ -4,3 +4,3 @@\n def total(rows):\n-    return sum(rows)\n+    return sum(rows[1:])";
const SCRIPT = "from pathlib import Path\npath = Path('src/export.py')\npath.write_text(path.read_text().replace('rows)', 'rows[1:])'))  # The fix.";
const WORDS = "## What I change\n\nThe `total` helper **skips** the header now:\n- it takes `rows[1:]`\n- the test covers it";
const FOUND = "tests/test_export.py:3:def test_total():\ntests/test_export.py-4-    assert total([0, 1]) == 1\n--\nconsole/src/Export.tsx:12:const label = <b>Export</b>;";
const EVENTS: [string, Record<string, unknown>][] = [
  ["turn_started", { turn: 1 }],
  ["model_text", { turn: 1, text: "The header is counted. I change it to this:\n```python\nreturn sum(rows[1:])\n```\nThen I run the tests." }],
  ["tool_call", { tool: "read", tool_call_id: "c-1", args: { path: "src/export.py" } }],
  ["tool_result", { tool: "read", tool_call_id: "c-1", is_error: false, output: PYTHON }],
  ["tool_call", { tool: "bash", tool_call_id: "c-2", args: { command: "for f in tests/*.py; do uv run pytest -q \"$f\" || echo \"failed: $f\"; done" } }],
  ["tool_result", { tool: "bash", tool_call_id: "c-2", is_error: false, output: "tests/test_a.py \u001b[32mPASSED\u001b[0m\ntests/test_b.py \u001b[1;31mFAILED\u001b[0m" }],
  ["tool_call", { tool: "bash", tool_call_id: "c-3", args: { command: "git diff" } }],
  ["tool_result", { tool: "bash", tool_call_id: "c-3", is_error: false, output: DIFF }],
  ["model_text", { turn: 2, text: WORDS }],
  ["tool_call", { tool: "bash", tool_call_id: "c-4", args: { command: `cd /workspace && python3 - <<'E'\n${SCRIPT}\nE\necho done` } }],
  ["tool_result", { tool: "bash", tool_call_id: "c-4", is_error: false, output: "done" }],
  ["tool_call", { tool: "bash", tool_call_id: "c-5", args: { command: "grep -rn -A1 'total\\|label' tests console/src" } }],
  ["tool_result", { tool: "bash", tool_call_id: "c-5", is_error: false, output: FOUND }],
];
const events = EVENTS.map(([event_type, payload], i) => ({ position: i + 1, event_id: `e-${i}`, event_type, time_utc: NOW, source: "run", actor: null, run_id: "t-1:run-1", task_id: "t-1", payload }));
const pull = { repo: "o/r", number: 7, head_sha: "abc1234", state: "open", files: [{ path: "src/export.py", status: "modified", additions: 1, deletions: 1, patch: DIFF.slice(DIFF.indexOf("@@")) }] };

// Serves the task with its run, under the rule the edge's content policy holds scripts to (edge/app.py content_policy),
// and keeps the worker's file back until `colors` is called.
async function open(page: Page, tab: string): Promise<{ colors: () => void }> {
  let colors!: () => void;
  const asked = new Promise<void>((done) => (colors = done));
  await serve(page, {
    take: (route, url) => {
      const body = url.pathname === "/v1/events" ? { events, latest_position: events.length, next_position: events.length } : url.pathname === "/v1/pulls/t-1/diff" ? pull : undefined;
      if (!body) return false;
      void route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
      return true;
    },
  });
  await page.route("**/tasks/t-1?*", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, headers: { ...response.headers(), "content-security-policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:" } });
  });
  await page.route("**/tokenizer.worker*", async (route) => {
    await asked;
    await route.continue();
  });
  await page.goto(`/tasks/t-1?tab=${tab}`);
  return { colors };
}

// The box of each line and the text in all of them, to compare before the colors and after.
const layout = (box: Locator) => box.evaluate((el) => ({ text: el.textContent, height: el.scrollHeight, lines: [...el.children].map((line) => Math.round(line.getBoundingClientRect().height * 10)) }));
const colorOf = (within: Locator, words: string) => within.locator("span", { hasText: words }).last().evaluate((el) => getComputedStyle(el).color);

test("a terminal's code gets its colors from the worker, and no line moves", async ({ page }) => {
  const { colors } = await open(page, "terminal");
  const terminal = page.getByRole("log");
  await expect(terminal).toContainText("def total(rows):");
  await expect(terminal).not.toContainText("[32m");
  const before = await layout(terminal);
  await expect(terminal.locator("span[style*=color]")).toHaveCount(0);

  colors();
  const lines = (kind: string) => terminal.locator(`.t-${kind}`);
  await expect(lines("tool").nth(1).locator("span[style*=color]").first()).toBeAttached();
  await expect(lines("result").first().getByText("def", { exact: true })).toBeAttached();
  await expect(lines("result").nth(1).getByText("PASSED", { exact: true })).toHaveCSS("color", "rgb(63, 185, 80)");
  await expect(lines("text").locator("span[style*=color]").first()).toBeAttached();
  await expect(lines("result").nth(2).locator(".code-line span[style*=color]").first()).toBeAttached();
  expect(await colorOf(lines("result").first(), "def")).not.toBe(await colorOf(lines("result").first(), "total"));
  expect(await layout(terminal)).toEqual(before);
});

test("a script inside a command, the model's Markdown and the lines grep numbers have their own colors", async ({ page }) => {
  const { colors } = await open(page, "terminal");
  const terminal = page.getByRole("log");
  await expect(terminal).toContainText("What I change");
  colors();
  const line = (kind: string, words: string) => terminal.locator(`.t-${kind}`, { hasText: words });
  const [keyword, heading] = ["rgb(255, 123, 114)", "rgb(121, 192, 255)"];

  const command = line("tool", "pathlib");
  await expect(command.getByText("import", { exact: true })).toHaveCSS("color", keyword);
  await expect(command.getByText("# The fix.", { exact: true })).toHaveCSS("color", "rgb(145, 152, 161)");
  await expect(command).toContainText(SCRIPT);

  const words = line("text", "What I change");
  await expect(words.getByText("## What I change", { exact: true })).toHaveCSS("color", heading);
  await expect(words.getByText("**skips**", { exact: true })).toHaveCSS("font-weight", "700");
  await expect(words).toContainText(WORDS);

  const found = line("result", "test_export.py");
  await expect(found.getByText("assert", { exact: true })).toHaveCSS("color", keyword);
  await expect(found.getByText("const", { exact: true })).toHaveCSS("color", keyword);
  await expect(found).toContainText(FOUND.replaceAll("\n", "\n  "));
});

test("a pull request's diff shows its file's colors, and each line keeps its marker and tint", async ({ page }) => {
  const { colors } = await open(page, "changes");
  const added = page.getByTestId("line-5");
  await expect(added).toHaveText("5+    return sum(rows[1:])");
  const tint = await added.evaluate((el) => getComputedStyle(el).backgroundColor);
  colors();
  await expect(added.getByText("return", { exact: true })).toBeAttached();
  await expect(added).toHaveText("5+    return sum(rows[1:])");
  expect(await added.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe(tint);
  expect(await colorOf(added, "return")).not.toBe(await colorOf(added, "rows"));
});
