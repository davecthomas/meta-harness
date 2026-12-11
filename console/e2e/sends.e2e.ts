import { expect, test, type Page, type Route } from "@playwright/test";
import { answer } from "./world";

// A press is answered in the same frame, and its answer is shown with no read (docs/technical-design.md,
// "Console rules", Updates). The service's answer to the press is held back until the test lets it go.

async function serve(page: Page, held: (route: Route) => void, asked: string[]): Promise<void> {
  await page.addInitScript(() => {
    class Quiet { close() {} addEventListener() {} removeEventListener() {} }
    (window as unknown as { EventSource: unknown }).EventSource = Quiet;
  });
  await page.route(/\/(v1|auth)\//, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    asked.push(`${request.method()} ${url.pathname}`);
    if (request.method() === "POST" && url.pathname === "/v1/tasks/t-1/retry") return held(route);
    const body = request.method() === "GET" ? answer("working", url) : url.pathname === "/auth/stream-ticket" ? { base: "", ticket: null } : undefined;
    await route.fulfill({ status: body === undefined ? 404 : 200, contentType: "application/json", body: JSON.stringify(body ?? { detail: "not stubbed" }) });
  });
}

test("Retry on a need is busy in the same frame, and its answer is shown with no read of the task", async ({ page }) => {
  const asked: string[] = [];
  let release: (() => Promise<void>) | undefined;
  await serve(
    page,
    (route) => {
      release = () => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...answer("working", new URL("http://x/v1/tasks/t-1")) as object, status: "queued", shown: "queued" }) });
    },
    asked,
  );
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
