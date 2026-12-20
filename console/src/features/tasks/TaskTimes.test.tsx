// Created by the meta-harness in run t-379e12c5280b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import type { MhEvent } from "../../api";
import { Facts } from "../../components/ui";
import { dateTimeWithZone } from "../../display";
import { theme } from "../../theme";
import { taskTimeFacts } from "./TaskTimes";

const change = (position: number, to: string, time_utc: string): MhEvent =>
  ({ position, event_id: `e-${position}`, event_type: "task_status_changed", time_utc, source: "t", actor: null, run_id: null, task_id: "t-1", payload: { to } }) as MhEvent;

const CREATED = "2025-03-04T10:00:00Z";
// The task as the Task API serves it: ended is its decision, and status what the task's newest change led to.
const show = (events: MhEvent[], ended: boolean) =>
  render(<MantineProvider theme={theme}><Facts items={taskTimeFacts({ created_at: CREATED, status: String(events.at(-1)?.payload.to), ended }, events)} /></MantineProvider>);

test("an ended task shows its created and completed date, time and zone", () => {
  show([change(1, "running", "2025-03-04T10:05:00Z"), change(2, "closed", "2025-03-04T11:30:00Z")], true);
  expect(screen.getByTestId("task-created").textContent).toBe(dateTimeWithZone(CREATED));
  expect(screen.getByTestId("task-completed").textContent).toBe(dateTimeWithZone("2025-03-04T11:30:00Z"));
  expect(screen.getByTestId("task-completed").textContent).toMatch(/2025/);
});

test("a running task shows Created and Not yet", () => {
  show([change(1, "running", "2025-03-04T10:05:00Z")], false);
  expect(screen.getByTestId("task-created").textContent).toBe(dateTimeWithZone(CREATED));
  expect(screen.getByTestId("task-completed").textContent).toBe("Not yet");
});

test("a task retried after it failed shows its last end, or Not yet while it runs again", () => {
  const history = [change(1, "failed", "2025-03-04T10:30:00Z"), change(2, "queued", "2025-03-04T10:40:00Z"), change(3, "running", "2025-03-04T10:41:00Z")];
  const { unmount } = show([...history, change(4, "failed", "2025-03-04T12:00:00Z")], true);
  expect(screen.getByTestId("task-completed").textContent).toBe(dateTimeWithZone("2025-03-04T12:00:00Z"));
  unmount();
  show(history, false);
  expect(screen.getByTestId("task-completed").textContent).toBe("Not yet");
});
