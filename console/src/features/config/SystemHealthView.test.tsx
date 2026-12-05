import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { SHIPPED_LABEL, SystemHealthView } from "./SystemHealthView";
import { reasonTarget } from "./staging";

// The System health settings on the Configuration page: each value that must match a list is picked from it.

afterEach(() => vi.unstubAllGlobals());

const DOC = {
  suggestions: true,
  file_issues: "ask",
  auto_start: "off",
  tracker: "jira",
  project: "VL",
  issue_type: "Bug",
  label: SHIPPED_LABEL,
  assignee: "",
  high: { per_day: 20, spread: 3, hours: 6 },
  monthly_budget: "200.00",
  starts_per_day: 3,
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

function show(document: Record<string, any> = DOC, reasons: string[] = [], labels: "ok" | "down" = "ok", staged: [unknown[], unknown][] = []) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url === "/v1/trackers") return respond({ default: "jira", trackers: [JIRA, GITHUB] });
    if (url.startsWith("/v1/trackers/github/choices/assignee")) return respond({ choices: [] });
    if (url === "/v1/trackers/jira/choices/project") return respond({ choices: [{ value: "VL", label: "Voltron (VL)" }, { value: "OPS", label: "Operations (OPS)" }] });
    if (url === "/v1/trackers/jira/choices/issue_type?project=VL") return respond({ choices: ["Bug", "Task"].map((name) => ({ value: name, label: name })) });
    if (url === "/v1/trackers/jira/choices/assignee?project=VL") return respond({ choices: [{ value: "acc-ana", label: "Ana" }] });
    if (url.startsWith("/v1/labels")) {
      if (labels === "down") return respond({ detail: "Jira did not answer" }, 422);
      return respond({ repos: [], labels: [{ label: "ops", total: 1, repos: {}, held: 0, held_by: [] }] });
    }
    if (url === "/v1/repos") return respond({ repos: [{ name: "o/r" }] });
    return respond({});
  });
  render(
    <MantineProvider theme={theme}>
      <SystemHealthView
        staging={{
          document,
          original: document,
          stage: (path, value) => staged.push([path, value]),
          reasons: (target) => reasons.filter((r) => reasonTarget("system_health", document, r) === target),
        }}
      />
    </MantineProvider>,
  );
  return asked;
}

test("the settings show the tracker, project and person by name, and say filing waits for an assignee", async () => {
  const asked = show();
  expect(await screen.findByText("Jira")).toBeTruthy();
  expect(await screen.findByText("Voltron (VL)")).toBeTruthy();
  expect(screen.getByText("Bug")).toBeTruthy();
  expect(screen.getByText(SHIPPED_LABEL)).toBeTruthy();
  expect(screen.getByText("Filing and starting fixes wait until you pick someone.")).toBeTruthy();
  // The lists are asked of the tracker for the project picked.
  await waitFor(() => expect(asked).toContain("/v1/trackers/jira/choices/issue_type?project=VL"));
  expect(asked).toContain("/v1/trackers/jira/choices/assignee?project=VL");
  expect(asked.some((url) => url.startsWith("/v1/labels") && url.includes("tracker=jira"))).toBe(true);
});

test("a saved person or issue type the tracker no longer lists is marked", async () => {
  show({ ...DOC, assignee: "acc-gone", issue_type: "Epic" });
  expect(await screen.findByTestId("unlisted-assignee")).toBeTruthy();
  expect(await screen.findByTestId("unlisted-issue_type")).toBeTruthy();
});

test("a list that cannot be read says why, and the value can still be typed", async () => {
  show(DOC, [], "down");
  expect(await screen.findByText(/The labels could not be listed, so type each exactly/)).toBeTruthy();
});

test("a refused save's reasons show beside the setting each names", async () => {
  const reasons = [
    "high.per_day must be a whole number above 0: how many times a day a defect is seen before it is high",
    "level must be one of ask, standard, full, yolo, the levels goals use, not 'chill': how much a System health goal does without asking",
    "monthly_budget must be an amount above 0 and at most 1000",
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

test("the level is picked on the scale goals use, with no repo, goal budget or merge setting", async () => {
  const staged: [unknown[], unknown][] = [];
  show(DOC, [], "ok", staged);
  fireEvent.click(await screen.findByTestId("autonomy-full"));
  expect(staged).toEqual([[["level"], "full"]]);
  expect(screen.queryByText("Repo")).toBeNull();
  expect(screen.queryByText("Merging")).toBeNull();
  expect(screen.queryByText(/Each goal/)).toBeNull();
});
