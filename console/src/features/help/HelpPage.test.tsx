/// <reference types="vite/client" />

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes, matchPath, useLocation } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf, type Access } from "../../access";
import { theme } from "../../theme";
import { buttonLabel } from "../../commands";
import { COMMANDS, FEATURES } from "..";
import { TRUST_LEVELS } from "../../components/TrustLevel";
import { linksIn } from "./HelpPage";
import { feature } from "./index";
import { MOVED, TOPICS, type Block } from "./topics";

function Where() {
  const { pathname, hash } = useLocation();
  return <span data-testid="where">{pathname}{hash}</span>;
}

// Shown to a sysadmin unless the test says who reads: a sysadmin reads every topic.
function show(path: string, access: Access = accessOf({ roles: ["admin"] })) {
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={access}>
        <MemoryRouter initialEntries={[path]}>
          <Where />
          <Routes>{feature.routes.map((r) => <Route key={r.path} path={r.path} element={r.element} />)}</Routes>
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
}

// Every string a block shows.
function words(block: Block): string[] {
  return block.kind === "terms" ? block.items.flat() : block.kind === "steps" || block.kind === "list" ? block.items : [block.text];
}

const SLUGS = new Set(TOPICS.map((t) => t.slug));
const LINKS = TOPICS.flatMap((t) => t.blocks.flatMap(words).flatMap((text) => linksIn(text).map((to) => ({ from: t.slug, to }))));

// The text of the console's own source by its path, tests and Help's own files left out.
const SOURCES = import.meta.glob<string>(["../../**/*.{ts,tsx}", "!../../**/*.test.*", "!./*"], { query: "?raw", import: "default", eager: true });

afterEach(() => {
  delete (Element.prototype as Partial<Element>).scrollIntoView;
});

test("Help is one page in the order a new user needs it, with the sysadmin's topics last", () => {
  show("/help");

  const titles = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
  expect(titles).toEqual(TOPICS.map((t) => t.title));
  expect(titles.slice(0, 6)).toEqual(["What Muxxy is for", "First principles", "What Muxxy does", "Set up your account", "Where issues come from", "Create a goal"]);
  const first = titles.findIndex((title) => title?.startsWith("For the sysadmin"));
  expect(first).toBeGreaterThan(0);
  expect(titles.slice(first).every((title) => title?.startsWith("For the sysadmin"))).toBe(true);
  expect(titles[first - 1]).toBe("For Muxxy devs: work on Muxxy itself");
});

test("the page links to each of its topics, and each topic can be linked to", () => {
  show("/help");

  const links = Array.from(screen.getByTestId("help-sections").querySelectorAll("a"));
  expect(links.map((a) => a.getAttribute("href"))).toEqual(TOPICS.map((t) => `/help#${t.slug}`));
  expect(SLUGS.size).toBe(TOPICS.length);
  for (const t of TOPICS) expect(document.getElementById(t.slug)).toBeTruthy();
});

// The areas each role is served (planner/access_levels.py), of those Help reads.
const DEV = accessOf({ areas: { own_goal: "change", team_goal: "read" } });
const USER = accessOf({ areas: { own_goal: "change", team_goal: "none" } });

test.each([["a Muxxy dev", DEV, true], ["a sysadmin", accessOf({ roles: ["admin"] }), true], ["a regular user", USER, false]] as const)("the topic for Muxxy devs shows to who reads the team's goals: %s", (_who, access, shown) => {
  show("/help", access);
  expect(document.getElementById("muxxy-devs") !== null).toBe(shown);
  expect(within(screen.getByTestId("help-sections")).queryByRole("link", { name: "For Muxxy devs: work on Muxxy itself" }) !== null).toBe(shown);
  expect(screen.queryByText("What you are responsible for") !== null).toBe(shown);
  // Every other topic shows to everyone, but the one on how a dev's level is worked out.
  const sysadmin = access.reads("users");
  expect(document.getElementById("sysadmin-trust") !== null).toBe(sysadmin);
  expect(screen.getAllByRole("heading", { level: 2 })).toHaveLength(TOPICS.length - (shown ? 0 : 1) - (sysadmin ? 0 : 1));
});

