// Created by the meta-harness in run t-9fdeda4a70aa:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { changed, forget } from "../data";
import { forgetNeeds } from "../features/overview/needsYou";
import { Announcer } from "./Announcer";
import { theme } from "../theme";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
  forgetNeeds();
});

function respond(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
}

const need = (key: string, what: string) => ({ key, what, ref: "", action: "merge", task_id: "", pr_url: "", asks: "Merge", title: "CSV export", since: "", goal_id: "", goal: "", label: "" });

test("the first reading says nothing; a new need, an ended task and a met goal are each said after it", async () => {
  let reading = 0;
  const readings = [
    { needs: [need("a", "Its checks passed.")], tasks: [{ id: "t-1", title: "Add export", status: "running", standing: { over: false } }], goals: [{ id: "g-1", title: "Export", statement: "", status: "active", ended: false }] },
    {
      needs: [need("a", "Its checks passed."), need("b", "Its budget is spent.")],
      tasks: [{ id: "t-1", title: "Add export", status: "closed", standing: { over: true } }],
      goals: [{ id: "g-1", title: "Export", statement: "", status: "met", ended: true }],
    },
  ];
  vi.stubGlobal("fetch", (url: string) => {
    const now = readings[reading];
    if (url === "/v1/needs") return respond({ needs: now.needs, count: now.needs.length, waiting: [], informs: [] });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: now.tasks, total: now.tasks.length });
    if (url.startsWith("/v1/goals")) return respond({ goals: now.goals, total: now.goals.length });
    return respond({});
  });
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Announcer />
      </MemoryRouter>
    </MantineProvider>,
  );
  const region = screen.getByRole("status");
  expect(region.getAttribute("aria-live")).toBe("polite");
  await act(async () => {
    await new Promise((r) => setTimeout(r, 50));
  });
  expect(region.textContent).toBe("");

  reading = 1;
  await act(async () => {
    // The stream tells the store what changed: the needs, a task and a goal.
    await changed({ kinds: ["needs", "task", "goal"] });
  });
  await waitFor(() => {
    expect(region.textContent).toContain("New need: Its budget is spent.");
    expect(region.textContent).toContain("Task Add export: Done");
    expect(region.textContent).toContain("Goal Export: Met");
  });
});
