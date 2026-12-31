import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { forgetNeeds } from "../features/overview/needsYou";
import { changed } from "../data";
import { Inbox } from "./Inbox";
import { theme } from "../theme";
import { saysOnce } from "../saysOnce";
import { fakeTime, pass } from "../testClock";

// The Inbox lists what happened that a sysadmin should know below the needs: a link, no button, not counted, gone
// once opened. One the planner marks `notify` also shows as a notification the moment it arrives.

afterEach(() => {
  vi.unstubAllGlobals();
  forgetNeeds();
});

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const need = { key: "merge:t-1", what: "Its checks passed.", ref: "", action: "merge", task_id: "t-1", pr_url: "", asks: "Merge", title: "CSV export", since: "", goal_id: "", goal: "", label: "" };
const filed = { key: "health_issue_filed:7", kind: "issue_filed", title: "could not write the update", what: "System health filed an issue for this problem.", to: "", href: "https://tracker.example/VL-1", at: "2026-12-04T10:00:00Z" };
const started = { key: "health_issue_filed:8", kind: "issue_filed", title: "the sweep stopped", what: "System health found this problem's open issue and linked the problem to it.", to: "/sysadmin/health", href: "", at: "2026-12-04T11:00:00Z" };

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
  expect(goal.getAttribute("href")).toBe("/sysadmin/health");
  expect(screen.getByRole("link", { name: "could not write the update" }).getAttribute("href")).toBe("https://tracker.example/VL-1");
  expect(screen.getByText("System health filed an issue for this problem.")).toBeTruthy();
  // The need carries the button that does it; an item that informs has none. Then Mark all read under them.
  expect(screen.getAllByRole("button").map((b) => b.textContent || b.getAttribute("aria-label"))).toEqual(["Needs you, 1 items", "Merge", "Mark all read"]);

  fireEvent.click(goal);
  await waitFor(() => expect(screen.queryByTestId("inbox-informs-health_issue_filed:8")).toBeNull());
  expect(marked).toEqual([["health_issue_filed:8"]]);
  expect(screen.getByTestId("inbox-informs-health_issue_filed:7")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Needs you, 1 items" })).toBeTruthy();
  saysOnce(screen.getByTestId("inbox-task-t-1"));

  // A middle click, which opens it in another tab, marks it read too.
  fireEvent(screen.getByRole("link", { name: "could not write the update" }), new MouseEvent("auxclick", { bubbles: true, button: 1 }));
  await waitFor(() => expect(screen.queryByTestId("inbox-informs-health_issue_filed:7")).toBeNull());
  expect(marked).toEqual([["health_issue_filed:8"], ["health_issue_filed:7"]]);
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

test("an item whose read mark failed stays listed, says why under it, and is not told of twice", async () => {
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
  await act(() => changed({ kinds: ["needs"] }));
  await waitFor(() => expect(shown).toEqual(["could not write the update"]));
  fireEvent.click(await screen.findByRole("link", { name: "could not write the update" }));
  // The write failed: the item stays, with why under it, and no second notification is shown.
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("the planner is restarting. Nothing changed.");
  expect(screen.getByTestId("inbox-informs-health_issue_filed:7").contains(failed)).toBe(true);
  expect(screen.getByRole("link", { name: "could not write the update" })).toBeTruthy();
  await act(() => changed({ kinds: ["needs"] }));
  expect(shown).toEqual(["could not write the update"]);
});

// An answer the test holds until it gives it.
function held(): { promise: Promise<Response>; give: (body: unknown, status?: number) => void } {
  let done!: (response: Response) => void;
  const promise = new Promise<Response>((resolve) => (done = resolve));
  return { promise, give: (body, status = 200) => done(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })) };
}

test("Mark all read is busy until the list drops the items, and a refusal shows beside it", async () => {
  let informs = [started, filed];
  const marks: ReturnType<typeof held>[] = [];
  serve((url) => {
    if (url === "/v1/needs") return respond({ needs: [], count: 0, waiting: [], informs });
    if (url === "/v1/sysadmin/informs/read") {
      marks.push(held());
      return marks[marks.length - 1].promise;
    }
    if (url === "/v1/me/settings") return respond({ notifications: false });
  });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Needs you, 0 items" }));
  const button = await screen.findByRole("button", { name: "Mark all read" });

  // A refusal: the items stay, and why shows beside the button.
  fireEvent.click(button);
  expect(button.getAttribute("aria-busy")).toBe("true");
  expect(button.textContent).toBe("Marking…");
  await waitFor(() => expect(marks).toHaveLength(1));
  marks[0].give({ detail: "only a sysadmin may mark these read" }, 403);
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("only a sysadmin may mark these read. Nothing changed.");
  expect(button.parentElement?.contains(failed)).toBe(true);
  expect(screen.getByRole("link", { name: "the sweep stopped" })).toBeTruthy();

  // Kept: busy, with the items listed, until the answer takes them out of the list.
  fireEvent.click(button);
  expect(button.textContent).toBe("Marking…");
  await waitFor(() => expect(marks).toHaveLength(2));
  expect(screen.getByRole("link", { name: "the sweep stopped" })).toBeTruthy();
  informs = [];
  marks[1].give({ read: 2 });
  await waitFor(() => expect(screen.queryByRole("link", { name: "the sweep stopped" })).toBeNull());
  expect(screen.queryByRole("link", { name: "could not write the update" })).toBeNull();
  expect(screen.queryByTestId("action-failed")).toBeNull();
});

