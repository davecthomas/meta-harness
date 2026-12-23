import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { retries } from "../../client";
import { theme } from "../../theme";
import { TASK_SANDBOX_INFO } from "../config/advanced";
import { feature } from "./index";
import { UserStatsPage, type UserStatsAnswer } from "./UserStatsPage";

retries.baseMs = 0;
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const ANSWER: UserStatsAnswer = {
  totals: { users: 2, signed_in: 1, open_goals: 3, running_tasks: 1, spent_usd: "12.40" },
  capacity: { sandboxes_in_use: 6, sandboxes: 8, waiting_for_sandbox: 4 },
  users: [
    { email: "dave@example.com", role: "admin", status: "active", invited_at: "2026-11-01T10:00:00Z", last_sign_in_at: "2026-11-28T09:00:00Z", goals: 21, open_goals: 3, tasks: 40, running_tasks: 1, spent_usd: "12.40", key_providers: ["anthropic", "openai"], github_login: "dave" },
    { email: "pat@example.com", role: "user", status: "invited", invited_at: "2026-11-20T10:00:00Z", last_sign_in_at: null, goals: 0, open_goals: 0, tasks: 0, running_tasks: 0, spent_usd: "0.00", key_providers: [], github_login: null },
    { email: "gone@example.com", role: "user", status: "deprovisioned", invited_at: null, last_sign_in_at: null, goals: 0, open_goals: 0, tasks: 0, running_tasks: 0, spent_usd: "0.00", key_providers: [], github_login: null },
  ],
};

test("the sysadmin sees each user's use as counts, and no deprovisioned user", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(ANSWER), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(<MantineProvider theme={theme}><MemoryRouter><UserStatsPage /></MemoryRouter></MantineProvider>);

  const dave = await screen.findByTestId("stats-dave@example.com");
  expect(dave.textContent).toContain("Sysadmin");
  expect(dave.textContent).toContain("21 (3 open)");
  expect(dave.textContent).toContain("40 (1 running)");
  expect(dave.textContent).toContain("$12.40");
  expect(dave.textContent).toContain("Anthropic, OpenAI");
  const pat = screen.getByTestId("stats-pat@example.com");
  expect(pat.textContent).toContain("Never");
  expect(pat.textContent).toContain("None");
  expect(pat.textContent).toContain("Not connected");
  expect(screen.queryByTestId("stats-gone@example.com")).toBeNull();
  const totals = within(screen.getByTestId("user-totals"));
  expect(totals.getByText("6 of 8")).toBeTruthy();
  fireEvent.mouseEnter(totals.getByRole("button", { name: "About Task sandboxes in use" }));
  expect((await screen.findByRole("tooltip")).textContent).toBe(TASK_SANDBOX_INFO);
  expect(totals.getByText("Waiting for a task sandbox").parentElement?.textContent).toContain("4");
  expect(totals.getByText("$12.40")).toBeTruthy();
});

test("someone who reads no other user sees the totals and their own row, and is told so", async () => {
  const answer = { ...ANSWER, scope: "own", users: [ANSWER.users[1]] };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(<MantineProvider theme={theme}><MemoryRouter><UserStatsPage /></MemoryRouter></MantineProvider>);

  expect(await screen.findByTestId("stats-pat@example.com")).toBeTruthy();
  expect(screen.getByTestId("own-scope").textContent).toBe("The totals count everyone who uses Muxxy. The table shows only you.");
  expect(within(screen.getByTestId("user-totals")).getByText("$12.40")).toBeTruthy();
  expect(screen.queryByTestId("stats-dave@example.com")).toBeNull();
  expect(screen.queryByTestId("stats-system")).toBeNull();
});

test("the sysadmin goals show on a line of their own, System, apart from every user", async () => {
  const answer = { ...ANSWER, system: { goals: 2, open_goals: 1, tasks: 3, running_tasks: 1, spent_usd: "4.10" } };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(<MantineProvider theme={theme}><MemoryRouter><UserStatsPage /></MemoryRouter></MantineProvider>);

  const system = await screen.findByTestId("stats-system");
  expect(system.textContent).toContain("System");
  expect(system.textContent).toContain("2 (1 open)");
  expect(system.textContent).toContain("3 (1 running)");
  expect(system.textContent).toContain("$4.10");
  expect(system.textContent).toContain("The deployment's keys");
  expect(screen.getByTestId("stats-dave@example.com").textContent).toContain("$12.40");
});

test("with no user, the System line shows and the empty message does not", async () => {
  const answer = { ...ANSWER, users: [], system: { goals: 1, open_goals: 1, tasks: 1, running_tasks: 0, spent_usd: "0.50" } };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(<MantineProvider theme={theme}><MemoryRouter><UserStatsPage /></MemoryRouter></MantineProvider>);

  expect(await screen.findByTestId("stats-system")).toBeTruthy();
  expect(screen.queryByText(/No user yet/)).toBeNull();
});

test("an address under /admin leads to the same page under /sysadmin, with what it asked for", () => {
  const Where = () => {
    const at = useLocation();
    return <div data-testid="where">{at.pathname + at.search}</div>;
  };
  const old = feature.routes.filter((r) => r.path.startsWith("/admin"));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/admin/logs?q=t-1&minutes=60"]}>
        <Routes>
          {old.map((r) => <Route key={r.path} path={r.path} element={r.element} />)}
          <Route path="/sysadmin/*" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getByTestId("where").textContent).toBe("/sysadmin/logs?q=t-1&minutes=60");
});
