import { useSyncExternalStore } from "react";
import { errorText } from "./components/ReadFailed";

// How a page loads what it shows (docs/specs/service-classes/12-console-loading.md).
//
// A page names its data with a key and says how to read it: `useData("supervisor", api.supervisor)`. Every
// page showing the same key shares one copy and one read. After anything that can change it, `changed(key)`
// reads it again for all of them at once, so two pages never disagree. A read that fails keeps what was shown
// and gives the reason. No page writes its own effect, timer or loading flag for this.

export interface Data<T> {
  // What was last read, or null before the first read ends.
  data: T | null;
  // Why the last read failed, or null. The data it had stays.
  error: string | null;
  // Whether nothing has been read yet.
  loading: boolean;
  // When the data shown was read, so a reading that could not be refreshed can say how old it is.
  readAt: number | null;
}

interface Kept {
  shown: Data<unknown>;
  load: () => Promise<unknown>;
  watching: Set<() => void>;
  reading: Promise<void> | null;
  timer: ReturnType<typeof setInterval> | undefined;
  every: number;
  subscribe?: (tell: () => void) => () => void;
}

const kept = new Map<string, Kept>();
const NOTHING: Data<unknown> = { data: null, error: null, loading: true, readAt: null };

function entry(key: string, load: () => Promise<unknown>): Kept {
  let found = kept.get(key);
  if (!found) {
    found = { shown: NOTHING, load, watching: new Set(), reading: null, timer: undefined, every: 0 };
    kept.set(key, found);
  }
  found.load = load;
  return found;
}

function read(found: Kept): Promise<void> {
  found.reading ??= found
    .load()
    .then(
      (data) => {
        found.shown = { data, error: null, loading: false, readAt: Date.now() };
      },
      (err: unknown) => {
        found.shown = { ...found.shown, error: errorText(err), loading: false };
      },
    )
    .finally(() => {
      found.reading = null;
      for (const tell of found.watching) tell();
    });
  return found.reading;
}

// Reads again, now, everything whose key is `key` or starts with `key` and a colon, for every page showing
// it. Call it after anything the person does that can change that data.
export function changed(key: string): Promise<void> {
  const reads = [...kept].filter(([k, found]) => (k === key || k.startsWith(`${key}:`)) && found.watching.size).map(([, found]) => read(found));
  return Promise.all(reads).then(() => undefined);
}

// Shows `data` as what `key` holds, for every page showing it: a change's own answer is the newest reading,
// so no second read is needed after it.
export function put<T>(key: string, data: T): void {
  const found = kept.get(key);
  if (!found) return;
  found.shown = { data, error: null, loading: false, readAt: Date.now() };
  for (const tell of found.watching) tell();
}

// One subscribe function per key, kept for its life: React subscribes again whenever it is given a new one,
// and a first subscriber starts a read, so a new one each render would read without end.
function subscribe(found: Kept): (tell: () => void) => () => void {
  found.subscribe ??= (tell) => {
    found.watching.add(tell);
    if (found.watching.size === 1) {
      void read(found);
      // A tab out of view is not kept current: it reads again the moment it is looked at (below).
      if (found.every > 0) found.timer = setInterval(() => void (document.hidden || read(found)), found.every);
    }
    return () => {
      found.watching.delete(tell);
      if (!found.watching.size && found.timer !== undefined) {
        clearInterval(found.timer);
        found.timer = undefined;
      }
    };
  };
  return found.subscribe;
}

// The data named `key`, read with `load` when the first page shows it, and again every `every` milliseconds
// while any page does (0: only when `changed` says so). Pages asking for one key at different paces get the
// fastest.
export function useData<T>(key: string, load: () => Promise<T>, every = 0): Data<T> {
  const found = entry(key, load);
  if (every > 0 && (!found.every || every < found.every)) found.every = every;
  return useSyncExternalStore(subscribe(found), () => found.shown) as Data<T>;
}

// Everything shown reads again the moment anything in the work changes (goals/goalSync.ts), so every page moves
// together and none waits for its own timer. A tab that comes back into view does the same.
function readShown(): void {
  for (const found of kept.values()) if (found.watching.size) void read(found);
}
if (typeof window !== "undefined") {
  window.addEventListener("mh:work-changed", readShown);
  // A tab that was out of view reads the latest as soon as it is looked at again.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) readShown();
  });
}

// Forgets everything read: between tests, which each start with their own data.
export function forget(): void {
  for (const found of kept.values()) if (found.timer !== undefined) clearInterval(found.timer);
  kept.clear();
}