test("an opened item shows it is being marked until the answer drops it, and a read that left before the answer does not bring it back", async () => {
  let reads: ReturnType<typeof held>[] = [];
  const mark = held();
  serve((url) => {
    if (url === "/v1/needs") {
      if (!reads.length) return respond({ needs: [], count: 0, waiting: [], informs: [started, filed] });
      return reads[reads.length - 1].promise;
    }
    if (url === "/v1/sysadmin/informs/read") return mark.promise;
    if (url === "/v1/me/settings") return respond({ notifications: false });
  });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Needs you, 0 items" }));
  fireEvent.click(await screen.findByRole("link", { name: "the sweep stopped" }));
  const row = screen.getByTestId("inbox-informs-health_issue_filed:8");
  expect(row.getAttribute("aria-busy")).toBe("true");

  // A read of the list leaves before the answer, and lands after it with the item still in it.
  reads = [held()];
  act(() => void changed({ kinds: ["needs"] }));
  await act(async () => mark.give({ read: 1 }));
  await waitFor(() => expect(screen.queryByTestId("inbox-informs-health_issue_filed:8")).toBeNull());
  await act(async () => reads[0].give({ needs: [], count: 0, waiting: [], informs: [started, filed] }));
  expect(screen.queryByTestId("inbox-informs-health_issue_filed:8")).toBeNull();
  expect(screen.getByRole("link", { name: "could not write the update" })).toBeTruthy();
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
  await act(() => changed({ kinds: ["needs"] }));
  await waitFor(() => expect(shown).toEqual(["could not write the update"]));
  // Still nothing counted.
  expect(screen.getByRole("button", { name: "Needs you, 0 items" })).toBeTruthy();
});

test("a user's first sign-in shows a sysadmin a notification that links to the Users page, once, and leaves once opened", async () => {
  let informs: (typeof filed & { notify?: boolean })[] = [];
  const marked: string[][] = [];
  const signedIn = { key: "user_first_sign_in:9", kind: "first_sign_in", title: "Pat (pat@example.com) signed in to Muxxy for the first time.", what: "", to: "/sysadmin/users", href: "", notify: true, at: "2026-12-04T12:00:00Z" };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/needs") return respond({ needs: [], count: 0, waiting: [], informs });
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
  function Where() {
    return <span data-testid="where">{useLocation().pathname}</span>;
  }
  render(
    <MantineProvider theme={theme} env="test">
      <Notifications />
      <MemoryRouter>
        <Inbox />
        <Where />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByRole("button", { name: "Needs you, 0 items" });
  expect(screen.queryByTestId("notice-informs-user_first_sign_in:9")).toBeNull();

  // It arrives while the console is open: a notification shows, though browser notifications are off.
  informs = [signedIn];
  await act(() => changed({ kinds: ["needs"] }));
  const notice = await screen.findByTestId("notice-informs-user_first_sign_in:9");
  const link = within(notice).getByRole("link", { name: signedIn.title });
  expect(link.getAttribute("href")).toBe("/sysadmin/users");
  expect(screen.getByRole("button", { name: "Needs you, 0 items" })).toBeTruthy();

  // A second read of the same list shows it no second time.
  await act(() => changed({ kinds: ["needs"] }));
  expect(screen.getAllByTestId("notice-informs-user_first_sign_in:9")).toHaveLength(1);

  // Opening it goes to the Users page, marks it read and closes the notification.
  fireEvent.click(link);
  expect(screen.getByTestId("where").textContent).toBe("/sysadmin/users");
  await waitFor(() => expect(marked).toEqual([["user_first_sign_in:9"]]));
  await waitFor(() => expect(screen.queryByTestId("notice-informs-user_first_sign_in:9")).toBeNull());
});

test("a user who is not a sysadmin, served no item that informs, never gets the notification", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/needs") return respond({ needs: [], count: 0, waiting: [] });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    if (url.startsWith("/v1/events")) return respond({ events: [] });
    if (url.startsWith("/v1/me")) return respond({ notifications: true });
    return respond({ detail: "not stubbed" }, 404);
  });
  render(
    <MantineProvider theme={theme} env="test">
      <Notifications />
      <MemoryRouter>
        <Inbox />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByRole("button", { name: "Needs you, 0 items" });
  await act(() => changed({ kinds: ["needs", "users"] }));
  expect(document.querySelector("[data-testid^='notice-informs-']")).toBeNull();
});

