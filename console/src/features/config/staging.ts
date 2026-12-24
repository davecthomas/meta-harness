import type { ConfigKind } from "../../api";
import { ADVANCED_SECTIONS } from "./advanced";
import { REMEDIES } from "./remedies";

// Changes to a configuration kind are staged on a copy of its document and saved together as one version.
// These are the pieces that work on documents: reading and writing a value at a path, counting what
// differs, placing a refused save's reasons beside the values they are about, and the review's diff.

export type Path = (string | number)[];

export function getIn(document: unknown, path: Path): any {
  let at: any = document;
  for (const key of path) {
    if (at === null || at === undefined) return undefined;
    at = at[key as any];
  }
  return at;
}

// The document with the value at path replaced; undefined removes the key (or the list item).
export function setIn<T>(document: T, path: Path, value: unknown): T {
  if (!path.length) return value as T;
  const [key, ...rest] = path;
  const base: any = document ?? (typeof key === "number" ? [] : {});
  const child = setIn(base[key as any], rest, value);
  if (Array.isArray(base)) {
    const next = [...base];
    if (child === undefined && !rest.length) next.splice(key as number, 1);
    else next[key as number] = child;
    return next as T;
  }
  const next = { ...base };
  if (child === undefined && !rest.length) delete next[key as string];
  else next[key as string] = child;
  return next;
}

function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

// A value as the review shows it: short, and a long one cut.
function shown(value: unknown): string {
  if (value === undefined) return "nothing";
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > 70 ? `${text.slice(0, 69)}…` : text;
}

// Each change between two documents, in words, by where it is: "repos › o/r: added", "tiers › fast › thinking:
// low to high". Counted as countChanges counts, so the list has as many lines as the staged bar says.
export function describeChanges(before: unknown, after: unknown, at: string[] = []): string[] {
  if (same(before, after)) return [];
  const where = at.join(" › ") || "the whole document";
  const each = (keys: (string | number)[], name: (k: string | number) => string) =>
    keys.flatMap((k) => describeChanges((before as any)?.[k], (after as any)?.[k], [...at, name(k)]));
  if (isObject(before) && isObject(after)) return each([...new Set([...Object.keys(before), ...Object.keys(after)])], String);
  const objects = (v: unknown) => Array.isArray(v) && v.some(isObject);
  if (Array.isArray(before) && Array.isArray(after) && (objects(before) || objects(after))) {
    const names = (k: string | number) => String(((after as any[])[k as number] ?? (before as any[])[k as number])?.name ?? `item ${Number(k) + 1}`);
    return each(Array.from({ length: Math.max(before.length, after.length) }, (_, i) => i), names);
  }
  if (before === undefined) return [`${where}: added${isObject(after) ? "" : ` (${shown(after)})`}`];
  if (after === undefined) return [`${where}: removed`];
  if (Array.isArray(before) && Array.isArray(after)) {
    const gone = before.filter((v) => !after.includes(v));
    const come = after.filter((v) => !before.includes(v));
    const parts = [come.length ? `added ${come.map(shown).join(", ")}` : "", gone.length ? `removed ${gone.map(shown).join(", ")}` : ""].filter(Boolean);
    return [`${where}: ${parts.join("; ") || "reordered"}`];
  }
  return [`${where}: ${shown(before)} to ${shown(after)}`];
}

// How many values differ between two documents. A list of plain values (tools, checks, candidates) is one
// value; a list of objects (tiers) and an object are compared by their entries; an added or removed entry is one.
export function countChanges(before: unknown, after: unknown): number {
  if (same(before, after)) return 0;
  if (isObject(before) && isObject(after)) {
    const keys = new Set([...Object.keys(before), ...Object.keys(after)]);
    let n = 0;
    for (const k of keys) n += countChanges(before[k], after[k]);
    return n;
  }
  const objects = (v: unknown) => Array.isArray(v) && v.some(isObject);
  if (Array.isArray(before) && Array.isArray(after) && (objects(before) || objects(after))) {
    let n = 0;
    for (let i = 0; i < Math.max(before.length, after.length); i++) n += countChanges(before[i], after[i]);
    return n;
  }
  return 1;
}

