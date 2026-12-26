import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { serve } from "./world";

for (const theme of ["light", "dark"] as const) {
  test(`expanded model choices have readable text and large enough controls in the ${theme} theme`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme });
    await serve(page);
    await page.goto("/config?kind=ai_models");
    await page.getByRole("button", { name: /^Google.*Not configured/ }).press("Enter");
    await expect(page.getByRole("link", { name: "Configure Google" })).toBeVisible();
    await page.getByRole("button", { name: "Expand OpenAI" }).click();
    await page.getByRole("button", { name: "Review a pull request", exact: true }).click();
    await page.getByTestId("job-pr_review").getByRole("button", { name: "More about claude:claude-opus-5-5" }).click();
    await page.getByLabel("Edit Model 2 of Review a pull request").click();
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

test("inspecting a job alternative keeps the picker open and the draft unchanged", async ({ page }) => {
  await serve(page);
  await page.goto("/config?kind=ai_models");
  const job = page.getByTestId("job-plan");
  await job.getByRole("button", { name: "Plan a goal", exact: true }).click();
  await job.getByLabel("Edit Model 1 of Plan a goal").click();
  const picker = job.getByRole("group", { name: "Model 1 of Plan a goal choices" });
  const search = picker.getByRole("textbox");
  await search.fill("REVIEWS CODE");
  await search.press("ArrowDown");
  const alternative = picker.getByRole("button", { name: /^Anthropic · claude-sonnet/ });
  await expect(alternative).toBeFocused();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  const link = picker.getByRole("link", { name: /Provider page for claude:claude-sonnet/ });
  await expect(link).toContainText("example.org");
  await expect(link).toHaveAttribute("href", "https://example.org/models/claude:claude-sonnet-5-5");
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(link).toHaveAttribute("rel", "noopener noreferrer");
  await page.keyboard.press("Tab");
  await expect(link).toBeFocused();
  await expect(alternative).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByTestId("staged-bar")).toHaveCount(0);
  await link.press("Escape");
  await expect(picker).toHaveCount(0);
  const pencil = job.getByLabel("Edit Model 1 of Plan a goal");
  await expect(pencil).toBeFocused();
  await expect(job).toContainText("claude:claude-opus-5-5");
  await expect(page.getByTestId("staged-bar")).toHaveCount(0);
  await pencil.press("Enter");
  await picker.getByLabel("Close Model 1 of Plan a goal choices").click();
  await expect(pencil).toBeFocused();
  await pencil.press("Enter");
  await alternative.click();
  await expect(pencil).toBeFocused();
  await expect(job).toContainText("claude:claude-sonnet-5-5");
  await expect(page.getByTestId("staged-bar")).toBeVisible();
});

test("the model list and an expanded job fit on a narrow phone", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await serve(page);
  await page.goto("/config?kind=ai_models");
  await page.getByRole("button", { name: /^Amazon Bedrock.*Setup unavailable/ }).click();
  await expect(page.getByText(/doesn't support setting up Amazon Bedrock/)).toBeVisible();
  await expect(page.getByRole("link", { name: "See provider settings" })).toHaveAttribute("href", "/sysadmin/cloud#model-providers");
  await expect(page.getByTestId("staged-bar")).toHaveCount(0);
  await page.getByLabel("Replace claude:claude-haiku-5-5", { exact: true }).click();
  const picker = page.getByRole("group", { name: "Replace claude:claude-haiku-5-5 choices" });
  await picker.getByLabel("More about claude:claude-sonnet-5-5").click();
  await expect(picker.getByRole("link")).toBeVisible();
  await expect(page.getByRole("button", { name: "Replace models", exact: true })).toBeDisabled();
  await picker.getByRole("button", { name: /^Anthropic · claude-sonnet/ }).click();
  await expect(page.getByRole("button", { name: "Replace models", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "Expand Anthropic" }).click();
  const provider = page.getByRole("group", { name: "Anthropic", exact: true });
  await provider.getByLabel("More about claude:claude-sonnet-5-5").click();
  await expect(provider.getByRole("link")).toBeVisible();
  await expect(provider.getByRole("link")).toHaveCSS("min-height", "44px");
  await expect(provider.getByLabel("Less about claude:claude-sonnet-5-5")).toHaveCSS("min-width", "44px");
  await page.getByRole("button", { name: "Review a pull request", exact: true }).click();
  await page.getByRole("button", { name: "Move model 2 of Review a pull request up" }).click();
  await expect(page.getByTestId("staged-bar")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});
