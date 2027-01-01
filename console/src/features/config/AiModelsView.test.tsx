import { useState } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { AiModelsView } from "./AiModelsView";
import type { CatalogModel, ModelKind, ProviderSetup } from "./api";
import type { Staging } from "./ConfigViews";
import { reasonTarget, setIn } from "./staging";
import { changed } from "../../data";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";

const DOC = {
  allowed: ["claude:claude-opus-5-5", "claude:claude-sonnet-5-5", "openai-responses:gpt-6-sol", "claude:claude-haiku-5-5", "claude:claude-haiku-4-5", "openai:text-embedding-3-small", "openai-decisions", "jev:jev-latest", "rt:a", "rt:b"],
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
    health_issue: { models: ["claude:claude-haiku-4-5"] },
    similar_goals: { models: ["openai:text-embedding-3-small"] },
    talk: { models: [] },
  },
};
const PAGE = {
  jobs: [
    { key: "plan", name: "Plan a goal", does: "Writes the plan", tool: "create_issue", fallback: true, optional: false, many: false },
    { key: "pr_review", name: "Review a pull request", does: "Gives a verdict", tool: "submit_review", fallback: true, optional: false, many: true },
    { key: "size", name: "Size an issue", does: "Sizes", tool: "", fallback: true, optional: true, many: false },
    { key: "report", name: "Report on work", does: "Status updates", tool: "", fallback: true, optional: false, many: false },
    { key: "health_issue", name: "Summarize System health problems", does: "Writes each summary", tool: "", fallback: true, optional: true, many: true },
    { key: "talk", name: "Talk with Muxxy", does: "Talks", tool: "", fallback: true, optional: true, many: false, catalog: "speech" },
    { key: "similar_goals", name: "Search goals", does: "Embeds", tool: "", fallback: false, optional: false, many: false },
  ].map((job) => ({ ...job, catalog: job.catalog ?? (job.key === "similar_goals" ? "embedding" : "completions") })),
  to_replace: [],
};
const TOOLS = { "pi-lean": ["bash"], "pi-plan": ["read", "create_issue"], "pi-review": ["read", "submit_review"], "pi-second": ["submit_review"] };
function model(name: string, provider: string, kinds: ModelKind[], extra: Partial<CatalogModel> = {}): CatalogModel {
  return {
    name, provider, engine: name.split(":")[0], model: name.split(":")[1] ?? "", kinds, selectable: true, hidden: false,
    coding_output_limit: kinds.includes("completions") ? 8192 : null,
    input_per_1m: "4", output_per_1m: "20", standing: "active", replacement: null, sunset_date: null, ...extra,
  };
}
const CATALOG = {
  read_at: "2026-10-01T04:00:00Z", engines: [{ engine: "custom", provider: "Local", lists_models: false }],
  provider_setup: Object.fromEntries<ProviderSetup>(
    ["anthropic", "openai", "Local", "Other", "Voice", "Alt", "Extra", "Sort"].map((p) => [p, { configured: true, setting: `${p}_KEY` }]),
  ),
  models: [
    model("claude:claude-opus-5-5", "anthropic", ["completions", "classification"], { coding_output_limit: null }),
    model("claude:claude-sonnet-5-5", "anthropic", ["completions"]),
    model("claude:claude-haiku-5-5", "anthropic", ["completions"]),
    model("claude:claude-haiku-4-5", "anthropic", ["completions"], { standing: "deprecated", sunset_date: "2027-01-22" }),
    model("openai-responses:gpt-6-sol", "openai", ["completions"]),
    model("openai:text-embedding-3-small", "openai", ["embedding"]),
    model("openai:text-embedding-3-large", "openai", ["embedding"]),
    model("openai-decisions", "openai", ["classification"], { default_model: "gpt-6-luna", input_per_1m: "0.10", output_per_1m: "0" }),
    model("jev:jev-latest", "Other", ["classification"], { input_per_1m: "0.042", output_per_1m: "0" }),
    model("rt:a", "Voice", ["speech"]),
    model("rt:b", "Voice", ["speech"], { standing: "overdue", sunset_date: "2026-01-22" }),
    model("alt:one", "Alt", ["completions"]),
    model("alt:two", "Alt", ["completions"]),
    model("alt:retired", "Alt", ["completions"], { selectable: false, standing: "retired" }),
    model("alt:free", "Alt", ["completions"], { selectable: false, input_per_1m: null, output_per_1m: null }),
    model("alt:hidden", "Alt", ["classification"], { hidden: true }),
    model("alt:video", "Alt", []),
    model("extra:new", "Extra", ["completions"]),
    model("extra:old", "Extra", ["completions", "classification"], { standing: "deprecated", sunset_date: "2027-01-22" }),
    model("extra:late", "Extra", ["completions"], { standing: "overdue", sunset_date: "2026-01-22" }),
    model("extra:undated", "Extra", ["completions"], { standing: "deprecated" }),
    model("sort:alpha-2", "Sort", ["completions"], { input_per_1m: "10", output_per_1m: "12" }),
    model("sort:alpha-10", "Sort", ["completions"], { input_per_1m: "2", output_per_1m: "20" }),
    model("sort:beta-3", "Sort", ["embedding"], { input_per_1m: "0.5", output_per_1m: null }),
    model("sort:alpha-1", "Sort", ["classification"], { standing: "deprecated", input_per_1m: null, output_per_1m: null }),
  ],
};

afterEach(() => vi.unstubAllGlobals());

