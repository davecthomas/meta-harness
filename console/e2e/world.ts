// Created by the meta-harness in run t-66c200a3fff9:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

// The fake world the console's tests serve /v1 from: the browser tests here, and the page tests that draw every
// route in jsdom (src/testWorld.ts). A page that reads a new path gets its answer here, with real-looking text.

import type { Page, Route } from "@playwright/test";

export type World = "empty" | "working" | "outage";

const NOW = "2026-12-02T10:00:00Z";
const PR = "https://github.com/o/r/pull/7";
const SYSTEM = "actions";


// What the supervisor says of a task: a person's, with moves, or an outside system's, with none.
const yours = (situation: string, moves: string[]) => ({ owner: "operator", situation, reason: "the review left findings no fix settled", ask: "Decide what happens to it.", since: NOW, checked_at: NOW, attempts: 0, last_error: null, moves, recommended: moves[0] ?? null });
const outside = { owner: "outside", system: SYSTEM, situation: "outside", reason: "GitHub Actions is having an outage, so its checks have not started.", ask: null, since: NOW, checked_at: NOW, attempts: 0, last_error: null };

function tasks(world: World) {
  if (world === "empty") return [];
  const held = world === "outage";
  const base = { repo: "o/r", task_type: "bug", cancel_requested: false, goal_id: "g-1", acceptance_checks: ["make test"], created_at: NOW, updated_at: NOW, max_usd: "10.00", depends_on: [] };
  // `shown` is what the Task API serves for each (src/meta_harness/shown.py): work an outside system holds says so.
  return [
    // A task that looks failed: its checks never ran.
    { ...base, id: "t-1", external_ref: "github:o/r#1", title: "Held failed task", status: "failed", shown: held ? "waits_outside" : "failed", status_reason: "its checks did not start", pr_url: PR, standing: held ? outside : yours("failed", ["retry", "cancel"]) },
    // A task that looks ready for a decision: its review ended, and its pull request is open.
    { ...base, id: "t-2", external_ref: "github:o/r#2", title: "Held unresolved task", status: "review_unresolved", shown: held ? "waits_outside" : "review_unresolved", status_reason: "the review loop used its 3 fix rounds", pr_url: "https://github.com/o/r/pull/8", standing: held ? outside : yours("review_unresolved", ["retry", "merge_as_is", "start_over", "cancel"]) },
  ];
}

// status: an active goal opens on its board, and a stalled one is how a goal with nothing moving is listed.
function goal(world: World, id = "g-1", status = "active") {
  const held = world === "outage";
  return {
    id, title: id === "g-1" ? "Held goal" : "Held stalled goal", statement: "Make the export faster.", repos: ["o/r"], label: "export", tracker: "github", modality: "label", status, auto_merge: false, autonomy: "ask",
    max_usd: "100.00", spent_usd: "4.00", cost_usd: "4.00", budget_state: "ok", priority: 0, created_by: "operator@example.com", created_at: NOW, started_at: NOW, closed_at: null,
    standing: {
      state: "needs_you", reason: "nothing in it is moving: 2 tasks wait on you", ask: "Each one below says what to do.", moving: 0, outside: held ? SYSTEM : null,
      yours: [{ task_id: "t-1", title: "Held failed task", reason: "the task failed", ask: "Read why it failed, then retry it.", since: NOW }],
    },
    issues: [
      { ref: "github:o/r#1", task_id: "t-1", state: "open", depends_on: [], refused_reason: null },
      { ref: "github:o/r#2", task_id: "t-2", state: "open", depends_on: [], refused_reason: null },
    ],
  };
}

// The second issue waits on the first, so the Table has an order to show.
function issues(world: World) {
  const all = tasks(world);
  return all.map((t, n) => ({
    ref: t.external_ref, title: t.title, repo: "o/r", state: "open", depends_on: n === 1 ? [all[0].external_ref] : [], refused_reason: null, task_id: t.id, task_status: t.status, task_status_reason: t.status_reason, opens: { kind: "task", task_id: t.id },
    pr_url: t.pr_url, pr_state: "open", checks: { head_sha: "abc1234", state: "failed", failed: ["ci"] }, size: null, missing: [], n,
  }));
}

// The one list, as the planner serves it. In the outage it still names the held work: the console, which also
// reads each task's standing and each repo's health, is what must keep it from being asked of anyone.
// With nothing down, the planner also drafted a fix for the goal's plan: its change lines are the planner's own
// counts (plans.diff_lines), drawn as badges wherever the fix is asked about.
function needs(world: World) {
  if (world === "empty") return [];
  const need = (action: string, asks: string, more: Record<string, unknown>) => ({ key: `${action}-${more.task_id ?? "g-1"}`, action, asks, title: "", what: "", ref: "", since: NOW, goal_id: "g-1", goal: "Held goal", label: "export", ...more });
  const fix = need("accept_fix", "Update the plan", {
    title: "Held goal", what: "The planner drafted a fix for gaps in this goal's plan. Accepting it makes a new plan version.",
    fixes: [{ gap: "No task covers exporting a report with more than ten thousand rows.", change: "Add a task that streams large exports." }],
    changes: ["1 task added", "2 tasks reworded", "1 existing issue decided differently"],
  });
  return [
    ...(world === "working" ? [fix] : []),
    need("retry", "Retry or fix", { task_id: "t-1", title: "Held failed task", what: "The task failed. Retry it, or fix what it names." }),
    need("settle_review", "Decide on the review", { task_id: "t-2", title: "Held unresolved task", what: "Its review left findings. Merge as it is, or try another fix.", pr_url: "https://github.com/o/r/pull/8" }),
    need("fix_base", "Fix the default branch", { title: "Held goal", what: "The default branch of o/r fails its checks.", rerun: true, link: "https://github.com/o/r/actions/runs/1" }),
  ];
}

function repos(world: World) {
  if (world === "empty") return { repos: [], failing: 0 };
  return {
    failing: 1,
    repos: [{
      repo: "o/r", registered: true, default_checks: ["make test"], deploy_check: "deploy",
      base: { state: "failing", commit: "abc1234def", checks: [{ command: "ci", passed: false, on: "code_host" }], failing: ["ci"], goal_id: "g-1", found_by: "Held goal" },
      held_by: world === "outage" ? SYSTEM : null,
      fix: { asked: false, goal_id: "g-1", ref: "github:o/r#9", task_id: "t-1", open: true },
      usual_seconds: 300, reruns: [{ check: "ci", times: 4 }], goals: [{ id: "g-1", title: "Held goal" }], tasks: 1, pulls: 2, live: null,
      deployed: { check: "deploy", state: "failed", at: NOW, url: "https://github.com/o/r/actions/runs/2", sha: "abc1234def", title: "Faster export" },
    }],
  };
}

// What the running goal leaves (planner/next_steps.py): a follow-up from a review a goal can start from, one that
// is done, a suggestion to start from, and one a goal was started from. Each item that can start a goal has a
// checkbox and a start button, under the choice of how to start.
function whatsLeft(world: World) {
  const empty = { steps: [], written_at: null, started: [], continues: null, budget_usd: "40.00", planning_usd: "5.00", enabled: true, stale: false, why: "", writing: false, follow_ups: [], left: [], unread: "" };
  if (world === "empty") return empty;
  const follow = { ref: "github:o/r#11", title: "Name the export's columns", status: "open", closed: false, pull_requests: [{ url: PR, findings: 2 }], repos: ["o/r"], checks: ["The export names each column."], held_by: null, can_start: true, why_not: "", goal: null, unread: "" };
  return {
    ...empty,
    written_at: NOW,
    follow_ups: [follow, { ...follow, ref: "github:o/r#12", title: "Log the export's size", status: "closed", closed: true, checks: [], can_start: false, why_not: "It's closed in the tracker. Reopen it there to work on it again." }],
    steps: [
      { id: "abc123abc123", title: "Stream exports of more than ten thousand rows", why: "The plan left large exports out.", statement: "Stream an export of more than ten thousand rows.", goal: null, repos: ["o/r"], done: "An export of twenty thousand rows finishes." },
      { id: "def456def456", title: "Show how far an export has got", why: "The specification asked for it.", statement: "Show how far an export has got.", goal: { id: "g-3", title: "Export progress", status: "planning" } },
    ],
  };
}

const DOWN = { id: SYSTEM, name: "GitHub Actions", since: NOW, says: "GitHub Actions is down, so checks on pull requests are not starting.", url: "https://www.githubstatus.com", held: 3 };

