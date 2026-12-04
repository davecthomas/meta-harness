import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { NeedButton } from "../goals/needActions";
import { HealthPage } from "./HealthPage";
import { shortWhen } from "./healthTime";
import type { HealthList, HealthProblem } from "./api";

afterEach(() => vi.unstubAllGlobals());

const NOW = "2026-12-04T10:00:00Z";
const problem = (more: Partial<HealthProblem>): HealthProblem => ({
  signature: "sig-a", service: "planner", logger: "meta_harness.planner", level: "ERROR", path: "src/meta_harness/planner/updates.py", line: 42,
  message: "goal g-073fb2a27c1c reached its cap of 60 updates", kind: "defect", kind_chosen: false, priority: "high", state: "suggested",
  first_seen: NOW, last_seen: NOW, counts: { hour: 2, day: 43, week: 43 }, tasks: [], goals: ["g-073fb2a27c1c"], under: "", dismissed: null,
  search: "goal g-073fb2a27c1c reached its cap", buttons: ["dismiss", "open_logs"], issue: null, filing_error: "", filing_waits: false, goal_id: "", goal_ended: null, fix: null, regressed: { count: 0, at: null, seen: 0 }, refiled: "", fix_error: "", auto_start: { state: "none", why: "" }, ...more,
});

const LIST: HealthList = {
  repo: "o/muxxy",
  quiet: [],
  suggestions: true,
  kinds: ["outage", "setup", "work", "defect"],
  dismiss_for: ["day", "week", "good"],
  filing: { mode: "ask", off_because: "" },
  auto_start: "off",
  problems: [
    problem({}),
    problem({ signature: "sig-setup", kind: "setup", priority: "normal", state: "seen", message: "the GitHub App lacks a permission", buttons: ["open_logs"], goals: [] }),
    problem({ signature: "sig-work", kind: "work", priority: "normal", state: "seen", message: "the run ended review_unresolved", tasks: ["t-61885281a206"], goals: [], under: "t-61885281a206", buttons: ["open_logs"] }),
  ],
};

function serve(sent: { url: string; method: string; body: unknown }[], list: () => HealthList, refuse = false) {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method !== "GET") sent.push({ url, method, body: JSON.parse(String(init?.body ?? "null")) });
    const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
    if (refuse && method !== "GET") return json({ detail: "a dismissal needs a reason. Say why the problem is not worth fixing" }, 409);
    if (url === "/v1/sysadmin/health") return json(list());
    if (url === "/v1/version") return json({ version: "1.0.0", commit: "abc1234" });
    if (url === "/v1/needs") return json({ needs: [], count: 0, waiting: [] });
    if (url.startsWith("/v1/tasks/")) return json({ id: "t-61885281a206", title: "Retry the export", name: "Export retry" });
    if (method === "POST" && url.endsWith("/fix")) return json({ signature: "sig-a", state: "fixing", goal_id: "g-1" });
    if (method === "POST" && url.endsWith("/file")) return json({ signature: "sig-a", state: "filed", ref: "jira:VL-9", url: "https://example.atlassian.net/browse/VL-9", linked: false });
    if (method === "POST") return json({ signature: "sig-a", state: "dismissed" });
    if (method === "PUT") return json({ signature: "sig-setup", kind: "defect" });
    return json({ detail: "not stubbed" }, 404);
  });
}