// reasons: a refused save's reasons, each placed as the page places it.
function Shown({ readOnly, reasons = [], original = DOC }: { readOnly?: boolean; reasons?: string[]; original?: typeof DOC }) {
  const [document, setDocument] = useState<Record<string, any>>(original);
  const placed = (target: string) => reasons.filter((r) => reasonTarget("ai_models", document, r) === target);
  const staging: Staging = { document, original, stage: (path, value) => setDocument(setIn(document, path, value)), reasons: placed, readOnly };
  return (
    <MantineProvider theme={theme}>
      <AiModelsView staging={staging} profileTools={TOOLS} version={1} />
      <output data-testid="doc">{JSON.stringify(document)}</output>
    </MantineProvider>
  );
}

function show(readOnly = false, original = DOC, catalog = CATALOG) {
  vi.stubGlobal("fetch", (url: string) => {
    const body = url === "/v1/config/ai-models" ? PAGE : url === "/v1/config/catalog" ? catalog : {};
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<Shown readOnly={readOnly} original={original} />);
  return () => JSON.parse(screen.getByTestId("doc").textContent!);
}

const DESCRIBED = {
  ...CATALOG,
  models: CATALOG.models.map((item) => ({
    ...item, description: `Details for ${item.name}`, description_url: `https://example.org/${item.name}`,
  })),
};

const MISSING_KEY = {
  ...CATALOG,
  provider_setup: { ...CATALOG.provider_setup, anthropic: { configured: false, setting: "ANTHROPIC_API_KEY" } },
};

test("an old list says when Muxxy last read it, and a page that stays open does not make a new one look old", async () => {
  fakeTime("2026-10-01T12:00:00Z");
  const old = /^Muxxy last read the gateway's list on /;
  show();
  await pass(3 * 86_400_000);
  expect(screen.getByRole("group", { name: "Anthropic" })).toBeTruthy();
  expect(screen.queryByText(old)).toBeNull();
  // Read again three days on, the list is still the one from Oct 1.
  await act(() => changed({ kinds: ["config"] }));
  expect(screen.getByText(old)).toBeTruthy();
});

test("opening a provider with no deployment key explains setup without offering controls or changing saved choices", async () => {
  const doc = show(false, DOC, MISSING_KEY);
  const provider = within(await screen.findByRole("group", { name: "Anthropic" }));
  fireEvent.click(provider.getByRole("button", { name: /Anthropic.*Not configured/ }));
  expect(provider.getByText(/Set up Anthropic for this deployment/)).toBeTruthy();
  expect(provider.getByText("4 of 4 selected")).toBeTruthy();
  expect(provider.getAllByRole("listitem")).toHaveLength(4);
  expect(provider.getByText("claude:claude-opus-5-5")).toBeTruthy();
  expect(provider.queryByText("openai-responses:gpt-6-sol")).toBeNull();
  const link = provider.getByRole("link", { name: "Configure Anthropic" });
  expect(link.getAttribute("href")).toBe("/sysadmin/cloud#model-providers");
  expect(link.getAttribute("target")).toBe("_blank");
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "claude:claude-opus" } });
  fireEvent.click(screen.getByRole("button", { name: "Text 1" }));
  expect(provider.queryByRole("checkbox")).toBeNull();
  expect(provider.queryByRole("switch")).toBeNull();
  expect(provider.queryByText("Select all")).toBeNull();
  expect(doc()).toEqual(DOC);
});

test("a saved model from a missing provider stays visible but cannot be picked for jobs or coding", async () => {
  show(false, DOC, MISSING_KEY);
  fireEvent.click(await screen.findByRole("button", { name: "Plan a goal" }));
  expect(within(screen.getByTestId("job-plan")).getByText(/No longer a choice/)).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Edit Model 1 of Plan a goal"));
  expect(await screen.findByRole("option", { name: /gpt-6-sol/ })).toBeTruthy();
  expect(screen.queryByRole("option", { name: /claude/ })).toBeNull();
  fireEvent.keyDown(screen.getByRole("combobox", { name: "Model 1 of Plan a goal" }), { key: "Escape" });
  fireEvent.click(screen.getByLabelText("Edit Model 1 in standard"));
  expect(await screen.findByRole("option", { name: /gpt-6-sol/ })).toBeTruthy();
  expect(screen.queryByRole("option", { name: /claude/ })).toBeNull();
});

