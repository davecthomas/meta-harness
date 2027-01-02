import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf } from "../../access";
import type { ModelOffer } from "./api";
import { ConfigPage } from "./ConfigPage";
import { fakeModels, SAVED, type FakeModels } from "./testModels";
import { theme } from "../../theme";

// Configuration, AI models, drawn from the state the service gives (testModels.ts stands in for the service).

const respond = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
const KINDS = { source: "db", kinds: [{ kind: "ai_models", title: "AI models", description: "Every model.", version: 1, edited_by: "seed", created_at: "2026-11-07T23:00:00Z" }] };
const PROFILES = { kind: "profiles", version: 1, document: { profiles: { "pi-lean": {}, "pi-plan": {}, "pi-review": {}, "pi-careful": {} } } };

// A newer version of a model in use, which costs less.
const NEWER: ModelOffer = {
  model: "claude-sonnet-4", provider: "anthropic", names: ["claude:claude-sonnet-4"], to: "claude-sonnet-5", swap: { "claude:claude-sonnet-4": "claude:claude-sonnet-5" },
  price: { input_per_1m: "3", output_per_1m: "15" }, to_price: { input_per_1m: "2", output_per_1m: "10" }, costs: "less",
  used_by: [{ at: "tier:standard", name: "Standard tasks" }, { at: "job:plan", name: "Plan a goal" }, { at: "job:pr_review", name: "Review a pull request" }], keeps: [],
  standing: null, sunset_date: null, choices: [],
};
// One that costs more, which Replace all leaves out.
const DEARER: ModelOffer = {
  model: "gpt-6-sol", provider: "openai", names: ["openai-responses:gpt-6-sol"], to: "gpt-7", swap: { "openai-responses:gpt-6-sol": "openai-responses:gpt-7" },
  price: { input_per_1m: "1", output_per_1m: "5" }, to_price: { input_per_1m: "4", output_per_1m: "20" }, costs: "more",
  used_by: [{ at: "tier:standard", name: "Standard tasks" }], keeps: [{ at: "job:pr_review", name: "Review a pull request" }], standing: null, sunset_date: null, choices: [],
};
// The offers of a version: each row while the version still names its model.
const offered = (...rows: ModelOffer[]) => (document: Record<string, any>) => rows.filter((row) => JSON.stringify(document).includes(row.names[0]));

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

// refused: a path the service will not answer.
function page(fake: FakeModels, access = accessOf({ roles: ["operator", "admin"], areas: { ai_models: "change" } }), refused = "") {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
    (url === refused ? respond({ detail: "Not allowed" }, 403) : fake.answer(url, init))
    ?? (url === "/v1/config" ? respond(KINDS) : url === "/v1/config/profiles" ? respond(PROFILES) : respond({ detail: "not stubbed" }, 404)));
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={access}>
        <MemoryRouter initialEntries={["/config?kind=ai_models"]}>
          <ConfigPage />
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
  return fake;
}

// One place on the page, by its id.
const place = async (at: string) => within(await screen.findByTestId(`place-${at}`));
const names = (box: ReturnType<typeof within>): string[] => box.queryAllByTestId("place-model").map((row: HTMLElement) => row.textContent ?? "");
// The open list of a menu, by the menu's name.
const list = async (name: string) => within(await screen.findByRole("listbox", { name }));
const moreSettings = async () => fireEvent.click(await screen.findByRole("button", { name: "More settings" }));

test("the page draws each tier and each job from the places the service gives, each model by its name and price, and the classifiers under More settings", async () => {
  page(fakeModels());

  const standard = await place("tier:standard");
  expect(standard.getByText("Standard tasks")).toBeTruthy();
  expect(standard.getByText("One module.")).toBeTruthy();
  expect(names(standard)).toEqual(["1claude-sonnet-4$3.00 in, $15.00 out", "2gpt-6-sol$1.00 in, $5.00 out"]);
  expect(names(await place("tier:easy"))).toEqual(["1gemini-4-hydrogen$0.10 in, $0.50 out"]);
  // A job's row says its models in the order tried, the first in bold.
  const review = await place("job:pr_review");
  expect(review.getByRole("button", { name: /Review a pull request/ }).textContent).toBe("Review a pull requestclaude-sonnet-4, then gpt-6-sol");
  expect((await place("job:talk")).getByRole("button").textContent).toBe("Talk with MuxxyOff");
  // The places come in the service's order.
  expect(screen.getAllByTestId(/^place-(tier|job)/).map((box) => box.dataset.testid)).toEqual(["place-tier:easy", "place-tier:standard", "place-job:plan", "place-job:pr_review", "place-job:similar_goals", "place-job:talk_find", "place-job:talk"]);
  await moreSettings();
  expect(within(await screen.findByTestId("classifier-models")).getAllByTestId("place-model").map((row) => row.textContent)).toEqual(["1openai-decisions"]);
});

