import { cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { TaskSpend } from "../../api";
import { theme } from "../../theme";
import { cachedShare, SpendReport } from "./SpendReport";

afterEach(() => vi.unstubAllGlobals());

const run = (attempt: number, kind: string, usd: string, more: Partial<TaskSpend["runs"][number]> = {}) => ({
  run_id: `t:run-${attempt}`, attempt, kind, tier: kind === "task" ? "complex" : kind, candidate: "harness:pi-careful/claude:claude-opus-5-5",
  turns: 13, model_calls: 14, input_tokens: 550_224, cached_input_tokens: 500_000, output_tokens: 2_000, usd, status: "FINISHED", end_reason: "completed", ...more,
});
const SPEND: TaskSpend = {
  task_id: "t", max_usd: "10.00",
  runs: [
    run(1, "task", "4.0044", { turns: 70, input_tokens: 8_137_130, cached_input_tokens: 7_000_000 }),
    run(2, "review", "0.2425"),
    run(3, "fix", "0.8500", { status: "ERROR", end_reason: "spend_limit", turns: null, input_tokens: null, cached_input_tokens: null, output_tokens: null }),
  ],
  totals: { usd: "5.0969", by_kind: { task: "4.0044", review: "0.2425", fix: "0.8500" }, runs: 3, turns: 83, input_tokens: 8_687_354, cached_input_tokens: 7_500_000, output_tokens: 4_000 },
};

function show(spend: TaskSpend) {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(spend), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <SpendReport taskId="t" />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the spend tab shows each run's kind, turns, tokens and cost, marks the most expensive, and totals against the limit", async () => {
  show(SPEND);
  const first = await screen.findByTestId("spend-run-1");
  expect(first.textContent).toContain("task");
  // The run's model by its name alone.
  expect(first.children[2].textContent).toBe("claude-opus-5-5");
  expect(first.textContent).toContain("70");
  expect(first.textContent).toContain("8.1M");
  expect(first.textContent).toContain("86%");
  expect(first.textContent).toContain("$4.00");
  expect(first.textContent).toContain("most expensive");
  expect(screen.getByTestId("spend-run-2").textContent).not.toContain("most expensive");
  expect(screen.getByTestId("spend-run-3").textContent).toContain("ERROR (spend_limit)");
  expect(screen.getByRole("link", { name: "Run 3" }).getAttribute("href")).toBe("/tasks/t?run=t%3Arun-3");
  const totals = screen.getByTestId("spend-totals").textContent ?? "";
  expect(totals).toContain("$5.10 spent of $10.00, in 3 runs and 83 turns");
  expect(screen.getByTestId("spend-total").textContent).toContain("Total3 runs83");
  expect(screen.getByTestId("spend-total").textContent).toContain("$5.10");
  expect(totals).toContain("review: $0.24");
  expect(totals).toContain("fix: $0.85");
  expect(totals).toContain("8.7M tokens in (86% from the cache)");
});

test.each([
  ["canceled", { decision: "canceled", usd: "2.40", turns: 7 }],
  ["canceled", { decision: "canceled", usd: "0", turns: null }],
  ["failed", { decision: "final", usd: "2.40", turns: null }],
  ["failed", { decision: "next_candidate", usd: "0", turns: 7 }],
  ["failed", { decision: "final", usd: "0", turns: null }],
  ["failed", { usd: "0", turns: 0 }],
  ["paused", { decision: "paused", status: "FINISHED", usd: "1.10", turns: 7 }],
  ["finished", { decision: "finished", status: "FINISHED", usd: "1.10", turns: 7 }],
])("how a run ended reads %s for %o", async (reads, { usd, ...ended }) => {
  show({ ...SPEND, runs: [run(1, "task", usd, { status: null, end_reason: null, ...ended })] });
  const cells = (await screen.findByTestId("spend-run-1")).querySelectorAll("td");
  expect(cells[cells.length - 1].textContent).toBe(reads);
});

test("the writing pass's cost is named beside the runs', with the total the Costs page gives", async () => {
  show(SPEND);
  await screen.findByTestId("spend-run-1");
  expect(screen.queryByTestId("spend-writing")).toBeNull();
  cleanup();

  show({ ...SPEND, totals: { ...SPEND.totals, writing_usd: "0.015051", all_usd: "5.111951" } });

  const writing = (await screen.findByTestId("spend-writing")).textContent ?? "";
  expect(writing).toContain("Writing checks cost $0.02. They do not count toward the spend limit, so the total is $5.11");
  expect(screen.getByTestId("spend-totals").textContent).toContain("$5.10 spent of $10.00");
});

test("a task with no finished run says nothing is spent", async () => {
  show({ ...SPEND, runs: [], totals: { ...SPEND.totals, usd: "0", runs: 0 } });
  expect(await screen.findByText("No run has finished yet. To see what a run in progress has cost so far, press Show details above.")).toBeTruthy();
});

test("the cached share is a whole percent", () => {
  expect([cachedShare(1000, 250), cachedShare(0, 0), cachedShare(1000, null)]).toEqual(["25%", "", ""]);
});