test("a need to send a health problem to the self-healing goal carries its button, and a press sends it and reads the list again", async () => {
  const fix = { ...need, key: "send_to_self_healing:sig-1", action: "send_to_self_healing", task_id: "", asks: "Send to the self-healing goal", title: "the sweep stopped", signature: "sig-1" };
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
  expect((await screen.findByRole("link", { name: "Send to the self-healing goal: the sweep stopped" })).getAttribute("href"), "the problem's own card").toBe("/sysadmin/health?q=sig-1&view=all");
  const before = reads;
  fireEvent.click(await screen.findByRole("button", { name: "Send to the self-healing goal" }));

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
  fakeTime();
  vi.stubGlobal("Notification", Shown);
  let events = [metEvent("g-old", 1)];
  serveMet(() => events);
  await pass(50);
  expect(Shown.all).toEqual([]);
  events = [metEvent("g-new", 2), metEvent("g-old", 1)];
  await goalMet();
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
  await act(() => changed({ kinds: ["needs"] }));
  await waitFor(() => expect(Shown.all.length).toBe(1));
  vi.spyOn(window, "focus").mockImplementation(() => {});
  Shown.all[0].onclick!();
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/tasks/t-2"));
});

test("a regrouped health decision changes the Inbox without notifying, while a new merge still notifies", async () => {
  Shown.all = [];
  vi.stubGlobal("Notification", Shown);
  const selection = [{ generation: "trial", key: "worker:failure", episode: "a", revision: 7 }];
  const problem = { ...need, key: "check_health:one", task_id: "", action: "check_health", asks: "Check", title: "Health", selection };
  let needs: unknown[] = [problem];
  serve((url) => {
    if (url === "/v1/needs") return respond({ needs });
    if (url === "/v1/me/settings") return respond({ notifications: true });
  });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Needs you, 1 items" }));
  needs = [{ ...problem, key: "check_health:group" }, need];
  await act(() => changed({ kinds: ["needs"] }));
  expect(screen.getByTestId("inbox-check_health:group")).toBeTruthy();
  expect(Shown.all.map((n) => n.options.body)).toEqual(["Merge: CSV export"]);
});

test("only a new health notification ID notifies, even if the list key changes or the item returns", async () => {
  Shown.all = [];
  vi.stubGlobal("Notification", Shown);
  const health = { ...started, kind: "health", key: "group", notify: true, notification_id: "first" };
  let informs: unknown[] = [];
  serve((url) => {
    if (url === "/v1/needs") return respond({ needs: [need], informs });
    if (url === "/v1/me/settings") return respond({ notifications: true });
  });
  render(<MantineProvider theme={theme} env="test"><Notifications /><MemoryRouter><Inbox /></MemoryRouter></MantineProvider>);
  await screen.findByRole("button", { name: "Needs you, 1 items" });
  informs = [{ ...health, notification_id: undefined }];
  await act(() => changed({ kinds: ["needs"] }));
  expect(Shown.all).toHaveLength(0);
  expect(screen.queryByTestId("notice-informs-group")).toBeNull();
  informs = [health];
  await act(() => changed({ kinds: ["needs"] }));
  expect(Shown.all).toHaveLength(1);
  expect(await screen.findByTestId("notice-informs-group")).toBeTruthy();
  informs = [{ ...health, key: "regrouped" }];
  await act(() => changed({ kinds: ["needs"] }));
  expect(Shown.all).toHaveLength(1);
  informs = [];
  await act(() => changed({ kinds: ["needs"] }));
  await waitFor(() => expect(screen.queryByTestId("notice-informs-group")).toBeNull());
  informs = [health];
  await act(() => changed({ kinds: ["needs"] }));
  expect(Shown.all).toHaveLength(1);
  informs = [{ ...health, notification_id: "escalated" }];
  await act(() => changed({ kinds: ["needs"] }));
  expect(Shown.all).toHaveLength(2);
});

test("with the switch off or no permission, a met goal shows nothing", async () => {
  for (const [on, permission] of [[false, "granted"], [true, "denied"]] as const) {
    Shown.all = [];
    Shown.permission = permission;
    fakeTime();
    vi.stubGlobal("Notification", Shown);
    let events: unknown[] = [];
    serveMet(() => events, on);
    await pass(50);
    events = [metEvent("g-new", 2)];
    await goalMet();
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

test("the See all link goes to the Needs you list on the Overview", async () => {
  const many = Array.from({ length: 7 }, (_, i) => ({ ...need, key: `merge:t-${i}`, task_id: `t-${i}` }));
  serve((url) => (url === "/v1/needs" ? respond({ needs: many, count: 7, waiting: [], informs: [] }) : url.startsWith("/v1/me") ? respond({ notifications: false }) : undefined));
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Inbox />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Needs you, 7 items" }));
  expect((await screen.findByTestId("inbox-all")).getAttribute("href")).toBe("/#needs-you");
});
