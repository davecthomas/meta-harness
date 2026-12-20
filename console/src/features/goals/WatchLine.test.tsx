// Created by the meta-harness in run t-cef73ca97377:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Goal } from "../../api";
import { theme } from "../../theme";
import { WatchLine } from "./WatchLine";

afterEach(() => vi.unstubAllGlobals());

const watched = (watch: Partial<NonNullable<Goal["watch"]>> = {}, fields: Partial<Goal> = {}) =>
  ({
    id: "g-1", status: "active", label: "mh:fix", repos: [],
    watch: { repos: [], since: "2026-11-01T10:00:00Z", stopped_at: null, read_at: "2026-11-01T10:00:10Z", last: null, ...watch },
    ...fields,
  }) as Goal;

function show(goal: Goal, open = true) {
  const asked: { url: string; method: string; body: unknown }[] = [];
  const changed = vi.fn();
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null });
    return Promise.resolve(new Response(JSON.stringify({ needs: [], goal: {} }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WatchLine goal={goal} changes={open} onChanged={changed} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return { asked, changed };
}

test("the line says what is watched, in every repo you can push to, and what it took in last", () => {
  show(watched({ last: { at: "2026-11-09T10:00:00Z", refs: ["github:o/r#1", "github:o/r#2"] } }));
  const line = screen.getByTestId("watch-line").textContent ?? "";
  expect(line).toContain("Watching mh:fix.");
  expect(line).toContain("Every repo you can push to");
  expect(line).toContain("Took in 2 issues");
});

test("a watch no look has read yet says it is reading the label, and an old goal with no read_at does not", () => {
  const now = new Date().toISOString();
  show(watched({ read_at: null, since: now }));
  const line = screen.getByTestId("watch-line").textContent ?? "";
  expect(line).toContain("It is reading the label's issues.");
  expect(line).not.toContain("no issues yet");
  cleanup();
  show(watched({ read_at: undefined }));
  expect(screen.getByTestId("watch-line").textContent).toContain("It has taken in no issues yet.");
});

test("the line names the repos a watch is limited to", () => {
  show(watched({ repos: ["o/a", "o/b"] }));
  expect(screen.getByTestId("watch-line").textContent).toContain("Repos: o/a, o/b.");
});

test("Stop watching turns the watch off, and the page reads again", async () => {
  const { asked, changed } = show(watched());
  fireEvent.click(screen.getByRole("button", { name: "Stop watching" }));
  await waitFor(() => expect(changed).toHaveBeenCalled());
  const post = asked.find((a) => a.method === "POST");
  expect(post).toMatchObject({ url: "/v1/goals/g-1/watch", body: { on: false } });
});

test("a goal that stopped shows Watch again while it is open, and the button turns the watch on", async () => {
  const { asked, changed } = show(watched({ stopped_at: "2026-11-10T10:00:00Z" }));
  expect(screen.queryByRole("button", { name: "Stop watching" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Watch again" }));
  await waitFor(() => expect(changed).toHaveBeenCalled());
  expect(asked.find((a) => a.method === "POST")).toMatchObject({ url: "/v1/goals/g-1/watch", body: { on: true } });
});

test("an ended goal offers neither button, and a goal that watches nothing shows no line", () => {
  show(watched({ stopped_at: "2026-11-10T10:00:00Z" }), false);
  expect(screen.queryByRole("button", { name: "Watch again" })).toBeNull();
});

test("a goal with no watch shows no line", () => {
  show({ id: "g-2", status: "active", watch: null } as Goal);
  expect(screen.queryByTestId("watch-line")).toBeNull();
});

test("Stop watching is busy in the frame of the press", () => {
  vi.stubGlobal("fetch", () => new Promise(() => {}));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WatchLine goal={watched()} changes />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Stop watching" }));
  expect(screen.getByRole("button", { name: /Stopping/ })).toBeTruthy();
});

test("a failure of Stop watching shows beside the button", async () => {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(new Response(JSON.stringify({ detail: "The goal is locked." }), { status: 409, headers: { "Content-Type": "application/json" } })),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WatchLine goal={watched()} changes />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Stop watching" }));
  await waitFor(() => expect(screen.getByTestId("watch-line").textContent).toContain("The goal is locked."));
});

test("a goal that holds issues never says it took in none, and one that could not read says so", () => {
  show(watched({ held: 13 }));
  const line = screen.getByTestId("watch-line").textContent ?? "";
  expect(line).toContain("It holds 13 issues.");
  expect(line).not.toContain("no issues yet");
  cleanup();
  show(watched({ unread: true, held: 0 }));
  expect(screen.getByTestId("watch-line").textContent).toContain("Could not read what it took in.");
  expect(screen.getByTestId("watch-line").textContent).not.toContain("no issues yet");
});
