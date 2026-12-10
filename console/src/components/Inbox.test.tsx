import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { forgetNeeds, reloadNeeds } from "../features/overview/needsYou";
import { changed } from "../data";
import { Inbox } from "./Inbox";
import { theme } from "../theme";
import { saysOnce } from "../saysOnce";

// The Inbox lists what Muxxy did on its own below the needs: a link, no button, not counted, gone once opened.

afterEach(() => {
  vi.unstubAllGlobals();
  forgetNeeds();
});

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const need = { key: "merge:t-1", what: "Its checks passed.", ref: "", action: "merge", task_id: "t-1", pr_url: "", asks: "Merge", title: "CSV export", since: "", goal_id: "", goal: "", label: "" };
const filed = { key: "health_issue_filed:7", kind: "issue_filed", title: "could not write the update", what: "System health filed an issue for this problem.", to: "", href: "https://tracker.example/VL-1", at: "2026-12-04T10:00:00Z" };
const started = { key: "health_goal_started:8", kind: "goal_started", title: "the sweep stopped", what: "System health started a goal to fix this problem.", to: "/goals/g-1", href: "", at: "2026-12-04T11:00:00Z" };

test("items that inform are listed below the needs, link to what they are about, are not counted, and leave once opened", async () => {
  let informs = [started, filed];
  const marked: unknown[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/needs") return respond({ needs: [need], count: 1, waiting: [], informs });
    if (url === "/v1/sysadmin/informs/read") {
      const keys: string[] = JSON.parse(String(init?.body)).keys;
      marked.push(keys);
      informs = informs.filter((i) => !keys.includes(i.key));
      return respond({ read: keys.length });
    }
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    if (url.startsWith("/v1/events")) return respond({ events: [] });
    if (url.startsWith("/v1/me")) return respond({ notifications: false });
    return respond({ detail: "not stubbed" }, 404);
  });
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Inbox />
      </MemoryRouter>
    </MantineProvider>,
  );

  // The count is the needs' alone.
  const bell = await screen.findByRole("button", { name: "Needs you, 1 items" });
  fireEvent.click(bell);
  const goal = await screen.findByRole("link", { name: "the sweep stopped" });
  expect(goal.getAttribute("href")).toBe("/goals/g-1");
  expect(screen.getByRole("link", { name: "could not write the update" }).getAttribute("href")).toBe("https://tracker.example/VL-1");
  expect(screen.getByText("System health filed an issue for this problem.")).toBeTruthy();
  // The need carries the button that does it; an item that informs has none. Then Mark all read under them.
  expect(screen.getAllByRole("button").map((b) => b.textContent || b.getAttribute("aria-label"))).toEqual(["Needs you, 1 items", "Merge", "Mark all read"]);

  fireEvent.click(goal);
  await waitFor(() => expect(screen.queryByTestId("inbox-informs-health_goal_started:8")).toBeNull());
  expect(marked).toEqual([["health_goal_started:8"]]);
  expect(screen.getByTestId("inbox-informs-health_issue_filed:7")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Needs you, 1 items" })).toBeTruthy();
  saysOnce(screen.getByTestId("inbox-task-t-1"));

  // A middle click, which opens it in another tab, marks it read too.
  fireEvent(screen.getByRole("link", { name: "could not write the update" }), new MouseEvent("auxclick", { bubbles: true, button: 1 }));
  await waitFor(() => expect(screen.queryByTestId("inbox-informs-health_issue_filed:7")).toBeNull());
  expect(marked).toEqual([["health_goal_started:8"], ["health_issue_filed:7"]]);
});

function serve(answer: (url: string, init?: RequestInit) => Promise<Response> | undefined) {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const mine = answer(url, init);
    if (mine) return mine;
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    if (url.startsWith("/v1/events")) return respond({ events: [] });
    return respond({ detail: "not stubbed" }, 404);
  });
}

function show() {
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Inbox />
      </MemoryRouter>
    </MantineProvider>,
  );
}

const many = Array.from({ length: 8 }, (_, n) => ({ ...filed, key: `health_issue_filed:${n}`, title: `problem ${n}` }));

