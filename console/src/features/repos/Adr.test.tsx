import { MantineProvider } from "@mantine/core";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf, type Level } from "../../access";
import { theme } from "../../theme";
import { ReposPage } from "./ReposPage";
import type { RepoDecision, RepoDecisions } from "./api";

const decision: RepoDecision = {
  id: "d-1", title: "Times in an export are UTC", stands: "Every time in an export is written in UTC.", why: "Two offices read one file.",
  rule: "Write each time in an export in UTC.", heading: "", lines: [], decided_by: "dana@example.com", decided_at: "2026-12-02T18:00:00Z",
  place: "waiting", pr_url: "", replaces: [], replaced_by: null, provenance: null, post: "",
};
const PLACES: RepoDecision[] = [
  decision,
  { ...decision, id: "d-2", title: "Columns come from the schema", place: "pull_request", pr_url: "https://github.com/o/r/pull/214" },
  {
    ...decision, id: "d-3", title: "Large exports go row by row", place: "in_file", post: "post-9", lines: ["Build a file in memory."],
    replaces: [{ id: "d-0", title: "Collect the rows first" }],
    provenance: { model_version: "claude-opus-5-5-1", at: "2026-12-02T18:00:00Z", request_id: "call-1", fell_back: false } as RepoDecision["provenance"],
  },
  { ...decision, id: "d-4", title: "One page per setting", place: "taken_out" },
];
const REPO: RepoDecisions = { repo: "o/r", file: "AGENTS.md", decisions: PLACES };
const OLD: RepoDecision = { ...decision, id: "d-0", title: "Collect the rows first", place: "replaced", replaced_by: { id: "d-3", title: "Large exports go row by row" } };

function show(repos: RepoDecisions[], { at = "/repos?tab=adr", chatroom = "change" as Level, goals = ["o/r"], status = 200 } = {}) {
  const paths: string[] = [];
  vi.stubGlobal("fetch", async (path: string) => {
    paths.push(path);
    if (path.startsWith("/v1/repo-decisions")) {
      const all = path.includes("replaced=true") ? repos.map((one) => ({ ...one, decisions: [...one.decisions, OLD] })) : repos;
      return new Response(JSON.stringify(status === 200 ? { repos: all } : { detail: "Muxxy is busy" }), { status });
    }
    return new Response(JSON.stringify(path.startsWith("/v1/repos?") ? { repos: goals.map((name) => ({ name })) } : {}), { status: 200 });
  });
  render(
    <MantineProvider theme={theme} env="test"><MemoryRouter initialEntries={[at]}>
      <AccessProvider value={accessOf({ areas: { chatroom } })}><ReposPage /></AccessProvider>
    </MemoryRouter></MantineProvider>,
  );
  return paths;
}
const row = async (title: string) => within(await screen.findByRole("article", { name: title }));
const openRow = async (title: string) => {
  const found = await row(title);
  await act(async () => { fireEvent.click(found.getByRole("button", { name: title })); });
  return found;
};

afterEach(() => vi.unstubAllGlobals());

test("each decision says where its rule is, who decided and when", async () => {
  show([REPO, { ...REPO, repo: "o/docs", file: "CLAUDE.md", decisions: [{ ...decision, id: "d-9", title: "Name each page", place: "in_file" }] }]);
  const says = async (title: string) => (await row(title)).getByText(/^(Waiting|In |Taken)/).textContent;
  expect(await says("Times in an export are UTC")).toBe("Waiting for a coding task");
  expect(await says("Columns come from the schema")).toBe("In a pull request");
  expect(await says("Large exports go row by row")).toBe("In AGENTS.md");
  expect(await says("One page per setting")).toBe("Taken out of AGENTS.md");
  expect(await says("Name each page")).toBe("In CLAUDE.md");
  expect((await row("Columns come from the schema")).getByRole("link", { name: "PR #214" }).getAttribute("href")).toBe("https://github.com/o/r/pull/214");
  const first = await row("Times in an export are UTC");
  expect(first.getByText(decision.stands)).toBeTruthy();
  expect(first.getByText(/Dec 2, 2026/).textContent).toBe("Dec 2, 2026 · dana@example.com");
  expect(within(screen.getByTestId("repo-decisions-o/r")).getByText("4 decisions")).toBeTruthy();
  expect(within(screen.getByTestId("repo-decisions-o/docs")).getByText("1 decision")).toBeTruthy();
});

test("a row opens to why, the rule, what it replaced and its model, and leads to Agent Chat", async () => {
  show([REPO]);
  const found = await openRow("Large exports go row by row");
  expect(found.getByRole("button", { name: "Large exports go row by row" }).getAttribute("aria-expanded")).toBe("true");
  expect(found.getByText("Why:").parentElement?.textContent).toBe("Why: Two offices read one file.");
  expect(found.getByText("Rule:").parentElement?.textContent).toBe("Rule: Write each time in an export in UTC.");
  expect(found.getByText("Replaces:").parentElement?.textContent).toBe("Replaces: Collect the rows first");
  expect(found.getByText("Replaces a line of AGENTS.md:").parentElement?.textContent).toBe("Replaces a line of AGENTS.md: Build a file in memory.");
  expect(found.getByTestId("model-call").textContent).toContain("claude-opus-5-5-1");
  expect(found.getByRole("link", { name: "Propose a change" }).getAttribute("href")).toBe("/chatroom?change=d-3");
  expect(found.getByRole("link", { name: "Open the discussion" }).getAttribute("href")).toBe("/chatroom?post=post-9");
  const other = await openRow("One page per setting");
  expect(other.queryByRole("link", { name: "Open the discussion" })).toBeNull();
});

test("a change is offered only where the person may start a goal and use Agent Chat", async () => {
  show([REPO], { goals: ["o/other"] });
  const found = await openRow("Large exports go row by row");
  expect(found.queryByRole("link", { name: "Propose a change" })).toBeNull();
  expect(found.getByRole("link", { name: "Open the discussion" })).toBeTruthy();
});

test("a person who can only read Agent Chat gets neither link", async () => {
  const paths = show([REPO], { chatroom: "read" });
  const found = await openRow("Large exports go row by row");
  expect(found.queryAllByRole("link")).toEqual([]);
  expect(paths.filter((path) => path.startsWith("/v1/repos?"))).toEqual([]);
});

test("Show replaced adds the replaced decisions, which nobody can change", async () => {
  show([REPO]);
  await row("Large exports go row by row");
  expect(screen.queryByRole("article", { name: OLD.title })).toBeNull();
  await act(async () => { fireEvent.click(screen.getByRole("switch", { name: "Show replaced" })); });
  const found = await openRow(OLD.title);
  expect(found.getByText("Replaced")).toBeTruthy();
  expect(found.getByText("Replaced by:").parentElement?.textContent).toBe("Replaced by: Large exports go row by row");
  expect(found.queryByRole("link", { name: "Propose a change" })).toBeNull();
});

test("with no decisions the tab says how to make one", async () => {
  show([]);
  expect((await screen.findByTestId("no-decisions")).textContent).toBe("No decisions yetOpen Agent Chat and press Make this a decision on a post.");
});

test("a failed read says so and shows no empty list", async () => {
  show([], { status: 500 });
  expect((await screen.findByTestId("read-failed")).textContent).toContain("Could not read the decisions");
  expect(screen.queryByTestId("no-decisions")).toBeNull();
});
