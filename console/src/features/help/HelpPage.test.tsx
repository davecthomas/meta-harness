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
import { addressOf, linksIn, opens } from "./HelpPage";
import { feature } from "./index";
import { MOVED, TOPICS, type Block } from "./topics";
import { OPENING, SECTIONS, sectionOf } from "./sections";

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

// Every page of Help at once: /help and each section's page, for the tests that read every topic as drawn.
function showAll(access: Access = accessOf({ roles: ["admin"] })) {
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={access}>
        {["/help", ...SECTIONS.map((s) => `/help/${s.slug}`)].map((path) => (
          <MemoryRouter key={path} initialEntries={[path]}>
            <Routes>{feature.routes.map((r) => <Route key={r.path} path={r.path} element={r.element} />)}</Routes>
          </MemoryRouter>
        ))}
      </AccessProvider>
    </MantineProvider>,
  );
}

const CLOSED = TOPICS.filter((t) => OPENING.includes(t.slug));
const IN_SECTIONS = TOPICS.filter((t) => !OPENING.includes(t.slug));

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

test("sections.ts lists the 14 sections in order, and each topic but the opening three is in exactly one", () => {
  expect(SECTIONS.map((s) => s.slug)).toEqual([
    "get-started", "create-a-goal", "plans-and-approvals", "issues", "follow-the-work", "reviews-and-merging", "when-something-goes-wrong",
    "talk", "budgets-and-spending", "repos-and-performance", "for-muxxy-devs", "setup-and-users", "models-and-configuration", "health-and-logs",
  ]);
  expect(SECTIONS.slice(-3).map((s) => s.group)).toEqual(["For sysadmins", "For sysadmins", "For sysadmins"]);
  expect(SECTIONS.slice(0, -3).every((s) => s.group === undefined)).toBe(true);
  expect(OPENING.every((slug) => SLUGS.has(slug))).toBe(true);
  for (const t of IN_SECTIONS) expect(SECTIONS.filter((s) => s.topics.includes(t.slug)).map((s) => s.slug), t.slug).toHaveLength(1);
  for (const slug of SECTIONS.flatMap((s) => s.topics)) expect(IN_SECTIONS.map((t) => t.slug)).toContain(slug);
});

test("/help shows the three opening topics and a Contents list with a link to each section and topic", () => {
  show("/help");
  expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([...CLOSED.map((t) => t.title), "Contents"]);
  expect(CLOSED.map((t) => t.slug)).toEqual(["why", "first-principles", "how-it-works"]);
  const hrefs = Array.from(screen.getByTestId("help-sections").querySelectorAll("a")).map((a) => a.getAttribute("href"));
  expect(hrefs).toEqual(SECTIONS.flatMap((s) => [`/help/${s.slug}`, ...s.topics.map((t) => `/help/${s.slug}#${t}`)]));
});

test("/help/create-a-goal has its name as the h1 and title, and no second heading for its one topic", () => {
  show("/help/create-a-goal");
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Create a goal");
  expect(document.title).toBe("Help: Create a goal \u00b7 Muxxy");
  expect(screen.queryAllByRole("heading", { level: 2 }).filter((h) => h.textContent === TOPICS.find((t) => t.slug === "new-goal")!.title)).toEqual([]);
  expect(document.getElementById("new-goal")).toBeTruthy();
});

test("/help/get-started lists its topics as links at the top, each under a heading", () => {
  show("/help/get-started");
  const links = Array.from(screen.getByTestId("help-topics").querySelectorAll("a")).map((a) => a.getAttribute("href"));
  expect(links).toEqual(["set-up", "settings", "github-admins"].map((t) => `/help/get-started#${t}`));
  expect(screen.getAllByRole("heading", { level: 2 })).toHaveLength(3);
});

test("each topic can be linked to, and no slug is used twice", () => {
  expect(SLUGS.size).toBe(TOPICS.length);
  showAll();
  for (const t of TOPICS) expect(document.getElementById(t.slug), t.slug).toBeTruthy();
});

// The areas each role is served (access_levels.py), of those Help reads: its topics' areas and the Configuration
// kinds its links lead to. A user reads none of the four kinds about harness profiles.
const SETTINGS = { trackers: "read", planning: "read", task_policy: "read", advanced: "read" } as const;
const DEV = accessOf({ areas: { own_goal: "change", team_goal: "read", ...SETTINGS, system_health: "read", ai_models: "read", tiers: "read", profiles: "read", skills: "read" } });
const USER = accessOf({ areas: { own_goal: "change", team_goal: "none", ...SETTINGS } });

