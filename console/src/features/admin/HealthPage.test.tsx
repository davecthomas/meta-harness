import { saysOnce } from "../../saysOnce";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { changed, streamIs } from "../../data";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import { NeedButton } from "../goals/needActions";
import { HealthPage } from "./HealthPage";
import { AccessProvider, accessOf } from "../../access";
import type { HealthEvents, HealthList, HealthProblem } from "./api";
import { counts, DEFAULTS, matches, servicesOf, shown } from "./healthQuery";
import { timeOrDay } from "../../display";

afterEach(() => vi.unstubAllGlobals());

const NOW = "2026-12-04T10:00:00Z";
const selection = [
  { generation: "trial", key: "worker:write", episode: "b", revision: 7 },
  { generation: "trial", key: "planner:write", episode: "a", revision: 2 },
];
const problem = (more: Partial<HealthProblem>): HealthProblem => ({
  signature: "sig-a", service: "planner", logger: "meta_harness.planner", level: "ERROR", path: "src/meta_harness/planner/updates.py", line: 42,
  message: "goal g-073fb2a27c1c reached its cap of 60 updates", kind: "defect", kind_chosen: false, priority: "high", state: "suggested",
  first_seen: NOW, last_seen: NOW, counts: { hour: 2, day: 43, week: 43 }, tasks: [], goals: ["g-073fb2a27c1c"], under: "", dismissed: null,
  search: "goal g-073fb2a27c1c reached its cap", summary: "", next_step: "", attention: false, buttons: ["dismiss", "open_logs"], held: "", issue: null, filing_error: "", filing_waits: false, goal_id: "", task_id: "", goal_ended: null, fix: null, regressed: { count: 0, at: null, seen: 0 }, refiled: "", fix_error: "", ...more,
});

const LIST: HealthList = {
  repo: "o/muxxy",
  label: "health-label",
  quiet: [],
  suggestions: true,
  kinds: ["outage", "setup", "work", "defect"],
  dismiss_for: ["day", "week", "good"],
  filing: { mode: "ask", off_because: "" },
  titles: {},
  summaries_wait: { why: "", config: "" },
  problems: [
    problem({}),
    problem({ signature: "sig-setup", kind: "setup", priority: "normal", state: "seen", message: "the GitHub App lacks a permission", buttons: ["open_logs"], goals: [] }),
    problem({ signature: "sig-work", kind: "work", priority: "normal", state: "seen", message: "the run ended review_unresolved", tasks: ["t-61885281a206"], goals: [], under: "t-61885281a206", buttons: ["open_logs"] }),
  ],
};

// The Events part has tests of its own (HealthEvents.test.tsx).
const FINE = { good: true, at: NOW, says: "", signature: "" };
const EVENTS: HealthEvents = { arrival: { ...FINE, seconds: 0.3 }, loss: FINE, passes: [] };

type Sent = { url: string; method: string; body: unknown };
function serve(sent: Sent[], list: () => HealthList, refuse = false, watching = "g-1") {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method !== "GET") sent.push({ url, method, body: JSON.parse(String(init?.body ?? "null")) });
    const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
    if (refuse && method !== "GET") return json({ detail: "a dismissal needs a reason. Say why the problem is not worth fixing" }, 409);
    if (url === "/v1/sysadmin/health") return json(list());
    if (url === "/v1/sysadmin/health/events") return json(EVENTS);
    if (url === "/v1/version") return json({ version: "1.0.0", commit: "abc1234" });
    if (url === "/v1/needs") return json({ needs: [], count: 0, waiting: [] });
    if (url.startsWith("/v1/tasks/")) return json({ id: "t-61885281a206", title: "Retry the export", name: "Export retry" });
    if (method === "POST" && url.endsWith("/send")) return json({ signature: "sig-a", state: "filed", goal_id: watching, retried: [] });
    if (method === "POST" && url.endsWith("/file")) return json({ signature: "sig-a", state: "filed", ref: "jira:VL-9", url: "https://example.atlassian.net/browse/VL-9", linked: false });
    if (method === "POST") return json({ signature: "sig-a", state: "dismissed" });
    if (method === "PUT") return json({ signature: "sig-setup", kind: "defect" });
    return json({ detail: "not stubbed" }, 404);
  });
}

// The page at an address; All, unless a test is about which problems a view shows.
function draw(at = "/sysadmin/health?view=all") {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>
        <HealthPage />
        <Where />
      </MemoryRouter>
    </MantineProvider>,
  );
}

// The address the page is at, for a test of what it keeps there.
function Where() {
  const at = useLocation();
  const go = useNavigate();
  return (
    <>
      <output data-testid="where">{at.search}</output>
      <output data-testid="where-page">{at.pathname}</output>
      <button type="button" onClick={() => go(-1)}>Back</button>
    </>
  );
}

test("problems are cards by kind, defects first, with counts, the line on GitHub, what they name and their logs", async () => {
  serve([], () => LIST);
  draw();
  const defects = await screen.findByTestId("health-defect");
  const rows = screen.getAllByTestId("health-problem");
  expect(rows.map((r) => r.getAttribute("data-signature"))).toEqual(["sig-a", "sig-setup", "sig-work"]);
  const loud = within(defects).getByTestId("health-problem");
  expect(loud.textContent).toContain("43 in the last day");
  expect(loud.textContent).toContain("High priority");
  expect(loud.textContent).toContain("Suggested for a fix");
  expect(within(loud).getByRole("link", { name: "src/meta_harness/planner/updates.py:42" }).getAttribute("href")).toBe(
    "https://github.com/o/muxxy/blob/abc1234/src/meta_harness/planner/updates.py#L42",
  );
  expect(within(loud).getByRole("link", { name: "Goal g-073fb2a27c1c" }).getAttribute("href")).toBe("/goals/g-073fb2a27c1c");
  expect(within(loud).getByRole("link", { name: /Open logs/ }).getAttribute("href")).toBe(`/sysadmin/logs?minutes=10080&q=${encodeURIComponent("goal g-073fb2a27c1c reached its cap")}`);
  // Only the rows the planner offers it on carry Dismiss.
  expect(within(loud).getByRole("button", { name: "Dismiss" })).toBeTruthy();
  const setup = within(screen.getByTestId("health-setup")).getByTestId("health-problem");
  expect(within(setup).queryByRole("button", { name: "Dismiss" })).toBeNull();
  // A work problem is listed under the task it names.
  const work = screen.getByTestId("health-work");
  expect(within(work).getByText("Under")).toBeTruthy();
  await waitFor(() => expect(within(work).getAllByRole("link", { name: "Export retry" }).length).toBe(2));
  expect(screen.queryByTestId("health-suggestions-off")).toBeNull();
});

test("a dismissal is picked from the planner's times, sends its reason, and the page reads the list again", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  let reads = 0;
  serve(sent, () => {
    reads += 1;
    return reads > 1 ? { ...LIST, problems: [problem({ state: "dismissed", buttons: ["open_logs"], dismissed: { for: "day", until: NOW, reason: "waits on another team", by: "root@example.com" } })] } : LIST;
  });
  draw();
  const row = (await screen.findAllByTestId("health-problem"))[0];
  fireEvent.click(within(row).getByRole("button", { name: "Dismiss" }));
  const dialog = await screen.findByRole("dialog");
  // The time is picked from the list, with a week chosen first.
  expect((within(dialog).getByLabelText("How long") as HTMLInputElement).value).toBe("For a week");
  fireEvent.click(within(dialog).getByLabelText("How long"));
  fireEvent.click(await screen.findByRole("option", { name: "For a day", hidden: true }));
  fireEvent.change(within(dialog).getByLabelText("Why"), { target: { value: "waits on another team" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Dismiss" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/dismiss", method: "POST", body: { for: "day", reason: "waits on another team" } }]));
  await waitFor(() => expect(screen.getAllByTestId("health-problem")[0].textContent).toContain("Dismissed"));
  expect(screen.getAllByTestId("health-problem")[0].textContent).toMatch(/waits on another team/i);
});

