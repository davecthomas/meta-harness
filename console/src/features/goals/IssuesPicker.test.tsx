import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { IssuesPicker } from "./IssuesPicker";
import { forgetIssueLists } from "./issueFinder";
import { retries } from "../../client";

beforeEach(() => {
  forgetIssueLists();
  retries.baseMs = 0;
});
afterEach(() => vi.unstubAllGlobals());

// The suggestions have the same titles as the table.
const inTable = async (title: string) => within(await screen.findByRole("table")).findByText(title);

function respond(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
}

const ISSUES = [
  { ref: "github:o/a#1", number: 1, title: "Crash on save", labels: ["bug"], updated_at: "2026-11-09T10:00:00Z", held_by: null, status: "", repo: "o/a" },
  { ref: "github:o/a#2", number: 2, title: "Slow load", labels: [], updated_at: "2026-11-09T09:00:00Z", held_by: "g-other", status: "", repo: "o/a" },
  { ref: "github:o/a#3", number: 3, title: "Typo", labels: [], updated_at: "2026-11-09T08:00:00Z", held_by: null, status: "", repo: "o/a" },
];

test("the picker lists a repo's open issues, keeps held ones out, and picks the rest a page at a time", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return respond({ issues: ISSUES, age_seconds: 0, error: "" });
  });
  const picked: string[][] = [];

  render(
    <MantineProvider theme={theme}>
      <IssuesPicker opened onClose={() => undefined} repos={["o/a"]} action="Add to goal" onPick={(refs) => void picked.push(refs)} />
    </MantineProvider>,
  );

  expect(await inTable("Crash on save")).toBeTruthy();
  expect((screen.getByLabelText("Pick github:o/a#2") as HTMLInputElement).disabled).toBe(true);
  expect(screen.getByText("g-other")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Select every issue on this page"));
  expect(screen.getByText("2 selected")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Add to goal" }));

  await waitFor(() => expect(picked).toEqual([["github:o/a#1", "github:o/a#3"]]));
  expect(asked.filter((u) => u.startsWith("/v1/trackers/issues/list"))).toHaveLength(1);
});

test("the Label filter suggests the shown repos' labels with their counts, and choosing one filters", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url === "/v1/labels")
      return respond({
        repos: ["o/a", "o/b"],
        labels: [
          { label: "bug", total: 3, held: 0, held_by: [], repos: { "o/a": 2, "o/b": 1 } },
          { label: "docs", total: 1, held: 0, held_by: [], repos: { "o/b": 1 } },
        ],
      });
    return respond({ issues: ISSUES, age_seconds: 0, error: "" });
  });

  render(
    <MantineProvider theme={theme}>
      <IssuesPicker opened onClose={() => undefined} repos={["o/a"]} action="Add to goal" onPick={() => undefined} />
    </MantineProvider>,
  );

  const label = await screen.findByRole("combobox", { name: "Label" });
  fireEvent.focus(label);
  fireEvent.change(label, { target: { value: "bu" } });
  // Only o/a is shown, so docs (o/b alone) is not suggested, and bug counts its o/a issues.
  const option = await screen.findByRole("option", { name: /bug/, hidden: true });
  expect(option.textContent).toContain("2 open");
  expect(screen.queryByRole("option", { name: /docs/, hidden: true })).toBeNull();
  fireEvent.click(option);
  await waitFor(() => expect(screen.queryByText("Slow load")).toBeNull());
  expect(await inTable("Crash on save")).toBeTruthy();
  expect(asked.filter((u) => u.startsWith("/v1/trackers/issues/list"))).toHaveLength(1);
});

test("issues the goal's label takes show checked and locked, and are not among the picked", async () => {
  vi.stubGlobal("fetch", () => respond({ issues: ISSUES, age_seconds: 0, error: "", labels: [], repos: [] }));
  const picked: string[][] = [];

  render(
    <MantineProvider theme={theme}>
      <IssuesPicker opened onClose={() => undefined} repos={["o/a"]} viaLabel={["github:o/a#1"]} action="Use these issues" onPick={(refs) => void picked.push(refs)} />
    </MantineProvider>,
  );

  const locked = (await screen.findByRole("checkbox", { name: "github:o/a#1 is in the goal by its label" })) as HTMLInputElement;
  expect(locked.checked && locked.disabled).toBe(true);
  expect(screen.getByText("via label")).toBeTruthy();
  fireEvent.click(screen.getByRole("checkbox", { name: "Select every issue on this page" }));
  fireEvent.click(screen.getByRole("button", { name: "Use these issues" }));
  await waitFor(() => expect(picked).toEqual([["github:o/a#3"]]));
});

const VL = (number: number, title: string, held_by: string | null = null) => ({
  ref: `jira:VL-${number}`, number, title, labels: [], status: "Draft", repo: "", updated_at: `2026-11-${10 + (number % 10)}`, held_by,
});
const NONE = { issues: [], more: false, superseded: false, error: "" };

// The finder's answers by route; every request made is kept.
function serve(answers: { list?: unknown; search?: (url: string) => unknown; find?: (keys: string) => unknown }) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const at = new URL(url, "http://x");
    if (url.includes("/issues/list")) return answers.list instanceof Error ? Promise.reject(answers.list) : respond(answers.list);
    if (url.includes("/issues/search")) return Promise.resolve(answers.search?.(at.searchParams.get("q")!) ?? NONE).then(respond);
    if (url.includes("/issues/find")) return respond({ found: answers.find?.(at.searchParams.get("keys")!) ?? [] });
    return respond({ repos: [], labels: [] });
  });
  return asked;
}

