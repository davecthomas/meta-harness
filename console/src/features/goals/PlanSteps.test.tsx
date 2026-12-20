// Created by the meta-harness in run t-d6e287836f92:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { PlanSteps } from "./PlanSteps";
import type { PlanStep } from "./api";

const step = (stage: PlanStep["stage"], state: PlanStep["state"], more: Partial<PlanStep> = {}): PlanStep => ({
  stage, label: `Label of ${stage}`, state, stop: false, task_id: null, pr_url: null, ...more,
});

describe("PlanSteps", () => {
  it("draws each step with where it stands, the stop, and links to its task and pull request", () => {
    render(
      <MantineProvider>
        <MemoryRouter>
          <PlanSteps steps={[
            step("review", "working"),
            step("improve", "next", { stop: true, task_id: "t-1", pr_url: "https://example.test/pull/3" }),
            step("plan", "not_reached"),
            step("build", "not_reached"),
          ]} />
        </MemoryRouter>
      </MantineProvider>,
    );
    expect(screen.getByTestId("plan-step-review").textContent).toContain("Working");
    expect(screen.getByTestId("plan-step-improve").textContent).toContain("Next");
    expect(screen.getByTestId("plan-step-improve").textContent).toContain("The goal stops after this");
    expect(screen.getByRole("link", { name: "Open the task" }).getAttribute("href")).toBe("/tasks/t-1");
    expect(screen.getByRole("link", { name: "Open the pull request" }).getAttribute("href")).toBe("https://example.test/pull/3");
    expect(screen.getByTestId("plan-step-plan").textContent).toContain("Not reached");
    expect(screen.getByTestId("plan-step-build").textContent).toContain("Not reached");
  });
});