export function isChanged(before: unknown, after: unknown, path: Path): boolean {
  return !same(getIn(before, path), getIn(after, path));
}

// The fields of a harness profile and of a repo that a refused save's reason can name, after "<name>: ".
const PROFILE_FIELDS = ["tools", "max_turns", "max_minutes", "bash_allow", "resources.cpu", "resources.memory_gb", "image", "services"];
const REPO_FIELDS = ["tracker", "default_checks", "deploy_check", "file_headers", "themes", "default_theme"];

// The jobs of the AI models page, by key and the name a refused save's reason calls them. In the service's order,
// with its names: tests/config/test_ai_models_allowed.py fails when they differ.
const JOBS: [string, string][] = [
  ["plan", "Plan a goal"],
  ["plan_review", "Review a plan"],
  ["pr_review", "Review a pull request"],
  ["size", "Size an issue"],
  ["write", "Write goals and issues"],
  ["report", "Report on work"],
  ["clean_up", "Clean up text"],
  ["health_issue", "Summarize System health problems"],
  ["health_check", "Check a System health problem"],
  ["similar_goals", "Find similar goals"],
  ["talk", "Talk with Muxxy"],
  ["chatroom", "Agent Chat"],
];

// The targets of every job's reasons: its row and its allowed list. AiModelsView shows them together when the
// jobs cannot be listed, so a reason about a job still shows somewhere.
export function jobReasonTargets(): string[] {
  return JOBS.flatMap(([key]) => [`job:${key}`, `job:${key}:allowed`]);
}

// The label the service gives the classifiers' allowed list, as it gives a job its name and a tier "tier <name>".
const CLASSIFIERS = "the classifiers";

// What follows a tier's model in a reason about its profile or its engine (`check_tiers` in config/kinds.py).
// tests/config/test_ai_models_allowed.py fails when the service says it another way.
const NAMES_PROFILE = "names the profile";
const NAMES_ENGINE = "names engine";

// The ways the service refuses an allowed list (`_check_allowed` in config/ai_models.py), each as it follows the
// list's label; <model> stands for the model it names. tests/config/test_ai_models_allowed.py fails when the
// service says it another way.
const ALLOWED_WORDINGS = [
  "needs an allowed list of models",
  "the library does not know <model> for this job",
  "uses <model>, which is not in its allowed models",
];
const ALLOWED_PATTERNS = ALLOWED_WORDINGS.map((w) => new RegExp(`^${w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace("<model>", "\\S+")}`));

// Whether a reason is about an allowed list, given what follows the list's label (a job's name, "tier <name>" or
// "the classifiers"). The one place the console knows those words: the job, tier and classifier reasons all ask it.
export function aboutAllowed(rest: string): boolean {
  return ALLOWED_PATTERNS.some((pattern) => pattern.test(rest));
}

// What follows a label in a reason: the label, then a space or ": ".
function afterLabel(reason: string, label: string): string {
  return reason.slice(label.length).replace(/^:?\s*/, "");
}

// The System health settings a refused save's reason can name.
const SYSTEM_HEALTH_FIELDS = [
  "suggestions", "file_issues", "tracker", "project", "issue_type", "assignee", "high.per_day", "high.spread", "high.hours",
];
const TRUST_FIELDS = ["to_start", "last", "trusted_percent", "spot_check_one_in"];

// The task policy settings a refused save's reason starts with (`check_task_policy` in config/kinds.py), each with
// the target of the control that shows it. A reason names a setting whole (fieldOf): remedies.retry is the start of
// remedies.retry_stronger, so a match on the start alone would put one's reasons under the other.
const TASK_POLICY_FIELDS: Record<string, string> = {
  max_parallel: "max_parallel",
  "review.reviewers": "reviewers",
  reviewer: "reviewers",
  "review.max_rounds": "max_rounds",
  "review.hold_minutes": "hold_minutes",
  autonomy_modes: "autonomy_modes",
  budget_policy: "budget_policy",
  writing_pass: "writing_pass",
  credential_redaction: "credential_redaction",
  max_goal_usd: "max_goal_usd",
  max_task_usd: "max_task_usd",
  ...Object.fromEntries(REMEDIES.map(({ name }) => [`remedies.${name}`, name])),
};