function draw() {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <HealthPage />
      </MemoryRouter>
    </MantineProvider>,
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

// Opens a card's "..." menu and returns its kind items.
async function kindItems(card: HTMLElement): Promise<HTMLElement[]> {
  fireEvent.click(within(card).getByRole("button", { name: /^More for the / }));
  return screen.findAllByRole("menuitem");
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

test("a dismissal is undone with a button that says what it is doing, and quiet problems with a choice are one press away", async () => {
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
  fireEvent.click(within(quiet).getByRole("button", { name: "Show 1 quiet problem with a choice kept" }));
  expect(within(quiet).getByTestId("health-problem").getAttribute("data-signature")).toBe("sig-quiet");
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
  serve([], () => ({ ...LIST, filing: { mode: "off", off_because: "System health is off: project is not set yet." } }));
  draw();
  const off = await screen.findByTestId("health-filing-off");
  expect(off.textContent).toContain("project isn't set yet");
  expect(within(off).getByRole("link", { name: "Fix the settings" }).getAttribute("href")).toBe("/config?kind=system_health");
});

test("Needs you's File the issue files the problem it names", async () => {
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
  fireEvent.click(screen.getByRole("button", { name: "File the issue" }));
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

test("Needs you's File the issue says why when the planner refuses, beside the button", async () => {
  serve([], () => LIST, true);
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: "", ref: "", action: "file_health_issue", signature: "sig-a" }} planning={false} goalId="" label={null} onDone={() => {}} away />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "File the issue" }));
  expect(await screen.findByText(/a dismissal needs a reason/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open System health" }).getAttribute("href")).toBe("/sysadmin/health");
});

test("Fix it on a filed row starts a goal on its issue, and a fixing row links to its goal", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  const issue = { ref: "jira:VL-9", url: "https://example.atlassian.net/browse/VL-9", closed_as: "", missing: false, held_by: "" };
  const filed = problem({ state: "filed", issue, buttons: ["fix_it", "dismiss", "open_logs"] });
  const fixing = problem({ signature: "sig-b", state: "fixing", issue, goal_id: "g-1", buttons: ["dismiss", "open_logs"] });
  serve(sent, () => ({ ...LIST, problems: [filed, fixing] }));
  draw();
  const [first, second] = await screen.findAllByTestId("health-problem");
  expect(within(second).queryByRole("button", { name: "Fix it" })).toBeNull();
  expect(within(second).getByRole("link", { name: "Goal g-1" }).getAttribute("href")).toBe("/goals/g-1");
  expect(second.textContent).toContain("Being fixed");
  fireEvent.click(within(first).getByRole("button", { name: "Fix it" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/fix", method: "POST", body: null }]));
});

test("Needs you's Fix it starts a goal for the problem it names, and says why when the planner refuses", async () => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  serve(sent, () => LIST);
  const done = vi.fn();
  const { unmount } = render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: "", ref: "", action: "start_health_goal", signature: "sig-a" }} planning={false} goalId="" label={null} onDone={done} away />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Fix it" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/sysadmin/health/sig-a/fix", method: "POST", body: null }]));
  await waitFor(() => expect(done).toHaveBeenCalled());
  unmount();
  serve([], () => LIST, true);
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: "", ref: "", action: "start_health_goal", signature: "sig-a" }} planning={false} goalId="" label={null} onDone={() => {}} away />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Fix it" }));
  expect(await screen.findByText(/a dismissal needs a reason/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open System health" }).getAttribute("href")).toBe("/sysadmin/health");
});

test("a row names the goal that holds its issue and the goal that ended without a fix", async () => {
  const issue = { ref: "jira:VL-9", url: "", closed_as: "", missing: false, held_by: "g-9" };
  const held = problem({ state: "filed", issue, buttons: ["dismiss", "open_logs"] });
  const ended = problem({ signature: "sig-b", state: "filed", issue: { ...issue, held_by: "" }, buttons: ["fix_it", "dismiss", "open_logs"], goal_ended: { id: "g-1", status: "canceled", at: NOW } });
  serve([], () => ({ ...LIST, problems: [held, ended] }));
  draw();
  const [first, second] = await screen.findAllByTestId("health-problem");
  expect(within(first).getByRole("link", { name: "goal g-9" }).getAttribute("href")).toBe("/goals/g-9");
  expect(within(first).queryByRole("button", { name: "Fix it" })).toBeNull();
  expect(second.textContent).toContain("ended canceled without a fix");
  expect(within(second).getByRole("link", { name: "Goal g-1" }).getAttribute("href")).toBe("/goals/g-1");
});

test("Needs you's task policy need opens the task policy", () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <NeedButton need={{ what: "", ref: "", action: "fix_task_policy" }} planning={false} goalId="" label={null} onDone={() => {}} away />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getByRole("link", { name: "Open the task policy" }).getAttribute("href")).toBe("/config?kind=task_policy");
});