test("the page has no Allowed models, no provider switch and no harness profile beside a model", async () => {
  page(fakeModels());

  await place("tier:standard");
  expect(screen.queryByText(/Allowed models/)).toBeNull();
  expect(screen.queryByRole("switch")).toBeNull();
  fireEvent.click((await place("job:plan")).getByRole("button", { name: /Plan a goal/ }));
  expect((await place("job:plan")).getByText("Turns a goal into issues.")).toBeTruthy();
  // No tier and no job names a profile, open or shut. Only Tools and limits does, under More settings.
  const shown = screen.getAllByTestId(/^place-(tier|job)/).map((box) => box.textContent).join(" ");
  expect(shown).toContain("claude-sonnet-4");
  expect(shown).not.toMatch(/pi-lean|pi-plan|pi-review|harness/i);
  const more = screen.getByTestId("more-settings");
  expect(document.body.textContent?.replace(more.textContent ?? "", "")).not.toMatch(/pi-lean|pi-plan|pi-review|harness:/i);
  expect(within(more).getByText("Tools and limits")).toBeTruthy();
  expect(more.textContent).toContain("Plan a goalpi-plan");
});

test("a state that cannot be read says why in place of the page", async () => {
  page(fakeModels(), undefined, "/v1/config/ai-models");

  expect(await screen.findByText(/Not allowed/)).toBeTruthy();
  expect(screen.queryByTestId("place-tier:easy")).toBeNull();
});

test("a catalog that cannot be read leaves the models without prices, and they still pick", async () => {
  const fake = page(fakeModels(), undefined, "/v1/config/catalog");

  const easy = await place("tier:easy");
  expect(names(easy)).toEqual(["1gemini-4-hydrogen"]);
  fireEvent.click(easy.getByRole("button", { name: "Add a model to Easy tasks" }));
  const open = await list("Add a model to Easy tasks");
  expect(open.getAllByRole("option").every((option) => !/\$/.test(option.textContent ?? ""))).toBe(true);
  fireEvent.click(open.getAllByRole("option")[0]);

  await screen.findByText("1 change not saved yet");
  expect(fake.drafts[0].document.router.tiers[0].models).toHaveLength(2);
});

test("a picker offers the place's choices with the newest version of each model first, and Show older versions reveals the rest", async () => {
  const fake = page(fakeModels());

  const easy = await place("tier:easy");
  fireEvent.click(easy.getByRole("button", { name: "Add a model to Easy tasks" }));
  const open = await list("Add a model to Easy tasks");
  // The model the tier already uses is not offered again, and the older version waits behind its option.
  expect(open.getAllByRole("option").map((option) => option.textContent)).toEqual(["claude-sonnet-5$2.00 in, $10.00 out", "gpt-6-sol$1.00 in, $5.00 out", "Show older versions"]);
  fireEvent.click(open.getByRole("option", { name: "Show older versions" }));
  expect(open.getAllByRole("option").map((option) => option.textContent)).toEqual(["claude-sonnet-5$2.00 in, $10.00 out", "gpt-6-sol$1.00 in, $5.00 out", "claude-sonnet-4$3.00 in, $15.00 out"]);
  fireEvent.click(open.getByRole("option", { name: /^claude-sonnet-5/ }));

  // The pick is checked as a draft, with the tier's one profile and its models alone, and nothing is saved.
  await waitFor(async () => expect(names(await place("tier:easy"))).toEqual(["1gemini-4-hydrogen$0.10 in, $0.50 out", "2claude-sonnet-5$2.00 in, $10.00 out"]));
  expect(fake.drafts[0].document.router.tiers[0]).toEqual({ name: "easy", description: "One file.", thinking: "low", profile: "pi-lean", models: ["google-gemini:gemini-4-hydrogen", "claude:claude-sonnet-5"] });
  expect(fake.saves).toEqual([]);
  expect(await screen.findByText("1 change not saved yet")).toBeTruthy();
});