test("a refused dismissal says why in the dialog, and nothing on the page changes", async () => {
  serve([], () => LIST, true);
  draw();
  const row = (await screen.findAllByTestId("health-problem"))[0];
  fireEvent.click(within(row).getByRole("button", { name: "Dismiss" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Dismiss" }));
  expect((await within(dialog).findByTestId("confirm-failed")).textContent).toContain("a dismissal needs a reason");
});

test("dismissal sends the entire group as shown, in the planner's order", async () => {
  const sent: Sent[] = [];
  serve(sent, () => ({ ...LIST, problems: [problem({ freshness: "active", buttons: ["dismiss"], selection })] }));
  draw();
  fireEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
  const dialog = within(await screen.findByRole("dialog"));
  fireEvent.change(dialog.getByLabelText("Why"), { target: { value: "Waiting on a fix" } });
  fireEvent.click(dialog.getByRole("button", { name: "Dismiss" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/dismiss", method: "POST", body: { for: "week", reason: "Waiting on a fix", selection } }]));
});

test("an open dismissal never switches to a new selection on refresh", async () => {
  const sent: Sent[] = [];
  let members = selection;
  serve(sent, () => ({ ...LIST, problems: [problem({ freshness: "active", buttons: ["dismiss"], selection: members })] }));
  draw();
  fireEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
  await screen.findByRole("dialog");
  members = selection.slice(1);
  await act(() => changed({ kinds: ["health"] }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByRole("button", { name: "Dismiss" })).toBeTruthy();
  expect(sent).toEqual([]);
});

test.each([
  ["file_issue", "File issue", "file"],
  ["send", "Send to the self-healing goal", "send"],
  ["undismiss", "Undo dismissal", "undismiss"],
] as const)("%s sends the decision the card shows", async (button, label, path) => {
  const sent: Sent[] = [];
  const single = selection.slice(1);
  serve(sent, () => ({ ...LIST, problems: [problem({ freshness: "active", buttons: [button], selection: single })] }));
  draw();
  fireEvent.click(await screen.findByRole("button", { name: label }));
  await waitFor(() => expect(sent).toEqual([{ url: `/v1/sysadmin/health/sig-a/${path}`, method: "POST", body: { selection: single } }]));
});

// Opens a card's "..." menu and returns its kind items: that menu's own, since another card's may still be closing.
async function kindItems(card: HTMLElement): Promise<HTMLElement[]> {
  const more = within(card).getByRole("button", { name: /^More for the / });
  fireEvent.click(more);
  return waitFor(() => within(document.getElementById(more.getAttribute("aria-controls")!)!).getAllByRole("menuitem"));
}

// Opens a card's menu and picks the kind item with these words.
async function pick(card: HTMLElement, name: string) {
  fireEvent.click((await kindItems(card)).find((one) => one.textContent === name)!);
}

test("a problem's kind is picked from the planner's kinds in its menu, and the page reads the list again", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  let reads = 0;
  serve(sent, () => {
    reads += 1;
    return reads > 1 ? { ...LIST, problems: [LIST.problems[0], { ...LIST.problems[1], kind: "defect", kind_chosen: true }] } : LIST;
  });
  draw();
  const setup = within(await screen.findByTestId("health-setup")).getByTestId("health-problem");
  const items = await kindItems(setup);
  expect(items.map((o) => o.textContent)).toEqual(["Outage", "Setup", "Work", "Defect"]);
  fireEvent.click(items[3]);
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-setup/kind", method: "PUT", body: { kind: "defect" } }]));
  await waitFor(() => expect(screen.queryByTestId("health-setup")).toBeNull());
});

test("picking the rules' own kind pins it, and a chosen kind is given back to the rules", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  serve(sent, () => ({ ...LIST, problems: [LIST.problems[1], { ...LIST.problems[2], kind_chosen: true }] }));
  draw();
  const setup = within(await screen.findByTestId("health-setup")).getByTestId("health-problem");
  // Not chosen: the rules' kind is offered like the others, so picking it sends it.
  const items = await kindItems(setup);
  expect(items.map((o) => o.textContent)).not.toContain("As the rules decide");
  fireEvent.click(items[1]);
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-setup/kind", method: "PUT", body: { kind: "setup" } }]));
  const work = within(screen.getByTestId("health-work")).getByTestId("health-problem");
  await pick(work, "As the rules decide");
  await waitFor(() => expect(sent.at(-1)).toEqual({ url: "/v1/sysadmin/health/sig-work/kind", method: "PUT", body: { kind: null } }));
});

test("the planner offers Change kind explicitly on decision rows and gets the exact selection", async () => {
  const sent: Sent[] = [];
  serve(sent, () => ({ ...LIST, problems: [problem({ freshness: "active", buttons: ["kind"], selection })] }));
  draw();
  await pick(await screen.findByTestId("health-problem"), "Setup");
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/kind", method: "PUT", body: { kind: "setup", selection } }]));
});

test("a dismissal can be undone and older problems can be shown and hidden", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  const dismissed = problem({ state: "dismissed", buttons: ["undismiss", "open_logs"], dismissed: { for: "good", until: null, reason: "not ours", by: "root@example.com" } });
  serve(sent, () => ({ ...LIST, problems: [dismissed], quiet: [problem({ signature: "sig-quiet", kind_chosen: true, state: "seen", buttons: ["open_logs"] })] }));
  draw();
  const row = await screen.findByTestId("health-problem");
  expect(row.textContent).toContain("Dismissed for good");
  fireEvent.click(within(row).getByRole("button", { name: "Undo dismissal" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/undismiss", method: "POST", body: null }]));
  const quiet = screen.getByTestId("health-quiet");
  expect(within(quiet).queryByTestId("health-problem")).toBeNull();
  fireEvent.click(within(quiet).getByRole("button", { name: "Show 1 older problem", expanded: false }));
  expect(within(quiet).getByTestId("health-problem").getAttribute("data-signature")).toBe("sig-quiet");
  fireEvent.click(within(quiet).getByRole("button", { name: "Hide 1 older problem", expanded: true }));
  expect(within(quiet).queryByTestId("health-problem")).toBeNull();
});

test("with suggestions off the page says so and links to where they are turned on; an empty week says so", async () => {
  serve([], () => ({ ...LIST, suggestions: false, problems: [] }));
  draw();
  const off = await screen.findByTestId("health-suggestions-off");
  expect(within(off).getByRole("link", { name: "Turn them on" }).getAttribute("href")).toBe("/config?kind=system_health");
  expect(screen.getByText("No problems in the last week.")).toBeTruthy();
});

test("File issue files a suggested problem, the page reads the list again, and the row links to its issue", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  let reads = 0;
  serve(sent, () => {
    reads += 1;
    const filed = problem({ state: "filed", buttons: ["dismiss", "open_logs"], issue: { ref: "jira:VL-9", url: "https://example.atlassian.net/browse/VL-9", closed_as: "", missing: false, held_by: "" } });
    return { ...LIST, problems: [reads > 1 ? filed : problem({ buttons: ["file_issue", "dismiss", "open_logs"] })] };
  });
  draw();
  const row = await screen.findByTestId("health-problem");
  fireEvent.click(within(row).getByRole("button", { name: "File issue" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/file", method: "POST", body: null }]));
  const link = await within(screen.getByTestId("health-problem")).findByRole("link", { name: "VL-9" });
  expect(link.getAttribute("href")).toBe("https://example.atlassian.net/browse/VL-9");
  expect(screen.getByTestId("health-problem").textContent).toContain("Filed as");
  expect(within(screen.getByTestId("health-problem")).queryByRole("button", { name: "File issue" })).toBeNull();
});

test("a refused filing says why on the page", async () => {
  serve([], () => ({ ...LIST, problems: [problem({ buttons: ["file_issue", "dismiss", "open_logs"] })] }), true);
  draw();
  const row = await screen.findByTestId("health-problem");
  fireEvent.click(within(row).getByRole("button", { name: "File issue" }));
  expect(await screen.findByText(/a dismissal needs a reason/)).toBeTruthy();
});

test("with filing off the page says why and links to the settings that fix it", async () => {
  serve([], () => ({ ...LIST, filing: { mode: "off", off_because: "Muxxy files no issues until an assignee is set." } }));
  draw();
  const off = await screen.findByTestId("health-filing-off");
  // The planner's one sentence, once, and the button is its one remedy.
  expect(off.textContent).toBe("Muxxy files no issues until an assignee is set.Fix the settings");
  expect(within(off).getByRole("link", { name: "Fix the settings" }).getAttribute("href")).toBe("/config?kind=system_health");
});

test("Needs you's File an issue files the problem it names", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  serve(sent, () => LIST);
  const done = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: "", ref: "", action: "file_health_issue", signature: "sig-a" }} planning={false} goalId="" label={null} onDone={done} away />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "File an issue" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/file", method: "POST", body: null }]));
  await waitFor(() => expect(done).toHaveBeenCalled());
});

test("a row says when its issue is gone or closed, and why its last filing failed", async () => {
  const gone = problem({ state: "filed", buttons: ["file_issue", "dismiss", "open_logs"], issue: { ref: "jira:VL-9", url: "", closed_as: "", missing: true, held_by: "" } });
  const failed = problem({ signature: "sig-b", filing_error: "the tracker refused the issue: no such project", buttons: ["file_issue", "dismiss", "open_logs"] });
  serve([], () => ({ ...LIST, problems: [gone, failed] }));
  draw();
  const [first, second] = await screen.findAllByTestId("health-problem");
  expect(first.textContent).toContain("not found in the tracker");
  expect(within(first).getByRole("button", { name: "File issue" })).toBeTruthy();
  expect(second.textContent).toContain("Not filed:");
  expect(second.textContent).toContain("no such project");
});

test("Needs you's File an issue says why when the planner refuses, beside the button", async () => {
  serve([], () => LIST, true);
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: "", ref: "", action: "file_health_issue", signature: "sig-a" }} planning={false} goalId="" label={null} onDone={() => {}} away />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "File an issue" }));
  expect(await screen.findByText(/a dismissal needs a reason/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open Muxxy Health" }).getAttribute("href")).toBe("/sysadmin/health");
});

test("Send to the self-healing goal on a held row gives its issue the label, and a fixing row links its issue's task, or its goal before one", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  const issue = { ref: "jira:VL-9", url: "https://example.atlassian.net/browse/VL-9", closed_as: "", missing: false, held_by: "" };
  const held = "its last fix ended without a merged change, so a sysadmin decides on the next one";
  const filed = problem({ state: "filed", issue, held, buttons: ["send", "dismiss", "open_logs"] });
  const fixing = problem({ signature: "sig-b", state: "fixing", issue, goal_id: "g-1", buttons: ["dismiss", "open_logs"] });
  const tasked = problem({ signature: "sig-c", state: "fixing", issue, goal_id: "g-1", task_id: "t-61885281a206", buttons: ["dismiss", "open_logs"] });
  serve(sent, () => ({ ...LIST, problems: [filed, fixing, tasked] }));
  draw();
  const [first, second, third] = await screen.findAllByTestId("health-problem");
  // No row offers Fix it: System health files, and the goal that watches its label fixes.
  expect(screen.queryByRole("button", { name: /Fix it/ })).toBeNull();
  expect(within(first).getByTestId("health-held").textContent).toBe(
    "Its issue has no label: Its last fix ended without a merged change, so a sysadmin decides on the next one.",
  );
  expect(within(second).queryByRole("button", { name: "Send to the self-healing goal" })).toBeNull();
  expect(within(second).getByRole("link", { name: "Goal g-1" }).getAttribute("href")).toBe("/goals/g-1");
  expect(second.textContent).toContain("Being fixed");
  // Once the goal made the issue's task, the card links the task, and the goal no more.
  expect((await within(third).findByRole("link", { name: "Export retry" })).getAttribute("href")).toBe("/tasks/t-61885281a206");
  expect(within(third).queryByRole("link", { name: "Goal g-1" })).toBeNull();
  fireEvent.click(within(first).getByRole("button", { name: "Send to the self-healing goal" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/send", method: "POST", body: null }]));
  // A goal watches the label, so the page stays where it is.
  expect(screen.getByTestId("where-page").textContent).toBe("/sysadmin/health");
});

test("with no goal watching the label, Send to the self-healing goal opens New goal with the Self-healing system card", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  const issue = { ref: "jira:VL-9", url: "", closed_as: "", missing: false, held_by: "" };
  serve(sent, () => ({ ...LIST, problems: [problem({ state: "filed", issue, held: "a sysadmin dismissed it before, so a sysadmin decides on its fix", buttons: ["send", "dismiss", "open_logs"] })] }), false, "");
  draw();
  const row = await screen.findByTestId("health-problem");
  fireEvent.click(within(row).getByRole("button", { name: "Send to the self-healing goal" }));
  await waitFor(() => expect(screen.getByTestId("where-page").textContent).toBe("/goals/new"));
  expect(screen.getByTestId("where").textContent).toBe("?from=self_healing&step=4");
  expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/send", method: "POST", body: null }]);
});

test("Needs you's Send to the self-healing goal sends the problem it names, and says why when the planner refuses", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  serve(sent, () => LIST);
  const done = vi.fn();
  const { unmount } = render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: "", ref: "", action: "send_to_self_healing", signature: "sig-a" }} planning={false} goalId="" label={null} onDone={done} away />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Send to the self-healing goal" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/send", method: "POST", body: null }]));
  await waitFor(() => expect(done).toHaveBeenCalled());
  unmount();
  serve([], () => LIST, false, "");
  const { unmount: gone } = render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/"]}>
        <NeedButton need={{ what: "", ref: "", action: "send_to_self_healing", signature: "sig-a" }} planning={false} goalId="" label={null} onDone={() => {}} away />
        <Where />
      </MemoryRouter>
    </MantineProvider>,
  );
  // With no goal watching the label, New goal opens with the Self-healing system card picked.
  fireEvent.click(screen.getByRole("button", { name: "Send to the self-healing goal" }));
  await waitFor(() => expect(screen.getByTestId("where-page").textContent).toBe("/goals/new"));
  gone();
  serve([], () => LIST, true);
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: "", ref: "", action: "send_to_self_healing", signature: "sig-a" }} planning={false} goalId="" label={null} onDone={() => {}} away />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Send to the self-healing goal" }));
  expect(await screen.findByText(/a dismissal needs a reason/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open Muxxy Health" }).getAttribute("href")).toBe("/sysadmin/health");
});

