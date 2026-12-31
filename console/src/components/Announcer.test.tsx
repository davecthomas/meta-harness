// Created by the meta-harness in run t-9fdeda4a70aa:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { api } from "../api";
import { useChanges } from "../changes";
import { changed, forget, readNow } from "../data";
import { forgetNeeds } from "../features/overview/needsYou";
import { Announcer } from "./Announcer";
import { theme } from "../theme";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
  forgetNeeds();
});

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const need = (key: string, what: string) => ({ key, what, ref: "", action: "merge", task_id: "", pr_url: "", asks: "Merge", title: "CSV export", since: "", goal_id: "", goal: "", label: "" });
const task = (id: string, title: string, status: string, over: boolean, updated_at?: string) => ({ id, title, status, standing: { over }, updated_at });
const goal = (id: string, title: string, status: string) => ({ id, title, statement: "", status, ended: status === "met" || status === "canceled" });

// Serves what the Announcer and the store ask for, from what `now` holds at the time, and lists each request.
function serve(now: () => { needs?: ReturnType<typeof need>[]; tasks?: ReturnType<typeof task>[]; goals?: ReturnType<typeof goal>[] }, asked: string[] = []) {
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const { needs = [], tasks = [], goals = [] } = now();
    if (url.includes("stream-ticket")) return respond({ base: "https://edge.test", ticket: "t1" });
    if (url === "/v1/needs") return respond({ needs, count: needs.length, waiting: [], informs: [] });
    const one = url.match(/^\/v1\/(tasks|goals)\/([^/?]+)$/);
    if (one) {
      const row = [...tasks, ...goals].find((r) => r.id === one[2]);
      return row ? respond(row) : respond({ detail: "not found" }, 404);
    }
    if (url.startsWith("/v1/tasks?")) return respond({ tasks, total: tasks.length });
    if (url.startsWith("/v1/goals?")) {
      const open = new URL(url, "http://x").searchParams.get("status")?.split(",") ?? [];
      const listed = goals.filter((g) => !open.length || open.includes(g.status));
      return respond({ goals: listed, total: listed.length });
    }
    return respond({});
  });
}

// The app's frame, which follows the stream of changes while someone is signed in.
function Frame() {
  useChanges(true);
  return null;
}

async function show(following = false) {
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        {following && <Frame />}
        <Announcer />
      </MemoryRouter>
    </MantineProvider>,
  );
  const region = screen.getByRole("status");
  await act(async () => {
    await new Promise((r) => setTimeout(r, 50));
  });
  return region;
}

test("the first reading says nothing, and a new need is said after it", async () => {
  let needs = [need("a", "Its checks passed.")];
  serve(() => ({ needs }));
  const region = await show();
  expect(region.getAttribute("aria-live")).toBe("polite");
  expect(region.textContent).toBe("");

  needs = [need("a", "Its checks passed."), need("b", "Its budget is spent.")];
  await act(async () => {
    await changed({ kinds: ["needs"] });
  });
  await waitFor(() => expect(region.textContent).toContain("New need: Its budget is spent."));
  expect(region.textContent).not.toContain("Its checks passed.");
});

test("the live region does not announce a new key for the same health decision", async () => {
  const selection = [{ generation: "trial", key: "worker:failure", episode: "a", revision: 7 }];
  const health = { ...need("check_health:one", "Reports stopped."), action: "check_health", selection };
  let needs = [health];
  serve(() => ({ needs }));
  const region = await show();
  needs = [{ ...health, key: "check_health:group" }];
  await act(() => changed({ kinds: ["needs"] }));
  expect(region.textContent).toBe("");
});

test("a task that is not among the newest 200 is said when it ends, from its own row", async () => {
  // Two hundred newer tasks, none of them the one that ends: the region reads no list of tasks.
  const newer = Array.from({ length: 200 }, (_, i) => task(`t-new${i}`, `Newer ${i}`, "running", false));
  let old = task("t-old", "Old export", "running", false);
  const asked: string[] = [];
  serve(() => ({ tasks: [...newer, old] }), asked);
  const region = await show();

  // A change names the task while it runs: the region reads its row and remembers it is going.
  await act(async () => {
    await changed({ kinds: ["task"], task: "t-old" });
  });
  await waitFor(() => expect(asked).toContain("/v1/tasks/t-old"));
  expect(region.textContent).toBe("");

  old = task("t-old", "Old export", "closed", true);
  await act(async () => {
    await changed({ kinds: ["task"], task: "t-old" });
  });
  await waitFor(() => expect(region.textContent).toContain("Task Old export: Done"));
  // The only list of tasks read is the one the needs list draws its rows from: the tasks it names.
  expect(asked.filter((url) => url.startsWith("/v1/tasks?") && !url.includes("ids="))).toEqual([]);
});

