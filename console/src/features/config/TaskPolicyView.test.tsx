import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import { TaskPolicyView, type Staging } from "./ConfigViews";
import { isChanged, setIn } from "./staging";
import { theme } from "../../theme";

const POLICY = { max_parallel: 6, review: { reviewers: ["harness:pi-review/claude:claude-opus-5-5"], max_rounds: 3 } };

test("the task policy shows its parallel limit beside the VM's ceiling", () => {
  render(
    <MantineProvider theme={theme}>
      <TaskPolicyView policy={POLICY} maxSandboxes={8} />
    </MantineProvider>,
  );
  expect(screen.getByText("6 at a time, across all goals")).toBeTruthy();
  expect(screen.getByText(/At most 8, the number of sandboxes this deployment's VM can run/)).toBeTruthy();
  // The reviewers are under AI models.
  expect(screen.queryByText("claude:claude-opus-5-5")).toBeNull();
});

function Staged() {
  const [document, setDocument] = useState<Record<string, any>>(POLICY);
  const staging: Staging = { document, original: POLICY, stage: (path, value) => setDocument(setIn(document, path, value)), reasons: () => [] };
  return (
    <>
      <TaskPolicyView policy={document} maxSandboxes={8} staging={staging} />
      <span>{isChanged(POLICY, document, ["max_parallel"]) ? "staged" : "not staged"}</span>
    </>
  );
}

test("the parallel limit edits in place, refused above the VM's ceiling and staged within it", async () => {
  render(
    <MantineProvider theme={theme}>
      <Staged />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit Parallel tasks" }));
  fireEvent.change(screen.getByLabelText("Parallel tasks"), { target: { value: "12" } });
  fireEvent.keyDown(screen.getByLabelText("Parallel tasks"), { key: "Enter" });
  expect(await screen.findByText("At most 8")).toBeTruthy();

  fireEvent.change(screen.getByLabelText("Parallel tasks"), { target: { value: "7" } });
  fireEvent.keyDown(screen.getByLabelText("Parallel tasks"), { key: "Enter" });
  expect(await screen.findByText("7 at a time, across all goals")).toBeTruthy();
  await waitFor(() => expect(screen.getByText("staged")).toBeTruthy());
  expect(screen.getByText("not saved")).toBeTruthy();
});

test("the budget policy is a switch: stop at budgets, or track spend only", async () => {
  render(
    <MantineProvider theme={theme}>
      <Staged />
    </MantineProvider>,
  );
  expect(screen.getByText("A task stops at its spend limit. A goal stops when it has spent its budget plus its allowed overage, which is 10% unless the goal sets another.")).toBeTruthy();
  fireEvent.click(screen.getByRole("switch", { name: /Budget policy|Stop at budgets/ }));
  expect(await screen.findByText(/A task still stops at the most any one task may spend/)).toBeTruthy();
  expect(screen.getByText("Track spend only")).toBeTruthy();
});

test("the writing pass is a switch, on unless the policy turns it off", async () => {
  render(
    <MantineProvider theme={theme}>
      <Staged />
    </MantineProvider>,
  );
  expect(screen.getByText("Check text before Muxxy posts it")).toBeTruthy();
  fireEvent.click(screen.getByRole("switch", { name: /Writing pass|Check text before Muxxy posts it/ }));
  expect(await screen.findByText("Post text unchecked")).toBeTruthy();
  expect(screen.getByText(/Muxxy posts text without checking or rewriting it/)).toBeTruthy();
});

test("every name on the task policy tab has an info tip", () => {
  render(
    <MantineProvider theme={theme}>
      <TaskPolicyView policy={POLICY} maxSandboxes={8} />
    </MantineProvider>,
  );
  const names = Array.from(document.querySelectorAll("th"));
  expect(names.length).toBeGreaterThan(0);
  for (const th of names) {
    expect(th.querySelector("button[aria-label^='What ']"), th.textContent ?? "").toBeTruthy();
  }
});
