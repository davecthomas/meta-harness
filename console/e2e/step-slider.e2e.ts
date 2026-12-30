import { expect, test, type Locator, type Page } from "@playwright/test";
import { answer, serve } from "./world";

// The slider over named steps (src/components/StepSlider.tsx) as a browser draws it: jsdom lays nothing out, so only
// this can say that a label is cut off, that two run together, or that a dot is too small to hit.

const LABELS = { comment: "Review and comment", build: "Review, comment, and fix", merge: "Merge" };
const PULL_TYPE = {
  name: "pull_request", label: "A pull request", says: "Muxxy reviews an open pull request and posts the review on it.",
  stages: ["comment", "build", "merge"], may_stop_after: ["comment", "build", "merge"], labels: LABELS, default_stop: "build", comes_from: "pull_request", sysadmin: false,
};
const PULL = { number: 12, url: "https://github.com/o/r/pull/12", title: "Fix the login", author: "dana", branch: "dana/login", draft: false, updated_at: "", offered: true, why_not: "" };

// New goal for a pull request, open at the step that asks where to stop.
async function stopAfter(page: Page): Promise<Locator> {
  await serve(page, {
    take: (route, url) => {
      const body =
        url.pathname === "/v1/goals/types" ? { types: [...(answer("working", url) as { types: object[] }).types, PULL_TYPE] }
        : url.pathname === "/v1/repos/o/r/pulls" ? { repo: "o/r", pulls: [PULL] }
        : null;
      if (body) void route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
      return body !== null;
    },
  });
  await page.goto("/goals/new");
  await page.getByTestId("source-pull_request").click();
  const repo = page.getByTestId("step-2").getByLabel("Repository");
  if ((await repo.inputValue()) !== "o/r") {
    await repo.click();
    await page.getByRole("option", { name: "o/r" }).click();
  }
  await page.getByTestId("step-2").getByRole("button", { name: "Continue" }).click();
  const slider = page.getByTestId("stop-after");
  await slider.scrollIntoViewIfNeeded();
  return slider;
}

const box = async (part: Locator) => {
  const found = await part.boundingBox();
  if (!found) throw new Error("not drawn");
  return { ...found, right: found.x + found.width, bottom: found.y + found.height };
};

for (const width of [1280, 360]) {
  test(`Stop after's labels fit inside it and stay apart, and what it says is below them, at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const slider = await stopAfter(page);
    const whole = await box(slider);
    const labels = await Promise.all(Object.keys(LABELS).map((stage) => box(slider.locator(`[data-step=${stage}]`))));
    for (const [i, label] of labels.entries()) {
      expect(label.x).toBeGreaterThanOrEqual(whole.x - 1);
      expect(label.right).toBeLessThanOrEqual(whole.right + 1);
      if (i > 0) expect(label.x).toBeGreaterThanOrEqual(labels[i - 1].right - 1);
    }
    const says = await box(slider.getByTestId("stop-after-says"));
    expect(says.y).toBeGreaterThanOrEqual(Math.max(...labels.map((label) => label.bottom)) + 4);
  });
}

test("a press on a dot, near one or on a label goes to that step", async ({ page }) => {
  const slider = await stopAfter(page);
  const thumb = slider.getByRole("slider");
  const dots = await Promise.all([0, 1, 2].map((i) => box(slider.locator(".mh-step-slider-dot").nth(i))));
  for (const dot of dots) expect(Math.min(dot.width, dot.height)).toBeGreaterThanOrEqual(20);
  const middle = (dot: (typeof dots)[number]) => ({ x: dot.x + dot.width / 2, y: dot.y + dot.height / 2 });
  await page.mouse.click(middle(dots[2]).x, middle(dots[2]).y);
  await expect(thumb).toHaveAttribute("aria-valuetext", LABELS.merge);
  // 40 px to the side and 18 px above the dot's center.
  await page.mouse.click(middle(dots[0]).x + 40, middle(dots[0]).y - 18);
  await expect(thumb).toHaveAttribute("aria-valuetext", LABELS.comment);
  await slider.getByText(LABELS.build, { exact: true }).click();
  await expect(thumb).toHaveAttribute("aria-valuetext", LABELS.build);
});