// The same outage as the planner's list of what is true now, with what of this world's work it affects.
const CONDITION = {
  key: `outside_down:${SYSTEM}`, kind: "outside_down", tone: "info", says: DOWN.says, since: NOW, url: DOWN.url, label: "GitHub Actions status", system: SYSTEM,
  affects: { everything: false, tasks: ["t-1", "t-2"], goals: ["g-1"], repos: ["o/r"] },
};

// The days from one date to another, both included, as a cost or performance read lists them.
function daysOf(from: string | null, to: string | null): string[] {
  const out: string[] = [];
  const end = new Date(`${to ?? NOW.slice(0, 10)}T00:00:00Z`);
  for (let day = new Date(`${from ?? NOW.slice(0, 10)}T00:00:00Z`); day <= end && out.length < 400; day.setUTCDate(day.getUTCDate() + 1)) out.push(day.toISOString().slice(0, 10));
  return out;
}

// Configuration: the AI models are on version 2, saved by the operator, over the seed. The prompt test stages a
// change on version 2 and makes version 1 active again.
const OPUS = "claude:claude-opus-5-5";
const SONNET = "claude:claude-sonnet-5-5";
const HAIKU = "claude:claude-haiku-5-5";
// An earlier version of Sonnet, which a menu folds under Show older versions.
const OLD_SONNET = "claude:claude-sonnet-5-4";
const EMBEDDING = "openai:text-embedding-3-small";
const VOICE = "openai-realtime:voice";
const CATALOG = {
  read_at: NOW, service_version: "3.4.0", library_version: "4.24.0",
  provider_setup: {
    anthropic: { configured: true, setting: "ANTHROPIC_API_KEY" },
    openai: { configured: true, setting: "OPENAI_API_KEY" },
    google: { configured: false, setting: "GOOGLE_GEMINI_API_KEY" },
    bedrock: { configured: false, setting: null },
  },
  models: [OPUS, SONNET, HAIKU, EMBEDDING, VOICE, "openai-decisions", "gemini:example", "bedrock:example", OLD_SONNET].map((name) => ({
    name, provider: name.startsWith("claude:") ? "anthropic" : name.startsWith("gemini:") ? "google" : name.startsWith("bedrock:") ? "bedrock" : "openai",
    engine: name.split(":")[0], model: name.split(":")[1] ?? "",
    kinds: name === EMBEDDING ? ["embedding"] : name === VOICE ? ["speech"] : name === "openai-decisions" ? ["classification"] : ["completions", "classification"],
    standing: name === HAIKU ? "deprecated" : "active", hidden: false, selectable: true, sunset_date: null, replacement: name === HAIKU ? SONNET : null,
    input_per_1m: "2", output_per_1m: name === EMBEDDING ? null : "10",
    description: name === SONNET ? "Writes and reviews code across several files and explains how the changes fit together." : "For short tasks.",
    description_url: `https://example.org/models/${name}`,
    coding_output_limit: name === OPUS || name === SONNET ? 8192 : null,
  })),
  engines: [{ engine: "openai-decisions", provider: "openai", lists_models: true }, { engine: "claude", provider: "anthropic", lists_models: true }],
};
const AI_MODELS = {
  allowed: ["openai-decisions", OPUS, SONNET, HAIKU, EMBEDDING, VOICE],
  router: {
    tiers: [
      { name: "easy", description: "Config, copy, a one-file edit.", models: [`harness:pi-lean/${SONNET}`, `harness:pi-lean/${OPUS}`], thinking: "medium" },
      { name: "standard", description: "Most work: a feature or fix in one service or one part of the console, with clear acceptance checks.", models: [`harness:pi-lean/${OPUS}`, `harness:pi-lean/${SONNET}`], thinking: "medium" },
      { name: "complex", description: "Work that spans services, a database migration, a workflow change or security-sensitive code.", models: [`harness:pi-careful/${OPUS}`], thinking: "high" },
    ],
    classifier: { engine: "openai-decisions", min_confidence: 0.7, fallbacks: [{ engine: "claude", model: "claude-haiku-5-5" }] },
    default_tier: "standard",
    on_exhausted: "escalate",
  },
  jobs: {
    plan: { profile: "pi-plan", models: [OPUS] },
    pr_review: { profile: "pi-review", models: [OPUS, SONNET] },
    report: { models: [HAIKU] },
    similar_goals: { models: [EMBEDDING] },
  },
};
const AI_MODEL_JOBS = {
  jobs: [
    { key: "plan", name: "Plan a goal", does: "Reads the repos and writes the goal's plan as issues.", tool: "create_issue", fallback: true, optional: false, many: true },
    { key: "pr_review", name: "Review a pull request", does: "Reads a task's pull request and gives a verdict with findings.", tool: "submit_review", fallback: true, optional: false, many: true },
    { key: "report", name: "Report on work", does: "Writes the Overview's report and each goal's updates.", tool: "", fallback: true, optional: false, many: false },
    { key: "similar_goals", name: "Search goals", does: "Turns a search and each goal's title and description into numbers, to find the goals closest in meaning", tool: "", fallback: false, optional: false, many: false },
  ].map((job) => ({ ...job, catalog: job.key === "similar_goals" ? "embedding" : "completions" })),
  to_replace: [{ model: CATALOG.models[2], used_by: ["Report on work", "the classifiers"], choices: [CATALOG.models[1], CATALOG.models[0]] }],
};
// The AI models page's state for a version, saved or draft, as the service gives it (config/ai_models.py `state`):
// each tier, each job and the classifiers as a place with what it may take, and what can be replaced. Haiku is going
// away, so a version that still names it is offered Sonnet in its place.
type ModelsDocument = { router: { tiers: Record<string, any>[]; classifier: Record<string, any> }; jobs: Record<string, { profile?: string; models: string[] }> };
const PAIR = /^harness:([^/]+)\//;
const CHOICES: Record<string, { name: string; older: boolean }[]> = {
  completions: [{ name: OPUS, older: false }, { name: SONNET, older: false }, { name: OLD_SONNET, older: true }],
  embedding: [{ name: EMBEDDING, older: false }],
  speech: [{ name: VOICE, older: false }],
  classification: [{ name: "openai-decisions", older: false }, { name: OPUS, older: false }, { name: SONNET, older: false }],
};
function modelsState(document: ModelsDocument) {
  const classifier = document.router.classifier;
  const places = [
    ...document.router.tiers.map((tier) => ({
      at: `tier:${tier.name}`, name: `${tier.name.charAt(0).toUpperCase()}${tier.name.slice(1)} tasks`, does: tier.description ?? "", kind: "completions",
      models: (tier.models as string[]).map((model) => model.replace(PAIR, "")), profile: tier.profile ?? PAIR.exec(tier.models[0] ?? "")?.[1] ?? "pi-lean",
      many: true, optional: false, choices: CHOICES.completions,
    })),
    ...AI_MODEL_JOBS.jobs.map((job) => ({
      at: `job:${job.key}`, name: job.name, does: job.does, kind: job.catalog, models: document.jobs[job.key]?.models ?? [], profile: document.jobs[job.key]?.profile ?? null,
      many: job.many, optional: job.optional, replace_only: job.key === "similar_goals", choices: CHOICES[job.catalog],
    })),
    {
      at: "classifier", name: "Classifiers", does: "Read each task and say which kind it is. Muxxy tries them in order", kind: "classification",
      models: [classifier, ...(classifier.fallbacks ?? [])].filter((entry) => entry.engine && entry.engine !== "none").map((entry) => (entry.model ? `${entry.engine}:${entry.model}` : entry.engine)),
      profile: null, many: true, optional: true, choices: CHOICES.classification,
    },
  ];
  const uses = places.filter((place) => place.models.includes(HAIKU)).map((place) => ({ at: place.at, name: place.name }));
  const price = { input_per_1m: "2", output_per_1m: "10" };
  const offers = uses.length
    ? [{ model: HAIKU.split(":")[1], provider: "anthropic", names: [HAIKU], to: SONNET.split(":")[1], swap: { [HAIKU]: SONNET }, price, to_price: price, costs: "same", used_by: uses, keeps: [], standing: "deprecated", sunset_date: "2027-03-01", choices: [], saves_alone: uses.some((use) => use.at === "job:similar_goals") }]
    : [];
  return { places, problems: [], warnings: [], offers, replace_all: uses.length ? { [HAIKU]: SONNET } : {} };
}
// A draft as a save would store it: each model of a swap replaced, and a tier sent with its one profile and its models
// alone written as the pairs the service stores.
function storedDraft(document: ModelsDocument, swap: Record<string, string> = {}): ModelsDocument {
  const text = Object.entries(swap).reduce((all, [old, now]) => all.split(old).join(now), JSON.stringify(document));
  const swapped = JSON.parse(text) as ModelsDocument;
  const tiers = swapped.router.tiers.map(({ profile, ...tier }) => (profile ? { ...tier, models: (tier.models as string[]).map((model) => `harness:${profile}/${model.replace(PAIR, "")}`) } : tier));
  // A classifier names its engine and its model apart.
  const replaced = (entry: Record<string, any>) => {
    const [engine, model] = (swap[`${entry.engine}:${entry.model}`] ?? "").split(":");
    return engine ? { ...entry, engine, model } : entry;
  };
  const { fallbacks, ...first } = swapped.router.classifier;
  const classifier = { ...replaced(first), ...(fallbacks ? { fallbacks: fallbacks.map(replaced) } : {}) };
  return { ...swapped, router: { ...swapped.router, tiers, classifier } };
}
const BASH_ALLOW = ["cd", "pwd", "ls", "cat", "head", "tail", "wc", "grep", "rg", "find", "git", "uv", "npm", "make"];
const PROFILES = {
  profiles: {
    "pi-lean": { image: null, tools: ["read", "write", "edit", "ls", "find", "grep", "bash"], max_turns: 80, max_minutes: 45, resources: { cpu: 2, memory_gb: 6 }, skills: ["no-ai-slop2", "speak-simply"], bash_allow: BASH_ALLOW },
    "pi-careful": { image: null, tools: ["read", "write", "edit", "ls", "find", "grep", "bash"], max_turns: 200, max_minutes: 120, resources: { cpu: 2, memory_gb: 6 }, skills: ["no-ai-slop2", "speak-simply"], bash_allow: BASH_ALLOW },
    "pi-review": { image: null, tools: ["read", "ls", "find", "grep", "bash", "submit_review"], max_turns: 60, max_minutes: 30, resources: { cpu: 2, memory_gb: 6 }, skills: ["no-ai-slop2"], bash_allow: BASH_ALLOW },
    "pi-plan": { image: null, tools: ["read", "ls", "find", "grep", "bash", "create_issue"], max_turns: 60, max_minutes: 30, resources: { cpu: 2, memory_gb: 6 }, skills: ["no-ai-slop2"], bash_allow: BASH_ALLOW },
  },
};
const SKILLS = {
  skills: {
    "no-ai-slop2": { description: "Checks written text for filler and the patterns of machine writing.", source: { kind: "shipped", locked: true }, files: { "SKILL.md": "# no-ai-slop2\n" } },
    "speak-simply": { description: "Rewrites text in short sentences and plain words.", source: { kind: "shipped", locked: true }, files: { "SKILL.md": "# speak-simply\n" } },
  },
};
const KINDS: [string, string, string][] = [
  ["ai_models", "AI models", "Every model Muxxy uses, by job, and the models it may use."],
  ["tiers", "Router tiers", "Which profile and model a task runs on, by how hard it is."],
  ["profiles", "Harness profiles", "What an agent may use and how long it may run."],
  ["repos", "Repositories", "The repositories goals may change."],
  ["trackers", "Issue trackers", "Where goals find their issues."],
  ["skills", "Skills", "Instructions an agent loads for a kind of work."],
  ["planning", "Planning", "How the planner plans a goal and talks to you."],
  ["task_policy", "Task policy", "Limits on running tasks: how many at once, what they may spend, and who reviews them."],
  ["system_health", "System health", "How Muxxy files and fixes its own defects, and what those fixes may spend."],
  ["trust", "Trust", "When a Muxxy dev's changes to Muxxy's own repo merge with no second person."],
  ["other_harnesses", "Other harnesses", "The coding harnesses the Costs page compares Muxxy with: the model each one runs and what its seats cost."],
  ["machine_prices", "Machine prices", "The servers Muxxy can run on and what each costs per hour, for the Scale and cost page."],
];
// The Advanced settings saved: auto-scaling is on, with room for two added servers.
const ADVANCED = { autoscale: true, added_servers_month_usd: 600 };
const DOCUMENTS: Record<string, Record<string, unknown>> = { ai_models: AI_MODELS, profiles: PROFILES, skills: SKILLS, advanced: ADVANCED };
// A kind's versions, newest first: the AI models have an edit over the seed, every other kind only its seed.
function configVersions(kind: string) {
  const seed = { kind, version: 1, document: DOCUMENTS[kind] ?? {}, edited_by: "seed", note: null, origin: "seed", rolled_back_from: null, created_at: "2026-11-07T23:00:00Z" };
  if (kind !== "ai_models") return [seed];
  return [{ ...seed, version: 2, document: AI_MODELS, edited_by: "operator@example.com", note: "Review pull requests with a second model after the first", origin: "edit", created_at: NOW }, { ...seed, document: { ...AI_MODELS, jobs: { ...AI_MODELS.jobs, pr_review: { profile: "pi-review", models: [OPUS] } } } }];
}

