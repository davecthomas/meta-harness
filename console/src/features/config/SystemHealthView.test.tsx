import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { REMOVED, SystemHealthView } from "./SystemHealthView";
import { reasonTarget } from "./staging";

// The System health settings on the Configuration page: each value that must match a list is picked from it.

afterEach(() => {
  vi.unstubAllGlobals();
  healing = { goal: null };
});

const DOC = {
  suggestions: true,
  file_issues: "ask",
  auto_start: "off",
  tracker: "jira",
  project: "VL",
  issue_type: "Bug",
  assignee: "",
  high: { per_day: 20, spread: 3, hours: 6 },
  monthly_budget: "200.00",
  level: "standard",
};

const JIRA = {
  scheme: "jira",
  title: "Jira",
  configured: true,
  goal_settings: [{ name: "project", label: "Jira project", kind: "choice", required: true, help: "" }],
};

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const GITHUB = { scheme: "github", title: "GitHub Issues", configured: true, goal_settings: [] };

// The label the Muxxy Health page's read names: the planner's, which no setting holds.
const LABEL = "health-label";
// What the Self-healing system read answers (planner/self_healing.py): the open goal that watches the label, or none.
let healing: { goal: Record<string, unknown> | null } = { goal: null };

function show(document: Record<string, any> = DOC, reasons: string[] = [], lists: "ok" | "down" = "ok", staged: [unknown[], unknown][] = [], ownRepo = "o/r", matched = "") {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url === "/v1/sysadmin/health-assignee") return respond({ account: document.assignee || matched, matched: !document.assignee && !!matched });
    if (url === "/v1/sysadmin/health") return respond({ repo: ownRepo, label: LABEL, problems: [], quiet: [] });
    if (url === "/v1/sysadmin/self-healing") return respond({ label: LABEL, title: "Self-healing system", tracker: "jira", project: "VL", repo: ownRepo, ...healing });
    if (url === "/v1/me/defaults") return respond({ autonomy_modes: ["ask", "standard", "full", "yolo"] });
    if (url === "/v1/trackers") return respond({ default: "jira", trackers: [JIRA, GITHUB] });
    if (url.startsWith("/v1/trackers/github/choices/assignee")) return respond({ choices: [] });
    if (url === "/v1/trackers/jira/choices/project") return respond({ choices: [{ value: "VL", label: "Voltron (VL)" }, { value: "OPS", label: "Operations (OPS)" }] });
    if (url === "/v1/trackers/jira/choices/issue_type?project=VL") {
      if (lists === "down") return respond({ detail: "Jira did not answer" }, 422);
      return respond({ choices: ["Bug", "Task"].map((name) => ({ value: name, label: name })) });
    }
    if (url === "/v1/trackers/jira/choices/assignee?project=VL") return respond({ choices: [{ value: "acc-ana", label: "Ana" }] });
    if (url === "/v1/repos") return respond({ repos: [{ name: "o/r" }] });
    if (url.startsWith("/v1/sysadmin/health-preview")) {
      const high = url.includes("per_day=20") ? [] : [{ signature: "s-1", service: "planner", says: "could not write its update", high_now: false }];
      return respond({ high, defects: 4, earlier: url.includes("per_day=20") ? 2 : 0 });
    }
    return respond({});
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
      <SystemHealthView
        staging={{
          document,
          original: document,
          stage: (path, value) => staged.push([path, value]),
          reasons: (target) => reasons.filter((r) => reasonTarget("system_health", document, r) === target),
        }}
      />
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

test("the settings show the tracker, project and person by name, and say filing waits for an assignee", async () => {
  const asked = show();
  expect(await screen.findByText("Jira")).toBeTruthy();
  expect(await screen.findByText("Voltron (VL)")).toBeTruthy();
  expect(screen.getByText("Bug")).toBeTruthy();
  expect((await screen.findByTestId("assignee-unmatched")).textContent).toBe("No account on VL matches your email. Filing and starting fixes wait until you pick someone.");
  // The lists are asked of the tracker for the project picked.
  await waitFor(() => expect(asked).toContain("/v1/trackers/jira/choices/issue_type?project=VL"));
  expect(asked).toContain("/v1/trackers/jira/choices/assignee?project=VL");
});

test("the label is shown, never set: the planner names it, and no tracker's labels are asked for", async () => {
  const asked = show();
  const shown = await screen.findByTestId("health-label");
  await waitFor(() => expect(shown.textContent).toBe(`${LABEL}Every issue System health files has this label.`));
  expect(screen.queryByRole("button", { name: "Edit Label" })).toBeNull();
  expect(asked.some((url) => url.startsWith("/v1/labels"))).toBe(false);
  // A saved label is a removed setting: a refused save never names it.
  expect(reasonTarget("system_health", DOC, "label is the one label each System health issue gets")).toBeNull();
});

