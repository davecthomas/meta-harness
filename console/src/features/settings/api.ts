import { read, send, shows } from "../../client";

// The signed-in user's own settings, from GET /v1/me/settings.
export interface UserSettings {
  planner: { repos: string[]; modality: "fix" | "feature" | "new-system"; latitude: number | null; max_usd: string | null; auto_merge: boolean; autonomy?: "ask" | "standard" | "full" | "yolo" | null; plan_review?: boolean; tracker_settings?: Record<string, Record<string, string>> };
  // This user's own values for settings the sysadmin gives a default for. null: the default.
  overrides: {
    voice: { tone: "casual" | "balanced" | "formal" | null; detail: "low" | "medium" | "high" | null };
    budgets: { small: string | null; medium: string | null; large: string | null };
    planning: { max_usd: string | null; max_unasked_usd: string | null };
    // The model this user picked for a kind of task, by routing tier: a list of one, such as ["claude:claude-opus-5-6"].
    // A tier left out runs Muxxy's choice.
    models?: Record<string, string[]>;
    // The same for planning and for reviews, by JobChoices' `job`. A service from before them answers without it, as
    // during a deploy.
    job_models?: Record<string, string[]>;
    // This user's own checks and deploy check for a repo, by its name in lower case. null: the registry's.
    repos?: Record<string, { default_checks: string[] | null; deploy_check: string | null }>;
  };
  appearance: "light" | "dark" | "system";
  notifications: boolean;
}

// A kind of task a person picks a coding model for. choice: Muxxy's choice, which is the first model of the
// sysadmin's list for it that the person's keys can run, or null when they can run none. models: that list, in the
// order tried. weaker: each model the sysadmin lists for easier kinds of task alone, with their names. A service from
// before those two answers without them, as during a deploy.
export interface CodingTier {
  name: string;
  description: string;
  choice: string | null;
  models?: string[];
  weaker?: Record<string, string[]>;
}

// What a person picks their coding models from. tiers: each kind of task, easiest first. models: every model they may
// pick for any kind of task. Each model is <engine>:<model>.
export interface CodingChoices {
  tiers: CodingTier[];
  models: string[];
}

// Planning or reviews, as a person picks a model for it. job: what the pick is saved under. models: the sysadmin's
// models for that work that the person's keys can run, in the order tried, which are the ones they may pick. choice:
// Muxxy's choice, the first of them, or null when there is none.
export interface JobChoices {
  job: string;
  name: string;
  description: string;
  choice: string | null;
  models: string[];
}

// The sysadmin's defaults for what a user may override, from GET /v1/me/defaults.
export interface SettingDefaults {
  voice: { tone: string; detail: string };
  budgets: Record<string, string>;
  planning: { max_usd?: string; max_unasked_usd?: string };
  max_task_usd: string;
  // The allowed overage of a new goal, in percent: Default overage for a new goal, on Advanced.
  default_overage_percent?: number;
  // The levels of autonomy the sysadmin offers, least to most.
  autonomy_modes?: ("ask" | "standard" | "full" | "yolo")[];
  // What the menus for each kind of task show under Models for your work. A service from before the menus answers
  // without it, as during a deploy.
  coding?: CodingChoices;
  // What the menus for planning and for reviews show there, a row each. A service from before them answers without it.
  job_models?: JobChoices[];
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
