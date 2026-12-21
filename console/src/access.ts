import { createContext, createElement, useContext, useMemo, type ReactNode } from "react";
import { api } from "./api";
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
}

function access(level: (area: Area) => Level): Access {
  return {
    level,
    reads: (area) => (typeof area === "string" ? [area] : area).some((one) => atLeast(level(one), "read")),
    changes: (area) => atLeast(level(area), "change"),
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

// The viewer's level for the thing the part of the page inside shows. Outside every `Holds`, a control changes what it
// sits on (a person's own settings, the shell's own controls).
const Holding = createContext<Level>("change");

export function Holds({ level, children }: { level: Level; children: ReactNode }) {
  return createElement(Holding.Provider, { value: level }, children);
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
