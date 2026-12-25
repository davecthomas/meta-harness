import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { serve } from "./world";

for (const theme of ["light", "dark"] as const) {
  test(`expanded model choices have readable text and large enough controls in the ${theme} theme`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme });
    await serve(page);
    await page.goto("/config?kind=ai_models");
    await page.getByRole("button", { name: "Expand OpenAI" }).click();
    await page.getByRole("button", { name: "Review a pull request", exact: true }).click();
    const result = await new AxeBuilder({ page }).include(".model-settings").withRules(["color-contrast", "target-size"]).analyze();
    expect(result.violations.flatMap((v) => v.nodes.map((node) => `${v.id}: ${node.html} ${node.failureSummary}`))).toEqual([]);
  });
}

test("model help takes the keyboard and an outside click closes it without changing the model", async ({ page }) => {
  await serve(page);
  await page.goto("/config?kind=ai_models");
  await page.getByRole("button", { name: "Expand OpenAI" }).click();
  const check = page.getByRole("checkbox", { name: "openai:text-embedding-3-small" });
  const help = page.getByRole("button", { name: "What's this for? openai:text-embedding-3-small" });
  await expect(check).toBeChecked();
  await help.press("Enter");
  const dialog = page.getByRole("dialog", { name: "openai:text-embedding-3-small" });
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(help).toBeFocused();
  await help.click();
  await expect(dialog).toBeVisible();
  await page.mouse.click(8, 8);
  await expect(dialog).toBeHidden();
  await expect(check).toBeChecked();
  await expect(page.getByTestId("staged-bar")).toHaveCount(0);
});

test("the model list and an expanded job fit on a narrow phone", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await serve(page);
  await page.goto("/config?kind=ai_models");
  await page.getByLabel("Replace claude:claude-haiku-5-5", { exact: true }).selectOption("claude:claude-sonnet-5-5");
  await expect(page.getByRole("button", { name: "Replace models", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "Expand Anthropic" }).click();
  await page.getByRole("button", { name: "Review a pull request", exact: true }).click();
  await page.getByRole("button", { name: "Move model 2 of Review a pull request up" }).click();
  await expect(page.getByTestId("staged-bar")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});