// The sysadmin's pages: the console's users and how much each uses Muxxy, the invite, the public pages, the
// deploy that runs, the problems the services logged, their log lines and the reviewers' record.
const USERS = [
  { email: "operator@example.com", role: "admin", status: "active", invited_by: "edge", first_name: "Olive", invited_at: "2026-11-01T10:00:00Z", last_sign_in_at: NOW },
  { email: "pat.lee@example.com", role: "user", status: "active", invited_by: "operator@example.com", first_name: "Pat", invited_at: "2026-11-11T10:00:00Z", last_sign_in_at: "2026-12-01T16:30:00Z" },
  { email: "sam.ortiz@example.com", role: "user", status: "invited", invited_by: "operator@example.com", first_name: null, invited_at: "2026-11-28T10:00:00Z", last_sign_in_at: null },
  { email: "dana.kim@example.com", role: "muxxy_dev", status: "active", invited_by: "operator@example.com", first_name: "Dana", invited_at: "2026-11-12T10:00:00Z", last_sign_in_at: "2026-12-01T18:05:00Z", trust_level: "trusted", trust_share: 80 },
  { email: "lee.park@example.com", role: "muxxy_dev", status: "active", invited_by: "operator@example.com", first_name: "Lee", invited_at: "2026-11-20T10:00:00Z", last_sign_in_at: "2026-12-01T09:10:00Z", trust_level: "new", trust_share: null },
];
// A Muxxy dev's trust record, as the sysadmin reads it (planner/trust_api.py): one change of each outcome, one merged
// with no review and one marked as reverted.
const TRUST_ENTRIES = [
  { id: 9, outcome: "sent_back", task_id: "t-26", title: "Show the plan's cost before it starts", change: "https://github.com/o/r/pull/26", why: "spot_check", reason: "The total is wrong when a task has no size", decided_by: "operator@example.com", yolo: false, at: "2026-12-01T15:00:00Z", counts: true },
  { id: 8, outcome: "approved", task_id: "t-25", title: "Name the repo on each need", change: "https://github.com/o/r/pull/25", why: "spot_check", reason: "", decided_by: "operator@example.com", yolo: false, at: "2026-11-30T15:00:00Z", counts: true },
  { id: 7, outcome: "approved", task_id: "t-24", title: "Read a tracker's statuses once per page", change: "https://github.com/o/r/pull/24", why: "not_trusted", reason: "", decided_by: "pat.lee@example.com", yolo: false, at: "2026-11-28T15:00:00Z", counts: true },
  { id: 6, outcome: "approved", task_id: "t-23", title: "Keep a filter in the address", change: "https://github.com/o/r/pull/23", why: "not_trusted", reason: "", decided_by: "operator@example.com", yolo: true, at: "2026-11-26T15:00:00Z", counts: true },
  { id: 5, outcome: "approved", task_id: "t-22", title: "Say which check failed on a stopped task", change: "https://github.com/o/r/pull/22", why: "new_dev", reason: "", decided_by: "operator@example.com", yolo: false, at: "2026-11-24T15:00:00Z", counts: true },
];
const TRUST_CHANGES = [
  { change: "https://github.com/o/r/pull/27", task_id: "t-27", title: "Sort the invites by date", reviewed_by: null, merged_at: "2026-12-02T09:00:00Z", reverted: false },
  { change: "https://github.com/o/r/pull/25", task_id: "t-25", title: "Name the repo on each need", reviewed_by: "operator@example.com", merged_at: "2026-11-30T15:20:00Z", reverted: false },
  { change: "https://github.com/o/r/pull/24", task_id: "t-24", title: "Read a tracker's statuses once per page", reviewed_by: "pat.lee@example.com", merged_at: "2026-11-28T15:20:00Z", reverted: false },
  { change: "https://github.com/o/r/pull/23", task_id: "t-23", title: "Keep a filter in the address", reviewed_by: "operator@example.com", merged_at: "2026-11-26T15:20:00Z", reverted: false },
  { change: "https://github.com/o/r/pull/22", task_id: "t-22", title: "Say which check failed on a stopped task", reviewed_by: "operator@example.com", merged_at: "2026-11-24T15:20:00Z", reverted: false },
];
const trustRecord = (email: string) => {
  const dev = USERS.find((user) => user.email === email);
  if (!dev?.trust_level) return undefined;
  const reviewed = dev.trust_level !== "new";
  return { email, level: dev.trust_level, share: dev.trust_share, bar: 80, entries: reviewed ? TRUST_ENTRIES : [], changes: reviewed ? TRUST_CHANGES : [] };
};

