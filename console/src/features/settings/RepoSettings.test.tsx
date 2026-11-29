import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { UserSettings } from "../../api";
import { theme } from "../../theme";
import { RepoSettings } from "./RepoSettings";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const SETTINGS = {
  planner: { repos: [], modality: "fix", latitude: null, max_usd: null, auto_merge: false },
  overrides: { voice: { tone: null, detail: null }, budgets: { small: null, medium: null, large: null }, planning: { max_usd: null, max_unasked_usd: null }, models: {}, repos: {} },
  appearance: "system",
  notifications: false,
} as unknown as UserSettings;

function show(checks: string[] | null) {
  const saved: UserSettings[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    if (String(url).endsWith("/checks")) {
      return Promise.resolve(
        checks === null
          ? new Response(JSON.stringify({ detail: "could not read o/app's checks" }), { status: 502, headers: { "Content-Type": "application/json" } })
          : new Response(JSON.stringify({ repo: "o/app", checks }), { status: 200, headers: { "Content-Type": "application/json" } }),
      );
    }
    return Promise.resolve(new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const save = (change: (s: UserSettings) => UserSettings) => {
    saved.push(change(saved.at(-1) ?? SETTINGS));
    return Promise.resolve(null);
  };
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter>
        <RepoSettings settings={SETTINGS} repos={["o/App"]} defaults={{ "o/app": { default_checks: ["make test"], deploy_check: "deploy" } }} save={save} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return saved;
}

test("a repo shows the registry's checks as the default, and a user picks their own deploy check from the checks that ran", async () => {
  const saved = show(["build", "ship"]);
  const section = await screen.findByTestId("my-repo-settings");
  expect(section.textContent).toContain("make test, the default");
  await waitFor(() => expect(section.textContent).toContain("deploy, the default"));

  fireEvent.click(await screen.findByRole("button", { name: "Edit Deploy check of o/App" }));
  fireEvent.click(await screen.findByRole("option", { name: "ship", hidden: true }));
  await waitFor(() => expect(saved).toHaveLength(1));
  // Kept by the repo's name in lower case, as the registry reads names.
  expect(saved[0].overrides.repos).toEqual({ "o/app": { default_checks: null, deploy_check: "ship" } });
});

test("when the repo's checks cannot be read, the field says why and takes a typed name", async () => {
  show(null);
  expect((await screen.findByTestId("my-deploy-check-unread")).textContent).toContain("could not read o/app's checks");
});
