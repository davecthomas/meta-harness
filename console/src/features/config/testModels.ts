import type { AiModelsState, ModelKind, ModelOffer, ModelPlace, ModelWarning } from "./api";

// A stand-in for the service's AI models routes, for tests of the page (config/api.py): the state of the saved
// version, the state of a draft, a replacement and a save. It holds one version and answers from it, so a test reads
// what the page drew after each answer. It keeps a tier as the page sends it, with its one `profile` and its models
// alone, where the service would store pairs: the page reads neither form.

type Doc = Record<string, any>;

// The jobs the fake lists, each with the kind of model it takes.
const JOBS: { key: string; name: string; does: string; kind: ModelKind; many: boolean; optional: boolean; replace_only?: boolean }[] = [
  { key: "plan", name: "Plan a goal", does: "Turns a goal into issues.", kind: "completions", many: true, optional: false },
  { key: "pr_review", name: "Review a pull request", does: "Reviews each pull request.", kind: "completions", many: true, optional: false },
  { key: "similar_goals", name: "Search goals", does: "Finds goals by meaning.", kind: "embedding", many: false, optional: false, replace_only: true },
  { key: "talk_find", name: "Match what a person asks for", does: "Matches a request by meaning.", kind: "embedding", many: false, optional: true },
  { key: "talk", name: "Talk with Muxxy", does: "Speaks with a person.", kind: "speech", many: false, optional: true },
];

// What may go in a place of each kind, newest first, with one older version of a text model.
export const CHOICES: Record<ModelKind, { name: string; older: boolean }[]> = {
  completions: [
    { name: "claude:claude-sonnet-5", older: false },
    { name: "google-gemini:gemini-4-hydrogen", older: false },
    { name: "openai-responses:gpt-6-sol", older: false },
    { name: "claude:claude-sonnet-4", older: true },
  ],
  embedding: [{ name: "openai:embed-2", older: false }, { name: "voyage:voyage-4", older: false }],
  speech: [{ name: "openai-realtime:voice-2", older: false }],
  classification: [{ name: "openai-decisions", older: false }, { name: "anthropic", older: false }],
};

// The gateway's list, for the prices of the models above.
export const CATALOG = {
  read_at: "2026-11-07T23:00:00Z",
  service_version: null,
  library_version: null,
  engines: [],
  models: [
    { name: "claude:claude-sonnet-5", kinds: ["completions"], input_per_1m: "2", output_per_1m: "10" },
    { name: "claude:claude-sonnet-4", kinds: ["completions"], input_per_1m: "3", output_per_1m: "15" },
    { name: "google-gemini:gemini-4-hydrogen", kinds: ["completions"], input_per_1m: "0.10", output_per_1m: "0.50" },
    { name: "openai-responses:gpt-6-sol", kinds: ["completions"], input_per_1m: "1", output_per_1m: "5" },
    { name: "openai:embed-2", kinds: ["embedding"], input_per_1m: "0.02", output_per_1m: null },
  ],
};

// The version a test starts from.
export const SAVED: Doc = {
  router: {
    tiers: [
      { name: "easy", description: "One file.", thinking: "low", profile: "pi-lean", models: ["google-gemini:gemini-4-hydrogen"] },
      { name: "standard", description: "One module.", thinking: "medium", profile: "pi-lean", models: ["claude:claude-sonnet-4", "openai-responses:gpt-6-sol"] },
    ],
    classifier: { engine: "openai-decisions", min_confidence: 0.7 },
    default_tier: "standard",
    on_exhausted: "escalate",
  },
  jobs: {
    plan: { models: ["claude:claude-sonnet-4"], profile: "pi-plan" },
    pr_review: { models: ["claude:claude-sonnet-4", "openai-responses:gpt-6-sol"], profile: "pi-review" },
    similar_goals: { models: ["openai:embed-2"] },
    talk: { models: [] },
  },
};

// The places of a document, in the service's order: tiers, jobs, the classifiers.
export function placesOf(document: Doc): ModelPlace[] {
  const classifier: Doc = document.router?.classifier ?? {};
  const classifiers = [classifier, ...(classifier.fallbacks ?? [])].filter((entry) => entry.engine && entry.engine !== "none");
  return [
    ...(document.router?.tiers ?? []).map((tier: Doc): ModelPlace => ({
      at: `tier:${tier.name}`, name: `${tier.name.charAt(0).toUpperCase()}${tier.name.slice(1)} tasks`, does: tier.description ?? "", kind: "completions",
      models: tier.models ?? [], profile: tier.profile ?? "pi-lean", many: true, optional: false, choices: CHOICES.completions,
    })),
    ...JOBS.map((job): ModelPlace => ({
      at: `job:${job.key}`, name: job.name, does: job.does, kind: job.kind, models: document.jobs?.[job.key]?.models ?? [],
      profile: document.jobs?.[job.key]?.profile ?? null, many: job.many, optional: job.optional, replace_only: job.replace_only ?? false, choices: CHOICES[job.kind],
    })),
    {
      at: "classifier", name: "Classifiers", does: "Pick the tier for a task.", kind: "classification", many: true, optional: true,
      models: classifiers.map((entry) => (entry.model ? `${entry.engine}:${entry.model}` : entry.engine)), profile: null, choices: CHOICES.classification,
    },
  ];
}