test.each([["a Muxxy dev", DEV], ["a regular user", USER]] as const)("the whole Help of %s says nothing of a score or of how a trust level is worked out", (_who, access) => {
  show("/help", access);
  const text = [...document.querySelectorAll("nav, section")].map((part) => part.textContent).join("\n");
  expect(text).toContain("For the sysadmin: users and invitations");
  // The words of the sysadmin's own topic on it, which a sysadmin does read.
  expect(text).not.toMatch(/\bscores?\b|trust record|numbers (that|behind)[^.]*(trust|level)|how often a trusted|mark(ed)? as reverted|back to New/i);
  expect(text).not.toMatch(/spot[- ]check[^.]*\d|\d[^.]*spot[- ]check/i);
  // No link they see leads to a topic they do not.
  const topics = [...document.querySelectorAll('a[href^="/help#"]')].map((a) => a.getAttribute("href")!.split("#")[1]);
  expect(topics.length).toBeGreaterThan(0);
  expect(topics.filter((slug) => !document.getElementById(slug))).toEqual([]);
});

test("a sysadmin's Help says where a dev's score, record and numbers are", () => {
  show("/help");
  const text = document.getElementById("sysadmin-trust")!.textContent ?? "";
  for (const said of ["score", "trust record", "Mark as reverted", "Start over", "numbers that decide a level", "spot check"]) expect(text).toContain(said);
});

test("the topic for Muxxy devs names each level and gives no number, no score and no rule for one", () => {
  const topic = TOPICS.find((t) => t.slug === "muxxy-devs")!;
  const text = [topic.title, ...topic.blocks.flatMap(words)].join("\n");
  for (const { name } of Object.values(TRUST_LEVELS)) expect(text).toContain(name);
  expect(text).not.toMatch(/\d|%|\b(score|share|percent|record)\b|\b(one|two|three|five|ten|half) (in|of|change)/i);
});

