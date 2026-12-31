import { cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test } from "vitest";
import { theme } from "../../theme";
import type { HealthProblem as Problem } from "../../api";
import { HealthProblem } from "./HealthProblem";

afterEach(cleanup);

const PROBLEM: Problem = {
  signature: "meta_harness.planner:the %s could not be read",
  service: "planner",
  level: "ERROR",
  message: "the repo registry could not be read",
  kind: "defect",
  priority: "high",
  state: "fixing",
  first_seen: "2026-12-03T10:00:00Z",
  last_seen: "2026-12-04T09:00:00Z",
  week_count: 7,
};

const shown = (problem: Problem | null) =>
  render(<MantineProvider theme={theme}><MemoryRouter><HealthProblem goal={{ health_problem: problem }} /></MemoryRouter></MantineProvider>);

test("a sysadmin goal's page shows the problem it fixes: what was logged, how often, and where it stands", () => {
  shown(PROBLEM);
  const panel = screen.getByTestId("goal-health-problem");
  expect(panel.textContent).toContain("The problem this goal fixes");
  expect(panel.textContent).toContain("High priority defect");
  expect(panel.textContent).toContain("The repo registry could not be read.");
  expect(panel.textContent).toContain("The planner logged it 7 times this week");
  expect(panel.textContent).toContain("It is being fixed.");
});

test("a goal with no problem shows nothing, and one logged once says once", () => {
  shown(null);
  expect(screen.queryByTestId("goal-health-problem")).toBeNull();
  cleanup();
  shown({ ...PROBLEM, week_count: 1, priority: "normal", state: "filed" });
  const panel = screen.getByTestId("goal-health-problem");
  expect(panel.textContent).toContain("logged it once this week");
  expect(panel.textContent).toContain("Normal priority defect");
  expect(panel.textContent).toContain("It is filed as an issue.");
});

test("the goal shows Unknown and the peak without claiming a fix or a current priority", () => {
  shown({ ...PROBLEM, state: "verified", freshness: "unknown", freshness_reason: "Reports stopped.", peak_priority: "critical", priority: null });
  const panel = screen.getByTestId("goal-health-problem");
  expect(panel.textContent).toContain("Unknown");
  expect(panel.textContent).toContain("Reports stopped.");
  expect(panel.textContent).toContain("Peak priority: critical");
  expect(panel.textContent).not.toContain("Normal priority");
  expect(panel.textContent).not.toContain("verified as fixed");
});
