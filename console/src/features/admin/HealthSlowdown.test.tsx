import { MantineProvider } from "@mantine/core";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import type { HealthList, HealthProblem } from "./api";
import { HealthCard } from "./HealthCard";
import { matches } from "./healthQuery";

afterEach(() => vi.unstubAllGlobals());

const now = "2026-12-04T10:00:00Z";
const base: HealthProblem = {
  signature: "sig-a", service: "edge", logger: "edge", level: "WARNING", path: "", line: null,
  message: "Slow reads", kind: "defect", kind_chosen: false, priority: "high", state: "suggested",
  freshness: "active", first_seen: now, last_seen: now, counts: { hour: 2, day: 3, week: 4 },
  tasks: [], goals: [], under: "", dismissed: null, search: "", summary: "", next_step: "",
  attention: true, buttons: [], held: "", issue: null, filing_error: "", filing_waits: false,
  goal_id: "", task_id: "", goal_ended: null, fix: null, regressed: { count: 0, at: null, seen: 0 },
  refiled: "", fix_error: "",
};
const file = [{ generation: "trial", key: "GET /v1/a", episode: "a", revision: 2 }];
const send = [{ generation: "trial", key: "GET /v1/b", episode: "b", revision: 3 }];
const issue = { ref: "jira:VL-2", url: "https://example.org/VL-2", closed_as: "", missing: false, held_by: "" };
const card: HealthProblem = {
  ...base, selection: [], cause: { key: "slow:a", title: "Several pages are slow", remedy: "" },
  routes: [
    { ...base, buttons: ["file_issue"], selection: file, evidence: { slow: 4, reads: 12 } },
    { ...base, signature: "sig-b", state: "filed", issue, buttons: ["send"], selection: send },
    { ...base, signature: "sig-c", state: "fixing", attention: false, goal_id: "g-3",
      issue: { ...issue, ref: "jira:VL-3", url: "https://example.org/VL-3" },
      selection: [{ generation: "trial", key: "GET /v1/c", episode: "c", revision: 4 }] },
  ],
};
const list: HealthList = {
  problems: [card], quiet: [], repo: "", label: "", suggestions: true, kinds: ["defect"], dismiss_for: [],
  filing: { mode: "ask", off_because: "" }, titles: {}, summaries_wait: { why: "", config: "" },
};

test("a single slowdown shows the evidence and links for each route, even when actions are stale", () => {
  render(<MantineProvider theme={theme}><MemoryRouter><HealthCard problem={card} list={list} commit={null} stale /></MemoryRouter></MantineProvider>);
  expect(screen.getByTestId("health-problem").textContent).toContain("Several pages are slow");
  expect(screen.getByRole("group", { name: "GET /v1/a" }).textContent).toContain("Slow requests: 4 of 12.");
  expect(screen.getByRole("link", { name: "VL-2" }).getAttribute("href")).toBe(issue.url);
  expect(screen.getByRole("link", { name: "VL-3" }).getAttribute("href")).toBe("https://example.org/VL-3");
  expect(screen.getByRole("link", { name: "Goal g-3" }).getAttribute("href")).toBe("/goals/g-3");
  expect(screen.queryByRole("button")).toBeNull();
  expect(matches(card, "/v1/c VL-3", {})).toBe(true);
});

test.each([
  ["File issue", file, "sig-a/file"],
  ["Send to the self-healing goal", send, "sig-b/send"],
] as const)("%s uses only its route's selection", async (button, selection, path) => {
  const post = vi.fn().mockResolvedValue(Response.json({ goal_id: "g-1" }));
  vi.stubGlobal("fetch", post);
  render(<MantineProvider theme={theme}><MemoryRouter><HealthCard problem={card} list={list} commit={null} stale={false} /></MemoryRouter></MantineProvider>);
  expect(screen.getAllByRole("button")).toHaveLength(2);
  const row = screen.getByRole("group", { name: selection[0].key });
  fireEvent.click(within(row).getByRole("button", { name: button }));
  await waitFor(() => expect(post).toHaveBeenCalledWith(`/v1/sysadmin/health/${path}`, expect.objectContaining({
    method: "POST", body: JSON.stringify({ selection }),
  })));
});
