import { listed, query, read, send, shows } from "../../client";
import { utcDayAfter } from "../../clock";

// The configuration kinds the console shows. Each is an area of the access table by its name (access.ts), which says
// who reads and who changes it.
export const CONFIG_KINDS = ["ai_models", "tiers", "profiles", "repos", "trackers", "skills", "planning", "task_policy", "advanced", "system_health", "trust", "other_harnesses", "machine_prices"] as const;
export type ConfigKind = (typeof CONFIG_KINDS)[number];

// A skill as the skills configuration keeps it: what it is for, where it came from, and its files.
export interface SkillEntry {
  description: string;
  // locked: the control plane itself runs or quotes the skill, so it is always the shipped files.
  source: { kind: "git" | "upload" | "shipped"; url?: string; ref?: string; path?: string; commit?: string; by?: string; locked?: boolean };
  files: Record<string, string>;
}

// A git repository as a skill's import sees it; ref is the one paths were listed at.
export interface SkillSource {
  branches: string[];
  tags: string[];
  default_branch: string | null;
  ref: string | null;
  paths: string[];
}

export interface ConfigSummary {
  kind: ConfigKind;
  title: string;
  description: string;
  version: number;
  edited_by: string;
  created_at: string;
}

export interface ConfigVersion {
  kind: ConfigKind;
  version: number;
  document: Record<string, any>;
  edited_by: string;
  note: string | null;
  origin: "seed" | "edit" | "rollback" | "shipped";
  rolled_back_from: number | null;
  created_at: string;
}

export type ModelKind = "completions" | "embedding" | "speech" | "classification";

export interface CatalogModel {
  name: string;
  provider: string;
  engine: string;
  model: string;
  default_model?: string | null;
  description?: string | null;
  description_url?: string | null;
  kinds: ModelKind[];
  standing: "active" | "deprecated" | "overdue" | "retired";
  sunset_date: string | null;
  replacement: string | null;
  input_per_1m: string | null;
  output_per_1m: string | null;
  coding_output_limit: number | null;
  hidden: boolean;
  selectable: boolean;
}

export interface ProviderSetup {
  configured: boolean;
  // The deployment's setting name, never its value. Null when Muxxy has no setup for this provider.
  setting: string | null;
}

export interface ModelCatalog {
  read_at: string | null;
  service_version: string | null;
  library_version: string | null;
  provider_setup?: Record<string, ProviderSetup>;
  models: CatalogModel[];
  engines: { engine: string; provider: string; lists_models: boolean }[];
}

export interface ModelReplacement {
  model: CatalogModel;
  used_by: string[];
  choices: CatalogModel[];
}

// A job that calls a model, as the AI models page lists it. tool: the tool its harness profile must have, ""
// for a job of single calls. fallback: false when a second model cannot follow the first. optional: true when
// the job may have no model, which turns it off.
export interface AiModelJob {
  key: string;
  name: string;
  does: string;
  tool: string;
  fallback: boolean;
  optional: boolean;
  catalog: ModelKind;
  // Whether the job's service tries a second model after the first: a job that does not takes one model.
  many: boolean;
}

export interface AiModelsPage {
  jobs: AiModelJob[];
  to_replace: ModelReplacement[];
}

// The task policy's spend ceilings, by key, as GET /v1/config serves them: each one's amount when the policy leaves
// it out, and the highest a save takes. A service from before them serves none, and the fields then name no amount.
export type SpendCeilings = Record<"max_goal_usd" | "max_task_usd", { default: string; most: string }>;

// What a harness profile or a repo whose entry leaves its own setting out gets, as GET /v1/config serves it
// (config/api.py): Database beside every run, and each repo's File headers and theme labels, by its name in lower case.
export interface RepoAsDeployment {
  file_headers: boolean;
  themes: { label: string; paths: string[] }[];
  default_theme: string;
}
export interface AsDeployment {
  sandbox_services: boolean;
  repos: Record<string, RepoAsDeployment>;
}

// An Advanced setting's default and range, as GET /v1/config serves them by key (config/advanced.py `served`). A
// number type's values are text: least, with above when a value must be above it, and most. A size setting serves
// each size's default, and falls_to names the setting a size left empty takes. or_zero: 0 is taken too, below least.
// switch_on: a whole number the tab shows as a switch, which stores this when turned on and 0 when turned off.
// choices: every value a choice setting takes, which its field offers. A service from before the Advanced tab
// serves none, and each field then says "The default".
export interface AdvancedServed {
  type: string;
  section: string;
  default: unknown;
  least?: string;
  above?: boolean;
  most?: string;
  each?: string;
  sizes?: string[];
  falls_to?: string;
  or_zero?: boolean;
  switch_on?: number;
  choices?: string[];
}

// How numbers, money, dates and times read, as GET /v1/display serves them to every signed-in person: the Advanced
// settings locale and time_zone, defaults included. The console writes in the locale (display.ts), and dates and
// times in the viewer's own time zone.
export interface DisplaySettings {
  locale: string;
  time_zone: string;
}