function open(onPick: (refs: string[]) => void = () => undefined) {
  render(
    <MantineProvider theme={theme}>
      <IssuesPicker opened onClose={() => undefined} repos={["o/a"]} source={{ tracker: "jira", settings: { project: "VL" } }} action="Add to goal" onPick={onPick} />
    </MantineProvider>,
  );
  return screen.getByRole("combobox", { name: "Find issues by key or text" }) as HTMLInputElement;
}

const type = (field: HTMLElement, value: string) => {
  // Mantine takes a change to a field without the focus for the browser's autofill.
  act(() => field.focus());
  fireEvent.change(field, { target: { value } });
};

test("a key is suggested as it is typed, and picking it makes a chip that can be removed", async () => {
  const picked: string[][] = [];
  const asked = serve({ list: { issues: [VL(4321, "Goal tabs"), VL(853, "Docs")], age_seconds: 0, error: "" } });
  const field = open((refs) => void picked.push(refs));
  await inTable("Goal tabs");

  type(field, "vl-432");
  fireEvent.click(await screen.findByRole("option", { name: /VL-4321/, hidden: true }));

  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(field.value).toBe("");
  fireEvent.click(screen.getByRole("button", { name: "Add to goal" }));
  await waitFor(() => expect(picked).toEqual([["jira:VL-4321"]]));
  fireEvent.keyDown(field, { key: "Backspace" });
  await waitFor(() => expect(screen.getByText("0 selected")).toBeTruthy());
  expect(asked.filter((u) => u.includes("/issues/search"))).toEqual([]);
});

test("ten letters typed quickly search descriptions once, and a late answer is dropped", async () => {
  let late: (body: unknown) => void = () => undefined;
  const asked = serve({
    list: { issues: [VL(1, "Goal tabs")], age_seconds: 0, error: "" },
    search: (q) => (q === "pause" ? new Promise((done) => (late = done)) : { ...NONE, issues: [VL(2, "Found by description")] }),
  });
  const field = open();
  await inTable("Goal tabs");
  const searches = () => asked.filter((u) => u.includes("/issues/search"));

  for (let n = 1; n <= 5; n++) type(field, "pause".slice(0, n));
  await waitFor(() => expect(searches()).toHaveLength(1));
  for (let n = 1; n <= 10; n++) type(field, "pause time".slice(0, n));

  expect((await screen.findAllByText("Found by description")).length).toBeGreaterThan(0);
  late({ ...NONE, issues: [VL(3, "Late answer")] });
  await new Promise((done) => setTimeout(done, 20));
  expect(screen.queryByText("Late answer")).toBeNull();
  expect(searches()).toHaveLength(2);
  expect(asked.filter((u) => u.includes("/issues/list"))).toHaveLength(1);
});

test("leaving the field keeps its text, so a row can be checked in the table", async () => {
  serve({ list: { issues: [VL(1, "Goal tabs"), VL(2, "Docs")], age_seconds: 0, error: "" } });
  const field = open();
  await inTable("Docs");
  type(field, "tabs");
  act(() => field.blur());

  expect(field.value).toBe("tabs");
  expect(within(screen.getByRole("table")).queryByText("Docs")).toBeNull();
  fireEvent.click(screen.getByLabelText("Pick jira:VL-1"));
  expect(screen.getByText("1 selected")).toBeTruthy();
  type(field, "doc");
  expect(await inTable("Docs")).toBeTruthy();
});

test("pasted keys are each added, and each one that cannot be says why", async () => {
  serve({
    list: { issues: [], age_seconds: 0, error: "" },
    find: () => [
      { key: "VL-1", issue: VL(1, "One"), why: "" },
      { key: "VL-2", issue: VL(2, "Two"), why: "VL-2 is closed" },
      { key: "VL-3", issue: VL(3, "Three", "g-other"), why: "" },
      { key: "VL-4", issue: null, why: "Jira refused VL-4" },
    ],
  });
  const field = open();
  fireEvent.paste(field, { clipboardData: { getData: () => "VL-1, VL-2\nVL-3 VL-4" } });

  expect(await screen.findByText("VL-2 is closed")).toBeTruthy();
  expect(screen.getByText("VL-3 is already in goal g-other")).toBeTruthy();
  expect(screen.getByText("Jira refused VL-4")).toBeTruthy();
  expect(screen.getByText("1 selected")).toBeTruthy();
});

test("a key the list does not have is read by itself", async () => {
  const asked = serve({
    list: { issues: [VL(1, "One")], age_seconds: 0, error: "" },
    find: (keys) => [{ key: keys, issue: VL(99, "Just made"), why: "" }],
  });
  const field = open();
  await inTable("One");
  type(field, "VL-99");
  expect((await screen.findAllByText("Just made")).length).toBeGreaterThan(0);
  expect(asked.filter((u) => u.includes("/issues/find"))).toHaveLength(1);
});

test("a tracker that cannot be read is said, never shown as no matches, and can be tried again", async () => {
  const asked = serve({ list: { issues: [VL(1, "Kept")], age_seconds: 1500, error: "Jira is down" } });
  open();
  expect(await screen.findByText("Jira is down")).toBeTruthy();
  expect(screen.getByText("These were read 25 minutes ago.")).toBeTruthy();
  expect(await inTable("Kept")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(asked.filter((u) => u.includes("/issues/list"))).toHaveLength(2));
});

test("with nothing kept, a failed read says why and shows no empty result", async () => {
  serve({ list: new Error("no network") });
  open();
  expect(await screen.findByText("Muxxy could not be reached. Try again.")).toBeTruthy();
  expect(screen.queryByText("No open issue matches. Change the repo, label or search text.")).toBeNull();
});
