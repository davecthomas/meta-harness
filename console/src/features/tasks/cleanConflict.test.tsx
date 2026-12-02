import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import type { MhEvent, Task } from "../../api";
import { theme } from "../../theme";
import { diagnose } from "./diagnosis";
import { nextSteps } from "./nextSteps";
import { TaskFailure } from "./TaskFailure";

const PR = "https://github.com/o/r/pull/437";

function reviewed(verdict: string, position: number): MhEvent {
  return { position, event_type: "pull_request_reviewed", payload: { round: position, verdict } } as unknown as MhEvent;
}

// standing: what the supervisor found, when it has looked at the task.
function show(reason: string, events: MhEvent[], standing: unknown = null) {
  const task = { id: "t-1", status: "review_unresolved", status_reason: reason, pr_url: PR, complexity: "high", max_usd: "20.00", external_ref: "jira:ABC-1", standing } as unknown as Task;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <TaskFailure task={task} status="review_unresolved" events={events} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the workflow's reason for a clean review a conflict kept from merging recommends Merge", () => {
  const found = diagnose({
    status: "review_unresolved",
    reason: "review round 11 by r came back clean at 06daae279d3d, but the pull request conflicts with its base. No fix round was left to resolve it: the loop used its 3 fix rounds",
  });
  expect(found?.kind).toBe("clean_conflict");
  expect(nextSteps(found!, { status: "review_unresolved", pr_url: PR, complexity: "high" })).toEqual({ stronger: false, merge: true, recommended: "merge" });
});

test("a task the supervisor found clean but conflicting says so, and leaves the buttons to its moves", () => {
  show("the review loop used its 3 fix rounds", [reviewed("changes", 1), reviewed("clean", 2)], { owner: "operator", situation: "review_clean_conflict", moves: ["resolve_and_merge", "cancel"] });

  expect(screen.getByText("The review passed, but a conflict blocks the merge")).toBeTruthy();
  // The Task Manager's panel draws the moves: this says what happened, once, with no second set of buttons.
  expect(screen.queryByRole("button", { name: /Merge|stronger model/ })).toBeNull();
});

test("the events alone decide nothing: with no finding from the supervisor, the failure is said as recorded", () => {
  show("the review loop used its 3 fix rounds", [reviewed("changes", 1), reviewed("clean", 2)]);
  expect(screen.getByText("The review loop ended without a clean review")).toBeTruthy();
});

test("a last review that asked for changes keeps its findings message and puts the recommended step first", () => {
  show("the review loop used its 3 fix rounds", [reviewed("clean", 1), reviewed("changes", 2)]);

  expect(screen.getByText("The review loop ended without a clean review")).toBeTruthy();
  // Already on the stronger tier: a person reads the review, so that is the first button.
  expect(screen.getAllByRole("link")[0].textContent).toBe("Read the last review (recommended)");
});
