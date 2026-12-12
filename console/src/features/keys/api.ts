import { read, send, shows } from "../../client";
import type { ModelKeys } from "./ModelKeys";

// The signed-in user's own model keys. Setting or removing one is a change to their account.
const modelKeys = () => read<ModelKeys>("/v1/me/keys", { on: ["account"] });

// A key saved or removed changes the person's account and what needs them: the planner records it as
// `user_key_set` or `user_key_removed`, which change both. Each answer is the keys as they now stand, which every
// part showing them shows at once.
const saved = { changes: [{ kinds: ["account", "needs"] as const }], shows: shows(modelKeys(), (now: ModelKeys) => now) };

// The model keys feature's reads and sends; src/api.ts spreads them into `api`.
export const keysApi = {
  modelKeys,
  setModelKey: (provider: string, key: string) =>
    send<ModelKeys>(`/v1/me/keys/${provider}`, { method: "PUT", body: JSON.stringify({ key }) }, saved),
  removeModelKey: (provider: string) => send<ModelKeys>(`/v1/me/keys/${provider}`, { method: "DELETE" }, saved),
};