// The field a reason names after its "<name>: " prefix: "<name>: resources.memory_gb must be ..." is about
// resources.memory_gb, "<name>: unknown tools x" about tools.
function fieldOf(rest: string, fields: string[]): string | null {
  const named = fields.find((f) => rest.startsWith(`${f} `) || rest.startsWith(`${f}:`) || rest.startsWith(`${f}.`));
  if (named) return named;
  if (fields.includes("tools") && rest.startsWith("unknown tools")) return "tools";
  return null;
}

// Where a refused save's reason belongs in a kind's view. A reason about one value targets it:
// "profile:<name>:<field>" (field as in PROFILE_FIELDS, such as "resources.memory_gb"), "repo:<name>:<field>",
// "tier:<name>:thinking", "tier:<name>:candidates", "tier:<name>:allowed", "tier:<name>:candidate:<i>" with
// ":profile" or ":model" when the reason is about that part, or a field ("classifier", "classifier:allowed",
// "default_tier", "on_exhausted", a task policy target in TASK_POLICY_FIELDS). A reason about a tier, profile or
// repo as a whole targets "tier:<name>", "profile:<name>" or "repo:<name>". null: no value in the view is about
// it, so it shows above the view.
export function reasonTarget(kind: ConfigKind, document: Record<string, any>, reason: string): string | null {
  // AI models: a reason that names a job goes on that job's row, "job:<key>", or on its allowed list,
  // "job:<key>:allowed", when it is about that list; any other is placed as the tiers' were.
  if (kind === "ai_models") {
    const job = JOBS.find(([key, name]) => reason.startsWith(`${name} `) || reason.startsWith(`${name}:`) || reason.startsWith(`jobs.${key}.`) || reason.startsWith(`jobs.${key} `));
    if (job) return reason.startsWith(job[1]) && aboutAllowed(afterLabel(reason, job[1])) ? `job:${job[0]}:allowed` : `job:${job[0]}`;
    return reasonTarget("tiers", document.router ?? {}, reason);
  }
  if (kind === "tiers") {
    const tier = (document.tiers ?? []).find((t: any) => reason.startsWith(`tier ${t.name} `) || reason.startsWith(`tier ${t.name}:`));
    if (tier) {
      const at = `tier:${tier.name}`;
      const rest = afterLabel(reason, `tier ${tier.name}`);
      if (aboutAllowed(rest)) return `${at}:allowed`;
      if (rest.startsWith("thinking ")) return `${at}:thinking`;
      if (rest.startsWith("has no candidates")) return `${at}:candidates`;
      const index = ((tier.models ?? []) as unknown[]).findIndex((m) => rest.startsWith(`${String(m)} `));
      if (index >= 0) {
        const after = rest.slice(String(tier.models[index]).length + 1);
        if (after.startsWith(NAMES_PROFILE)) return `${at}:candidate:${index}:profile`;
        if (after.startsWith(NAMES_ENGINE)) return `${at}:candidate:${index}:model`;
        return `${at}:candidate:${index}`;
      }
      return at;
    }
    if (reason.startsWith(`${CLASSIFIERS} `) || reason.startsWith(`${CLASSIFIERS}:`)) return aboutAllowed(afterLabel(reason, CLASSIFIERS)) ? "classifier:allowed" : null;
    if (reason.startsWith("default_tier")) return "default_tier";
    if (reason.startsWith("classifier")) return "classifier";
    if (reason.startsWith("on_exhausted")) return "on_exhausted";
    return null;
  }
  if (kind === "profiles") {
    const name = Object.keys(document.profiles ?? {}).find((n) => reason.startsWith(`${n}:`));
    if (!name) return null;
    const field = fieldOf(reason.slice(name.length + 1).trimStart(), PROFILE_FIELDS);
    return field ? `profile:${name}:${field}` : `profile:${name}`;
  }
  if (kind === "repos") {
    const name = Object.keys(document.repos ?? {}).find((n) => reason.startsWith(`${n}:`));
    if (!name) return null;
    const field = fieldOf(reason.slice(name.length + 1).trimStart(), REPO_FIELDS);
    return field ? `repo:${name}:${field}` : `repo:${name}`;
  }
  if (kind === "trackers") {
    if (reason.startsWith("label ")) return "label";
    if (reason.startsWith("default ")) return "default";
    const scheme = Object.keys(document.trackers ?? {}).find((n) => reason.startsWith(`${n}:`));
    return scheme ? `tracker:${scheme}` : null;
  }
  if (kind === "planning") {
    if (reason.startsWith("updates")) return "updates";
    if (reason.startsWith("voice")) return "voice";
    return ["candidate", "max_usd", "goals", "max_issues", "issue_chars", "track_new_tasks", "suggest_fixes"].find((key) => reason.startsWith(`${key} `)) ?? null;
  }
  // System health: each reason starts with the setting it is about, a line as "high.per_day".
  if (kind === "system_health") {
    return SYSTEM_HEALTH_FIELDS.find((key) => reason.startsWith(`${key} `)) ?? null;
  }
  // Other harnesses: each reason starts with the harness's place and the field it is about, as
  // "harnesses.2.model", or the place alone when the whole entry is wrong.
  if (kind === "other_harnesses") {
    return reason.match(/^(harnesses\.\d+(\.\w+)?) /)?.[1] ?? null;
  }
  // Machine prices: as other harnesses, "machines.2.usd_per_hour", or the region.
  if (kind === "machine_prices") {
    return reason.match(/^(machines\.\d+(\.\w+)?|region) /)?.[1] ?? null;
  }
  // Trust: each reason starts with the setting it is about.
  if (kind === "trust") {
    return TRUST_FIELDS.find((key) => reason.startsWith(`${key} `)) ?? null;
  }
  // Advanced: each reason starts with its setting's key (`check` in config/advanced.py), or "<key>.<size>" for one
  // size of a size setting, which goes on that size's field. One about how settings fit each other starts with the
  // words the setting names (`refused`).
  if (kind === "advanced") {
    const settings = ADVANCED_SECTIONS.flatMap((section) => section.settings);
    const key = settings.find((setting) => reason.startsWith(`${setting.key} `) || reason.startsWith(`${setting.key}:`) || reason.startsWith(`${setting.key}.`) || (setting.refused && reason.startsWith(setting.refused)))?.key;
    if (!key) return null;
    return reason.match(new RegExp(`^(${key}\\.\\w+) `))?.[1] ?? key;
  }
  const field = fieldOf(reason, Object.keys(TASK_POLICY_FIELDS));
  return field ? TASK_POLICY_FIELDS[field] : null;
}

