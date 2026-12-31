import type { HealthProblem } from "./api";

// The Health page's search, view, filters and sort, kept in the address so a link opens the same list. Every
// value here selects among what the planner served: what needs attention is its `attention`, never worked out here.

export type View = "attention" | "open" | "dismissed" | "expired" | "all";
export type Priority = "any" | "high";
export type Seen = "hour" | "day" | "week";
export type Sort = "urgent" | "recent" | "frequent";

export interface Filters {
  q: string;
  view: View;
  kinds: string[];
  priority: Priority;
  service: string;
  seen: Seen;
  sort: Sort;
}

export const DEFAULTS: Filters = { q: "", view: "attention", kinds: [], priority: "any", service: "", seen: "week", sort: "urgent" };

export const VIEWS: [View, string][] = [["attention", "Needs attention"], ["open", "All open"], ["dismissed", "Dismissed"], ["expired", "Expired"], ["all", "All"]];
export const SEEN: [Seen, string][] = [["hour", "Last hour"], ["day", "Last day"], ["week", "Last week"]];
export const SORTS: [Sort, string][] = [["urgent", "Most urgent"], ["recent", "Most recent"], ["frequent", "Most frequent"]];

const one = <T extends string>(value: string | null, allowed: [T, string][], otherwise: T): T =>
  (allowed.find(([v]) => v === value)?.[0] ?? otherwise);

// The filters an address asks for; a value the page does not offer reads as its default.
export function readFilters(params: URLSearchParams, kinds: string[]): Filters {
  return {
    q: params.get("q") ?? "",
    view: one(params.get("view"), VIEWS, DEFAULTS.view),
    kinds: (params.get("kind") ?? "").split(",").filter((k) => kinds.includes(k)),
    priority: params.get("priority") === "high" ? "high" : "any",
    service: params.get("service") ?? "",
    seen: one(params.get("seen"), SEEN, DEFAULTS.seen),
    sort: one(params.get("sort"), SORTS, DEFAULTS.sort),
  };
}

// The address for these filters, with each default left out.
export function writeFilters(f: Filters): Record<string, string> {
  const out: Record<string, string> = {};
  if (f.q.trim()) out.q = f.q;
  if (f.view !== DEFAULTS.view) out.view = f.view;
  if (f.kinds.length) out.kind = f.kinds.join(",");
  if (f.priority !== DEFAULTS.priority) out.priority = f.priority;
  if (f.service) out.service = f.service;
  if (f.seen !== DEFAULTS.seen) out.seen = f.seen;
  if (f.sort !== DEFAULTS.sort) out.sort = f.sort;
  return out;
}

// The page at one problem's card, whatever its state. The Health page itself for a link that names no problem.
export const problemCard = (signature: string): string =>
  signature ? `/sysadmin/health?${new URLSearchParams(writeFilters({ ...DEFAULTS, view: "all", q: signature }))}` : "/sysadmin/health";

export const isDefault = (f: Filters) => Object.keys(writeFilters(f)).length === 0;

// Whether a problem holds every word searched for, in what it logged, where, its signature, or the ids and
// titles of what it names.
export function matches(p: HealthProblem, q: string, titles: Record<string, string>): boolean {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const named = [...p.tasks, ...p.goals];
  // A cause's card is found by its title and remedy, and by any line that logged it.
  const logged = (p.places ?? []).flatMap((place) => [place.message, place.service, place.path, place.signature]);
  const routes = (p.routes ?? []).flatMap((route) => [route.selection?.[0]?.key, route.issue?.ref]);
  const cause = p.cause ? [p.cause.title, p.cause.remedy] : [];
  const text = [p.message, p.service, p.logger, p.path, p.signature, p.freshness, p.freshness_reason, ...cause, ...logged, ...routes, ...named, ...named.map((id) => titles[id] ?? "")].join("\n").toLowerCase();
  return words.every((w) => text.includes(w));
}

