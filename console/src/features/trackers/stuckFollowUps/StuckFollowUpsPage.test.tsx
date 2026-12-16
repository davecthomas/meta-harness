// Created by the meta-harness in run t-985626e1477c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { StuckFollowUpsPage } from "./StuckFollowUpsPage";
import { forget } from "../../../data";
import { theme } from "../../../theme";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
});

const ISSUE = { ref: "jira:VL-16078", title: "Follow-ups from: Add exports", url: "https://j.test/browse/VL-16078", status: "Draft", filed_at: "2026-12-13T10:00:00Z", pickup_status: "Ready for Development" };

function serve(sends: string[], refuse?: string) {
  vi.stubGlobal("EventSource", class { close() {} addEventListener() {} removeEventListener() {} });
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      sends.push(url);
      const body = refuse ? { detail: refuse } : { ref: ISSUE.ref, moved: true };
      return Promise.resolve(new Response(JSON.stringify(body), { status: refuse ? 502 : 200, headers: { "Content-Type": "application/json" } }));
    }
    return Promise.resolve(new Response(JSON.stringify({ issues: [ISSUE], unread: 0 }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><StuckFollowUpsPage /></MemoryRouter></MantineProvider>);
}

test("each issue shows its link and status, and the move button sends it to the pick-up status", async () => {
  const sends: string[] = [];
  serve(sends);
  const row = await screen.findByTestId("stuck-follow-up");
  expect(within(row).getByRole("link", { name: "VL-16078" }).getAttribute("href")).toBe("https://j.test/browse/VL-16078");
  expect(row.textContent).toContain("Draft");
  fireEvent.click(within(row).getByRole("button", { name: "Move jira:VL-16078 to Ready for Development" }));
  await waitFor(() => expect(sends).toEqual(["/v1/trackers/stuck-follow-ups/jira%3AVL-16078/ready"]));
  await waitFor(() => expect(screen.queryByTestId("stuck-follow-up")).toBeNull());
});

test("the close button asks first, then closes the issue", async () => {
  const sends: string[] = [];
  serve(sends);
  const row = await screen.findByTestId("stuck-follow-up");
  fireEvent.click(within(row).getByRole("button", { name: "Close jira:VL-16078" }));
  expect(sends).toEqual([]);
  fireEvent.click(await screen.findByRole("button", { name: "Close" }));
  await waitFor(() => expect(sends).toEqual(["/v1/trackers/stuck-follow-ups/jira%3AVL-16078/close"]));
});

test("a refused move shows the tracker's reason", async () => {
  serve([], "no move from Draft to Ready for Development");
  const row = await screen.findByTestId("stuck-follow-up");
  fireEvent.click(within(row).getByRole("button", { name: /^Move/ }));
  expect(await screen.findByText(/no move from Draft to Ready for Development/)).toBeTruthy();
});