// A Muxxy dev's change to Muxxy's own repo that waits for this reader, and what its task's page reads of it (Task API
// approval_api.py). No list holds the task: a test opens its page.
const WAITING_PR = "https://github.com/o/r/pull/30";
const WAITING_HEAD = "9f3c1ab7d2e4";
const waitingTask = () => ({
  id: "t-9", external_ref: "github:o/r#9", title: "Show each goal's cost on the board", status: "ready", shown: "needs_approval", waiting_on: null, status_reason: null, pr_url: WAITING_PR, head_sha: WAITING_HEAD,
  repo: "o/r", task_type: "feature", cancel_requested: false, goal_id: null, acceptance_checks: ["make test"], created_at: NOW, updated_at: NOW, max_usd: "10.00", depends_on: [], mine: false, access: "read",
  approval: { waits: true, sent_back: false, needs: "sysadmin", why: "new_dev", yolo: false, presses: ["yolo", "merge", "review", "send_back"], merges: false },
  standing: { owner: "operator", situation: "held_for_approval", reason: "The change waits for a sysadmin's approval.", ask: "Read Muxxy's review, then approve it or send it back.", since: NOW, checked_at: NOW, attempts: 0, last_error: null, moves: ["merge", "open_pull_request", "cancel"], recommended: "merge" },
});
const WAITING_CHANGE = {
  task_id: "t-9", state: "waits", needs: "sysadmin", why: "new_dev", authors: ["dana.kim@example.com"], pr_url: WAITING_PR, head_sha: WAITING_HEAD, read_now: true,
  files: [
    { path: "console/src/features/goals/Board.tsx", previous_path: null, status: "modified", additions: 41, deletions: 9 },
    { path: "console/src/features/goals/Board.test.tsx", previous_path: null, status: "modified", additions: 38, deletions: 0 },
  ],
  lines_added: 79, lines_removed: 9, protected_files: [], checks: { state: "passed", failed: [], missing: [] }, waits_since: NOW, approved: null, sent_back: null,
  review: { round: 1, verdict: "clean", summary: "Each box on the board shows what its task has cost. The figure comes from the row the board already reads.", findings: [], head_sha: WAITING_HEAD, created_at: NOW },
  security_review: null, presses: ["yolo", "merge", "review", "send_back"],
};
const USER_STATS = {
  totals: { users: 3, signed_in: 2, open_goals: 2, running_tasks: 1, spent_usd: "48.20" },
  capacity: { sandboxes_in_use: 3, sandboxes: 8, waiting_for_sandbox: 1 },
  system: { goals: 2, open_goals: 1, tasks: 3, running_tasks: 0, spent_usd: "4.10" },
  users: [
    { email: "operator@example.com", role: "admin", status: "active", invited_at: "2026-11-01T10:00:00Z", last_sign_in_at: NOW, goals: 12, open_goals: 2, tasks: 31, running_tasks: 1, spent_usd: "44.10", key_providers: ["anthropic", "openai"], github_login: "operator" },
    { email: "pat.lee@example.com", role: "user", status: "active", invited_at: "2026-11-11T10:00:00Z", last_sign_in_at: "2026-12-01T16:30:00Z", goals: 1, open_goals: 0, tasks: 4, running_tasks: 0, spent_usd: "4.10", key_providers: ["anthropic"], github_login: "patlee" },
    { email: "sam.ortiz@example.com", role: "user", status: "invited", invited_at: "2026-11-28T10:00:00Z", last_sign_in_at: null, goals: 0, open_goals: 0, tasks: 0, running_tasks: 0, spent_usd: "0.00", key_providers: [], github_login: null },
  ],
};
const INVITE = {
  subject: "{inviter} invited you to Muxxy",
  body: "## {inviter} invited you to Muxxy\n\nYou state a goal, and Muxxy turns it into pull requests on your repos.\n\n**After you sign in, open Settings:**\n\n1. **Connect GitHub.** So your goals work in your repos.\n2. **Add a model key.** Your keys pay for your work.\n\n{button}\n",
  shipped: true, saved_by: null, saved_at: null, placeholders: ["inviter", "inviter-firstname", "email", "link", "button"],
};
const PUBLIC_PAGES = {
  max_chars: 20000,
  pages: [
    { name: "privacy", title: "Privacy policy", path: "/privacy", body: "# Privacy policy\n\nMuxxy keeps your email address and the goals you write, and nothing else about you.\n", shipped: true, saved_by: null, saved_at: null },
    { name: "terms", title: "Terms of service", path: "/terms", body: "# Terms of service\n\nYou are responsible for the repositories you connect and the work you merge.\n", shipped: false, saved_by: "operator@example.com", saved_at: NOW },
  ],
};
const DEPLOYED = { version: "1.0.0", commit: "abc1234def5678", revision: "mh-edge-00042-xyz" };
const CLOUD = { project: "example-project", region: "us-central1", zone: "us-central1-a" };
const problem = (more: Record<string, unknown>) => ({
  signature: "sig-cap", service: "planner", logger: "meta_harness.planner", level: "ERROR", path: "src/meta_harness/planner/updates.py", line: 42,
  message: "goal g-1 reached its cap of 60 updates", kind: "defect", kind_chosen: false, priority: "high", state: "suggested", applies: true, applies_reason: "",
  first_seen: "2026-12-01T08:00:00Z", last_seen: NOW, counts: { hour: 2, day: 43, week: 43 }, tasks: [], tasks_usd: "0.00", goals: ["g-1"], under: "", dismissed: null,
  search: "reached its cap of 60 updates", summary: "The planner stopped writing updates for one goal once it reached its cap, so its page shows an old update.", next_step: "File it as an issue, so a goal can raise the cap or end the updates sooner.",
  attention: true, buttons: ["file_issue", "dismiss", "open_logs"], recommended: "file_issue", why_first: "It is a defect seen 43 times today.", standing: "Suggested for an issue",
  trend: { points: [0, 0, 3, 8, 12, 20], fix_at: null, word: "rising", tone: "attention", rates: "20 in the last 6 hours, up from 12" },
  held: "", issue: null, filing_error: "", filing_waits: false, goal_id: "", goal_ended: null, fix: null,
  regressed: { count: 0, at: null, seen: 0 }, refiled: "", fix_error: "", ...more,
});
const HEALTH = {
  repo: "o/r", suggestions: true, quiet: [], kinds: ["outage", "setup", "work", "defect"], dismiss_for: ["day", "week", "good"],
  filing: { mode: "ask", off_because: "" }, titles: { "g-1": "Held goal", "t-1": "Held failed task" }, summaries_wait: { why: "", config: "" },
  problems: [
    problem({}),
    problem({
      signature: "sig-permission", kind: "setup", priority: "normal", state: "seen", message: "the GitHub App lacks the workflows permission on o/r", goals: [], attention: false,
      buttons: ["open_fix", "open_logs"], recommended: "open_fix", standing: "", summary: "", next_step: "", trend: undefined,
      cause: { key: "app-permission", title: "The GitHub App cannot change workflow files", remedy: "Give the GitHub App the workflows permission on the repo." },
      open_fix: { label: "Open the GitHub App's settings", href: "https://github.com/settings/installations" },
    }),
  ],
};
// The Health page's Events part (health/event_checks.py): one line is not good and names its problem's card.
const HEALTH_EVENTS = {
  arrival: { good: true, at: NOW, says: "", signature: "", seconds: 0.3 },
  loss: { good: false, at: NOW, says: "events this service recorded were lost: 3 (task_created)", signature: "sig-permission" },
  changes: { good: true, at: NOW, says: "", signature: "" },
  passes: [
    { name: "goal turn", on: [], why: "It reads every goal at each turn.", by_event: 0, by_timer: 1240, last_ran: NOW, last_error: "" },
    { name: "label watch", on: ["config_changed", "goal_created"], why: "", by_event: 3, by_timer: 12, last_ran: NOW, last_error: "the tracker did not answer" },
  ],
};
// The Self-healing system (planner/self_healing.py): what New goal's card sets, with no open goal watching the label, so
// the card draws as a choice a sysadmin can pick.
const SELF_HEALING = { label: "mh:health", title: "Self-healing system", tracker: "github", project: "", repo: "o/r", goal: null };
const LOG_START = "2026-12-02T09:00:00Z";
const LOGS = {
  units: ["mh-planner", "mh-worker", "mh-edge"], next: null, start: LOG_START, end: null,
  entries: [
    { time: NOW, service: "mh-planner", severity: "ERROR", message: "goal g-1 reached its cap of 60 updates", entry: { insertId: "log-1", severity: "ERROR", jsonPayload: { message: "goal g-1 reached its cap of 60 updates" } } },
    { time: "2026-12-02T09:40:00Z", service: "mh-worker", severity: "WARNING", message: "retrying the code host after a 502 from GitHub", entry: { insertId: "log-2", severity: "WARNING" } },
  ],
};
const REVIEWERS = [
  { reviewer: `harness:pi-review/${OPUS}`, rounds: 14, findings: 22, fixed: 15, not_fixed: 2, dismissed: 3, never_judged: 2, cost_usd: "18.40" },
  { reviewer: `harness:pi-review/${SONNET}`, rounds: 9, findings: 11, fixed: 7, not_fixed: 1, dismissed: 2, never_judged: 1, cost_usd: "6.75" },
];

