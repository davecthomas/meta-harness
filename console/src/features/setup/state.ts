import { api, type GitHubConnection, type Trackers, type UserSettings } from "../../api";
import type { ModelKeys } from "../keys/ModelKeys";
import { useData } from "../../data";
import { setupApi, type Pickup } from "./api";

export type StepKey = "github" | "key" | "workspace" | "goal";
export interface SetupStep {
  key: StepKey;
  done: boolean;
  // What the step is called in the list, and what comes next in a sentence: "Next: connect GitHub."
  title: string;
  next: string;
}

// What a tracker asks a user to choose once: their project there, and who they are in it.
export interface Place {
  scheme: string;
  title: string;
  fallback: string;
}

export interface Setup {
  steps: SetupStep[];
  github: GitHubConnection | null;
  keys: ModelKeys | null;
  settings: UserSettings;
  place: Place | null;
}

// Whether the user has every key their work needs: one from each provider Muxxy's models use. Where the planner
// names none (its models could not be read), any key will do, which is what a goal needs to be created.
export function keysDone(keys: ModelKeys): boolean {
  if (keys.deployment_keys) return true;
  const needed = keys.keys.filter((key) => key.needed);
  return needed.length ? needed.every((key) => key.set) : keys.keys.some((key) => key.set);
}

// The setup from what each read found. A deployment without its own GitHub sign-in or users' keys has no step
// for it.
function stepsOf(github: GitHubConnection, keys: ModelKeys, settings: UserSettings, trackers: Trackers, goals: { total?: number | null }): Setup {
  const started = (goals.total ?? 0) > 0;
  const asks = trackers.trackers.find((t) => t.configured && !t.built_in && t.goal_settings.some((s) => s.name === "project"));
  const place = asks ? { scheme: asks.scheme, title: asks.title, fallback: asks.goal_defaults?.project ?? "" } : null;
  const mine = place ? settings.planner.tracker_settings?.[place.scheme] : undefined;
  const placed = settings.planner.repos.length > 0 && (!place || (!!(mine?.project || place.fallback) && !!mine?.assignee));
  const steps: SetupStep[] = [
    ...(github.enabled ? [{ key: "github" as const, done: github.connected, title: "Connect GitHub", next: "connect GitHub" }] : []),
    ...(keys.enabled ? [{ key: "key" as const, done: keysDone(keys), title: "Add your model keys", next: "add your model keys" }] : []),
    // Someone who has a goal chose where it works: they are not asked again.
    { key: "workspace", done: placed || started, title: "Choose where you work", next: "choose where you work" },
    { key: "goal", done: started, title: "Create your first goal", next: "create your first goal" },
  ];
  return { steps, github: github.enabled ? github : null, keys: keys.enabled ? keys : null, settings, place };
}

// The pick-up state of the project the user works in, or null while it is unread, unread for good, or when the
// user's tracker asks for no project. Muxxy picks up only issues in that status, where the tracker has statuses.
export function usePickup(place: Place | null, settings: UserSettings): Pickup | null {
  const project = place ? settings.planner.tracker_settings?.[place.scheme]?.project || place.fallback : "";
  return useData(place && project ? setupApi.pickup(place.scheme, project) : null).data;
}

// The signed-in user's own setup, read from what is saved, so it is the same on every machine. A failed read is
// an error, never a step that is left out: setup would then look done when it is not. more: what that read's
// error said of itself, for Details.
export function useSetup(): { setup: Setup | null; error: string | null; more?: string; refreshing: boolean } {
  const github = useData(api.githubConnection());
  const keys = useData(api.modelKeys());
  const settings = useData(api.settings());
  const trackers = useData(api.trackers());
  const goals = useData(api.goals([], 0, 1));
  const reads = [github, keys, settings, trackers, goals];
  const failed = reads.find((read) => read.error);
  const error = failed?.error ?? null;
  const more = failed?.more;
  const refreshing = reads.some((read) => read.refreshing);
  if (!github.data || !keys.data || !settings.data || !trackers.data || !goals.data) return { setup: null, error, more, refreshing };
  return { setup: stepsOf(github.data, keys.data, settings.data, trackers.data, goals.data), error, more, refreshing };
}

// Finish later, for this browser: the Overview then shows its reminder and no longer opens setup by itself.
// Storage that cannot be read or written opens setup again, which Finish later leaves again.
const LATER = "mh:setup-later";
let later = false;
export function setupLater(): boolean {
  try {
    return later || window.localStorage.getItem(LATER) === "1";
  } catch {
    return later;
  }
}
export function finishLater(): void {
  later = true;
  try {
    window.localStorage.setItem(LATER, "1");
  } catch {
    // Kept for this visit alone.
  }
}
// What a test starts from.
export function forgetLater(): void {
  later = false;
  window.localStorage.removeItem(LATER);
}