test("a merged fix shows its deploy wait, then its verification, and one filed again says why", async () => {
  const fix = { sha: "m".repeat(40), pr_url: "https://github.com/o/muxxy/pull/7", merged_at: NOW, deploy_check: "Deploy", deployed_at: null, deploy_note: "waits for Deploy to pass on a commit that holds the merge", assumed: false, verified_at: null };
  const rows = [
    problem({ state: "fix_merged", goal_id: "g-1", fix }),
    problem({ signature: "sig-v", state: "verified", goal_ended: { id: "g-2", status: "met", at: NOW }, fix: { ...fix, deployed_at: NOW, deploy_note: "", verified_at: NOW }, fix_error: "a person closed VL-9 as won't do, so it was left as it is" }),
    problem({ signature: "sig-r", state: "filed", buttons: ["fix_it", "dismiss", "open_logs"], goal_ended: { id: "g-3", status: "met", at: NOW }, regressed: { count: 1, at: NOW, seen: 5 }, refiled: "regressed" }),
    problem({ signature: "sig-c", state: "filed", buttons: ["fix_it", "dismiss", "open_logs"], goal_ended: { id: "g-4", status: "canceled", at: NOW }, regressed: { count: 1, at: null, seen: 0 } }),
  ];
  serve([], () => ({ ...LIST, problems: rows }));
  draw();
  await screen.findAllByTestId("health-fix");
  const [merged, verified, back, canceled] = screen.getAllByTestId("health-problem");
  expect(merged.textContent).toContain("Fix merged");
  expect(merged.textContent).toContain("Waits for its deploy");
  expect(merged.textContent).toContain("Waits for Deploy to pass on a commit that holds the merge");
  expect(within(merged).getByRole("link", { name: "goal g-1" }).getAttribute("href")).toBe("/goals/g-1");
  expect(within(merged).getByRole("link", { name: "Fix" }).getAttribute("href")).toBe(fix.pr_url);
  expect(verified.textContent).toContain("Fix verified");
  expect(verified.textContent).toContain("when Deploy passed");
  expect(verified.textContent).toContain("closed VL-9 as won't do");
  expect(back.textContent).toContain("Came back 5 times after its fix was deployed");
  expect(back.textContent).toContain("merged a fix that did not hold");
  expect(within(back).queryByTestId("health-fix")).toBeNull();
  expect(within(back).getByRole("button", { name: "Fix it" })).toBeTruthy();
  expect(canceled.textContent).toContain("ended canceled without a fix");
});

test("with automatic start on, a filed high defect says it starts on its own, or which limit holds it", async () => {
  const filed = { state: "filed", buttons: ["fix_it", "dismiss", "open_logs"] as HealthProblem["buttons"], issue: { ref: "jira:VL-9", url: "", closed_as: "", missing: false, held_by: "" } };
  serve([], () => ({
    ...LIST,
    auto_start: "high",
    problems: [
      problem({ ...filed, auto_start: { state: "starts", why: "" } }),
      problem({ ...filed, signature: "sig-b", auto_start: { state: "held", why: "2 System health goals are open, the most system_parallel (2) allows. It starts on its own when one ends" } }),
    ],
  }));
  draw();
  const [free, held] = await screen.findAllByTestId("health-problem");
  expect(within(free).getByTestId("health-auto-start").textContent).toBe("Starts its fix on its own");
  expect(within(held).getByTestId("health-auto-held").textContent).toContain("the most system parallel (2) allows");
  expect(within(held).queryByTestId("health-auto-start")).toBeNull();
});

test("a row the planner says nothing starts for shows nothing of automatic start", async () => {
  serve([], () => ({ ...LIST, auto_start: "high", problems: [problem({ state: "filed", buttons: ["fix_it", "dismiss", "open_logs"] })] }));
  draw();
  const row = (await screen.findAllByTestId("health-problem"))[0];
  expect(within(row).queryByTestId("health-auto-start")).toBeNull();
  expect(within(row).queryByTestId("health-auto-held")).toBeNull();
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
  expect(seen.textContent).toBe(`43 in the last week · 43 in the last day · 2 in the last hour · first seen ${shortWhen(first)} · last seen ${shortWhen(NOW)}`);
  expect(within(seen).getByText(shortWhen(first)).getAttribute("title")).toContain("2026");
  fireEvent.click(within(card).getByRole("button", { name: "Show all" }));
  expect(within(card).getByRole("button", { name: "Show less" })).toBeTruthy();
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
  expect(card.textContent).toContain(`Dismissed until ${shortWhen(until)}`);
  expect(within(card).getByText(`Dismissed until ${shortWhen(until)}`).closest("[title]")?.getAttribute("title")).toContain("2026");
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
  const failed = await within(first).findByTestId("health-card-failed");
  expect(failed.textContent).toContain("a dismissal needs a reason");
  expect(failed.textContent).toContain("Nothing changed.");
  expect(within(second).queryByTestId("health-card-failed")).toBeNull();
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
