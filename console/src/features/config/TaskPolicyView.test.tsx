import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import { TASK_POLICY_REMOVED, TaskPolicyView, viewOnly, type Staging } from "./ConfigViews";
import { TASK_SANDBOX_INFO } from "./advanced";
import { isChanged, setIn } from "./staging";
import { theme } from "../../theme";

const POLICY = { max_parallel: 6, review: { reviewers: ["harness:pi-review/claude:claude-opus-5-5"], max_rounds: 3 } };

test("the task policy shows its parallel limit beside the VM's ceiling, and says what a task sandbox is", async () => {
  render(
    <MantineProvider theme={theme}>
      <TaskPolicyView policy={POLICY} maxSandboxes={8} />
    </MantineProvider>,
  );
  expect(screen.getByText("6, across all goals")).toBeTruthy();
  expect(screen.getByText(/At most 8, the number of task sandboxes the server can run/)).toBeTruthy();
  // No slots are kept for System health: its goals' tasks run in these.
  expect(screen.queryByText("System health tasks")).toBeNull();
  // The reviewers are under AI models.
  expect(screen.queryByText("claude:claude-opus-5-5")).toBeNull();
  fireEvent.mouseEnter(screen.getByRole("button", { name: "What Task sandboxes at once is" }));
  expect((await screen.findByRole("tooltip")).textContent).toBe(`${TASK_SANDBOX_INFO} This is the most in use at the same time. Each run uses one. A task between its runs uses none.`);
});