test.each([["a Muxxy dev", DEV, true], ["a sysadmin", accessOf({ roles: ["admin"] }), true], ["a regular user", USER, false]] as const)("the section for Muxxy devs shows to who reads the team's goals: %s", (_who, access, shown) => {
  show("/help", access);
  expect(within(screen.getByTestId("help-sections")).queryByRole("link", { name: "For Muxxy devs" }) !== null).toBe(shown);
  expect(within(screen.getByTestId("help-sections")).queryByRole("link", { name: "For Muxxy devs: work on Muxxy itself" }) !== null).toBe(shown);
  // Every other section shows to everyone, but the sysadmin's trust topic, and the two topics on the pages about
  // harness profiles, which show to who can open those pages.
  const sysadmin = access.reads("users");
  const profiles = access.reads("profiles");
  expect(within(screen.getByTestId("help-sections")).queryByRole("link", { name: /^For the sysadmin: how far a Muxxy dev is trusted/ }) !== null).toBe(sysadmin);
  expect(within(screen.getByTestId("help-sections")).queryByRole("link", { name: "For the sysadmin: AI models" }) !== null).toBe(profiles);
  expect(within(screen.getByTestId("help-sections")).queryByRole("link", { name: "For the sysadmin: harness profiles and skills" }) !== null).toBe(profiles);
  expect(within(screen.getByTestId("help-sections")).getAllByRole("link")).toHaveLength(
    SECTIONS.length + IN_SECTIONS.length - (shown ? 0 : 2) - (sysadmin ? 0 : 1) - (profiles ? 0 : 2),
  );
});

test.each([["a Muxxy dev", DEV, true], ["a regular user", USER, false]] as const)("/help/for-muxxy-devs opens the topic only for who reads the team's goals: %s", (_who, access, shown) => {
  show("/help/for-muxxy-devs", access);
  expect(screen.getByTestId("where").textContent).toBe(shown ? "/help/for-muxxy-devs" : "/help");
  expect(screen.queryByText("What you are responsible for") !== null).toBe(shown);
});

test.each([["a Muxxy dev", DEV], ["a regular user", USER]] as const)("the whole Help of %s says nothing of a score or of how a trust level is worked out", (_who, access) => {
  showAll(access);
  const text = [...document.querySelectorAll("nav, section")].map((part) => part.textContent).join("\n");
  expect(text).toContain("For the sysadmin: users and invitations");
  // The words of the sysadmin's own topic on it, which a sysadmin does read.
  expect(text).not.toMatch(/\bscores?\b|trust record|numbers (that|behind)[^.]*(trust|level)|how often a trusted|mark(ed)? as reverted|back to New/i);
  expect(text).not.toMatch(/spot[- ]check[^.]*\d|\d[^.]*spot[- ]check/i);
  // No link they see leads to a topic they do not.
  const topics = [...document.querySelectorAll('a[href^="/help"][href*="#"]')].map((a) => a.getAttribute("href")!.split("#")[1]);
  expect(topics.length).toBeGreaterThan(0);
  expect(topics.filter((slug) => !document.getElementById(slug))).toEqual([]);
});

// The pages a regular user cannot open: the four Configuration kinds about harness profiles.
const ABOUT_PROFILES = /[?&]kind=(ai_models|tiers|profiles|skills)\b/;

test("a regular user's whole Help names no harness profile and links to no page they cannot open", () => {
  showAll(USER);
  const text = [...document.querySelectorAll("nav, section")].map((part) => part.textContent).join("\n");
  expect(text).toContain("For the sysadmin: the rest of Configuration");
  expect(text).not.toMatch(/harness profile/i);
  expect(text).not.toMatch(/\bopen AI models\b/i);
  const links = [...document.querySelectorAll("a")].map((a) => a.getAttribute("href") ?? "");
  expect(links.filter((href) => ABOUT_PROFILES.test(href))).toEqual([]);
  // A link to a page they read stays a link, and one to a page they cannot open is its words alone.
  expect(links).toContain("/config?kind=trackers");
  expect(links.filter((href) => href.includes("kind=system_health"))).toEqual([]);
  expect(text).toContain("A sysadmin chooses the reviewers in AI models.");
});

