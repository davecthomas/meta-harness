import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { proseOnce } from "./proseOnce";
import { theme } from "../../theme";
import { WhatsLeft, startSays } from "./WhatsLeft";
import type { FollowUp, LeftIssue, NextStepsRead } from "./api";
import { changed, forget } from "../../data";
import { fakeTime, pass } from "../../testClock";
import { WRITING_MS } from "../narratives/api";
import { useNeedsYou } from "../overview/needsYou";

// The console's frame shows the one list of needs on every page (the Inbox), so the store reads it again
// whenever a send changes it.
function Frame() {
  useNeedsYou();
  return null;
}

afterEach(() => vi.unstubAllGlobals());

const STEP = { id: "abc123abc123", title: "Make the header logo readable", why: "The plan listed the logo's size as a gap.", statement: "Size the header's logo so its name reads.", goal: null };
const OTHER = { id: "def456def456", title: "Rename the text the services write", why: "The specification left it out.", statement: "Rename the product in pull request text.", goal: { id: "g-9", title: "Rename service text", status: "planning" } };

const FOLLOW: FollowUp = {
  ref: "jira:VL-16307",
  title: "Cite D363 in the quartile ranking",
  status: "To Do",
  closed: false,
  pull_requests: [{ url: "https://github.com/o/api/pull/12", findings: 2 }, { url: "https://github.com/o/api/pull/14", findings: 1 }],
  repos: ["o/api"],
  checks: ["The ranking cites D363.", "The test names the source."],
  held_by: null,
  can_start: true,
  why_not: "",
  goal: null,
  unread: "",
};
const LEFT: LeftIssue = {
  ref: "jira:VL-1",
  title: "Build button",
  why: { text: "Muxxy set it aside before any task took it, and the goal went on without it.", raw: "", kind: null, wordings: { "casual.low": "Muxxy set it aside before any task took it, and the goal went on without it." } } as unknown as LeftIssue["why"],
  suggested: "close",
  can_start: true,
  why_not: "",
  can_close: true,
  goal: null,
};

// Why no goal starts from an item, as planner/whats_left.py says it.
const STARTED = "A goal was already started from it. Follow its work there.";
const CLOSED = "It's closed in the tracker. Reopen it there to work on it again.";
const HELD = "An open goal has it already. Follow its work there.";
const PULL_OPEN = "Its pull request is still open, so a new goal would take over this goal's task. Merge or close the pull request first.";

function read(more: Partial<NextStepsRead> = {}): NextStepsRead {
  return { steps: [], written_at: null, started: [], continues: null, budget_usd: "40.00", planning_usd: "5.00", enabled: true, stale: false, why: "", writing: false, follow_ups: [], left: [], unread: "", ...more };
}