// A candidate's parts: harness:<profile>/<engine>:<model>.
export function splitCandidate(candidate: string): { profile: string; model: string } {
  const [profile, ...rest] = candidate.replace(/^harness:/, "").split("/");
  return { profile: profile ?? "", model: rest.join("/") };
}

export function joinCandidate(profile: string, model: string): string {
  return `harness:${profile}/${model}`;
}

export function move<T>(items: T[], from: number, to: number): T[] {
  if (to < 0 || to >= items.length) return items;
  const next = [...items];
  const [item] = next.splice(from, 1);
  next.splice(to, 0, item);
  return next;
}

// The lines of `after` that differ from `before`, each marked + or -, for the review before a save.
export function lineDiff(before: string, after: string): { sign: "+" | "-" | " "; text: string }[] {
  const a = before.split("\n");
  const b = after.split("\n");
  const n = a.length;
  const m = b.length;
  const lcs: number[][] = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
  const out: { sign: "+" | "-" | " "; text: string }[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      out.push({ sign: " ", text: a[i] });
      i++;
      j++;
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) out.push({ sign: "-", text: a[i++] });
    else out.push({ sign: "+", text: b[j++] });
  }
  while (i < n) out.push({ sign: "-", text: a[i++] });
  while (j < m) out.push({ sign: "+", text: b[j++] });
  return out;
}