test("a row names the goal that holds its issue, and the task or goal whose work ended without a fix", async () => {
  const issue = { ref: "jira:VL-9", url: "", closed_as: "", missing: false, held_by: "g-9" };
  const held = problem({ state: "filed", issue, buttons: ["dismiss", "open_logs"] });
  const free = { ...issue, held_by: "" };
  const ended = problem({ signature: "sig-b", state: "filed", issue: free, buttons: ["dismiss", "open_logs"], goal_ended: { id: "g-1", status: "canceled", at: NOW, says: "ended canceled without a fix." } });
  const unmerged = problem({ signature: "sig-c", state: "filed", issue: free, buttons: ["dismiss", "open_logs"], task_id: "t-61885281a206", goal_ended: { id: "g-2", status: "failed", at: NOW, says: "ended without a merged change." } });
  const dropped = problem({ signature: "sig-d", state: "filed", issue: free, buttons: ["dismiss", "open_logs"], goal_ended: { id: "g-3", status: "dropped", at: NOW, says: "let its issue go without a fix." } });
  serve([], () => ({ ...LIST, problems: [held, ended, unmerged, dropped] }));
  draw();
  const [first, second, third, fourth] = await screen.findAllByTestId("health-problem");
  expect(within(first).getByRole("link", { name: "goal g-9" }).getAttribute("href")).toBe("/goals/g-9");
  expect(first.textContent).toContain("goal g-9, which works on it.");
  expect(within(first).queryByRole("button", { name: "Send to the self-healing goal" })).toBeNull();
  expect(second.textContent).toContain("ended canceled without a fix");
  expect(within(second).getByRole("link", { name: "Goal g-1" }).getAttribute("href")).toBe("/goals/g-1");
  // Its issue's task ended with no merged change: the card names the task, not the goal.
  expect((await within(third).findByRole("link", { name: "Export retry" })).getAttribute("href")).toBe("/tasks/t-61885281a206");
  expect(third.textContent).toContain("ended without a merged change");
  expect(within(third).queryByRole("link", { name: "Goal g-2" })).toBeNull();
  expect(fourth.textContent).toContain("let its issue go without a fix");
  expect(within(fourth).getByRole("link", { name: "Goal g-3" }).getAttribute("href")).toBe("/goals/g-3");
});

test("a card says why its check found no fault, or could not tell, with links to the code it cites, and why a plan left its issue out", async () => {
  const cleared = problem({ summary: "The edge reports that reads of /v1/overview ran slow.", check: { verdict: "not_a_bug", reports: "The edge reports that reads of /v1/overview ran slow.", reason: "The fallback worked as meant.", cites: ["src/meta_harness/edge/slow.py:57", "src/meta_harness/edge/app.py"], at: NOW } });
  const unsure = problem({ signature: "sig-b", check: { verdict: "unsure", reports: "", reason: "The code shows neither.", cites: [], at: NOW } });
  const bug = problem({ signature: "sig-c", check: { verdict: "bug", reports: "", reason: "It fails.", cites: [], at: NOW }, left_out: { reason: "No change to the code fixes it.", goal_id: "g-7", at: NOW } });
  serve([], () => ({ ...LIST, problems: [cleared, unsure, bug] }));
  draw();
  const [first, second, third] = await screen.findAllByTestId("health-problem");
  expect(within(first).getByTestId("health-check").textContent).toContain("Muxxy checked its code and found no fault: The fallback worked as meant.");
  expect(within(first).getByRole("link", { name: "src/meta_harness/edge/slow.py:57" }).getAttribute("href")).toBe("https://github.com/o/muxxy/blob/abc1234/src/meta_harness/edge/slow.py#L57");
  expect(within(first).getByRole("link", { name: "src/meta_harness/edge/app.py" }).getAttribute("href")).toBe("https://github.com/o/muxxy/blob/abc1234/src/meta_harness/edge/app.py");
  expect(within(second).getByTestId("health-check").textContent).toBe("Muxxy checked its code and could not tell whether it is a fault: The code shows neither.");
  // A bug's check is its issue: the card says nothing more of it, and says why a plan left its issue out.
  expect(within(third).queryByTestId("health-check")).toBeNull();
  expect(within(third).getByTestId("health-left-out").textContent).toBe("Goal g-7 left its issue out: No change to the code fixes it.");
  expect(within(third).getByRole("link", { name: "Goal g-7" }).getAttribute("href")).toBe("/goals/g-7");
});