test("every link from a topic leads to a topic or to a page of the console", () => {
  expect(LINKS.some(({ to }) => to.startsWith("#"))).toBe(true);
  expect(LINKS.some(({ to }) => to.startsWith("/"))).toBe(true);
  const routes = FEATURES.flatMap((f) => f.routes.map((r) => r.path));
  const broken = LINKS.filter(({ to }) =>
    to.startsWith("#") ? !SLUGS.has(to.slice(1)) : !routes.some((path) => matchPath(path, to.split(/[?#]/)[0])),
  );
  expect(broken).toEqual([]);
});

test("every link is drawn, with no link or code mark left in the words", () => {
  show("/help");
  for (const t of TOPICS) {
    const section = document.getElementById(t.slug)!;
    expect(section.textContent).not.toMatch(/\]\(|`/);
    const drawn = Array.from(section.querySelectorAll("a")).map((a) => a.getAttribute("href"));
    expect(drawn).toEqual(LINKS.filter((l) => l.from === t.slug).map(({ to }) => (to.startsWith("#") ? `/help${to}` : to)));
  }
});

test("every link into Help from the rest of the console leads to a topic", () => {
  // An import of a module under help/ is no link into Help.
  const found = Object.entries(SOURCES).flatMap(([path, text]) => [...text.replace(/^import .*$/gm, "").matchAll(/\/help(?:#|\/)([\w-]+)/g)].map((m) => ({ path, slug: m[1] })));
  // The Task Manager's "How I decide", at least.
  expect(found.map(({ slug }) => slug)).toContain("stuck-tasks");
  expect(found.filter(({ slug }) => !SLUGS.has(slug))).toEqual([]);
});

test("How I decide opens where Help says what the Task Manager does", () => {
  show("/help#stuck-tasks");
  const section = document.getElementById("stuck-tasks")!;
  expect(within(section).getAllByRole("heading", { level: 3 })[0].textContent).toBe("What the Task Manager does");
});

test("a link to another topic goes there, and pressing it again goes there again", () => {
  const scrolled = vi.fn();
  Element.prototype.scrollIntoView = function (this: Element) {
    scrolled(this.id);
  };
  show("/help");
  const link = within(screen.getByTestId("help-sections")).getByText("Budgets and spending");
  fireEvent.click(link);
  expect(screen.getByTestId("where").textContent).toBe("/help#spend-limits");
  fireEvent.click(link);
  expect(scrolled.mock.calls).toEqual([["spend-limits"], ["spend-limits"]]);
});

test("no topic calls the product the meta-harness", () => {
  expect(JSON.stringify(TOPICS)).not.toMatch(/meta-harness/i);
});

test("the left pane has one Help entry, with no list under it", () => {
  expect(feature.nav).toHaveLength(1);
  expect(feature.nav[0].history).toBeUndefined();
});

test("an address from when a topic had its own page opens the one page at that topic", () => {
  show("/help/spend-limits");
  expect(screen.getByTestId("where").textContent).toBe("/help#spend-limits");
});

test.each(["why", "first-principles", "the-goal", "who-is-talking", "stuck-tasks", "spend-limits"])("the address of the old topic %s still opens a topic", (old) => {
  const now = MOVED[old] ?? old;
  expect(SLUGS.has(now)).toBe(true);
  show(`/help#${old}`);
  expect(screen.getByTestId("where").textContent).toBe(`/help#${now}`);
});

test("an old topic's own page opens at the topic that covers it now", () => {
  show("/help/who-is-talking");
  expect(screen.getByTestId("where").textContent).toBe("/help#how-it-works");
});

test("an address that names no topic opens Help at its start", () => {
  show("/help/no-such-topic");
  expect(screen.getByTestId("where").textContent).toBe("/help");
});

// Pause is a goal's button, and a task's page offers Cancel while it is not closed or canceled (moves.CANCELABLE). The
// topics that say what a task's page shows name only the buttons it draws.
test("Help names only the buttons a task's page draws: no Pause", () => {
  const text = (slug: string) => TOPICS.find((t) => t.slug === slug)!.blocks.flatMap(words).join("\n");
  const all = TOPICS.flatMap((t) => t.blocks.flatMap(words)).join("\n");
  expect(all).not.toContain("Pause and Cancel always show");
  expect(all).not.toContain("Pause, Cancel and End the task always show");
  for (const slug of ["spend-limits", "stuck-tasks"]) expect(text(slug)).not.toMatch(/\bPause\b/);
  const retrying = TOPICS.flatMap((t) => t.blocks).flatMap((b) => (b.kind === "terms" ? b.items : [])).find(([name]) => name === "The Task Manager is about to retry a failed task");
  expect(retrying?.[1]).not.toMatch(/\bCancel\b[^.]*\bshows?\b/);
  // While the Task Manager is about to raise a held task's limit, the buttons Help names are ones the console draws.
  expect(text("spend-limits")).toContain("End the task and Cancel task still show.");
  // A button's words are its own (label="…") or its command's (commands.ts buttonLabel).
  const drawn = (label: string) => Object.values(SOURCES).some((source) => source.includes(`label="${label}"`)) || COMMANDS.some((command) => buttonLabel(command) === label);
  for (const label of ["End the task", "Cancel task"]) expect(drawn(label), label).toBe(true);
});

test("the goal's tabs topic names the five tabs", () => {
  const topic = TOPICS.find((t) => t.slug === "goal-tabs");
  expect(topic).toBeDefined();
  const terms = topic!.blocks.find((b) => b.kind === "terms");
  expect(terms?.kind === "terms" ? terms.items.map(([name]) => name) : []).toEqual(["Overview", "Plan", "Work", "Spend", "Settings"]);
});

test("Help names Change goal where it used to name the goal's Settings tab", () => {
  const all = JSON.stringify(TOPICS);
  expect(all).toContain("Change goal opens its steps, filled in.");
  expect(all).toContain("Change goal changes the goal.");
  expect(all).toContain("You can change it later with Change goal.");
  expect(all).not.toContain("goal's Settings tab");
});

test("Which document? in Help says document, never spec, as New goal's step 3 does", () => {
  const terms = TOPICS.flatMap((t) => t.blocks).flatMap((b) => (b.kind === "terms" ? b.items : []));
  const [, text] = terms.find(([term]) => term === "Which document?") ?? ["", ""];
  expect(text).toContain("if its description is the document. As soon as you choose the document,");
  expect(text).not.toMatch(/\bspec\b/);
});

test("Help's New goal topic calls a goal's document a document, never a spec", () => {
  const topic = TOPICS.find((t) => t.blocks.some((b) => b.kind === "heading" && b.text.startsWith("Step 3:")));
  const words = JSON.stringify(topic?.blocks ?? []);
  expect(words).toContain("Step 3: Issues, document or description");
  expect(words).toContain("Muxxy reviews a document before it plans it.");
  expect(words).not.toMatch(/\bspec('s)?\b/);
});

// vitest empties a stylesheet imported as text, so the file is read from disk.
const nodeProcess = (globalThis as unknown as { process: { getBuiltinModule: (id: string) => { readFileSync: (path: string, enc: string) => string } } }).process;
const css = nodeProcess.getBuiltinModule("node:fs").readFileSync("src/styles.css", "utf8");

// jsdom draws no styles, so the phone rules are read from styles.css, below Mantine's sm (48em).
test("on a phone the Help logo is at most a third of the screen tall and the wordmark fits its width", () => {
  const phone = css.slice(css.indexOf("@media (max-width: 47.99em)"));
  expect(phone).toMatch(/\.splash\[data-where="help"\] \.splash-octopus \{[^}]*max-height: 33\.333vh/);
  expect(phone).toMatch(/\.splash-wordmark \{[^}]*max-width: 100%/);
});

