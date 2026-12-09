// Created by the meta-harness in run t-6d2de2062421:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { theme } from "../../theme";
import { GoalChanges } from "./GoalChanges";

const wrap = (node: React.ReactNode) => render(<MantineProvider theme={theme}>{node}</MantineProvider>);

test("a change no plan has taken in waits for the planning run, and a taken one names its plan version", () => {
  wrap(<GoalChanges changes={[
    { text: "Add a dark theme", by: "dave", at: "2026-11-08T20:40:00Z", plan_version: 2 },
    { text: "Drop the footer", by: "sam", at: "2026-11-09T20:40:00Z", plan_version: null },
  ]} />);
  const text = screen.getByTestId("goal-changes").textContent ?? "";
  expect(text).toContain("Taken in by plan version 2");
  expect(text).toContain("Waiting for the planning run");
  expect(text.indexOf("dark theme")).toBeLessThan(text.indexOf("footer"));
});

test("a goal with no changes shows nothing", () => {
  wrap(<GoalChanges changes={[]} />);
  expect(screen.queryByTestId("goal-changes")).toBeNull();
});
