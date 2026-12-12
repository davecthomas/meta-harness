// Created by the meta-harness in run t-6d2de2062421:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { CHECK_FIRST, NOTHING_CHANGED } from "../../action";
import { theme } from "../../theme";
import { ChangeGoal } from "./ChangeGoal";

const answer = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

afterEach(() => vi.unstubAllGlobals());

// post: how the change's send is answered, when not as the planner saves it.
function show(onSaved = vi.fn(), onAddIssues = vi.fn(), said?: string[], post?: () => Promise<Response>) {
  const posted: { url: string; body: string }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posted.push({ url, body: String(init.body) });
      if (post) return post();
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

// Describes a change and sends it, then gives the failure shown.
async function sendChange() {
  fireEvent.click(screen.getByRole("button", { name: "Change goal" }));
  fireEvent.click(await screen.findByText("Describe a change"));
  fireEvent.change(await screen.findByLabelText("What should change"), { target: { value: "Use dark mode" } });
  fireEvent.click(await screen.findByRole("button", { name: "Plan the change (up to $4)" }));
  return screen.findByTestId("action-failed");
}

test("a refused change says why and that nothing changed, and keeps the text", async () => {
  const { onSaved } = show(vi.fn(), vi.fn(), undefined, () => answer({ detail: "The goal has ended." }, 409));
  const failed = await sendChange();
  expect(failed.textContent).toContain(`The goal has ended. ${NOTHING_CHANGED}`);
  expect((screen.getByLabelText("What should change") as HTMLTextAreaElement).value).toBe("Use dark mode");
  expect(onSaved).not.toHaveBeenCalled();
});

test("a change with no answer says Muxxy may have saved it, with the error under Details", async () => {
  show(vi.fn(), vi.fn(), undefined, () => Promise.reject(new TypeError("Failed to fetch")));
  const failed = await sendChange();
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain(NOTHING_CHANGED);
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
});