test("with more than one server, the line under Task sandboxes at once names them all", () => {
  const { rerender } = render(<MantineProvider theme={theme}><MemoryRouter><TaskPolicyView policy={POLICY} maxSandboxes={26} servers={3} /></MemoryRouter></MantineProvider>);
  expect(screen.getByText("At most 26, the number of task sandboxes the servers can run.")).toBeTruthy();
  rerender(<MantineProvider theme={theme}><MemoryRouter><TaskPolicyView policy={POLICY} maxSandboxes={26} servers={3} autoscale /></MemoryRouter></MantineProvider>);
  expect(screen.getByText(/^Auto-scaling sets this/).textContent).toBe("Auto-scaling sets this to what the servers can run. Turn it off on Scale and cost to set it here.");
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

test("Task sandboxes at once edits in place, refused above the VM's ceiling and staged within it", async () => {
  render(
    <MantineProvider theme={theme}>
      <Staged />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit Task sandboxes at once" }));
  fireEvent.change(screen.getByLabelText("Task sandboxes at once"), { target: { value: "9" } });
  fireEvent.keyDown(screen.getByLabelText("Task sandboxes at once"), { key: "Enter" });
  expect(await screen.findByText("At most 8")).toBeTruthy();

  fireEvent.change(screen.getByLabelText("Task sandboxes at once"), { target: { value: "8" } });
  fireEvent.keyDown(screen.getByLabelText("Task sandboxes at once"), { key: "Enter" });
  expect(await screen.findByText("8, across all goals")).toBeTruthy();
  await waitFor(() => expect(screen.getByText("staged")).toBeTruthy());
  expect(screen.getByText("not saved")).toBeTruthy();
});

test("with auto-scaling on, Task sandboxes at once shows the VM's slots and is read only", () => {
  const staging: Staging = { ...viewOnly(POLICY), readOnly: false };
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter><TaskPolicyView policy={POLICY} maxSandboxes={28} autoscale staging={staging} /></MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getByText("28, across all goals")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Edit Task sandboxes at once" })).toBeNull();
  expect(screen.getByText(/^Auto-scaling sets this/).textContent).toBe("Auto-scaling sets this to what the server can run. Turn it off on Scale and cost to set it here.");
  expect(screen.getByRole("link", { name: "Scale and cost" }).getAttribute("href")).toBe("/sysadmin/scale");
  // Every other setting of the policy still edits.
  expect(screen.getAllByRole("button", { name: /^Edit / }).length).toBeGreaterThan(0);
});

test("the budget policy is a switch: stop at budgets, or track spend only", async () => {
  render(
    <MantineProvider theme={theme}>
      <Staged />
    </MantineProvider>,
  );
  // Default overage for a new goal not known: the line names the setting.
  expect(screen.getByText("A task stops at its spend limit. A goal stops when it has spent its budget plus its allowed overage, which is the default overage on Advanced unless the goal sets another.")).toBeTruthy();
  fireEvent.click(screen.getByRole("switch", { name: /Budget policy|Stop at budgets/ }));
  expect(await screen.findByText(/A task still stops at the most any one task may spend/)).toBeTruthy();
  expect(screen.getByText("Track spend only")).toBeTruthy();
});

test("the budget policy's line says Default overage for a new goal, as Advanced sets it", () => {
  render(
    <MantineProvider theme={theme}>
      <TaskPolicyView policy={POLICY} maxSandboxes={8} overage={25} />
    </MantineProvider>,
  );
  expect(screen.getByText("A task stops at its spend limit. A goal stops when it has spent its budget plus its allowed overage, which is 25% unless the goal sets another.")).toBeTruthy();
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

test("a stored policy that still keeps slots for System health shows none, and the next change drops them", async () => {
  const old = { ...POLICY, system_parallel: 2 };
  const staged: [unknown[], unknown][] = [];
  const staging: Staging = { document: old, original: old, stage: (path, value) => void staged.push([path, value]), reasons: () => [] };
  render(
    <MantineProvider theme={theme}>
      <TaskPolicyView policy={old} maxSandboxes={8} staging={staging} />
    </MantineProvider>,
  );
  expect(screen.queryByText("System health tasks")).toBeNull();
  expect(screen.getByText(/At most 8, the number of task sandboxes/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Edit Task sandboxes at once" }));
  fireEvent.change(screen.getByLabelText("Task sandboxes at once"), { target: { value: "7" } });
  fireEvent.keyDown(screen.getByLabelText("Task sandboxes at once"), { key: "Enter" });
  await waitFor(() => expect(staged.length).toBe(1));
  expect(staged[0]).toEqual([[], { ...POLICY, max_parallel: 7 }]);
  expect(TASK_POLICY_REMOVED).toEqual(["system_parallel"]);
});

// The staged document, shown beside the view so a test reads what a control staged.
function StagedRemedies() {
  const [document, setDocument] = useState<Record<string, any>>(POLICY);
  const staging: Staging = { document, original: POLICY, stage: (path, value) => setDocument(setIn(document, path, value)), reasons: () => [] };
  return (
    <>
      <TaskPolicyView policy={document} maxSandboxes={8} staging={staging} />
      <span data-testid="remedies">{JSON.stringify(document.remedies ?? {})}</span>
    </>
  );
}

const stagedRemedies = () => JSON.parse(screen.getByTestId("remedies").textContent ?? "{}");

test("the retry switch turns the Task Manager's retry of a failed task off and on", async () => {
  render(
    <MantineProvider theme={theme}>
      <StagedRemedies />
    </MantineProvider>,
  );
  const retry = screen.getByRole("switch", { name: "Retry a failed task" });
  expect((retry as HTMLInputElement).checked).toBe(true);
  expect(screen.getByText(/Muxxy runs the task again\. Each retry waits longer than the last/)).toBeTruthy();

  fireEvent.click(retry);
  await waitFor(() => expect(stagedRemedies()).toEqual({ retry: 0 }));
  expect(screen.getByText(/When a problem outside a task stops it, the task waits for you/)).toBeTruthy();

  fireEvent.click(screen.getByRole("switch", { name: "Retry a failed task" }));
  await waitFor(() => expect(stagedRemedies()).toEqual({ retry: 1 }));
});

test("the restart checks switch turns closing and reopening a pull request off and on", async () => {
  render(
    <MantineProvider theme={theme}>
      <StagedRemedies />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("switch", { name: "Restart a pull request's checks" }));
  await waitFor(() => expect(stagedRemedies()).toEqual({ restart_checks: 0 }));
  expect(screen.getByText("When a pull request's required checks never start, the task waits for you. A check that runs again uses the workflow files it started with.")).toBeTruthy();

  fireEvent.click(screen.getByRole("switch", { name: "Restart a pull request's checks" }));
  await waitFor(() => expect(stagedRemedies()).toEqual({ restart_checks: 1 }));
});

test("the start over field stages a number of tries, and 0 turns it off", async () => {
  render(
    <MantineProvider theme={theme}>
      <StagedRemedies />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit Start over" }));
  fireEvent.change(screen.getByLabelText("Start over"), { target: { value: "2" } });
  fireEvent.keyDown(screen.getByLabelText("Start over"), { key: "Enter" });
  await waitFor(() => expect(stagedRemedies()).toEqual({ start_over: 2 }));
  expect(screen.getByText(/starts the task over, up to 2 times/)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Edit Start over" }));
  fireEvent.change(screen.getByLabelText("Start over"), { target: { value: "0" } });
  fireEvent.keyDown(screen.getByLabelText("Start over"), { key: "Enter" });
  await waitFor(() => expect(stagedRemedies()).toEqual({ start_over: 0 }));
  expect(screen.getByText("Off: when fix runs leave a conflict or review findings, the task waits for you")).toBeTruthy();
});

test("a remedy set in the policy shows as set, and one that is on or off reads any number above 0 as on", () => {
  render(
    <MantineProvider theme={theme}>
      <TaskPolicyView policy={{ ...POLICY, remedies: { retry: 0, restart_checks: 2, retry_stronger: 2, fix_again: 0 } }} maxSandboxes={8} />
    </MantineProvider>,
  );
  expect((screen.getByRole("switch", { name: "Retry a failed task" }) as HTMLInputElement).checked).toBe(false);
  expect((screen.getByRole("switch", { name: "Restart a pull request's checks" }) as HTMLInputElement).checked).toBe(true);
  expect(screen.getByText(/on the complex tier, up to 2 times/)).toBeTruthy();
  expect(screen.getByText("Off: a pull request waits for you when review findings remain after its fixes, or a fix round changed nothing and its checks still fail")).toBeTruthy();
});

test("a refused save's reason about a remedy shows in that remedy's row", () => {
  const reasons = (target: string) => (target === "retry" ? ["remedies.retry must be a whole number from 0 to 3"] : []);
  render(
    <MantineProvider theme={theme}>
      <TaskPolicyView policy={POLICY} maxSandboxes={8} staging={{ ...viewOnly(POLICY), readOnly: false, reasons }} />
    </MantineProvider>,
  );
  const row = screen.getByText("remedies.retry must be a whole number from 0 to 3").closest("tr");
  expect(row?.querySelector("th")?.textContent).toContain("Retry a failed task");
});

const CEILINGS = { max_goal_usd: { default: "100.00", most: "1000.00" }, max_task_usd: { default: "100.00", most: "1000.00" } };

// The staged document's spend ceilings, shown beside the view so a test reads what a field staged.
function StagedCeilings({ start = POLICY }: { start?: Record<string, any> }) {
  const [document, setDocument] = useState<Record<string, any>>(start);
  const staging: Staging = { document, original: start, stage: (path, value) => setDocument(setIn(document, path, value)), reasons: () => [] };
  return (
    <>
      <TaskPolicyView policy={document} maxSandboxes={8} staging={staging} ceilings={CEILINGS} />
      <span data-testid="ceilings">{JSON.stringify({ goal: document.max_goal_usd ?? null, task: document.max_task_usd ?? null })}</span>
    </>
  );
}

const stagedCeilings = () => JSON.parse(screen.getByTestId("ceilings").textContent ?? "{}");

test("the spend ceilings show their defaults when the policy leaves them out", () => {
  render(
    <MantineProvider theme={theme}>
      <TaskPolicyView policy={POLICY} maxSandboxes={8} ceilings={CEILINGS} />
    </MantineProvider>,
  );
  expect(screen.getByText("$100.00 per goal, the default")).toBeTruthy();
  expect(screen.getByText("$100.00 per task, the default")).toBeTruthy();
  expect(screen.getByRole("button", { name: "What Most one goal may spend is" })).toBeTruthy();
});

test("the most one goal may spend edits in place: refused above the highest amount, staged to the cent, and emptied back to the default", async () => {
  render(
    <MantineProvider theme={theme}>
      <StagedCeilings />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit Most one goal may spend" }));
  fireEvent.change(screen.getByLabelText("Most one goal may spend"), { target: { value: "1200" } });
  fireEvent.keyDown(screen.getByLabelText("Most one goal may spend"), { key: "Enter" });
  expect(await screen.findByText("At most $1,000")).toBeTruthy();
  expect(stagedCeilings().goal).toBeNull();

  fireEvent.change(screen.getByLabelText("Most one goal may spend"), { target: { value: "300" } });
  fireEvent.keyDown(screen.getByLabelText("Most one goal may spend"), { key: "Enter" });
  expect(await screen.findByText("$300.00 per goal")).toBeTruthy();
  expect(stagedCeilings()).toEqual({ goal: "300.00", task: null });

  fireEvent.click(screen.getByRole("button", { name: "Edit Most one goal may spend" }));
  fireEvent.change(screen.getByLabelText("Most one goal may spend"), { target: { value: "" } });
  fireEvent.keyDown(screen.getByLabelText("Most one goal may spend"), { key: "Enter" });
  expect(await screen.findByText("$100.00 per goal, the default")).toBeTruthy();
  expect(stagedCeilings().goal).toBeNull();
});

test("the most one task may spend shows a saved amount and takes a new one", async () => {
  render(
    <MantineProvider theme={theme}>
      <StagedCeilings start={{ ...POLICY, max_task_usd: "150.00" }} />
    </MantineProvider>,
  );
  expect(screen.getByText("$150.00 per task")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Edit Most one task may spend" }));
  fireEvent.change(screen.getByLabelText("Most one task may spend"), { target: { value: "0" } });
  fireEvent.keyDown(screen.getByLabelText("Most one task may spend"), { key: "Enter" });
  expect(await screen.findByText("Set an amount above $0")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Most one task may spend"), { target: { value: "250.5" } });
  fireEvent.keyDown(screen.getByLabelText("Most one task may spend"), { key: "Enter" });
  expect(await screen.findByText("$250.50 per task")).toBeTruthy();
  expect(stagedCeilings().task).toBe("250.50");
});

test("a service that serves no spend ceilings still offers the fields, naming no amount", () => {
  render(
    <MantineProvider theme={theme}>
      <TaskPolicyView policy={POLICY} maxSandboxes={8} />
    </MantineProvider>,
  );
  expect(screen.getAllByText("The default").length).toBe(2);
});

test("lowering the most one goal may spend says it also cuts the budgets of goals above it", async () => {
  render(
    <MantineProvider theme={theme}>
      <StagedCeilings start={{ ...POLICY, max_goal_usd: "300.00" }} />
    </MantineProvider>,
  );
  const warning = /also cuts the budget of every goal above it/;
  expect(screen.queryByText(warning)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Edit Most one goal may spend" }));
  fireEvent.change(screen.getByLabelText("Most one goal may spend"), { target: { value: "400" } });
  fireEvent.keyDown(screen.getByLabelText("Most one goal may spend"), { key: "Enter" });
  expect(await screen.findByText("$400.00 per goal")).toBeTruthy();
  expect(screen.queryByText(warning)).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Edit Most one goal may spend" }));
  fireEvent.change(screen.getByLabelText("Most one goal may spend"), { target: { value: "" } });
  fireEvent.keyDown(screen.getByLabelText("Most one goal may spend"), { key: "Enter" });
  expect(await screen.findByText("$100.00 per goal, the default")).toBeTruthy();
  expect(screen.getByText(warning)).toBeTruthy();
});
