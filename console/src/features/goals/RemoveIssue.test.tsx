import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { RemoveIssue } from "./RemoveIssue";

afterEach(() => vi.unstubAllGlobals());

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
  expect(asked).toEqual([["/v1/goals/g-1/issues/github:o/r%237?force=true", "DELETE"]]);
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
  expect(onRemoved).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Close it" }));
  await waitFor(() => expect(onRemoved).toHaveBeenCalled());
  expect(asked.map(([url, method]) => `${method} ${url}`)).toEqual([
    "DELETE /v1/goals/g-1/issues/jira:VL-7",
    "POST /v1/goals/g-1/issues/jira:VL-7/close",
    "POST /v1/goals/g-1/issues/jira:VL-7/close",
  ]);
});
