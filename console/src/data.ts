import { useEffect, useId, useRef, useSyncExternalStore } from "react";
import { errorText } from "./components/ReadFailed";

// How a page loads what it shows (AGENTS.md).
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
  // The one read that follows the read in flight, when a change was heard during it.
  next: Promise<void> | null;
  // Whether the read in flight began in this same turn: it has not left yet, so it will see every change
  // already heard.
  fresh: boolean;
  timer: ReturnType<typeof setInterval> | undefined;
  every: number;
  // The pace each page showing this asked for. The fastest is the one kept.
  paces: Map<string, number>;
  // Whether it is read while the tab is out of view too: for what the person is notified of.
  always: boolean;
  subscribe?: (tell: () => void) => () => void;
}

const kept = new Map<string, Kept>();
const NOTHING: Data<unknown> = { data: null, error: null, loading: true, readAt: null };

function entry(key: string, load: () => Promise<unknown>): Kept {
  let found = kept.get(key);
  if (!found) {
    found = { shown: NOTHING, load, watching: new Set(), reading: null, next: null, fresh: false, timer: undefined, every: 0, paces: new Map(), always: false };
    kept.set(key, found);
  }
  found.load = load;
  return found;
}

// Reads what `found` holds. Two reads at once are one. changed: something changed, so a read that left earlier
// may hold the old state: one more read follows it, however many changes are heard meanwhile, and the promise
// ends with that one.
function read(found: Kept, changed = false): Promise<void> {
  if (found.reading && changed && !found.fresh) {
    found.next ??= found.reading.then(() => {
      found.next = null;
      return read(found);
    });
    return found.next;
  }
  if (found.reading) return found.reading;
  found.fresh = true;
  queueMicrotask(() => {
    found.fresh = false;
  });
  found.reading = found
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
  const reads = [...kept].filter(([k, found]) => (k === key || k.startsWith(`${key}:`)) && found.watching.size).map(([, found]) => read(found, true));
  return Promise.all(reads).then(() => undefined);
}

// Reads `key` now with `load`, whether or not a page shows it yet: for a list a change must refresh before the
// page that shows it is drawn. Two calls at once make one read, and a call during a read is answered by a read
// that began after the call.
export function readNow<T>(key: string, load: () => Promise<T>): Promise<void> {
  return read(entry(key, load), true);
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
      retime(found);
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

// Reads on the fastest pace any page showing the data asks for now, and on none when none asks for one.
function retime(found: Kept): void {
  const every = Math.min(...[...found.paces.values()].filter((pace) => pace > 0), Infinity);
  const next = Number.isFinite(every) ? every : 0;
  if (next === found.every && (found.timer !== undefined || !next)) return;
  found.every = next;
  if (found.timer !== undefined) clearInterval(found.timer);
  found.timer = undefined;
  // A tab out of view is not kept current: it reads again the moment it is looked at (below).
  if (next > 0 && found.watching.size) found.timer = setInterval(() => void ((document.hidden && !found.always) || read(found)), next);
}

const NOT_ASKED: Data<unknown> = { data: null, error: null, loading: false, readAt: null };
const idle = (): (() => void) => () => undefined;

// The data named `key`, read with `load` when the first page shows it, and again every `every` milliseconds
// while any page does (0: only when `changed` says so). Pages asking for one key at different paces get the
// fastest, and a page may change its pace as what it shows changes. A null key reads nothing: for data a page
// shows only some of the time. always: read while the tab is out of view too, for what the person is notified of.
export function useData<T>(key: string | null, load: () => Promise<T>, every = 0, always = false): Data<T> {
  const id = useId();
  const found = key === null ? null : entry(key, load);
  if (found && always) found.always = true;
  useEffect(() => {
    if (!found) return;
    found.paces.set(id, every);
    retime(found);
    return () => {
      found.paces.delete(id);
      retime(found);
    };
  }, [found, id, every]);
  return useSyncExternalStore(found ? subscribe(found) : idle, () => (found ? found.shown : NOT_ASKED)) as Data<T>;
}

// What `key` holds now, or null before its first read: for a change that shows its own result at once (`put`).
export function shown<T>(key: string): T | null {
  return (kept.get(key)?.shown.data as T | undefined) ?? null;
}

// Runs `reread` every `every` milliseconds while `going`, and when the tab comes back into view: for a page
// whose read is bound up with what the person is doing on it (a page of a list, an approval under way), which
// keeps its own copy. A tab out of view is left alone unless `always`. Everything else reads with useData.
export function useReread(reread: () => void, every: number, going = true, always = false): void {
  const latest = useRef(reread);
  latest.current = reread;
  useEffect(() => {
    if (!going || every <= 0) return;
    const again = () => void ((document.hidden && !always) || latest.current());
    const timer = setInterval(again, every);
    document.addEventListener("visibilitychange", again);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", again);
    };
  }, [going, every, always]);
}

// Everything shown reads again the moment anything in the work changes (goals/goalSync.ts), so every page moves
// together and none waits for its own timer. A tab that comes back into view does the same.
function readShown(): void {
  for (const found of kept.values()) if (found.watching.size) void read(found, true);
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
