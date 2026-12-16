import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { IssuesPicker } from "./IssuesPicker";
import { PAUSE_MS } from "./issueFinder";
import { retries } from "../../client";
import { fakeTime, pass } from "../../testClock";
import { setTrackers } from "../trackers/refs";
import type { Trackers } from "../trackers/api";
import { MemoryRouter } from "react-router-dom";
import { api } from "../../api";
import { readNow } from "../../data";
import { NOTHING_CHANGED } from "../../action";
import { READS_AGAIN } from "../../data";

beforeEach(() => {
  retries.baseMs = 0;
});
afterEach(() => vi.unstubAllGlobals());

// The suggestions have the same titles as the table.
const inTable = async (title: string) => within(await screen.findByRole("table")).findByText(title);

function respond(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
}

const type = (field: HTMLElement, value: string) => {
  // Mantine takes a change to a field without the focus for the browser's autofill.
  act(() => field.focus());
  fireEvent.change(field, { target: { value } });
};

const ISSUES = [
  { ref: "github:o/a#1", number: 1, title: "Crash on save", labels: ["bug"], updated_at: "2026-11-09T10:00:00Z", held_by: null, status: "", repo: "o/a" },
  { ref: "github:o/a#2", number: 2, title: "Slow save", labels: [], updated_at: "2026-11-09T09:00:00Z", held_by: "g-other", status: "", repo: "o/a" },
  { ref: "github:o/a#3", number: 3, title: "Typo on save", labels: [], updated_at: "2026-11-09T08:00:00Z", held_by: null, status: "", repo: "o/a" },
];