test("a merged fix shows its deploy wait, then its verification, and one filed again says why", async () => {
  const fix = { sha: "m".repeat(40), pr_url: "https://github.com/o/muxxy/pull/7", merged_at: NOW, deploy_check: "Deploy", deployed_at: null, deploy_note: "waits for Deploy to pass on a commit that holds the merge", assumed: false, verified_at: null };
  const rows = [
    problem({ state: "fix_merged", goal_id: "g-1", task_id: "t-61885281a206", fix }),
    problem({ signature: "sig-v", state: "verified", goal_ended: { id: "g-2", status: "met", at: NOW, says: "" }, fix: { ...fix, deployed_at: NOW, deploy_note: "", verified_at: NOW }, fix_error: "a person closed VL-9 as won't do, so it was left as it is" }),
    problem({ signature: "sig-r", state: "filed", held: "it came back after a fix was deployed, so a sysadmin decides on the next fix", buttons: ["send", "dismiss", "open_logs"], goal_ended: { id: "g-3", status: "met", at: NOW, says: "merged a fix that did not hold." }, regressed: { count: 1, at: NOW, seen: 5 }, refiled: "regressed" }),
    problem({ signature: "sig-c", state: "filed", held: "it came back after a fix was deployed, so a sysadmin decides on the next fix", buttons: ["send", "dismiss", "open_logs"], goal_ended: { id: "g-4", status: "canceled", at: NOW, says: "ended canceled without a fix." }, regressed: { count: 1, at: null, seen: 0 } }),
  ];
  serve([], () => ({ ...LIST, problems: rows }));
  draw();
  await screen.findAllByTestId("health-fix");
  const [merged, verified, back, canceled] = screen.getAllByTestId("health-problem");
  expect(merged.textContent).toContain("Fix merged");
  expect(merged.textContent).toContain("Waits for its deploy");
  expect(merged.textContent).toContain("Waits for Deploy to pass on a commit that holds the merge");
  // The fix names the task that merged it.
  expect((await within(merged).findByRole("link", { name: "Export retry" })).getAttribute("href")).toBe("/tasks/t-61885281a206");
  expect(within(merged).queryByRole("link", { name: /goal g-1/i })).toBeNull();
  expect(within(merged).getByRole("link", { name: "Fix" }).getAttribute("href")).toBe(fix.pr_url);
  expect(verified.textContent).toContain("Fix verified");
  expect(verified.textContent).toContain("when Deploy passed");
  expect(verified.textContent).toContain("closed VL-9 as won't do");
  expect(back.textContent).toContain("Came back 5 times after its fix was deployed");
  expect(back.textContent).toContain("merged a fix that did not hold");
  expect(within(back).queryByTestId("health-fix")).toBeNull();
  expect(within(back).getByRole("button", { name: "Send to the self-healing goal" })).toBeTruthy();
  expect(canceled.textContent).toContain("ended canceled without a fix");
});

test("a filed row with the label says nothing of a hold and offers no send", async () => {
  serve([], () => ({ ...LIST, problems: [problem({ state: "filed", buttons: ["dismiss", "open_logs"] })] }));
  draw();
  const row = (await screen.findAllByTestId("health-problem"))[0];
  expect(within(row).queryByTestId("health-held")).toBeNull();
  expect(within(row).queryByRole("button", { name: "Send to the self-healing goal" })).toBeNull();
});