test.each([["a Muxxy dev", DEV], ["a sysadmin", accessOf({ roles: ["admin"] })]] as const)("the Help of %s has the topics on AI models, harness profiles and skills, with their links", (_who, access) => {
  showAll(access);
  expect(document.getElementById("sysadmin-models")).toBeTruthy();
  expect(document.getElementById("sysadmin-agents")!.textContent).toContain("add it to a harness profile");
  const links = [...document.querySelectorAll("a")].map((a) => a.getAttribute("href") ?? "");
  for (const kind of ["ai_models", "profiles", "skills"]) expect(links, kind).toContain(`/config?kind=${kind}`);
});

test("a link in a topic opens for who reads where it leads: a topic with an area, or a Configuration kind", () => {
  const reads = (area: string) => area === "trackers";
  expect(opens("/config?kind=trackers", reads)).toBe(true);
  expect(opens("/config?kind=profiles", reads)).toBe(false);
  expect(opens("/config?kind=advanced&field=default_overage_percent", reads)).toBe(false);
  expect(opens("#sysadmin-models", reads)).toBe(false);
  expect(opens("#sysadmin-configuration", reads)).toBe(true);
  expect(opens("/sysadmin/logs", reads)).toBe(true);
});

test("a sysadmin's Help says where a dev's score, record and numbers are", () => {
  show("/help/setup-and-users");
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
  showAll();
  for (const t of TOPICS) {
    const section = document.getElementById(t.slug)!;
    expect(section.textContent).not.toMatch(/\]\(|`/);
    const drawn = Array.from(section.querySelectorAll("a")).map((a) => a.getAttribute("href"));
    expect(drawn).toEqual(LINKS.filter((l) => l.from === t.slug).map(({ to }) => addressOf(to)));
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
  expect(screen.getByTestId("where").textContent).toBe("/help/when-something-goes-wrong#stuck-tasks");
  const section = document.getElementById("stuck-tasks")!;
  expect(within(section).getAllByRole("heading", { level: 2 })[0].textContent).toBe("What the Task Manager does");
});

test("a link to another topic goes there, and pressing it again goes there again", () => {
  const scrolled = vi.fn();
  Element.prototype.scrollIntoView = function (this: Element) {
    scrolled(this.id);
  };
  show("/help/get-started");
  const link = Array.from(screen.getByTestId("help-topics").querySelectorAll("a"))[1];
  fireEvent.click(link);
  expect(screen.getByTestId("where").textContent).toBe("/help/get-started#settings");
  fireEvent.click(link);
  expect(scrolled.mock.calls).toEqual([["settings"], ["settings"]]);
});

test("no topic calls the product the meta-harness", () => {
  expect(JSON.stringify(TOPICS)).not.toMatch(/meta-harness/i);
});

test("the left pane has one Help entry, with the list of sections under it", () => {
  expect(feature.nav).toHaveLength(1);
  expect(feature.nav[0].history).toBeDefined();
});

test.each([
  ["/help#spend-limits", "/help/budgets-and-spending#spend-limits"],
  ["/help/spend-limits", "/help/budgets-and-spending#spend-limits"],
  ["/help#why", "/help#why"],
  ["/help#first-principles", "/help#first-principles"],
  ["/help#how-it-works", "/help#how-it-works"],
  ["/help/no-such-thing", "/help"],
  ["/help/issues", "/help/issues"],
  ...Object.entries(MOVED).flatMap(([old, now]) => [`/help#${old}`, `/help/${old}`].map((from) => [from, addressOf(`#${now}`)])),
  ["/help/talk-and-agent-chat#agent-chat", "/help/talk#talk"],
])("the address %s lands on %s", (from, to) => {
  show(from);
  const where = screen.getByTestId("where").textContent;
  expect(where).toBe(to);
});

test("/help/issues shows the Issues section, and an unknown address shows /help", () => {
  show("/help/issues");
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Issues");
  expect(document.getElementById("issues")).toBeTruthy();
});

test("/help/no-such-thing shows Help", () => {
  show("/help/no-such-thing");
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Help");
  expect(screen.getByText("Contents")).toBeTruthy();
});

test("every #slug link in a topic resolves to the page that holds that topic", () => {
  for (const { to } of LINKS.filter((l) => l.to.startsWith("#"))) {
    const slug = to.slice(1);
    const section = sectionOf(slug);
    expect(addressOf(to), to).toBe(section ? `/help/${section.slug}${to}` : `/help${to}`);
    expect(section !== undefined || OPENING.includes(slug), slug).toBe(true);
  }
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

