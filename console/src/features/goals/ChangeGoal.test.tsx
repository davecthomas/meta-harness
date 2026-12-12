// Created by the meta-harness in run t-6d2de2062421:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { ChangeGoal } from "./ChangeGoal";

const answer = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));

afterEach(() => vi.unstubAllGlobals());

function show(onSaved = vi.fn(), onAddIssues = vi.fn(), said?: string[]) {
  const posted: { url: string; body: string }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posted.push({ url, body: String(init.body) });
      return answer({ id: "g-1", changes: [], ...(said ? { said } : {}) });
    }
    if (url === "/v1/goals/g-1/plan") return answer({ goal_id: "g-1", planning_usd: "4.00" });
    return answer({});
  });
  render(<MantineProvider theme={theme}><Notifications /><ChangeGoal goalId="g-1" onAddIssues={onAddIssues} onSaved={onSaved} /></MantineProvider>);
  return { posted, onSaved, onAddIssues };
}

test("Describe a change sends the text and its button says the spend limit", async () => {
  const { posted, onSaved } = show();
  fireEvent.click(screen.getByRole("button", { name: "Change goal" }));
  fireEvent.click(await screen.findByText("Describe a change"));
  fireEvent.change(await screen.findByLabelText("What should change"), { target: { value: " Use dark mode " } });
  const send = await screen.findByRole("button", { name: "Plan the change (up to $4)" });
  fireEvent.click(send);
  await waitFor(() => expect(onSaved).toHaveBeenCalled());
  expect(posted).toEqual([{ url: "/v1/goals/g-1/changes", body: JSON.stringify({ text: "Use dark mode" }) }]);
});

test("Add issues opens the issue picker", async () => {
  const { onAddIssues } = show();
  fireEvent.click(screen.getByRole("button", { name: "Change goal" }));
  fireEvent.click(await screen.findByRole("button", { name: "Choose issues" }));
  expect(onAddIssues).toHaveBeenCalled();
});

test("A change saved with no planning run started says why", async () => {
  const why = "Muxxy saved the change, but no planning run started: too many runs. The next planning run includes it.";
  const { onSaved } = show(vi.fn(), vi.fn(), [why]);
  fireEvent.click(screen.getByRole("button", { name: "Change goal" }));
  fireEvent.click(await screen.findByText("Describe a change"));
  fireEvent.change(await screen.findByLabelText("What should change"), { target: { value: "Use dark mode" } });
  fireEvent.click(await screen.findByRole("button", { name: "Plan the change (up to $4)" }));
  await waitFor(() => expect(onSaved).toHaveBeenCalled());
  expect(await screen.findByText(why)).toBeTruthy();
});