const isStrings = (v: unknown) => Array.isArray(v) && v.every((x) => typeof x === "string");

// Why a document from Edit JSON can't be staged: the containers the kind's view reads are the wrong shape,
// as a tiers field that is a string would be. Empty when the view can show it. The values themselves are left
// to the service, whose refusal Review and save shows beside them.
export function shapeProblems(kind: ConfigKind, document: Record<string, any>): string[] {
  const problems: string[] = [];
  const optional = (value: unknown, check: (v: unknown) => boolean, what: string) => {
    if (value !== undefined && value !== null && !check(value)) problems.push(what);
  };
  const objectsOf = (value: unknown, field: string, each: (name: string, item: Record<string, any>) => void) => {
    if (value === undefined) return;
    if (!isObject(value)) return problems.push(`${field} must be an object of named entries`);
    for (const [name, item] of Object.entries(value)) {
      if (!isObject(item)) problems.push(`${field}.${name} must be an object`);
      else each(name, item);
    }
  };
  if (kind === "ai_models") {
    if (!isObject(document.router)) problems.push("router must be an object");
    else problems.push(...shapeProblems("tiers", document.router).map((problem) => `router.${problem}`));
    if (!isObject(document.jobs)) problems.push("jobs must be an object of named entries");
    else
      for (const [name, job] of Object.entries(document.jobs)) {
        if (!isObject(job)) problems.push(`jobs.${name} must be an object`);
        else {
          optional(job.models, isStrings, `jobs.${name}.models must be a list of models`);
          optional(job.allowed, isStrings, `jobs.${name}.allowed must be a list of models`);
        }
      }
  } else if (kind === "tiers") {
    optional(document.classifier, isObject, "classifier must be an object");
    if (document.tiers !== undefined && !Array.isArray(document.tiers)) problems.push("tiers must be a list");
    (Array.isArray(document.tiers) ? document.tiers : []).forEach((tier: unknown, i: number) => {
      if (!isObject(tier)) return problems.push(`tiers[${i}] must be an object`);
      if (typeof tier.name !== "string" || !tier.name.trim()) problems.push(`tiers[${i}] needs a name`);
      optional(tier.models, isStrings, `tiers[${i}].models must be a list of models`);
    });
  } else if (kind === "profiles") {
    objectsOf(document.profiles, "profiles", (name, p) => {
      optional(p.tools, isStrings, `profiles.${name}.tools must be a list of tool names`);
      optional(p.bash_allow, isStrings, `profiles.${name}.bash_allow must be a list of programs`);
      optional(p.resources, isObject, `profiles.${name}.resources must be an object`);
    });
  } else if (kind === "repos") {
    objectsOf(document.repos, "repos", (name, r) => {
      optional(r.default_checks, isStrings, `repos.${name}.default_checks must be a list of commands`);
      optional(r.deploy_check, (v) => typeof v === "string", `repos.${name}.deploy_check must be the name of one check`);
    });
  } else if (kind === "task_policy") {
    optional(document.review, isObject, "review must be an object");
    if (isObject(document.review)) optional(document.review.reviewers, isStrings, "review.reviewers must be a list of reviewers");
  } else if (kind === "advanced") {
    // A size setting's row reads one value for each size, and a reader list's a row for each reader.
    for (const setting of ADVANCED_SECTIONS.flatMap((section) => section.settings)) {
      if (setting.type === "sizes") optional(document[setting.key], isObject, `${setting.key} must be an object from issue size to a value`);
      if (setting.type === "readers") optional(document[setting.key], isObject, `${setting.key} must be an object of readers, by id`);
    }
  }
  return problems;
}