// What the work cost over the days asked, a series for each value of what it is grouped by.
const SERIES: Record<string, string[]> = { model: [OPUS, SONNET], source: ["model", "cloud"], kind: ["task", "review", "planning"], goal: ["g-1", "g-2"], repo: ["o/r"] };
function costs(q: URLSearchParams) {
  const buckets = daysOf(q.get("from"), q.get("to"));
  const groupBy = q.get("group_by") ?? "source";
  const series = (SERIES[groupBy] ?? ["model"]).map((key, n) => {
    const usd = buckets.map((_, day) => Math.round(((day % 3) + 1) * (n ? 1.15 : 3.4) * 100) / 100);
    return { key, usd, total: Math.round(usd.reduce((a, b) => a + b, 0) * 100) / 100 };
  });
  const totals = buckets.map((_, day) => Math.round(series.reduce((sum, s) => sum + s.usd[day], 0) * 100) / 100);
  const total = Math.round(totals.reduce((a, b) => a + b, 0) * 100) / 100;
  return {
    from: buckets[0], to: buckets[buckets.length - 1], bucket: "day", group_by: groupBy, buckets, series, totals,
    trend: buckets.length > 1 ? { slope: 0.21, start: totals[0], end: totals[totals.length - 1] } : null,
    total, daily_average: Math.round((total / Math.max(buckets.length, 1)) * 100) / 100, previous_total: Math.round(total * 0.8 * 100) / 100, change_percent: 25, projected_month: Math.round((total / Math.max(buckets.length, 1)) * 30), delivered: 3, per_delivered: Math.round((total / 3) * 100) / 100,
    rates: { total: 0.21, daily_average: 0.03, projected_month: 0.9, per_delivered: -0.4 },
    top_tasks: [{ task_id: "t-1", title: "Held failed task", usd: 6.8 }, { task_id: "t-2", title: "Held unresolved task", usd: 3.4 }],
    labels: { "g-1": "Held goal", "g-2": "Held stalled goal" },
    choices: { source: ["cloud", "model"], kind: ["planning", "review", "task"], goal: ["g-1", "g-2"], repo: ["o/r"], model: [OPUS, SONNET], operator: USERS.map((u) => u.email) },
    sources: {
      model: { configured: true, note: "What model calls cost, from each run's grant." },
      cloud: { configured: true, harvested_at: NOW, note: "The Google Cloud bill, by service." },
    },
    scope: "all", marks: [], hourly: null,
  };
}
function harnesses(q: URLSearchParams) {
  const days = daysOf(q.get("from"), q.get("to"));
  const daily = (per: number) => days.map((_, n) => Math.round(per * ((n % 2) + 1) * 100) / 100);
  const sum = (list: number[]) => Math.round(list.reduce((a, b) => a + b, 0) * 100) / 100;
  const muxxy = daily(4.5);
  const harness = (name: string, plan: string, model: string, seats: number, seat: string, per: number) => {
    const spent = daily(per);
    return { name, plan, model, seats, seat_month_usd: seat, daily: spent, total: sum(spent), more: Math.round((sum(spent) / sum(muxxy) - 1) * 10000) / 10000 };
  };
  return {
    from: days[0], to: days[days.length - 1], asked_to: days[days.length - 1], days, users: 3, cloud_connected: true, marks: [],
    muxxy: { daily: muxxy, total: sum(muxxy), ai: Math.round(sum(muxxy) * 0.7 * 100) / 100, cloud: Math.round(sum(muxxy) * 0.3 * 100) / 100 },
    harnesses: [
      harness("Claude Code", "Claude Enterprise", OPUS, 20, "20.00", 13.2),
      harness("Codex", "ChatGPT Enterprise", "openai-responses:gpt-6.1-sol", 2, "20.00", 3.1),
    ],
  };
}
// What Muxxy costs with a number of added servers, each with 7 task sandboxes beside the main server's 8, and $188 per
// month of AI and other cloud.
const scaleCost = (servers: number) => {
  const servers_per_month = Math.round((542.57 + 278.82 * servers) * 100) / 100;
  const per_month = servers_per_month + 188.48;
  return { servers, slots: 8 + 7 * servers, servers_per_month, per_month, per_task: Math.round((per_month / 30.4 * 7 / 23) * 100) / 100 };
};
// 28 days of demand, the first 5 with no record, and two that wanted 14 task sandboxes: one before the added servers, when
// the main server alone ran 8, and one after.
const scaleDays = Array.from({ length: 28 }, (_, n) => {
  const recorded = n >= 5;
  const wanted = !recorded ? 0 : n === 16 || n === 22 ? 14 : (n * 5) % 9;
  const slots = n <= 12 ? 12 : n < 20 ? 8 : 22;
  const day = new Date(Date.UTC(2026, 10, 4 + n)).toISOString().slice(0, 10);
  return { day, recorded, demand: wanted, alive: Math.min(wanted, slots), waiting: Math.max(wanted - slots, 0), slots, waited_minutes: wanted > slots ? 34 : 0 };
});
const cameFrom = scaleDays.filter((d) => d.demand === 14).map((d) => ({ day: d.day, demand: d.demand }));
const GB = 1024 ** 3;
const SCALE_NOW = { sandboxes: 4, limit: 22, waiting: 2, longest_wait_since: new Date(Date.now() - 245_000).toISOString(), tasks_in_flight: 9, drain: { by: "deploy", why: "a deploy replaces the main server", since: "2026-12-01T15:00:00Z", until: null } };
// Three servers: one ready, one that takes no run and one being removed. The first task's second task sandbox checks
// its repo's default branch, and two runs wait.
const IN_SANDBOX = ["Export the report as CSV", "Read the time zone from the profile", "Retry a failed upload", "Name the owner on each row", "Sort the list by date"];
function scaleServers(all: ReturnType<typeof tasks>) {
  const since = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
  const run = (n: number, minutes: number, more: { base_check?: boolean; waits?: boolean } = {}) => {
    const status = more.waits ? "queued" : "running";
    // A task with two task sandboxes has run since the first of them.
    const runs = { run_seconds: 0, running_since: more.waits ? null : since(n ? minutes : 64) };
    const task = { ...all[0], id: `t-1${n}`, external_ref: `github:o/r#1${n}`, title: IN_SANDBOX[n], status, shown: status, status_reason: null, pr_url: null, standing: null, ...runs };
    return { run_id: more.base_check ? `${task.id}-base` : `${task.id}:run-1`, since: since(minutes), task, owner: ["Ada", "Grace"][n % 2], base_check: !!more.base_check };
  };
  const server = (name: string, room: number, state: string, runs: ReturnType<typeof run>[], why = "") => ({ key: name === "Main server" ? "control" : name.replace("Server ", "mh-server-"), name, machine_type: "e2-highmem-8", usd_per_month: 278.82, room, state, why, in_use: runs.length, runs });
  return {
    servers: [
      { ...server("Main server", 8, "ready", [run(0, 64), run(0, 61, { base_check: true }), run(1, 12)]), machine_type: "e2-highmem-16", usd_per_month: 542.57 },
      server("Server 1", 7, "not_ready", [], "its disk is almost full"),
      server("Server 2", 7, "finishing", [run(2, 131)]),
    ],
    waiting: [run(3, 4, { waits: true }), run(4, 1, { waits: true })],
    waiting_total: 2,
  };
}
const SCALE = {
  demand: {
    days: scaleDays, slots_needed: 14, spare_percent: 15, slots_with_spare: 17, came_from: cameFrom.map((d) => d.day), minutes: 10, repeat_days: 2, days_read: 28, days_recorded: 23,
    marks: [
      { at: "2026-11-16T17:37:00Z", machine_type: "e2-highmem-16", slots: 8, label: "e2-highmem-16, 8 task sandboxes", short: "e2-highmem-16", change: "n2-standard-48, 12 task sandboxes to e2-highmem-16, 8 task sandboxes" },
      { at: "2026-11-24T12:00:00Z", machine_type: "e2-highmem-16", slots: 22, label: "3 servers, 22 task sandboxes", short: "3 servers", change: "1 server, 8 task sandboxes to 3 servers, 22 task sandboxes" },
    ],
  },
  // The last 7 of those days: 14 wanted at the busiest, of the 22 there are now, and more free each day since.
  headroom: { percent: 36.36, busiest: 14, room: 22, days: 7, low: false, per_day: 6.01 },
  memory: { runs: 2400, most_bytes: 2.9 * GB, kept_bytes: 8 * GB, at_limit: 3 },
  resizes: [
    { at: "2026-12-01T12:00:00Z", added: [], removed: ["Server 2"], machine_type: "e2-highmem-16", from_machine_type: "e2-highmem-16", slots: null, asked_by: "auto-scaling", outcome: null, tries: 0 },
    { at: "2026-11-30T12:00:00Z", added: ["Server 3"], removed: [], machine_type: "e2-highmem-16", from_machine_type: "e2-highmem-16", slots: null, asked_by: "ada@example.com", outcome: "failed", tries: 3 },
    { at: "2026-11-24T12:00:00Z", added: ["Server 1", "Server 2"], removed: [], machine_type: "e2-highmem-16", from_machine_type: "e2-highmem-16", slots: 22, asked_by: "ada@example.com", outcome: "done", tries: 1 },
    { at: "2026-11-16T17:37:00Z", added: [], removed: [], machine_type: "e2-highmem-16", from_machine_type: "n2-standard-48", slots: 8, asked_by: "ada@example.com", outcome: "done", tries: 1 },
  ],
  from: "2026-11-25", to: "2026-12-01", cloud_connected: true, ai_usd: 420, cloud_usd: 164, compute_engine_usd: 121, delivered: 23, region: "us-central1",
  deploys_url: "https://github.com/o/r/actions/workflows/deploy.yml",
  // Auto-scaling is on, and Server 2 goes once the task on it ends.
  autoscale: {
    on: true, limit: 600, up_to: 2, waits: "removing", more: 1, goes: [{ key: "mh-server-2", name: "Server 2" }], comes: [], tasks: 1, after: null, tries: 0, raise_to: null,
    needed: 14, days_read: 28, can_run: 22, usd_per_month: 1100.21, server: { machine_type: "e2-highmem-8", slots: 7, usd_per_month: 278.82 }, room_for_one: false,
  },
  // The $600 limit holds the two there are, and the work needs one.
  by_servers: { rows: [0, 1, 2].map(scaleCost), now: scaleCost(2), pick: 1, other_per_month: 188.48, unpriced: "" },
};

