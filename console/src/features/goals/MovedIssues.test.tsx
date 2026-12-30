// Created by Muxxy in run t-0e3ad64e6bb0:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import { theme } from "../../theme";
import { MovedIssues } from "./MovedIssues";
import { noTasksSaid } from "./noTasks";
import type { Goal } from "../../api";

const at = "2026-01-01T00:00:00Z";
const view = (ui: React.ReactElement) => render(<MantineProvider theme={theme}><MemoryRouter>{ui}</MemoryRouter></MantineProvider>);

test("names who has each moved issue", () => {
  view(
    <MovedIssues
      moved={[
        { ref: "o/r#1", title: "One", moved_at: at, holder: { id: "g-2", title: "Next goal" } },
        { ref: "o/r#2", title: "Two", moved_at: at, holder: { id: "system", title: "", system_health: true } },
        { ref: "o/r#3", title: "Three", moved_at: at, holder: { id: "", title: "", another: true } },
        { ref: "o/r#4", title: "Four", moved_at: at, holder: null },
      ]}
    />,
  );
  expect(screen.getByText("In another goal now (4)")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Next goal" }).getAttribute("href")).toBe("/goals/g-2");
  expect(screen.getByText(/a System health goal/)).toBeTruthy();
  expect(screen.getByText(/another person's goal/)).toBeTruthy();
  expect(screen.getByText("No goal has it now")).toBeTruthy();
});

test("an ended goal says another goal has its issues", () => {
  const goal = { ended: true, status: "met" } as unknown as Goal;
  expect(noTasksSaid(goal, "met", true, 1)).toBe("Another goal has this goal's issues now.");
  expect(noTasksSaid(goal, "met", true, 0)).toBe("The goal ended before it had any tasks.");
});
