import { createContext, createElement, useContext, useMemo, type ReactNode } from "react";
import { api, type Goal, type Task } from "./api";
import { useData } from "./data";

// What the signed-in person may do, as the server says it (access_levels.py, docs/technical-design.md "Users"). The
// console reads it and never works access out from a role: GET /v1/me gives each area's level, and each goal and task
// row its own (`access`). No page checks a role. A part of a page about one thing (a goal, a task, a configuration
// kind, an admin area) says the viewer's level for it with `Holds`, and every shared control that sends
// (ActionButton, ConfirmButton, ActionMenu, ActionIconButton, ActionMultiSelect, InlineField and CommandButton, which
// draws one of them) reads it: on a thing the viewer can only read, the control is not drawn and a field shows its
// value. The server holds every change to the same table.

// The levels, lowest first: each holds the ones before it.
export const LEVELS = ["none", "read", "approve", "change"] as const;
export type Level = (typeof LEVELS)[number];

// An area of the access table, by its name there: a goal area (own_goal, system_goal, team_goal, others_goal), a
// configuration kind (ai_models, advanced, ...), or another area (health, logs, audit_changes, costs, users, ...).
export type Area = string;

// Whether a level holds another: change holds approve, approve holds read, and read holds none.
export function atLeast(found: Level, wanted: Level): boolean {
  return LEVELS.indexOf(found) >= LEVELS.indexOf(wanted);
}

// What GET /v1/me says of the person that access reads: each area's level, and the roles a server from before the
// levels serves alone.
export interface Served {
  roles?: string[];
  areas?: Record<string, Level>;
}

export interface Access {
  // The person's level for an area.
  level: (area: Area) => Level;
  // Whether they read the area, or any of several.
  reads: (area: Area | readonly Area[]) => boolean;
  // Whether they change the area.
  changes: (area: Area) => boolean;
  // What the menu of the admin pages is called: whoever changes the users is a sysadmin, so it says Sysadmin to them
  // and System settings to everyone else, who read some of its pages.
  adminMenu: string;
}

function access(level: (area: Area) => Level): Access {
  return {
    level,
    reads: (area) => (typeof area === "string" ? [area] : area).some((one) => atLeast(level(one), "read")),
    changes: (area) => atLeast(level(area), "change"),
    adminMenu: atLeast(level("users"), "change") ? "Sysadmin" : "System settings",
  };
}

// The person's access from what GET /v1/me served. A deploy runs old and new services side by side for a few
// seconds, and an edge from before the levels serves no `areas`: then a sysadmin changes every area and anyone else
// none, as the console's rule was before them.
export function accessOf(me: Served | null | undefined): Access {
  const areas = me?.areas;
  if (areas) return access((area) => areas[area] ?? "none");
  const admin = (me?.roles ?? []).includes("admin");
  return access(() => (admin ? "change" : "none"));
}

// The person's access as GET /v1/me serves it, read through the store: what App provides every page.
export function useServedAccess(): Access {
  const me = useData(api.me()).data;
  return useMemo(() => accessOf(me), [me]);
}

// A part shown outside the shell, as in a test of it alone, is shown as a sysadmin sees it. The shell always says
// what the person may do (App.tsx).
const EVERY_AREA = access(() => "change");
const Areas = createContext<Access>(EVERY_AREA);

export const AccessProvider = Areas.Provider;

export function useAccess(): Access {
  return useContext(Areas);
}

// The viewer's level for a goal or task row: its `access` as the service serves it, else from `mine`, which a service
// from before `access` serves alone. A row with neither comes from before both, when every row a person saw was theirs.
export function rowLevel(row: { access?: Level; mine?: boolean } | null | undefined): Level {
  if (row?.access) return row.access;
  return row?.mine === false ? "read" : "change";
}

// Who can change a goal, for a reader who may not: a sysadmin for a goal Muxxy runs on itself, and its owner for any
// other. The one place these words are written (the label of a read-only page, Change goal).
export function whoChanges(goal: Pick<Goal, "audience" | "owner" | "owner_name" | "created_by">): string {
  if (goal.audience === "sysadmin") return AN_ADMIN;
  return `Only its owner, ${goal.owner_name || goal.owner || goal.created_by}, can change this`;
}

export const AN_ADMIN = "Only an admin can change this";

// What a `Holds` is told the part of the page shows: an area of the access table, a goal, or a task (with its goal, once
// read). Or only a level, for a part such as a row of a list, which says nothing of who can change it.
export type Shown =
  | { area: Area; goal?: undefined; task?: undefined; level?: undefined }
  | { goal: Goal; area?: undefined; task?: undefined; level?: undefined }
  | { task: Task; goal?: Goal | null; area?: undefined; level?: undefined }
  | { level: Level; area?: undefined; goal?: undefined; task?: undefined };

// The viewer's level for the thing the part of the page inside shows. Outside every `Holds`, a control changes what it
// sits on (a person's own settings, the shell's own controls).
const Holding = createContext<Level>("change");

// Who can change the thing the part inside shows, when the viewer cannot: what the read-only label says (PageHeader).
const Saying = createContext<string | null>(null);

// Tells the part inside what it shows. `Holds` works out the viewer's level for it and, for a viewer who cannot change
// it, who can. A page's header draws that as the read-only label (components/ReadOnly.tsx).
export function Holds({ children, ...shown }: Shown & { children: ReactNode }) {
  const access = useAccess();
  let level: Level;
  let says: string = AN_ADMIN;
  if (shown.area !== undefined) level = access.level(shown.area);
  else if (shown.task) {
    level = rowLevel(shown.task);
    // One who may approve its change has buttons on its page, so it is not read only to them.
    if (shown.task.approval?.presses?.length || shown.task.standing?.moves?.length) says = "";
    else if (shown.goal) says = whoChanges(shown.goal);
    // Its goal is still being read: say nothing until its owner is known.
    else if (shown.task.goal_id) says = "";
  } else if (shown.goal) {
    level = rowLevel(shown.goal);
    says = whoChanges(shown.goal);
  } else level = shown.level ?? "change";
  const label = shown.level === undefined && !atLeast(level, "change") && says ? says : null;
  return createElement(Holding.Provider, { value: level }, createElement(Saying.Provider, { value: label }, children));
}

// Who can change what the page shows, when the viewer may only read it; null when they may change it.
export function useReadOnlySays(): string | null {
  return useContext(Saying);
}

// The controls the server lists for the viewer on a thing they may otherwise only read: a move its row lists (a
// sysadmin's Stop, an approval) or an item of their needs list. The server decided, so they are drawn.
export function Offered({ children }: { children: ReactNode }) {
  return createElement(Holding.Provider, { value: "change" }, children);
}

// Whether a control that changes the thing it sits on is drawn here: only for a viewer who may change it.
export function useMayChange(): boolean {
  return atLeast(useContext(Holding), "change");
}