test("a task the console already holds as going is said when the first change that names it ends it", async () => {
  let row = task("t-1", "Add export", "running", false);
  serve(() => ({ tasks: [row] }));
  const region = await show();
  // A page read a list that holds the task while it ran.
  await readNow(api.tasks({ statuses: ["running"] }, 0, 50));

  row = task("t-1", "Add export", "canceled", true);
  await act(async () => {
    await changed({ kinds: ["task"], task: "t-1" });
  });
  await waitFor(() => expect(region.textContent).toContain("Task Add export: Canceled"));
});

test("a task that was over before any change named it is not said, nor is a change of another kind", async () => {
  const asked: string[] = [];
  serve(() => ({ tasks: [task("t-1", "Add export", "closed", true)] }), asked);
  const region = await show();
  await act(async () => {
    await changed({ kinds: ["spend"], task: "t-1" });
  });
  expect(asked).not.toContain("/v1/tasks/t-1");
  await act(async () => {
    await changed({ kinds: ["task"], task: "t-1" });
  });
  await waitFor(() => expect(asked).toContain("/v1/tasks/t-1"));
  expect(region.textContent).toBe("");
});

test("a goal is said with its status when its row arrives ended: met or canceled", async () => {
  let goals = [goal("g-1", "Export", "active"), goal("g-2", "Docs", "active")];
  const asked: string[] = [];
  serve(() => ({ goals }), asked);
  const region = await show();
  // The region reads the open goals only.
  expect(asked.filter((url) => url.startsWith("/v1/goals?"))).toHaveLength(1);
  expect(asked.find((url) => url.startsWith("/v1/goals?"))).toContain("status=planning%2Cactive");

  goals = [goal("g-1", "Export", "met"), goal("g-2", "Docs", "active")];
  await act(async () => {
    await changed({ kinds: ["goal"], goal: "g-1" });
  });
  await waitFor(() => expect(region.textContent).toContain("Goal Export: Met"));

  goals = [goal("g-1", "Export", "met"), goal("g-2", "Docs", "canceled")];
  await act(async () => {
    await changed({ kinds: ["goal"], goal: "g-2" });
  });
  await waitFor(() => expect(region.textContent).toContain("Goal Docs: Canceled"));
  // Each goal's row was read alone when its change came: the open goals were not read again.
  expect(asked.filter((url) => url.startsWith("/v1/goals?"))).toHaveLength(1);
  expect(asked.filter((url) => url === "/v1/goals/g-1")).toHaveLength(1);
});

test("a goal that leaves the open goals on a whole read is read alone, and said only if it ended", async () => {
  let goals = [goal("g-1", "Export", "active"), goal("g-2", "Docs", "active")];
  const asked: string[] = [];
  serve(() => ({ goals }), asked);
  const region = await show();

  // A change that names no goal reads the list whole: g-1 has ended, and g-2 is no longer served (deleted).
  goals = [goal("g-1", "Export", "met")];
  await act(async () => {
    await changed({ kinds: ["goal"] });
  });
  await waitFor(() => expect(region.textContent).toContain("Goal Export: Met"));
  await waitFor(() => expect(asked).toContain("/v1/goals/g-2"));
  expect(region.textContent).not.toContain("Docs");
});

// The event service's stream of changes: opened from a position, it sends each event after it, then each new one
// while it is open. From below 0 it starts at the newest event.
class Stream {
  static log: { position: number; task_id: string; changes: string[]; time_utc: string }[] = [];
  static opened: Stream[] = [];
  listeners: Record<string, (message: { data: string }) => void> = {};
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  from: number;
  constructor(public url: string) {
    const asked = Number(new URL(url).searchParams.get("from_position"));
    this.from = asked < 0 ? Math.max(0, ...Stream.log.map((e) => e.position)) : asked;
    Stream.opened.push(this);
    setTimeout(() => {
      this.onopen?.();
      for (const e of Stream.log) if (e.position > this.from) this.hear(e);
    }, 0);
  }
  addEventListener(name: string, heard: (message: { data: string }) => void) {
    this.listeners[name] = heard;
  }
  close() {
    this.closed = true;
  }
  hear(e: (typeof Stream.log)[number]) {
    if (!this.closed) this.listeners.event?.({ data: JSON.stringify(e) });
  }
  // A change to a task is made: each open stream sends it.
  static happen(task_id: string) {
    const e = { position: Stream.log.length + 1, task_id, changes: ["task"], time_utc: new Date().toISOString() };
    Stream.log.push(e);
    for (const stream of Stream.opened) stream.hear(e);
  }
}

