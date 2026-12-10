import { read } from "../../client";
import type { ModelKeys } from "./ModelKeys";

// The model keys feature's reads; src/api.ts spreads them into `api`.
export const keysReads = {
  // The signed-in user's own model keys. Setting or removing one is a change to their account.
  modelKeys: () => read<ModelKeys>("/v1/me/keys", { on: ["account"] }),
};
