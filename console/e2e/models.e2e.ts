import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Route } from "@playwright/test";
import { answer, sent, serve } from "./world";

// Configuration, AI models, in a real browser over the fake world: the page is drawn from the state the service
// gives (config/ai_models.py `state`), each model is picked from its place's menu, and the panel at the top replaces
// a model everywhere.

const HAIKU = "claude:claude-haiku-5-5";
const SONNET = "claude:claude-sonnet-5-5";
const OPUS = "claude:claude-opus-5-5";
const at = (path: string) => new URL(path, "http://console.test");

// What the world lacks: a service that keeps what was saved. It answers a save and a replacement as the service
// does, and from then on serves that version and its state.
function saving() {
  const kept: { version: Record<string, any> | null; replaced: unknown[] } = { version: null, replaced: [] };
  const active = () => kept.version ?? (answer("working", at("/v1/config/ai_models")) as Record<string, any>);
  const stateOf = (document: unknown, replacements?: unknown) => sent(at("/v1/config/ai-models/draft"), { document, replacements }) as { document: unknown; state: unknown };
  function take(route: Route, url: URL): boolean {
    const request = route.request();
    const path = url.pathname;
    if (request.method() === "PUT" && path === "/v1/config/ai_models") {
      kept.version = { ...active(), ...request.postDataJSON(), version: 3 };
      void route.fulfill({ json: kept.version });
      return true;
    }
    if (request.method() === "POST" && path === "/v1/config/ai-models/replace") {
      kept.replaced.push(request.postDataJSON());
      const { document, state } = stateOf(active().document, request.postDataJSON().replacements);
      kept.version = { ...active(), document, version: 3 };
      void route.fulfill({ json: { ...kept.version, saved: true, state } });
      return true;
    }
    if (!kept.version || request.method() !== "GET") return false;
    if (path === "/v1/config/ai_models") void route.fulfill({ json: kept.version });
    else if (path === "/v1/config/ai-models") void route.fulfill({ json: { version: 3, state: stateOf(kept.version.document).state } });
    else return false;
    return true;
  }
  return { take, kept };
}

for (const theme of ["light", "dark"] as const) {
  test(`the panel, an open job and an open model menu have readable text and large enough controls in the ${theme} theme`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme });
    // The person's saved appearance decides the theme (App.tsx), so the world serves this one.
    await serve(page, { shape: (body) => (body && typeof body === "object" && "appearance" in body ? { ...body, appearance: theme } : body) });
    await page.goto("/config?kind=ai_models");
    await expect(page.getByRole("heading", { name: "1 model you use is going away" })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-mantine-color-scheme", theme);
    await page.getByTestId("place-job:pr_review").getByRole("button", { name: /^Review a pull request/ }).click();
    await page.getByRole("button", { name: "Add a model to Complex tasks" }).click();
    await page.getByRole("option", { name: "Show older versions" }).click();
    await expect(page.getByRole("option", { name: /^claude-sonnet-5-4/ })).toBeVisible();
    const result = await new AxeBuilder({ page }).include(".mh-models").include("[role=listbox]").withRules(["color-contrast", "target-size"]).analyze();
    expect(result.violations.flatMap((v) => v.nodes.map((node) => `${v.id}: ${node.html} ${node.failureSummary}`))).toEqual([]);
  });
}