test("past the first few, Show all lists every item, and Mark all read marks every one", async () => {
  let informs = many;
  const marked: string[][] = [];
  serve((url, init) => {
    if (url === "/v1/needs") return respond({ needs: [], count: 0, waiting: [], informs });
    if (url === "/v1/sysadmin/informs/read") {
      const keys: string[] = JSON.parse(String(init?.body)).keys;
      marked.push(keys);
      informs = informs.filter((i) => !keys.includes(i.key));
      return respond({ read: keys.length });
    }
    if (url === "/v1/me/settings") return respond({ notifications: false });
  });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Needs you, 0 items" }));
  await screen.findByRole("link", { name: "problem 0" });
  expect(screen.queryByRole("link", { name: "problem 7" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show all 8" }));
  expect(screen.getByRole("link", { name: "problem 7" })).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Mark all read" }));
  await waitFor(() => expect(screen.queryByRole("link", { name: /problem/ })).toBeNull());
  expect(marked).toEqual([many.map((i) => i.key)]);
});

test("an item whose read mark failed is listed again, and is not told of twice", async () => {
  const shown: string[] = [];
  vi.stubGlobal(
    "Notification",
    Object.assign(
      class {
        constructor(_title: string, options: { body: string }) {
          shown.push(options.body);
        }
      },
      { permission: "granted" },
    ),
  );
  let informs: (typeof filed)[] = [];
  serve((url) => {
    if (url === "/v1/needs") return respond({ needs: [], count: 0, waiting: [], informs });
    if (url === "/v1/sysadmin/informs/read") return respond({ detail: "the planner is restarting" }, 400);
    if (url === "/v1/me/settings") return respond({ notifications: true });
  });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Needs you, 0 items" }));
  informs = [filed];
  await reloadNeeds();
  await waitFor(() => expect(shown).toEqual(["could not write the update"]));
  fireEvent.click(await screen.findByRole("link", { name: "could not write the update" }));
  // The write failed: the item is back after the next read, and no second notification is shown.
  await screen.findByRole("link", { name: "could not write the update" });
  await reloadNeeds();
  expect(shown).toEqual(["could not write the update"]);
});

test("a new item that informs shows a browser notification, as a new need does", async () => {
  let informs: (typeof filed)[] = [];
  const shown: string[] = [];
  vi.stubGlobal(
    "Notification",
    Object.assign(
      class {
        constructor(_title: string, options: { body: string }) {
          shown.push(options.body);
        }
      },
      { permission: "granted" },
    ),
  );
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/needs") return respond({ needs: [], count: 0, waiting: [], informs });
    if (url === "/v1/me/settings") return respond({ notifications: true });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    if (url.startsWith("/v1/events")) return respond({ events: [] });
    return respond({ detail: "not stubbed" }, 404);
  });
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Inbox />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByRole("button", { name: "Needs you, 0 items" });
  await waitFor(() => expect(shown).toEqual([]));
  informs = [filed];
  await reloadNeeds();
  await waitFor(() => expect(shown).toEqual(["could not write the update"]));
  // Still nothing counted.
  expect(screen.getByRole("button", { name: "Needs you, 0 items" })).toBeTruthy();
});

test("a need to fix a health problem carries Fix it, and a press starts the fix and reads the list again", async () => {
  const fix = { ...need, key: "start_health_goal:sig-1", action: "start_health_goal", task_id: "", asks: "Fix it", title: "the sweep stopped", signature: "sig-1" };
  const pressed: string[] = [];
  let reads = 0;
  serve((url, init) => {
    if (url === "/v1/needs") {
      reads += 1;
      return respond({ needs: pressed.length ? [] : [fix], count: pressed.length ? 0 : 1, waiting: [], informs: [] });
    }
    if (init?.method === "POST" && url.includes("sig-1")) {
      pressed.push(url);
      return respond({ goal_id: "g-9" });
    }
    return undefined;
  });
  show();

  fireEvent.click(await screen.findByRole("button", { name: "Needs you, 1 items" }));
  const before = reads;
  fireEvent.click(await screen.findByRole("button", { name: "Fix it" }));

  await waitFor(() => expect(pressed).toHaveLength(1));
  await waitFor(() => expect(reads).toBeGreaterThan(before));
});

// A met goal and a click on a notification.

class Shown {
  static all: Shown[] = [];
  static permission = "granted";
  onclick: (() => void) | null = null;
  constructor(public title: string, public options: { body: string }) {
    Shown.all.push(this);
  }
  close() {}
}

function metEvent(id: string, position: number) {
  return { position, event_id: `e-${position}`, event_type: "goal_met", time_utc: "", source: "planner", actor: null, run_id: null, task_id: null, payload: { goal_id: id } };
}

function serveMet(events: () => unknown[], notifications = true, needs: unknown[] = []) {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/needs") return respond({ needs, count: needs.length, waiting: [], informs: [] });
    if (url === "/v1/me/settings") return respond({ notifications });
    if (url.startsWith("/v1/goals/")) return respond({ id: url.split("/").pop(), title: "Ship CSV", statement: "s", issues: [] });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/events")) return respond({ events: events() });
    return respond({ detail: "not stubbed" }, 404);
  });
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Inbox />
        <Where />
      </MemoryRouter>
    </MantineProvider>,
  );
}

