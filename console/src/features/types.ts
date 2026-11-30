import type { ComponentType, ReactElement } from "react";

// What a feature adds to the console: its routes, and its entries in the navigation.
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
  }[];
}