test("a place that takes several models moves one up and removes one, and a place that takes one picks it from a single menu", async () => {
  const fake = page(fakeModels());

  const standard = await place("tier:standard");
  fireEvent.click(standard.getByRole("button", { name: "Move gpt-6-sol up in Standard tasks" }));
  await waitFor(async () => expect(names(await place("tier:standard")).map((row) => row.slice(0, 10))).toEqual(["1gpt-6-sol", "2claude-so"]));
  fireEvent.click((await place("tier:standard")).getByRole("button", { name: "Remove claude-sonnet-4 from Standard tasks" }));
  await waitFor(async () => expect(names(await place("tier:standard"))).toEqual(["1gpt-6-sol$1.00 in, $5.00 out"]));

  // Talk with Muxxy may be off: its menu leads with Off, and picking a model turns it on.
  fireEvent.click((await place("job:talk")).getByRole("button", { name: /Talk with Muxxy/ }));
  fireEvent.click((await place("job:talk")).getByRole("button", { name: "Talk with Muxxy: Off" }));
  const open = await list("Talk with Muxxy");
  expect(open.getAllByRole("option").map((option) => option.textContent)).toEqual(["Off", "voice-2"]);
  fireEvent.click(open.getByRole("option", { name: "voice-2" }));
  await waitFor(() => expect(fake.drafts[fake.drafts.length - 1].document.jobs.talk.models).toEqual(["openai-realtime:voice-2"]));
  expect(await screen.findByText("2 changes not saved yet")).toBeTruthy();
});

test("a job whose model changes only through a replacement shows its name and price with no menu, and another job of the same kind keeps its menu", async () => {
  page(fakeModels());

  fireEvent.click((await place("job:similar_goals")).getByRole("button", { name: /Search goals/ }));
  const search = await place("job:similar_goals");
  expect(search.getByText("Finds goals by meaning.")).toBeTruthy();
  expect(search.getByText("$0.02 in")).toBeTruthy();
  // Its one button opens and closes the job.
  expect(search.getAllByRole("button").map((button) => button.textContent)).toEqual(["Search goalsembed-2"]);
  fireEvent.click((await place("job:talk_find")).getByRole("button", { name: /Match what a person asks for/ }));
  expect((await place("job:talk_find")).getByRole("button", { name: "Match what a person asks for: Off" })).toBeTruthy();
});

test("the panel lists each model that can be replaced with its newer version, both prices, what it costs and every place that uses it", async () => {
  page(fakeModels({ offers: offered(NEWER, DEARER), replaceAll: NEWER.swap }));

  const panel = within(await screen.findByTestId("offers"));
  expect(panel.getByRole("heading", { name: "2 models you use have a newer version" })).toBeTruthy();
  const [newer, dearer] = panel.getAllByTestId("offer");
  expect(newer.textContent).toContain("claude-sonnet-4claude-sonnet-5Costs less: $2.00 in, $10.00 outWas $3.00 in, $15.00 out");
  expect(newer.textContent).toContain("Used forStandard tasks, Plan a goal, Review a pull request");
  // A row that costs more says so, and says which place keeps the old one.
  expect(dearer.textContent).toContain("Costs more: $4.00 in, $20.00 outWas $1.00 in, $5.00 out");
  expect(dearer.textContent).toContain("Stays on gpt-6-solReview a pull request");
  // A link from what needs the sysadmin opens on the panel.
  expect(screen.getByTestId("offers").id).toBe("models-to-replace");
});