// The Performance page's key numbers and each goal's cost.
function performance(q: URLSearchParams) {
  const both = (average: number, median: number, count: number) => ({ average, median, count });
  return {
    since: q.get("from") ?? NOW.slice(0, 10), until: q.get("to") ?? NOW.slice(0, 10), first_record: "2026-11-01", tasks: 12, merged: 9,
    cost_per_task: both(5.67, 4.5, 12), cost_per_pull_request: both(6.25, 5, 10), cost_per_goal: both(34, 30, 2), dollar_hours_per_completed_task: both(2.35, 1.5, 9),
    tries_to_green: both(1.4, 1, 9), first_try_green: { rate: 0.6667, count: 6, of: 9 }, total_usd: "68.00", wasted_usd: "11.00", review_loop_usd: "20.00", planning_usd: "6.00", hours: 14.5,
  };
}
const GOAL_COSTS = {
  kinds: ["planning", "task", "review", "fix", "writing"],
  goals: [
    { goal_id: "g-1", title: "Held goal", status: "active", total: 40, parts: { planning: 3, task: 28, review: 6, fix: 3 } },
    { goal_id: "g-2", title: "Held stalled goal", status: "stalled", total: 12, parts: { planning: 2, task: 10 } },
  ],
};

// The goal types as the planner serves them, each with its card in New goal's step 1.
const GOAL_TYPES = [
  { name: "issues", label: "Issues that already exist", says: "Muxxy works on open issues as they are.", stages: ["plan", "build"], may_stop_after: ["plan", "build"], comes_from: "issues", sysadmin: false },
  { name: "spec", label: "A document", says: "Muxxy reviews a document, improves it, plans it into tasks and builds them.", stages: ["review", "improve", "plan", "build"], may_stop_after: ["review", "improve", "plan", "build"], comes_from: "document", sysadmin: false },
  { name: "describe", label: "I'll describe it", says: "A planner splits your description into tasks.", stages: ["plan", "build"], may_stop_after: ["plan", "build"], comes_from: "description", sysadmin: false },
  { name: "watch", label: "Watch a label", says: "Muxxy takes in each open issue with a label, now and later.", stages: ["plan", "build"], may_stop_after: ["build"], comes_from: "watch", sysadmin: false },
  { name: "self_healing", label: "Self-healing system", says: "Muxxy fixes the problems System health finds.", stages: ["plan", "build"], may_stop_after: ["build"], comes_from: "system_health", sysadmin: true },
];

