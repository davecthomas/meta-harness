import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { AiModelsView } from "./AiModelsView";
import { theme } from "../../theme";

const PAGE = {
  document: {
    router: {
      default_tier: "standard",
      classifier: { engine: "openai-decisions", fallbacks: [{ engine: "jev", model: "jev-latest" }, { engine: "claude", model: "claude-haiku-5-5" }] },
      tiers: [
        { name: "standard", models: ["harness:pi-lean/claude:claude-sonnet-5-5", "harness:pi-lean/openai-responses:gpt-5.6-luna"] },
        { name: "complex", models: ["harness:pi-careful/claude:claude-opus-5-5"] },
      ],
    },
    jobs: {
      plan: { profile: "pi-plan", models: ["claude:claude-opus-5-5"] },
      report: {
        models: ["claude:claude-haiku-4-5"],
        set_by: [
          { setting: "Planning, status updates", model: "claude:claude-haiku-4-5" },
          { setting: "Planning, Overview report", model: "claude:claude-haiku-5-5" },
        ],
      },
      size: { models: ["openai-responses:gpt-6-luna"], set_by: [{ setting: "config/planner.json issue_sizing", model: "openai-responses:gpt-6-luna" }] },
      similar_goals: { models: ["openai:text-embedding-3-small"] },
    },
  },
  jobs: [
    { key: "plan", name: "Plan a goal", does: "Writes the plan", edited_in: "planning", fallback: true },
    { key: "report", name: "Report on work", does: "Status updates", edited_in: "planning", fallback: true },
    { key: "size", name: "Size an issue", does: "Sizes", edited_in: "file", fallback: true },
    { key: "similar_goals", name: "Find similar goals", does: "Embeds", edited_in: "planning", fallback: false },
  ],
};

afterEach(() => vi.unstubAllGlobals());

function show(open = vi.fn()) {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(new Response(JSON.stringify(url === "/v1/config/ai-models" ? PAGE : {}), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  render(<MantineProvider theme={theme}><AiModelsView open={open} /></MantineProvider>);
  return open;
}

test("every job is a row, its models numbered from the one tried first", async () => {
  show();
  const classify = await screen.findByTestId("job-classify");
  expect(classify.textContent).toMatch(/1\..*openai-decisions.*2\..*jev-latest.*3\..*claude-haiku-5-5/);
  expect(screen.getByTestId("job-code-standard").textContent).toMatch(/1\..*claude-sonnet-5-5.*2\..*gpt-5\.6-luna.*pi-lean/);
  expect(screen.getByTestId("job-code-complex")).toBeTruthy();
  expect(screen.getByTestId("job-plan").textContent).toMatch(/claude-opus-5-5.*pi-plan/);
});

test("a job whose settings name different models lists each one", async () => {
  show();
  const differ = await screen.findByTestId("differ-report");
  expect(differ.textContent).toContain("Planning, Overview report: claude:claude-haiku-5-5");
  expect(screen.queryByTestId("differ-size")).toBeNull();
});

test("finding similar goals says it has no fallback, and nothing else does", async () => {
  show();
  expect((await screen.findByTestId("job-similar_goals")).textContent).toContain("No fallback");
  expect(screen.getByTestId("job-plan").textContent).not.toContain("No fallback");
});

test("Edit opens the tab a job's models are changed on; a file's job names the file", async () => {
  const open = show();
  fireEvent.click(within(await screen.findByTestId("job-plan")).getByRole("button", { name: "Edit" }));
  expect(open).toHaveBeenCalledWith("planning");
  fireEvent.click(within(screen.getByTestId("job-classify")).getByRole("button", { name: "Edit" }));
  expect(open).toHaveBeenCalledWith("tiers");
  expect(within(screen.getByTestId("job-size")).queryByRole("button")).toBeNull();
  expect(screen.getByTestId("job-size").textContent).toContain("config/planner.json");
});
