import { expect, test } from "@playwright/test";
import { answer, serve } from "./world";

for (const samePerson of [false, true]) {
  const outcome = samePerson ? "the same person returns to the goal" : "another person cannot see the previous goal";
  test(`after expiry, ${outcome}`, async ({ page }) => {
    const first = "ana@example.com";
    const next = samePerson ? first : "bo@example.com";
    let identity: string | null = first;
    await serve(page, {
      take(route, url) {
        const path = url.pathname;
        if (path === "/auth/config") {
          void route.fulfill({ json: { google_client_id: "example" } });
        } else if (path === "/auth/google") {
          identity = next;
          void route.fulfill({ json: { identity } });
        } else if (identity === null) {
          void route.fulfill({ status: 401, json: { detail: "not signed in" } });
        } else if (path === "/v1/me") {
          void route.fulfill({ json: { identity } });
        } else if (identity !== first && path.startsWith("/v1/") && route.request().method() === "GET") {
          const body = answer("empty", url);
          void route.fulfill(body === undefined ? { status: 404, json: { detail: "not found" } } : { json: body });
        } else return false;
        return true;
      },
    });
    // Observe the quiet stream supplied by serve on each document, before the app starts.
    await page.addInitScript(() => {
      document.addEventListener("readystatechange", () => {
        window.EventSource = class extends EventSource {
          constructor(url: string | URL) {
            super(url);
            document.documentElement.dataset.stream = "open";
          }
          close() {
            super.close();
            document.documentElement.dataset.stream = "closed";
          }
        };
      }, { once: true });
    });
    const root = page.locator("html");
    await page.goto("/goals/g-1?tab=overview");
    await expect(page.getByRole("main")).toContainText("Make the export faster.");
    await expect(root).toHaveAttribute("data-stream", "open");
    const address = page.url();
    // Supply a local sign-in button.
    await page.evaluate(() => {
      let press: () => void;
      window.google = {
        accounts: {
          id: {
            initialize: ({ callback }) => { press = () => callback({ credential: "test" }); },
            renderButton(element) {
              const button = document.createElement("button");
              button.textContent = "Test sign-in";
              button.onclick = press;
              element.replaceChildren(button);
            },
            disableAutoSelect() {},
          },
        },
      };
    });

    identity = null;
    await page.getByRole("button", { name: "Toggle theme" }).click();
    await expect(page.getByTestId("session-ended")).toBeVisible();
    await expect(root).toHaveAttribute("data-stream", "closed");
    await page.getByRole("button", { name: "Test sign-in" }).click();
    await expect(page.getByRole("heading", { name: samePerson ? "Held goal" : "No such goal" })).toBeVisible();
    await expect(page).toHaveURL(address);
    if (samePerson) await expect(page.getByRole("main")).toContainText("Make the export faster.");
    else await expect(page.locator("body")).not.toContainText("Make the export faster.");
    await expect(root).toHaveAttribute("data-stream", "open");
  });
}