// One GET's answer in a world; undefined for a path this test has no fixture for, which is answered 404.
export function answer(world: World, url: URL): unknown {
  const path = url.pathname;
  const q = url.searchParams;
  const all = tasks(world);
  if (path === "/v1/me") return { identity: "operator@example.com", roles: ["operator", "admin"] };
  if (path === "/v1/conditions/everywhere") return { conditions: [], checked_at: NOW };
  if (path === "/v1/conditions") return { conditions: world === "outage" ? [CONDITION] : [], checked_at: NOW };
  if (path === "/v1/outside") return { down: world === "outage" ? [DOWN] : [], checked_at: NOW };
  if (path === "/v1/kill-switch") return { engaged: false, draining: false, changed_by: "x", reason: null, changed_at: NOW, running: 0 };
  if (path === "/v1/version") return { version: "1.0.0", commit: "abc1234" };
  if (path === "/v1/version/gateway") return { gateway: "3.2.0", library: "4.22.0" };
  // The planner serves held work apart from what needs a person (needs.py): in an outage, every need here is
  // about held work, so it is served as waiting, with the system that holds it.
  if (path === "/v1/needs") return world === "outage" ? { needs: [], waiting: needs(world).map((n) => ({ ...n, key: `waiting:${n.key}`, asks: "", held_by: SYSTEM })) } : { needs: needs(world) };
  if (path === "/v1/me/settings") return { appearance: "light", notifications: false, planner: { repos: [], modality: "fix", latitude: null, max_usd: null, auto_merge: false }, overrides: { voice: { tone: null, detail: null }, budgets: { small: null, medium: null, large: null }, planning: { max_usd: null, max_unasked_usd: null } } };
  if (path === "/v1/me/defaults") return { voice: { tone: "casual", detail: "low" }, budgets: {}, planning: {}, max_task_usd: "100.00" };
  // The header's Talk button reads this on every page: a model is chosen for talking, and this person has its key.
  if (path === "/v1/me/talk/log") return { conversations: [] };
  if (path === "/v1/me/talk") return { enabled: true, chosen: true, providers: [{ provider: "openai", name: "OpenAI", set: true }] };
  // Every page reads the person's notices for a celebration (features/celebrate): none is due here.
  if (path === "/v1/me/notices") return { notices: [] };
  if (path === "/v1/me/keys") return { enabled: true, keys: [{ provider: "anthropic", name: "Anthropic", set: true, needed: true, hint: "", set_at: NOW }] };
  if (path === "/v1/github/connection") return { enabled: true, why_off: null, state: "connected", connected: true, login: "operator", scopes: "repo", workflows: true, connected_at: NOW, owners: [] };
  if (path === "/v1/repos/reachable") return { repos: [], owners: [], chosen: [], stale: false, why: null };
  if (path === "/v1/me/connections") return { connections: [] };
  // Settings shows the address an AI app connects at.
  if (path === "/auth/config") return { google_client_id: null, mcp_address: "https://muxxy.example.com/mcp" };
  if (/^\/v1\/tasks\/t-\d\/spend$/.test(path)) return { task_id: "t-1", max_usd: "10.00", runs: [], totals: { usd: "0.00", by_kind: {}, runs: 0, turns: 0, input_tokens: 0, cached_input_tokens: 0, output_tokens: 0 } };
  if (path === "/v1/trackers") return { trackers: [] };
  // The locale every page writes numbers, money and dates in (components/DisplayLocale.tsx).
  if (path === "/v1/display") return { locale: "en-US", time_zone: "America/Chicago" };
  if (path === "/v1/tasks/t-9") return waitingTask();
  if (path === "/v1/tasks/t-9/approval") return WAITING_CHANGE;
  if (path === "/v1/me/trust") return { level: "reviewed" };
  const record = /^\/v1\/admin\/users\/([^/]+)\/trust$/.exec(path);
  if (record) return trustRecord(decodeURIComponent(record[1]));
  if (path === "/v1/tasks") {
    const statuses = (q.get("status") ?? "").split(",").filter(Boolean);
    const has = q.get("has_it");
    // ids: only these tasks, as the list of needs names them (the Task API's ids).
    const ids = q.get("ids");
    const named = ids === null ? null : ids.split(",").filter(Boolean);
    const found = all.filter((t) => (!statuses.length || statuses.includes(t.status)) && (!has || t.standing.owner === has) && (!q.get("goal_id") || t.goal_id === q.get("goal_id")) && (!named || named.includes(t.id)));
    return { tasks: found, total: found.length };
  }
  const task = /^\/v1\/tasks\/(t-\d)$/.exec(path);
  if (task) return all.find((t) => t.id === task[1]);
  if (/^\/v1\/tasks\/t-\d\/reviews$/.test(path)) return { rounds: [] };
  if (/^\/v1\/pulls\/t-\d\/checks$/.test(path)) return { repo: "o/r", number: 7, sha: "abc1234def", of: "pull_request", state: "failed", passed: 0, failed: ["ci"], total: 1, usual_seconds: 300, checks: [{ name: "ci", status: "completed", conclusion: "failure", started_at: NOW, completed_at: NOW, seconds: 5, usual_seconds: 300, url: null }] };
  if (path === "/v1/events") return { events: [], latest_position: 0, next_position: 0 };
  if (path === "/v1/goals") return world === "empty" ? { goals: [], total: 0 } : { goals: [goal(world), goal(world, "g-2", "stalled")], total: 2 };
  if (path === "/v1/goals/budget-ceiling") return { ceiling_usd: "100.00" };
  // The goal types, whose cards New goal's step 1 draws (planner/goal_types.py served).
  if (path === "/v1/goals/types") return { types: GOAL_TYPES };
  if (path === "/v1/goals/g-1") return world === "empty" ? undefined : goal(world);
  if (path === "/v1/goals/g-1/issues") return { issues: issues(world), states_checked_at: NOW, states_complete: true };
  // The lanes of the issue each task of the goal is for: it has a build, and no planning run on record.
  if (path === "/v1/goals/g-1/lanes") return { issue: { ref: "github:o/r#1", title: null }, task_id: null, runs: [], left: null };
  if (path === "/v1/goals/g-1/spend") return { usd: "4.00", tasks: [] };
  if (path === "/v1/goals/g-1/unstick") return world === "working" ? { moves: [{ task_id: "t-1", name: "Held failed task", step: "retry", does: "retry it" }], left: [] } : { moves: [], left: [] };
  if (path === "/v1/goals/g-1/acts-as") return { acts_as: "operator@example.com", login: "operator", state: world === "empty" ? "connected" : "broken", mine: true, can_take: false };
  // The planner's latest update, under which the panel lists what the goal needs, the plan's fix with its change lines.
  if (path === "/v1/goals/g-1/updates") {
    const update = { number: 3, headline: "Two tasks wait on you, and the plan has a fix to accept.", body: "The export task failed because its checks never started. Its review loop used its three fix rounds.", needs_you: [], next: "Once you decide, the next task starts.", created_at: NOW, plan_version: null };
    return { enabled: true, updates: world === "empty" ? [] : [update], needs: world === "outage" ? [] : needs(world), stale: false };
  }
  if (path === "/v1/goals/g-1/next-steps") return whatsLeft(world);
  if (path === "/v1/goals/g-1/plan") return { goal_id: "g-1", status: "stalled", planning_task_id: null, approved_at: null, plan: null };
  if (path === "/v1/goals/g-1/plan/versions") return { versions: [] };
  // What saving a change to the goal would do: taking o/r away leaves its unresolved task running there.
  if (path === "/v1/goals/g-1/change") {
    const repos = (q.get("repos") ?? "").split(",").filter(Boolean);
    const gone = repos.includes("o/r") ? [] : ["o/r"];
    const running = gone.length ? [{ task_id: "t-2", title: "Held unresolved task", repo: "o/r", status: "review_unresolved", pr_url: "https://github.com/o/r/pull/8" }] : [];
    return { removed: gone, added: repos.filter((r) => r !== "o/r"), running, not_started: [], plan: "now", why: null, planning_usd: "5.00", refused: repos.length ? [] : ["a goal needs at least one repo: pick one"] };
  }
  if (path === "/v1/performance") return performance(q);
  if (path === "/v1/costs") return costs(q);
  if (path === "/v1/costs/goals") return { from: q.get("from"), to: q.get("to"), ...GOAL_COSTS };
  if (path === "/v1/costs/harnesses") return harnesses(q);
  if (path === "/v1/costs/scale") return SCALE;
  if (path === "/v1/costs/scale/now") return SCALE_NOW;
  if (path === "/v1/costs/scale/servers") return scaleServers(all);
  if (path === "/v1/repos/available") return { repos: [{ name: "o/r", private: true }, { name: "o/docs", private: false }], install_urls: ["https://github.com/apps/muxxy/installations/new"] };
  // A repo is named in the path, so a read about the long repo the phone pass serves is answered too.
  if (/^\/v1\/repos\/[^/]+\/[^/]+\/checks$/.test(path)) return { repo: path.split("/").slice(3, 5).join("/"), checks: ["ci", "lint", "deploy"] };
  if (path === "/v1/config") {
    const kinds = KINDS.map(([kind, title, description]) => {
      const [active] = configVersions(kind);
      return { kind, title, description, version: active.version, edited_by: active.edited_by, created_at: active.created_at };
    });
    const advanced = { autoscale: { type: "switch", section: "runs", default: false }, added_servers_month_usd: { type: "whole_dollars", section: "runs", default: 300, least: "0", above: false, most: "1500" } };
    return { source: "db", max_sandboxes: 8, autoscale: true, advanced, kinds };
  }
  if (path === "/v1/config/models") return { models: [OPUS, SONNET, HAIKU].map((name) => ({ name, engine: name.split(":")[0], model: name.split(":")[1], status: "priced" })) };
  if (path === "/v1/config/catalog") return CATALOG;
  if (path === "/v1/config/ai-models") return { ...AI_MODEL_JOBS, version: 2, state: modelsState(AI_MODELS) };
  const kind = /^\/v1\/config\/(\w+)(\/versions)?$/.exec(path);
  // Only the kinds the AI models tab reads have a document here: a tab drawn over an empty one would show nothing.
  if (kind && DOCUMENTS[kind[1]]) return kind[2] ? { versions: configVersions(kind[1]) } : configVersions(kind[1])[0];
  if (path === "/v1/sysadmin/users") return USER_STATS;
  if (path === "/v1/admin/users") return { users: USERS };
  if (path === "/v1/admin/invite-domains") return { domains: ["example.com"] };
  if (path === "/v1/admin/invite-email") return INVITE;
  if (path === "/v1/admin/pages") return PUBLIC_PAGES;
  if (path === "/v1/admin/deploys") return DEPLOYED;
  if (path === "/v1/admin/cloud") return CLOUD;
  if (path === "/v1/admin/logs") return LOGS;
  if (path === "/v1/sysadmin/health") return HEALTH;
  if (path === "/v1/sysadmin/health/events") return HEALTH_EVENTS;
  if (path === "/v1/sysadmin/self-healing") return SELF_HEALING;
  if (path === "/v1/trackers/stuck-follow-ups") return { issues: [], unread: 0 };
  if (path === "/v1/reviewers") return { since: "2026-11-02", until: NOW.slice(0, 10), reviewers: REVIEWERS };
  if (path === "/v1/goals/g-1/left-out") return { issues: [] };
  if (path === "/v1/goals/g-1/removed") return { goal_id: "g-1", issues: [] };
  if (path === "/v1/limits") return { max_parallel: 4, max_sandboxes: 8 };
  if (path === "/v1/repos/health") return repos(world);
  if (path === "/v1/repos") return { repos: world === "empty" ? [] : [{ name: "o/r" }] };
  if (path === "/v1/activity") {
    return world === "empty"
      ? { days: 91, total: 0, left_out: 0, repos: [], prs: [] }
      : { days: 91, total: 1, left_out: 0, repos: [{ repo: "o/r", contributed_at: NOW, total: 1, left_out: 0 }], prs: [{ task_id: "t-2", latest_run_id: null, title: "Held unresolved task", repo: "o/r", pr_url: "https://github.com/o/r/pull/8", opened_at: NOW, state: "blocked", state_at: NOW, fix_rounds: 3 }] };
  }
  if (path === "/v1/activity/merged") {
    const today = NOW.slice(0, 10);
    const days = [2, 1, 0].map((back) => new Date(Date.parse(NOW) - back * 86_400_000).toISOString().slice(0, 10));
    return world === "empty"
      ? { total: 0, bucket: "day", from: today, to: today, buckets: [], repos: [] }
      : { total: 3, bucket: "day", from: days[0], to: today, buckets: days, repos: [{ repo: "o/r", total: 3, merged: [1, 0, 2] }] };
  }
  if (path === "/v1/sysadmin/users/activity") {
    if (url.searchParams.get("window") === "24h") {
      const totals = world === "empty" ? { open_goals: 0, open_prs: 0, created_prs: 0 } : { open_goals: 1, open_prs: 2, created_prs: 1 };
      const users = world === "empty" ? [] : [{ user: USERS[1].email, last_at: NOW, ...totals }];
      return { since: new Date(Date.parse(NOW) - 86400000).toISOString(), count: users.length, users, totals };
    }
    const today = NOW.slice(0, 10);
    const days = [2, 1, 0].map((back) => new Date(Date.parse(NOW) - back * 86_400_000).toISOString().slice(0, 10));
    const figures = [
      { key: "merged", label: "Pull requests merged", unit: "count", by_type: false },
      { key: "goals_started", label: "Goals started", unit: "count", by_type: true },
      { key: "documents_reviewed", label: "Documents reviewed", unit: "count", by_type: false },
      { key: "goals_met", label: "Goals met", unit: "count", by_type: false },
      { key: "tasks_run", label: "Tasks run", unit: "count", by_type: false },
      { key: "spend", label: "Spend", unit: "usd", by_type: false },
      { key: "active_users", label: "Active users", unit: "users", by_type: false },
    ];
    const goalTypes = [{ key: "issues", label: "Issues that already exist" }, { key: "spec", label: "A document" }];
    const zeros = [0, 0, 0];
    const values = (own: Record<string, number[]>) => ({ merged: zeros, goals_started: zeros, documents_reviewed: zeros, goals_met: zeros, tasks_run: zeros, spend: zeros, active_users: zeros, ...own });
    return world === "empty"
      ? { bucket: "day", from: today, to: today, buckets: [], figures, goal_types: goalTypes, users: [], trust: { bar: 80, trusted: 0, devs: [] } }
      : {
          bucket: "day", from: days[0], to: today, buckets: days, figures, goal_types: goalTypes,
          users: [
            { user: USERS[1].email, values: values({ merged: [1, 0, 2], goals_started: [1, 0, 0], tasks_run: [2, 1, 3], spend: [4.5, 1.2, 6], active_users: [1, 1, 1] }), by_type: { goals_started: { spec: [1, 0, 0] } } },
            { user: "system", values: values({ merged: [0, 1, 0], tasks_run: [0, 1, 0], spend: [0, 0.8, 0] }), by_type: { goals_started: {} } },
          ],
          trust: { bar: 80, trusted: 1, devs: [{ user: "dana.kim@example.com", level: "trusted", shares: [null, 75, 80] }] },
        };
  }
  if (path === "/v1/supervisor") return { every_seconds: 60, last_pass: { at: new Date().toISOString(), looked_at: 2, errors: [] } };
  if (path === "/v1/overview/spend-today") {
    return world === "empty" ? { day: NOW.slice(0, 10), spent_usd: "0", top: [] } : { day: NOW.slice(0, 10), spent_usd: "6.50", top: [{ task_id: "t-1", spent_usd: "4.00" }, { task_id: "t-2", spent_usd: "2.50" }] };
  }
  if (path === "/v1/overview/activity") {
    const items = world === "empty" ? [] : [{ id: "event-1", at: NOW, line: ["Task ", { kind: "task", id: "t-1", label: "Export" }, " failed."], context: [{ kind: "goal", id: "g-1", label: "Held goal" }] }];
    return { items, more: false };
  }
  return undefined;
}

