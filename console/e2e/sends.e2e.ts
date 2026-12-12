import { expect, test } from "@playwright/test";
import { answer, serve } from "./world";

// A press is answered in the same frame, and its answer is shown with no read (docs/technical-design.md,
// "Console rules", Updates). The service's answer to the press is held back until the test lets it go.

test("Retry on a need is busy in the same frame, and its answer is shown with no read of the task", async ({ page }) => {
  let release: (() => Promise<void>) | undefined;
  const { asked } = await serve(page, {
    take: (route, url) => {
      if (route.request().method() !== "POST" || url.pathname !== "/v1/tasks/t-1/retry") return false;
      release = () => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...answer("working", new URL("http://x/v1/tasks/t-1")) as object, status: "queued", shown: "queued" }) });
      return true;
    },
  });
  await page.goto("/");
  await page.locator("main").first().waitFor();
  await page.waitForLoadState("networkidle");
  const button = page.getByRole("button", { name: "Retry", exact: true }).first();
  const handle = await button.elementHandle();
  // The button is looked at in the next frame's animation callback: what it shows there is what that frame paints.
  const busyAtOnce = await handle!.evaluate(async (el) => {
    (el as HTMLButtonElement).click();
    await new Promise<void>((done) => requestAnimationFrame(() => done()));
    return { busy: el.getAttribute("aria-busy"), text: el.textContent };
  });
  expect(busyAtOnce).toEqual({ busy: "true", text: "Retrying…" });
  await expect.poll(() => release !== undefined).toBe(true);
  const sentAt = asked.length;
  await release!();
  await expect.poll(() => handle!.evaluate((el) => el.getAttribute("aria-busy"))).toBe(null);
  const after = asked.slice(sentAt);
  expect(after.filter((a) => a === "GET /v1/tasks/t-1"), "the answer held the task's row: it is shown, never read again").toEqual([]);
  expect(after, "the need is settled once the needs are read again").toContain("GET /v1/needs");
});
