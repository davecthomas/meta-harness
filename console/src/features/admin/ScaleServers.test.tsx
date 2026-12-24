import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { SandboxRun, ServerState, Task, TaskServer, TaskServers } from "../../api";
import { changed, forget } from "../../data";
import { theme } from "../../theme";
import { fakeTime, pass } from "../../testClock";
import { ScaleServers } from "./ScaleServers";

const NOW = "2026-12-24T18:00:00Z";
beforeEach(() => fakeTime(NOW));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
});

const run = (task: string, title: string, minutes: number, more: Partial<SandboxRun> = {}): SandboxRun => ({
  run_id: `${task}:run-1`,
  since: new Date(Date.parse(NOW) - minutes * 60_000).toISOString(),
  task: { id: task, title, repo: "o/r", task_type: "code", status: "running", external_ref: "github:o/r#55", pr_url: null } as unknown as Task,
  owner: "Ada",
  ...more,
});
const server = (more: Partial<TaskServer> = {}): TaskServer => ({ name: "Main server", machine_type: "e2-highmem-16", room: 7, state: "ready", in_use: 0, why: "", runs: [], ...more });

async function show(answer: TaskServers): Promise<{ reads: string[] }> {
  const reads: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    reads.push(url);
    const body = url === "/v1/costs/scale/servers" ? answer : { needs: [] };
    return Promise.resolve(new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><ScaleServers /></MemoryRouter></MantineProvider>);
  await pass(0);
  return { reads };
}

const boxes = (name: string) => [...within(screen.getByRole("region", { name })).getByTestId("server-boxes").children] as HTMLElement[];
// The rows of the list of tasks in a section. Each opens its task, so each is a link.
const rows = (section: string) => within(within(screen.getByRole("region", { name: section })).getByTestId("rows-table")).getAllByRole("link", { name: /^Open task / });

test("each server says its name, its state and how many of its task sandboxes are in use, one box for each", async () => {
  await show({
    servers: [server({ in_use: 2, runs: [run("t-1", "Add a README", 5), run("t-2", "Fix the export", 3)] }), server({ name: "Server 1", machine_type: "e2-highmem-8", room: 4 })],
    waiting: [],
  });
  const main = screen.getByRole("region", { name: "Main server" });
  expect(main.textContent).toContain("Main server" + "e2-highmem-16" + "Ready" + "2 of 7 task sandboxes in use");
  expect(boxes("Main server").map((box) => box.dataset.used ?? "free")).toEqual(["true", "true", ...Array(5).fill("free")]);
  expect(screen.getByRole("region", { name: "Server 1" }).textContent).toContain("0 of 4 task sandboxes in use");
  expect(boxes("Server 1")).toHaveLength(4);
  expect(screen.queryByTestId("scale-waiting"), "nothing waits").toBeNull();
});

test.each<[ServerState, string, string, string]>([
  ["ready", "", "Ready", "good"],
  ["starting", "", "Starting", "info"],
  ["updating", "", "Updating", "info"],
  ["finishing", "", "Finishing its tasks", "info"],
  ["not_answering", "", "Not answering", "attention"],
  ["not_ready", "its disk is almost full", "Not ready: its disk is almost full.", "warn"],
])("a server that is %s says so", async (state, why, said, icon) => {
  await show({ servers: [server({ state, why })], waiting: [] });
  const label = screen.getByTestId("server-state");
  expect([label.textContent, label.dataset.state]).toEqual([said, icon]);
});

test("a server with no limit, and one that holds more than its room, draw a box for each task sandbox in use", async () => {
  const runs = [run("t-1", "Add a README", 5), run("t-2", "Fix the export", 3)];
  await show({ servers: [server({ room: null, in_use: 2, runs }), server({ name: "Server 1", room: 1, in_use: 2, runs }), server({ name: "Server 2", room: null, state: "starting" })], waiting: [] });
  expect(screen.getByRole("region", { name: "Main server" }).textContent).toContain("2 task sandboxes in use");
  expect([boxes("Main server").length, boxes("Server 1").length]).toEqual([2, 2]);
  expect(within(screen.getByRole("region", { name: "Server 2" })).queryByTestId("server-boxes")).toBeNull();
});