// When the next of these models' sunset dates has passed, null when none is to come: a model is overdue from the UTC
// day after its own (config/catalog.py standing).
function nextSunset(models: readonly CatalogModel[] = []): number | null {
  const passed = models.flatMap((model) => (model.sunset_date ? [utcDayAfter(model.sunset_date)] : []));
  const coming = passed.filter((at) => at > Date.now());
  return coming.length ? Math.min(...coming) : null;
}

// The config feature's calls; src/api.ts spreads them into `api`.
export const configApi = {
  // max_sandboxes: the most sandboxes the deployment's servers hold, the ceiling on max_parallel; null when unset.
  // servers: how many servers run them.
  // spend_ceilings: the task policy's spend ceilings, each one's default and highest amount.
  // advanced: each Advanced setting's default and range, by key. autoscale: whether Muxxy adds and removes servers by
  // itself, so max_sandboxes is the limit and max_parallel is not used.
  configKinds: () =>
    read<{ kinds: ConfigSummary[]; source: "db" | "file"; max_sandboxes?: number | null; servers?: number; spend_ceilings?: SpendCeilings; advanced?: Record<string, AdvancedServed>; as_deployment?: AsDeployment; autoscale?: boolean }>("/v1/config", { on: ["config"] }),
  configModels: () =>
    read<{ name: string; engine: string; model: string; status: string }[]>("/v1/config/models", { on: ["config"] }, (r: unknown) => listed(r, "models")),
  // The harness images the deployment builds, which a profile's image is picked from; default: the image a
  // profile with no image runs. A 422 says why they cannot be listed.
  configImages: () =>
    read<{ images: { name: string; directory: string; default: boolean }[]; default: string }>("/v1/config/images", { on: ["config"] }),
  // The programs a harness image has, which a profile's bash allowlist is picked from; no image: the default.
  // A 422 says why they cannot be listed.
  configImagePrograms: (image?: string) =>
    read<{ image: string; programs: string[] }>(`/v1/config/images/programs${query({ image })}`, { on: ["config"] }),
  // The tools a harness profile may name: the ones a save of the profiles takes. Only a deploy changes them.
  configTools: () => read<{ tools: string[] }>("/v1/config/tools", { on: [] }),
  // A read of the gateway's list that finds it the same records no event: the page says when the list was last read as
  // it was when the page read it. Both answers go out of date when a model's sunset date passes.
  configCatalog: () => read<ModelCatalog>("/v1/config/catalog", { on: ["config"], until: (catalog) => nextSunset(catalog.models) }),
  aiModels: () => read<AiModelsPage>("/v1/config/ai-models", {
    on: ["config"], until: (page) => nextSunset(page.to_replace?.map(({ model }) => model)),
  }),
  replaceModels: (replacements: Record<string, string | null>) =>
    send<ConfigVersion>("/v1/config/ai-models/replace", { method: "POST", body: JSON.stringify({ replacements }) }, { changes: [{ kinds: ["config", "needs"] }], shows: shows(configApi.config("ai_models"), (active: ConfigVersion) => active) }),
  // Check against the draft, including other edits. Neither request saves a version.
  previewModelChange: (document: Record<string, unknown>, model: string, replacement?: string) =>
    send<{ choices: string[] } | { document: Record<string, unknown> }>("/v1/config/ai-models/preview",
      { method: "POST", body: JSON.stringify({ document, model, replacement }) }, {}),
  // Read a skill from a git repository or from its files, to look at before it is staged. Saves nothing.
  readSkill: (from: { url?: string; ref?: string; path?: string; files?: Record<string, string> }) =>
    send<{ name: string; skill: SkillEntry }>("/v1/config/skills/read", { method: "POST", body: JSON.stringify(from) }, {}),
  // What a git repository offers an import: its branches and tags, and the directories that hold a SKILL.md at
  // ref (the default branch when empty). Saves nothing; a 422 says why the repository cannot be listed.
  skillSource: (url: string, ref?: string) => read<SkillSource>(`/v1/config/skills/source${query({ url, ref })}`, { on: [] }),
  config: (kind: ConfigKind) => read<ConfigVersion>(`/v1/config/${kind}`, { on: ["config"] }),
  // A saved Advanced setting is a configuration change, which every console hears, so each reads it again.
  display: () => read<DisplaySettings>("/v1/display", { on: ["config"] }),
  configVersions: (kind: ConfigKind) =>
    read<ConfigVersion[]>(`/v1/config/${kind}/versions`, { on: ["config"] }, (r: unknown) => listed(r, "versions")),
  // Each answers the version it made active, which the page shows at once. A setting may be what a need asks for, such
  // as the limit on added servers.
  saveConfig: (kind: ConfigKind, document: unknown, note: string) =>
    send<ConfigVersion>(`/v1/config/${kind}`, { method: "PUT", body: JSON.stringify({ document, note: note || null }) }, { changes: [{ kinds: ["config", "needs"] }], shows: shows(configApi.config(kind), (active: ConfigVersion) => active) }),
  rollbackConfig: (kind: ConfigKind, version: number) =>
    send<ConfigVersion>(`/v1/config/${kind}/rollback`, { method: "POST", body: JSON.stringify({ version }) }, { changes: [{ kinds: ["config", "needs"] }], shows: shows(configApi.config(kind), (active: ConfigVersion) => active) }),
};
