import { useCallback, useEffect, useState } from "react";
import { api, type GitHubConnection, type UserSettings } from "../../api";
import { errorText } from "../../components/ReadFailed";
import { keysApi, type ModelKeys } from "../keys/ModelKeys";
import { notMoved } from "../../client";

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

async function read(): Promise<Setup> {
  // A deployment without its own GitHub sign-in or users' keys has no step for it. A failed read is an error,
  // never a step that is left out: setup would then look done when it is not.
  const [github, keys, settings, trackers, goals] = await Promise.all([
    notMoved(api.githubConnection()),
    keysApi.mine(),
    notMoved(api.settings()),
    notMoved(api.trackers()),
    notMoved(api.goals([], 0, 1)),
  ]);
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

// The signed-in user's own setup, read from what is saved, so it is the same on every machine.
export function useSetup(): { setup: Setup | null; error: string | null; reload: () => Promise<void> } {
  const [setup, setSetup] = useState<Setup | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(
    () =>
      read().then(
        (found) => {
          setSetup(found);
          setError(null);
        },
        (err) => setError(errorText(err)),
      ),
    [],
  );
  useEffect(() => void reload(), [reload]);
  return { setup, error, reload };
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
