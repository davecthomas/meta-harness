import { SetupPage } from "./Setup";
import type { Feature } from "../types";

// New user setup. The Overview opens it for someone who has not finished it, and reminds them of it after.
export const feature: Feature = {
  routes: [{ path: "/setup", element: <SetupPage /> }],
  nav: [],
};
