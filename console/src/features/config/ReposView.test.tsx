import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { ReposView } from "./ReposView";
import { theme } from "../../theme";

// Configuration, Repositories is the one place a repository is added, removed and edited. Each change stages.

afterEach(() => vi.unstubAllGlobals());

function show(repos: Record<string, unknown>, original = repos) {
  const staged: [string[], unknown][] = [];
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(
      new Response(
        JSON.stringify(
          url === "/v1/repos/available"
            ? { repos: [{ name: "o/a", private: false }, { name: "o/b", private: true }], install_urls: ["https://github.com/apps/x/installations/new"] }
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
  expect(await screen.findByRole("link", { name: "install the App" })).toBeTruthy();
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