test("Replace everywhere sends the row's swap for review, and a saved answer shows the new version with nothing staged", async () => {
  const fake = page(fakeModels({ offers: offered(NEWER) }));

  fireEvent.click(await screen.findByRole("button", { name: "Replace claude-sonnet-4 everywhere" }));

  await waitFor(async () => expect(names(await place("tier:standard")).map((row) => row.slice(0, 16))).toEqual(["1claude-sonnet-5", "2gpt-6-sol$1.00 "]));
  expect(fake.replaced).toEqual([{ replacements: { "claude:claude-sonnet-4": "claude:claude-sonnet-5" }, review: true }]);
  expect(fake.drafts).toEqual([]);
  // The row is gone with the model, and the page says every model is current.
  expect(screen.queryByTestId("offers")).toBeNull();
  expect(screen.getByText("Every model is on its newest version")).toBeTruthy();
  expect(screen.queryByTestId("staged-bar")).toBeNull();
  expect(await screen.findByText(/Active: Version 2/)).toBeTruthy();
});

test("a replacement that would add a warning saves nothing and opens the review on the swapped draft, with the warning", async () => {
  const warning = { at: "job:pr_review", says: "1 person has only a Google key. Their pull requests would get no reviews.", fix: { label: "Add gemini-4-hydrogen to Review a pull request", document: null } };
  const fake = page(fakeModels({ offers: offered(NEWER), held: true, warnings: (document) => (JSON.stringify(document).includes("claude-sonnet-5") ? [warning] : []) }));

  fireEvent.click(await screen.findByRole("button", { name: "Replace claude-sonnet-4 everywhere" }));

  const review = within(await screen.findByRole("dialog", { name: "Save version 2" }));
  expect(review.getByText(warning.says)).toBeTruthy();
  expect(within(review.getByTestId("review-changes")).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
    "Standard tasks: added claude-sonnet-5; removed claude-sonnet-4",
    "Plan a goal: added claude-sonnet-5; removed claude-sonnet-4",
    "Review a pull request: added claude-sonnet-5; removed claude-sonnet-4",
  ]);
  expect(review.getByRole("button", { name: "Save as version 2" })).toBeTruthy();
  expect(fake.replaced).toHaveLength(1);
  expect(fake.saves).toEqual([]);
  expect(fake.version).toBe(1);
});

test("with changes not saved yet, Replace everywhere stages the swap in the draft and sends no replacement", async () => {
  const fake = page(fakeModels({ offers: offered(NEWER) }));

  fireEvent.click((await place("tier:easy")).getByRole("button", { name: "Remove gemini-4-hydrogen from Easy tasks" }));
  await screen.findByText("1 change not saved yet");
  fireEvent.click(screen.getByRole("button", { name: "Replace claude-sonnet-4 everywhere" }));

  expect(await screen.findByText("4 changes not saved yet")).toBeTruthy();
  expect(fake.replaced).toEqual([]);
  expect(fake.drafts.find((draft) => draft.replacements)?.replacements).toEqual(NEWER.swap);
  expect(names(await place("tier:easy"))).toEqual([]);
  expect(fake.version).toBe(1);
});

test("Replace all sends what the service put in it, which leaves out a row that costs more", async () => {
  const fake = page(fakeModels({ offers: offered(NEWER, DEARER), replaceAll: NEWER.swap }));

  fireEvent.click(await screen.findByRole("button", { name: "Replace all" }));

  await waitFor(() => expect(fake.replaced).toEqual([{ replacements: NEWER.swap, review: true }]));
  // The row that costs more is still there, with its own button.
  const left = within(await screen.findByTestId("offers"));
  await waitFor(() => expect(left.getAllByTestId("offer")).toHaveLength(1));
  expect(left.getByTestId("offer").textContent).toContain("Costs more");
  expect(left.getByRole("button", { name: "Replace gpt-6-sol everywhere" })).toBeTruthy();
  // With nothing left that costs the same or less, Replace all is not offered.
  expect(left.queryByRole("button", { name: "Replace all" })).toBeNull();
});

