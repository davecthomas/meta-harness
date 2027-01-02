import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { byModel, ReviewersPage } from "./ReviewersPage";

afterEach(() => vi.unstubAllGlobals());

const ROW = {
  reviewer: "harness:pi-review/claude:claude-opus-5-5",
  rounds: 4,
  findings: 6,
  fixed: 3,
  not_fixed: 0,
  dismissed: 1,
  never_judged: 2,
  cost_usd: "1.60",
};

test("each reviewer shows its rounds, what became of its findings, and what its reviews cost, over the days picked", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify({ since: "", until: "", reviewers: [ROW] }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ReviewersPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  const row = await screen.findByTestId("reviewer");
  // The reviewer is its model's name alone: the pair the service lists shows nowhere, a hover included.
  expect(within(row).getByText("claude-opus-5-5")).toBeTruthy();
  expect(row.innerHTML).not.toContain("pi-review");
  // Fixed of judged: 3 fixed of 4 judged (fixed, not fixed and dismissed); never judged is left out.
  expect(row.textContent).toContain("75%");
  expect(row.textContent).toContain("$1.60");
  // The page says what it lists in plain words, and carries the way to change it.
  expect(screen.getByRole("heading", { name: "Reviewer findings" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "Change reviewers" }).getAttribute("href")).toBe("/config?kind=task_policy");
  expect(screen.getByText("Not checked again")).toBeTruthy();
  // Some outcomes are known here, so the page does not explain their absence.
  expect(screen.queryByTestId("reviewers-no-outcomes")).toBeNull();
  expect(asked[0]).toBe("/v1/reviewers?days=30");

  fireEvent.click(screen.getByText("7 days"));
  await waitFor(() => expect(asked.at(-1)).toBe("/v1/reviewers?days=7"));
});

test("another time keeps the reviewers shown until its answer lands", async () => {
  let release!: () => void;
  const out = new Promise<void>((done) => (release = done));
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.endsWith("days=7")) await out;
    const reviewers = [{ ...ROW, rounds: url.endsWith("days=7") ? 1 : 4 }];
    return new Response(JSON.stringify({ since: "", until: "", reviewers }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ReviewersPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findByTestId("reviewer")).children[1].textContent).toBe("4");
  fireEvent.click(screen.getByText("7 days"));
  expect(screen.getByTestId("reviewer").children[1].textContent).toBe("4");
  release();
  await waitFor(() => expect(screen.getByTestId("reviewer").children[1].textContent).toBe("1"));
});

test("a model that reviewed on two sets of settings has one row, with its counts and its cost added up", () => {
  const other = { ...ROW, reviewer: "harness:pi-careful/claude:claude-opus-5-5", rounds: 1, findings: 2, fixed: 1, not_fixed: 1, dismissed: 0, never_judged: 0, cost_usd: "0.40" };
  const sol = { ...ROW, reviewer: "harness:pi-review/openai-responses:gpt-6-sol" };
  expect(byModel([ROW, sol, other])).toEqual([
    { reviewer: "claude-opus-5-5", rounds: 5, findings: 8, fixed: 4, not_fixed: 1, dismissed: 1, never_judged: 2, cost_usd: "2" },
    { ...ROW, reviewer: "gpt-6-sol" },
  ]);
});

test("a time with no review round says so", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ since: "", until: "", reviewers: [] }), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ReviewersPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(await screen.findByText(/No pull request was reviewed in these days/)).toBeTruthy();
});