// Legacy rows have only applies. New rows also distinguish missing evidence and ongoing observation.
const expired = (p: HealthProblem): boolean => p.freshness ? p.freshness === "expired" : p.applies === false;
export const active = (p: Pick<HealthProblem, "freshness" | "applies">): boolean => p.freshness ? p.freshness === "active" : p.applies !== false;

export function inView(p: HealthProblem, view: View): boolean {
  if (view === "attention") return p.attention;
  if (view === "open") return !p.dismissed && !expired(p);
  if (view === "dismissed") return Boolean(p.dismissed);
  if (view === "expired") return expired(p);
  return true;
}

// The High filter includes critical problems, never a past peak.
export const highPriority = (p: Pick<HealthProblem, "freshness" | "applies" | "priority">): boolean => active(p) && (p.priority === "high" || p.priority === "critical");

const seenIn = (p: HealthProblem, seen: Seen) => (seen === "week" ? true : p.counts[seen] > 0);

// The services that logged a problem: every one whose line is on a cause's card.
export const servicesOf = (p: HealthProblem): string[] => [...new Set([p.service, ...(p.places ?? []).map((place) => place.service)])];

type Facet = "view" | "kinds" | "priority" | "service" | "seen";

// Whether a problem passes the search and every filter but the one left out, which its own counts are for.
function passes(p: HealthProblem, f: Filters, titles: Record<string, string>, without?: Facet): boolean {
  return (
    matches(p, f.q, titles) &&
    (without === "view" || inView(p, f.view)) &&
    (without === "kinds" || !f.kinds.length || f.kinds.includes(p.kind)) &&
    (without === "priority" || f.priority === "any" || highPriority(p)) &&
    (without === "service" || !f.service || servicesOf(p).includes(f.service)) &&
    (without === "seen" || seenIn(p, f.seen))
  );
}

// The problems to show, in the order picked: the planner's for Most urgent.
export function shown(problems: HealthProblem[], f: Filters, titles: Record<string, string>): HealthProblem[] {
  const kept = problems.filter((p) => passes(p, f, titles));
  if (f.sort === "recent") return [...kept].sort((a, b) => b.last_seen.localeCompare(a.last_seen));
  if (f.sort === "frequent") return [...kept].sort((a, b) => b.counts.week - a.counts.week);
  return kept;
}

// Before decisions, quiet problems stood apart from the views.
export function quietShown(quiet: HealthProblem[], f: Filters, titles: Record<string, string>): HealthProblem[] {
  return quiet.filter((p) => passes(p, f, titles, p.freshness ? undefined : "view"));
}

export interface Counts {
  views: Record<View, number>;
  kinds: Record<string, number>;
  priority: Record<Priority, number>;
  services: Record<string, number>;
  seen: Record<Seen, number>;
}

// How many problems each choice would show, with the search and the other filters as they are.
export function counts(problems: HealthProblem[], f: Filters, titles: Record<string, string>): Counts {
  const by = (facet: Facet) => problems.filter((p) => passes(p, f, titles, facet));
  const tally = (rows: HealthProblem[], keys: (p: HealthProblem) => string[]) =>
    rows.reduce<Record<string, number>>((all, p) => keys(p).reduce((sum, key) => ({ ...sum, [key]: (sum[key] ?? 0) + 1 }), all), {});
  const forView = by("view");
  const forPriority = by("priority");
  const forSeen = by("seen");
  return {
    views: Object.fromEntries(VIEWS.map(([v]) => [v, forView.filter((p) => inView(p, v)).length])) as Record<View, number>,
    kinds: tally(by("kinds"), (p) => [p.kind]),
    priority: { any: forPriority.length, high: forPriority.filter(highPriority).length },
    services: tally(by("service"), servicesOf),
    seen: Object.fromEntries(SEEN.map(([s]) => [s, forSeen.filter((p) => seenIn(p, s)).length])) as Record<Seen, number>,
  };
}
