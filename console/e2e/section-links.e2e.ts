// Created by Muxxy in run t-b5a2169528c6:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test, type Page } from "@playwright/test";
import { serve } from "./world";

// A link to one section of a page shows the section below the fixed top bar (html's scroll-padding-top in
// src/styles.css). jsdom lays nothing out, so only a real browser can say where a section lands.

// What the signed-in person is: a sysadmin, or a sysadmin viewing Muxxy as another role (a taller bar).
async function open(page: Page, path: string, view: "sysadmin" | "user"): Promise<void> {
  await serve(page, {
    shape: (body) => (body && typeof body === "object" && "identity" in body && "roles" in body ? { ...body, view } : body),
  });
  await page.goto(path);
}

// The bottom of the top bar, in pixels from the top of the window.
async function barBottom(page: Page): Promise<number> {
  const box = await page.getByRole("banner").boundingBox();
  if (!box) throw new Error("the top bar is not drawn");
  return box.y + box.height;
}

async function expectBelowBar(page: Page, target: ReturnType<Page["locator"]>): Promise<void> {
  await expect(target).toBeVisible();
  // The browser settles the jump to the address's section after the page draws.
  await expect.poll(async () => (await target.boundingBox())?.y ?? -1).toBeGreaterThanOrEqual(await barBottom(page) - 0.5);
}

for (const id of ["github", "model-keys"]) {
  test(`/settings#${id} shows its section below the top bar`, async ({ page }) => {
    await open(page, `/settings#${id}`, "sysadmin");
    await expectBelowBar(page, page.locator(`#${id}`));
  });
}

for (const view of ["sysadmin", "user"] as const) {
  test(`a Help topic opened by its link shows its title below the top bar (${view === "user" ? "View as mode" : "sysadmin"})`, async ({ page }) => {
    await open(page, "/help", view);
    const link = page.getByTestId("help-sections").getByRole("link").last();
    const title = (await link.textContent()) ?? "";
    await link.click();
    await expectBelowBar(page, page.locator("section").getByRole("heading", { name: title, exact: true }));
    if (view === "user") await expect(page.getByTestId("view-as-banner")).toBeVisible();
  });
}
