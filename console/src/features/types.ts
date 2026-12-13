import type { ComponentType, ReactElement } from "react";
import type { Command, SendName } from "../commands";

// What a feature adds to the console: its routes, its entries in the navigation, and its commands.
export interface Feature {
  // admin: a page only an admin may open. Anyone else who opens its address is told so, and not shown the page.
  routes: { path: string; element: ReactElement; admin?: boolean }[];
  // section: the navigation group; the Admin entries share one menu at the bottom of the pane, and Help sits
  // just above it. admin: shown only
  // to admins. history: what the entry opens to in the pane, such as every goal, current and past, or the
  // page's tabs.
  nav: {
    section: "Operate" | "Admin" | "Help";
    label: string;
    to: string;
    icon: ComponentType<{ size?: number; stroke?: number }>;
    admin?: boolean;
    history?: ComponentType;
    // last: placed after the entries that open in the pane. badge: a count shown at the entry's right.
    last?: boolean;
    badge?: ComponentType;
    // The keyboard shortcut that opens the page, each key apart: "g o". The page's command carries it.
    keys?: string;
    // The sends the page's forms run, which the page's command names (commands.ts Command.names).
    names?: readonly SendName[];
  }[];
  // What the feature lets a person do besides opening a navigation entry, which is a command already
  // (commands.ts): declared in the feature's commands.ts, beside its routes.
  commands?: Command[];
}
