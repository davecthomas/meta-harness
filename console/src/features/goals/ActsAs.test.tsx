import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Goal } from "../../api";
import { changed, READS_AGAIN } from "../../data";
import { NOTHING_CHANGED } from "../../action";
import { theme } from "../../theme";
import { ActsAs } from "./ActsAs";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
const GOAL = { id: "g-1" } as Goal;
const show = (readOnly = false) => render(<MantineProvider theme={theme}><MemoryRouter><ActsAs goal={GOAL} readOnly={readOnly} /></MemoryRouter></MantineProvider>);

test("a goal with no operator says it uses the app, and a connected operator can take it over", async () => {
  const sent: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      sent.push(String(url));
      return json({ acts_as: "pat", login: "octo-pat", state: "connected", mine: true, can_take: false });
    }
    return json({ acts_as: null, login: null, state: null, mine: false, can_take: true });
  });
  show();
  expect((await screen.findByTestId("acts-as")).textContent).toContain("The Muxxy GitHub App");
  fireEvent.click(screen.getByRole("button", { name: "Act as me" }));
  await waitFor(() => expect(screen.getByTestId("acts-as").textContent).toContain("octo-pat (you)"));
  expect(sent).toEqual(["/v1/goals/g-1/act-as-me"]);
  expect(screen.queryByRole("button", { name: "Act as me" })).toBeNull();
});

test("a takeover shows at once, and a later change to whose access the goal uses shows too", async () => {
  let now: Record<string, unknown> = { acts_as: null, login: null, state: null, mine: false, can_take: true };
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) =>
    init?.method === "POST" ? json({ acts_as: "pat", login: "octo-pat", state: "connected", mine: true, can_take: false }) : json(now));
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Act as me" }));
  await waitFor(() => expect(screen.getByTestId("acts-as").textContent).toContain("octo-pat (you)"));
  // Another operator takes the goal over: the change the stream tells reads it again.
  now = { acts_as: "sam", login: "octo-sam", state: "connected", mine: false, can_take: true };
  await act(() => changed({ kinds: ["goal"], goal: GOAL.id }));
  await waitFor(() => expect(screen.getByTestId("acts-as").textContent).toContain("octo-sam"));
  // That operator's connection breaks: a change to an account, which names no goal, reads it again too.
  now = { ...now, state: "broken" };
  await act(() => changed({ kinds: ["account"] }));
  await waitFor(() => expect(screen.getByTestId("acts-as").textContent).toContain("GitHub refused the connection"));
});

test("a goal whose owner's connection broke offers to be taken over only to someone who may take it", async () => {
  const broken = { acts_as: "sam", login: "octo-sam", state: "broken", mine: false };
  let now = { ...broken, can_take: false };
  vi.stubGlobal("fetch", () => json(now));
  show();
  expect((await screen.findByTestId("acts-as")).textContent).toContain("Its owner can reconnect in Settings.");
  now = { ...broken, can_take: true };
  await act(() => changed({ kinds: ["account"] }));
  await waitFor(() => expect(screen.getByTestId("acts-as").textContent).toContain("Its owner can reconnect in Settings, or you can take it over."));
});

test("whose access the goal uses that cannot be read says why once, and that the page tries again", async () => {
  vi.stubGlobal("fetch", () => json({ detail: "The planner is restarting. Try again." }, 503));
  show();
  const alert = await screen.findByTestId("error-alert");
  expect(alert.textContent).toContain("The planner is restarting. Try again.");
  // The store reads it again by itself: the alert says when, beside its own Reload.
  expect(alert.textContent).toContain(READS_AGAIN);
  expect(alert.textContent).not.toContain("Reload the page");
  expect(alert.textContent).not.toContain("..");
  expect(screen.getByRole("button", { name: "Reload to try again" })).toBeTruthy();
});

test("Act as me is busy from the press until the row shows the new account", async () => {
  let reply: (response: Response) => void = () => undefined;
  const sent: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method !== "POST") return json({ acts_as: null, login: null, state: null, mine: false, can_take: true });
    sent.push(String(url));
    return new Promise<Response>((done) => (reply = done));
  });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Act as me" }));
  const busy = await screen.findByRole("button", { name: "Taking over…" });
  expect(busy.getAttribute("aria-busy")).toBe("true");
  fireEvent.click(busy);
  expect(sent).toEqual(["/v1/goals/g-1/act-as-me"]);
  reply(new Response(JSON.stringify({ acts_as: "pat", login: "octo-pat", state: "connected", mine: true, can_take: false }), { status: 200, headers: { "Content-Type": "application/json" } }));
  await waitFor(() => expect(screen.getByTestId("acts-as").textContent).toContain("octo-pat (you)"));
});

test("a connection that no longer works says the goal stops, with the button that fixes it", async () => {
  vi.stubGlobal("fetch", () => json({ acts_as: "dave", login: "octo-dave", state: "broken", mine: true, can_take: false }));
  show();
  const row = await screen.findByTestId("acts-as");
  expect(row.textContent).toContain("GitHub refused the connection");
  expect(row.textContent).toContain("The goal will stop the next time it needs GitHub. Reconnect to carry on.");
  expect(screen.getByRole("button", { name: "Reconnect GitHub" })).toBeTruthy();
});

test("a refused takeover says why beside the button, and a closed goal offers none", async () => {
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) =>
    init?.method === "POST"
      ? json({ detail: "your GitHub connection cannot push to o/a, which this goal changes. Get push access to it." }, 422)
      : json({ acts_as: "dave", login: "octo-dave", state: "connected", mine: false, can_take: true }));
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Act as me" }));
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("cannot push to o/a");
  expect(failed.textContent).toContain(NOTHING_CHANGED);
  expect(failed.parentElement?.contains(screen.getByRole("button", { name: "Act as me" }))).toBe(true);
  expect(screen.queryByTestId("error-alert")).toBeNull();
  cleanup();
  show(true);
  await screen.findByTestId("acts-as");
  expect(screen.queryByRole("button", { name: "Act as me" })).toBeNull();
});