test("a box and its task's row light up together, whichever the pointer or the keyboard is on", async () => {
  await show({ servers: [server({ in_use: 2, runs: [run("t-1", "Add a README", 5), run("t-2", "Fix the export", 3)] })], waiting: [] });
  const main = screen.getByRole("region", { name: "Main server" });
  const lit = () => [boxes("Main server").findIndex((box) => box.dataset.lit), rows("Main server").findIndex((row) => row.dataset.picked)];
  expect(lit()).toEqual([-1, -1]);

  const box = within(within(main).getByTestId("server-boxes")).getByRole("link", { name: "Fix the export" });
  expect(box.getAttribute("href")).toBe("/tasks/t-2");
  fireEvent.mouseEnter(box);
  expect(lit()).toEqual([1, 1]);
  fireEvent.mouseLeave(box);
  expect(lit()).toEqual([-1, -1]);
  fireEvent.focus(box);
  expect(lit()).toEqual([1, 1]);
  fireEvent.blur(box);

  fireEvent.mouseEnter(rows("Main server")[0]);
  expect(lit()).toEqual([0, 0]);
});

test("a task with two task sandboxes shows twice, and the row of its base check says what it does", async () => {
  await show({ servers: [server({ in_use: 2, runs: [run("t-1", "Add a README", 65), run("t-1", "Add a README", 4, { run_id: "t-1-base", base_check: true })] })], waiting: [] });
  const [first, second] = rows("Main server");
  expect(first.textContent).toContain("Ada");
  expect(first.textContent).toContain("1 h 05 min 00 s");
  expect(first.textContent).not.toContain("Checks the repo's default branch");
  expect(second.textContent).toContain("Checks the repo's default branch");
  expect(second.textContent).toContain("4 min 00 s");
});

test("what waits is listed in the order it was served, each with how long it has waited", async () => {
  await show({ servers: [server()], waiting: [run("t-3", "Next to start", 4), run("t-4", "After it", 60)] });
  const said = () => rows("Waiting for a task sandbox").map((row) => [row.querySelector("a")?.textContent, /Waiting [\w ]+?(?=Ada)/.exec(row.textContent ?? "")?.[0]]);
  expect(said()).toEqual([["Next to start", "Waiting 4 minutes"], ["After it", "Waiting 1 hour"]]);
  await pass(60_000);
  expect(said()[0][1]).toBe("Waiting 5 minutes");
});

test("a reader who is sent no task sees the servers and their boxes, and no list", async () => {
  await show({ servers: [{ name: "Main server", machine_type: "e2-highmem-16", room: 3, state: "not_ready", in_use: 2 }] });
  expect(screen.getByTestId("server-state").textContent).toBe("Not ready");
  expect(boxes("Main server").map((box) => !!box.dataset.used)).toEqual([true, true, false]);
  expect(screen.queryByTestId("rows-table")).toBeNull();
  expect(screen.queryAllByRole("link")).toEqual([]);
  expect(screen.queryByTestId("scale-waiting")).toBeNull();
});

test("the servers are read again when a task changes", async () => {
  const { reads } = await show({ servers: [server()], waiting: [] });
  const count = () => reads.filter((url) => url === "/v1/costs/scale/servers").length;
  expect(count()).toBe(1);
  await act(() => changed({ kinds: ["task"] }));
  expect(count()).toBe(2);
});

test("a read that fails says so and what to do", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ detail: "the store is not answering" }), { status: 400, headers: { "Content-Type": "application/json" } })));
  render(<MantineProvider theme={theme}><MemoryRouter><ScaleServers /></MemoryRouter></MantineProvider>);
  await pass(0);
  expect(screen.getByTestId("read-failed").textContent).toContain("Could not read the servers: ");
});
