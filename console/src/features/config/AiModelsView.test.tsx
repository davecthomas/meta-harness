import { useState } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { AiModelsView } from "./AiModelsView";
import type { Staging } from "./ConfigViews";
import { reasonTarget, setIn } from "./staging";
import { theme } from "../../theme";

const DOC = {
  allowed: ["openai-decisions", "jev:jev-latest", "claude:claude-sonnet-5-5", "claude:claude-opus-5-5", "openai-responses:gpt-6-sol", "claude:claude-haiku-5-5", "openai:text-embedding-3-small"],
  router: {
    default_tier: "standard",
    classifier: { engine: "openai-decisions", fallbacks: [{ engine: "jev", model: "jev-latest" }] },
    tiers: [{ name: "standard", description: "One module.", thinking: "medium", models: ["harness:pi-lean/claude:claude-sonnet-5-5"] }],
  },
  jobs: {
    plan: { profile: "pi-plan", models: ["claude:claude-opus-5-5"] },
    pr_review: { profile: "pi-review", models: ["claude:claude-opus-5-5", "openai-responses:gpt-6-sol"] },
    size: { models: [] },
    report: { models: ["claude:claude-haiku-5-5"] },
    similar_goals: { models: ["openai:text-embedding-3-small"] },
  },
};
const PAGE = {
  jobs: [
    { key: "plan", name: "Plan a goal", does: "Writes the plan", tool: "create_issue", fallback: true, optional: false, many: false },
    { key: "pr_review", name: "Review a pull request", does: "Gives a verdict", tool: "submit_review", fallback: true, optional: false, many: true },
    { key: "size", name: "Size an issue", does: "Sizes", tool: "", fallback: true, optional: true, many: false },
    { key: "report", name: "Report on work", does: "Status updates", tool: "", fallback: true, optional: false, many: false },
    { key: "similar_goals", name: "Find similar goals", does: "Embeds", tool: "", fallback: false, optional: false, many: false },
  ],
  known: [...DOC.allowed, "claude:claude-fable-5", "openai:text-embedding-3-large"],
  embedding: "openai:text-embedding-3-small",
};
const TOOLS = { "pi-lean": ["bash"], "pi-plan": ["read", "create_issue"], "pi-review": ["read", "submit_review"], "pi-second": ["submit_review"] };
const MODELS = ["claude:claude-sonnet-5-5", "claude:claude-opus-5-5", "openai-responses:gpt-6-sol", "claude:claude-haiku-5-5", "claude:claude-fable-5"];

afterEach(() => vi.unstubAllGlobals());

function Shown({ readOnly }: { readOnly?: boolean }) {
  const [document, setDocument] = useState<Record<string, any>>(DOC);
  const staging: Staging = { document, original: DOC, stage: (path, value) => setDocument(setIn(document, path, value)), reasons: () => [], readOnly };
  return (
    <MantineProvider theme={theme}>
      <AiModelsView staging={staging} profileTools={TOOLS} models={MODELS} classifiers={{ engines: [{ engine: "openai-decisions", models: ["gpt-6-luna"] }, { engine: "jev", models: ["jev-latest", "jev-1.14.0"] }], error: null }} />
      <output data-testid="doc">{JSON.stringify(document)}</output>
    </MantineProvider>
  );
}

