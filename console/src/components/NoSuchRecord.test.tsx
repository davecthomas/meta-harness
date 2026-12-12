import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { GoalPage } from "../features/goals/GoalPage";
import { TaskPage } from "../features/tasks/TaskPage";
import { theme } from "../theme";
import { NoSuchRecord } from "./NoSuchRecord";

afterEach(() => {
  vi.unstubAllGlobals();
  document.title = "Muxxy";
});

function answer(status: number, detail: string) {
  vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify({ detail }), { status, headers: { "Content-Type": "application/json" } }))));
}

function show(path: string) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
          <Route path="/tasks/:taskId" element={<TaskPage />} />
          <Route path="*" element={<NoSuchRecord kind="page" id="/nowhere" />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test.each([
  ["/goals/g-x", "no such goal", "goal"],
  ["/tasks/t-x", "no such task", "task"],
])("%s: an unknown id is No such page with links, not a failure", async (path, detail, kind) => {
  answer(404, detail);
  show(path);
  await waitFor(() => expect(screen.getByTestId("no-such-page")).toBeTruthy());
  expect(screen.getByText(new RegExp(`No ${kind} has the id`))).toBeTruthy();
  expect(screen.getByRole("link", { name: "Tasks" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "Goals" })).toBeTruthy();
  expect(screen.queryByTestId("error-alert")).toBeNull();
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(`No such ${kind}`);
  expect(document.title).toBe(`No such ${kind} \u00b7 Muxxy`);
});

// Shown again, the page has the "no such" answer from the start: its own title for a page still loading must not
// replace the one the "no such" page set.
test.each([
  ["/goals/g-x", "no such goal", "goal"],
  ["/tasks/t-x", "no such task", "task"],
])("%s: shown again, an unknown id keeps the title No such", async (path, detail, kind) => {
  answer(404, detail);
  show(path);
  await waitFor(() => expect(screen.getByTestId("no-such-page")).toBeTruthy());
  cleanup();
  document.title = "Repos \u00b7 Muxxy";
  show(path);
  await waitFor(() => expect(screen.getByTestId("no-such-page")).toBeTruthy());
  await waitFor(() => expect(document.title).toBe(`No such ${kind} \u00b7 Muxxy`));
});

test("an address that is no page's says so, names the address and offers the ways on", () => {
  show("/nowhere");
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("No such page");
  expect(screen.getByTestId("no-such-page").textContent).toContain("Nothing is at /nowhere");
  for (const name of ["Overview", "Goals", "Tasks"]) expect(screen.getByRole("link", { name })).toBeTruthy();
  expect(document.title).toBe("No such page \u00b7 Muxxy");
});

test.each([
  ["/goals/g-x", "Goal"],
  ["/tasks/t-x", "Task"],
])("%s: a read that really failed keeps the reload message, and the tab names the page's kind", async (path, kind) => {
  document.title = "Repos \u00b7 Muxxy";
  answer(500, "boom");
  show(path);
  await waitFor(() => expect(screen.getByTestId("error-alert")).toBeTruthy());
  expect(screen.getByText("Reload to try again")).toBeTruthy();
  expect(screen.queryByTestId("no-such-page")).toBeNull();
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(kind);
  expect(document.title).toBe(`${kind} \u00b7 Muxxy`);
});