test("a model added to a job reaches the review and the saved version, and a menu closed with no pick stages nothing", async ({ page }) => {
  const service = saving();
  await serve(page, { take: service.take });
  await page.goto("/config?kind=ai_models");
  const plan = page.getByTestId("place-job:plan");
  await plan.getByRole("button", { name: /^Plan a goal/ }).click();
  const add = plan.getByRole("button", { name: "Add a model to Plan a goal" });
  await add.click();
  await expect(page.getByRole("option", { name: /^claude-sonnet-5-5/ })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("option")).toHaveCount(0);
  await expect(page.getByTestId("staged-bar")).toHaveCount(0);
  await add.click();
  // The menu offers what the job does not use yet, with each model's price.
  await expect(page.getByRole("option", { name: /^claude-opus-5-5/ })).toHaveCount(0);
  await page.getByRole("option", { name: "claude-sonnet-5-5 $2.00 in, $10.00 out" }).click();
  await expect(plan.getByTestId("place-model")).toHaveCount(2);
  await page.getByRole("button", { name: "Review and save", exact: true }).click();
  await expect(page.getByTestId("review-changes")).toHaveText("Plan a goal: added claude-sonnet-5-5");
  const saved = page.waitForRequest((request) => request.method() === "PUT" && request.url().endsWith("/v1/config/ai_models"));
  await page.getByRole("button", { name: "Save as version 3" }).click();
  expect((await saved).postDataJSON().document.jobs.plan).toEqual({ profile: "pi-plan", models: [OPUS, SONNET] });
  await expect(page.getByTestId("config-version-line")).toContainText("Active: Version 3");
  await expect(page.getByTestId("staged-bar")).toHaveCount(0);
  await expect(plan.getByTestId("place-model")).toHaveCount(2);
});

test("Replace everywhere sends the row's swap for review, and the page shows the version it saved", async ({ page }) => {
  const service = saving();
  await serve(page, { take: service.take });
  await page.goto("/config?kind=ai_models");
  await expect(page.getByTestId("tab-models-to-replace")).toBeVisible();
  const row = page.getByRole("group", { name: "claude-haiku-5-5" });
  await expect(row).toContainText("Deprecated. Stops working Mar 1, 2027.");
  await expect(row).toContainText("Report on work, Classifiers");
  await row.getByRole("button", { name: "Replace claude-haiku-5-5 everywhere" }).click();
  await expect(page.getByTestId("config-version-line")).toContainText("Active: Version 3");
  expect(service.kept.replaced).toEqual([{ replacements: { [HAIKU]: SONNET }, review: true }]);
  await expect(page.getByText("Every model is on its newest version")).toBeVisible();
  await expect(page.getByTestId("tab-models-to-replace")).toHaveCount(0);
  await expect(page.getByTestId("place-job:report")).toContainText("claude-sonnet-5-5");
  await expect(page.getByTestId("staged-bar")).toHaveCount(0);
});

test("the help beside Model providers takes the keyboard, and Escape or an outside click closes it", async ({ page }) => {
  await serve(page);
  await page.goto("/sysadmin/cloud");
  const help = page.getByRole("button", { name: "What's this for? Model providers" });
  await help.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Model providers" });
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(help).toBeFocused();
  await help.click();
  await expect(dialog).toBeVisible();
  await page.mouse.click(8, 8);
  await expect(dialog).toBeHidden();
});

test("a 320px phone fits the account button, the menu, the panel, an open job and an open model menu with no sideways scroll", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await serve(page);
  await page.goto("/config?kind=ai_models");
  const account = page.getByRole("button", { name: "Your account" });
  const menu = page.getByRole("button", { name: "Menu", exact: true });
  await expect(page.getByRole("button", { name: "Replace claude-haiku-5-5 everywhere" })).toBeVisible();
  await expect(account).toBeInViewport({ ratio: 1 });
  await expect(menu).toBeInViewport({ ratio: 1 });
  expect(await menu.boundingBox()).toMatchObject({ width: 44, height: 44 });
  const review = page.getByTestId("place-job:pr_review");
  await review.getByRole("button", { name: /^Review a pull request/ }).click();
  await review.getByRole("button", { name: "Move claude-sonnet-5-5 up in Review a pull request" }).click();
  await expect(page.getByTestId("staged-bar")).toBeVisible();
  await page.getByRole("button", { name: "Add a model to Complex tasks" }).click();
  await expect(page.getByRole("option", { name: "Show older versions" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});
