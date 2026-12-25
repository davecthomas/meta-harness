import { useState } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { AiModelsView } from "./AiModelsView";
import type { Staging } from "./ConfigViews";
import { reasonTarget, setIn } from "./staging";
import { theme } from "../../theme";

const DOC = {
  router: {
    default_tier: "standard",
    classifier: { engine: "openai-decisions", fallbacks: [{ engine: "jev", model: "jev-latest" }] },
    tiers: [{ name: "standard", description: "One module.", thinking: "medium", models: ["harness:pi-lean/claude:claude-sonnet-5-5"] }],
  },
  jobs: {
    plan: { profile: "pi-plan", allowed: ["claude:claude-opus-5-5", "claude:claude-sonnet-5-5"], models: ["claude:claude-opus-5-5"] },
    pr_review: { profile: "pi-review", allowed: ["claude:claude-opus-5-5", "openai-responses:gpt-6-sol"], models: ["claude:claude-opus-5-5", "openai-responses:gpt-6-sol"] },
    size: { allowed: ["claude:claude-haiku-5-5"], models: [] },
    report: { allowed: ["claude:claude-haiku-5-5"], models: ["claude:claude-haiku-5-5"] },
    chatroom: { allowed: ["claude:claude-haiku-4-5", "claude:claude-haiku-5-5"], models: ["claude:claude-haiku-4-5"] },
    similar_goals: { allowed: ["openai:text-embedding-3-small"], models: ["openai:text-embedding-3-small"] },
  },
};
const PAGE = {
  jobs: [
    { key: "plan", name: "Plan a goal", does: "Writes the plan", tool: "create_issue", fallback: true, optional: false, many: false },
    { key: "pr_review", name: "Review a pull request", does: "Gives a verdict", tool: "submit_review", fallback: true, optional: false, many: true },
    { key: "size", name: "Size an issue", does: "Sizes", tool: "", fallback: true, optional: true, many: false, known: ["claude:claude-haiku-5-5", "claude:claude-fable-5"] },
    { key: "report", name: "Report on work", does: "Status updates", tool: "", fallback: true, optional: false, many: false },
    { key: "chatroom", name: "Agent Chat", does: "Agents discuss repo decisions", tool: "", fallback: true, optional: true, many: true, known: DOC.jobs.chatroom.allowed },
    { key: "similar_goals", name: "Find similar goals", does: "Embeds", tool: "", fallback: false, optional: false, many: false },
  ],
  embedding: "openai:text-embedding-3-small",
};
const TOOLS = { "pi-lean": ["bash"], "pi-plan": ["read", "create_issue"], "pi-review": ["read", "submit_review"], "pi-second": ["submit_review"] };
const MODELS = ["claude:claude-sonnet-5-5", "claude:claude-opus-5-5", "openai-responses:gpt-6-sol", "claude:claude-haiku-5-5", "claude:claude-fable-5"];

afterEach(() => vi.unstubAllGlobals());

