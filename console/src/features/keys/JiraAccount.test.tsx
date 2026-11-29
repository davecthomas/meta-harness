import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { retries } from "../../client";
import { theme } from "../../theme";
import { JiraAccountSection, type MyTrackers } from "./JiraAccount";

retries.baseMs = 0;
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const NONE: MyTrackers = { enabled: true, jira: { set: false, account: "", hint: "", set_at: null } };
const SET: MyTrackers = { enabled: true, jira: { set: true, account: "ana@work.example", hint: "WXYZ", set_at: "2026-11-29T10:00:00Z" } };

function show(first: MyTrackers) {
  const asked: { method: string; url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method !== "GET") asked.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
    const answer = method === "GET" ? first : method === "PUT" ? SET : NONE;
    return Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><JiraAccountSection /></MemoryRouter></MantineProvider>);
  return asked;
}

test("a user connects their Jira account, and then sees the account and never the token", async () => {
  const asked = show(NONE);
  const section = await screen.findByTestId("jira-account");
  expect(section.textContent).toContain("Not connected");
  const save = screen.getByRole("button", { name: "Save" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Jira account"), { target: { value: " ana@work.example " } });
  const token = screen.getByLabelText("Jira API token") as HTMLInputElement;
  expect(token.type).toBe("password");
  fireEvent.change(token, { target: { value: "ATATT3x-secret-WXYZ" } });
  fireEvent.click(save);
  await waitFor(() => expect(asked).toEqual([{ method: "PUT", url: "/v1/me/trackers/jira", body: { account: "ana@work.example", token: "ATATT3x-secret-WXYZ" } }]));
  await waitFor(() => expect(screen.getByTestId("jira-account").textContent).toContain("Connected as ana@work.example, token ends in WXYZ"));
  expect((screen.getByLabelText("Jira API token") as HTMLInputElement).value).toBe("");
});

test("a connected account can be removed", async () => {
  const asked = show(SET);
  fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
  await waitFor(() => expect(asked).toEqual([{ method: "DELETE", url: "/v1/me/trackers/jira", body: null }]));
  await waitFor(() => expect(screen.getByTestId("jira-account").textContent).toContain("Not connected"));
});

test("with users' sign-ins off in the deployment, the section is not shown", async () => {
  show({ ...NONE, enabled: false });
  await waitFor(() => expect(screen.queryByTestId("jira-account")).toBeNull());
});
