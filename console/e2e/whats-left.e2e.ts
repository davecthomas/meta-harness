import { expect, test } from "@playwright/test";
import { serve } from "./world";

// A goal's What's left starts one goal from items in different groups (src/features/goals/WhatsLeft.tsx). jsdom
// lays nothing out, so only a real browser can say that checking an item moves nothing on the page.

test("two items checked in different groups start one goal, planned first, and the page goes to it", async ({ page }) => {
  const sent: unknown[] = [];
  await serve(page, {
    take: (route, url) => {
      if (route.request().method() !== "POST" || url.pathname !== "/v1/goals/g-1/whats-left/goal") return false;
      sent.push(route.request().postDataJSON());
      void route.fulfill({ status: 201, contentType: "application/json", body: JSON.stringify({ goal_id: "g-2", already: false }) });
      return true;
    },
  });
  await page.goto("/goals/g-1?tab=overview");
  const panel = page.getByTestId("whats-left");
  await panel.getByTestId("suggestion").first().waitFor();
  await page.waitForLoadState("networkidle");
  await expect(panel.getByRole("radio", { name: "Plan it first" })).toBeChecked();

  // Checking items moves no start button: each stays where it was in the panel, wherever the page has scrolled.
  const buttons = panel.getByRole("button", { name: "Start a goal from this" });
  const where = () => buttons.evaluateAll((all) => all.map((el) => {
    const box = el.getBoundingClientRect();
    return [Math.round(box.left), Math.round(box.top + window.scrollY)];
  }));
  const before = await where();
  expect(before).toHaveLength(2);
  await panel.getByRole("checkbox", { name: "Select Name the export's columns" }).check();
  await panel.getByRole("checkbox", { name: "Select Stream exports of more than ten thousand rows" }).check();
  expect(await where()).toEqual(before);

  await panel.getByRole("button", { name: "Start a goal from these 2" }).click();
  await expect(page).toHaveURL(/\/goals\/g-2$/);
  expect(sent).toHaveLength(1);
  const body = sent[0] as { items: string[]; plan_only: boolean };
  expect([...body.items].sort()).toEqual(["abc123abc123", "github:o/r#11"]);
  expect(body.plan_only).toBe(true);
});
