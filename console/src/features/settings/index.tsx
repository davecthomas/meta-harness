import { SettingsPage } from "./SettingsPage";
import { commands } from "./commands";
import type { Feature } from "../types";

export const feature: Feature = {
  routes: [{ path: "/settings", element: <SettingsPage /> }],
  nav: [],
  commands,
};
