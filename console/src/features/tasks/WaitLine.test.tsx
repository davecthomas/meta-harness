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
  expect(screen.getByTestId("wait-line").textContent).toMatch(/^Waiting for Capture reviewer summaries and Hint text contrast, which are changing the same files$/);
});

test("other waits say why in a sentence, a blocked task says what it waits on, and a running task shows nothing", () => {
  const { unmount } = show({ status: "queued", held: hold("system_parallel") });
  expect(screen.getByTestId("wait-line").textContent).toContain("Muxxy is running as many users' tasks as it allows");
  unmount();
  const blocked = show({ status: "blocked", depends_on: ["jira:VL-1", "jira:VL-2"] });
  expect(screen.getByTestId("wait-line").textContent).toBe("Waiting for 2 other issues to close");
  blocked.unmount();
  const { container } = show({ status: "running", held: null });
  expect(container.querySelector('[data-testid="wait-line"]')).toBeNull();
});

test("a blocked task counts the issues still open, and falls back to depends_on without waits_on", () => {
  const { unmount } = show({ status: "blocked", depends_on: ["jira:VL-1", "jira:VL-2"], waits_on: ["jira:VL-2"] });
  expect(screen.getByTestId("wait-line").textContent).toBe("Waiting for another issue to close");
  unmount();
  show({ status: "blocked", depends_on: ["jira:VL-1", "jira:VL-2"] });
  expect(screen.getByTestId("wait-line").textContent).toBe("Waiting for 2 other issues to close");
});

test("a task that is not blocked shows no wait line", () => {
  const { container } = show({ status: "running", depends_on: ["jira:VL-1"], waits_on: ["jira:VL-1"], held: null });
  expect(container.querySelector('[data-testid="wait-line"]')).toBeNull();
});