test("with no one picked, the settings say the issues go to the sysadmin's own account", async () => {
  show(DOC, [], "ok", [], "o/r", "acc-ana");
  // The name comes with the tracker's list of people, which is read after the match.
  await waitFor(() => expect(screen.getByTestId("assignee-matched").textContent).toBe("Goes to Ana, matched by your email."));
  expect(screen.queryByTestId("assignee-unmatched")).toBeNull();
});

test("a saved person or issue type the tracker no longer lists is marked", async () => {
  show({ ...DOC, assignee: "acc-gone", issue_type: "Epic" });
  expect(await screen.findByTestId("unlisted-assignee")).toBeTruthy();
  expect(await screen.findByTestId("unlisted-issue_type")).toBeTruthy();
});

test("a list that cannot be read says why, and the value can still be typed", async () => {
  show(DOC, [], "down");
  expect(await screen.findByText(/The issue types could not be listed, so type each exactly/)).toBeTruthy();
});

test("a refused save's reasons show beside the setting each names", async () => {
  const reasons = [
    "high.per_day must be a whole number above 0: how many times a day a defect is seen before it is high",
    "level must be one of ask (Chill), standard (Standard), full (Assertive), yolo (YOLO), not 'turbo'",
    "monthly_budget must be an amount above 0 and at most 1000.00: what System health may spend by itself in a month",
  ];
  expect(reasonTarget("system_health", DOC, reasons[0])).toBe("high.per_day");
  expect(reasonTarget("system_health", DOC, reasons[1])).toBe("level");
  expect(reasonTarget("system_health", DOC, reasons[2])).toBe("monthly_budget");
  show(DOC, reasons);
  for (const reason of reasons) expect(await screen.findByText(reason)).toBeTruthy();
});

test("picking another tracker or project clears the project's issue type and assignee", async () => {
  const staged: [unknown[], unknown][] = [];
  show({ ...DOC, assignee: "acc-ana" }, [], "ok", staged);
  await screen.findByText("Voltron (VL)");
  fireEvent.click(screen.getByRole("button", { name: "Edit Issue tracker" }));
  fireEvent.click(await screen.findByRole("option", { name: "GitHub Issues", hidden: true }));
  await waitFor(() => expect(staged.length).toBeGreaterThan(0));
  const [path, value] = staged[staged.length - 1];
  const before = staged.length;
  expect(path).toEqual([]);
  expect(value).toMatchObject({ tracker: "github", project: "", issue_type: "", assignee: "" });

  fireEvent.click(screen.getByRole("button", { name: "Edit Project" }));
  fireEvent.click(await screen.findByRole("option", { name: "Operations (OPS)", hidden: true }));
  await waitFor(() => expect(staged.length).toBeGreaterThan(before));
  expect(staged[staged.length - 1][1]).toMatchObject({ tracker: "jira", project: "OPS", issue_type: "", assignee: "" });
});

test("a tracker with no projects shows no issue type, and its person is typed with no warning", async () => {
  show({ ...DOC, tracker: "github", project: "", issue_type: "", assignee: "octocat" });
  expect(await screen.findByText("GitHub Issues")).toBeTruthy();
  await waitFor(() => expect(screen.queryByText("Issue type")).toBeNull());
  expect(screen.getByText("octocat")).toBeTruthy();
  expect(screen.queryByTestId("unlisted-assignee")).toBeNull();
});

test("the level is picked on the scale every goal uses, and Assertive says a fix merges on its own", async () => {
  const staged: [unknown[], unknown][] = [];
  show(DOC, [], "ok", staged);
  expect(await screen.findByTestId("autonomy-yolo")).toBeTruthy();
  expect(screen.getByTestId("autonomy-says").textContent).toMatch(/you merge each pull request/i);
  fireEvent.click(screen.getByTestId("autonomy-full"));
  expect(staged[staged.length - 1]).toEqual([["level"], "full"]);
  cleanup();
  vi.unstubAllGlobals();
  show({ ...DOC, level: "full" });
  expect((await screen.findByTestId("autonomy-says")).textContent).toMatch(/it merges each pull request/);
});

