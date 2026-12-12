import { expect, test, type BrowserContext } from "@playwright/test";
import { answer } from "./world";

// What jsdom cannot show of connecting GitHub from a page with unsaved work (startConnect in
// src/features/github/GitHubConnect.tsx). The browser opens the new tab at the press and GitHub loads into it once
// its address is known. The first page keeps what was typed. Back from GitHub, the new tab says where the work is
// and stays put. GitHub is never reached: its sign-in page sends the tab straight back with a code, as GitHub
// does once the person agrees.

const APPROVAL = "https://github.com/login/oauth/authorize?client_id=cid&state=n1";
const BACK = "/github/connected?code=abc&state=n1";
const NOW = "2026-12-02T10:00:00Z";
const NONE = { enabled: true, why_off: null, state: "none", connected: false, login: null, scopes: "", workflows: false, connected_at: null, owners: [] };
const CONNECTED = { ...NONE, state: "connected", connected: true, login: "octo-dave", scopes: "repo workflow", workflows: true, connected_at: NOW };
// What the planner says to a goal saved before its creator connected GitHub (planner/service.py, CONNECT_FIRST).
const CONNECT_FIRST = "connect your GitHub account first: a goal works on GitHub as you, in the repos your account can push to. Press Connect GitHub, then create the goal again";
const TYPED = "Make the export faster for big files.";

// Answers /v1 and /auth in every tab of the context, from the fake world, for an operator with no GitHub
// connection until the new tab saves one, and stands in for GitHub's sign-in page. `asked` gathers each request.
async function serve(context: BrowserContext, origin: string, asked: string[]): Promise<void> {
  let connected = false;
  await context.addInitScript(() => {
    class Quiet { close() {} addEventListener() {} removeEventListener() {} }
    (window as unknown as { EventSource: unknown }).EventSource = Quiet;
  });
  await context.route(/\/(v1|auth)\//, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const said = `${request.method()} ${url.pathname}`;
    asked.push(said);
    let status = 200;
    let body: unknown;
    if (said === "GET /v1/github/connection") body = connected ? CONNECTED : NONE;
    else if (said === "POST /v1/github/connect") body = { url: APPROVAL };
    else if (said === "POST /v1/github/connection") {
      connected = true;
      body = CONNECTED;
    } else if (said === "POST /v1/goals/title") body = { title: "Faster export" };
    else if (said === "POST /v1/goals") [status, body] = [409, { detail: CONNECT_FIRST }];
    else if (said === "POST /auth/stream-ticket") body = { base: "", ticket: null };
    else if (request.method() === "GET") body = answer("working", url);
    if (body === undefined) [status, body] = [404, { detail: "not stubbed" }];
    await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
  });
  await context.route("https://github.com/**", async (route) => {
    asked.push(`GitHub ${route.request().url()}`);
    await route.fulfill({ status: 302, headers: { location: `${origin}${BACK}` } });
  });
}

test("Connect GitHub from an unsaved New goal opens GitHub in a new tab, which says the work is in the first tab", async ({ page, context, baseURL }) => {
  const asked: string[] = [];
  await serve(context, baseURL!, asked);
  await page.goto("/goals/new");
  await page.getByTestId("source-describe").click();
  await expect(page.getByRole("checkbox", { name: "o/r" })).toBeChecked();
  await page.getByTestId("step-2").getByRole("button", { name: "Continue" }).click();
  await page.getByTestId("description").fill(TYPED);
  await page.getByTestId("step-3").getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Save and plan" }).click();
  const refused = page.getByTestId("goal-not-saved");
  await expect(refused).toContainText("connect your GitHub account first");

  const opened = context.waitForEvent("page");
  await refused.getByRole("button", { name: "Connect GitHub" }).click();
  const tab = await opened;

  // The new tab asked for GitHub's address, and came back to the page that finishes the connection.
  await expect.poll(() => asked).toContain(`GitHub ${APPROVAL}`);
  const done = tab.getByTestId("github-connected");
  await expect(done).toContainText("GitHub is connected as octo-dave.");
  await expect(done).toContainText("Your work is still in the tab you came from. You can close this tab.");
  await expect(done.getByRole("link", { name: "Open Settings" })).toBeVisible();
  expect(asked).toContain("POST /v1/github/connection");
  // It stays put: once the service has answered, it does not move on to Settings or anywhere else.
  await tab.waitForLoadState("networkidle");
  expect(tab.url()).toBe(`${baseURL}${BACK}`);
  await expect(done).toBeVisible();
  // GitHub's page got no hold on the first one.
  expect(await tab.evaluate(() => window.opener)).toBeNull();

  // The first page is still the form, with what was typed, and kept no mark of the trip.
  expect(new URL(page.url()).pathname).toBe("/goals/new");
  await expect(page.getByTestId("answer-3")).toHaveText(TYPED);
  expect(await page.evaluate(() => window.sessionStorage.getItem("mh:github-return-to"))).toBeNull();
});
