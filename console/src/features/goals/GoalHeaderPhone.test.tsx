// Created by the meta-harness in run t-db6a29b9efeb:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { GoalPage } from "./GoalPage";
import { theme } from "../../theme";
import { forgetNeeds } from "../overview/needsYou";
import { NOTHING_CHANGED } from "../../action";

const GOAL = {
  id: "g-1", statement: "Fix issue #55", repos: ["o/r"], label: "mh:fix", modality: "fix", status: "active", auto_merge: false,
  max_usd: null, priority: 0, created_by: "dave", created_at: "2026-11-08T20:40:00Z", started_at: "2026-11-08T20:41:00Z",
  closed_at: null, issues: [], moves: ["sweep", "pause", "cancel", "change", "follow_up"], ended: false, planning: false,
};

function respond(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
}

function phone(on: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: on && query.includes("max-width"), media: query, onchange: null,
    addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {}, dispatchEvent: () => false,
  }));
}

function show() {
  const posted: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") { posted.push(url); return respond(GOAL); }
    if (url === "/v1/goals/g-1") return respond(GOAL);
    if (url.startsWith("/v1/goals/g-1/cancel-effects")) return respond({ canceled: [], stopped: [], left: [] });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond({});
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes><Route path="/goals/:goalId" element={<GoalPage />} /><Route path="/goals/:goalId/change" element={<p>Change page</p>} /></Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  return posted;
}

afterEach(() => {
  vi.unstubAllGlobals();
  forgetNeeds();
});

test("on a phone the header keeps two buttons in a row and the rest work from a More menu", async () => {
  phone(true);
  const posted = show();
  await screen.findByRole("button", { name: "Pause" });
  expect(screen.getByRole("button", { name: "Check for new issues now" })).toBeTruthy();
  const more = screen.getByRole("button", { name: "More" });
  expect(more.getAttribute("style") ?? "").toContain("2.75rem");
  // The others are behind the menu, not in the row.
  expect(screen.queryByRole("button", { name: "Change goal" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Cancel goal" })).toBeNull();
  fireEvent.click(more);
  expect(await screen.findByRole("menuitem", { name: "Change goal" })).toBeTruthy();
  fireEvent.click(await screen.findByRole("menuitem", { name: "Cancel goal", hidden: true }));
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText("The goal stops picking up new issues.", { exact: false })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Pause" }));
  await waitFor(() => expect(posted).toContain("/v1/goals/g-1/pause"));
});

test("on a phone the Change goal menu entry opens the change page and no dialog", async () => {
  phone(true);
  show();
  fireEvent.click(await screen.findByRole("button", { name: "More" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Change goal" }));
  expect(await screen.findByText("Change page")).toBeTruthy();
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("on a phone a move picked from the More menu is busy on its button until answered, and a refusal shows beside it", async () => {
  phone(true);
  // Over its budget: Raise budget comes first, so Pause is the menu's.
  const over = { ...GOAL, moves: ["raise_budget", "sweep", "pause", "cancel"] };
  const posted: string[] = [];
  let reply: (response: Response) => void = () => undefined;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posted.push(url);
      return new Promise<Response>((done) => (reply = done));
    }
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond(over);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes><Route path="/goals/:goalId" element={<GoalPage />} /><Route path="/goals/:goalId/change" element={<p>Change page</p>} /></Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "More" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Pause" }));
  // The menu closed at the pick: its button says what the pick is doing until the answer comes.
  const busy = await screen.findByRole("button", { name: "Pausing…" });
  expect(busy.getAttribute("aria-busy")).toBe("true");
  expect(screen.queryByRole("button", { name: "More" })).toBeNull();
  expect(posted).toEqual(["/v1/goals/g-1/pause"]);

  reply(new Response(JSON.stringify({ detail: "The goal is over its budget. Raise it first." }), { status: 409, headers: { "Content-Type": "application/json" } }));
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The goal is over its budget. Raise it first.");
  expect(failed.textContent).toContain(NOTHING_CHANGED);
  const more = await screen.findByRole("button", { name: "More" });
  expect(failed.parentElement?.contains(more)).toBe(true);
  expect(screen.queryByTestId("error-alert")).toBeNull();
});

test("on a desktop every header button shows and there is no More menu", async () => {
  phone(false);
  show();
  for (const name of ["Check for new issues now", "Pause", "Change goal", "Cancel goal"]) {
    expect(await screen.findByRole("button", { name })).toBeTruthy();
  }
  expect(screen.queryByRole("button", { name: "More" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Change goal" }));
  expect(await screen.findByText("Change page")).toBeTruthy();
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("Change goal shows on a goal that has not ended and is gone on a met or canceled goal", async () => {
  phone(false);
  show();
  expect(await screen.findByRole("button", { name: "Change goal" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Add issues" })).toBeNull();
  cleanup();
  for (const status of ["met", "canceled"]) {
    vi.stubGlobal("fetch", (url: string) => {
      if (url === "/v1/goals/g-1") return respond({ ...GOAL, status, ended: true, moves: [], changes: [] });
      if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
      return respond({});
    });
    render(
      <MantineProvider theme={theme}>
        <MemoryRouter initialEntries={["/goals/g-1"]}>
          <Routes><Route path="/goals/:goalId" element={<GoalPage />} /></Routes>
        </MemoryRouter>
      </MantineProvider>,
    );
    await screen.findAllByText("g-1");
    expect(screen.queryByRole("button", { name: "Change goal" })).toBeNull();
    cleanup();
  }
});
