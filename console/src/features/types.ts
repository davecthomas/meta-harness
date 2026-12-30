import type { ComponentType, ReactElement } from "react";
import type { Area } from "../access";
import type { Command, SendName } from "../commands";

// What a feature adds to the console: its routes, its entries in the navigation, and its commands.
export interface Feature {
  // area: the area of the access table the page shows, or several when it shows more than one (access.ts). Anyone who
  // reads none of them and opens its address is told so, and not shown the page.
  routes: { path: string; element: ReactElement; area?: Area | readonly Area[] }[];
  // section: the navigation group; the Admin entries share one menu at the bottom of the pane, and Help sits
  // just above it. area: as the route's, so the entry shows only to someone who reads one of them. history: what the
  // entry opens to in the pane, such as every goal, current and past, or the page's tabs.
  nav: {
    section: "Operate" | "Admin" | "Help";
    label: string;
    // says: one sentence of what the page shows. phrases: three to six things a person would say to go there
    // (speech/pages.ts).
    says: string;
    phrases: string[];
    to: string;
    icon: ComponentType<{ size?: number; stroke?: number }>;
    area?: Area | readonly Area[];
    history?: ComponentType;
    // last: placed after the entries that open in the pane. badge: a count shown at the entry's right.
    last?: boolean;
    badge?: ComponentType;
    // The keyboard shortcut that opens the page, each key apart: "g o". The page's command carries it.
    keys?: string;
    // The sends the page's forms run, which the page's command names (commands.ts Command.names).
    names?: readonly SendName[];
  }[];
  // A page the features' navigation does not hold, beside its route: New goal, whose button the pane draws itself, or
  // one that takes a goal or a task. The address keeps `:goal` or `:task` where the id goes, and `takes` says which (the
  // planner's shape).
  pages?: {
    label: string;
    says: string;
    phrases: string[];
    address: string;
    takes: Record<string, { kind: "goal" | "task" }>;
    area?: Area | readonly Area[];
    // Whether the page has a form that voice can fill in (speech/form.ts).
    form?: true;
  }[];
  // What the feature lets a person do besides opening a navigation entry, which is a command already
  // (commands.ts): declared in the feature's commands.ts, beside its routes.
  commands?: Command[];
}
