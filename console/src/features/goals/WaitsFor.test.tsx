// Created by the meta-harness in run t-df9bb3bc3db7:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { WaitsFor } from "./WaitsFor";
import { theme } from "../../theme";
import type { Goal } from "../../api";

function show(extra: Partial<Goal>) {
  const goal = { id: "g-1", title: "Waiting", statement: "x", repos: [], label: null, modality: "feature", status: "paused", auto_merge: false, max_usd: null, priority: 0, created_by: "d", created_at: "", ...extra } as Goal;
  render(<MantineProvider theme={theme}><WaitsFor goal={goal} /></MantineProvider>);
}

test("a waiting goal says what it waits for, marks ended goals, and lists the issues it takes", () => {
  show({
    start_after: ["g-2", "g-3", "g-4"],
    waits_for: [
      { id: "g-2", title: "Add the export", status: "met" },
      { id: "g-3", title: "Fix the login", status: "canceled" },
      { id: "g-4", title: "Speed up search", status: "active" },
    ],
    start_after_pending: ["o/a#7"],
  });
  expect(screen.getByText("Starts when Add the export, Fix the login and Speed up search end.")).toBeTruthy();
  expect(screen.getByText("Add the export (met)")).toBeTruthy();
  expect(screen.getByText("Fix the login (canceled)")).toBeTruthy();
  expect(screen.getByText("Speed up search")).toBeTruthy();
  expect(screen.getByText(/takes this issue: o\/a#7/)).toBeTruthy();
});

test("a goal that waits for nothing shows nothing", () => {
  show({ waits_for: [] });
  expect(screen.queryByTestId("waits-for")).toBeNull();
});
