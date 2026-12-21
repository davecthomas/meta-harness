import { expect, test, type Page } from "@playwright/test";
import { answer, serve } from "./world";

// A change to Muxxy's own repo that waits for a person: its page has one set of buttons that approve it, each names
// the commit the page shows, and the panel goes once the service answers that the change waits no more
// (src/features/tasks/ChangeApproval.tsx).

const HEAD = "9f3c1ab7d2e4";

// Opens the waiting change's page over a service that takes one press: the change then waits no more, as every read of
// the task says from there on.
async function open(page: Page) {
  const sent: { path: string; body: unknown }[] = [];
  const waiting = answer("working", new URL("http://x/v1/tasks/t-9")) as { approval: object };
  const pressed = { ...waiting, status: "queued", shown: "queued", approval: { ...waiting.approval, waits: false, presses: [] } };
  await serve(page, {
    take: (route, url) => {
      const post = route.request().method() === "POST" && url.pathname.startsWith("/v1/tasks/t-9/");
      if (post) sent.push({ path: url.pathname, body: route.request().postDataJSON() });
      if (!post && !(sent.length && url.pathname === "/v1/tasks/t-9")) return false;
      void route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(pressed) });
      return true;
    },
  });
  await page.goto("/tasks/t-9");
  const panel = page.getByTestId("approval");
  await expect(panel.getByRole("heading", { name: "Waiting for your approval" })).toBeVisible();
  return { sent, panel };
}

test("a waiting change has one set of approval buttons, in the service's order", async ({ page }) => {
  const { panel } = await open(page);
  await expect(panel.getByTestId("approval-presses").getByRole("button")).toHaveText(["YOLO", "Merge now", "Review again", "Send back"]);
  await expect(page.getByRole("button", { name: /merge|yolo|approve/i })).toHaveCount(2);
});

for (const [button, title, path] of [
  ["YOLO", "YOLO this change?", "/v1/tasks/t-9/approval/yolo"],
  ["Merge now", "Merge this change now?", "/v1/tasks/t-9/merge"],
] as const) {
  test(`${button} asks first, then approves the commit on the page`, async ({ page }) => {
    const { sent, panel } = await open(page);
    await panel.getByRole("button", { name: button }).click();
    const asks = page.getByRole("dialog", { name: title });
    await expect(asks).toBeVisible();
    expect(sent).toEqual([]);
    await asks.getByRole("button", { name: button }).click();
    await expect(panel).toHaveCount(0);
    expect(sent).toEqual([{ path, body: { head: HEAD } }]);
  });
}

test("Review again asks for another review of the commit on the page", async ({ page }) => {
  const { sent, panel } = await open(page);
  await panel.getByRole("button", { name: "Review again" }).click();
  await expect(panel).toHaveCount(0);
  expect(sent).toEqual([{ path: "/v1/tasks/t-9/approval/review", body: { head: HEAD } }]);
});

test("Send back sends the comment, and nothing without one", async ({ page }) => {
  const { sent, panel } = await open(page);
  await panel.getByRole("button", { name: "Send back" }).click();
  const asks = page.getByRole("dialog", { name: "Send this change back?" });
  await asks.getByRole("button", { name: "Send back" }).click();
  await expect(asks.getByText("Write the comment first.")).toBeVisible();
  expect(sent).toEqual([]);
  await asks.getByLabel("Comment").fill("Count a task with no size as medium.");
  await asks.getByRole("button", { name: "Send back" }).click();
  await expect(panel).toHaveCount(0);
  expect(sent).toEqual([{ path: "/v1/tasks/t-9/approval/send-back", body: { head: HEAD, comment: "Count a task with no size as medium." } }]);
});
