import { hold as served } from "./holdFixture";
import type { TaskHold } from "../../api";
import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Task } from "../../api";
import { theme } from "../../theme";
import { WaitLine } from "./WaitLine";

afterEach(() => vi.unstubAllGlobals());

const show = (task: Partial<Task>) =>
  render(<MantineProvider theme={theme}><MemoryRouter><WaitLine task={task as Task} /></MemoryRouter></MantineProvider>);
const hold = (kind: TaskHold["kind"], detail: Record<string, unknown> = {}) => served(kind, "r", detail);

test("a task waiting on the same files names the tasks changing them", async () => {
  const names: Record<string, string> = { "t-a": "Capture reviewer summaries", "t-b": "Hint text contrast" };
  vi.stubGlobal("fetch", (url: string) => {
    const id = String(url).split("/").pop()!;
    return Promise.resolve(new Response(JSON.stringify({ id, title: "t", name: names[id] }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  show({ status: "queued", held: hold("repo_area", { holders: ["t-a", "t-b"] }) });
  expect((await screen.findByRole("link", { name: "Capture reviewer summaries" })).getAttribute("href")).toBe("/tasks/t-a");
  expect(await screen.findByRole("link", { name: "Hint text contrast" })).toBeTruthy();
  expect(screen.getByTestId("wait-line").textContent).toMatch(/^Waiting for Capture reviewer summaries and Hint text contrast to finish\.$/);
});

test("other waits say why in a sentence, a blocked task says what it waits on, and a running task shows nothing", () => {
  const { unmount } = show({ status: "queued", held: hold("system_parallel") });
  expect(screen.getByTestId("wait-line").textContent).toBe("All 12 task sandboxes are in use. This task starts when one is free.");
  unmount();
  const blocked = show({ status: "blocked", depends_on: ["jira:VL-1", "jira:VL-2"] });
  expect(screen.getByTestId("wait-line").textContent).toBe("Waiting for VL-1 and VL-2 to finish");
  blocked.unmount();
  const { container } = show({ status: "running", held: null });
  expect(container.querySelector('[data-testid="wait-line"]')).toBeNull();
});

test("a blocked task counts the issues still open, and falls back to depends_on without waits_on", () => {
  const { unmount } = show({ status: "blocked", depends_on: ["jira:VL-1", "jira:VL-2"], waits_on: ["jira:VL-2"] });
  expect(screen.getByTestId("wait-line").textContent).toBe("Waiting for VL-2 to finish");
  unmount();
  show({ status: "blocked", depends_on: ["jira:VL-1", "jira:VL-2"] });
  expect(screen.getByTestId("wait-line").textContent).toBe("Waiting for VL-1 and VL-2 to finish");
});

test("a task that is not blocked shows no wait line", () => {
  const { container } = show({ status: "running", depends_on: ["jira:VL-1"], waits_on: ["jira:VL-1"], held: null });
  expect(container.querySelector('[data-testid="wait-line"]')).toBeNull();
});

const rows = (by: Record<string, object>) => (url: string) => {
  const id = String(url).split("/").pop()!;
  return Promise.resolve(new Response(JSON.stringify({ id, title: "t", ...by[id] }), { status: 200, headers: { "Content-Type": "application/json" } }));
};
const area = (more: Record<string, unknown>) => hold("repo_area", more);

test("a holder in another goal names its goal and the files both change", async () => {
  vi.stubGlobal("fetch", rows({ "t-a": { name: "Capture summaries", goal_id: "g-2" }, "g-2": { title: "Review notes" } }));
  show({ status: "queued", goal_id: "g-1", held: area({ holders: ["t-a"], held_paths: ["src/meta_harness/planner/service.py"] }) });
  expect((await screen.findByRole("link", { name: "Capture summaries" })).getAttribute("href")).toBe("/tasks/t-a");
  expect((await screen.findByRole("link", { name: "Review notes" })).getAttribute("href")).toBe("/goals/g-2");
  const line = screen.getByTestId("wait-line");
  expect(line.textContent).toBe("Waiting for Capture summaries (goal: Review notes) to finish. Both change planner/service.py.");
  expect(line.querySelector('[title="src/meta_harness/planner/service.py"]')).toBeTruthy();
});

test("a holder in the same goal shows no goal", async () => {
  vi.stubGlobal("fetch", rows({ "t-a": { name: "Capture summaries", goal_id: "g-1" } }));
  show({ status: "queued", goal_id: "g-1", held: area({ holders: ["t-a"], paths: ["a/b.py"] }) });
  await screen.findByRole("link", { name: "Capture summaries" });
  expect(screen.getByTestId("wait-line").textContent).toBe("Waiting for Capture summaries to finish. Both change a/b.py.");
});

test("two holders read They all change, and more than three files end with and N more", async () => {
  vi.stubGlobal("fetch", rows({ "t-a": { name: "A", goal_id: "g-1" }, "t-b": { name: "B", goal_id: "g-1" } }));
  show({ status: "queued", goal_id: "g-1", held: area({ holders: ["t-a", "t-b"], held_paths: ["a/1.py", "a/2.py", "a/3.py", "a/4.py", "a/5.py"] }) });
  await screen.findByRole("link", { name: "B" });
  expect(screen.getByTestId("wait-line").textContent).toBe("Waiting for A and B to finish. They all change a/1.py, a/2.py, a/3.py and 2 more.");
});

test("a blocked task names the task it waits on and links to it, or the goal when no task exists yet", async () => {
  const issues = [
    { ref: "jira:VL-1", task_id: "t-a" },
    { ref: "jira:VL-2", task_id: null },
  ];
  vi.stubGlobal("fetch", (url: string) => {
    const body = String(url).includes("/issues") ? { goal_status: "active", issues } : { id: "t-a", title: "t", name: "Replan goal after repos" };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  show({ status: "blocked", goal_id: "g-1", depends_on: ["jira:VL-1", "jira:VL-2"] });
  expect((await screen.findByRole("link", { name: "Replan goal after repos" })).getAttribute("href")).toBe("/tasks/t-a");
  expect(screen.getByRole("link", { name: "VL-2" }).getAttribute("href")).toBe("/goals/g-1");
  expect(screen.getByTestId("wait-line").textContent).toBe("Waiting for Replan goal after repos and VL-2 to finish");
});