test("a card's top line says its priority, kind and state, its counts and dates fit one line, and a long message folds", async () => {
  const long = "x".repeat(200);
  const first = "2026-11-29T16:04:00Z";
  serve([], () => ({ ...LIST, problems: [problem({ message: long, first_seen: first, kind_chosen: true })] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  expect(card.textContent).toContain("High priority");
  expect(card.textContent).toContain("Defect, chosen");
  expect(card.textContent).toContain("planner · error");
  expect(within(card).getByRole("button", { name: "More for the planner problem" })).toBeTruthy();
  const seen = within(card).getByTestId("health-seen");
  // Dates are drawn as the reader's clock shows them, so the expected words come from the same call.
  expect(seen.textContent).toBe(`43 in the last week · 43 in the last day · 2 in the last hour · first seen ${timeOrDay(first)} · last seen ${timeOrDay(NOW)}`);
  expect(within(seen).getByText(timeOrDay(first)).getAttribute("title")).toContain("2026");
  fireEvent.click(within(card).getByRole("button", { name: "Show all" }));
  expect(within(card).getByRole("button", { name: "Show less" })).toBeTruthy();
});

test("a card with a summary keeps the log line behind Technical details; one with none shows the log line", async () => {
  const summary = "Goal updates stop once a goal hits its cap. A sysadmin can file an issue.";
  const next = "A sysadmin can file an issue for it here, so a fix can start.";
  serve([], () => ({ ...LIST, problems: [problem({ summary, next_step: next }), problem({ signature: "sig-b" })] }));
  draw();
  const [said, plain] = await screen.findAllByTestId("health-problem");
  const shown = within(said).getByTestId("health-summary");
  expect(shown.textContent).toBe(summary + next);
  expect(within(said).getByTestId("health-next-step").textContent).toBe(next);
  // Until asked for, the card says only the plain summary.
  expect(within(said).queryByText(/reached its cap/)).toBeNull();
  fireEvent.click(within(said).getByRole("button", { name: "Technical details" }));
  const message = within(said).getByText(/reached its cap/);
  expect(within(said).getByRole("button", { name: "Hide technical details" })).toBeTruthy();
  // The summary stands before the log line.
  expect(shown.compareDocumentPosition(message) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(message.getAttribute("style") ?? "").toContain("dimmed");
  expect(within(plain).queryByTestId("health-summary")).toBeNull();
  expect(within(plain).queryByTestId("health-detail-toggle")).toBeNull();
  expect(within(plain).getByText(/reached its cap/).getAttribute("style") ?? "").not.toContain("dimmed");
});

test("while summaries wait the page says why, with a button to the settings that lift it", async () => {
  const why = "System health spent $9.99 of its $10.00 monthly_budget this month. Raise monthly_budget under Configuration, System health";
  serve([], () => ({ ...LIST, summaries_wait: { why, config: "system_health" } }));
  draw();
  const line = await screen.findByTestId("health-summaries-wait");
  expect(line.textContent).toContain("Summaries wait: System health spent $9.99");
  expect(within(line).getByRole("link", { name: "Open the settings" }).getAttribute("href")).toBe("/config?kind=system_health");
});

test("a short message has no Show all", async () => {
  serve([], () => ({ ...LIST, problems: [problem({})] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  expect(within(card).queryByRole("button", { name: "Show all" })).toBeNull();
});

test("a dismissed card keeps its issue and goal links, and its Undo dismissal is plain to press", async () => {
  const until = "2026-12-05T10:00:00Z";
  const issue = { ref: "jira:VL-9", url: "https://example.atlassian.net/browse/VL-9", closed_as: "done", missing: false, held_by: "" };
  const dismissed = problem({ state: "dismissed", issue, goal_id: "g-1", buttons: ["undismiss", "open_logs"], dismissed: { for: "day", until, reason: "waits on another team", by: "root@example.com" } });
  serve([], () => ({ ...LIST, problems: [dismissed] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  expect(card.textContent).toContain(`Dismissed until ${timeOrDay(until)}`);
  expect(within(card).getByText(`Dismissed until ${timeOrDay(until)}`).closest("[title]")?.getAttribute("title")).toContain("2026");
  expect(within(card).getByRole("link", { name: "VL-9" })).toBeTruthy();
  expect(card.textContent).toContain("closed");
  expect(within(card).getByRole("link", { name: "Goal g-1" })).toBeTruthy();
  expect(card.getAttribute("style") ?? "").not.toContain("opacity");
  expect((within(card).getByRole("button", { name: "Undo dismissal" }) as HTMLButtonElement).disabled).toBe(false);
});

test("a refused press says why on its own card, beside its buttons", async () => {
  serve([], () => ({ ...LIST, problems: [problem({ buttons: ["file_issue", "dismiss", "open_logs"] }), problem({ signature: "sig-b" })] }), true);
  draw();
  const [first, second] = await screen.findAllByTestId("health-problem");
  fireEvent.click(within(first).getByRole("button", { name: "File issue" }));
  const failed = await within(first).findByTestId("action-failed");
  expect(failed.textContent).toContain("a dismissal needs a reason");
  expect(failed.textContent).toContain("Nothing changed.");
  expect(within(second).queryByTestId("action-failed")).toBeNull();
});

test("with no problem this week the page says so, and not while quiet ones are listed", async () => {
  serve([], () => ({ ...LIST, problems: [], quiet: [problem({ signature: "sig-quiet", kind_chosen: true, state: "seen", buttons: ["open_logs"] })] }));
  draw();
  await screen.findByTestId("health-quiet");
  expect(screen.queryByText("No problems in the last week.")).toBeNull();
});

test("a card names its first three tasks and goals, and the rest one press away", async () => {
  const goals = ["g-1", "g-2", "g-3", "g-4", "g-5"];
  serve([], () => ({ ...LIST, problems: [problem({ goals })] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  expect(within(card).getAllByRole("link", { name: /^Goal g-/ }).length).toBe(3);
  fireEvent.click(within(card).getByRole("button", { name: "+2 more" }));
  expect(within(card).getAllByRole("link", { name: /^Goal g-/ }).length).toBe(5);
});

test("cards stand in the planner's order, and each heading counts its cards", async () => {
  const dismissed = problem({ signature: "sig-d", state: "dismissed", buttons: ["undismiss"], dismissed: { for: "day", until: NOW, reason: "later", by: "root@example.com" } });
  serve([], () => ({ ...LIST, problems: [problem({ signature: "sig-b" }), dismissed] }));
  draw();
  await screen.findByTestId("health-defect");
  expect(screen.getAllByTestId("health-problem").map((c) => c.getAttribute("data-signature"))).toEqual(["sig-b", "sig-d"]);
  expect(screen.getByRole("heading", { name: "Defects 2" })).toBeTruthy();
});

// Four problems for the search and the filters: one the planner says needs attention, a setup and a work one
// that do not, and a dismissed defect.
const MIXED: HealthList = {
  ...LIST,
  titles: { "t-61885281a206": "Export retry" },
  problems: [
    problem({ signature: "sig-a", attention: true }),
    problem({ signature: "sig-setup", kind: "setup", priority: "normal", state: "seen", service: "run service", logger: "meta_harness.run_service", path: "src/meta_harness/run_service/app.py", message: "the GitHub App lacks a permission", goals: [], buttons: ["open_logs"], counts: { hour: 0, day: 1, week: 1 }, last_seen: "2026-12-04T08:00:00Z" }),
    problem({ signature: "sig-work", kind: "work", priority: "normal", state: "seen", message: "Task t-61885281a206 is review_unresolved (was running).", tasks: ["t-61885281a206"], goals: [], under: "t-61885281a206", buttons: ["open_logs"], counts: { hour: 0, day: 0, week: 50 }, last_seen: "2026-12-01T08:00:00Z" }),
    problem({ signature: "sig-d", state: "dismissed", priority: "normal", goals: [], buttons: ["undismiss", "open_logs"], counts: { hour: 0, day: 0, week: 90 }, last_seen: "2026-12-02T08:00:00Z", dismissed: { for: "day", until: NOW, reason: "later", by: "root@example.com" } }),
  ],
};

const signatures = () => screen.queryAllByTestId("health-problem").map((c) => c.getAttribute("data-signature"));
const where = () => new URLSearchParams(screen.getByTestId("where").textContent ?? "");

test("the page opens on what the planner says needs attention, and each view says how many it holds", async () => {
  serve([], () => MIXED);
  draw("/sysadmin/health");
  await screen.findByTestId("health-defect");
  expect(signatures()).toEqual(["sig-a"]);
  expect(screen.getByRole("heading", { name: "Defects 1" })).toBeTruthy();
  for (const name of ["Needs attention 1", "All open 3", "Dismissed 1", "All 4"]) expect(screen.getByRole("radio", { name })).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: "All open 3" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-a", "sig-setup", "sig-work"]));
  expect(where().get("view")).toBe("open");
  fireEvent.click(screen.getByRole("radio", { name: "Dismissed 1" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-d"]));
  // Not the default, so the filters can be cleared.
  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-a"]));
  expect(screen.getByTestId("where").textContent).toBe("");
  expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
});

test("Expired keeps the search and history, and All open and High leave expired problems out", async () => {
  const expired = problem({ signature: "sig-expired", applies: false });
  const sent: { url: string; method: string; body: unknown }[] = [];
  serve(sent, () => ({ ...MIXED, problems: [...MIXED.problems, expired] }));
  draw("/sysadmin/health?view=open&q=cap");
  await screen.findByTestId("health-defect");
  expect(signatures()).toEqual(["sig-a"]);
  expect(screen.getByRole("radio", { name: "All open 1" })).toBeTruthy();
  expect(screen.getByRole("radio", { name: "Dismissed 1" })).toBeTruthy();
  expect(screen.getByRole("radio", { name: "All 3" })).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: "Expired 1" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-expired"]));
  expect(where().get("view")).toBe("expired");
  expect(where().get("q")).toBe("cap");
  expect(screen.getByRole("radio", { name: "High 0" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-a"]));
  expect(where().get("view")).toBe("open");
  expect(sent).toEqual([]);
  expect(shown([expired], { ...DEFAULTS, view: "all", priority: "high" }, {})).toEqual([]);
});

test("an expired problem alone leaves nothing open without claiming it was dismissed", async () => {
  serve([], () => ({ ...LIST, problems: [problem({ applies: false })] }));
  draw("/sysadmin/health");
  const calm = await screen.findByTestId("health-calm");
  expect(calm.textContent).toBe("Nothing needs attention.");
  expect(screen.getByRole("radio", { name: "All open 0" })).toBeTruthy();
  expect(screen.getByRole("radio", { name: "Expired 1" })).toBeTruthy();
});

test("Unknown and Watching stay open without an active priority, while Expired keeps the planner's reason", async () => {
  const idle = { applies: false, priority: null, buttons: [], peak_priority: "high" };
  serve([], () => ({ ...LIST, problems: [
    problem({ ...idle, signature: "lost", freshness: "unknown", freshness_reason: "Reports stopped.", last_known: { status: "active", priority: "normal", end: NOW } }),
    problem({ ...idle, signature: "watch", freshness: "watching" }),
    problem({ ...idle, signature: "old", freshness: "expired", freshness_reason: "The latest checks passed." }),
    problem({ signature: "block", freshness: "active", priority: "critical", pattern: true, buttons: [], selection }),
  ] }));
  draw("/sysadmin/health");
  expect((await screen.findByTestId("health-calm")).textContent).not.toContain("Nothing needs attention");
  fireEvent.click(screen.getByRole("radio", { name: "All open 3" }));
  expect(signatures()).toEqual(["lost", "watch", "block"]);
  const [lost, watch, block] = screen.getAllByTestId("health-problem");
  expect(lost.textContent).toContain("Unknown");
  expect(lost.textContent).toContain("Reports stopped.");
  expect(lost.textContent).toContain("Last known status: active (normal priority)");
  expect(lost.textContent).toContain("Peak priority: high");
  expect(lost.textContent).not.toContain("No longer applies");
  expect(watch.textContent).toContain("Watching");
  expect(block.textContent).toContain("Critical priority");
  expect(block.textContent).not.toContain("Press File issue");
  expect(within(block).queryByRole("button", { name: /More for/ })).toBeNull();
  expect(screen.getByRole("radio", { name: "High 1" })).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: "Expired 1" }));
  expect(signatures()).toEqual(["old"]);
  expect(screen.getByText("The latest checks passed.")).toBeTruthy();
  expect(screen.getByText("Peak priority: high")).toBeTruthy();
});

test("the list is read again on a health change, never on a timer, and replaces old actions and attention", async () => {
  fakeTime();
  let reads = 0;
  let row = problem({ freshness: "active", attention: true, selection });
  serve([], () => {
    reads += 1;
    return { ...LIST, problems: [row] };
  });
  act(() => streamIs(true));
  draw();
  await pass(10);
  expect(screen.getByRole("button", { name: "Dismiss" })).toBeTruthy();
  row = problem({ freshness: "unknown", freshness_reason: "The last check is overdue.", applies: false, buttons: [], selection });
  await pass(60 * 60_000);
  expect(reads).toBe(1);
  expect(screen.getByRole("button", { name: "Dismiss" })).toBeTruthy();
  await act(() => changed({ kinds: ["health"] }));
  expect(reads).toBe(2);
  expect(screen.getByText("Unknown")).toBeTruthy();
  expect(screen.getByRole("radio", { name: "Needs attention 0" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
  expect(screen.queryByText("High priority")).toBeNull();
});

test("a failed refresh labels the last list as out of date, not an all-clear", async () => {
  serve([], () => LIST);
  draw("/sysadmin/health");
  await screen.findByTestId("health-calm");
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ detail: "The read failed." }), { status: 409 })));
  await act(() => changed({ kinds: ["health"] }));
  expect(screen.getByText("The list may be out of date.")).toBeTruthy();
  expect(screen.queryByTestId("health-calm")).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: "All open 3" }));
  expect(signatures()).toEqual(["sig-a", "sig-setup", "sig-work"]);
  expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
});

test("with every problem dismissed the page says so, and offers no empty view", async () => {
  serve([], () => ({ ...MIXED, problems: [MIXED.problems[3]] }));
  draw("/sysadmin/health");
  const calm = await screen.findByTestId("health-calm");
  expect(calm.textContent).toBe("Nothing needs attention, and every problem this week is dismissed.");
  expect(within(calm).queryByRole("button")).toBeNull();
});

test("the off banner draws the planner's sentence whole, however many settings it names", async () => {
  const off_because = "Muxxy files no issues until an assignee is set and 2 settings are fixed: repo, autonomy.";
  serve([], () => ({ ...LIST, filing: { mode: "off", off_because } }));
  draw();
  const off = await screen.findByTestId("health-filing-off");
  expect(off.textContent).toBe(`${off_because}Fix the settings`);
});

test("the search and filters narrow the quiet problems too", async () => {
  const quiet = [
    problem({ signature: "sig-q1", kind_chosen: true, state: "seen", message: "the export timed out", buttons: ["open_logs"] }),
    problem({ signature: "sig-q2", kind_chosen: true, state: "seen", message: "a webhook was late", buttons: ["open_logs"] }),
  ];
  serve([], () => ({ ...MIXED, quiet }));
  draw();
  const fold = await screen.findByTestId("health-quiet");
  expect(within(fold).getByRole("button", { name: "Show 2 older problems" })).toBeTruthy();
  fireEvent.change(screen.getByRole("textbox", { name: "Search problems" }), { target: { value: "webhook" } });
  fireEvent.click(await within(fold).findByRole("button", { name: "Show 1 older problem" }));
  expect(signatures()).toEqual(["sig-q2"]);
});

test("older expired decisions count in Expired and stay folded outside All open", async () => {
  const old = problem({ signature: "old", freshness: "expired", freshness_reason: "No further traffic.", buttons: [] });
  serve([], () => ({ ...LIST, quiet: [old] }));
  draw("/sysadmin/health?view=open");
  await screen.findByRole("radio", { name: "All open 3" });
  expect(screen.queryByTestId("health-quiet")).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: "Expired 1" }));
  expect(screen.queryByTestId("health-no-match")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show 1 older problem" }));
  expect(signatures()).toEqual(["old"]);
  expect(screen.getByText("No further traffic.")).toBeTruthy();
});

test("a view is a step Back undoes, the search's first keystroke another, and its typing no more", async () => {
  serve([], () => MIXED);
  draw("/sysadmin/health");
  await screen.findByTestId("health-defect");
  fireEvent.click(screen.getByRole("radio", { name: "All open 3" }));
  await waitFor(() => expect(where().get("view")).toBe("open"));
  const box = screen.getByRole("textbox", { name: "Search problems" });
  fireEvent.change(box, { target: { value: "lac" } });
  await waitFor(() => expect(where().get("q")).toBe("lac"));
  fireEvent.change(box, { target: { value: "lacks" } });
  await waitFor(() => expect(where().get("q")).toBe("lacks"));
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  await waitFor(() => expect(where().get("q")).toBeNull());
  expect(where().get("view")).toBe("open");
  expect((box as HTMLInputElement).value).toBe("");
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  await waitFor(() => expect(where().get("view")).toBeNull());
});

test("clearing the filters drops what was typed and not yet searched", async () => {
  serve([], () => MIXED);
  draw("/sysadmin/health?view=all");
  await screen.findByTestId("health-defect");
  fireEvent.change(screen.getByRole("textbox", { name: "Search problems" }), { target: { value: "webhook" } });
  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
  await new Promise((done) => setTimeout(done, 400));
  expect(screen.getByTestId("where").textContent).toBe("");
  expect((screen.getByRole("textbox", { name: "Search problems" }) as HTMLInputElement).value).toBe("");
  expect(signatures()).toEqual(["sig-a"]);
});

test("with nothing that needs attention the page says so, and All open is one press away with its count", async () => {
  serve([], () => ({ ...MIXED, problems: MIXED.problems.map((p) => ({ ...p, attention: false })) }));
  draw("/sysadmin/health");
  const calm = await screen.findByTestId("health-calm");
  expect(calm.textContent).toContain("Nothing needs attention.");
  fireEvent.click(within(calm).getByRole("button", { name: "All open 3" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-a", "sig-setup", "sig-work"]));
});

test("the search finds a problem by its message, service, path, signature, and the ids and titles it names", async () => {
  serve([], () => MIXED);
  draw();
  await screen.findByTestId("health-defect");
  const box = screen.getByRole("textbox", { name: "Search problems" });
  const search = async (q: string, found: string[]) => {
    fireEvent.change(box, { target: { value: q } });
    await waitFor(() => expect(signatures()).toEqual(found));
  };
  await search("review_unresolved", ["sig-work"]);
  expect(where().get("q")).toBe("review_unresolved");
  await search("export retry", ["sig-work"]);
  await search("t-61885281a206", ["sig-work"]);
  await search("run service", ["sig-setup"]);
  await search("run_service/app.py", ["sig-setup"]);
  await search("sig-d", ["sig-d"]);
  await search("g-073fb2a27c1c", ["sig-a", "sig-d"]);
  // The counts follow the search.
  expect(screen.getByRole("radio", { name: "All 2" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-a", "sig-d", "sig-setup", "sig-work"]));
  expect(where().get("q")).toBeNull();
});

test("each filter narrows the list and counts what it would show", async () => {
  serve([], () => MIXED);
  draw();
  await screen.findByTestId("health-defect");
  fireEvent.click(screen.getByRole("checkbox", { name: "Setup 1" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-setup"]));
  expect(where().get("kind")).toBe("setup");
  fireEvent.click(screen.getByRole("checkbox", { name: "Work 1" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-setup", "sig-work"]));
  expect(where().get("kind")).toBe("setup,work");
  // Clearing goes back to Needs attention.
  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-a"]));
  fireEvent.click(screen.getByRole("radio", { name: "All 4" }));
  await waitFor(() => expect(signatures()).toHaveLength(4));

  fireEvent.click(screen.getByRole("radio", { name: "High 1" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-a"]));
  fireEvent.click(screen.getByRole("radio", { name: /^Any priority/ }));

  // The service is picked from those the problems name.
  fireEvent.click(screen.getByLabelText("Service", { selector: "input" }));
  const options = within(await screen.findByRole("listbox", { name: "Service", hidden: true })).getAllByRole("option", { hidden: true });
  expect(options.map((o) => o.textContent)).toEqual(["planner 3", "run service 1"]);
  fireEvent.click(options[1]);
  await waitFor(() => expect(signatures()).toEqual(["sig-setup"]));
  expect(where().get("service")).toBe("run service");
  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
  await waitFor(() => expect(where().get("service")).toBeNull());
  fireEvent.click(screen.getByRole("radio", { name: "All 4" }));

  await waitFor(() => expect(screen.getByRole("radio", { name: "Last hour 1" })).toBeTruthy());
  fireEvent.click(screen.getByRole("radio", { name: "Last hour 1" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-a"]));
  fireEvent.click(screen.getByRole("radio", { name: "Last day 2" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-a", "sig-setup"]));
  expect(where().get("seen")).toBe("day");
});

test("the sort orders each section by the planner, the newest, or the most frequent", async () => {
  serve([], () => MIXED);
  draw();
  const defects = await screen.findByTestId("health-defect");
  const order = () => within(screen.getByTestId("health-defect")).getAllByTestId("health-problem").map((c) => c.getAttribute("data-signature"));
  expect(defects).toBeTruthy();
  expect(order()).toEqual(["sig-a", "sig-d"]);
  fireEvent.click(screen.getByLabelText("Sort problems", { selector: "input" }));
  fireEvent.click(await screen.findByRole("option", { name: "Most frequent", hidden: true }));
  await waitFor(() => expect(order()).toEqual(["sig-d", "sig-a"]));
  expect(where().get("sort")).toBe("frequent");
  fireEvent.click(screen.getByLabelText("Sort problems", { selector: "input" }));
  fireEvent.click(await screen.findByRole("option", { name: "Most recent", hidden: true }));
  await waitFor(() => expect(order()).toEqual(["sig-a", "sig-d"]));
});

test("an address opens the page with its search and filters, and one that matches nothing offers to clear them", async () => {
  serve([], () => MIXED);
  draw("/sysadmin/health?q=lacks&view=open&kind=setup&service=run%20service&seen=day&sort=recent");
  await screen.findByTestId("health-setup");
  expect(signatures()).toEqual(["sig-setup"]);
  expect((screen.getByRole("textbox", { name: "Search problems" }) as HTMLInputElement).value).toBe("lacks");
  expect((screen.getByLabelText("Service", { selector: "input" }) as HTMLInputElement).value).toBe("run service 1");
  expect((screen.getByLabelText("Sort problems", { selector: "input" }) as HTMLInputElement).value).toBe("Most recent");
  expect(screen.getByRole("checkbox", { name: "Setup 1" })).toHaveProperty("checked", true);
  expect(where().get("seen")).toBe("day");
  cleanup();

  draw("/sysadmin/health?view=all&q=nothing-names-this");
  const none = await screen.findByTestId("health-no-match");
  expect(none.textContent).toContain("No problems match.");
  expect(screen.getByRole("heading", { level: 1, name: "Muxxy Health" })).toBeTruthy();
  fireEvent.click(within(none).getByRole("button", { name: "Clear filters" }));
  await waitFor(() => expect(signatures()).toEqual(["sig-a"]));
  expect((screen.getByRole("textbox", { name: "Search problems" }) as HTMLInputElement).value).toBe("");
});

test("a card shows the message as it was logged, with the ids it names and no cut", async () => {
  serve([], () => MIXED);
  draw();
  const work = within(await screen.findByTestId("health-work")).getByTestId("health-problem");
  expect(work.textContent).toContain("Task t-61885281a206 is review_unresolved (was running).");
  expect(work.textContent).not.toContain("…");
});

test("reconnecting refreshes attention for the same sightings and keeps File issue on a normal suggestion", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  const suggestion = problem({
    priority: "normal", buttons: ["file_issue", "dismiss", "open_logs"],
    check: { verdict: "unsure", reports: "", reason: "The code shows neither.", cites: [], at: NOW },
  });
  let attention = true;
  serve(sent, () => ({ ...LIST, problems: [{ ...suggestion, attention }] }));
  act(() => streamIs(true));
  draw("/sysadmin/health");
  await screen.findByRole("radio", { name: "Needs attention 1" });
  act(() => streamIs(false));
  attention = false;
  act(() => streamIs(true));
  await screen.findByRole("radio", { name: "Needs attention 0" });
  expect(signatures()).toEqual([]);
  fireEvent.click(screen.getByRole("radio", { name: "All open 1" }));
  const row = await screen.findByTestId("health-problem");
  expect(sent).toEqual([]);
  expect(within(row).queryByRole("button", { name: /Fix it|fix it/ })).toBeNull();
  fireEvent.click(within(row).getByRole("button", { name: "File issue" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/file", method: "POST", body: null }]));
});

test("with the page's banner saying filing is off, no card offers a button that files or sends", async () => {
  serve([], () => ({
    ...LIST,
    filing: { mode: "off", off_because: "Muxxy files no issues until an assignee is set." },
    problems: [problem({ state: "filed", held: "a sysadmin dismissed it before, so a sysadmin decides on its fix", buttons: ["dismiss", "open_logs"] })],
  }));
  draw();
  const row = await screen.findByTestId("health-problem");
  expect(await screen.findByTestId("health-filing-off")).toBeTruthy();
  expect(within(row).queryByRole("button", { name: "Send to the self-healing goal" })).toBeNull();
  expect(within(row).queryByRole("button", { name: "File issue" })).toBeNull();
});

test("a pattern across tasks is filed for a person and offers no fix", async () => {
  serve([], () => ({ ...LIST, problems: [problem({ pattern: true, buttons: ["file_issue", "dismiss", "open_logs"], recommended: "file_issue", standing: "Suggested for an issue" })] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  expect(within(card).getByTestId("health-pattern").textContent).toBe("Many tasks ended this way, so it needs a person to fix it. Press File issue to file an issue for them.");
  expect(within(card).getByText("Suggested for an issue")).toBeTruthy();
  expect(within(card).getByRole("button", { name: "File issue" }).getAttribute("data-variant")).toBe("filled");
  expect(within(card).queryByRole("button", { name: /Fix it|fix it/ })).toBeNull();
});

test("the badge agrees with the filled button: Fix first, Watching", async () => {
  serve([], () => ({ ...LIST, problems: [
    problem({ signature: "sig-a", buttons: ["file_issue", "dismiss"], recommended: "file_issue", standing: "Fix first" }),
    problem({ signature: "sig-b", buttons: ["file_issue", "dismiss"], recommended: "dismiss", standing: "Watching" }),
  ] }));
  draw();
  const [first, second] = await screen.findAllByTestId("health-problem");
  expect(within(first).getByText("Fix first")).toBeTruthy();
  expect(within(second).getByText("Watching")).toBeTruthy();
  expect(within(first).queryByText("Suggested for a fix")).toBeNull();
  for (const card of [first, second]) {
    const names = within(card).getAllByRole("button").map((b) => b.textContent).filter((t) => t && t !== "Show all");
    expect(names.slice(0, 2)).toEqual(["File issue", "Dismiss"]);
  }
});

test("Watching without a recommendation leaves both actions available and neither highlighted", async () => {
  serve([], () => ({ ...LIST, problems: [problem({
    buttons: ["file_issue", "dismiss"], recommended: "", standing: "Watching",
  })] }));
  draw();
  const card = within(await screen.findByTestId("health-problem"));
  expect(card.getByText("Watching")).toBeTruthy();
  expect(card.getByRole("button", { name: "File issue" }).getAttribute("data-variant")).toBe("default");
  expect(card.getByRole("button", { name: "Dismiss" }).getAttribute("data-variant")).toBe("default");
});

test("a card draws its week as a graph, with the fix marked and one word on its course", async () => {
  const points = [...Array(16).fill(10), ...Array(12).fill(0)];
  serve([], () => ({ ...LIST, problems: [problem({ trend: { points, fix_at: 16, word: "Falling since the fix", tone: "good", rates: "40 per day before, none since" } })] }));
  draw();
  const graph = await screen.findByTestId("health-trend");
  expect(within(graph).getByTestId("health-trend-fix")).toBeTruthy();
  expect(within(graph).getByTestId("health-trend-says").textContent).toBe("Falling since the fix 40 per day before, none since");
  expect(within(graph).getByText("7 days ago")).toBeTruthy();
});

test("a card's buttons come in the planner's order, the recommended one filled, with why and no amount", async () => {
  const ranked = problem({ state: "filed", buttons: ["send", "dismiss", "open_logs"], recommended: "dismiss", why_first: "It has not happened in the last day." });
  serve([], () => ({ ...LIST, problems: [ranked] }));
  draw();
  const why = await screen.findByTestId("health-why-first");
  expect(why.textContent).toBe("It has not happened in the last day.");
  const card = why.closest("[data-testid='health-problem']") as HTMLElement;
  const names = within(card).getAllByRole("button").map((b) => b.textContent).filter((t) => t && t !== "Show all");
  expect(names.slice(0, 2)).toEqual(["Send to the self-healing goal", "Dismiss"]);
  expect(within(card).getByRole("button", { name: "Dismiss" }).getAttribute("data-variant")).toBe("filled");
  expect(within(card).getByRole("button", { name: "Send to the self-healing goal" }).getAttribute("data-variant")).toBe("default");
  // Reading the logs is no move: it is a link with the technical details, never a button beside the moves.
  expect(within(card).queryByRole("button", { name: "Open logs" })).toBeNull();
});

test("a setup card draws one button to where it is fixed: a settings page, or a page outside Muxxy", async () => {
  const setup: Partial<HealthProblem> = { kind: "setup", priority: "normal", state: "seen", buttons: ["open_fix", "dismiss", "open_logs"], recommended: "open_fix", why_first: "" };
  serve([], () => ({ ...LIST, problems: [
    problem({ ...setup, signature: "sig-in", fix_at: "config:system_health", open_fix: { label: "Open the settings", to: "/config?kind=system_health" } }),
    problem({ ...setup, signature: "sig-out", fix_at: "https://console.cloud.google.com/billing/export", open_fix: { label: "Open the page", href: "https://console.cloud.google.com/billing/export" } }),
  ] }));
  draw();
  const cards = await screen.findAllByTestId("health-problem");
  const inside = within(cards[0]).getByRole("link", { name: "Open the settings" });
  expect(inside.getAttribute("href")).toBe("/config?kind=system_health");
  expect(inside.getAttribute("data-variant")).toBe("filled");
  const outside = within(cards[1]).getByRole("link", { name: "Open the page" });
  expect(outside.getAttribute("href")).toBe("https://console.cloud.google.com/billing/export");
  expect(outside.getAttribute("target")).toBe("_blank");
});

test("a summary that says the fix merged in other words leaves it to the Fix line", async () => {
  const fix = { sha: "m".repeat(40), pr_url: "https://github.com/o/muxxy/pull/12", merged_at: NOW, deploy_check: "", deployed_at: NOW, deploy_note: "", assumed: false, verified_at: null };
  serve([], () => ({ ...LIST, problems: [problem({ state: "verified", goal_id: "g-1", fix, summary: "Goal updates stop at the cap. The fix in #12 merged and deployed." })] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  expect(within(card).getByTestId("health-summary").textContent).toBe("Goal updates stop at the cap.");
  saysOnce(card, { facts: [/#12/, /merged/i, /deployed/i] });
});

test("a summary sentence about a deploy failure stays when the fix merged", async () => {
  const fix = { sha: "m".repeat(40), pr_url: "https://github.com/o/muxxy/pull/12", merged_at: NOW, deploy_check: "", deployed_at: NOW, deploy_note: "", assumed: false, verified_at: null };
  serve([], () => ({ ...LIST, problems: [problem({ state: "verified", goal_id: "g-1", fix, summary: "The deploy stops because Terraform refuses the plan. The fix in #12 merged and deployed." })] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  expect(within(card).getByTestId("health-summary").textContent).toBe("The deploy stops because Terraform refuses the plan.");
});

test("a fix that failed with an outside system's error still shows the error", async () => {
  const fix = { sha: "m".repeat(40), pr_url: "https://github.com/o/muxxy/pull/12", merged_at: NOW, deploy_check: "", deployed_at: null, deploy_note: "", assumed: false, verified_at: null };
  const error = "GitHub refused the label: 403 Forbidden";
  serve([], () => ({ ...LIST, problems: [problem({ state: "fix_merged", fix, fix_error: error })] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  expect(card.textContent).toContain(error);
  saysOnce(card);
});

// One card for a cause: the GitHub App's missing access to Actions, logged by two lines in two services.
const CAUSE = problem({
  signature: "sig-rerun", service: "worker", kind: "setup", priority: "normal", state: "seen", goals: [], path: "src/meta_harness/run_service/activities.py", line: 880,
  message: "o/muxxy: the checks could not be run again: the GitHub App lacks a permission (actions: write)", search: "the checks could not be run again",
  counts: { hour: 1, day: 5, week: 8 }, buttons: ["open_fix", "dismiss", "open_logs"], recommended: "open_fix", attention: true,
  fix_at: "github_app:actions=write", open_fix: { label: "Open the GitHub App", href: "https://github.com/organizations/o/settings/apps/muxxy/permissions" },
  next_step: 'Grant the GitHub App "Actions: Read and write" on its permissions page, then accept the new permissions on its installation.',
  cause: {
    key: "github_app:actions",
    title: "The GitHub App has no access to Actions",
    remedy: 'Grant the GitHub App "Actions: Read and write" on its permissions page, then accept the new permissions on its installation.',
  },
  places: [
    { signature: "sig-rerun", service: "worker", level: "WARNING", path: "src/meta_harness/run_service/activities.py", line: 880, message: "o/muxxy: the checks could not be run again: the GitHub App lacks a permission (actions: write)", search: "the checks could not be run again", counts: { hour: 1, day: 3, week: 5 }, last_seen: NOW },
    { signature: "sig-log", service: "planner", level: "WARNING", path: "src/meta_harness/planner/repo_health.py", line: 212, message: "o/muxxy: the log of a failed check could not be read: the GitHub App lacks a permission (actions: read)", search: "the log of a failed check could not be read", counts: { hour: 0, day: 2, week: 3 }, last_seen: NOW },
  ],
});

test("a cause's card says what is wrong and what to do, and lists every line that logged it behind Technical details", async () => {
  serve([], () => ({ ...LIST, problems: [CAUSE] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  const cause = within(card).getByTestId("health-cause");
  expect(cause.textContent).toBe(CAUSE.cause!.title + CAUSE.cause!.remedy);
  expect(within(card).getByTestId("health-next-step").textContent).toBe(CAUSE.cause!.remedy);
  // The page that fixes it is the filled button, and the card's counts are every line's, added up.
  expect(within(card).getByTestId("health-open-fix").getAttribute("href")).toBe(CAUSE.open_fix!.href);
  expect(within(card).getByTestId("health-seen").textContent).toContain("8 in the last week · 5 in the last day · 1 in the last hour");
  // Until asked for, no log line shows.
  expect(within(card).queryAllByTestId("health-place")).toHaveLength(0);
  fireEvent.click(within(card).getByRole("button", { name: "Technical details: logged in 2 places" }));
  const places = within(card).getAllByTestId("health-place");
  expect(places.map((place) => place.textContent)).toEqual([
    expect.stringContaining("worker · warning"),
    expect.stringContaining("planner · warning"),
  ]);
  expect(places[0].textContent).toContain("the checks could not be run again");
  expect(places[0].textContent).toContain("5 in the last week");
  expect(places[1].textContent).toContain("src/meta_harness/planner/repo_health.py:212");
  expect(places[1].textContent).toContain("3 in the last week");
  // Each line opens its own logs.
  expect(within(places[1]).getByTestId("health-open-logs").getAttribute("href")).toContain(encodeURIComponent("the log of a failed check could not be read"));
});

test("a check without a matching log does not borrow another service's log link", async () => {
  const logged = CAUSE.places![0];
  const checked = { ...logged, service: "tasks", message: "Problem reported by tasks", search: "" };
  serve([], () => ({ ...LIST, problems: [{ ...CAUSE, places: [logged, checked] }] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  fireEvent.click(within(card).getByRole("button", { name: "Technical details: logged in 2 places" }));
  const [worker, tasks] = within(card).getAllByTestId("health-place");
  expect(within(worker).getByRole("link", { name: "Open logs" })).toBeTruthy();
  expect(within(tasks).queryByRole("link", { name: "Open logs" })).toBeNull();
});

test("dismissing a cause's card is one press, and says it covers every place that logged it", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  serve(sent, () => ({ ...LIST, problems: [CAUSE] }));
  draw();
  const card = await screen.findByTestId("health-problem");
  fireEvent.click(within(card).getByRole("button", { name: "Dismiss" }));
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("Muxxy stops asking a sysadmin about it, in every place that logged it.");
  fireEvent.change(within(dialog).getByLabelText("Why"), { target: { value: "the App's owner is asked" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Dismiss" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-rerun/dismiss", method: "POST", body: { for: "week", reason: "the App's owner is asked" } }]));
});

test("a cause's card is found by its title, by any line that logged it and by any service that did", () => {
  expect(matches(CAUSE, "access to actions", {})).toBe(true);
  expect(matches(CAUSE, "failed check could not be read", {})).toBe(true);
  expect(matches(CAUSE, "repo_health.py", {})).toBe(true);
  expect(matches(CAUSE, "no such words", {})).toBe(false);
  expect(servicesOf(CAUSE)).toEqual(["worker", "planner"]);
  const filters = { ...DEFAULTS, view: "all" as const };
  expect(shown([CAUSE], { ...filters, service: "planner" }, {})).toEqual([CAUSE]);
  expect(shown([CAUSE], { ...filters, service: "edge" }, {})).toEqual([]);
  expect(counts([CAUSE], filters, {}).services).toEqual({ worker: 1, planner: 1 });
});

test("a problem that no longer applies says why, with no buttons and no next step", async () => {
  const gone = { ...CAUSE, applies: false, applies_reason: "The GitHub App has the permission now", buttons: ["open_logs" as const], open_fix: undefined, recommended: "", next_step: "", attention: false };
  const quiet = problem({ signature: "sig-quiet", applies: false, applies_reason: "", pattern: true, buttons: ["file_issue", "dismiss", "open_logs"], why_first: "File it first." });
  serve([], () => ({ ...LIST, problems: [gone, quiet] }));
  draw();
  // The page lists defects before setup problems, so each card is found by its problem.
  const cards = await screen.findAllByTestId("health-problem");
  const card = cards.find((c) => c.getAttribute("data-signature") === "sig-rerun")!;
  const plain = cards.find((c) => c.getAttribute("data-signature") === "sig-quiet")!;
  expect(card.textContent).toContain("No longer applies");
  expect(within(card).getByTestId("health-applies").textContent).toBe("The GitHub App has the permission now.");
  // What it was about still shows; what to do about it does not.
  expect(within(card).getByTestId("health-cause").textContent).toBe(CAUSE.cause!.title);
  expect(within(card).queryByTestId("health-next-step")).toBeNull();
  expect(within(card).queryByTestId("health-open-fix")).toBeNull();
  expect(within(card).queryByRole("button", { name: "Dismiss" })).toBeNull();
  expect(within(card).queryByRole("button", { name: /More for/ })).toBeNull();
  // A problem with no cause says it the same way, in place of where its fix stands.
  expect(plain.textContent).toContain("No longer applies");
  expect(plain.textContent).not.toContain("Suggested for a fix");
  expect(plain.textContent).not.toContain("High priority");
  expect(within(plain).queryByTestId("health-pattern")).toBeNull();
  expect(within(plain).queryByTestId("health-why-first")).toBeNull();
  expect(within(plain).queryByRole("button", { name: "File issue" })).toBeNull();
  expect(within(plain).getByRole("link", { name: "Open logs" })).toBeTruthy();
  // One that went quiet says since when in the reader's own time, as its counts line does.
  expect(within(plain).getByTestId("health-applies").textContent).toBe(`Not seen since ${timeOrDay(quiet.last_seen)}.`);
  expect(within(plain).queryByRole("button", { name: "Dismiss" })).toBeNull();
});

test("an expired issue keeps its repair history without asking for another fix", async () => {
  const issue = { ref: "jira:VL-9", url: "https://example.atlassian.net/browse/VL-9", closed_as: "", missing: false, held_by: "" };
  const expired = problem({
    applies: false, state: "filed", issue, refiled: "stale", summary: "Goal updates stopped.", next_step: "Send it again.",
    held: "A sysadmin decides on the next fix.", buttons: ["send", "dismiss", "open_logs"],
  });
  serve([], () => ({ ...LIST, problems: [expired] }));
  draw("/sysadmin/health?view=expired");
  const card = within(await screen.findByTestId("health-problem"));
  expect(card.getByRole("link", { name: "VL-9" }).getAttribute("href")).toBe(issue.url);
  expect(card.getByText("Its fix merged and never deployed")).toBeTruthy();
  expect(card.queryByRole("img", { name: "Needs attention" })).toBeNull();
  expect(card.queryByTestId("health-next-step")).toBeNull();
  expect(card.queryByTestId("health-held")).toBeNull();
  expect(card.queryByRole("button", { name: "Send to the self-healing goal" })).toBeNull();
});

// A Muxxy dev reads Muxxy Health (the access table's health area) and changes none of it: every problem shows, with
// no File issue, Send, Dismiss or kind control, and no link to the logs, which are a sysadmin's.
test("a Muxxy dev reads every problem, and is drawn nothing that changes one and no link to the logs", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  const held = problem({ signature: "sig-held", buttons: ["send", "file_issue", "dismiss", "open_logs"], held: "o/muxxy#4" });
  serve(sent, () => ({ ...LIST, problems: [...LIST.problems, held] }));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/sysadmin/health?view=all"]}>
        <AccessProvider value={accessOf({ roles: ["operator"], areas: { health: "read", system_health: "read", system_goal: "read" } })}>
          <HealthPage />
        </AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findAllByTestId("health-problem")).map((row) => row.getAttribute("data-signature"))).toEqual(["sig-a", "sig-held", "sig-setup", "sig-work"]);
  expect(screen.getByTestId("read-only").textContent).toBe("Read only. Only an admin can change this");
  for (const name of [/^File/, /^Send/, "Dismiss", /^More for the /]) expect(screen.queryAllByRole("button", { name }), String(name)).toEqual([]);
  expect(screen.queryAllByTestId("health-open-logs")).toEqual([]);
  for (const button of screen.queryAllByRole("button")) fireEvent.click(button);
  expect(sent).toEqual([]);
});
