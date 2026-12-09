import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { GoalsPage } from "./GoalsPage";
import { theme } from "../../theme";

afterEach(() => vi.unstubAllGlobals());

const goal = (id: string, title: string, status: string) => ({
  id, title, statement: title, status, repos: ["o/r"], label: null, modality: "fix", created_at: "2026-12-01T00:00:00Z", max_usd: null, cost_usd: "0", cost_unknown: false,
});

function respond(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
}

// The goals the server holds, by status; a delete takes the ids sent away and a restore brings them back.
function serve(goals: ReturnType<typeof goal>[]) {
  const sent: string[] = [];
  let hidden: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    sent.push(`${init?.method ?? "GET"} ${url}${init?.method === "DELETE" ? ` ${init.body}` : ""}`);
    const at = new URL(url, "http://x");
    if (init?.method === "DELETE") {
      hidden = JSON.parse(init.body as string).goal_ids;
      return respond({ deleted: hidden, left: {} });
    }
    if (at.pathname === "/v1/goals/restore") {
      const back = hidden;
      hidden = [];
      return respond({ restored: back });
    }
    const statuses = (at.searchParams.get("status") ?? "").split(",").filter(Boolean);
    const found = goals.filter((g) => !hidden.includes(g.id) && (!statuses.length || statuses.includes(g.status)));
    return respond({ goals: found, total: found.length });
  });
  return sent;
}

function show(path: string) {
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/goals" element={<GoalsPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("with nothing open, the Goals page opens on the goals that were met", async () => {
  serve([goal("g-1", "Shipped work", "met"), goal("g-2", "Dropped work", "canceled")]);
  show("/goals");
  expect((await screen.findAllByText("Shipped work")).length).toBeGreaterThan(0);
  expect(screen.queryAllByText("Dropped work")).toHaveLength(0);
});

test("Select all, then unchecking one goal, deletes the rest, and Undo brings them back", async () => {
  const sent = serve([goal("g-1", "Dropped one", "canceled"), goal("g-2", "Dropped two", "canceled"), goal("g-3", "Dropped three", "canceled")]);
  show("/goals?show=canceled");
  expect((await screen.findAllByText("Dropped one")).length).toBeGreaterThan(0);
  expect((screen.getByRole("button", { name: "Delete 0 goals" }) as HTMLButtonElement).disabled).toBe(true);

  fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
  fireEvent.click(screen.getAllByRole("checkbox", { name: "Select Dropped two" })[0]);
  fireEvent.click(screen.getByRole("button", { name: "Delete 2 goals" }));
  expect(await screen.findByText("Deleted 2 canceled goals.")).toBeTruthy();
  expect(sent).toContain('DELETE /v1/goals {"goal_ids":["g-1","g-3"]}');
  await waitFor(() => expect(screen.queryAllByText("Dropped one")).toHaveLength(0));
  expect(screen.getAllByText("Dropped two").length).toBeGreaterThan(0);

  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect((await screen.findAllByText("Dropped one")).length).toBeGreaterThan(0);
});
