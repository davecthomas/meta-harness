// Created by Muxxy in run t-246354df5e84:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { AccessProvider, accessOf, type Access } from "../../access";
import { RepoPick } from "./RepoPick";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function show(viewer: Access) {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({}), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={viewer}>
        <MemoryRouter>
          <RepoPick offered={[]} value={[]} onChange={() => undefined} />
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
}

test("with no repos, a viewer who changes the repositories is offered Change", () => {
  show(accessOf({ areas: { repos: "change" } }));
  expect(screen.getByRole("link", { name: "Change the listed repositories" }).getAttribute("href")).toBe("/config?kind=repos");
});

test("with no repos, a viewer who only reads the repositories is offered See", () => {
  show(accessOf({ areas: { repos: "read" } }));
  expect(screen.getByRole("link", { name: "See the listed repositories" }).getAttribute("href")).toBe("/config?kind=repos");
  expect(screen.queryByText(/Change/)).toBeNull();
});

test("with no repos, a viewer with no access to the repositories sees no link", () => {
  show(accessOf({ areas: {} }));
  expect(screen.getByTestId("no-repos")).toBeTruthy();
  expect(screen.queryByTestId("config-link")).toBeNull();
});