test("the picker lists nothing until something is typed, keeps held ones out, and picks the rest a page at a time", async () => {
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

  const field = screen.getByRole("combobox", { name: "Find issues by key, link or text" });
  await waitFor(() => expect(asked.some((u) => u.startsWith("/v1/trackers/issues/list"))).toBe(true));
  expect(screen.queryByRole("table")).toBeNull();
  type(field, "save");
  expect(await inTable("Crash on save")).toBeTruthy();
  expect((screen.getByLabelText("Pick github:o/a#2") as HTMLInputElement).disabled).toBe(true);
  expect(screen.getByText("g-other")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Select every issue on this page"));
  expect(screen.getByText("2 selected")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Add to goal" }));

  await waitFor(() => expect(picked).toEqual([["github:o/a#1", "github:o/a#3"]]));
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

  // With nothing typed, the table holds what the label takes.
  const locked = (await screen.findByRole("checkbox", { name: "github:o/a#1 is in the goal by its label" })) as HTMLInputElement;
  expect(locked.checked && locked.disabled).toBe(true);
  expect(screen.getByText("via label")).toBeTruthy();
  expect(screen.queryByText("Typo on save")).toBeNull();
  type(screen.getByRole("combobox", { name: "Find issues by key, link or text" }), "save");
  expect(await inTable("Typo on save")).toBeTruthy();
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
  return screen.getByRole("combobox", { name: "Find issues by key, link or text" }) as HTMLInputElement;
}


test("a key is suggested as it is typed, and picking it makes a chip that can be removed", async () => {
  const picked: string[][] = [];
  const asked = serve({ list: { issues: [VL(4321, "Goal tabs"), VL(853, "Docs")], age_seconds: 0, error: "" } });
  const field = open((refs) => void picked.push(refs));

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
  await waitFor(() => expect(asked.some((u) => u.includes("/issues/list"))).toBe(true));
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
  type(field, "tabs");
  expect(await inTable("Goal tabs")).toBeTruthy();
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
  type(field, "VL-99");
  expect((await screen.findAllByText("Just made")).length).toBeGreaterThan(0);
  expect(asked.filter((u) => u.includes("/issues/find"))).toHaveLength(1);
});

test("a tracker that cannot be read is said, never shown as no matches, and can be tried again", async () => {
  const asked = serve({ list: { issues: [VL(1, "Kept")], age_seconds: 1500, error: "Jira is down" } });
  const field = open();
  expect(await screen.findByText("Jira is down")).toBeTruthy();
  expect(screen.getByText("These were read 25 minutes ago.")).toBeTruthy();
  type(field, "kept");
  expect(await inTable("Kept")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(asked.filter((u) => u.includes("/issues/list"))).toHaveLength(2));
});

test("with nothing kept, a failed read says why and shows no empty result", async () => {
  serve({ list: new Error("no network") });
  open();
  expect(await screen.findByText("Muxxy could not be reached. Try again.")).toBeTruthy();
  // The field's own dropdown may say it; the page under it must not.
  expect(screen.queryAllByText("No open issue matches.").filter((e) => !e.closest('[role="listbox"]'))).toHaveLength(0);
});

test("a goal page that rebuilds its lists on a refresh keeps what is typed, and the key can be picked", async () => {
  serve({
    list: { issues: [VL(1, "One")], age_seconds: 0, error: "" },
    find: (keys) => [{ key: keys, issue: VL(15301, "Just made"), why: "" }],
  });
  const shown = (chosen: string[], repos: string[]) => (
    <MantineProvider theme={theme}>
      <IssuesPicker opened onClose={() => undefined} repos={repos} chosen={chosen} source={{ tracker: "jira", settings: { project: "VL" } }} action="Add to goal" onPick={() => undefined} />
    </MantineProvider>
  );
  const { rerender } = render(shown(["jira:VL-1"], ["o/a"]));
  const field = screen.getByRole("combobox", { name: "Find issues by key, link or text" }) as HTMLInputElement;
  type(field, "VL-15301");
  expect((await screen.findAllByText("Just made")).length).toBeGreaterThan(0);
  // The goal's page reloads: the same issues and repos, in new lists.
  rerender(shown(["jira:VL-1"], ["o/a"]));
  expect(field.value).toBe("VL-15301");
  fireEvent.click(await screen.findByRole("option", { name: /VL-15301/, hidden: true }));
  // The issue already chosen, and the one just picked.
  expect(await screen.findByText("2 selected")).toBeTruthy();
});

test("a key typed with a colon after it is read as the key", async () => {
  const asked = serve({
    list: { issues: [VL(1, "One")], age_seconds: 0, error: "" },
    find: (keys) => [{ key: keys, issue: VL(15301, "Just made"), why: "" }],
  });
  const field = open();
  type(field, "VL-15301:");
  expect((await screen.findAllByText("Just made")).length).toBeGreaterThan(0);
  expect(asked.filter((u) => u.includes("/issues/find"))).toEqual([expect.stringContaining("keys=VL-15301&")]);
});

test("after a pick, no empty box says nothing matches", async () => {
  serve({ list: { issues: [VL(4321, "Goal tabs")], age_seconds: 0, error: "" } });
  const field = open();
  type(field, "VL-4321");
  fireEvent.click(await screen.findByRole("option", { name: /VL-4321/, hidden: true }));
  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(field.value).toBe("");
  expect(screen.queryByText("No open issue matches.")).toBeNull();
});

const SITE = "https://example.atlassian.net/browse/";
const sentToFind = (asked: string[]) => asked.filter((u) => u.includes("/issues/find")).map((u) => new URL(u, "http://x").searchParams.get("keys"));

test("a Jira link to a listed issue picks it at once, with no read", async () => {
  setTrackers({ trackers: [{ scheme: "jira", title: "Jira", issue_url_prefix: SITE }] } as unknown as Trackers);
  const asked = serve({ list: { issues: [VL(12, "Listed one")], age_seconds: 0, error: "" } });
  const field = open();
  type(field, `${SITE}VL-12`);
  expect(await inTable("Listed one")).toBeTruthy();
  expect(sentToFind(asked)).toEqual([]);
  setTrackers(null);
});

test("a link to an issue the list lacks is read by itself, as the link", async () => {
  const link = `${SITE}VL-99?x=1`;
  const asked = serve({
    list: { issues: [VL(1, "One")], age_seconds: 0, error: "" },
    find: () => [{ key: "VL-99", issue: VL(99, "Just made"), why: "" }],
  });
  const field = open();
  type(field, link);
  expect((await screen.findAllByText("Just made")).length).toBeGreaterThan(0);
  expect(sentToFind(asked)).toEqual([link]);
});

test("pasted keys show the picker searching until they are picked, and a read that fails says why", async () => {
  let release: () => void = () => undefined;
  const held = new Promise<void>((done) => (release = done));
  let refuse = true;
  vi.stubGlobal("fetch", (url: string) => {
    if (url.includes("/issues/list")) return respond({ issues: [], age_seconds: 0, error: "" });
    if (!url.includes("/issues/find")) return respond({ repos: [], labels: [] });
    if (refuse) return Promise.resolve(new Response(JSON.stringify({ detail: "Jira is not signed in" }), { status: 400, headers: { "Content-Type": "application/json" } }));
    return held.then(() => respond({ found: [{ key: "VL-1", issue: VL(1, "One"), why: "" }, { key: "VL-2", issue: VL(2, "Two"), why: "" }] }));
  });
  const field = open();
  await waitFor(() => expect(screen.queryByLabelText("Searching")).toBeNull());

  paste(field, "VL-1 VL-2");
  expect(await screen.findByText("VL-1, VL-2 could not be read: Jira is not signed in. Paste them again.")).toBeTruthy();
  expect(screen.queryByLabelText("Searching")).toBeNull();

  refuse = false;
  paste(field, "VL-1 VL-2");
  expect(screen.getByLabelText("Searching")).toBeTruthy();
  release();
  expect(await screen.findByText("2 selected")).toBeTruthy();
  expect(screen.queryByLabelText("Searching")).toBeNull();
  expect(screen.queryByText(/could not be read/)).toBeNull();
});

test("pasted links are each added", async () => {
  const asked = serve({
    list: { issues: [], age_seconds: 0, error: "" },
    find: () => [
      { key: "VL-1", issue: VL(1, "One"), why: "" },
      { key: "VL-2", issue: VL(2, "Two"), why: "" },
    ],
  });
  const field = open();
  fireEvent.paste(field, { clipboardData: { getData: () => `${SITE}VL-1\n${SITE}VL-2` } });
  expect(await screen.findByText("2 selected")).toBeTruthy();
  expect(sentToFind(asked)).toEqual([`${SITE}VL-1,${SITE}VL-2`]);
});

test("a link to another Jira site and a pull request link each say why", async () => {
  setTrackers({ trackers: [{ scheme: "jira", title: "Jira", issue_url_prefix: SITE }] } as unknown as Trackers);
  serve({
    list: { issues: [VL(12, "Listed one")], age_seconds: 0, error: "" },
    find: (keys) => [{ key: keys.includes("other") ? "VL-12" : "o/a#5", issue: null, why: keys.includes("other") ? "VL-12 is on other.atlassian.net, not this goal's Jira site" : "o/a#5 is a pull request, not an issue" }],
  });
  const field = open();
  type(field, "https://other.atlassian.net/browse/VL-12");
  expect(await screen.findByText("VL-12 is on other.atlassian.net, not this goal's Jira site")).toBeTruthy();
  // The listed VL-12 is of this site: it is not shown for the other site's link.
  expect(screen.queryByText("Listed one")).toBeNull();
  type(field, "https://github.com/o/a/pull/5");
  expect(await screen.findByText("o/a#5 is a pull request, not an issue")).toBeTruthy();
  setTrackers(null);
});

const LIST = { list: { issues: [VL(4321, "Goal tabs"), VL(853, "Docs"), VL(7, "Tabs again")], age_seconds: 0, error: "" } };
const paste = (field: HTMLElement, text: string) => fireEvent.paste(field, { clipboardData: { getData: () => text } });

const JIRA = { tracker: "jira", settings: { project: "VL" } };

// The picker on a goal's page: a refresh rebuilds its lists and reads the open issues again, and the picker can
// be closed and opened again.
function onPage() {
  const shown = (opened: boolean) => (
    <MantineProvider theme={theme}>
      <IssuesPicker opened={opened} onClose={() => undefined} repos={["o/a"]} chosen={[]} source={{ ...JIRA }} action="Add to goal" onPick={() => undefined} />
    </MantineProvider>
  );
  const { rerender } = render(shown(true));
  return {
    field: () => screen.getByRole("combobox", { name: "Find issues by key, link or text" }) as HTMLInputElement,
    refresh: async () => {
      rerender(shown(true));
      await act(() => readNow(api.openIssues(["o/a"], JIRA)));
    },
    reopen: async () => {
      rerender(shown(false));
      await pass(1000);
      rerender(shown(true));
      await pass(20);
    },
  };
}

test("a pasted key, then its suggestion chosen with a click, leaves one chip and an empty field, after a refresh too", async () => {
  fakeTime();
  const asked = serve(LIST);
  const page = onPage();
  await pass(20);
  const field = page.field();
  paste(field, "VL-4321");
  type(field, "VL-4321");
  // The click comes before the pick the paste makes at once.
  const option = screen.getByRole("option", { name: /VL-4321/, hidden: true });
  act(() => field.blur());
  fireEvent.click(option);
  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(field.value).toBe("");
  await page.refresh();
  await pass(2 * PAUSE_MS);
  expect(asked.filter((u) => u.includes("/issues/list"))).toHaveLength(2);
  expect(field.value).toBe("");
  expect(screen.getByText("1 selected")).toBeTruthy();
  expect(within(screen.getByRole("table")).getByLabelText("Pick jira:VL-4321")).toHaveProperty("checked", true);
});

test("a key's suggestion chosen with Enter leaves one chip and an empty field", async () => {
  serve(LIST);
  const field = open();
  type(field, "VL-4321");
  await screen.findByRole("option", { name: /VL-4321/, hidden: true });
  fireEvent.click(field);
  await waitFor(() => expect(field.getAttribute("aria-expanded")).toBe("true"));
  fireEvent.keyDown(field, { key: "ArrowDown", code: "ArrowDown" });
  fireEvent.keyDown(field, { key: "Enter", code: "Enter" });
  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(field.value).toBe("");
});

test("pasting two keys picks both and leaves the field empty", async () => {
  serve({
    ...LIST,
    find: () => [
      { key: "VL-4321", issue: VL(4321, "Goal tabs"), why: "" },
      { key: "VL-853", issue: VL(853, "Docs"), why: "" },
    ],
  });
  const field = open();
  type(field, "VL-4321");
  paste(field, "VL-4321 VL-853");
  expect(await screen.findByText("2 selected")).toBeTruthy();
  await waitFor(() => expect(field.value).toBe(""));
});

test("typing a key and checking its row leaves one chip and an empty field", async () => {
  serve(LIST);
  const field = open();
  type(field, "VL-4321");
  fireEvent.click(await screen.findByLabelText("Pick jira:VL-4321"));
  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(field.value).toBe("");
});

test("a title word stays when one of its results is checked", async () => {
  serve(LIST);
  const field = open();
  type(field, "tabs");
  fireEvent.click(await screen.findByLabelText("Pick jira:VL-4321"));
  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(field.value).toBe("tabs");
});

const box = (ref: string) => screen.getByLabelText(`Pick ${ref}`) as HTMLInputElement;

// The tests of the pause run on fake time: a pick and its take-back depend on how long the typing paused, and
// only the test moves the clock, however busy the machine is.
test("a full key typed is picked after the pause, and the field clears", async () => {
  fakeTime();
  const picked: string[][] = [];
  serve({ list: { issues: [VL(12, "Twelve"), VL(123, "Other")], age_seconds: 0, error: "" } });
  const field = open((refs) => void picked.push(refs));
  await pass(20);
  type(field, "VL-12");
  expect(screen.queryByText("1 selected")).toBeNull();
  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(field.value).toBe("");
  expect(box("jira:VL-12").checked).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Add to goal" }));
  await waitFor(() => expect(picked).toEqual([["jira:VL-12"]]));
});

test("a key typed with its tracker is picked from the list, with no read, and the field clears", async () => {
  fakeTime();
  const asked = serve({ list: { issues: [VL(12, "Twelve")], age_seconds: 0, error: "" } });
  const field = open();
  await pass(20);
  type(field, "jira:VL-12");
  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(field.value).toBe("");
  expect(sentToFind(asked)).toEqual([]);
});

test("typing on within the pause takes an automatic pick back", async () => {
  fakeTime();
  serve({ list: { issues: [VL(1, "One"), VL(12, "Twelve")], age_seconds: 0, error: "" } });
  const field = open();
  await pass(20);
  type(field, "VL-1");
  expect(await screen.findByText("1 selected")).toBeTruthy();
  type(field, "2");
  expect(field.value).toBe("VL-12");
  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(field.value).toBe("");
  expect(screen.queryByLabelText("Pick jira:VL-1")).toBeNull();
  expect(box("jira:VL-12").checked).toBe(true);
});

test("a key missing from the list is picked once find reads it", async () => {
  fakeTime();
  serve({ list: { issues: [], age_seconds: 0, error: "" }, find: () => [{ key: "VL-99", issue: VL(99, "New one"), why: "" }] });
  const field = open();
  await pass(20);
  type(field, "VL-99");
  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(field.value).toBe("");
});

test("a pasted link is picked without the pause", async () => {
  fakeTime();
  serve({ list: { issues: [VL(15491, "Linked")], age_seconds: 0, error: "" }, find: () => [{ key: "VL-15491", issue: VL(15491, "Linked"), why: "" }] });
  const field = open();
  await pass(20);
  paste(field, "https://x.atlassian.net/browse/VL-15491");
  type(field, "https://x.atlassian.net/browse/VL-15491");
  expect(await screen.findByText("1 selected", {}, { timeout: 250 })).toBeTruthy();
  expect(field.value).toBe("");
});

test("an issue another goal holds and a closed one are not picked, and say why", async () => {
  fakeTime();
  serve({
    list: { issues: [VL(5, "Held", "g-other")], age_seconds: 0, error: "" },
    find: () => [{ key: "VL-6", issue: null, why: "VL-6 is closed" }],
  });
  const field = open();
  await pass(20);
  type(field, "VL-5");
  expect(await inTable("Held")).toBeTruthy();
  await pass(2 * PAUSE_MS);
  expect(screen.getByText("0 selected")).toBeTruthy();
  expect(box("jira:VL-5").disabled).toBe(true);
  expect(screen.getByText("g-other")).toBeTruthy();
  type(field, "VL-6");
  expect(await screen.findByText("VL-6 is closed")).toBeTruthy();
  expect(screen.getByText("0 selected")).toBeTruthy();
});

test("unchecking an automatic pick is not undone", async () => {
  fakeTime();
  serve({ list: { issues: [VL(12, "Twelve")], age_seconds: 0, error: "" } });
  const field = open();
  await pass(20);
  type(field, "VL-12");
  expect(await screen.findByText("1 selected")).toBeTruthy();
  fireEvent.click(box("jira:VL-12"));
  expect(screen.getByText("0 selected")).toBeTruthy();
  // Typed again later, on the keyboard: a key goes down before the field changes.
  await pass(PAUSE_MS);
  fireEvent.keyDown(field, { key: "2" });
  type(field, "VL-12");
  expect(field.value).toBe("VL-12");
  await pass(2 * PAUSE_MS);
  expect(screen.getByText("0 selected")).toBeTruthy();
});

test("an issue unchecked by hand is picked by itself again once the picker is closed and opened", async () => {
  fakeTime();
  serve({ list: { issues: [VL(12, "Twelve")], age_seconds: 0, error: "" } });
  const page = onPage();
  await pass(20);
  type(page.field(), "VL-12");
  expect(await screen.findByText("1 selected")).toBeTruthy();
  fireEvent.click(box("jira:VL-12"));
  expect(screen.getByText("0 selected")).toBeTruthy();
  await page.reopen();
  type(page.field(), "VL-12");
  expect(page.field().value).toBe("VL-12");
  expect(await screen.findByText("1 selected")).toBeTruthy();
  expect(page.field().value).toBe("");
});

test("a key that gave no issue is read again once the picker is closed and opened", async () => {
  fakeTime();
  const asked = serve({ list: { issues: [], age_seconds: 0, error: "" }, find: () => [{ key: "VL-6", issue: null, why: "VL-6 is closed" }] });
  const page = onPage();
  await pass(20);
  type(page.field(), "VL-6");
  expect(await screen.findByText("VL-6 is closed")).toBeTruthy();
  await page.reopen();
  type(page.field(), "VL-6");
  await pass(2 * PAUSE_MS);
  expect(screen.getByText("VL-6 is closed")).toBeTruthy();
  expect(sentToFind(asked)).toEqual(["VL-6", "VL-6"]);
});

test("a title word and a bare number pick nothing", async () => {
  fakeTime();
  serve({ list: { issues: [VL(12, "Twelve")], age_seconds: 0, error: "" } });
  const field = open();
  await pass(20);
  type(field, "twelve");
  expect(await inTable("Twelve")).toBeTruthy();
  await pass(2 * PAUSE_MS);
  expect(screen.getByText("0 selected")).toBeTruthy();
  type(field, "12");
  await pass(2 * PAUSE_MS);
  expect(screen.getByText("0 selected")).toBeTruthy();
});

// The picker over a goal: its issues list at once, and Add to goal sends the picked issues through `run`.
function addingTo(post: () => Promise<Response>, closed: () => void = () => undefined) {
  const posted: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method !== "POST") return respond({ issues: ISSUES, age_seconds: 0, error: "" });
    posted.push(String(url));
    return post();
  });
  render(
    <MantineProvider theme={theme}>
      <IssuesPicker opened onClose={closed} repos={["o/a"]} goalId="g-1" action="Add to goal" onPick={(refs, run) => run(api.addIssues("g-1", refs))} />
    </MantineProvider>,
  );
  return posted;
}

