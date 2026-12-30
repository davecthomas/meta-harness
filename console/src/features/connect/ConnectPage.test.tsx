import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "../../App";
import { theme } from "../../theme";
import { ConnectPage } from "./ConnectPage";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const respond = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

// The sealed request the edge opens the page with, and what it says of the app that asked.
const REQUEST = "sealed-request-1";
const DETAILS = { app: "Claude", host: "claude.ai", this_computer: false, who: "dave@example.com" };
const ALLOWED = "https://claude.ai/api/mcp/auth_callback?code=c-1&state=s-1&iss=https%3A%2F%2Fmuxxy.example.test";
const CANCELED = "https://claude.ai/api/mcp/auth_callback?error=access_denied&state=s-1&iss=https%3A%2F%2Fmuxxy.example.test";

type Answers = Record<string, () => Promise<Response>>;

// The edge, as the page sees it. sent: each request the page made with a body, by its path.
function edge(answers: Answers = {}) {
  const sent: { path: string; body: unknown }[] = [];
  const all: Answers = {
    "/auth/connect/details": () => respond(DETAILS),
    "/auth/connect/allow": () => respond({ redirect: ALLOWED }),
    "/auth/connect/cancel": () => respond({ redirect: CANCELED }),
    ...answers,
  };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.body) sent.push({ path: url, body: JSON.parse(String(init.body)) });
    return all[url]?.() ?? respond({ detail: "not stubbed" }, 404);
  });
  return sent;
}

// Where the page sent the browser.
function leaving(): string[] {
  const went: string[] = [];
  vi.stubGlobal("location", { ...window.location, assign: (url: string) => went.push(url) });
  return went;
}

function show(at = `/connect?request=${REQUEST}`) {
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[at]}><ConnectPage /></MemoryRouter></MantineProvider>);
}

test("the page names the app, where the browser goes back to and who is signed in, and says what the app can do", async () => {
  const sent = edge();
  show();

  expect(await screen.findByRole("heading", { level: 1, name: "Connect Claude to Muxxy?" })).toBeTruthy();
  const page = screen.getByTestId("connect-app").textContent ?? "";
  expect(page).toContain("You are signed in as dave@example.com.");
  expect(page).toContain("Your browser goes back to claude.ai");
  expect(page).toContain("The app gave the name Claude itself. Muxxy cannot check it.");
  expect(page).toContain("See your repos, your goals, their plans and their tasks");
  expect(page).toContain("Create goals, which spend up to your saved budget");
  expect(page).toContain("Change a goal's plan, and ask Muxxy to plan it again, which costs money");
  expect(page).toContain("Approve a plan, which starts work that spends the goal's budget");
  expect(page).not.toContain("merge themselves");
  expect(screen.queryByTestId("connect-this-computer")).toBeNull();
  expect(screen.getByRole("button", { name: "Allow" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Cancel" })).toBeTruthy();
  // The page shows what the edge read from the request, and reads nothing of it itself.
  expect(sent).toEqual([{ path: "/auth/connect/details", body: { request: REQUEST } }]);
});

const MERGES = "Merge pull requests, and create and approve goals that merge themselves";
const mergeSwitch = () => screen.findByRole("switch", { name: "Let connected apps merge pull requests, and create and approve goals that merge themselves" });

test("a person who lets apps make goals that merge themselves is told this app can too, with the switch on", async () => {
  edge({ "/v1/me/settings": () => respond({ planner: { repos: [] }, apps_may_merge: true }) });
  show();

  expect(await screen.findByText(MERGES)).toBeTruthy();
  expect(((await mergeSwitch()) as HTMLInputElement).checked).toBe(true);
});

test("the switch for goals that merge themselves is off until the person turns it on here, which saves it", async () => {
  let saved = { planner: { repos: ["acme/web"] }, apps_may_merge: false };
  const sent = edge({ "/v1/me/settings": () => respond(saved) });
  const answered = globalThis.fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me/settings" && init?.body) saved = JSON.parse(String(init.body));
    return answered(url, init);
  });
  show();
  const field = (await mergeSwitch()) as HTMLInputElement;
  expect(field.checked).toBe(false);
  expect(screen.queryByText(MERGES)).toBeNull();

  fireEvent.click(field);

  expect(await screen.findByText(MERGES)).toBeTruthy();
  // The one setting changes and the rest are sent as they were.
  expect(sent.filter((each) => each.path === "/v1/me/settings")).toEqual([
    { path: "/v1/me/settings", body: { planner: { repos: ["acme/web"] }, apps_may_merge: true } },
  ]);
});

test("Allow alone leaves the switch as it was", async () => {
  const sent = edge({ "/v1/me/settings": () => respond({ planner: { repos: [] }, apps_may_merge: false }) });
  const went = leaving();
  show();
  await mergeSwitch();

  fireEvent.click(screen.getByRole("button", { name: "Allow" }));

  await waitFor(() => expect(went).toEqual([ALLOWED]));
  expect(sent.map((each) => each.path)).toEqual(["/auth/connect/details", "/auth/connect/allow"]);
});

test("Allow sends the browser to the address in the edge's answer", async () => {
  const sent = edge();
  const went = leaving();
  show();

  fireEvent.click(await screen.findByRole("button", { name: "Allow" }));

  await waitFor(() => expect(went).toEqual([ALLOWED]));
  expect(sent.at(-1)).toEqual({ path: "/auth/connect/allow", body: { request: REQUEST } });
});

test("Cancel sends the browser to the address that tells the app it was refused, and allows nothing", async () => {
  const sent = edge();
  const went = leaving();
  show();

  fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));

  await waitFor(() => expect(went).toEqual([CANCELED]));
  expect(sent.map((each) => each.path)).toEqual(["/auth/connect/details", "/auth/connect/cancel"]);
});

