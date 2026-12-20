import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { CHECK_FIRST, NOTHING_CHANGED } from "../../action";
import { theme } from "../../theme";
import { RemoveIssue } from "./RemoveIssue";

afterEach(() => vi.unstubAllGlobals());

// Opens the dialog for jira:VL-7 and presses Remove from goal, its removal answered by `removal`.
async function pressRemove(removal: () => Promise<Response>) {
  const onRemoved = vi.fn();
  vi.stubGlobal("fetch", () => removal());
  render(
    <MantineProvider theme={theme}>
      <RemoveIssue goalId="g-1" issueRef="jira:VL-7" onRemoved={onRemoved} />
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Remove VL-7 from the goal" }));
  fireEvent.click(await screen.findByRole("button", { name: "Remove from goal" }));
  return { onRemoved, failed: await within(await screen.findByTestId("remove-issue")).findByTestId("action-failed") };
}

test("a refused removal says why and that nothing changed", async () => {
  const { onRemoved, failed } = await pressRemove(() =>
    Promise.resolve(new Response(JSON.stringify({ detail: "The goal has ended." }), { status: 409, headers: { "Content-Type": "application/json" } })),
  );
  expect(failed.textContent).toContain(`The goal has ended. ${NOTHING_CHANGED}`);
  expect(onRemoved).not.toHaveBeenCalled();
});

test("a removal with no answer says Muxxy may have removed the issue, with the error under Details", async () => {
  const { failed } = await pressRemove(() => Promise.reject(new TypeError("Failed to fetch")));
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain(NOTHING_CHANGED);
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
});

test("Remove from goal asks first, then removes the issue, forcing it only when a pull request is left open", async () => {
  const asked: [string, string | undefined][] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push([url, init?.method]);
    return Promise.resolve(new Response(JSON.stringify({ dropped: "github:o/r#7", task_canceled: "t-1" }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const onRemoved = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <RemoveIssue goalId="g-1" issueRef="github:o/r#7" effect={{ text: "Its task is canceled. Its pull request is open with work done: it stays open on GitHub, for you to merge or close there.", leaves_pull_request: true }} onRemoved={onRemoved} />
    </MantineProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Remove o/r#7 from the goal" }));
  expect((await screen.findByTestId("remove-issue")).textContent).toContain("it stays open on GitHub");
  expect(asked).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Remove from goal" }));

  await waitFor(() => expect(onRemoved).toHaveBeenCalled());
  expect(asked).toEqual([["/v1/goals/g-1/issues/github%3Ao/r%237?force=true", "DELETE"]]);
});

test("Close it as won't do removes the issue, then closes it, and a failed close is tried again without removing twice", async () => {
  const asked: [string, string | undefined][] = [];
  let closeFails = true;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push([url, init?.method]);
    if (url.endsWith("/close") && closeFails) {
      closeFails = false;
      return Promise.resolve(new Response(JSON.stringify({ detail: "jira:VL-7 was removed from the goal but is still open: no move to 'Abandoned'" }), { status: 502, headers: { "Content-Type": "application/json" } }));
    }
    const body = url.endsWith("/close") ? { ref: "jira:VL-7", closed: true } : { dropped: "jira:VL-7", task_canceled: null };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const onRemoved = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <RemoveIssue goalId="g-1" issueRef="jira:VL-7" onRemoved={onRemoved} />
    </MantineProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Remove VL-7 from the goal" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Close it as won't do" }));
  fireEvent.click(screen.getByRole("button", { name: "Remove from goal" }));
  await waitFor(() => expect(screen.getByTestId("remove-issue").textContent).toContain("still open"));
  // The removal went through, so the failure never says nothing changed, and says what is left to do.
  const failed = within(screen.getByTestId("remove-issue")).getByTestId("action-failed");
  expect(failed.textContent).not.toContain(NOTHING_CHANGED);
  expect(failed.textContent).toContain("The issue has left the goal. If it is still open in its tracker, press Close it to try again.");
  expect(onRemoved).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Close it" }));
  await waitFor(() => expect(onRemoved).toHaveBeenCalled());
  expect(asked.map(([url, method]) => `${method} ${url}`)).toEqual([
    "DELETE /v1/goals/g-1/issues/jira%3AVL-7",
    "POST /v1/goals/g-1/issues/jira%3AVL-7/close",
    "POST /v1/goals/g-1/issues/jira%3AVL-7/close",
  ]);
});

test("the x button has the tip Remove from goal and opens the confirm box", async () => {
  render(
    <MantineProvider theme={theme}>
      <RemoveIssue goalId="g-1" issueRef="jira:VL-7" onRemoved={vi.fn()} />
    </MantineProvider>,
  );
  const x = screen.getByRole("button", { name: "Remove VL-7 from the goal" });
  fireEvent.mouseEnter(x);
  expect(await screen.findByText("Remove from goal")).toBeTruthy();
  fireEvent.click(x);
  expect(await screen.findByTestId("remove-issue")).toBeTruthy();
});


test("no file under features/goals keeps a list of task statuses that can be removed", () => {
  const sources = import.meta.glob(["./**/*.ts", "./**/*.tsx", "!./**/*.test.ts", "!./**/*.test.tsx"], { query: "?raw", import: "default", eager: true }) as Record<string, string>;
  const named = Object.keys(sources).filter((f) => /canRemove|CANCELABLE/.test(sources[f]));
  expect(Object.keys(sources).length).toBeGreaterThan(10);
  expect(named).toEqual([]);
});