// The panel over a fake API. answer: what each GET of What's left answers, by its address. post: what a POST
// answers, by its address. Returns what was asked.
function show(
  answer: (url: string, n: number) => unknown,
  props: { ended: boolean; followUp?: boolean; planning?: boolean; autonomy?: "ask" | "standard" | "full" | "yolo" },
  post: (url: string) => unknown = () => ({ goal_id: "g-new", already: false }),
) {
  const asked: { url: string; method: string; body?: unknown }[] = [];
  let gets = 0;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    asked.push(init?.body ? { url, method, body: JSON.parse(String(init.body)) } : { url, method });
    const body = method === "POST" ? post(url) : url === "/v1/needs" ? { needs: [], informs: [] } : /^\/v1\/(tasks|goals)\?/.test(url) ? { tasks: [], goals: [], total: 0 } : answer(url, gets++);
    const failed = body instanceof Error;
    return Promise.resolve(new Response(JSON.stringify(failed ? { detail: body.message } : body), { status: failed ? 503 : 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/g-1" element={<WhatsLeft goalId="g-1" tracker="Jira" followUp {...props} />} />
          <Route path="/goals/g-new" element={<div>the new goal's page</div>} />
        </Routes>
        <Frame />
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

const whatsLeftReads = (asked: { url: string }[]) => asked.filter((a) => a.url.startsWith("/v1/goals/g-1/next-steps")).length;

test("an ended goal shows its suggestions by itself, each one click from a new goal", async () => {
  const asked = show(() => read({ steps: [STEP, OTHER], written_at: "2026-11-23T10:00:00Z" }), { ended: true });

  const [first, second] = await screen.findAllByTestId("suggestion");
  proseOnce(document.body);
  expect(asked[0]).toEqual({ url: "/v1/goals/g-1/next-steps", method: "GET" });
  expect(within(first).getByText("Make the header logo readable")).toBeTruthy();
  expect(within(first).getByText("The plan listed the logo's size as a gap.")).toBeTruthy();
  // The goal it would start shows without a click.
  expect(within(first).getByTestId("suggestion-statement").textContent).toBe("Size the header's logo so its name reads.");
  expect(screen.queryByRole("button", { name: /goal this would start/ })).toBeNull();
  // A step already started shows its goal, where it stands and a link to it, and neither button nor checkbox.
  expect(within(second).queryByRole("button", { name: "Start a goal from this" })).toBeNull();
  expect(within(second).queryByRole("checkbox")).toBeNull();
  expect(within(second).getByTestId("item-started").textContent).toBe("Goal started from this:Rename service textPlanning");
  expect(within(second).getByRole("link", { name: "Rename service text" }).getAttribute("href")).toBe("/goals/g-9");
  // How a goal starts, and what that does and costs, is said once, above every start button.
  expect(screen.getAllByTestId("whats-left-cost")).toHaveLength(1);
  const how = screen.getByRole("radio", { name: "Plan it first" }) as HTMLInputElement;
  expect(how.checked).toBe(true);
  expect(how.compareDocumentPosition(within(first).getByRole("button", { name: "Start a goal from this" })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByTestId("whats-left-cost").textContent).toBe(
    "Once you approve the plan, the goal pauses, and Muxxy builds nothing until you press Build this plan. The new goal's budget is $40.00, and its planning run may spend up to $5.00.",
  );

  const button = within(first).getByRole("button", { name: "Start a goal from this" });
  fireEvent.click(button);
  // Busy from the press, in the same frame.
  expect(button.textContent).toBe("Starting…");

  expect(await screen.findByText("the new goal's page")).toBeTruthy();
  // One item, planned first: the panel opens on "Plan it first", a stop after the plan.
  expect(asked).toContainEqual({ url: "/v1/goals/g-1/whats-left/goal", method: "POST", body: { items: ["abc123abc123"], stops_after: "plan" } });
  expect(asked.some((a) => a.url.includes("/next-steps/abc123abc123/goal"))).toBe(false);
  // The new goal's plan needs the operator, so what needs them is read again at once.
  const started = asked.findIndex((a) => a.method === "POST");
  expect(asked.slice(started + 1)).toContainEqual({ url: "/v1/needs", method: "GET" });
});

test("when the planner could not read the planning limit, the cost names the budget alone", async () => {
  show(() => read({ steps: [STEP], written_at: "2026-11-23T10:00:00Z", planning_usd: null }), { ended: true });

  const says = (await screen.findByTestId("whats-left-cost")).textContent ?? "";
  // Every planning run has a limit: null is one the planner could not read, so no figure is named for it.
  expect(says).toMatch(/ The new goal's budget is \$40\.00\.$/);
  expect(says).not.toMatch(/planning run/);
});

test("what each way to start does and costs, at Standard and at YOLO", () => {
  expect(startSays("first", "standard", "40.00", "5.00")).toBe(
    "Once you approve the plan, the goal pauses, and Muxxy builds nothing until you press Build this plan. The new goal's budget is $40.00, and its planning run may spend up to $5.00.",
  );
  expect(startSays("build", "standard", "40.00", "5.00")).toBe("Muxxy starts the tasks once you approve the plan. The new goal's budget is $40.00, and its planning run may spend up to $5.00.");
  // At YOLO Muxxy approves the plan itself; planned first, the goal still pauses until Build this plan.
  expect(startSays("first", "yolo", "40.00", "5.00")).toBe(
    "At YOLO, Muxxy approves the plan itself. Then the goal pauses, and Muxxy builds nothing until you press Build this plan. The new goal's budget is $40.00, and its planning run may spend up to $5.00.",
  );
  expect(startSays("build", "yolo", "40.00", "5.00")).toBe("At YOLO, Muxxy approves the plan itself and starts the tasks. The new goal's budget is $40.00, and its planning run may spend up to $5.00.");
  expect(startSays("build", "yolo", "40.00", null)).toBe("At YOLO, Muxxy approves the plan itself and starts the tasks. The new goal's budget is $40.00.");
  // Only YOLO approves its own plan.
  for (const level of ["ask", "standard", "full"] as const) expect(startSays("first", level, "40.00", "5.00")).toMatch(/^Once you approve the plan/);
});

test("Plan and build says what it does in place of Plan it first, and its start stops after build", async () => {
  const asked = show(() => read({ steps: [STEP], written_at: "2026-11-23T10:00:00Z" }), { ended: true });

  await screen.findByTestId("suggestion");
  fireEvent.click(screen.getByRole("radio", { name: "Plan and build" }));
  expect(screen.getByTestId("whats-left-cost").textContent).toBe("Muxxy starts the tasks once you approve the plan. The new goal's budget is $40.00, and its planning run may spend up to $5.00.");
  fireEvent.click(screen.getByRole("button", { name: "Start a goal from this" }));

  expect(await screen.findByText("the new goal's page")).toBeTruthy();
  expect(asked).toContainEqual({ url: "/v1/goals/g-1/whats-left/goal", method: "POST", body: { items: ["abc123abc123"], stops_after: "build" } });
});

test("a running goal writes none until asked, then says it is writing them, with no time promised, and shows them once written", async () => {
  let written = false;
  const asked = show((url) => (url.endsWith("write=false") ? read() : written ? read({ steps: [STEP], written_at: "2026-11-23T10:00:00Z" }) : read({ writing: true })), { ended: false });

  // With nothing on record, a running goal keeps to one line.
  expect((await screen.findByTestId("whats-left")).textContent).toContain("What's left. When this goal ends, I'll suggest what to do next.");
  fireEvent.click(screen.getByRole("button", { name: "Get suggestions now" }));

  const reads = asked.filter((a) => a.url.startsWith("/v1/goals/g-1/next-steps"));
  expect(reads[0].url).toBe("/v1/goals/g-1/next-steps?write=false");
  const waiting = (await screen.findByTestId("suggestions-writing")).textContent ?? "";
  expect(waiting).toBe("I'm writing suggestions from this goal's records.");
  expect(waiting).not.toMatch(/second|minute|moment|soon/);
  expect(asked.filter((a) => a.url.startsWith("/v1/goals/g-1/next-steps"))[1].url).toBe("/v1/goals/g-1/next-steps");
  // The planner wrote them: the stream says the goal changed (next_steps_written), and the store reads them.
  written = true;
  await act(() => changed({ kinds: ["goal"], goal: "g-1" }));
  await waitFor(() => expect(screen.getByTestId("suggestion")).toBeTruthy());
});

test("a running goal asked for suggestions it cannot have says why, and offers no button that would ask again", async () => {
  const over = "narratives and the suggestions in What's left have used today's $1.00 limit. Look again tomorrow. A sysadmin can raise Daily cap on narratives and What's left suggestions";
  show((url) => (url.endsWith("write=false") ? read() : read({ why: over, fix_field: "narratives_max_usd" })), { ended: false });

  fireEvent.click(await screen.findByRole("button", { name: "Get suggestions now" }));

  const why = await screen.findByTestId("suggestions-why");
  expect(why.textContent).toContain("A sysadmin can raise Daily cap on narratives and What's left suggestions");
  // A sysadmin sees a link to the field beside the words.
  expect(within(why).getByTestId("setting-link").getAttribute("href")).toBe("/config?kind=advanced&field=narratives_max_usd");
  expect(screen.queryByRole("button", { name: "Get suggestions now" })).toBeNull();
});

// A write that fails records no event, so no goal change follows it: only the next read says why.
const FAILED = "they couldn't be written just now. Open this again in a minute";

test("suggestions whose write failed say why on the next read, with no change to the goal, and are then read no more", async () => {
  // Only the test moves the clock, so each read takes the next answer.
  fakeTime();
  const kept = { steps: [STEP], written_at: "2026-11-23T10:00:00Z", stale: true };
  const asked = show((_url, n) => (n === 0 ? read({ ...kept, writing: true }) : read({ ...kept, why: FAILED })), { ended: true });

  await screen.findByTestId("suggestions-writing");
  expect(whatsLeftReads(asked)).toBe(1);
  await pass(WRITING_MS);

  expect(whatsLeftReads(asked)).toBe(2);
  expect(screen.queryByTestId("suggestions-writing")).toBeNull();
  expect(screen.getByTestId("suggestions-stale").textContent).toContain("Open this again in a minute");
  // Said: no more reads on a pace.
  await pass(WRITING_MS * 10);
  expect(whatsLeftReads(asked)).toBe(2);
});

test("with no suggestions stored, a write that failed says why in place of the spinner, and no read starts another write on a pace", async () => {
  fakeTime();
  // The read still answers, with what Muxxy's records say is left, and says why it has no suggestions.
  const asked = show((_url, n) => (n === 0 ? read({ writing: true }) : read({ why: FAILED })), { ended: true });

  await screen.findByTestId("suggestions-writing");
  await pass(WRITING_MS);

  expect((await screen.findByTestId("suggestions-why")).textContent).toBe(`No suggestions to show yet: ${FAILED[0].toUpperCase()}${FAILED.slice(1)}.`);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByTestId("suggestions-writing")).toBeNull();
  // A read on the pace would ask for a new write, a model call: the store's own read again, later, is the only one.
  const told = whatsLeftReads(asked);
  await pass(WRITING_MS * 10);
  expect(whatsLeftReads(asked)).toBe(told);
});

test("an ended goal with nothing more to suggest says so, and one that cannot be read says what to do", async () => {
  show(() => read({ written_at: "2026-11-23T10:00:00Z" }), { ended: true });
  expect((await screen.findByTestId("suggestions-none")).textContent).toBe("I found nothing more to suggest from this goal's records.");
  cleanup();
  forget();

  show(() => new Error("the planner did not answer. Try again in a minute"), { ended: true });
  const failed = await screen.findByTestId("read-failed");
  expect(failed.textContent).toContain("Could not read what this goal leaves: the planner did not answer");
  // A read that failed shows no group, so none of them says there is nothing.
  expect(screen.queryByTestId("whats-left-follow-ups")).toBeNull();
});

test("a goal being planned says only where it came from", async () => {
  show(() => read({ continues: { id: "g-0", title: "Muxxy branding" } }), { ended: false, planning: true });
  expect((await screen.findByRole("link", { name: "Muxxy branding" })).getAttribute("href")).toBe("/goals/g-0");
  expect(screen.queryByRole("button")).toBeNull();
});

test("a met goal with nothing to suggest still offers a follow-on goal", async () => {
  show(() => read({ written_at: "2026-11-23T10:00:00Z" }), { ended: true });

  expect(await screen.findByTestId("suggestions-none")).toBeTruthy();
  const link = screen.getByRole("link", { name: "Add follow-on goal" });
  expect(link.getAttribute("href")).toBe("/goals/new?step=3&from=describe&follow=g-1");
});

test("a follow-on goal is offered when suggestions are turned off", async () => {
  show(() => read({ enabled: false }), { ended: true });

  expect((await screen.findByRole("link", { name: "Add follow-on goal" })).getAttribute("href")).toContain("follow=g-1");
});

test("a goal that is still running offers no follow-on goal", async () => {
  const asked = show(() => read({ enabled: false }), { ended: false });
  await waitFor(() => expect(whatsLeftReads(asked)).toBe(1));
  expect(screen.queryByRole("link", { name: "Add follow-on goal" })).toBeNull();
});

test("under a goal that approves its own plan, a goal started here is said to approve its plan itself, and planned first still waits for Build this plan", async () => {
  show(() => read({ steps: [STEP], written_at: "2026-11-23T10:00:00Z" }), { ended: true, autonomy: "yolo" });

  await screen.findByTestId("suggestion");
  const says = screen.getByTestId("whats-left-cost").textContent ?? "";
  expect(says).toContain("At YOLO, Muxxy approves the plan itself. Then the goal pauses, and Muxxy builds nothing until you press Build this plan.");
  expect(says).not.toContain("once you approve");
  fireEvent.click(screen.getByRole("radio", { name: "Plan and build" }));
  expect(screen.getByTestId("whats-left-cost").textContent).toContain("At YOLO, Muxxy approves the plan itself and starts the tasks.");
});

// The service refuses the start with its reason: the next fetch of a POST answers 409.
function refuseStarts(detail: string) {
  const answered = globalThis.fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
    init?.method === "POST"
      ? Promise.resolve(new Response(JSON.stringify({ detail }), { status: 409, headers: { "Content-Type": "application/json" } }))
      : answered(url, init),
  );
}

test("a goal that cannot be started from a suggestion says why beside the button, which is given back", async () => {
  show(() => read({ steps: [STEP], written_at: "2026-11-23T10:00:00Z" }), { ended: true });
  const button = await screen.findByRole("button", { name: "Start a goal from this" });
  refuseStarts("The goal's budget is spent. Raise it, then start this step.");
  fireEvent.click(button);
  expect(button.textContent).toBe("Starting…");
  const failed = await within(screen.getByTestId("suggestion")).findByTestId("action-failed");
  expect(failed.textContent).toContain("The goal's budget is spent. Raise it, then start this step.");
  expect(screen.getByRole("button", { name: "Start a goal from this" }).hasAttribute("disabled")).toBe(false);
  // Nothing moved on: the page is still this goal's.
  expect(screen.queryByText("the new goal's page")).toBeNull();
});

test("each follow-up shows its key, title, status, pull requests, repos and checks; a closed one is done, a held one names its goal, an unread one says so", async () => {
  const done = { ...FOLLOW, ref: "jira:VL-16313", title: "Add the release row", status: "Done", closed: true, pull_requests: [{ url: "https://github.com/o/api/pull/20", findings: 1 }], checks: [], can_start: false, why_not: CLOSED };
  const held = { ...FOLLOW, ref: "jira:VL-16400", title: "Name the totals row", held_by: { id: "g-7", title: "Totals in every table" }, can_start: false, why_not: HELD };
  const system = { ...FOLLOW, ref: "jira:VL-16401", title: "Fix the log reader", held_by: { id: "system", title: "" }, can_start: false, why_not: HELD };
  const unread = { ...FOLLOW, ref: "jira:VL-16402", title: "", status: "", closed: null, checks: [], repos: [], unread: "Muxxy couldn't read this issue in its tracker, so its title, status and checks are missing. Reload the page to try again.", can_start: false, why_not: "Muxxy couldn't read it in its tracker just now. Try again in a minute." };
  show(() => read({ follow_ups: [FOLLOW, done, held, system, unread], written_at: "2026-11-23T10:00:00Z" }), { ended: false });

  const [first, closed, other, health, missing] = await screen.findAllByTestId("follow-up");
  expect(within(first).getByText("VL-16307")).toBeTruthy();
  expect(within(first).getByText("Cite D363 in the quartile ranking")).toBeTruthy();
  expect(within(first).getByTestId("follow-up-status").textContent).toBe("To Do");
  expect(within(first).getByTestId("follow-up-from").textContent).toBe("From pull requests #12 (2 findings) and #14 (1 finding).");
  expect(within(first).getByRole("link", { name: "#12" }).getAttribute("href")).toBe("https://github.com/o/api/pull/12");
  expect(within(first).getByTestId("item-repos").textContent).toBe("Repo: o/api");
  const checks = within(first).getByTestId("item-done");
  expect(checks.textContent).toContain("What done looks like:");
  expect(within(checks).getAllByRole("listitem").map((item) => item.textContent)).toEqual(["The ranking cites D363.", "The test names the source."]);
  expect(within(first).queryByTestId("follow-up-held")).toBeNull();
  // A follow-up stays on a running goal's page: no goal holds it.
  expect(screen.queryByTestId("whats-left-left")).toBeNull();

  expect(within(closed).getByTestId("follow-up-status").textContent).toBe("Done");
  expect(within(closed).getByTestId("follow-up-from").textContent).toBe("From pull request #20 (1 finding).");
  // Done says why no goal starts from it, Already in names the goal that has it, and an unread one says Muxxy
  // couldn't read it: none says it again, and none has a button or a checkbox.
  for (const item of [closed, other, health, missing]) {
    expect(within(item).queryByTestId("item-why-not")).toBeNull();
    expect(within(item).queryByRole("button")).toBeNull();
    expect(within(item).queryByRole("checkbox")).toBeNull();
  }
  expect(within(first).getByRole("checkbox", { name: "Select Cite D363 in the quartile ranking" })).toBeTruthy();

  expect(within(other).getByTestId("follow-up-held").textContent).toBe("Already in Totals in every table.");
  expect(within(other).getByRole("link", { name: "Totals in every table" }).getAttribute("href")).toBe("/goals/g-7");
  // A System health goal the reader may not see is named, with no link to a page they cannot open.
  expect(within(health).getByTestId("follow-up-held").textContent).toBe("Already in a System health goal.");
  expect(within(health).queryByRole("link", { name: /System health/ })).toBeNull();

  // What the tracker did not say is missing, and the follow-up says why in its place.
  expect(within(missing).getByTestId("follow-up-unread").textContent).toContain("Muxxy couldn't read this issue in its tracker");
  expect(within(missing).queryByTestId("follow-up-status")).toBeNull();
  expect(within(missing).getByTestId("follow-up-from").textContent).toContain("#12");
});

test("follow-ups that could not be read say so in their place, and the other groups still show", async () => {
  const unread = "Muxxy couldn't read this goal's follow-ups just now. Reload the page to try again.";
  show(() => read({ unread, left: [LEFT], steps: [STEP], written_at: "2026-11-23T10:00:00Z" }), { ended: true });

  const follow = await screen.findByTestId("whats-left-follow-ups");
  expect(within(follow).getByTestId("follow-ups-unread").textContent).toContain("Muxxy couldn't read this goal's follow-ups just now");
  expect(within(follow).queryByText(/filed no follow-ups/)).toBeNull();
  expect(screen.getAllByTestId("left-issue")).toHaveLength(1);
  expect(screen.getAllByTestId("suggestion")).toHaveLength(1);
});

test("the issues a goal left show only when the read has them, and Close as not planned closes those it created from there", async () => {
  // A left issue the goal did not create, or whose pull request is open, stays, with no close.
  const other: LeftIssue = { ref: "jira:VL-2", title: "Build csv", why: null, suggested: null, can_start: true, why_not: "", can_close: false, goal: null };
  const created: LeftIssue = { ...LEFT, ref: "jira:VL-3", title: "Build chart", suggested: null };
  let left = [LEFT, other, created];
  const posted: string[] = [];
  const asked = show(
    () => read({ left, written_at: "2026-11-23T10:00:00Z" }),
    { ended: true },
    (url) => {
      posted.push(url);
      left = [other, created];
      return { closed: ["jira:VL-1"], errors: ["jira:VL-3: its workflow has no status for work that will not be done. Close it in Jira."] };
    },
  );

  const group = await screen.findByTestId("whats-left-left");
  expect(within(group).getByRole("heading", { name: "Issues the goal left" })).toBeTruthy();
  expect(within(group).getByTestId("left-issues-choices").textContent).toBe("Start a goal from them, or close the 2 it created as not planned.");
  expect(group.textContent).not.toContain("another goal to take");
  const items = within(group).getAllByTestId("left-issue");
  expect(items.map((item) => [within(item).getByText(/^VL-\d$/).textContent, within(item).getByText(/^Build/).textContent])).toEqual([["VL-1", "Build button"], ["VL-2", "Build csv"], ["VL-3", "Build chart"]]);
  // Each can start a goal: its button and its checkbox.
  for (const item of items) expect(within(item).getByRole("button", { name: "Start a goal from this" })).toBeTruthy();
  expect(within(items[1]).getByRole("checkbox", { name: "Select Build csv" })).toBeTruthy();
  // The issue set aside says why, and that Muxxy suggests closing it; the one with no reason says neither.
  const whys = within(group).getAllByTestId("left-issue-why");
  expect(whys).toHaveLength(2);
  expect(whys[0].textContent).toBe("Muxxy set it aside before any task took it, and the goal went on without it. Muxxy suggests closing it.");
  // The page no longer reads the old list: What's left is the one read.
  expect(asked.some((a) => a.url.endsWith("/left-open"))).toBe(false);

  // One click sends nothing: closing issues in the tracker asks first, and names what it closes.
  fireEvent.click(within(group).getByRole("button", { name: "Close the 2 it created as not planned" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText("Close 2 issues in Jira?")).toBeTruthy();
  expect(screen.getByRole("dialog").textContent).toContain("VL-1 and VL-3 close in Jira as work that will not be done, each with a note that its goal ended.");
  expect(posted).toEqual([]);
  const before = whatsLeftReads(asked);
  fireEvent.click(dialog.getByRole("button", { name: "Close them" }));

  await waitFor(() => expect(posted).toEqual(["/v1/goals/g-1/close-left-open"]));
  expect((await screen.findByTestId("left-issues-kept")).textContent).toBe("One could not be closed: jira:VL-3: its workflow has no status for work that will not be done. Close it in Jira.");
  // The answer shows at once: the closed issue leaves the list, with no second read of What's left.
  await waitFor(() => expect(within(screen.getByTestId("whats-left-left")).getAllByTestId("left-issue")).toHaveLength(2));
  expect(screen.getByTestId("whats-left-left").textContent).not.toContain("Build button");
  expect(whatsLeftReads(asked)).toBe(before);
  expect(screen.getByRole("button", { name: "Close the one it created as not planned" })).toBeTruthy();
  expect(screen.getByTestId("left-issues-choices").textContent).toBe("Start a goal from them, or close the one it created as not planned.");
  cleanup();
  forget();

  // With no issue left, there is no such group.
  show(() => read({ follow_ups: [FOLLOW], written_at: "2026-11-23T10:00:00Z" }), { ended: true });
  await screen.findByTestId("follow-up");
  expect(screen.queryByTestId("whats-left-left")).toBeNull();
});

test("an ended goal whose left issues it all created offers to close all of them", async () => {
  show(() => read({ left: [LEFT, { ...LEFT, ref: "jira:VL-3", title: "Build chart" }] }), { ended: true });

  const group = await screen.findByTestId("whats-left-left");
  expect(within(group).getByTestId("left-issues-choices").textContent).toBe("Start a goal from them, or close them as not planned.");
  expect(within(group).getByRole("button", { name: "Close all 2 as not planned" })).toBeTruthy();
});

test("LeftOpenIssues is gone: an ended goal lists what it left in What's left alone", () => {
  const files = Object.keys(import.meta.glob("./*.tsx"));
  expect(files).toContain("./WhatsLeft.tsx");
  expect(files.filter((file) => /LeftOpen|NextSteps/.test(file))).toEqual([]);
});

test("the follow-ups and the issues left show while the suggestions are being written, and only Suggestions waits", async () => {
  show(() => read({ writing: true, follow_ups: [FOLLOW], left: [LEFT] }), { ended: true });

  const waiting = await screen.findByTestId("suggestions-writing");
  expect(within(screen.getByTestId("whats-left-suggestions")).getByTestId("suggestions-writing")).toBe(waiting);
  expect(screen.getAllByTestId("follow-up")).toHaveLength(1);
  expect(screen.getAllByTestId("left-issue")).toHaveLength(1);
  expect(screen.getAllByRole("status")).toHaveLength(1);
  expect(waiting.textContent).not.toMatch(/\d|second|minute/);
});

test("with no suggestions and a reason, Suggestions says the reason and the other groups show", async () => {
  const off = "suggestions are off. A sysadmin can turn on Narratives and What's left suggestions";
  show(() => read({ why: off, fix_field: "narratives_enabled", follow_ups: [FOLLOW], left: [LEFT] }), { ended: true });

  const suggestions = await screen.findByTestId("whats-left-suggestions");
  expect(within(suggestions).getByTestId("suggestions-why").textContent).toContain("A sysadmin can turn on Narratives and What's left suggestions");
  expect(within(suggestions).getByTestId("setting-link").getAttribute("href")).toBe("/config?kind=advanced&field=narratives_enabled");
  expect(within(suggestions).queryByTestId("suggestions-none")).toBeNull();
  expect(screen.getAllByTestId("follow-up")).toHaveLength(1);
  expect(screen.getAllByTestId("left-issue")).toHaveLength(1);
  // The groups come in their order.
  const headings = screen.getAllByRole("heading").map((heading) => heading.textContent);
  expect(headings).toEqual(["Follow-ups from reviews", "Issues the goal left", "Suggestions"]);
});

test("a suggestion that names its repos and what done looks like shows them, and one written before they were asked for still draws", async () => {
  const told = { ...STEP, id: "fff000fff000", title: "Add the totals row", repos: ["o/web", "o/api"], done: "The table ends with a totals row that sums each column." };
  show(() => read({ steps: [told, STEP], written_at: "2026-11-23T10:00:00Z" }), { ended: true });

  const [full, bare] = await screen.findAllByTestId("suggestion");
  expect(within(full).getByTestId("item-repos").textContent).toBe("Repos: o/web, o/api");
  expect(within(full).getByTestId("item-done").textContent).toBe("What done looks like: The table ends with a totals row that sums each column.");
  expect(within(bare).getByText("Make the header logo readable")).toBeTruthy();
  expect(within(bare).queryByTestId("item-repos")).toBeNull();
  expect(within(bare).queryByTestId("item-done")).toBeNull();
  expect(within(bare).getByRole("button", { name: "Start a goal from this" })).toBeTruthy();
});

test("a running goal with follow-ups shows them in full, with the offer to suggest under Suggestions", async () => {
  show((url) => (url.endsWith("write=false") ? read({ follow_ups: [FOLLOW] }) : read({ writing: true, follow_ups: [FOLLOW] })), { ended: false });

  await screen.findByTestId("follow-up");
  const suggestions = screen.getByTestId("whats-left-suggestions");
  expect(within(suggestions).getByTestId("suggestions-none").textContent).toBe("When this goal ends, I'll suggest what to do next.");
  fireEvent.click(within(suggestions).getByRole("button", { name: "Get suggestions now" }));
  expect(await screen.findByTestId("suggestions-writing")).toBeTruthy();
  expect(screen.getAllByTestId("follow-up")).toHaveLength(1);
});

const WRITTEN = "2026-11-23T10:00:00Z";
const startedPosts = (asked: { url: string; method: string; body?: unknown }[]) => asked.filter((a) => a.method === "POST" && a.url === "/v1/goals/g-1/whats-left/goal");

test("items checked in different groups start one goal in one request, and the button says how many", async () => {
  const asked = show(() => read({ follow_ups: [FOLLOW], left: [LEFT], steps: [STEP], written_at: WRITTEN }), { ended: true });

  await screen.findByTestId("suggestion");
  // With nothing checked, the button waits, as Clear selected does on Tasks.
  const room = screen.getByTestId("whats-left-start-checked");
  expect(within(room).getByRole("button", { name: "Start a goal from these" }).hasAttribute("disabled")).toBe(true);
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Cite D363 in the quartile ranking" }));
  expect(within(room).getByRole("button", { name: "Start a goal from the one checked" }).hasAttribute("disabled")).toBe(false);
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Make the header logo readable" }));
  const button = within(room).getByRole("button", { name: "Start a goal from these 2" });
  // The start bar, with how to start, is above every item.
  expect(screen.getByTestId("whats-left-start").compareDocumentPosition(screen.getByTestId("follow-up")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(button);
  expect(button.textContent).toBe("Starting…");

  expect(await screen.findByText("the new goal's page")).toBeTruthy();
  const posts = startedPosts(asked);
  expect(posts).toHaveLength(1);
  const body = posts[0].body as { items: string[]; stops_after: string };
  expect([...body.items].sort()).toEqual(["abc123abc123", "jira:VL-16307"]);
  expect(body).toEqual({ items: body.items, stops_after: "plan" });
});

test("a started item in each group shows its goal, where it stands and a link to it, with no button or checkbox", async () => {
  const goal = { id: "g-5", title: "Carry the release row on", status: "paused" };
  const follow: FollowUp = { ...FOLLOW, can_start: false, why_not: STARTED, goal, held_by: { id: "g-5", title: goal.title } };
  const left: LeftIssue = { ...LEFT, can_start: false, why_not: STARTED, can_close: false, suggested: null, goal };
  show(() => read({ follow_ups: [follow], left: [left], steps: [{ ...STEP, goal }], written_at: WRITTEN }), { ended: true });

  const items = [await screen.findByTestId("follow-up"), screen.getByTestId("left-issue"), screen.getByTestId("suggestion")];
  for (const item of items) {
    expect(within(item).getByTestId("item-started").textContent).toBe("Goal started from this:Carry the release row onPaused");
    expect(within(item).getByRole("link", { name: "Carry the release row on" }).getAttribute("href")).toBe("/goals/g-5");
    expect(within(item).queryByRole("button")).toBeNull();
    expect(within(item).queryByRole("checkbox")).toBeNull();
    // Its goal says why no other goal starts from it.
    expect(within(item).queryByTestId("item-why-not")).toBeNull();
  }
  // The goal started from the follow-up holds it: it is named once.
  expect(within(items[0]).queryByTestId("follow-up-held")).toBeNull();
  // Nothing here can start a goal, so there is nothing to choose and no checkbox's room.
  expect(screen.queryByTestId("whats-left-start")).toBeNull();
  expect(screen.queryByRole("radio")).toBeNull();
  expect(screen.queryByTestId("left-issues-choices")).toBeNull();
});

test("an item no goal can start from has no button or checkbox, and says why once", async () => {
  const another = "Another person's goal has it already. You can start a goal from it once that goal ends.";
  const taken: FollowUp = { ...FOLLOW, ref: "jira:VL-16500", title: "Name the export", can_start: false, why_not: another };
  // Started by a goal this person may not see: no goal to name, so the read's why says one was started.
  const unseen: FollowUp = { ...FOLLOW, ref: "jira:VL-16501", title: "Rename the totals", can_start: false, why_not: STARTED, goal: null };
  const open: LeftIssue = { ...LEFT, ref: "jira:VL-4", title: "Build export", can_start: false, why_not: PULL_OPEN, can_close: false, suggested: null };
  show(() => read({ follow_ups: [FOLLOW, taken, unseen], left: [LEFT, open], written_at: WRITTEN }), { ended: true });

  const [, other, hidden] = await screen.findAllByTestId("follow-up");
  const [, held] = screen.getAllByTestId("left-issue");
  for (const [item, why] of [[other, another], [hidden, STARTED], [held, PULL_OPEN]] as const) {
    expect(within(item).getByTestId("item-why-not").textContent).toBe(why);
    expect(screen.getAllByText(why)).toHaveLength(1);
    expect(within(item).queryByRole("button")).toBeNull();
    expect(within(item).queryByRole("checkbox")).toBeNull();
  }
  // The others still can, and the left group says so of one of its two.
  expect(screen.getAllByRole("button", { name: "Start a goal from this" })).toHaveLength(2);
  expect(screen.getByTestId("left-issues-choices").textContent).toBe("Start a goal from one of them, or close the one it created as not planned.");
});

test("an item checked that a new read says can no longer start a goal leaves the picks and is not sent", async () => {
  let follow = FOLLOW;
  const asked = show(() => read({ follow_ups: [follow], steps: [STEP], written_at: WRITTEN }), { ended: true });

  await screen.findByTestId("suggestion");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Cite D363 in the quartile ranking" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Make the header logo readable" }));
  expect(screen.getByRole("button", { name: "Start a goal from these 2" })).toBeTruthy();
  // Another goal took the follow-up in: the stream says the goal changed, and the store reads What's left again.
  follow = { ...FOLLOW, can_start: false, why_not: HELD, held_by: { id: "g-7", title: "Totals in every table" } };
  await act(() => changed({ kinds: ["goal"], goal: "g-1" }));
  await waitFor(() => expect(screen.queryByRole("checkbox", { name: "Select Cite D363 in the quartile ranking" })).toBeNull());

  fireEvent.click(screen.getByRole("button", { name: "Start a goal from the one checked" }));
  expect(await screen.findByText("the new goal's page")).toBeTruthy();
  expect(startedPosts(asked).map((a) => a.body)).toEqual([{ items: ["abc123abc123"], stops_after: "plan" }]);
});

test("a start the same items made before goes to the goal they started", async () => {
  const asked = show(() => read({ follow_ups: [FOLLOW], written_at: WRITTEN }), { ended: false }, () => ({ goal_id: "g-new", already: true }));

  fireEvent.click(await screen.findByRole("button", { name: "Start a goal from this" }));

  expect(await screen.findByText("the new goal's page")).toBeTruthy();
  expect(startedPosts(asked).map((a) => a.body)).toEqual([{ items: ["jira:VL-16307"], stops_after: "plan" }]);
});

test("a start from several that is refused says why beside its button, and keeps the picks", async () => {
  const refused = "These items are too much for one goal. Pick fewer of them, and start the rest after.";
  show(() => read({ follow_ups: [FOLLOW], steps: [STEP], written_at: WRITTEN }), { ended: true });

  await screen.findByTestId("suggestion");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Cite D363 in the quartile ranking" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Make the header logo readable" }));
  refuseStarts(refused);
  fireEvent.click(screen.getByRole("button", { name: "Start a goal from these 2" }));

  const failed = await within(screen.getByTestId("whats-left-start")).findByTestId("action-failed");
  expect(failed.textContent).toContain("These items are too much for one goal. Pick fewer of them, and start the rest after.");
  // Only the control pressed says it failed, and the items stay checked for another try.
  expect(screen.getAllByTestId("action-failed")).toHaveLength(1);
  expect((screen.getByRole("checkbox", { name: "Select Make the header logo readable" }) as HTMLInputElement).checked).toBe(true);
  expect(screen.getByRole("button", { name: "Start a goal from these 2" }).hasAttribute("disabled")).toBe(false);
});

// Every place the console named the panel, by its old words, now names What's left.
const sources = import.meta.glob(["/src/**/*.ts", "/src/**/*.tsx", "!/src/**/*.test.ts", "!/src/**/*.test.tsx"], { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const OLD = /Next steps|See its next steps|Suggest next steps|No next steps|from a next step|narratives and next steps/;

test("every place that said Next steps says What's left", () => {
  expect(Object.keys(sources).length).toBeGreaterThan(100);
  expect(Object.entries(sources).filter(([, text]) => OLD.test(text)).map(([file]) => file)).toEqual([]);
  const naming = ["/src/features/goals/WhatsLeft.tsx", "/src/features/goals/goalCommands.ts", "/src/features/overview/WorkReport.tsx", "/src/features/performance/GoalCosts.tsx", "/src/features/help/topics.ts"];
  expect(naming.filter((file) => !/what's left/i.test(sources[file] ?? ""))).toEqual([]);
});

const OUT: LeftIssue = {
  ...LEFT,
  ref: "jira:VL-7",
  title: "Add the footer",
  why: { text: "The goal's plan left it out.", raw: "", kind: null, wordings: { "casual.low": "The goal's plan left it out." } } as unknown as LeftIssue["why"],
  suggested: null,
  waits_on: [],
  can_close: false,
};

test("an issue the plan left out shows its reason and a start button, and Close as not planned skips it", async () => {
  show(() => read({ left: [OUT] }), { ended: true });

  const item = await screen.findByTestId("left-issue");
  expect(item.textContent).toContain("Add the footer");
  expect(within(item).getByTestId("left-issue-why").textContent).toContain("The goal's plan left it out.");
  expect(within(item).getByRole("button", { name: /start/i })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /as not planned/i })).toBeNull();
});

test("an issue the plan left out that waits on an open issue shows why_not and no start button", async () => {
  const why = "It waits on VL-3, which is still open.";
  show(() => read({ left: [{ ...OUT, waits_on: ["jira:VL-3"], can_start: false, why_not: why }] }), { ended: true });

  const item = await screen.findByTestId("left-issue");
  expect(within(item).getByTestId("item-why-not").textContent).toBe(why);
  expect(within(item).queryByRole("button", { name: /start/i })).toBeNull();
  expect(within(item).queryByRole("checkbox")).toBeNull();
});

// A person who may not act on what the goal leaves, such as a sysadmin reading another user's goal, reads it with no
// button and has nothing written (planner/goal_moves.py follow_up).
test("a person the goal serves no follow_up reads What's left with no button and asks for no writing", async () => {
  const asked = show(() => read({ follow_ups: [FOLLOW], left: [{ ...LEFT, can_close: true, can_start: true }], steps: [STEP], written_at: "2026-11-23T10:00:00Z" }), { ended: true, followUp: false });
  expect(await screen.findByText(STEP.title)).toBeTruthy();
  expect(screen.queryAllByRole("button")).toEqual([]);
  expect(screen.queryAllByRole("checkbox")).toEqual([]);
  expect(asked.every((call) => call.method === "GET" && !call.url.includes("write=true"))).toBe(true);
});
