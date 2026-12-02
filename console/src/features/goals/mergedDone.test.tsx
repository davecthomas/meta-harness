import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import type { IssueProgress } from "../../api";
import { theme } from "../../theme";
import { GoalProgress, layout } from "./GoalBoard";

// Where a merged issue stands is the planner's to say (tests/planner/test_board.py): the count, the bar, the
// Board and the Graph all read the column it serves.

const issue = (n: number, column: IssueProgress["column"]): IssueProgress =>
  ({ ref: `github:o/r#${n}`, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: `t-${n}`, task_status: "running", task_status_reason: null, pr_url: null, pr_state: "merged", checks: null, column }) as IssueProgress;

function counted(issues: IssueProgress[]): string {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalProgress issues={issues} spend={{}} budget={null} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return screen.getByText(/issues done/).textContent ?? "";
}

test("the count, the bar and the layout read the served column: a task still running after its merge is not done", () => {
  const running = issue(1, "running");
  expect(layout([running]).column.get(running.ref)).toBe("running");
  expect(counted([running, issue(2, "done")])).toBe("1 of 2 issues done");
});
