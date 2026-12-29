import { read, send, shows } from "../../client";

// The signed-in user's own settings, from GET /v1/me/settings.
export interface UserSettings {
  planner: { repos: string[]; modality: "fix" | "feature" | "new-system"; latitude: number | null; max_usd: string | null; auto_merge: boolean; autonomy?: "ask" | "standard" | "full" | "yolo" | null; plan_review?: boolean; tracker_settings?: Record<string, Record<string, string>> };
  // This user's own values for settings the sysadmin gives a default for. null: the default.
  overrides: {
    voice: { tone: "casual" | "balanced" | "formal" | null; detail: "low" | "medium" | "high" | null };
    budgets: { small: string | null; medium: string | null; large: string | null };
    planning: { max_usd: string | null; max_unasked_usd: string | null };
    // The models that run each kind of task, by routing tier, in the order they are tried. None: the default.
    models?: Record<string, string[]>;
    // This user's own checks and deploy check for a repo, by its name in lower case. null: the registry's.
    repos?: Record<string, { default_checks: string[] | null; deploy_check: string | null }>;
  };
  appearance: "light" | "dark" | "system";
  notifications: boolean;
  // Whether an app this user connected may create and approve goals that merge with nobody asked. A service from
  // before this answers without it, which means no.
  apps_may_merge?: boolean;
}

// The sysadmin's defaults for what a user may override, from GET /v1/me/defaults.
export interface SettingDefaults {
  voice: { tone: string; detail: string };
  budgets: Record<string, string>;
  planning: { max_usd?: string; max_unasked_usd?: string };
  max_task_usd: string;
  // How many tasks one issue may become when the planner splits it.
  max_split_parts?: number;
  // The most new tasks one plan holds: Muxxy plans the rest of a goal when those have ended.
  max_new_tasks?: number;
  // The allowed overage of a new goal, in percent: Default overage for a new goal, on Advanced.
  default_overage_percent?: number;
  // Each kind of task with the models that run it by default, and every model a user may pick for one.
  // The levels of autonomy the sysadmin offers, least to most.
  autonomy_modes?: ("ask" | "standard" | "full" | "yolo")[];
  tiers?: { name: string; models: string[] }[];
  models?: string[];
  // The registry's checks and deploy check for each repo it lists, by name in lower case.
  repos?: Record<string, { default_checks: string[]; deploy_check: string }>;
}

// How far a Muxxy dev's changes to Muxxy are trusted (planner/trust.py).
export type TrustLevelName = "new" | "reviewed" | "trusted";

// The settings feature's calls; src/api.ts spreads them into `api`.
const settings = () => read<UserSettings>("/v1/me/settings", { on: ["account"] });

export const settingsApi = {
  settings,
  // The reader's own trust level, null for anyone who is no Muxxy dev. The level is all it answers.
  myTrust: () => read<{ level: TrustLevelName | null }>("/v1/me/trust", { on: ["account", "users"] }),
  settingDefaults: () => read<SettingDefaults>("/v1/me/defaults", { on: ["account", "config"] }),
  // The answer is the settings as stored: every part showing them shows it at once, with no read to confirm it.
  saveSettings: (next: UserSettings) => send<UserSettings>("/v1/me/settings", { method: "PUT", body: JSON.stringify(next) }, { shows: shows(settings(), (stored: UserSettings) => stored) }),
};
