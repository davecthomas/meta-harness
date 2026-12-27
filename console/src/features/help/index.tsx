import { IconHelpCircle } from "@tabler/icons-react";
import { HelpPage, HelpSection } from "./HelpPage";
import { HelpNav } from "./HelpNav";
import type { Feature } from "../types";

export const feature: Feature = {
  routes: [
    { path: "/help", element: <HelpPage /> },
    { path: "/help/:slug", element: <HelpSection /> },
  ],
  nav: [{ section: "Help", label: "Help", to: "/help", icon: IconHelpCircle, history: HelpNav }],
};