// The state of a version the service finds nothing in: its places alone.
export function stateOf(document: Doc): AiModelsState {
  return { places: placesOf(document), problems: [], warnings: [], offers: [], replace_all: {} };
}

// The first version, as the service serves it.
export const VERSION = { kind: "ai_models", version: 1, document: SAVED, edited_by: "seed", note: null, origin: "seed", rolled_back_from: null, created_at: CATALOG.read_at };

// The document with each model of a swap replaced, wherever a tier or a job names it.
function swapped(document: Doc, swap: Record<string, string>): Doc {
  const models = (list: string[] = []) => [...new Set(list.map((name) => swap[name] ?? name))];
  return {
    ...document,
    router: { ...document.router, tiers: document.router.tiers.map((tier: Doc) => ({ ...tier, models: models(tier.models) })) },
    jobs: Object.fromEntries(Object.entries<Doc>(document.jobs).map(([key, job]) => [key, { ...job, models: models(job.models) }])),
  };
}

export interface FakeModels {
  // The version the service holds now, and its document.
  version: number;
  document: Doc;
  // The body of each draft request, each replacement and each save, in the order they came.
  drafts: Doc[];
  replaced: Doc[];
  saves: Doc[];
  // The answer to a request for one of the AI models routes, or undefined for any other request.
  answer: (url: string, init?: RequestInit) => Promise<Response> | undefined;
}

// document: the saved version. The rest say what the service finds in a version, saved or draft: its rows of what can
// be replaced, what Replace all holds, its warnings and its problems. held: whether a replacement saves nothing and
// answers the swapped draft, as one that would add a warning does.
export function fakeModels(given: {
  document?: Doc;
  offers?: (document: Doc) => ModelOffer[];
  replaceAll?: Record<string, string>;
  warnings?: (document: Doc) => ModelWarning[];
  problems?: (document: Doc) => { at: string; says: string }[];
  held?: boolean;
  reader?: boolean;
} = {}): FakeModels {
  const respond = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  const state = (document: Doc): AiModelsState => {
    const offers = given.offers?.(document) ?? [];
    return {
      ...stateOf(document),
      problems: given.problems?.(document) ?? [],
      warnings: given.reader ? [] : (given.warnings?.(document) ?? []),
      offers,
      replace_all: Object.fromEntries(Object.entries(given.replaceAll ?? {}).filter(([old]) => offers.some((offer) => offer.names.includes(old)))),
    };
  };
  const row = () => ({ ...VERSION, version: fake.version, document: fake.document, ...(fake.version > 1 ? { origin: "edit", edited_by: "dave@example.com", note: fake.saves[fake.saves.length - 1]?.note ?? null } : {}) });
  const fake: FakeModels = {
    version: 1,
    document: given.document ?? SAVED,
    drafts: [],
    replaced: [],
    saves: [],
    answer(url, init) {
      const body = init?.body ? JSON.parse(String(init.body)) : null;
      if (url === "/v1/config/ai-models") return respond({ version: fake.version, state: state(fake.document) });
      if (url === "/v1/config/ai_models" && init?.method === "PUT") {
        fake.saves.push(body);
        fake.document = body.document;
        fake.version += 1;
        return respond(row());
      }
      if (url === "/v1/config/ai_models") return respond(row());
      if (url === "/v1/config/ai_models/versions") return respond({ versions: [row()] });
      if (url === "/v1/config/catalog") return respond(CATALOG);
      if (url === "/v1/config/ai-models/draft") {
        fake.drafts.push(body);
        const document = body.replacements ? swapped(body.document, body.replacements) : body.document;
        return respond({ document, state: state(document) });
      }
      if (url === "/v1/config/ai-models/replace") {
        fake.replaced.push(body);
        const document = swapped(fake.document, body.replacements);
        if (given.held) return respond({ saved: false, document, state: state(document) });
        fake.document = document;
        fake.version += 1;
        return respond({ ...row(), saved: true, state: state(document) });
      }
      return undefined;
    },
  };
  return fake;
}