test("an app on this computer comes with a warning, and no other app does", async () => {
  edge({ "/auth/connect/details": () => respond({ ...DETAILS, app: "Claude Code", host: "localhost", this_computer: true }) });
  show();

  const warning = await screen.findByTestId("connect-this-computer");
  expect(warning.textContent).toContain("Go on only if you started connecting it just now.");
  expect(screen.getByRole("heading", { level: 1, name: "Connect Claude Code to Muxxy?" })).toBeTruthy();
});

test.each([
  ["a request that expired or was changed", `/connect?request=${REQUEST}`],
  ["an address with no request", "/connect"],
])("%s says to start again from the app and offers neither button", async (_name, at) => {
  const sent = edge({ "/auth/connect/details": () => respond({ detail: "This request to connect an app has expired or was changed." }, 422) });
  show(at);

  const again = await screen.findByTestId("connect-start-again");
  expect(again.textContent).toContain("Go back to the app and connect it again.");
  expect(screen.queryByRole("button", { name: "Allow" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
  expect(screen.getByRole("heading", { level: 1, name: "Connect an app" })).toBeTruthy();
  expect(sent.filter((each) => each.path !== "/auth/connect/details")).toEqual([]);
});

test("an Allow the edge refuses says why beside the button, and the browser stays", async () => {
  edge({ "/auth/connect/allow": () => respond({ detail: "This request to connect an app has expired or was changed." }, 422) });
  const went = leaving();
  show();

  fireEvent.click(await screen.findByRole("button", { name: "Allow" }));

  expect(await screen.findByText(/This request to connect an app has expired or was changed\./)).toBeTruthy();
  expect(went).toEqual([]);
});

test("a person who signs in first comes to the same page, with the same request", async () => {
  let signedIn = false;
  const details: unknown[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/me") return signedIn ? respond({ identity: "dave@example.com" }) : respond({ detail: "not signed in" }, 401);
    if (url === "/auth/config") return respond({ google_client_id: "client.apps.googleusercontent.com" });
    if (url === "/auth/google") {
      signedIn = true;
      return respond({ identity: "dave@example.com" });
    }
    if (url === "/auth/connect/details") {
      details.push(JSON.parse(String(init?.body)));
      return signedIn ? respond(DETAILS) : respond({ detail: "not signed in" }, 401);
    }
    return respond({ detail: "not stubbed" }, 404);
  });
  // Google Identity Services, as the page sees it: the button calls back with an ID token.
  let callback: ((r: { credential: string }) => void) | null = null;
  vi.stubGlobal("google", {
    accounts: {
      id: {
        initialize: (options: { callback: (r: { credential: string }) => void }) => (callback = options.callback),
        renderButton: (element: HTMLElement) => (element.textContent = "Sign in with Google"),
        disableAutoSelect: () => undefined,
      },
    },
  });
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[`/connect?request=${REQUEST}`]}><App /></MemoryRouter></MantineProvider>);

  expect(await screen.findByText("Sign in with Google")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Allow" })).toBeNull();
  callback!({ credential: "google-id-token" });

  expect(await screen.findByRole("heading", { level: 1, name: "Connect Claude to Muxxy?" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Allow" })).toBeTruthy();
  expect(details.at(-1)).toEqual({ request: REQUEST });
});
