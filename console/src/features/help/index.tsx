import { IconHelpCircle } from "@tabler/icons-react";
import { HelpPage, HelpSection } from "./HelpPage";
import { HelpNav } from "./HelpNav";
import type { Feature } from "../types";

export const feature: Feature = {
  routes: [
    { path: "/help", element: <HelpPage /> },
    { path: "/help/:slug", element: <HelpSection /> },
  ],
  nav: [{ section: "Help", label: "Help", says: "Topics that explain how Muxxy and the console work.", phrases: ["open help", "show the help topics", "how does this work", "I need help"], to: "/help", icon: IconHelpCircle, history: HelpNav }],
};