async function pickCrash() {
  type(screen.getByRole("combobox", { name: "Find issues by key, link or text" }), "crash");
  fireEvent.click(await screen.findByLabelText("Pick github:o/a#1"));
  fireEvent.click(screen.getByRole("button", { name: "Add to goal" }));
}

test("Add to goal is busy from the press until the goal shows the issues, and a refusal shows under it with the picker open", async () => {
  let reply: (response: Response) => void = () => undefined;
  const closed = vi.fn();
  const posted = addingTo(() => new Promise<Response>((done) => (reply = done)), closed);
  await pickCrash();
  // Busy from the press: the button says so, and a second press sends nothing more.
  const busy = await screen.findByRole("button", { name: "Adding…" });
  expect(busy.getAttribute("aria-busy")).toBe("true");
  fireEvent.click(busy);
  expect(posted).toEqual(["/v1/goals/g-1/issues"]);

  reply(new Response(JSON.stringify({ detail: "The goal is canceled. Reopen it first." }), { status: 409, headers: { "Content-Type": "application/json" } }));
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The goal is canceled. Reopen it first.");
  expect(failed.textContent).toContain(NOTHING_CHANGED);
  const add = await screen.findByRole("button", { name: "Add to goal" });
  expect(failed.parentElement?.contains(add)).toBe(true);
  // What was picked stays picked, for another try.
  expect(closed).not.toHaveBeenCalled();
  expect(screen.getByText("1 selected")).toBeTruthy();
});

test("Add to goal closes the picker once the goal took the issues", async () => {
  const closed = vi.fn();
  addingTo(() => respond({ added: ["github:o/a#1"] }), closed);
  await pickCrash();
  await waitFor(() => expect(closed).toHaveBeenCalledTimes(1));
  expect(screen.queryByTestId("action-failed")).toBeNull();
});

test("the registered repos that cannot be read say the page tries again", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    url === "/v1/repos"
      ? Promise.resolve(new Response(JSON.stringify({ detail: "The planner is restarting." }), { status: 503, headers: { "Content-Type": "application/json" } }))
      : respond({ issues: [], age_seconds: 0, error: "" }));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <IssuesPicker opened onClose={() => undefined} repos={[]} action="Use these issues" onPick={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const alert = await screen.findByTestId("error-alert");
  expect(alert.textContent).toContain("The repos could not be read: The planner is restarting.");
  expect(alert.textContent).toContain(READS_AGAIN);
});

test("the search field has the focus when the dialog opens", async () => {
  serve({ list: { issues: [], age_seconds: 0, error: "" } });
  const field = open();
  await waitFor(() => expect(document.activeElement).toBe(field));
});
