import { expect, test } from "vitest";

// The AI models page draws the one state the service gives for a version (config/ai_models.py `state`), and keeps
// no rule of its own. Two of the rules it used to keep are held here: what a job or a tier may take, and where an
// error belongs. The third, reading a harness pair, is in modelNames.test.ts.

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
// The tests, and the worlds only they draw.
const FIXTURES = /\.test\.|(^|\/)test[A-Z]\w*\.tsx?$/;
const files = Object.fromEntries(Object.entries(sources).map(([path, text]) => [path.replace("/src/", ""), text] as const).filter(([path]) => !FIXTURES.test(path)));

// A file's code with its comments taken out, so a comment may name what the code may not do.
const code = (text: string) => text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'`\\])\/\/.*$/gm, "$1");

// What a job or a tier may take is the `choices` of its place. The gateway's catalog gives a model's price and
// nothing else: a file that reads the catalog and one of the facts that decide a choice (what a model can do,
// whether it may be picked, where it stands, its output limit) is deciding it again.
const READS_CATALOG = /\b(configCatalog|CatalogModel|ModelCatalog)\b/;
const DECIDES = /\.(kinds|selectable|hidden|standing|replacement|coding_output_limit|lists_models|engines)\b|\.models\s*\.filter\(/;
// features/config/api.ts says what the service answers, field by field, and decides nothing.
const decides = (path: string, text: string) => path !== "features/config/api.ts" && READS_CATALOG.test(code(text)) && DECIDES.test(code(text));

test("no console file decides what a job or a tier may take from the gateway's catalog", () => {
  expect(Object.keys(files).filter((path) => decides(path, files[path])).sort(), "offer the place's `choices`, which the service lists (AiModelsState in features/config/api.ts)").toEqual([]);
});

test("the check finds a list of models built from the catalog, and leaves a price looked up by name alone", () => {
  const built = 'const catalog = useData(api.configCatalog()).data;\nconst offered = catalog.models.filter((model) => model.kinds.includes(kind) && model.selectable).map((model) => model.name);';
  const limited = "export function fits(model: CatalogModel) { return model.coding_output_limit != null; }";
  const priced = 'const catalog = useData(api.configCatalog()).data;\nconst prices = new Map((catalog?.models ?? []).map((model) => [model.name, model]));\n// A comment may say model.kinds and model.selectable.';
  const chosen = "const offered = place.choices.filter((choice) => !place.models.includes(choice.name));";
  expect([built, limited, priced, chosen].map((text) => decides("features/config/Picker.tsx", text))).toEqual([true, true, false, false]);
  expect(decides("features/config/api.ts", limited)).toBe(false);
});

// Where an error belongs is the `at` of the problem the service gives. A view that asks for the reasons about a
// target (Staging.reasons, which staging.ts answers by reading how each reason starts), or reads a sentence's words
// itself, places it by its words: a reworded sentence then shows in the wrong place, or above the page.
const BY_WORDS = /\.reasons\(|\breasonTarget\(|\b(reason|says|said)\.(startsWith|endsWith|includes|match|search)\(|\.test\((\w+\.)?(reason|says)\)/;
const byWords = (text: string) => BY_WORDS.test(code(text));

// The Configuration views that still place a refused save's reasons by their words, with the two files that do it for
// them (ConfigPage.tsx and staging.ts). This list never grows: a new view takes each problem with its place from its
// service, as AI models does.
const PLACES_BY_WORDS = [
  "features/config/AdvancedView.tsx",
  "features/config/ConfigPage.tsx",
  "features/config/ConfigViews.tsx",
  "features/config/MachinePricesView.tsx",
  "features/config/OtherHarnessesView.tsx",
  "features/config/PlanningView.tsx",
  "features/config/ProfilesView.tsx",
  "features/config/RepoSettings.tsx",
  "features/config/ReposView.tsx",
  "features/config/SystemHealthView.tsx",
  "features/config/TrustView.tsx",
  "features/config/staging.ts",
  "features/trackers/TrackersView.tsx",
];

test("no Configuration view places an error by its words, but the ones listed", () => {
  const found = Object.keys(files).filter((path) => /^features\/(config|trackers)\//.test(path) && byWords(files[path])).sort();
  expect(found, "show each problem at the place its service gives (`at`), as PlaceNotes does, or take the file off the list").toEqual([...PLACES_BY_WORDS].sort());
  expect(PLACES_BY_WORDS.length).toBeLessThanOrEqual(13);
});

test("the check finds each way a view places an error by its words, and leaves a problem placed by its `at` alone", () => {
  expect([
    'const shown = s.reasons("tier:standard:thinking");',
    "const target = reasonTarget(kind, document, reason);",
    'if (reason.startsWith("tier ")) return "tier";',
    'const mine = state.problems.filter((problem) => problem.says.includes(place.name));',
    "const mine = draft.state.problems.filter((problem) => problem.at === place.at).map((problem) => problem.says);",
    "// A comment may say s.reasons(target) and reason.startsWith.",
  ].map(byWords)).toEqual([true, true, true, true, false, false]);
});
