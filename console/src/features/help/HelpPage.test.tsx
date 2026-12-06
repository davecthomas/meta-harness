/// <reference types="vite/client" />

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes, matchPath, useLocation } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { FEATURES } from "..";
import { linksIn } from "./HelpPage";
import { feature } from "./index";
import { MOVED, TOPICS, type Block } from "./topics";

function Where() {
  const { pathname, hash } = useLocation();
  return <span data-testid="where">{pathname}{hash}</span>;
}

function show(path: string) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>
        <Where />
        <Routes>{feature.routes.map((r) => <Route key={r.path} path={r.path} element={r.element} />)}</Routes>
      </MemoryRouter>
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

  const titles = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
  expect(titles).toEqual(TOPICS.map((t) => t.title));
  expect(titles.slice(0, 6)).toEqual(["What Muxxy is for", "First principles", "What Muxxy does", "Set up your account", "Where issues come from", "Create a goal"]);
  const first = titles.findIndex((title) => title?.startsWith("For the sysadmin"));
  expect(first).toBeGreaterThan(0);
  expect(titles.slice(first).every((title) => title?.startsWith("For the sysadmin"))).toBe(true);
});

test("the page links to each of its topics, and each topic can be linked to", () => {
  show("/help");

  const links = Array.from(screen.getByTestId("help-sections").querySelectorAll("a"));
  expect(links.map((a) => a.getAttribute("href"))).toEqual(TOPICS.map((t) => `/help#${t.slug}`));
  expect(SLUGS.size).toBe(TOPICS.length);
  for (const t of TOPICS) expect(document.getElementById(t.slug)).toBeTruthy();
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
  const found = Object.entries(SOURCES).flatMap(([path, text]) => [...text.matchAll(/\/help(?:#|\/)([\w-]+)/g)].map((m) => ({ path, slug: m[1] })));
  // The Task Manager's "How I decide", at least.
  expect(found.map(({ slug }) => slug)).toContain("stuck-tasks");
  expect(found.filter(({ slug }) => !SLUGS.has(slug))).toEqual([]);
});

test("How I decide opens where Help says what the Task Manager does", () => {
  show("/help#stuck-tasks");
  const section = document.getElementById("stuck-tasks")!;
  expect(within(section).getAllByRole("heading", { level: 4 })[0].textContent).toBe("What the Task Manager does");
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

test("the goal's tabs topic names the five tabs", () => {
  const topic = TOPICS.find((t) => t.slug === "goal-tabs");
  expect(topic).toBeDefined();
  const terms = topic!.blocks.find((b) => b.kind === "terms");
  expect(terms?.kind === "terms" ? terms.items.map(([name]) => name) : []).toEqual(["Overview", "Plan", "Work", "Spend", "Settings"]);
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

test("Help's inline code carries the phone wrapping class", () => {
  expect(css).toMatch(/\.mh-help-code \{ overflow-wrap: anywhere; \}/);
  show("/help");
  const code = document.querySelectorAll("code");
  expect(code.length).toBeGreaterThan(0);
  code.forEach((c) => expect(c.classList.contains("mh-help-code")).toBe(true));
});
