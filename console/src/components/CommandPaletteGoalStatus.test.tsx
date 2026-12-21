// The palette's goals read their status as every other page does (goalStatus): a goal that stopped after its plan
// reads Planned, from the ending the planner serves with each goal it finds.
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { forgetNeeds } from "../features/overview/needsYou";
import { theme } from "../theme";
import { CommandPalette } from "./CommandPalette";
import { AccessProvider, accessOf } from "../access";

afterEach(() => {
  vi.unstubAllGlobals();
  forgetNeeds();
});

test("a goal the palette finds that stopped after its plan reads Planned", async () => {
  const goals = [
    { id: "g-1", title: "Export the data", status: "paused", started_at: "2026-12-01T00:00:00Z", stage: "plan", ending: "planned" },
    { id: "g-2", title: "Export the logs", status: "paused", started_at: null, stage: "plan", ending: null },
  ];
  vi.stubGlobal("fetch", () =>
    Promise.resolve(new Response(JSON.stringify({ goals, tasks: [] }), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/"]}>
        <AccessProvider value={accessOf({ roles: [] })}><CommandPalette /></AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  fireEvent.change(await screen.findByLabelText("Search the console"), { target: { value: "export" } });

  expect(await screen.findByText("Planned.")).toBeTruthy();
  expect(screen.getByText("Not started.")).toBeTruthy();
  expect(screen.queryByText("Paused.")).toBeNull();
});

test("a goal the palette finds that was accepted with findings open reads the planner's words for it", async () => {
  const goals = [
    { id: "g-3", title: "Export the files", status: "paused", started_at: "2026-12-01T00:00:00Z", stage: "review", ending: "accepted", ending_said: "Accepted with 2 open findings" },
  ];
  vi.stubGlobal("fetch", () =>
    Promise.resolve(new Response(JSON.stringify({ goals, tasks: [] }), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/"]}>
        <AccessProvider value={accessOf({ roles: [] })}><CommandPalette /></AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  fireEvent.change(await screen.findByLabelText("Search the console"), { target: { value: "export" } });

  expect(await screen.findByText("Accepted with 2 open findings.")).toBeTruthy();
  expect(screen.queryByText("Accepted with open findings.")).toBeNull();
});
