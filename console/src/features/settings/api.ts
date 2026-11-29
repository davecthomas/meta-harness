import { call } from "../../client";

// The signed-in user's own settings, from GET /v1/me/settings.
export interface UserSettings {
  planner: { repos: string[]; modality: "fix" | "feature" | "new-system"; latitude: number | null; max_usd: string | null; auto_merge: boolean; autonomy?: "ask" | "standard" | "full" | null };
  // This user's own values for settings the sysadmin gives a default for. null: the default.
  overrides: {
    voice: { tone: "casual" | "balanced" | "formal" | null; detail: "low" | "medium" | "high" | null };
    budgets: { small: string | null; medium: string | null; large: string | null };
    planning: { max_usd: string | null; max_unasked_usd: string | null };
    // The models that run each kind of task, by routing tier, in the order they are tried. None: the default.
    models?: Record<string, string[]>;
  };
  appearance: "light" | "dark" | "system";
  notifications: boolean;
}

// The sysadmin's defaults for what a user may override, from GET /v1/me/defaults.
export interface SettingDefaults {
  voice: { tone: string; detail: string };
  budgets: Record<string, string>;
  planning: { max_usd?: string; max_unasked_usd?: string };
  max_task_usd: string;
  // Each kind of task with the models that run it by default, and every model a user may pick for one.
  tiers?: { name: string; models: string[] }[];
  models?: string[];
}

// The settings feature's calls; src/api.ts spreads them into `api`.
export const settingsApi = {
  settings: () => call<UserSettings>("/v1/me/settings"),
  settingDefaults: () => call<SettingDefaults>("/v1/me/defaults"),
  saveSettings: (settings: UserSettings) => call<UserSettings>("/v1/me/settings", { method: "PUT", body: JSON.stringify(settings) }),
};