// The answer to a send a page makes by itself, which saves nothing: the ticket for its stream of events or for a
// spoken conversation, which this service has neither of, and a public page's preview, drawn as the sysadmin types.
export function sent(url: URL, body?: any): unknown {
  if (url.pathname === "/auth/stream-ticket" || url.pathname === "/auth/talk-ticket") return { base: "", ticket: null };
  // The AI models page checks its draft as it is edited: the draft as a save would store it, and its state.
  if (url.pathname === "/v1/config/ai-models/draft" && body?.document) {
    const document = storedDraft(body.document, body.replacements);
    return { document, state: modelsState(document) };
  }
  if (/^\/v1\/admin\/pages\/\w+\/preview$/.test(url.pathname)) return { html: "<h1>Privacy policy</h1><p>Muxxy keeps your email address and the goals you write, and nothing else about you.</p>" };
  return undefined;
}

// What a test adds to the fake service. shape: changes each answer to a read, as the phone pass lengthens its
// text. take: answers or holds a send the test is about, and says whether it took it.
export interface Serving {
  shape?: (body: unknown) => unknown;
  take?: (route: Route, url: URL) => boolean;
}

// Serves /v1 and /auth from the working world to a page, with the stream of events the pages open quiet. Returns
// every request the page made, as "GET /v1/goals", and the ones the world had no answer for, answered 404.
export async function serve(page: Page, serving: Serving = {}): Promise<{ asked: string[]; missing: Set<string> }> {
  const asked: string[] = [];
  const missing = new Set<string>();
  await page.addInitScript(() => {
    class Quiet { close() {} addEventListener() {} removeEventListener() {} }
    (window as unknown as { EventSource: unknown }).EventSource = Quiet;
  });
  // Vite also serves source modules such as /src/features/auth/SignIn.tsx.
  await page.route((url) => /^\/(v1|auth)\//.test(url.pathname), async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    asked.push(`${request.method()} ${url.pathname}`);
    if (serving.take?.(route, url)) return;
    const read = request.method() === "GET";
    const found = read ? answer("working", url) : sent(url, request.postDataJSON());
    if (found === undefined) missing.add(`${request.method()} ${url.pathname}`);
    const body = read && serving.shape ? serving.shape(found) : found;
    await route.fulfill({ status: body === undefined ? 404 : 200, contentType: "application/json", body: JSON.stringify(body ?? { detail: "not stubbed" }) });
  });
  return { asked, missing };
}