test("an unsupported provider has no custom classifier input and offers only supported settings", async () => {
  show(false, DOC, {
    ...CATALOG, engines: [{ engine: "anthropic", provider: "bedrock", lists_models: false }],
    provider_setup: { ...CATALOG.provider_setup, bedrock: { configured: false, setting: null } },
  });
  fireEvent.click(await screen.findByRole("button", { name: /Amazon Bedrock.*Setup unavailable/ }));
  expect(screen.getByText(/doesn't support setting up Amazon Bedrock/)).toBeTruthy();
  expect(within(screen.getByRole("group", { name: "Amazon Bedrock" })).queryByRole("list")).toBeNull();
  expect(screen.getByRole("link", { name: "See provider settings" })).toBeTruthy();
  expect(screen.queryByLabelText("Model for anthropic")).toBeNull();
  expect(screen.getByLabelText("Expand Anthropic")).toBeTruthy();
});

test("arrows and removals cannot promote a fallback whose provider lost its key", async () => {
  const missing = { configured: false, setting: "MISSING_KEY" };
  show(false, { ...DOC, router: { ...DOC.router, tiers: [{
    ...DOC.router.tiers[0], models: [...DOC.router.tiers[0].models, "harness:pi-lean/openai-responses:gpt-6-sol"],
  }] } }, { ...CATALOG, provider_setup: { ...CATALOG.provider_setup, openai: missing, Other: missing } });
  fireEvent.click(await screen.findByRole("button", { name: "Review a pull request" }));
  expect(screen.getByLabelText("Move model 2 of Review a pull request up").hasAttribute("disabled")).toBe(true);
  expect(screen.getByLabelText("Move model 1 of Review a pull request down").hasAttribute("disabled")).toBe(true);
  expect(screen.getByLabelText("Remove model 1 of Review a pull request").hasAttribute("disabled")).toBe(true);
  expect(screen.getByLabelText("Remove model 2 of Review a pull request").hasAttribute("disabled")).toBe(false);
  expect(screen.getByLabelText("Move classifier 2 up").hasAttribute("disabled")).toBe(true);
  expect(screen.getByLabelText("Move coding model 2 in standard up").hasAttribute("disabled")).toBe(true);
});

test("missing setup data never enables a provider or sends read-only users to an admin page", async () => {
  show(true, DOC, { ...CATALOG, provider_setup: {} });
  fireEvent.click(await screen.findByRole("button", { name: /OpenAI.*Setup unknown/ }));
  expect(screen.getByText(/Ask a sysadmin about provider setup/)).toBeTruthy();
  expect(screen.queryByRole("link", { name: "See provider settings" })).toBeNull();
  expect(screen.queryByLabelText("Allow OpenAI")).toBeNull();
});

test("search finds a provider by description and opening its page leaves allowed models alone", async () => {
  const doc = show(false, DOC, DESCRIBED);
  fireEvent.change(await screen.findByRole("searchbox"), { target: { value: "DETAILS FOR rt:a" } });
  const voice = within(await screen.findByRole("group", { name: "Voice" }));
  expect(voice.getAllByRole("columnheader")[1].textContent).toContain("Description");
  expect(voice.getAllByRole("checkbox")).toHaveLength(1);
  expect(voice.queryByRole("link")).toBeNull();
  fireEvent.click(voice.getByLabelText("More about rt:a"));
  expect(voice.getByRole("link").getAttribute("href")).toBe("https://example.org/rt:a");
  fireEvent.click(voice.getByLabelText("Less about rt:a"));
  expect(voice.queryByRole("link")).toBeNull();
  expect(doc()).toEqual(DOC);
});

test("read-only assignments show details for fallbacks, embeddings, coding and both kinds of classifier", async () => {
  show(true, DOC, DESCRIBED);
  const review = within(await screen.findByTestId("job-pr_review"));
  expect(review.queryByText(/Details for/)).toBeNull();
  fireEvent.click(review.getByText("Review a pull request"));
  fireEvent.click(review.getByLabelText("More about openai-responses:gpt-6-sol"));
  expect(review.getByRole("link").getAttribute("href")).toBe("https://example.org/openai-responses:gpt-6-sol");
  fireEvent.click(screen.getByText("Search goals"));
  expect(within(screen.getByTestId("job-similar_goals")).getByText("Details for openai:text-embedding-3-small")).toBeTruthy();
  expect(within(screen.getByTestId("tier-standard")).getByText("Details for claude:claude-sonnet-5-5")).toBeTruthy();
  expect(within(screen.getByTestId("classifier-0")).getByText("Details for openai-decisions")).toBeTruthy();
  expect(within(screen.getByTestId("classifier-1")).getByText("Details for jev:jev-latest")).toBeTruthy();
  expect(review.queryByLabelText(/Edit Model/)).toBeNull();
});

test("a job can inspect a deprecated alternative before choosing it and still gets a warning on selection", async () => {
  const doc = show(false, DOC, DESCRIBED);
  fireEvent.click(await screen.findByRole("button", { name: "Plan a goal" }));
  fireEvent.click(screen.getByLabelText("Edit Model 1 of Plan a goal"));
  const choices = within(screen.getByRole("group", { name: "Model 1 of Plan a goal choices" }));
  fireEvent.click(choices.getByLabelText("More about claude:claude-haiku-4-5"));
  expect(choices.getByRole("link").getAttribute("href")).toBe("https://example.org/claude:claude-haiku-4-5");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(doc()).toEqual(DOC);
  fireEvent.click(choices.getByRole("button", { name: /^Anthropic · claude-haiku-4-5/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Select anyway" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(doc().jobs.plan.models).toEqual(["claude:claude-haiku-4-5"]);
});

test("editing a fallback hides every model on this job but keeps other versions from the same provider", async () => {
  const alternate = model("openai-responses:gpt-6.1-sol", "openai", ["completions"]);
  const doc = show(false, { ...DOC, allowed: [...DOC.allowed, alternate.name] }, {
    ...DESCRIBED, models: [...DESCRIBED.models, { ...alternate, description: "Another version.", description_url: null }],
  });
  fireEvent.click(await screen.findByRole("button", { name: "Review a pull request" }));
  fireEvent.click(screen.getByLabelText("Edit Model 2 of Review a pull request"));
  const picker = within(screen.getByRole("group", { name: "Model 2 of Review a pull request choices" }));
  expect(picker.queryByText(/claude-opus-5-5/)).toBeNull();
  expect(picker.queryByText(/gpt-6-sol/)).toBeNull();
  fireEvent.change(picker.getByRole("textbox"), { target: { value: "gpt-6" } });
  fireEvent.click(picker.getByRole("button", { name: /^OpenAI · gpt-6\.1-sol/ }));
  await waitFor(() => expect(doc().jobs.pr_review.models).toEqual(["claude:claude-opus-5-5", alternate.name]));
  fireEvent.click(screen.getByLabelText("Edit Model 1 of Review a pull request"));
  const first = within(screen.getByRole("group", { name: "Model 1 of Review a pull request choices" }));
  expect(first.getByRole("button", { name: /^OpenAI · gpt-6-sol/ })).toBeTruthy();
  expect(first.queryByText(/gpt-6\.1-sol/)).toBeNull();
});

test("when all choices are assigned, the job explains how to get another instead of opening an empty list", async () => {
  show(false, { ...DOC, allowed: DOC.jobs.pr_review.models });
  const job = within(await screen.findByTestId("job-pr_review"));
  fireEvent.click(job.getByText("Review a pull request"));
  expect(job.getByText(/already uses every allowed model/)).toBeTruthy();
  expect(job.queryByLabelText(/Edit Model|Add a model/)).toBeNull();
  expect(job.queryByText(/No longer a choice/)).toBeNull();
  fireEvent.click(job.getByLabelText("Remove model 2 of Review a pull request"));
  expect(job.getByLabelText("Add a model to Review a pull request")).toBeTruthy();
});

test("the classifier picker keeps following an engine default distinct from pinning its current model", async () => {
  const pin = "openai-decisions:gpt-6-luna";
  const doc = show(false, { ...DOC, allowed: [...DOC.allowed, pin] }, {
    ...CATALOG,
    models: [...DESCRIBED.models, model(pin, "openai", ["classification"], { description: "Pinned version." })],
  });
  const first = within(await screen.findByTestId("classifier-0"));
  fireEvent.click(await first.findByLabelText("Edit Classifier model"));
  fireEvent.click(first.getByRole("button", { name: /^OpenAI · gpt-6-luna ·/ }));
  await waitFor(() => expect(doc().router.classifier.model).toBe("gpt-6-luna"));
  fireEvent.click(await first.findByLabelText("Edit Classifier model"));
  fireEvent.click(first.getByRole("button", { name: /^OpenAI · gpt-6-luna \(default\)/ }));
  await waitFor(() => expect(doc().router.classifier.model).toBeFalsy());
  expect(doc().router.classifier.engine).toBe("openai-decisions");
});

test("every job is a row, its models numbered from the one tried first", async () => {
  show();
  const review = await screen.findByTestId("job-pr_review");
  expect(review.textContent).toContain("claude:claude-opus-5-5 → openai-responses:gpt-6-sol");
  expect(screen.queryByText("Gives a verdict")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Review a pull request" }));
  fireEvent.click(screen.getByRole("button", { name: "Plan a goal" }));
  expect(review.textContent).toMatch(/1\..*Anthropic · claude-opus-5-5.*2\..*OpenAI · gpt-6-sol/);
  expect(review.textContent).toContain("Anthropic · claude-opus-5-5 · $4.00 in, $20.00 out / 1M tokens");
  expect(review.textContent).toContain("pi-review");
  expect(screen.getByTestId("job-plan").textContent).toMatch(/1\..*Anthropic · claude-opus-5-5.*pi-plan/);
  // The classifiers and the coding tiers are on the same page, numbered the same way.
  expect(screen.getByTestId("classifier-0").textContent).toMatch(/^1\..*openai-decisions/);
  expect(screen.getByTestId("classifier-0").textContent).toContain("OpenAI · gpt-6-luna (default) · $0.10 in, $0.00 out / 1M tokens");
  expect(within(screen.getByTestId("classifier-0")).queryByLabelText("Edit Classifier model")).toBeNull();
  expect(screen.getByTestId("classifier-1").textContent).toContain("Other · jev-latest · $0.042 in, $0.00 out / 1M tokens");
  expect(screen.getByTestId("tier-standard").textContent).toContain("Anthropic · claude-sonnet-5-5 · $4.00 in, $20.00 out / 1M tokens");
  expect(screen.getByText("Coding models, in the order tried")).toBeTruthy();
});

test("a model is added to a job, moved first and removed; the only model of a job that needs one stays", async () => {
  const doc = show();
  fireEvent.click(await screen.findByRole("button", { name: "Plan a goal" }));
  fireEvent.click(screen.getByRole("button", { name: "Review a pull request" }));
  expect((screen.getByRole("button", { name: "Remove model 1 of Plan a goal" }) as HTMLButtonElement).disabled).toBe(true);

  fireEvent.click(screen.getByRole("button", { name: "Move model 2 of Review a pull request up" }));
  expect(doc().jobs.pr_review.models).toEqual(["openai-responses:gpt-6-sol", "claude:claude-opus-5-5"]);

  fireEvent.click(screen.getByRole("button", { name: "Remove model 1 of Review a pull request" }));
  expect(doc().jobs.pr_review.models).toEqual(["claude:claude-opus-5-5"]);

  fireEvent.click(screen.getByRole("button", { name: "Add a model to Review a pull request" }));
  expect(doc().jobs.pr_review.models).toEqual(["claude:claude-opus-5-5"]);
  fireEvent.click(screen.getByRole("button", { name: /^OpenAI · gpt-6-sol/ }));
  expect(doc().jobs.pr_review.models).toEqual(DOC.jobs.pr_review.models);
  // A job whose service calls one model takes one: no second is offered.
  expect(screen.queryByRole("button", { name: "Add a model to Plan a goal" })).toBeNull();
});

test("closing an add picker or declining a deprecated model never adds a blank fallback", async () => {
  const doc = show(false, DOC, DESCRIBED);
  const review = within(await screen.findByTestId("job-pr_review"));
  fireEvent.click(review.getByText("Review a pull request"));
  const add = review.getByRole("button", { name: "Add a model to Review a pull request" });
  fireEvent.click(add);
  expect(review.queryByLabelText("Edit Model 3 of Review a pull request")).toBeNull();
  expect(doc()).toEqual(DOC);
  fireEvent.keyDown(review.getByRole("textbox"), { key: "Escape" });
  expect(review.queryByRole("textbox")).toBeNull();
  expect(doc()).toEqual(DOC);
  fireEvent.click(add);
  fireEvent.click(review.getByRole("button", { name: /^Anthropic · claude-haiku-4-5/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(doc()).toEqual(DOC);
});

test("an optional job with one model can add an allowed fallback after its first model, move it up and remove it", async () => {
  const doc = show();
  const job = within(await screen.findByTestId("job-health_issue"));
  const toggle = job.getByRole("button", { name: "Summarize System health problems" });
  fireEvent.click(toggle);
  fireEvent.click(job.getByRole("button", { name: "Add a model to Summarize System health problems" }));
  const backup = job.getByRole("button", { name: "Anthropic · claude-haiku-5-5 · $4.00 in, $20.00 out / 1M tokens" });
  expect(job.queryByRole("button", { name: /^Anthropic · claude-haiku-4-5/ })).toBeNull();
  fireEvent.click(backup);
  await waitFor(() => expect(doc().jobs.health_issue.models).toEqual(["claude:claude-haiku-4-5", "claude:claude-haiku-5-5"]));
  fireEvent.click(job.getByRole("button", { name: "Move model 2 of Summarize System health problems up" }));
  expect(doc().jobs.health_issue.models).toEqual(["claude:claude-haiku-5-5", "claude:claude-haiku-4-5"]);
  fireEvent.click(toggle);
  expect(job.getByText("claude:claude-haiku-5-5 → claude:claude-haiku-4-5")).toBeTruthy();
  expect(job.queryByRole("button", { name: /Move model/ })).toBeNull();
  fireEvent.click(toggle);
  fireEvent.click(job.getByRole("button", { name: "Remove model 1 of Summarize System health problems" }));
  expect(doc().jobs.health_issue).toEqual(DOC.jobs.health_issue);
});

test("the embedding model is shown, not changed, and its note says it has no fallback", async () => {
  show();
  const similar = await screen.findByTestId("job-similar_goals");
  expect(similar.textContent).toContain("openai:text-embedding-3-small");
  fireEvent.click(within(similar).getByRole("button", { name: "Search goals" }));
  expect(similar.textContent).toContain("OpenAI · text-embedding-3-small · $4.00 in / 1M tokens");
  expect(within(similar).getByText(/one embedding model and no fallback/)).toBeTruthy();
  expect(within(similar).queryByRole("button", { name: /Add a model|Remove model|Edit/ })).toBeNull();
});

test("a job that may be off says so with no model, and can be given one", async () => {
  const doc = show();
  const size = await screen.findByTestId("job-size");
  expect(size.textContent).toContain("Off");
  fireEvent.click(screen.getByRole("button", { name: "Size an issue" }));
  expect(size.textContent).toContain("None: this job is off");
  fireEvent.click(within(size).getByRole("button", { name: "Add a model to Size an issue" }));
  expect(doc().jobs.size.models).toEqual([]);
  fireEvent.click(within(size).getByRole("button", { name: /^OpenAI · gpt-6-sol/ }));
  expect(doc().jobs.size.models).toEqual(["openai-responses:gpt-6-sol"]);
});

test("a sandbox job's profile is picked from the profiles that have its tool", async () => {
  show();
  const review = await screen.findByTestId("job-pr_review");
  fireEvent.click(screen.getByRole("button", { name: "Review a pull request" }));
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
  fireEvent.click(screen.getByRole("button", { name: "Plan a goal" }));
  expect(screen.queryByRole("button", { name: /Add a model/ })).toBeNull();
  expect(screen.queryByRole("button", { name: /Remove model/ })).toBeNull();
});

test("the provider switch shows the choices and clearing it removes only that provider", async () => {
  const doc = show();
  const alt = within(await screen.findByRole("group", { name: "Alt" }));
  const toggle = alt.getByRole("switch") as HTMLInputElement;
  fireEvent.click(toggle);
  expect(alt.getAllByRole("checkbox").map((box) => box.parentElement?.parentElement?.textContent)).toEqual(["alt:one", "alt:two"]);
  fireEvent.click(alt.getByLabelText("alt:one"));
  expect(toggle.checked).toBe(true);
  expect(doc().allowed).toEqual([...DOC.allowed, "alt:one"]);
  fireEvent.click(toggle);
  expect(doc().allowed).toEqual(DOC.allowed);
  expect(toggle.checked).toBe(false);
  fireEvent.click(toggle);
  expect(alt.getByText(/To turn on Alt/)).toBeTruthy();
  expect(screen.queryByLabelText(/Allowed models of|Allowed classifier models/)).toBeNull();
});

test("bulk actions span a filtered provider but skip retired, unpriced, hidden and unsupported models", async () => {
  const doc = show();
  fireEvent.change(await screen.findByRole("searchbox"), { target: { value: "alt:one" } });
  expect(screen.queryByLabelText("alt:two")).toBeNull();
  fireEvent.click(screen.getByRole("switch"));
  expect(screen.getByText(/To turn on Alt/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Select all" }));
  expect(doc().allowed).toEqual([...DOC.allowed, "alt:one", "alt:two"]);
  fireEvent.click(screen.getByRole("button", { name: "Deselect all" }));
  expect(doc().allowed).toEqual(DOC.allowed);
});

test("a provider sorts prices as numbers, keeps unknown prices last and can return to active families in version order", async () => {
  const doc = show(false, DOC, { ...CATALOG, models: CATALOG.models.map((item) =>
    item.provider === "Sort" ? { ...item, description: "A text model." } : item) });
  fireEvent.click(await screen.findByLabelText("Expand Sort"));
  fireEvent.click(screen.getByLabelText("Expand Alt"));
  const provider = within(screen.getByRole("group", { name: "Sort" }));
  const order = () => provider.getAllByRole("checkbox").map((box) => (box as HTMLInputElement).labels![0].textContent);
  const input = provider.getByRole("button", { name: "Input cost" });
  const output = provider.getByRole("button", { name: "Output cost" });
  expect(order()).toEqual(["sort:alpha-10", "sort:alpha-2", "sort:beta-3", "sort:alpha-1"]);
  fireEvent.click(input);
  expect(order()).toEqual(["sort:beta-3", "sort:alpha-10", "sort:alpha-2", "sort:alpha-1"]);
  expect(input.closest("th")?.getAttribute("aria-sort")).toBe("ascending");
  fireEvent.click(input);
  expect(order()).toEqual(["sort:alpha-2", "sort:alpha-10", "sort:beta-3", "sort:alpha-1"]);
  expect(input.closest("th")?.getAttribute("aria-sort")).toBe("descending");
  fireEvent.click(output);
  expect(output.closest("th")?.getAttribute("aria-sort")).toBe("ascending");
  expect(order()).toEqual(["sort:alpha-2", "sort:alpha-10", "sort:beta-3", "sort:alpha-1"]);
  fireEvent.click(output);
  expect(order()).toEqual(["sort:alpha-10", "sort:alpha-2", "sort:beta-3", "sort:alpha-1"]);
  expect(within(screen.getByRole("group", { name: "Alt" })).getByRole("columnheader", { name: "Output cost" }).getAttribute("aria-sort")).toBe("none");
  fireEvent.click(provider.getByRole("button", { name: "Default order" }));
  expect(output.closest("th")?.getAttribute("aria-sort")).toBe("none");
  expect(doc()).toEqual(DOC);
});

test("canceling a deprecated checkbox keeps it off; confirming marks the row until it is cleared", async () => {
  const doc = show();
  fireEvent.click(await screen.findByLabelText("Expand Extra"));
  const box = screen.getByLabelText("extra:old") as HTMLInputElement;
  fireEvent.click(box);
  const prompt = within(await screen.findByRole("dialog", { name: "Select a deprecated model?" }));
  expect(prompt.getByText("extra:old")).toBeTruthy();
  expect(prompt.getByText(/stops working Jan 22, 2027/)).toBeTruthy();
  expect(box.checked).toBe(false);
  fireEvent.click(prompt.getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(doc().allowed).toEqual(DOC.allowed);
  fireEvent.click(box);
  fireEvent.click(await screen.findByRole("button", { name: "Select anyway" }));
  await waitFor(() => expect(doc().allowed).toEqual([...DOC.allowed, "extra:old"]));
  expect(box.closest("[data-deprecated]")).toBeTruthy();
  expect(document.getElementById(box.getAttribute("aria-describedby")!)?.textContent).toContain("Deprecated");
  fireEvent.click(box);
  expect(box.closest("[data-deprecated]")).toBeNull();
  expect(doc().allowed).toEqual(DOC.allowed);
});

test("Select all asks once for new deprecated models even when filtered out and stages the whole selection together", async () => {
  const original = { ...DOC, allowed: [...DOC.allowed, "extra:old"] };
  const doc = show(false, original);
  fireEvent.change(await screen.findByRole("searchbox"), { target: { value: "extra:new" } });
  fireEvent.click(screen.getByRole("button", { name: "Select all" }));
  const prompt = await screen.findByRole("dialog", { name: "Select deprecated models?" });
  expect(prompt.textContent).toContain("extra:late");
  expect(prompt.textContent).toContain("Was due Jan 22, 2026");
  expect(prompt.textContent).toContain("extra:undated");
  expect(prompt.textContent).toContain("No end date given");
  expect(prompt.textContent).not.toContain("extra:old");
  expect(doc()).toEqual(original);
  fireEvent.click(within(prompt).getByRole("button", { name: "Select anyway" }));
  await waitFor(() => expect(doc().allowed).toEqual([...original.allowed, "extra:new", "extra:late", "extra:undated"]));
});

test("selecting an engine warns about the named default but still saves the engine alone", async () => {
  const alias = model("extra", "Extra", ["classification"], { default_model: "old" });
  const doc = show(false, DOC, { ...CATALOG, models: [...CATALOG.models, alias] });
  fireEvent.click(await screen.findByLabelText("Expand Extra"));
  fireEvent.click(screen.getByLabelText("Extra default: old"));
  const prompt = await screen.findByRole("dialog", { name: "Select a deprecated model?" });
  expect(prompt.textContent).toContain("extra default: old");
  expect(prompt.textContent).toContain("Jan 22, 2027");
  fireEvent.click(within(prompt).getByRole("button", { name: "Select anyway" }));
  await waitFor(() => expect(doc().allowed).toEqual([...DOC.allowed, "extra"]));
});

test("a job asks before using an already allowed deprecated model", async () => {
  const doc = show();
  fireEvent.click(await screen.findByRole("button", { name: "Plan a goal" }));
  fireEvent.click(screen.getByLabelText("Edit Model 1 of Plan a goal"));
  fireEvent.click(await screen.findByRole("option", { name: /claude-haiku-4-5/ }));
  const prompt = await screen.findByRole("dialog", { name: "Select a deprecated model?" });
  expect(doc().jobs.plan).toEqual(DOC.jobs.plan);
  fireEvent.click(within(prompt).getByRole("button", { name: "Select anyway" }));
  await waitFor(() => expect(doc().jobs.plan.models).toEqual(["claude:claude-haiku-4-5"]));
});

test("canceling a deprecated coding model keeps the tier's existing choice", async () => {
  const doc = show();
  await screen.findByLabelText("Expand Anthropic");
  fireEvent.click(screen.getByLabelText("Edit Model 1 in standard"));
  fireEvent.click(await screen.findByRole("option", { name: /claude-haiku-4-5/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(doc().router.tiers).toEqual(DOC.router.tiers);
});

test("clearing a classifier fallback cannot leave an empty row", async () => {
  const doc = show();
  const fallback = within(await screen.findByTestId("classifier-1"));
  fireEvent.click(fallback.getByLabelText("Edit Classifier engine"));
  const engine = fallback.getByRole("combobox", { name: "Classifier engine" });
  fireEvent.change(engine, { target: { value: "" } });
  fireEvent.keyDown(engine, { key: "Enter" });
  expect(await fallback.findByText("Pick an engine or remove this classifier.")).toBeTruthy();
  expect(doc()).toEqual(DOC);
});

test("a classifier checks the selected model under its engine", async () => {
  const doc = show(false, { ...DOC, allowed: [...DOC.allowed, "extra:old"] });
  await screen.findByLabelText("Expand Extra");
  const first = within(screen.getByTestId("classifier-0"));
  fireEvent.click(first.getByLabelText("Edit Classifier engine"));
  const engine = screen.getByRole("combobox", { name: "Classifier engine" });
  fireEvent.change(engine, { target: { value: "extra" } });
  fireEvent.keyDown(engine, { key: "Enter" });
  await waitFor(() => expect(doc().router.classifier.engine).toBe("extra"));
  fireEvent.click(first.getByLabelText("Edit Classifier model"));
  const model = screen.getByRole("combobox", { name: "Classifier model" });
  fireEvent.change(model, { target: { value: "old" } });
  fireEvent.keyDown(model, { key: "Enter" });
  const prompt = await screen.findByRole("dialog", { name: "Select a deprecated model?" });
  expect(prompt.textContent).toContain("extra:old");
  expect(doc().router.classifier.model).toBeUndefined();
  fireEvent.click(within(prompt).getByRole("button", { name: "Select anyway" }));
  await waitFor(() => expect(doc().router.classifier.model).toBe("old"));
});

test("saved aliases remain visible but retired, unpriced and unlisted selections cannot be given to another job", async () => {
  show(false, { ...DOC, allowed: [...DOC.allowed, "alt:hidden", "alt:retired", "alt:free", "alt:missing"] });
  const alt = within(await screen.findByRole("group", { name: "Alt" }));
  fireEvent.click(alt.getByRole("button", { name: "Expand Alt" }));
  expect((alt.getByLabelText("alt:hidden") as HTMLInputElement).checked).toBe(true);
  expect(alt.getByText("Retired")).toBeTruthy();
  expect(alt.getByText("Unavailable")).toBeTruthy();
  expect(alt.getByText("Not in the gateway's list")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Plan a goal" }));
  fireEvent.click(screen.getByRole("button", { name: /Edit model 1 of Plan a goal/i }));
  expect(await screen.findByRole("option", { name: /claude-sonnet-5-5/ })).toBeTruthy();
  expect(screen.queryByRole("option", { name: /^(alt:|Alt ·)/ })).toBeNull();
});

test("voice choices quote audio rates and keep the model identifier in the draft", async () => {
  const doc = show();
  fireEvent.click(await screen.findByRole("button", { name: "Talk with Muxxy" }));
  fireEvent.click(screen.getByLabelText("Add a model to Talk with Muxxy"));
  fireEvent.click(await screen.findByRole("button", { name: "Voice · a · $4.00 in, $20.00 out / 1M audio tokens" }));
  await waitFor(() => expect(doc().jobs.talk.models).toEqual(["rt:a"]));
});

test("Talk can be off but neither bulk control nor the last checkbox can clear voice", async () => {
  const doc = show();
  const voice = within(await screen.findByRole("group", { name: "Voice" }));
  expect(voice.getByText(/all your allowed voice models/)).toBeTruthy();
  fireEvent.click(voice.getByRole("switch"));
  expect(doc().allowed).toEqual(DOC.allowed);
  expect(voice.getByText(/needs at least one voice model/)).toBeTruthy();
  fireEvent.click(voice.getByRole("button", { name: "Deselect all" }));
  expect(doc().allowed).toEqual(DOC.allowed);
  fireEvent.click(voice.getByRole("button", { name: "Expand Voice" }));
  fireEvent.click(voice.getByLabelText("rt:a"));
  fireEvent.click(voice.getByLabelText("rt:b"));
  expect(doc().allowed).toEqual(DOC.allowed.filter((name) => name !== "rt:a"));
  expect(voice.getByText(/needs at least one voice model/)).toBeTruthy();
});

test("allowing another embedding leaves search unchanged and the current one cannot be removed", async () => {
  const doc = show();
  fireEvent.click(await screen.findByLabelText("Expand OpenAI"));
  expect(screen.getByLabelText("OpenAI Decisions default: gpt-6-luna")).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: /Embeddings 1/ }));
  fireEvent.click(screen.getByLabelText("openai:text-embedding-3-large"));
  fireEvent.click(screen.getByLabelText("openai:text-embedding-3-small"));
  expect(screen.getByText(/Still in use by Search goals/)).toBeTruthy();
  expect(doc().allowed).toEqual([...DOC.allowed, "openai:text-embedding-3-large"]);
  expect(doc().jobs.similar_goals).toEqual(DOC.jobs.similar_goals);
  fireEvent.click(screen.getByRole("button", { name: "Edit Model 1 in standard" }));
  expect((await screen.findAllByRole("option")).map((o) => o.textContent)).not.toContainEqual(expect.stringContaining("text-embedding-3-large"));
});

test("a saved coding model without a verified limit stays visible but is no longer a choice", async () => {
  const tier = { ...DOC.router.tiers[0], models: ["harness:pi-lean/claude:claude-opus-5-5"] };
  const doc = show(false, { ...DOC, router: { ...DOC.router, tiers: [tier] } });
  const card = within(screen.getByTestId("tier-standard"));
  expect(await card.findByText(/No longer a choice.*verified output limit/)).toBeTruthy();
  expect(card.getByText(/Anthropic · claude-opus-5-5/)).toBeTruthy();
  fireEvent.click(card.getByRole("button", { name: "Edit Model 1 in standard" }));
  const choice = await screen.findByRole("option", { name: /claude-sonnet-5-5/ });
  expect(screen.queryByRole("option", { name: /claude-opus-5-5/ })).toBeNull();
  fireEvent.click(choice);
  await waitFor(() => expect(doc().router.tiers).toEqual(DOC.router.tiers));
  expect(card.queryByText(/No longer a choice/)).toBeNull();
});

test("Allowed models explains why a text model can still serve other jobs but cannot code", async () => {
  show();
  fireEvent.click(await screen.findByLabelText("Expand Anthropic"));
  expect(screen.getByText("Not for coding: no verified output limit.")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("What's this for? claude:claude-opus-5-5"));
  const help = await screen.findByRole("dialog");
  expect(help.textContent).toContain("This model has no verified output limit, so coding tiers can't use it.");
});

test("a model without a verified output limit still offers its engine for classification", async () => {
  show();
  await screen.findByLabelText("Expand Anthropic");
  fireEvent.click(within(screen.getByTestId("classifier-0")).getByLabelText("Edit Classifier engine"));
  fireEvent.change(screen.getByRole("combobox", { name: "Classifier engine" }), { target: { value: "claude" } });
  expect(await screen.findByRole("option", { name: "claude" })).toBeTruthy();
});

test("tiers and classifiers also block removal, and the reason names them", async () => {
  const doc = show();
  fireEvent.click(await screen.findByRole("switch", { name: "Allow Anthropic" }));
  expect(screen.getByText(/Still in use by .*tier standard/)).toBeTruthy();
  fireEvent.click(screen.getByRole("switch", { name: "Allow Other" }));
  expect(screen.getByText(/Still in use by the classifiers/)).toBeTruthy();
  expect(doc().allowed).toEqual(DOC.allowed);
});

test("typing a name under a custom engine adds it only to classifier choices", async () => {
  const doc = show();
  fireEvent.click(await screen.findByRole("button", { name: "Expand Local" }));
  fireEvent.change(screen.getByLabelText("Model for custom"), { target: { value: "demo" } });
  fireEvent.click(screen.getByRole("button", { name: "Allow model" }));
  expect(doc().allowed).toContain("custom:demo");
  fireEvent.click(within(screen.getByTestId("classifier-0")).getByLabelText("Edit Classifier engine"));
  const input = screen.getByRole("combobox", { name: "Classifier engine" });
  fireEvent.change(input, { target: { value: "custom" } });
  expect(await screen.findByRole("option", { name: "custom" })).toBeTruthy();
  fireEvent.keyDown(input, { key: "Escape" });
  fireEvent.click(screen.getByRole("button", { name: "Edit Model 1 in standard" }));
  expect((await screen.findAllByRole("option")).map((o) => o.textContent)).not.toContain("custom:demo");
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
  const job = await screen.findByTestId("job-size");
  expect(within(job).getByText(reason)).toBeTruthy();
  expect(within(job).getByRole("button", { name: "Size an issue" }).getAttribute("aria-expanded")).toBe("false");
  expect(screen.getAllByText(reason)).toHaveLength(1);
});

test("a job's picker uses the global allowed list and only models of its kind", async () => {
  show();
  const plan = await screen.findByTestId("job-plan");
  fireEvent.click(screen.getByRole("button", { name: "Plan a goal" }));
  fireEvent.click(within(plan).getByRole("button", { name: /Edit model 1 of Plan a goal/i }));
  const options = await waitFor(() => {
    const found = screen.getAllByRole("option").map((o) => o.textContent);
    expect(found.length).toBeGreaterThan(0);
    return found;
  });
  expect(options.map((label) => label?.split(" · ")[1]).sort()).toEqual(["claude-haiku-4-5", "claude-haiku-5-5", "claude-sonnet-5-5", "gpt-6-sol"]);
});

test.each(["Allowed models", "Search models or providers", "Model types and counts", "Anthropic provider", "Select or clear all Anthropic models",
  "claude:claude-opus-5-5", "Models for each job", "Summarize System health problems", "Fallback order for Summarize System health problems", "Tier standard",
  "Classifier models, in the order tried", "Classifier fallback order", "Coding models, in the order tried", "Default tier", "When every model in a tier has failed",
])("read-only help opens for %s and Escape changes nothing", async (about) => {
  const doc = show(true);
  fireEvent.click(await screen.findByLabelText("Expand Anthropic"));
  fireEvent.click(within(screen.getByTestId("job-health_issue")).getByText("Summarize System health problems"));
  const trigger = screen.getByLabelText(`What's this for? ${about}`);
  trigger.focus();
  fireEvent.click(trigger);
  const help = await screen.findByRole("dialog", { name: about });
  expect(help.textContent!.length).toBeGreaterThan(about.length + 10);
  fireEvent.keyDown(help, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(trigger);
  expect(doc()).toEqual(DOC);
});

test("a refused save's reason about the router goes to its field, and one about a job to that job", () => {
  expect(reasonTarget("ai_models", DOC, "default_tier is required")).toBe("default_tier");
  expect(reasonTarget("ai_models", DOC, "Plan a goal has no model. Add at least one")).toBe("job:plan");
});

test("below sm the allowed-model fields take the screen's width, with no fixed width over 360px", async () => {
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Expand Anthropic" }));
  const fields = [screen.getByLabelText("Allowed models")];
  const over = (css: string) => [...css.matchAll(/(?:width|--[\w-]*width)\s*:\s*(\d+(?:\.\d+)?)(px|rem)/gi)].filter((m) => Number(m[1]) * (m[2] === "rem" ? 16 : 1) > 360);
  for (const field of fields) {
    for (const el of [field, ...field.querySelectorAll<HTMLElement>("*")]) expect(over(el.getAttribute("style") ?? "")).toEqual([]);
  }
  // A responsive max width is a rule inside a media query; outside one, the rules must name no wide width.
  const base = [...document.querySelectorAll("style")].map((s) => (s.textContent ?? "").replace(/@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, "")).join("");
  expect(over(base)).toEqual([]);
  expect(fields[0].querySelector('[class*="Checkbox"]')).toBeTruthy();
});
