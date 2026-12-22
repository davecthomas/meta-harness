import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { ReposView } from "./ReposView";
import { theme } from "../../theme";

// Configuration, Repositories is the one place a repository is added, removed and edited. Each change stages.

afterEach(() => vi.unstubAllGlobals());

const ONE = ["https://github.com/apps/x/installations/new"];

function show(repos: Record<string, unknown>, original = repos, urls: string[] = ONE) {
  const staged: [string[], unknown][] = [];
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(
      new Response(
        JSON.stringify(
          url === "/v1/repos/available"
            ? { repos: [{ name: "o/a", private: false }, { name: "o/b", private: true }], install_urls: urls }
            : {},
        ),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    ),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter><ReposView staging={{ document: { repos }, original: { repos: original }, stage: (path, value) => staged.push([path as string[], value]), reasons: () => [] }} /></MemoryRouter>
    </MantineProvider>,
  );
  return staged;
}

test("with no repository it says nothing can run yet, and one is added here from the App's repositories", async () => {
  const staged = show({});

  expect(within(screen.getByTestId("no-repos")).getByText(/nothing can run until there is one/)).toBeTruthy();
  const button = await screen.findByRole("link", { name: "Add an organization" });
  expect(button.getAttribute("href")).toBe(ONE[0]);
  expect(button.getAttribute("target")).toBe("_blank");
  expect(screen.queryByText(/A repository that is not offered/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Add repository" }));
  const dialog = within(await screen.findByRole("dialog"));
  const [select] = dialog.getAllByLabelText(/Repository/, { selector: "input" });
  fireEvent.click(select);
  fireEvent.click(await screen.findByRole("option", { name: "o/b", hidden: true }));
  fireEvent.change(dialog.getByLabelText(/Default acceptance checks/), { target: { value: "uv sync\n\nuv run pytest -q\n" } });
  fireEvent.click(dialog.getByRole("button", { name: "Add" }));

  expect(staged).toEqual([[["repos", "o/b"], { default_checks: ["uv sync", "uv run pytest -q"] }]]);
});

test("a listed repository is removed here, one already listed is not offered again, and a staged one says so", async () => {
  const staged = show({ "o/a": { default_checks: ["make test"] }, "o/b": { default_checks: [] } }, { "o/a": { default_checks: ["make test"] } });

  expect(within(screen.getByTestId("repo-o/b")).getAllByText("not saved").length).toBeGreaterThan(0);
  expect(within(screen.getByTestId("repo-o/a")).queryByText("not saved")).toBeNull();
  fireEvent.click(within(screen.getByTestId("rows-table")).getByRole("button", { name: "Remove o/a" }));
  expect(staged).toEqual([[["repos", "o/a"], undefined]]);

  fireEvent.click(screen.getByRole("button", { name: "Add repository" }));
  expect(await screen.findByText(/Every repository the App is installed on is listed already/)).toBeTruthy();
});

test("a repo's deploy check is picked from the checks on its default branch, and one that no longer runs is marked", async () => {
  const staged: [string[], unknown][] = [];
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(
      new Response(JSON.stringify(url === "/v1/repos/o/r/checks" ? { repo: "o/r", checks: ["deploy to Google Cloud", "tests"] } : { repos: [], install_urls: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
  const repos = { "o/r": { default_checks: [], deploy_check: "old deploy" } };
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter><ReposView staging={{ document: { repos }, original: { repos }, stage: (path, value) => staged.push([path as string[], value]), reasons: () => [] }} /></MemoryRouter>
    </MantineProvider>,
  );
  const row = within(screen.getByTestId("repo-o/r"));
  expect(await row.findByText("old deploy (did not run on the newest commit)")).toBeTruthy();
  fireEvent.click(row.getByText("old deploy (did not run on the newest commit)"));
  fireEvent.click(await screen.findByRole("option", { name: "deploy to Google Cloud", hidden: true }));
  await vi.waitFor(() => expect(staged).toContainEqual([["repos", "o/r", "deploy_check"], "deploy to Google Cloud"]));
});

test("when a repo's checks cannot be read, the deploy check says why and takes a typed name", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(
      url === "/v1/repos/o/r/checks"
        ? new Response(JSON.stringify({ detail: "could not read o/r's checks: GitHub answered 502. Type the check's name instead" }), { status: 502, headers: { "Content-Type": "application/json" } })
        : new Response(JSON.stringify({ repos: [], install_urls: [] }), { status: 200, headers: { "Content-Type": "application/json" } }),
    ),
  );
  const repos = { "o/r": { default_checks: [] } };
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter><ReposView staging={{ document: { repos }, original: { repos }, stage: () => undefined, reasons: () => [] }} /></MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findAllByTestId("deploy-check-unread-o/r"))[0].textContent).toContain("Type the check's name instead");
});

test("on a phone each repository is a card with its values and its Remove button", async () => {
  const staged = show({ "o/a": { default_checks: ["make test"], deploy_check: "deploy" }, "o/b": {} });

  const card = within(await screen.findByTestId("card-o/a"));
  expect(card.getByText("o/a")).toBeTruthy();
  expect(card.getByText("make test")).toBeTruthy();
  expect(card.getByText("Default acceptance checks")).toBeTruthy();
  expect(card.getByText("Deploy job")).toBeTruthy();
  expect(within(screen.getByTestId("card-o/b")).getByRole("button", { name: "Remove o/b" })).toBeTruthy();
  fireEvent.click(card.getByRole("button", { name: "Remove o/a" }));
  expect(staged).toEqual([[["repos", "o/a"], undefined]]);
});

// A repo's own File headers and theme labels, in its entry. One left out gets the deployment's, which the field shows.
const DEPLOYMENT = { "o/a": { file_headers: true, themes: [{ label: "console", paths: ["console/src"] }], default_theme: "backend" } };

// What the last showOwn read, by address.
let asked: string[] = [];

function showOwn(entry: Record<string, unknown>) {
  const staged: [string[], unknown][] = [];
  asked = [];
  const trackers = { default: "jira", trackers: [{ scheme: "github", goal_defaults: {} }, { scheme: "jira", goal_defaults: { project: "VL" } }] };
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const body = url === "/v1/trackers" ? trackers : { labels: [] };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const repos = { "o/a": { default_checks: ["pytest"], ...entry } };
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ReposView asDeployment={DEPLOYMENT} staging={{ document: { repos }, original: { repos }, stage: (path, value) => staged.push([path as string[], value]), reasons: () => [] }} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return staged;
}

test("a repo's file headers are on, off, or as the deployment, and a change keeps the rest of its entry", async () => {
  const staged = showOwn({});
  expect(screen.getAllByText("As the deployment (on)").length).toBeGreaterThan(0);
  fireEvent.click(screen.getAllByRole("button", { name: "Edit File headers of o/a" })[0]);
  fireEvent.click(await screen.findByRole("option", { name: "Off", hidden: true }));
  await screen.findAllByText("As the deployment (on)");
  expect(staged).toEqual([[["repos", "o/a"], { default_checks: ["pytest"], file_headers: false }]]);
});

// The themes editor of the repo's row in the table, opened.
async function editThemes() {
  const row = within(screen.getByTestId("repo-o/a"));
  fireEvent.click(row.getByRole("button", { name: "Edit Theme labels of o/a" }));
  await row.findByRole("button", { name: "Add theme" });
  return row;
}

// Leaving the editor commits what it holds.
function leave(row: ReturnType<typeof within>) {
  const box = row.getByRole("button", { name: "Add theme" }).closest('[role="presentation"]') as HTMLElement;
  fireEvent.blur(box, { relatedTarget: null });
}

test("a repo with no themes of its own shows the deployment's, and a save that changes nothing copies nothing in", async () => {
  const staged = showOwn({});
  const row = within(screen.getByTestId("repo-o/a"));
  expect(row.getByText("The deployment's, from config/theme_labels.json")).toBeTruthy();
  expect(row.getByText("console")).toBeTruthy();
  leave(await editThemes());
  await row.findByText("The deployment's, from config/theme_labels.json");
  expect(staged).toEqual([]);
});

test("a theme added in the editor makes the themes the repo's own, and Use the deployment's leaves them out again", async () => {
  const staged = showOwn({});
  let row = await editThemes();
  fireEvent.click(row.getByRole("button", { name: "Remove theme 1 of o/a" }));
  fireEvent.click(row.getByRole("button", { name: "Add theme" }));
  fireEvent.change(row.getByLabelText("Label of theme 1 of o/a", { selector: "input" }), { target: { value: "planner" } });
  const paths = row.getByLabelText("Paths of theme 1 of o/a", { selector: "input" });
  // The input takes typing only while it has the focus, as a person's typing does.
  act(() => paths.focus());
  fireEvent.change(paths, { target: { value: "src/planner" } });
  fireEvent.keyDown(paths, { key: "Enter" });
  leave(row);
  await waitFor(() => expect(staged.length).toBe(1));
  expect(staged[0]).toEqual([["repos", "o/a"], { default_checks: ["pytest"], themes: [{ label: "planner", paths: ["src/planner"] }], default_theme: "backend" }]);
  cleanup();

  const back = showOwn({ themes: [{ label: "planner", paths: ["src"] }], default_theme: "other" });
  expect(within(screen.getByTestId("repo-o/a")).queryByText("The deployment's, from config/theme_labels.json")).toBeNull();
  row = await editThemes();
  fireEvent.click(row.getByRole("button", { name: "Use the deployment's" }));
  leave(row);
  await waitFor(() => expect(back).toEqual([[["repos", "o/a"], { default_checks: ["pytest"] }]]));
});

test("a theme with no label or no paths is not staged, and the editor says what to fix", async () => {
  const staged = showOwn({});
  const row = await editThemes();
  fireEvent.click(row.getByRole("button", { name: "Add theme" }));
  leave(row);
  expect(await row.findByText("Give each theme a label and at least one path, or remove it.")).toBeTruthy();
  expect(staged).toEqual([]);
});

test("the theme label fields read the labels of the repo's own tracker, else the default one with its project", async () => {
  showOwn({ tracker: "github" });
  await editThemes();
  await waitFor(() => expect(asked.some((url) => url.startsWith("/v1/labels"))).toBe(true));
  expect(asked.filter((url) => url.startsWith("/v1/labels")).every((url) => new URLSearchParams(url.split("?")[1]).get("tracker") === "github")).toBe(true);
  cleanup();

  showOwn({});
  await editThemes();
  await waitFor(() => expect(asked.some((url) => url.startsWith("/v1/labels"))).toBe(true));
  const query = new URLSearchParams(asked.find((url) => url.startsWith("/v1/labels"))!.split("?")[1]);
  expect(query.get("tracker")).toBe("jira");
  expect(JSON.parse(query.get("settings") ?? "{}")).toEqual({ project: "VL" });
});

test("with two App links the button opens a menu with one item per App page", async () => {
  show({}, {}, [ONE[0], "https://github.com/apps/y/installations/new"]);

  fireEvent.click(await screen.findByRole("button", { name: "Add an organization" }));
  const items = await screen.findAllByRole("menuitem");
  expect(items.map((i) => i.textContent)).toEqual(["github.com/apps/x", "github.com/apps/y"]);
  expect(items[1].getAttribute("href")).toBe("https://github.com/apps/y/installations/new");
});

test("the dialog says how to add a repository the App cannot reach, and the field says so when nothing matches", async () => {
  show({});

  fireEvent.click(await screen.findByRole("button", { name: "Add repository" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText(/Missing a repository\?/)).toBeTruthy();
  expect(dialog.getByRole("link", { name: "Install the App" }).getAttribute("href")).toBe(ONE[0]);
  await screen.findByRole("option", { name: "o/a", hidden: true });
  const [select] = dialog.getAllByLabelText(/Repository/, { selector: "input" });
  act(() => select.focus());
  fireEvent.change(select, { target: { value: "zzz" } });
  await waitFor(() => expect((select as HTMLInputElement).value).toBe("zzz"));
  expect(await screen.findByText(/The GitHub App can't reach a repository with that name/, undefined, { timeout: 3000 })).toBeTruthy();
});

test("with no install link none of the three shows", async () => {
  show({}, {}, []);

  fireEvent.click(await screen.findByRole("button", { name: "Add repository" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(screen.queryByText("Add an organization")).toBeNull();
  expect(dialog.queryByText(/Missing a repository\?/)).toBeNull();
  await screen.findByRole("option", { name: "o/a", hidden: true });
  const [select] = dialog.getAllByLabelText(/Repository/, { selector: "input" });
  act(() => select.focus());
  fireEvent.change(select, { target: { value: "zzz" } });
  await waitFor(() => expect((select as HTMLInputElement).value).toBe("zzz"));
  expect(await screen.findByText("No repo has that name.", undefined, { timeout: 3000 })).toBeTruthy();
});
