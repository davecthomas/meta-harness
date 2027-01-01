// Created by the meta-harness in run t-0faaac6507d2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { createElement } from "react";
import { act, render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { vi } from "vitest";
import { App } from "./App";
import { FEATURES } from "./features";
import { forget as forgetKillSwitch } from "./components/KillSwitch";
import { forgetOutside } from "./components/Outside";
import { forgetNeeds } from "./features/overview/needsYou";
import { forgetRepoHealth } from "./features/repos/health";
import { theme } from "./theme";
import { answer, sent, type World } from "../e2e/world";

// The fake service and the way to draw a route over it, shared by the tests that draw every route. The world it
// serves is the browser tests' (e2e/world.ts), so a page drawn here and in Chromium reads the same answers.

export type { World };

export const ROUTES = FEATURES.flatMap((f) => f.routes).map((r) => r.path);
// More views of those routes: the tabs and filters that list the same work another way.
export const VIEWS = ["/tasks?show=review", "/tasks?show=ended", "/tasks?show=all", "/tasks?show=all&view=tiles", "/tasks/t-2", "/tasks/t-2?tab=checks", "/tasks/t-9", "/goals?show=all", "/repos?tab=activity"];
// A route with a parameter is drawn for the fixture it names.
const PARAMS: Record<string, string> = { goalId: "g-1", taskId: "t-1", slug: "stuck-tasks", page: "users" };
export const at = (path: string) => path.replace(/:(\w+)/g, (_, name: string) => PARAMS[name] ?? `missing-${name}`);

// The lanes of the issue each task of the world's goal is for: it has a build, and no planning run on record.
const LANES = { issue: { ref: "github:o/r#1", title: null }, task_id: null, runs: [], left: null };

// The fake service for a world, and what it was asked that it had no fixture for.
export function serve(world: World) {
  const missing = new Set<string>();
  // The pages' stream of events: this service sends none.
  vi.stubGlobal("EventSource", class { close() {} addEventListener() {} removeEventListener() {} });
  let inFlight = 0;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    const url = new URL(input, "http://console.test");
    // A page's own sends that save nothing, such as the ticket for its stream of events, are answered too.
    const body = (init?.method ?? "GET") === "GET" ? answer(world, url) ?? (url.pathname === "/v1/goals/g-1/lanes" ? LANES : undefined) : sent(url);
    if (body === undefined) missing.add(url.pathname);
    inFlight += 1;
    return Promise.resolve(new Response(JSON.stringify(body ?? { detail: "not stubbed" }), { status: body === undefined ? 404 : 200, headers: { "Content-Type": "application/json" } })).finally(() => {
      inFlight -= 1;
    });
  });
  return { missing, busy: () => inFlight > 0 };
}

// Draws a route in a world and waits until the page has stopped asking the service for anything.
export async function draw(world: World, path: string, scheme?: "light" | "dark"): Promise<{ missing: Set<string> }> {
  forgetKillSwitch();
  forgetOutside();
  forgetNeeds();
  forgetRepoHealth();
  const service = serve(world);
  try {
    render(createElement(MantineProvider, { theme, forceColorScheme: scheme }, createElement(MemoryRouter, { initialEntries: [path] }, createElement(App))));
    let quiet = 0;
    for (let turn = 0; turn < 200 && quiet < 4; turn++) {
      await act(async () => {
        await new Promise((done) => setTimeout(done, 15));
      });
      quiet = service.busy() ? 0 : quiet + 1;
    }
  } catch (err) {
    throw new Error(`the route ${path} could not be drawn in the "${world}" world: ${String(err)}`);
  }
  return { missing: service.missing };
}

