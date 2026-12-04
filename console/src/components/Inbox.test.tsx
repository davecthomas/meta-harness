import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { forgetNeeds, reloadNeeds } from "../features/overview/needsYou";
import { Inbox } from "./Inbox";
import { theme } from "../theme";

// The Inbox lists what Muxxy did on its own below the needs: a link, no button, not counted, gone once opened.

afterEach(() => {
  vi.unstubAllGlobals();
  forgetNeeds();
});

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const need = { key: "merge:t-1", what: "Its checks passed.", ref: "", action: "merge", task_id: "t-1", pr_url: "", asks: "Merge", title: "CSV export", since: "", goal_id: "", goal: "", label: "" };
const filed = { key: "health_issue_filed:7", kind: "issue_filed", title: "could not write the update", what: "System health filed an issue for this problem.", to: "", href: "https://tracker.example/VL-1", at: "2026-12-04T10:00:00Z" };
const started = { key: "health_goal_started:8", kind: "goal_started", title: "the sweep stopped", what: "System health started a goal to fix this problem.", to: "/goals/g-1", href: "", at: "2026-12-04T11:00:00Z" };

test("items that inform are listed below the needs, link to what they are about, are not counted, and leave once opened", async () => {
  let informs = [started, filed];
  const marked: unknown[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/needs") return respond({ needs: [need], count: 1, waiting: [], informs });
    if (url === "/v1/sysadmin/informs/read") {
      const keys: string[] = JSON.parse(String(init?.body)).keys;
      marked.push(keys);
      informs = informs.filter((i) => !keys.includes(i.key));
      return respond({ read: keys.length });
    }
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    if (url.startsWith("/v1/events")) return respond({ events: [] });
    if (url.startsWith("/v1/me")) return respond({ notifications: false });
    return respond({ detail: "not stubbed" }, 404);
  });
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Inbox />
      </MemoryRouter>
    </MantineProvider>,
  );

  // The count is the needs' alone.
  const bell = await screen.findByRole("button", { name: "Needs you, 1 items" });
  fireEvent.click(bell);
  const goal = await screen.findByRole("link", { name: "the sweep stopped" });
  expect(goal.getAttribute("href")).toBe("/goals/g-1");
  expect(screen.getByRole("link", { name: "could not write the update" }).getAttribute("href")).toBe("https://tracker.example/VL-1");
  expect(screen.getByText("System health filed an issue for this problem.")).toBeTruthy();
  // No button but the bell itself.
  expect(screen.getAllByRole("button")).toHaveLength(1);

  fireEvent.click(goal);
  await waitFor(() => expect(screen.queryByTestId("inbox-informs-health_goal_started:8")).toBeNull());
  expect(marked).toEqual([["health_goal_started:8"]]);
  expect(screen.getByTestId("inbox-informs-health_issue_filed:7")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Needs you, 1 items" })).toBeTruthy();
});

test("a new item that informs shows a browser notification, as a new need does", async () => {
  let informs: (typeof filed)[] = [];
  const shown: string[] = [];
  vi.stubGlobal(
    "Notification",
    Object.assign(
      class {
        constructor(_title: string, options: { body: string }) {
          shown.push(options.body);
        }
      },
      { permission: "granted" },
    ),
  );
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/needs") return respond({ needs: [], count: 0, waiting: [], informs });
    if (url === "/v1/me/settings") return respond({ notifications: true });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    if (url.startsWith("/v1/events")) return respond({ events: [] });
    return respond({ detail: "not stubbed" }, 404);
  });
  render(
    <MantineProvider theme={theme} env="test">
      <MemoryRouter>
        <Inbox />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByRole("button", { name: "Needs you, 0 items" });
  await waitFor(() => expect(shown).toEqual([]));
  informs = [filed];
  await reloadNeeds();
  await waitFor(() => expect(shown).toEqual(["could not write the update"]));
  // Still nothing counted.
  expect(screen.getByRole("button", { name: "Needs you, 0 items" })).toBeTruthy();
});
