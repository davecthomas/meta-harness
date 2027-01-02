import { expect, test, type Locator } from "@playwright/test";
import { serve } from "./world";

// The save-or-discard prompt (components/UnsavedChanges.tsx) can open while another dialog is open: on
// Configuration, Make active asks to save or discard the staged changes before an older version is made active,
// and its own dialog stays open, busy, until that is answered. The prompt is drawn on top of that dialog and takes
// the keyboard, so what a person sees on top is what they press and type into (WCAG 2.4.11 Focus Not Obscured).

// Whether a press at the center of each of these lands on it, and not on something drawn over it.
async function onTop(buttons: Locator[]): Promise<string[]> {
  const under: string[] = [];
  for (const button of buttons) {
    const hit = await button.evaluate((el) => {
      const box = el.getBoundingClientRect();
      const top = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
      return !!top && (top === el || el.contains(top));
    });
    if (!hit) under.push((await button.textContent()) ?? "");
  }
  return under;
}

test("the save prompt opens on top of the Make active dialog, takes the keyboard, and a press on each of its buttons lands on it", async ({ page }) => {
  const { asked } = await serve(page);
  // The setting this test changes is under More settings, which this person left open.
  await page.addInitScript(() => window.localStorage.setItem("mh:fold:/config:more-settings", "open"));
  await page.goto("/config?kind=ai_models");
  await page.locator("main").first().waitFor();
  await page.waitForLoadState("networkidle");

  // Stage one change on the active version, then make the older one active.
  await page.getByRole("button", { name: "Edit When every model in a tier has failed" }).click();
  await page.getByRole("option", { name: "Fail the task" }).click();
  await expect(page.getByText("1 change not saved yet")).toBeVisible();
  await page.getByRole("button", { name: "Make active" }).click();
  const ask = page.getByRole("dialog", { name: "Make version 1 active again?" });
  await ask.getByRole("button", { name: "Make active" }).click();

  const prompt = page.getByRole("dialog", { name: "Save your changes?" });
  await expect(prompt).toBeVisible();
  await expect(ask, "the Make active dialog stays open under the prompt").toBeVisible();
  await expect.poll(() => prompt.evaluate((el) => el.contains(document.activeElement)), { message: "the prompt takes the keyboard" }).toBe(true);
  const buttons = ["Keep editing", "Discard", "Save"].map((name) => prompt.getByRole("button", { name, exact: true }));
  expect(await onTop(buttons), "these buttons of the prompt are under the Make active dialog").toEqual([]);

  // Keep editing answers it: nothing is saved and nothing is made active.
  await buttons[0].click();
  await expect(prompt).toBeHidden();
  // The page checks its draft with the service as it is edited, which saves nothing.
  const sends = asked.filter((request) => !request.startsWith("GET ") && request.includes("/v1/config") && request !== "POST /v1/config/ai-models/draft");
  expect(sends, "Keep editing saves nothing and makes nothing active").toEqual([]);
});