test("no field sets the repo or a goal's budget, and the repo shown is the one Muxxy runs from", async () => {
  show();
  expect(await screen.findByText("o/r")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Edit Repo" })).toBeNull();
  expect(screen.queryByText("Each goal")).toBeNull();
  expect(screen.queryByText("Merge a fix on its own")).toBeNull();
  cleanup();
  vi.unstubAllGlobals();
  show(DOC, [], "ok", [], "");
  expect(await screen.findByText("Not registered yet")).toBeTruthy();
});

test("the monthly budget reads in dollars and cents, and says when it is not set", async () => {
  show({ ...DOC, monthly_budget: "200" });
  expect(await screen.findByText("Each month: $200.00")).toBeTruthy();
  cleanup();
  vi.unstubAllGlobals();
  const { monthly_budget: _, ...unset } = DOC;
  show(unset);
  expect(await screen.findByText("Each month: not set")).toBeTruthy();
});

test("a GitHub assignee is picked from Muxxy's own repo's people", async () => {
  const asked = show({ ...DOC, tracker: "github", project: "", issue_type: "" });
  await waitFor(() => expect(asked).toContain("/v1/trackers/github/choices/assignee?repo=o%2Fr"));
});

test("a stored document's removed settings are dropped by the next change", async () => {
  const staged: [unknown[], unknown][] = [];
  const schedule = { timezone: "America/Chicago", off_hours: { from: 19, to: 5 }, quiet: { from: 0, to: 4 } };
  const old = { ...DOC, repo: "o/gone", goal_budget: "25.00", goal_budget_mode: "block", autonomy: "standard", auto_merge: false, starts_per_day: 3, schedule, label: "fix-me" };
  show(old, [], "ok", staged);
  fireEvent.click(await screen.findByTestId("autonomy-ask"));
  const [path, value] = staged[staged.length - 1] as [unknown[], Record<string, unknown>];
  expect(path).toEqual([]);
  expect(value).toEqual({ ...DOC, level: "ask" });
  for (const key of REMOVED) expect(key in value).toBe(false);
});

test("when a defect is high reads as one sentence, each line with its number, unit and time span", async () => {
  show();
  const lines = await screen.findByTestId("high-lines");
  const text = lines.textContent ?? "";
  expect(text).toContain("A System health defect becomes high priority when any of these is true:");
  expect(text).toContain("It happened at least 20 times in the last 24 hours");
  expect(text).toContain("It hit at least 3 different tasks or goals in the last 24 hours");
  expect(text).toContain("It has gone on for 6 hours straight (a break under 2 hours still counts)");
  expect(text).toContain("The scheduler or run service logged it as an error in the last 24 hours");
});

test("the lines for a high defect show what they would make high this week, before a save", async () => {
  show();
  expect((await screen.findByTestId("high-preview")).textContent).toBe(
    "With these values, 0 of this week's 4 defects are high.2 more are high now from earlier. A defect stays high for a day after it goes quiet.",
  );
  cleanup();
  show({ ...DOC, high: { per_day: 5, spread: 3, hours: 6 } });
  const preview = await screen.findByTestId("high-preview");
  expect(preview.textContent).toContain("With these values, 1 of this week's 4 defects are high:");
  expect(preview.textContent).toContain("planner: Could not write its update.");
});

test("the settings have no schedule: fixes merge as soon as they are ready", async () => {
  show();
  await screen.findByTestId("high-preview");
  expect(screen.queryByText("Time zone")).toBeNull();
  expect(screen.queryByText("Off hours")).toBeNull();
  expect(screen.queryByText("Quiet hours")).toBeNull();
  expect(screen.queryByText("Fixes started in a day")).toBeNull();
});

test("the Fixing row links the open goal that watches the label, with its status, level, work and spend", async () => {
  healing = { goal: { id: "g-heal", title: "Self-healing system", status: "active", autonomy: "yolo", in_progress: 3, spent_usd: "42.1", max_usd: "200" } };
  show();
  const row = await screen.findByTestId("fixing-goal");
  expect(screen.getByRole("link", { name: "Self-healing system" }).getAttribute("href")).toBe("/goals/g-heal");
  expect(row.textContent).toBe("Self-healing system watches the label and fixes each issue. Active · YOLO · 3 issues in progress · $42.10 of $200.00 this month");
  expect(screen.queryByText("Start the self-healing goal")).toBeNull();
});

test("with no goal watching the label, the Fixing row says so and opens New goal with the card picked", async () => {
  show();
  const row = await screen.findByTestId("fixing-none");
  expect(row.textContent).toContain("No goal fixes these issues yet. Muxxy files them, and they wait for a person.");
  const start = screen.getByRole("link", { name: "Start the self-healing goal" });
  expect(start.getAttribute("href")).toBe("/goals/new?from=self_healing&step=4");
});
