import { IconAdjustments } from "@tabler/icons-react";
import { ConfigPage } from "./ConfigPage";
import { CONFIG_KINDS } from "./api";
import { commands } from "./commands";
import type { Feature } from "../types";

// Each kind is its own area of the access table: the page opens for anyone who reads one of them, and shows those.
export const feature: Feature = {
  routes: [{ path: "/config", element: <ConfigPage />, area: CONFIG_KINDS }],
  nav: [{ section: "Admin", label: "Configuration", says: "The settings an admin changes for the whole deployment, such as models, repos and limits.", phrases: ["open configuration", "show the settings for the system", "change the system settings", "go to configuration"], to: "/config", icon: IconAdjustments, area: CONFIG_KINDS, names: ["saveConfig", "rollbackConfig", "previewModelChange", "replaceModels", "readSkill"] }],
  commands,
};
