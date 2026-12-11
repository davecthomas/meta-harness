import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { changed } from "../../data";
import { GoalsPage } from "./GoalsPage";
import { theme } from "../../theme";

afterEach(() => vi.unstubAllGlobals());

const goal = (id: string, title: string, status: string) => ({
  id, title, statement: title, status, repos: ["o/r"], label: null, modality: "fix", created_at: "2026-12-01T00:00:00Z", max_usd: null, cost_usd: "0", cost_unknown: false,
});

test("the Goals page reads its list through the store: a goal that changes shows in place, and one that ends leaves Open", async () => {
  const goals = [goal("g-1", "First work", "active"), goal("g-2", "Second work", "planning")];
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const statuses = (new URL(url, "http://x").searchParams.get("status") ?? "").split(",").filter(Boolean);
    const found = goals.filter((g) => !statuses.length || statuses.includes(g.status));
    return Promise.resolve(new Response(JSON.stringify({ goals: found, total: found.length }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals"]}>
        <Routes>
          <Route path="/goals" element={<GoalsPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findAllByText("First work")).length).toBeGreaterThan(0);
  expect(asked).toHaveLength(1);

  goals[0] = { ...goals[0], title: "First work, renamed", statement: "First work, renamed" };
  goals[1] = { ...goals[1], status: "met" };
  await act(() => changed({ kinds: ["goal"] }));
  await waitFor(() => expect(screen.getAllByText("First work, renamed").length).toBeGreaterThan(0));
  expect(screen.queryAllByText("Second work")).toHaveLength(0);
});