function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>;
}

// A goal is met: its event changes the goal and the needs, and the stream tells the store so.
async function goalMet() {
  await act(() => changed({ kinds: ["goal", "needs"], goal: "g-new" }));
}

test("a goal met after the page opened shows one notification, and a click opens the goal", async () => {
  Shown.all = [];
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  vi.stubGlobal("Notification", Shown);
  let events = [metEvent("g-old", 1)];
  serveMet(() => events);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(50);
  });
  expect(Shown.all).toEqual([]);
  events = [metEvent("g-new", 2), metEvent("g-old", 1)];
  await goalMet();
  vi.useRealTimers();
  await waitFor(() => expect(Shown.all.map((n) => n.options.body)).toEqual(["Goal met: Ship CSV"]));
  vi.spyOn(window, "focus").mockImplementation(() => {});
  Shown.all[0].onclick!();
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/goals/g-new"));
});

test("a click on a Needs you notification opens the item's link", async () => {
  Shown.all = [];
  const live = { ...need, key: "merge:t-2", task_id: "t-2", title: "Other" };
  vi.stubGlobal("Notification", Shown);
  let needs: unknown[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/needs") return respond({ needs, count: needs.length, waiting: [], informs: [] });
    if (url === "/v1/me/settings") return respond({ notifications: true });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond({ events: [] });
  });
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Inbox />
        <Where />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByRole("button", { name: "Needs you, 0 items" });
  needs = [live];
  await reloadNeeds();
  await waitFor(() => expect(Shown.all.length).toBe(1));
  vi.spyOn(window, "focus").mockImplementation(() => {});
  Shown.all[0].onclick!();
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/tasks/t-2"));
});

test("with the switch off or no permission, a met goal shows nothing", async () => {
  for (const [on, permission] of [[false, "granted"], [true, "denied"]] as const) {
    Shown.all = [];
    Shown.permission = permission;
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    vi.stubGlobal("Notification", Shown);
    let events: unknown[] = [];
    serveMet(() => events, on);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    events = [metEvent("g-new", 2)];
    await goalMet();
    vi.useRealTimers();
    expect(Shown.all).toEqual([]);
    cleanup();
  }
  Shown.permission = "granted";
});

test("a need says its sentence once, and an outside system's error stays under Details", async () => {
  const error = "GitHub PUT /repos/o/r/issues answered 422: validation failed";
  const filing = {
    ...need,
    key: "file_health_issue:p-1",
    what: "The planner logged a problem. Muxxy could not file it. File it as an issue so it can be fixed.",
    said: {
      text: "The planner logged a problem. Muxxy could not file it. File it as an issue so it can be fixed.",
      raw: error,
      raw_by: "outside",
      kind: null,
      wordings: { "casual.low": "The planner logged a problem. Muxxy could not file it. File it as an issue so it can be fixed." },
    },
    task_id: "",
    action: "file_health_issue",
    asks: "File an issue",
    title: "planner: write failed",
  };
  const plain = { ...need, key: "merge:t-2", task_id: "t-2", what: "Its checks passed.", said: { text: "Its checks passed.", raw: "Its checks passed.", raw_by: "muxxy", kind: null, wordings: { "casual.low": "Its checks passed." } } };
  serve((url) => (url === "/v1/needs" ? respond({ needs: [filing, plain], count: 2, waiting: [], informs: [] }) : url.startsWith("/v1/me") ? respond({ notifications: false }) : undefined));
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Inbox />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Needs you, 2 items" }));
  const row = await screen.findByTestId("inbox-file_health_issue:p-1");
  saysOnce(row);
  expect(row.textContent).toContain(error);
  expect(row.querySelector("details")?.textContent).toContain(error);
  const other = screen.getByTestId("inbox-task-t-2");
  saysOnce(other);
  expect(other.querySelector("details")).toBeNull();
});