test("a task that ends while the stream is down is said once the stream opens again", async () => {
  Stream.log = [];
  Stream.opened = [];
  vi.stubGlobal("EventSource", Object.assign(Stream, { CLOSED: 2 }));
  let row = task("t-1", "Add export", "running", false);
  const asked: string[] = [];
  serve(() => ({ tasks: [row] }), asked);
  const region = await show(true);
  await waitFor(() => expect(Stream.opened).toHaveLength(1));

  // A change names the task while it runs: the region remembers it is going.
  act(() => Stream.happen("t-1"));
  await waitFor(() => expect(asked).toContain("/v1/tasks/t-1"));
  expect(region.textContent).toBe("");

  // The stream drops, and the task ends before it opens again.
  act(() => {
    Stream.opened[0].close();
    Stream.opened[0].onerror?.();
  });
  row = task("t-1", "Add export", "closed", true, new Date().toISOString());
  Stream.happen("t-1");
  await waitFor(() => expect(region.textContent).toContain("Task Add export: Done"));
  expect(Stream.opened[1].url).toContain("from_position=1");
});

test("a task that ends while the tab is hidden is said when the tab is shown, after more changes than the tab keeps", async () => {
  let row = task("t-1", "Add export", "running", false);
  const asked: string[] = [];
  serve(() => ({ tasks: [row] }), asked);
  const region = await show();
  await act(async () => {
    await changed({ kinds: ["task"], task: "t-1" });
  });
  await waitFor(() => expect(asked).toContain("/v1/tasks/t-1"));

  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  row = task("t-1", "Add export", "closed", true, new Date().toISOString());
  const config = Array.from({ length: 600 }, () => ({ kinds: ["config"] as const }));
  await act(async () => {
    await changed([{ kinds: ["task"], task: "t-1" }, ...config]);
  });
  expect(region.textContent).toBe("");
  hidden.mockRestore();
  act(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await waitFor(() => expect(region.textContent).toContain("Task Add export: Done"));
});

test("a task first named by the change that ends it is said once, and an old ended task named later is not", async () => {
  const asked: string[] = [];
  const now = new Date().toISOString();
  const hourAgo = new Date(Date.now() - 3_600_000).toISOString();
  serve(() => ({ tasks: [task("t-1", "Add export", "closed", true, now), task("t-2", "Old docs", "closed", true, hourAgo)] }), asked);
  const region = await show();
  await act(async () => {
    await changed({ kinds: ["task"], task: "t-1", at: Date.now() });
  });
  await waitFor(() => expect(region.textContent).toContain("Task Add export: Done"));

  await act(async () => {
    await changed({ kinds: ["task"], task: "t-1", at: Date.now() });
    await changed({ kinds: ["task"], task: "t-2", at: Date.now() });
  });
  await waitFor(() => expect(asked.filter((url) => url === "/v1/tasks/t-1")).toHaveLength(2));
  await waitFor(() => expect(asked).toContain("/v1/tasks/t-2"));
  await act(async () => {
    await new Promise((r) => setTimeout(r, 50));
  });
  expect(region.textContent?.match(/Add export/g)).toHaveLength(1);
  expect(region.textContent).not.toContain("Old docs");
});

test("a task first heard of in changes made over some minutes is said when it ended among them", async () => {
  const minutes = (n: number) => Date.now() - n * 60_000;
  serve(() => ({ tasks: [task("t-1", "Add export", "closed", true, new Date(minutes(5)).toISOString())] }));
  const region = await show();
  // A tab out of view heard the task named while it ran and again after it ended, and tells both at once.
  await act(async () => {
    await changed([{ kinds: ["task"], task: "t-1", at: minutes(10) }, { kinds: ["task"], task: "t-1", at: minutes(2) }]);
  });
  await waitFor(() => expect(region.textContent).toContain("Task Add export: Done"));
});
