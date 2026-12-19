import { expect, test, type Locator, type Page } from "@playwright/test";
import { serve } from "./world";

// A goal's What's left starts one goal from items in different groups (src/features/goals/WhatsLeft.tsx). jsdom
// lays nothing out, so only a real browser can say that checking an item, or a refusal under a start button, moves
// nothing on the page.

// Where each control stands on the page, wherever the page has scrolled.
const where = (found: Locator) =>
  found.evaluateAll((all) => all.map((el) => {
    const box = el.getBoundingClientRect();
    return [Math.round(box.left), Math.round(box.top + window.scrollY), Math.round(box.width), Math.round(box.height)];
  }));

// The running goal's What's left, drawn, with every start answered by `answer`: what the service sent back, as a
// status and a body. Returns each start's body.
async function opened(page: Page, answer: { status: number; body: unknown }): Promise<unknown[]> {
  const sent: unknown[] = [];
  await serve(page, {
    take: (route, url) => {
      if (route.request().method() !== "POST" || url.pathname !== "/v1/goals/g-1/whats-left/goal") return false;
      sent.push(route.request().postDataJSON());
      void route.fulfill({ status: answer.status, contentType: "application/json", body: JSON.stringify(answer.body) });
      return true;
    },
  });
  await page.goto("/goals/g-1?tab=overview");
  await page.getByTestId("whats-left").getByTestId("suggestion").first().waitFor();
  await page.waitForLoadState("networkidle");
  return sent;
}

test("two items checked in different groups start one goal, planned first, and the page goes to it", async ({ page }) => {
  const sent = await opened(page, { status: 201, body: { goal_id: "g-2", already: false } });
  const panel = page.getByTestId("whats-left");
  await expect(panel.getByRole("radio", { name: "Plan it first" })).toBeChecked();

  // Checking items moves no start button: each stays where it was in the panel.
  const buttons = panel.getByRole("button", { name: /^Start a goal from/ });
  const before = await where(buttons);
  expect(before).toHaveLength(3);
  await panel.getByRole("checkbox", { name: "Select Name the export's columns" }).check();
  await panel.getByRole("checkbox", { name: "Select Stream exports of more than ten thousand rows" }).check();
  expect((await where(buttons)).map(([left, top]) => [left, top])).toEqual(before.map(([left, top]) => [left, top]));

  await panel.getByRole("button", { name: "Start a goal from these 2" }).click();
  await expect(page).toHaveURL(/\/goals\/g-2$/);
  expect(sent).toHaveLength(1);
  const body = sent[0] as { items: string[]; stops_after: string; plan_only: boolean };
  expect([...body.items].sort()).toEqual(["abc123abc123", "github:o/r#11"]);
  expect([body.stops_after, body.plan_only]).toEqual(["plan", true]);
});

// What the service says when one of the items started a goal already, with a long title.
const REFUSED =
  "\"Stream exports of more than ten thousand rows\" already started goal g-3 (Show how far an export has got, with a progress bar under the table that counts rows as they are written). Follow its work there, and leave it out of this one.";

for (const [width, height] of [[1280, 800], [390, 844]]) {
  test(`a long refusal wraps under the start button pressed and moves nothing else, ${width} px wide`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await opened(page, { status: 409, body: { detail: REFUSED } });
    const panel = page.getByTestId("whats-left");
    const bar = panel.getByTestId("whats-left-start");
    // The choice, what it costs, and the button that starts from every item checked.
    const fixed = bar.getByRole("radiogroup", { name: "How to start a goal" }).or(bar.getByTestId("whats-left-cost")).or(bar.getByRole("button"));
    await panel.getByRole("checkbox", { name: "Select Name the export's columns" }).check();
    await panel.getByRole("checkbox", { name: "Select Stream exports of more than ten thousand rows" }).check();
    const before = await where(fixed);
    expect(before).toHaveLength(3);
    // An item's button and title, from the item's corner: the items under a refusal move down as a whole.
    const item = panel.getByTestId("follow-up").first();
    const inItem = async () => {
      const [[left, top]] = await where(item);
      return (await where(item.getByRole("button").or(item.getByText("Name the export's columns", { exact: true })))).map(([x, y, w, h]) => [x - left, y - top, w, h]);
    };
    const itemBefore = await inItem();
    expect(itemBefore).toHaveLength(2);

    // Under the button that starts from every item checked.
    await bar.getByRole("button", { name: "Start a goal from these 2" }).click();
    const failed = bar.getByTestId("action-failed");
    await expect(failed).toContainText("Follow its work there");
    expect(await where(fixed)).toEqual(before);
    // It wraps in the button's own column, never wider than the page.
    const [column] = await where(bar.getByTestId("whats-left-start-checked"));
    const [box] = await where(failed);
    expect(box[0] + box[2]).toBeLessThanOrEqual(column[0] + column[2]);
    expect(box[0] + box[2]).toBeLessThanOrEqual(width);

    // Under an item's own button: the refusal moves to it, and its button and title stay as they were.
    await item.getByRole("button", { name: "Start a goal from this" }).click();
    const own = item.getByTestId("action-failed");
    await expect(own).toContainText("Follow its work there");
    await expect(failed).toHaveCount(0);
    expect(await where(fixed)).toEqual(before);
    expect(await inItem()).toEqual(itemBefore);
    const [[itemLeft, , itemWidth]] = await where(item);
    const [[ownLeft, , ownWidth]] = await where(own);
    expect(ownLeft + ownWidth).toBeLessThanOrEqual(itemLeft + itemWidth);
  });
}
