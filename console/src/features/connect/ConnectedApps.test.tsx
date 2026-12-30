import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { dateTime } from "../../display";
import { theme } from "../../theme";
import type { UserSettings } from "../../api";
import { ConnectedApps } from "./ConnectedApps";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const respond = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

// Where the edge says an app connects, which need not be the address this page is open at.
const ADDRESS = "https://muxxy.example/mcp";
const CLAUDE = { id: "c-1", app: "Claude", created_at: "2026-12-20T15:04:00+00:00", last_used_at: "2026-12-28T09:30:00+00:00" };
const CODE = { id: "c-2", app: "Claude Code", created_at: "2026-12-27T11:00:00+00:00", last_used_at: null };

// The planner, as the section sees it. reads: every read of the list. sent: every change, by method and path.
function show(first: unknown[], answer?: (method: string, url: string) => Response, mcpAddress: string | null = ADDRESS) {
  const reads: string[] = [];
  const sent: string[] = [];
  const saved: UserSettings[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (url === "/auth/config") return Promise.resolve(respond({ google_client_id: "client-1", mcp_address: mcpAddress }));
    if (method === "GET") reads.push(url);
    else sent.push(`${method} ${url}`);
    return Promise.resolve(answer?.(method, url) ?? respond({ connections: first }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><ConnectedApps mayMerge={false} save={(change) => { saved.push(change({} as UserSettings)); return Promise.resolve(); }} /></MemoryRouter></MantineProvider>);
  return { reads, sent, saved };
}

test("each connected app is listed with when it connected and when it was last used, and the address to give an app", async () => {
  show([CODE, CLAUDE]);

  const claude = await screen.findByTestId("connected-app-c-1");
  expect(claude.textContent).toContain("Claude");
  expect(claude.textContent).toContain(`Connected ${dateTime(CLAUDE.created_at)}`);
  expect(claude.textContent).toContain(`Last used ${dateTime(CLAUDE.last_used_at)}`);
  const code = screen.getByTestId("connected-app-c-2");
  expect(code.textContent).toContain("Claude Code");
  expect(code.textContent).toContain("Not used yet");
  expect(within(claude).getByRole("button", { name: "Disconnect Claude" })).toBeTruthy();
  expect((await screen.findByTestId("mcp-address")).textContent).toBe(ADDRESS);
  expect(screen.getByRole("button", { name: "Copy the address" })).toBeTruthy();
});

test("Disconnect asks first, then takes the row away with no second read of the list", async () => {
  const { reads, sent } = show([CODE, CLAUDE], (method) => respond({ connections: method === "DELETE" ? [CODE] : [CODE, CLAUDE] }));

  fireEvent.click(within(await screen.findByTestId("connected-app-c-1")).getByRole("button", { name: "Disconnect Claude" }));
  expect(sent).toEqual([]);
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("Claude can no longer see your repos, goals and plans, create goals or approve plans.");
  fireEvent.click(within(dialog).getByRole("button", { name: "Disconnect" }));

  await waitFor(() => expect(screen.queryByTestId("connected-app-c-1")).toBeNull());
  expect(screen.getByTestId("connected-app-c-2")).toBeTruthy();
  expect(sent).toEqual(["DELETE /v1/me/connections/c-1"]);
  expect(reads).toEqual(["/v1/me/connections"]);
});

test("a Disconnect that fails says why beside its button, and the app stays listed", async () => {
  show([CLAUDE], (method) => (method === "DELETE" ? respond({ detail: "No connected app c-1." }, 404) : respond({ connections: [CLAUDE] })));

  fireEvent.click(within(await screen.findByTestId("connected-app-c-1")).getByRole("button", { name: "Disconnect Claude" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Disconnect" }));

  const failed = await within(dialog).findByTestId("confirm-failed");
  expect(failed.textContent).toContain("No connected app c-1.");
  expect(screen.getByTestId("connected-app-c-1")).toBeTruthy();
});

test("with no app connected, the section says how to connect one", async () => {
  show([]);

  const none = await screen.findByTestId("connected-apps-none");
  expect(none.textContent).toContain("No app is connected.");
  const how = screen.getByTestId("connected-apps-how").textContent ?? "";
  expect(how).toContain("add this address to it as an MCP server");
  expect((await screen.findByTestId("mcp-address")).textContent).toBe(ADDRESS);
  expect(screen.queryByRole("button", { name: /^Disconnect/ })).toBeNull();
});

test("a list that cannot be read says why, and still shows the address", async () => {
  show([], () => respond({ detail: "Muxxy is restarting." }, 503));

  expect((await screen.findByTestId("error-alert")).textContent).toContain("Muxxy is restarting.");
  expect((await screen.findByTestId("mcp-address")).textContent).toBe(ADDRESS);
  expect(screen.queryByTestId("connected-apps-none")).toBeNull();
});

test("on a local stack, whose edge names no address, it is the one this page is open at", async () => {
  show([], undefined, null);

  expect((await screen.findByTestId("mcp-address")).textContent).toBe(`${window.location.origin}/mcp`);
});

test("the switch that lets apps use Assertive and YOLO is off until the person turns it on", async () => {
  const { saved } = show([]);

  const field = await screen.findByRole("switch", { name: "Let apps connected via MCP use Assertive and YOLO mode" });
  expect((field as HTMLInputElement).checked).toBe(false);
  expect(screen.getByTestId("apps-may-merge").textContent).toContain("When this is on, Muxxy makes more independent decisions, such as merging pull requests for those goals.");
  fireEvent.click(field);

  await waitFor(() => expect(saved).toEqual([{ apps_may_merge: true }]));
});

test("the i beside the switch says what off and on each do, and opening it changes nothing", async () => {
  const { saved } = show([]);

  fireEvent.click(await screen.findByRole("button", { name: "What's this for? Assertive and YOLO mode" }));

  const help = (await screen.findByRole("dialog", { name: "Assertive and YOLO mode" })).textContent;
  expect(help).toContain("Off: apps can create Chill and Standard goals. You merge each pull request yourself.");
  expect(help).toContain("On: apps can also create and approve Assertive and YOLO goals. Muxxy merges each pull request once its checks and review pass.");
  expect(help).toContain("This applies to every app you connect via MCP.");
  expect(saved).toEqual([]);
});