// reasons: a refused save's reasons, each placed as the page places it.
function Shown({ readOnly, reasons = [] }: { readOnly?: boolean; reasons?: string[] }) {
  const [document, setDocument] = useState<Record<string, any>>(DOC);
  const placed = (target: string) => reasons.filter((r) => reasonTarget("ai_models", document, r) === target);
  const staging: Staging = { document, original: DOC, stage: (path, value) => setDocument(setIn(document, path, value)), reasons: placed, readOnly };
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

test("Agent Chat can add an allowed fallback after its first model, move it up and remove it", async () => {
  const doc = show();
  const chat = within(await screen.findByTestId("job-chatroom"));
  fireEvent.click(chat.getByRole("button", { name: "Add a model to Agent Chat" }));
  fireEvent.click(chat.getByRole("button", { name: /Edit model 2 of Agent Chat/i }));
  const backup = await waitFor(() => screen.getByRole("option"));
  expect(backup.textContent).toBe("claude:claude-haiku-5-5");
  fireEvent.click(backup);
  await waitFor(() => expect(doc().jobs.chatroom.models).toEqual(DOC.jobs.chatroom.allowed));
  fireEvent.click(chat.getByRole("button", { name: "Move model 2 of Agent Chat up" }));
  expect(doc().jobs.chatroom.models).toEqual(["claude:claude-haiku-5-5", "claude:claude-haiku-4-5"]);
  fireEvent.click(chat.getByRole("button", { name: "Remove model 1 of Agent Chat" }));
  expect(doc().jobs.chatroom).toEqual(DOC.jobs.chatroom);
});

test("the embedding model is shown, not changed, and its note says it has no fallback", async () => {
  show();
  const similar = await screen.findByTestId("job-similar_goals");
  expect(similar.textContent).toContain("openai:text-embedding-3-small");
  expect(within(similar).getByLabelText("This job has no fallback: it always uses this embedding model.")).toBeTruthy();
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

// The options of the open list with this accessible name, by their values.
function offered(label: string): string[] {
  const input = screen.getAllByLabelText(label).find((el) => el.tagName === "INPUT")!;
  fireEvent.focus(input);
  const list = screen.getAllByLabelText(label).find((el) => el.getAttribute("role") === "listbox")!;
  return [...list.querySelectorAll("[role=option]")].map((o) => o.getAttribute("value") ?? "");
}

test("no single Allowed models box: each job has its own list, offered the models that fit it", async () => {
  const doc = show();
  await screen.findByTestId("job-plan");
  expect(screen.queryByLabelText("Allowed models")).toBeNull();
  for (const key of ["plan", "pr_review", "size", "report", "similar_goals"]) expect(within(screen.getByTestId(`job-${key}`)).getByTestId(`allowed-${key}`)).toBeTruthy();

  // Size an issue is offered the models its service lists.
  await waitFor(() => expect(offered("Allowed models of Size an issue")).toEqual(["claude:claude-haiku-5-5", "claude:claude-fable-5"]));
  const list = screen.getAllByLabelText("Allowed models of Size an issue").find((el) => el.getAttribute("role") === "listbox")!;
  fireEvent.click(list.querySelector("[role=option][value='claude:claude-fable-5']")!);
  await waitFor(() => expect(doc().jobs.size.allowed).toEqual(["claude:claude-haiku-5-5", "claude:claude-fable-5"]));
  expect(doc().allowed).toBeUndefined();
});

test("find similar goals is offered the embedding models, and no completion model", async () => {
  show();
  await screen.findByTestId("allowed-similar_goals");
  await waitFor(() => expect(offered("Allowed models of Find similar goals")).toEqual(["openai:text-embedding-3-small", "openai:text-embedding-3-large"]));
  expect(offered("Allowed models of Plan a goal")).toEqual(MODELS);
  // The page holds the embedding models, and a coding tier and the classifiers are offered none of them.
  expect(offered("Allowed models of standard")).toEqual(MODELS);
  expect(offered("Allowed classifier models")).not.toContain("openai:text-embedding-3-large");
});

test("when the jobs cannot be listed, a refused save's reasons about jobs show under that line", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(
      url === "/v1/config/ai-models"
        ? new Response(JSON.stringify({ detail: "Forbidden" }), { status: 403, headers: { "Content-Type": "application/json" } })
        : new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }),
    ),
  );
  const reasons = [
    "Size an issue: the library does not know claude:gone for this job. Remove it, or pick one of the models listed",
    "Plan a goal has no model. Add at least one",
  ];
  render(<Shown reasons={reasons} />);
  const line = await screen.findByText(/The jobs could not be listed/);
  expect(screen.queryByTestId("job-size")).toBeNull();
  for (const reason of reasons) expect(Boolean(line.compareDocumentPosition(screen.getByText(reason)) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
});

test("with the jobs listed, a job's reason shows once, on its own row", async () => {
  const reason = "Size an issue: the library does not know claude:gone for this job. Remove it, or pick one of the models listed";
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(new Response(JSON.stringify(url === "/v1/config/ai-models" ? PAGE : {}), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  render(<Shown reasons={[reason]} />);
  const allowed = await screen.findByTestId("allowed-size");
  expect(within(allowed).getByText(reason)).toBeTruthy();
  expect(screen.getAllByText(reason)).toHaveLength(1);
});

test("a job's ordered model is picked from its own allowed list only", async () => {
  show();
  const plan = await screen.findByTestId("job-plan");
  fireEvent.click(within(plan).getByRole("button", { name: /Edit model 1 of Plan a goal/i }));
  const options = await waitFor(() => {
    const found = screen.getAllByRole("option").map((o) => o.textContent);
    expect(found.length).toBeGreaterThan(0);
    return found;
  });
  // The plan's list holds opus and sonnet; the other models on the page are not offered.
  expect([...options].sort()).toEqual(["claude:claude-opus-5-5", "claude:claude-sonnet-5-5"]);
});

test("every setting name on the page has an info tip with text", async () => {
  show();
  await screen.findByText("Plan a goal");
  const names = Array.from(document.querySelectorAll("th"));
  expect(names.length).toBeGreaterThanOrEqual(8);
  for (const th of names) {
    const tip = th.querySelector('button[aria-label^="What "]');
    expect(tip, th.textContent ?? "").not.toBeNull();
    fireEvent.mouseEnter(tip!);
    await waitFor(() => expect(Array.from(document.querySelectorAll('[role="tooltip"]')).some((t) => (t.textContent ?? "").trim().length > 10)).toBe(true));
    fireEvent.mouseLeave(tip!);
  }
});

test("a refused save's reason about the router goes to its field, and one about a job to that job", () => {
  expect(reasonTarget("ai_models", DOC, "default_tier is required")).toBe("default_tier");
  expect(reasonTarget("ai_models", DOC, "Plan a goal has no model. Add at least one")).toBe("job:plan");
});

test("below sm the allowed-model fields take the screen's width, with no fixed width over 360px", async () => {
  show();
  const fields = [await screen.findByTestId("allowed-plan"), screen.getByTestId("allowed-pr_review"), screen.getByTestId("tier-allowed-standard")];
  const over = (css: string) => [...css.matchAll(/(?:width|--[\w-]*width)\s*:\s*(\d+(?:\.\d+)?)(px|rem)/gi)].filter((m) => Number(m[1]) * (m[2] === "rem" ? 16 : 1) > 360);
  for (const field of fields) {
    for (const el of [field, ...field.querySelectorAll<HTMLElement>("*")]) expect(over(el.getAttribute("style") ?? "")).toEqual([]);
  }
  // A responsive max width is a rule inside a media query; outside one, the rules must name no wide width.
  const base = [...document.querySelectorAll("style")].map((s) => (s.textContent ?? "").replace(/@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, "")).join("");
  expect(over(base)).toEqual([]);
  expect(fields[0].querySelector('[style*="100%"], [class*="MultiSelect"]')).toBeTruthy();
});
