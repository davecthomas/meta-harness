import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { RemovedIssues } from "./RemovedIssues";

afterEach(() => vi.unstubAllGlobals());

const REMOVED = [{ ref: "jira:VL-1", title: "One line about Cloud SQL", repo: "o/r", removed_at: "2026-12-17T18:00:00Z" }];

function serve(removed: unknown[] = REMOVED) {
  const sent: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const post = init?.method === "POST";
    if (post) sent.push({ url, body: JSON.parse(String(init.body)) });
    const body = post ? { added: ["jira:VL-1"] } : url.endsWith("/removed") ? { goal_id: "g-1", issues: removed } : { needs: [], goals: [], tasks: [], items: [] };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  return sent;
}
const show = (readOnly = false, onChanged = () => {}) =>
  render(<MantineProvider theme={theme}><MemoryRouter><RemovedIssues goalId="g-1" readOnly={readOnly} onChanged={onChanged} /></MemoryRouter></MantineProvider>);

test("an issue taken out of the goal is listed under Removed, and Add back holds it again", async () => {
  const sent = serve();
  const changed = vi.fn();
  show(false, changed);
  fireEvent.click(await screen.findByRole("button", { name: "Removed (1)" }));
  expect(screen.getByText(/doesn't bring these back/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Add back: One line about Cloud SQL" }));
  await waitFor(() => expect(changed).toHaveBeenCalled());
  expect(sent).toEqual([{ url: "/v1/goals/g-1/issues", body: { refs: ["jira:VL-1"] } }]);
});

test("an ended goal lists what it removed with no Add back, and a goal that removed nothing shows nothing", async () => {
  serve();
  const { unmount } = show(true);
  fireEvent.click(await screen.findByRole("button", { name: "Removed (1)" }));
  expect(screen.queryByRole("button", { name: /^Add back/ })).toBeNull();
  unmount();
  serve([]);
  show();
  await waitFor(() => expect(screen.queryByTestId("removed-issues")).toBeNull());
});