test("a model going away says when, and one with no newer version is replaced by a pick from its own list", async () => {
  const going: ModelOffer = {
    ...NEWER, to: null, swap: {}, to_price: null, costs: null, standing: "deprecated", sunset_date: "2027-03-01", choices: ["claude:claude-sonnet-5", "openai-responses:gpt-6-sol"],
    used_by: [{ at: "job:similar_goals", name: "Search goals" }], saves_alone: true,
  };
  const fake = page(fakeModels({ offers: offered(going) }));

  const row = within(await screen.findByTestId("offer"));
  expect(screen.getByRole("heading", { name: "1 model you use is going away" })).toBeTruthy();
  expect(row.getByText("Deprecated. Stops working Mar 1, 2027.")).toBeTruthy();
  // A change of the model that finds goals says what it costs.
  expect(row.getByText(/The first search after the switch rebuilds the embeddings/)).toBeTruthy();
  // Nothing is sent until a replacement is picked.
  expect((row.getByRole("button", { name: "Replace claude-sonnet-4 everywhere" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(row.getByRole("button", { name: "Replace claude-sonnet-4 with" }));
  fireEvent.click((await list("Replace claude-sonnet-4 with")).getByRole("option", { name: /^gpt-6-sol/ }));
  fireEvent.click(row.getByRole("button", { name: "Replace claude-sonnet-4 everywhere" }));
  await waitFor(() => expect(fake.replaced).toEqual([{ replacements: { "claude:claude-sonnet-4": "openai-responses:gpt-6-sol" }, review: true }]));
});

// An embedding model going away, whose replacement is picked.
const EMBEDDING: ModelOffer = {
  ...NEWER, to: null, swap: {}, to_price: null, costs: null, standing: "deprecated", sunset_date: "2027-03-01", choices: ["openai-responses:gpt-6-sol"],
  used_by: [{ at: "job:talk_find", name: "Match what a person asks for" }],
};

test("with changes not saved yet, a replacement that saves alone waits for them, and the row says what to do", async () => {
  const going: ModelOffer = { ...EMBEDDING, used_by: [{ at: "job:similar_goals", name: "Search goals" }], saves_alone: true };
  const fake = page(fakeModels({ offers: () => [going] }));

  const row = within(await screen.findByTestId("offer"));
  expect(row.queryByText(/Save or discard your changes first/)).toBeNull();
  fireEvent.click((await place("tier:easy")).getByRole("button", { name: "Remove gemini-4-hydrogen from Easy tasks" }));
  await screen.findByText("1 change not saved yet");
  fireEvent.click(row.getByRole("button", { name: "Replace claude-sonnet-4 with" }));
  fireEvent.click((await list("Replace claude-sonnet-4 with")).getByRole("option", { name: /^gpt-6-sol/ }));

  // A draft cannot carry it: the service saves it only as a version of its own.
  expect(row.getByText("Save or discard your changes first. This replacement saves by itself.")).toBeTruthy();
  expect((row.getByRole("button", { name: "Replace claude-sonnet-4 everywhere" }) as HTMLButtonElement).disabled).toBe(true);
  expect(fake.replaced).toEqual([]);
  expect(fake.drafts.some((draft) => draft.replacements)).toBe(false);
});

// EMBEDDING has no `saves_alone`, as a service from before the field serves it, and its place is an embedding one: the
// page goes by the field alone.
test("with changes not saved yet, an embedding model's replacement the service does not mark is staged with them, and the row says nothing of goals", async () => {
  const fake = page(fakeModels({ offers: () => [EMBEDDING] }));

  const row = within(await screen.findByTestId("offer"));
  expect(row.queryByText(/rebuilds the embeddings/)).toBeNull();
  fireEvent.click((await place("tier:easy")).getByRole("button", { name: "Remove gemini-4-hydrogen from Easy tasks" }));
  await screen.findByText("1 change not saved yet");
  fireEvent.click(row.getByRole("button", { name: "Replace claude-sonnet-4 with" }));
  fireEvent.click((await list("Replace claude-sonnet-4 with")).getByRole("option", { name: /^gpt-6-sol/ }));
  expect(row.queryByText(/Save or discard your changes first/)).toBeNull();
  fireEvent.click(row.getByRole("button", { name: "Replace claude-sonnet-4 everywhere" }));

  await waitFor(() => expect(fake.drafts.find((draft) => draft.replacements)?.replacements).toEqual({ "claude:claude-sonnet-4": "openai-responses:gpt-6-sol" }));
  expect(fake.replaced).toEqual([]);
});

test.each(["at the top", "at its place"])("a warning shows at the top and at its place, and its button %s stages the version the service made with the fix", async (where) => {
  const fixed = { ...SAVED, jobs: { ...SAVED.jobs, pr_review: { ...SAVED.jobs.pr_review, models: [...SAVED.jobs.pr_review.models, "google-gemini:gemini-4-hydrogen"] } } };
  const says = "1 person has only a Google key. Their pull requests would get no reviews.";
  const fake = page(fakeModels({
    warnings: (document) => (document.jobs.pr_review.models.some((name: string) => name.startsWith("google")) ? [] : [{ at: "job:pr_review", says, fix: { label: "Add gemini-4-hydrogen to Review a pull request", document: fixed } }]),
  }));

  const top = within(await screen.findByTestId("model-warning"));
  expect(top.getByText(says)).toBeTruthy();
  expect((await place("job:pr_review")).getByText(says)).toBeTruthy();
  const pressed = where === "at the top" ? top : await place("job:pr_review");
  fireEvent.click(pressed.getByRole("button", { name: "Add gemini-4-hydrogen to Review a pull request" }));

  // The fix is a draft like any other: staged, checked, and not saved. The warning leaves with its cause.
  expect(await screen.findByText("1 change not saved yet")).toBeTruthy();
  await waitFor(() => expect(screen.queryByTestId("model-warning")).toBeNull());
  expect(fake.drafts[fake.drafts.length - 1].document).toEqual(fixed);
  expect((await place("job:pr_review")).getByRole("button", { name: /Review a pull request/ }).textContent).toContain("then gpt-6-sol, gemini-4-hydrogen");
  expect(fake.saves).toEqual([]);
});

test("a warning whose fix the service could not make opens the menu of the place it is about", async () => {
  const fake = page(fakeModels({
    warnings: (document) => (document.router.tiers[0].models.length > 1 ? [] : [{ at: "tier:easy", says: "1 person has only an OpenAI key. Muxxy can't run their easy tasks.", fix: { label: "Add a model to Easy tasks", document: null } }]),
  }));

  fireEvent.click(within(await screen.findByTestId("model-warning")).getByRole("button", { name: "Add a model to Easy tasks" }));

  // The tier's own menu is open, with no draft made yet.
  const open = await list("Add a model to Easy tasks");
  expect(fake.drafts).toEqual([]);
  fireEvent.click(open.getByRole("option", { name: /^gpt-6-sol/ }));
  await waitFor(() => expect(screen.queryByTestId("model-warning")).toBeNull());
  expect(fake.drafts[0].document.router.tiers[0].models).toEqual(["google-gemini:gemini-4-hydrogen", "openai-responses:gpt-6-sol"]);
});

test("a problem shows at its place before any save, and the review offers no Save while the draft has one", async () => {
  const problem = { at: "tier:easy", says: "Easy tasks needs a model." };
  const fake = page(fakeModels({ problems: (document) => (document.router.tiers[0].models.length ? [] : [problem]) }));

  fireEvent.click((await place("tier:easy")).getByRole("button", { name: "Remove gemini-4-hydrogen from Easy tasks" }));

  expect(await (await place("tier:easy")).findByText(problem.says)).toBeTruthy();
  expect((await place("tier:standard")).queryByText(problem.says)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Review and save" }));
  const review = within(await screen.findByRole("dialog", { name: "Save version 2" }));
  expect(within(review.getByTestId("review-problems")).getByText(problem.says)).toBeTruthy();
  expect(review.queryByRole("button", { name: /Save as version/ })).toBeNull();
  // Opening the review had the service check the draft again, and nothing was saved.
  await waitFor(() => expect(fake.drafts.length).toBeGreaterThan(1));
  expect(fake.saves).toEqual([]);

  // Once the draft has no problem, the review offers Save, and the save stores the draft as the service gave it.
  fireEvent.click(review.getByRole("button", { name: "Back to editing" }));
  fireEvent.click((await place("tier:easy")).getByRole("button", { name: "Add a model to Easy tasks" }));
  fireEvent.click((await list("Add a model to Easy tasks")).getByRole("option", { name: /^gpt-6-sol/ }));
  await waitFor(async () => expect((await place("tier:easy")).queryByText(problem.says)).toBeNull());
  fireEvent.click(screen.getByRole("button", { name: "Review and save" }));
  fireEvent.click(await screen.findByRole("button", { name: "Save as version 2" }));
  await waitFor(() => expect(fake.saves).toHaveLength(1));
  expect(fake.saves[0].document.router.tiers[0].models).toEqual(["openai-responses:gpt-6-sol"]);
  await waitFor(() => expect(screen.queryByTestId("staged-bar")).toBeNull());
});

test("a problem about no place shows above the page and in the review", async () => {
  const says = "Muxxy has not read the gateway's model list yet. Try again in a minute.";
  page(fakeModels({ problems: (document) => (document.router.tiers[0].models.length ? [] : [{ at: "", says }]) }));

  fireEvent.click((await place("tier:easy")).getByRole("button", { name: "Remove gemini-4-hydrogen from Easy tasks" }));

  expect(await screen.findByText(says)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Review and save" }));
  const review = within(await screen.findByRole("dialog", { name: "Save version 2" }));
  expect(within(review.getByTestId("review-problems")).getByText(says)).toBeTruthy();
  expect(review.queryByRole("button", { name: /Save as version/ })).toBeNull();
});

test("a draft the service could not check stages nothing, and the control pressed says why", async () => {
  const fake = fakeModels();
  const answer = fake.answer;
  fake.answer = (url, init) => (url === "/v1/config/ai-models/draft" ? respond({ detail: "The draft could not be checked." }, 400) : answer(url, init));
  page(fake);

  fireEvent.click((await place("tier:easy")).getByRole("button", { name: "Remove gemini-4-hydrogen from Easy tasks" }));

  expect((await screen.findByTestId("action-failed")).textContent).toBe("The draft could not be checked. Nothing changed on the page. Try again.");
  expect(names(await place("tier:easy"))).toEqual(["1gemini-4-hydrogen$0.10 in, $0.50 out"]);
  expect(screen.queryByTestId("staged-bar")).toBeNull();
});

test("a viewer who may only read sees the models and the panel, and no control that changes anything", async () => {
  const fake = page(fakeModels({ offers: offered(NEWER), replaceAll: NEWER.swap, reader: true }), accessOf({ roles: ["operator"], areas: { ai_models: "read" } }));

  expect(names(await place("tier:standard"))).toHaveLength(2);
  expect(within(await screen.findByTestId("offers")).getByText("claude-sonnet-5")).toBeTruthy();
  fireEvent.click((await place("job:talk")).getByRole("button", { name: /Talk with Muxxy/ }));
  await moreSettings();
  await screen.findByTestId("classifier-models");
  for (const name of [/^Replace/, /^Move /, /^Remove /, /^Add a /, /^Edit /, "Edit JSON", "Make active"]) expect(screen.queryAllByRole("button", { name }), String(name)).toEqual([]);
  expect(screen.queryByRole("listbox")).toBeNull();
  expect(screen.getByTestId("read-only")).toBeTruthy();
  expect(fake.drafts).toEqual([]);
});

test("the AI models tab shows how many models can be replaced, and no mark with none", async () => {
  page(fakeModels({ offers: offered(NEWER, DEARER) }));

  const mark = await screen.findByTestId("tab-models-to-replace");
  expect(mark.textContent).toBe("2");
  expect(mark.getAttribute("aria-label")).toBe("2 models to replace");
  expect(within(screen.getByRole("tab", { name: /AI models/ })).getByTestId("tab-models-to-replace")).toBeTruthy();
});

test("with nothing to replace the tab has no mark", async () => {
  page(fakeModels());

  await place("tier:easy");
  expect(screen.queryByTestId("tab-models-to-replace")).toBeNull();
});

test("Tools and limits picks the harness profile of each tier and each task sandbox job from the profiles the service lists", async () => {
  const fake = page(fakeModels());

  await moreSettings();
  fireEvent.click(await screen.findByRole("button", { name: "Edit Tools and limits of Standard tasks" }));
  fireEvent.click(await screen.findByRole("option", { name: "pi-careful" }));

  await waitFor(() => expect(fake.drafts).toHaveLength(1));
  // The tier goes with its new profile and its models alone: the service writes the pairs.
  expect(fake.drafts[0].document.router.tiers[1]).toEqual({ name: "standard", description: "One module.", thinking: "medium", profile: "pi-careful", models: ["claude:claude-sonnet-4", "openai-responses:gpt-6-sol"] });
  fireEvent.click(await screen.findByRole("button", { name: "Review and save" }));
  expect(within(await screen.findByTestId("review-changes")).getAllByRole("listitem").map((item) => item.textContent)).toEqual(["Standard tasks: Tools and limits changed to pi-careful"]);
  // A job that runs in no task sandbox has no such menu.
  expect(screen.queryByRole("button", { name: "Edit Tools and limits of Search goals" })).toBeNull();
});

test("More settings adds a tier, renames one with the default tier it names, and changes the classifiers", async () => {
  const fake = page(fakeModels());

  await moreSettings();
  fireEvent.click(await screen.findByRole("button", { name: "Add a tier" }));
  expect(await screen.findByTestId("tier-tier-3")).toBeTruthy();
  // The new tier names no profile: the service gives it the default tier's.
  expect(fake.drafts[0].document.router.tiers[2]).toEqual({ name: "tier-3", description: "", thinking: "medium", models: [] });

  fireEvent.click(screen.getByRole("button", { name: "Edit Name of tier 2" }));
  const name = screen.getByLabelText("Name of tier 2");
  fireEvent.change(name, { target: { value: "usual" } });
  fireEvent.keyDown(name, { key: "Enter" });
  expect(await screen.findByTestId("tier-usual")).toBeTruthy();
  const renamed = fake.drafts[fake.drafts.length - 1].document.router;
  expect([renamed.tiers[1].name, renamed.default_tier]).toEqual(["usual", "usual"]);

  // The classifiers are a place like any other: a second one is tried when the first cannot be reached.
  fireEvent.click(within(screen.getByTestId("classifier-models")).getByRole("button", { name: "Add a model to Classifiers" }));
  fireEvent.click((await list("Add a model to Classifiers")).getByRole("option", { name: "anthropic" }));
  await waitFor(() => expect(fake.drafts[fake.drafts.length - 1].document.router.classifier).toEqual({ engine: "openai-decisions", min_confidence: 0.7, fallbacks: [{ engine: "anthropic" }] }));
});

test("a tier moves later as one change, the ends cannot move past themselves, and the default tier cannot be removed", async () => {
  const fake = page(fakeModels());

  await moreSettings();
  const disabled = (name: string) => (screen.getByRole("button", { name }) as HTMLButtonElement).disabled;
  await screen.findByRole("button", { name: "Move easy earlier" });
  expect([disabled("Move easy earlier"), disabled("Move standard later"), disabled("Remove standard"), disabled("Remove easy")]).toEqual([true, true, true, false]);
  fireEvent.click(screen.getByRole("button", { name: "Move easy later" }));

  await screen.findByText("1 change not saved yet");
  expect(fake.drafts[0].document.router.tiers.map((tier: { name: string }) => tier.name)).toEqual(["standard", "easy"]);
  // The places follow: the tier tried for harder work is last.
  await waitFor(() => expect(screen.getAllByTestId(/^place-tier:/).map((box) => box.getAttribute("data-testid"))).toEqual(["place-tier:standard", "place-tier:easy"]));
  fireEvent.click(screen.getByRole("button", { name: "Review and save" }));
  expect((await screen.findByTestId("review-changes")).textContent).toBe("Tiers: changed the order");
});

test("a version with no tier says that no task can run, and where to add one", async () => {
  page(fakeModels({ document: { ...SAVED, router: { ...SAVED.router, tiers: [], default_tier: undefined } } }));

  expect(await screen.findByText("No tiers yet, so no task can run. Add a tier under More settings.")).toBeTruthy();
  await moreSettings();
  expect(await screen.findByRole("button", { name: "Add a tier" })).toBeTruthy();
});

test("a tier removed under More settings can be put back before the save", async () => {
  page(fakeModels());

  await moreSettings();
  fireEvent.click(await screen.findByRole("button", { name: "Remove easy" }));
  await waitFor(() => expect(screen.queryByTestId("tier-easy")).toBeNull());
  expect(screen.queryByTestId("place-tier:easy")).toBeNull();
  fireEvent.click(await screen.findByRole("button", { name: "Undo removing tier easy" }));
  expect(await screen.findByTestId("tier-easy")).toBeTruthy();
  // Back as the saved version has it, nothing is left to save.
  await waitFor(() => expect(screen.queryByTestId("staged-bar")).toBeNull());
});