function show(readOnly = false) {
  vi.stubGlobal("fetch", (url: string) => {
    const body = url === "/v1/config/ai-models" ? PAGE : url === "/v1/config/embedding-models" ? { models: [{ name: "openai:text-embedding-3-small" }, { name: "openai:text-embedding-3-large" }] } : {};
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<Shown readOnly={readOnly} />);
  return () => JSON.parse(screen.getByTestId("doc").textContent!);
}

test("every job is a row, its models numbered from the one tried first", async () => {
  show();
  const review = await screen.findByTestId("job-pr_review");
  expect(review.textContent).toMatch(/1\..*claude:claude-opus-5-5.*2\..*openai-responses:gpt-6-sol/);
  expect(review.textContent).toContain("pi-review");
  expect(screen.getByTestId("job-plan").textContent).toMatch(/1\..*claude:claude-opus-5-5.*pi-plan/);
  // The classifiers and the coding tiers are on the same page, numbered the same way.
  expect(screen.getByTestId("classifier-0").textContent).toMatch(/^1\..*openai-decisions/);
  expect(screen.getByText("Coding models, in the order tried")).toBeTruthy();
});

test("a model is added to a job, moved first and removed; the only model of a job that needs one stays", async () => {
  const doc = show();
  await screen.findByTestId("job-plan");
  expect((screen.getByRole("button", { name: "Remove model 1 of Plan a goal" }) as HTMLButtonElement).disabled).toBe(true);

  fireEvent.click(screen.getByRole("button", { name: "Move model 2 of Review a pull request up" }));
  expect(doc().jobs.pr_review.models).toEqual(["openai-responses:gpt-6-sol", "claude:claude-opus-5-5"]);

  fireEvent.click(screen.getByRole("button", { name: "Remove model 1 of Review a pull request" }));
  expect(doc().jobs.pr_review.models).toEqual(["claude:claude-opus-5-5"]);

  fireEvent.click(screen.getByRole("button", { name: "Add a model to Review a pull request" }));
  expect(doc().jobs.pr_review.models).toEqual(["claude:claude-opus-5-5", ""]);
  // A job whose service calls one model takes one: no second is offered.
  expect(screen.queryByRole("button", { name: "Add a model to Plan a goal" })).toBeNull();
});

test("the embedding model is shown, not changed, and its note says it has no fallback", async () => {
  show();
  const similar = await screen.findByTestId("job-similar_goals");
  expect(similar.textContent).toContain("openai:text-embedding-3-small");
  expect(within(similar).getByLabelText("No embedding model fallback supported.")).toBeTruthy();
  expect(within(similar).queryByRole("button", { name: /Add a model|Remove model|Edit/ })).toBeNull();
});

test("a job that may be off says so with no model, and can be given one", async () => {
  const doc = show();
  const size = await screen.findByTestId("job-size");
  expect(size.textContent).toContain("None: this job is off");
  fireEvent.click(within(size).getByRole("button", { name: "Add a model to Size an issue" }));
  expect(doc().jobs.size.models).toEqual([""]);
});

test("a sandbox job's profile is picked from the profiles that have its tool", async () => {
  show();
  const review = await screen.findByTestId("job-pr_review");
  fireEvent.click(within(review).getByRole("button", { name: /Edit profile of Review a pull request/i }));
  const options = await waitFor(() => {
    const found = screen.getAllByRole("option").map((o) => o.textContent);
    expect(found.length).toBeGreaterThan(0);
    return found;
  });
  expect(options).toEqual(["pi-review", "pi-second"]);
});

test("someone who only reads sees every model and no controls", async () => {
  show(true);
  const plan = await screen.findByTestId("job-plan");
  expect(plan.textContent).toContain("claude:claude-opus-5-5");
  expect(screen.queryByRole("button", { name: /Add a model/ })).toBeNull();
  expect(screen.queryByRole("button", { name: /Remove model/ })).toBeNull();
});

test("a refused save's reason about the allowed models or the router goes to its field", () => {
  expect(reasonTarget("ai_models", DOC, "claude:claude-fable-5 is used and is not in the allowed models. Add it")).toBe("allowed");
  expect(reasonTarget("ai_models", DOC, "allowed: the library does not know claude:nope. Remove it")).toBe("allowed");
  expect(reasonTarget("ai_models", DOC, "default_tier is required")).toBe("default_tier");
  expect(reasonTarget("ai_models", DOC, "Plan a goal has no model. Add at least one")).toBeNull();
});
