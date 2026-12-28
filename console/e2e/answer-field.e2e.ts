import { expect, test, type Locator, type Page } from "@playwright/test";
import { answer, serve } from "./world";

// The field where a person types their own answer to a question a goal asks (src/features/goals/QuestionButtons.tsx).
// jsdom lays nothing out, so only a real browser can say that the field is as wide as the question on the goal's
// page, and that its two buttons stay inside their section however narrow the page is.

const SAYS = "The document wants the budget command to run right away when it raises, and to ask first when it ends the task. Muxxy can set that only for a whole command. Should one choice ask first, or the whole command?";
// As long as the label of a plan's question, which says what the answer may cost.
const SEND = "Send to the planner (up to $4)";
const TYPED = "Let one choice ask first. The budget command runs right away when it raises with no amount, and asks first before it ends the task.";

const said = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });

// The goal's page, with a document's question that offers no answers: the review section draws it with Answer it.
async function opened(page: Page): Promise<Locator> {
  await serve(page, {
    take: (route, url) => {
      if (route.request().method() !== "GET") return false;
      if (url.pathname === "/v1/goals/g-1") {
        void route.fulfill(said({ ...(answer("working", url) as object), stages: ["review", "improve", "plan", "build"] }));
        return true;
      }
      if (url.pathname === "/v1/goals/g-1/document-review") {
        void route.fulfill(said({ review: null }));
        return true;
      }
      if (url.pathname === "/v1/needs") {
        const first = (answer("working", url) as { needs: Record<string, unknown>[] }).needs[0];
        const question = { key: "document:d1-1", kind: "document", says: SAYS, finding: "d1-1", send: SEND, buttons: [{ action: "write_answer", label: "Answer it" }] };
        void route.fulfill(said({ needs: [{ ...first, key: "answer_document:g-1", action: "answer_document", goal_id: "g-1", what: SAYS, question }] }));
        return true;
      }
      return false;
    },
  });
  await page.goto("/goals/g-1?tab=overview");
  const part = page.getByTestId("document-review");
  await part.getByRole("button", { name: "Answer it" }).click();
  await part.getByRole("textbox", { name: "Your answer" }).fill(TYPED);
  return part;
}

const box = (found: Locator) =>
  found.evaluate((el) => {
    const at = el.getBoundingClientRect();
    return { left: Math.round(at.left), right: Math.round(at.right), top: Math.round(at.top), width: Math.round(at.width) };
  });

for (const width of [960, 375, 320]) {
  test(`a typed answer's field is as wide as the question, and its two buttons stay inside it, ${width} px wide`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const part = await opened(page);
    const question = await box(part.getByText(SAYS).first());
    const field = await box(part.getByRole("textbox", { name: "Your answer" }));
    const send = await box(part.getByRole("button", { name: SEND }));
    const cancel = await box(part.getByRole("button", { name: "Cancel" }));

    // The question fills its line, and the field under it is no narrower.
    expect(field.width).toBeGreaterThanOrEqual(question.width - 2);
    // Neither button runs past the question's line, where its section ends. They share a row where both fit on one,
    // and the second goes under the first where they do not.
    for (const button of [send, cancel]) {
      expect(button.left).toBeGreaterThanOrEqual(question.left - 1);
      expect(button.right).toBeLessThanOrEqual(question.right + 1);
    }
    if (width === 960) expect(cancel.top).toBe(send.top);
  });
}

// A plan's question, whose send button says what the answer may cost: the longest row the field has.
const GAP = "No task covers the export of more than ten thousand rows.";
const PLAN = {
  goal_id: "g-1", status: "planning", planning_task_id: null, approved_at: null, label: "export", planning_usd: "4.00", glance: null,
  decision: {
    state: "ready", says: "2 tasks in 1 repo.", planning: true, settle_all: "",
    buttons: [{ action: "approve_plan", label: "Approve and start" }, { action: "replan", label: "Plan again (up to $4)" }],
    questions: [{ key: `gap:${GAP}`, kind: "gap", says: GAP, gap: GAP, links: [], send: SEND, note: "", buttons: [{ action: "settle_gap", label: "Fine as planned" }, { action: "write_answer", label: "Change it" }] }],
  },
  plan: { version: 3, drafts: [], gaps: [GAP], gap_choices: {}, invalid: [], source: "planned", task_id: null, note: null, created: {}, created_by: "operator@example.com", created_at: "2026-12-01T00:00:00Z" },
};

for (const width of [375, 320]) {
  test(`on the Plan tab the field's two buttons stay inside their question, ${width} px wide`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await serve(page, {
      take: (route, url) => {
        if (route.request().method() !== "GET") return false;
        if (url.pathname === "/v1/goals/g-1") {
          void route.fulfill(said({ ...(answer("working", url) as object), status: "planning" }));
          return true;
        }
        if (url.pathname === "/v1/goals/g-1/plan") {
          void route.fulfill(said(PLAN));
          return true;
        }
        return false;
      },
    });
    await page.goto("/goals/g-1/plan");
    const part = page.getByTestId("plan-questions");
    await part.getByRole("button", { name: "Change it" }).click();
    await part.getByRole("textbox").fill(TYPED);
    const edge = await box(part);
    for (const name of [SEND, "Cancel"]) {
      const button = await box(part.getByRole("button", { name }));
      expect(button.left).toBeGreaterThanOrEqual(edge.left);
      expect(button.right).toBeLessThanOrEqual(edge.right);
    }
  });
}
