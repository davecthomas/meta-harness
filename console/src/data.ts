import { useEffect, useId, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { ApiError, run, type About, type Change as Told, type Read, type Row, type RowKind, type SendAbout } from "./client";
import { errorMore, errorText } from "./errorText";

// How a page loads what it shows (AGENTS.md).
//
// A page names what it shows with a described read: `useData(api.supervisor())`. The read's path is its key, so
// every part showing the same path shares one copy and one read. The description says what makes the answer out
// of date, and `changed` reads again exactly the reads a change touches, for every part at once. A task or a
// goal is one row: when one arrives, every list holding it shows it. A read that fails keeps what was shown and
// gives the reason. A part whose range or filter is in the path keeps what it showed while the new read is out
// (`keep`). A read whose every answer is a paid model call (`once`) is read when a part starts to show it or a person
// asks, and a change reads only the rows it holds. No page writes its own effect, timer, loading flag or copy of an
// answer for this.

export interface Data<T> {
  // What was last read, or null before the first read ends. A part that keeps (useData's `keep`) shows the read
  // before's answer until this read's first answer lands.
  data: T | null;
  // Why the last read failed, or null. The data it had stays.
  error: string | null;
  // What the error that failed the last read said of itself, when it was no answer from the service: `error` is
  // then a fixed sentence, and a page shows this under Details (ReadFailed's `more`), as a failed send does.
  more?: string;
  // The status the service answered the last failed read with, when it answered: a page that tells a refusal
  // (403) from a service that is down says so by it.
  status?: number;
  // The Advanced setting the last failed read's error names, by key, for a sysadmin's link to its field beside the
  // error (ErrorAlert's `field`).
  fixField?: string;
  // Whether nothing has been read yet.
  loading: boolean;
  // When the data shown was read, so a reading that could not be refreshed can say how old it is.
  readAt: number | null;
  // Whether what is shown is being read again, or, when a part keeps, a new read that will replace it is out.
  refreshing: boolean;
}

// Something changed, and when it was made, in ms, when the stream says so (changes.ts): a part that follows the
// rows a change names asks whether a row it reads changed then (useNamed).
export interface Change extends Told {
  at?: number;
  // Whether it is a win (wins.ts).
  win?: boolean;
}

interface Kept {
  read: Read<unknown>;
  shown: Data<unknown>;
  watching: Set<() => void>;
  reading: Promise<void> | null;
  // The one read that follows the read in flight, when a change was heard during it.
  next: Promise<void> | null;
  // Whether the read in flight began in this same turn: it has not left yet, so it will see every change
  // already heard.
  fresh: boolean;
  timer: ReturnType<typeof setInterval> | undefined;
  // The read that follows a failed one, or an answer the service is already replacing (`renewing`).
  again: ReturnType<typeof setTimeout> | undefined;
  // The one read at the time the answer names (`until`).
  due: ReturnType<typeof setTimeout> | undefined;
  // The error the last failed read ended with, for `fresh` to reject with whole.
  failure?: unknown;
  // When a send's answer was put in: a read that began before it holds an older state, and is not shown.
  putAt?: number;
  every: number;
  // The pace each part showing this asked for. The fastest is the one kept.
  paces: Map<string, number>;
  subscribe?: (tell: () => void) => () => void;
  // Ends when the store forgets what it read (`forget`). After that the entry reads nothing: a read of it that is
  // under way sends no further try and shows nothing, and a part showing it does not put it back in the store.
  ends: AbortSignal;
}

// Only the store sees a private search's key. Diagnostics use the path alone.
const keyOf = (described: Read<any>) => described.key ?? described.path;
const kept = new Map<string, Kept>();
// Ended by `forget`, which then makes a new one: every entry made before it ends with it.
let forgetting = new AbortController();
const NOTHING: Data<unknown> = { data: null, error: null, loading: true, readAt: null, refreshing: false };

// Reads are numbered as they begin, and so is an answer put straight in. A row is replaced only by one that
// began later, so a slow read that lands late never puts an old row over a new one.
let began = 0;
const rows = new Map<string, { row: Row; at: number }>();
// When each deleted row was deleted: a read that began before then does not bring it back.
const deleted = new Map<string, number>();
const MOST_ROWS = 5000;
const goneSince = (key: string, at: number) => (deleted.get(key) ?? 0) > at;

// How to read one row alone, by its kind: the API module that describes the read says so (`rowsAre`).
const alone: Partial<Record<RowKind, (id: string) => Read<any>>> = {};
export function rowsAre(kind: RowKind, described: (id: string) => Read<any>): void {
  alone[kind] = described;
}

// The newest row the store holds for a task or a goal, from whichever read brought it, or null when no read has.
export function held(kind: RowKind, id: string): Row | null {
  return rows.get(`${kind}:${id}`)?.row ?? null;
}

// How many reads the store keeps. Past it, the oldest that no part shows and no read is under way for go: a
// tab left open for days would otherwise keep every task it ever read alone.
const MOST_KEPT = 400;

function entry(described: Read<any>): Kept {
  let found = kept.get(keyOf(described));
  if (!found) {
    if (kept.size >= MOST_KEPT) {
      for (const [path, old] of kept) {
        if (kept.size < MOST_KEPT * 0.8) break;
        if (!old.watching.size && !old.reading) drop(path, old);
      }
    }
    found = { read: described, shown: NOTHING, watching: new Set(), reading: null, next: null, fresh: false, timer: undefined, again: undefined, due: undefined, every: 0, paces: new Map(), subscribe: undefined, ends: forgetting.signal };
    kept.set(keyOf(described), found);
  }
  found.read = described;
  return found;
}

function drop(path: string, found: Kept): void {
  if (found.timer !== undefined) clearInterval(found.timer);
  clearTimeout(found.again);
  clearTimeout(found.due);
  kept.delete(path);
}

// How long after a read fails it is read again, while a part shows it: no change may come to read it sooner.
export const READ_AGAIN_MS = 30_000;
// How long after an answer that says `renewing` it is read again. A service that keeps a slow answer serves its last
// one while it builds the next (kept.py `at_once`), and no event says when the next is built.
export const RENEWED_MS = 1000;
// How long after the time an answer names it is read again: a browser's clock may run a little ahead of the service's,
// and a read from before that time would answer as it did.
export const PAST_DUE_MS = 1000;
// The longest wait a browser's timer takes. The stream of changes opens again long before it, and everything on screen
// is read then.
const LONGEST_WAIT_MS = 2 ** 31 - 1;
const renewing = (data: unknown): boolean => (data as { renewing?: unknown } | null)?.renewing === true;
// What a part says under a read that failed: the store reads it again by itself, so nobody needs to reload.
export const READS_AGAIN = `The page tries again in ${READ_AGAIN_MS / 1000} seconds.`;

const same = (a: unknown, b: unknown) => a === b || JSON.stringify(a) === JSON.stringify(b);
const isRow = (data: unknown): data is Row => !!data && typeof (data as Row).id === "string";

// A row arrived, in a read that began at `at` or in an answer put in then. Every other read holding the row
// shows it: `told` collects those. A list the row no longer belongs in drops it. A list it belongs in and
// lacks goes in `lacking` when the row came alone: the order and the page are the service's, so that list is
// read again. A list's own rows are no news of one row, and say nothing of what another list lacks.
function arrived(kind: RowKind, row: Row, at: number, from: Kept | null, told: Set<Kept>, lacking: Set<Kept> | null): void {
  const key = `${kind}:${row.id}`;
  const held = rows.get(key);
  if ((held && held.at > at) || goneSince(key, at)) return;
  rows.set(key, { row, at });
  if (rows.size > MOST_ROWS) for (const old of [...rows.keys()].slice(0, MOST_ROWS / 5)) rows.delete(old);
  for (const other of kept.values()) {
    const data = other.shown.data;
    if (other === from || data === null) continue;
    const about = other.read.about;
    if (about.row === kind && isRow(data) && data.id === row.id) {
      // The row's own read holds more than the row: what only its page shows stays.
      if (Object.entries(row).some(([name, value]) => !same((data as any)[name], value))) {
        other.shown = { ...other.shown, data: { ...data, ...row } };
        told.add(other);
      }
    } else if (about.rows?.kind === kind) {
      const list = about.rows.of(data);
      const at = list.findIndex((r) => r.id === row.id);
      // A list whose rows only the service picks keeps the rows it has, and gains none.
      const belongs = about.rows.holds ? about.rows.holds(row) : at >= 0;
      if (at >= 0 && belongs && same(list[at], row)) continue;
      if (at < 0 && (!belongs || about.once)) continue;
      if (at < 0) {
        lacking?.add(other);
        continue;
      }
      const next = belongs ? list.map((r, i) => (i === at ? row : r)) : list.filter((_, i) => i !== at);
      other.shown = { ...other.shown, data: about.rows.put(data, next) };
      told.add(other);
    }
  }
}

// What `found` now shows: `data`, from a read that began at `at` or an answer put in then. A row the store
// holds from a later read stays as it is, and every row this brings goes to the other reads holding it.
function land(found: Kept, data: unknown, at: number): void {
  if (found.putAt !== undefined && at < found.putAt) {
    // A send's answer, put in after this read left, is newer than what it brings.
    found.shown = { ...found.shown, loading: false, refreshing: false };
    for (const tell of found.watching) tell();
    return;
  }
  const about = found.read.about as About<any>;
  const told = new Set<Kept>([found]);
  const lacking = new Set<Kept>();
  const newer = (kind: RowKind, row: Row) => {
    const held = rows.get(`${kind}:${row.id}`);
    return held && held.at > at ? held.row : null;
  };
  if (about.row && isRow(data)) {
    const later = newer(about.row, data);
    if (later) data = { ...data, ...later };
    else arrived(about.row, data, at, found, told, lacking);
  } else if (about.rows && data !== null) {
    const list = about.rows.of(data);
    const kind = about.rows.kind;
    const now = list.flatMap((row) => {
      if (goneSince(`${kind}:${row.id}`, at)) return [];
      const later = newer(kind, row);
      return later ? (!about.rows!.holds || about.rows!.holds(later) ? [later] : []) : [row];
    });
    if (now.length !== list.length || now.some((row, i) => row !== list[i])) data = about.rows.put(data, now);
    for (const row of now) arrived(kind, row, at, found, told, null);
  }
  found.shown = { data, error: null, loading: false, readAt: Date.now(), refreshing: false };
  found.failure = undefined;
  clearTimeout(found.again);
  found.again = undefined;
  if (renewing(data)) readLater(found, RENEWED_MS);
  show(told);
  for (const other of lacking) {
    if (other.watching.size) void read(other, true);
    else drop(keyOf(other.read), other);
  }
}

// Tells the parts that show each of these what it now holds, and waits for the time its answer names.
function show(told: ReadonlySet<Kept>): void {
  for (const found of told) {
    readWhenDue(found);
    for (const tell of found.watching) tell();
  }
}

// When `found` is read again for the time its answer names (`until`), in ms, or null when it names none.
function dueAt(found: Kept): number | null {
  const named = found.shown.data === null ? null : found.read.about.until?.(found.shown.data);
  const at = named === null || named === undefined ? NaN : new Date(named).getTime();
  return Number.isNaN(at) ? null : at + PAST_DUE_MS;
}

// Reads `found` once at the time its answer names, while a part shows it. A time that has passed starts no read: the
// answer was read after it.
function readWhenDue(found: Kept): void {
  clearTimeout(found.due);
  found.due = undefined;
  const wait = (dueAt(found) ?? 0) - Date.now();
  if (wait <= 0 || wait > LONGEST_WAIT_MS) return;
  found.due = setTimeout(() => {
    found.due = undefined;
    if (found.watching.size && (!hidden() || found.read.about.always)) void read(found, true);
  }, wait);
}

// Whether the time the answer of `found` names came after it was read, as it may while the tab is out of view.
function overdue(found: Kept): boolean {
  const at = dueAt(found);
  return at !== null && at <= Date.now() && (found.shown.readAt ?? 0) < at;
}

// Reads again all that `found` shows, for a change that names no row or for changes it may have missed. A read that
// runs once keeps its answer, and each row it holds is read alone.
function readAgain(found: Kept): Promise<void> {
  const { once, rows: list } = found.read.about;
  if (!once) return read(found, true);
  const one = list && alone[list.kind];
  if (!one || found.shown.data === null) return Promise.resolve();
  return Promise.all(list.of(found.shown.data).map((row) => readNow(one(row.id)))).then(() => undefined);
}

// Reads `found` again after `ms`, while a part shows it: no change comes to say when.
function readLater(found: Kept, ms: number): void {
  clearTimeout(found.again);
  found.again = setTimeout(() => {
    found.again = undefined;
    if (found.watching.size && (!hidden() || found.read.about.always)) void read(found);
  }, ms);
}

// Reads what `found` holds. Two reads at once are one. changed: something changed, so a read that left earlier
// may hold the old state: one more read follows it, however many changes are heard meanwhile, and the promise
// ends with that one.
function read(found: Kept, changed = false): Promise<void> {
  if (found.ends.aborted) return Promise.resolve();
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
  const at = ++began;
  if (found.shown.data !== null && !found.shown.refreshing) {
    found.shown = { ...found.shown, refreshing: true };
    for (const tell of found.watching) tell();
  }
  // An answer the store cannot hold fails the read as an answer that never came does: what was shown stays.
  // A read the store forgot meanwhile shows nothing, and neither its answer nor its failure starts another read.
  found.reading = run(found.read, found.ends)
    .then((data) => {
      if (!found.ends.aborted) land(found, data, at);
    })
    .catch((err: unknown) => {
      if (found.ends.aborted) return;
      if (!(err instanceof ApiError)) console.error(`${found.read.path}: ${found.read.post ? "search failed" : String(err)}`);
      found.failure = err;
      found.shown = { ...found.shown, error: errorText(err), more: errorMore(err), status: err instanceof ApiError ? err.status : undefined, fixField: err instanceof ApiError ? err.fixField || undefined : undefined, loading: false, refreshing: false };
      if (!found.read.about.once) readLater(found, READ_AGAIN_MS);
      for (const tell of found.watching) tell();
      // A row read alone for the lists that hold it: those lists, which parts show, are read whole instead.
      if (!found.watching.size) for (const list of holding(found)) void read(list, true);
    })
    .finally(() => {
      found.reading = null;
    });
  return found.reading;
}

// The lists that parts show, that hold the row a read alone is for and that may be read whole.
function holding(found: Kept): Kept[] {
  const kind = found.read.about.row;
  const one = kind && alone[kind];
  if (!one) return [];
  return [...kept.values()].filter((list) => {
    const about = list.read.about;
    if (about.once || about.rows?.kind !== kind || !list.watching.size || list.shown.data === null) return false;
    return about.rows.of(list.shown.data).some((row) => keyOf(one(row.id)) === keyOf(found.read));
  });
}

// Whether a change touches a read: the read is `on` one of the change's kinds, and they name the same goal or
// task, or one of them names none. "read": read it again. A set of ids: the read is a list of rows and the
// change names one of them, so that row is read alone and the list is left as it is. The row's arrival then
// moves it into or out of each list (`arrived`). A row that changes because another did has an event of its
// own: the scheduler records `task_held` for each task whose hold changes.
// first: the read has no answer yet. A list on its first read may have left before the change, and a row read
// alone would not put a row the list lacks into it, so the list is read again whole. A read that runs once is never
// read whole for a row a change names, and a change that names a task and no goal says nothing of its goals.
function touches(about: About<any>, changes: readonly Change[], first = false): "read" | Set<string> | null {
  let ids: Set<string> | null = null;
  for (const change of changes) {
    if (about.goal && change.goal && about.goal !== change.goal) continue;
    if (about.task && change.task && about.task !== change.task) continue;
    if (!change.kinds.some((kind) => about.on.includes(kind))) continue;
    const kind = about.rows?.kind;
    const id = kind === "task" ? change.task : kind === "goal" ? change.goal : null;
    if (about.once && !id && (change.task || change.goal)) continue;
    if (!kind || !id || !alone[kind] || (!about.once && (!about.rows?.holds || first))) return "read";
    (ids ??= new Set()).add(id);
  }
  return ids;
}

// Whether a change touches what the store holds for a read (`touches`). An answer that is read once gains no row, so
// only the rows it holds count, or, while it is being read, every row that may be in it.
function touched(found: Kept, changes: readonly Change[]): ReturnType<typeof touches> {
  const { about } = found.read;
  const how = touches(about, changes, found.shown.data === null);
  if (!about.once || !(how instanceof Set) || found.reading) return how;
  const ids = found.shown.data === null ? [] : about.rows!.of(found.shown.data).map((row) => row.id).filter((id) => how.has(id));
  return ids.length ? new Set(ids) : null;
}

// What a tab out of view heard: read when it is looked at again. "all" when it heard too much to keep.
let noted: Change[] | "all" = [];
const MOST_NOTED = 500;
const hidden = () => typeof document !== "undefined" && document.hidden;
// The tasks and goals the changes a tab out of view heard name, the newest MOST_NOTED of each: kept when it stops
// keeping each change, so the parts that follow them are told once it is looked at again (useNamed).
const nobody = (): Named => ({ task: new Map(), goal: new Map() });
let namedAway = nobody();

// Says what changed. Every read on screen that a change touches is read again, for every part showing it, and
// the promise ends when those reads have landed. A read on no screen is dropped, and read when a part next
// shows it. A tab out of view notes the changes and reads them when it is looked at, except what the person is
// notified of. The stream calls this (changes.ts), and so does a page after its own send. except: the path a send's
// answer was just put into (`sent`), which is left as it is.
export function changed(what: Change | readonly Change[], except: string | null = null): Promise<void> {
  const changes: readonly Change[] = Array.isArray(what) ? what : [what as Change];
  const away = hidden();
  const rowsNamed = named(changes);
  if (away && noted !== "all") noted = noted.length + changes.length > MOST_NOTED ? "all" : [...noted, ...changes];
  if (away) keepNamed(rowsNamed);
  const reads: Promise<void>[] = [];
  const single = new Map<string, Read<any>>();
  for (const [path, found] of [...kept]) {
    if (path === except) continue;
    const how = touched(found, changes);
    if (!how) continue;
    if (!found.watching.size) drop(path, found);
    else if (away && !found.read.about.always) continue;
    else if (how === "read") reads.push(readAgain(found));
    else for (const id of how) single.set(`${found.read.about.rows!.kind}:${id}`, alone[found.read.about.rows!.kind]!(id));
  }
  for (const described of single.values()) reads.push(readNow(described));
  // Told after the store's own reads have begun, so a part that reads a row a change names shares that read.
  if (!away) tell(rowsNamed);
  return Promise.all(reads).then(() => undefined);
}

// When the changes that name a row were made, in ms, the first and the last of them: each event's time from the
// stream, or when the console heard a change that has none, such as a send's.
export interface Heard {
  first: number;
  last: number;
}

// The tasks and goals a batch of changes names, each by its id, with when the changes that name it were made.
export type Named = Record<RowKind, Map<string, Heard>>;

// Adds `heard` to when the changes that name `id` were made.
function widen(found: Map<string, Heard>, id: string, heard: Heard): void {
  const had = found.get(id);
  found.delete(id);
  found.set(id, had ? { first: Math.min(had.first, heard.first), last: Math.max(had.last, heard.last) } : heard);
}

// The parts that follow the rows each batch of changes names (useNamed).
const hearing = new Set<(named: Named) => void>();

function tell(rowsNamed: Named): void {
  if (rowsNamed.task.size || rowsNamed.goal.size) for (const hear of hearing) hear(rowsNamed);
}

// The task and goal rows a batch of changes touches: each one a change names, when the change is of a kind the
// row's own read is on (`rowsAre`), by the same rule as every other read (`touches`).
function named(changes: readonly Change[]): Named {
  const found = nobody();
  const now = Date.now();
  for (const kind of ["task", "goal"] as const) {
    const one = alone[kind];
    if (!one) continue;
    for (const change of changes) {
      const id = change[kind];
      if (id && touches(one(id).about, [change])) widen(found[kind], id, { first: change.at ?? now, last: change.at ?? now });
    }
  }
  return found;
}

// Keeps what a tab out of view heard named, the newest last, for when it is looked at again.
function keepNamed(rowsNamed: Named): void {
  for (const kind of ["task", "goal"] as const) {
    const away = namedAway[kind];
    for (const [id, heard] of rowsNamed[kind]) {
      widen(away, id, heard);
      if (away.size > MOST_NOTED) away.delete(away.keys().next().value!);
    }
  }
}

// Tells `hear` the tasks and goals each batch of changes names, while the part is shown: for a part that follows
// each row a change names however long the list it would be in, such as the live region (components/Announcer.tsx).
// It is told what the stream and each send tell the store, no second stream. A tab out of view tells it when it is
// looked at again, when the store reads what it heard: the rows it heard named, even past the changes it keeps.
export function useNamed(hear: (named: Named) => void): void {
  const latest = useRef(hear);
  latest.current = hear;
  useEffect(() => {
    const tell = (named: Named) => latest.current(named);
    hearing.add(tell);
    return () => void hearing.delete(tell);
  }, []);
}

// Reads a described read now, whether or not a part shows it yet. Two calls at once make one read, and a call
// during a read is answered by a read that began after the call.
export function readNow<T>(described: Read<T>): Promise<void> {
  return read(entry(described), true);
}

// Reads now and gives the answer: for a send built from the newest state, such as a whole document saved with
// one field changed, a read the person asked for with a press, or a row a change names that a part compares with
// what it saw before (the live region). A read that fails rejects with the error it failed with, so no send is
// built on an old copy: a service's refusal as the ApiError it answered, so the page says its words, and any other
// error with its own message, for Details.
export async function fresh<T>(described: Read<T>): Promise<T> {
  const found = entry(described);
  await read(found, true);
  found.ends.throwIfAborted();
  if (found.shown.error !== null) throw found.failure ?? new Error(found.shown.error);
  return found.shown.data as T;
}

// Shows `data` as the read's answer, for every part showing it: a send's own answer is the newest reading, so
// no second read follows it.
export function put<T>(described: Read<T>, data: T): void {
  const found = kept.get(keyOf(described));
  if (!found) return;
  found.putAt = ++began;
  land(found, data, found.putAt);
}

// Shows a row that came in a send's answer, in every read that holds it.
export function putRow(kind: RowKind, row: Row): Promise<void> {
  const told = new Set<Kept>();
  const lacking = new Set<Kept>();
  arrived(kind, row, ++began, null, told, lacking);
  show(told);
  const reads: Promise<void>[] = [];
  for (const other of lacking) {
    if (other.watching.size) reads.push(read(other, true));
    else drop(keyOf(other.read), other);
  }
  return Promise.all(reads).then(() => undefined);
}

// A row was deleted: every list drops it, and its own read is read again, which says it is gone.
function removeRow(kind: RowKind, id: string): void {
  rows.delete(`${kind}:${id}`);
  deleted.set(`${kind}:${id}`, ++began);
  if (deleted.size > MOST_ROWS) for (const old of [...deleted.keys()].slice(0, MOST_ROWS / 5)) deleted.delete(old);
  for (const found of kept.values()) {
    const about = found.read.about as About<any>;
    const data = found.shown.data;
    if (data === null) continue;
    if (about.row === kind && isRow(data) && data.id === id) {
      if (found.watching.size) void read(found, true);
    } else if (about.rows?.kind === kind) {
      const list = about.rows.of(data);
      if (!list.some((r) => r.id === id)) continue;
      found.shown = { ...found.shown, data: about.rows.put(data, list.filter((r) => r.id !== id)) };
      for (const tell of found.watching) tell();
    }
  }
}

// A send's answer came back: shows what it says at once, and reads again what else the send changed. The
// promise ends when those reads have landed, so a busy control stays busy until the page shows the result.
export function sent(about: SendAbout, answer: unknown): Promise<void> {
  // A list the row joins is read again whole, and the press is carried out once it shows the row.
  const joined = about.row && isRow(answer) ? putRow(about.row.kind, answer) : Promise.resolve();
  if (about.gone) removeRow(about.gone.kind, about.gone.id);
  // The answer is the newest state of what its read shows. A second read of it would only keep the control busy,
  // and one that failed would say so beside the answer, so the changes leave that read alone.
  let showing: string | null = null;
  if (about.shows) {
    const now = about.shows.as(answer, shown(about.shows.read));
    if (now !== null && now !== undefined) {
      put(about.shows.read, now);
      showing = keyOf(about.shows.read);
    }
  }
  return Promise.all([joined, about.changes?.length ? changed(about.changes, showing) : undefined]).then(() => undefined);
}

// A send that got no answer may have been done: everything it would change is read again, its row and the read
// its answer would show included, so the page shows which happened.
export function unanswered(about: SendAbout): Promise<void> {
  const own = about.row ?? about.gone;
  const row: Change[] = own ? [own.id ? { kinds: [own.kind], [own.kind]: own.id } : { kinds: [own.kind] }] : [];
  const reads = [changed([...row, ...(about.changes ?? [])])];
  const showing = about.shows && kept.get(keyOf(about.shows.read));
  if (showing?.watching.size) reads.push(read(showing, true));
  else if (showing) drop(keyOf(showing.read), showing);
  return Promise.all(reads).then(() => undefined);
}

// What the store holds for a read now, or null before its first read.
export function shown<T>(described: Read<T>): T | null {
  return (kept.get(keyOf(described))?.shown.data as T | undefined) ?? null;
}

// One subscribe function per read, kept for its life: React subscribes again whenever it is given a new one,
// and a first subscriber starts a read, so a new one each render would read without end.
function subscribe(found: Kept): (tell: () => void) => () => void {
  found.subscribe ??= (tell) => {
    found.watching.add(tell);
    if (found.watching.size === 1 && !found.ends.aborted) {
      // An entry dropped while its part was away is kept again when the part comes back. A forgotten one is not.
      kept.set(keyOf(found.read), found);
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

// Reads on the fastest pace any part showing the data asks for now, and on none when none asks for one.
function retime(found: Kept): void {
  const every = Math.min(...[...found.paces.values()].filter((pace) => pace > 0), Infinity);
  const next = Number.isFinite(every) ? every : 0;
  if (next === found.every && (found.timer !== undefined || !next)) return;
  found.every = next;
  if (found.timer !== undefined) clearInterval(found.timer);
  found.timer = undefined;
  // A tab out of view is not kept current: it reads again the moment it is looked at (below).
  if (next > 0 && found.watching.size && !found.ends.aborted) found.timer = setInterval(() => void ((hidden() && !found.read.about.always) || read(found)), next);
}

const NOT_ASKED: Data<unknown> = { data: null, error: null, loading: false, readAt: null, refreshing: false };
const idle = (): (() => void) => () => undefined;

// How a part shows a read (useData).
export interface Showing {
  // While this read has no answer of its own, the part shows the answer it showed last, from the read before. It is
  // for a part whose range or filter is in the read's path, so a new pick does not swap the page for a loader.
  // `refreshing` is true while the new read is out. If it fails, the last answer stays and `error` says why, as for
  // any read that fails. The store holds that answer: the part keeps no copy.
  keep?: boolean;
}

// What a described read holds: read when the first part shows it, once for all parts, and again when a change
// touches it, or when the time its answer names comes (`until`). A read whose description gives a pace is also read
// on that pace while a part shows it; parts asking for one path at different paces get the fastest. Null reads
// nothing: for data a part shows only some of the time.
export function useData<T>(described: Read<T> | null, { keep = false }: Showing = {}): Data<T> {
  const id = useId();
  const found = described === null ? null : entry(described);
  const every = described?.about.every?.ms ?? 0;
  useEffect(() => {
    if (!found) return;
    found.paces.set(id, every);
    retime(found);
    return () => {
      found.paces.delete(id);
      retime(found);
    };
  }, [found, id, every]);
  const now = useSyncExternalStore(found ? subscribe(found) : idle, () => (found ? found.shown : NOT_ASKED)) as Data<T>;
  // keep: the read this part shows, and the one whose answer it showed last. A new read takes over when its path
  // does; the one before stays in `before` only when it had an answer.
  const [shows, setShows] = useState<{ now: Kept | null; before: Kept | null }>({ now: found, before: null });
  const before = shows.now === found ? shows.before : shows.now?.shown.data != null ? shows.now : shows.before;
  if (keep && shows.now !== found) setShows({ now: found, before });
  const last = keep && now.data === null ? (before?.shown as Data<T> | undefined) : undefined;
  return useMemo(
    () => (last && last.data !== null ? { ...last, error: now.error, more: now.more, status: now.status, fixField: now.fixField, loading: false, refreshing: now.loading } : now),
    [last, now],
  );
}

// What a read the person asked for holds: a file they picked, or keys they pasted. `asked` names the ask, such as
// when it was made, and changes with each one: the store reads it then, even when it holds a copy. `data` is the
// answer of a read made since, and `error` why one made since failed, with `more` for Details as useData gives it:
// a copy from before, or the failure of an earlier read, is not what was asked for. Until one of them comes, the
// read is out: the part says so from its own ask, with no flag of its own, until it has put the answer where it goes.
export function useAsked<T>(described: Read<T> | null, asked: number): { data: T | null; error: string | null; more?: string } {
  const shown = useData(described);
  const path = described && keyOf(described);
  // What the store showed when the ask was first drawn. The read starts after that (below), so what it brings is
  // always another state: a read that lands or fails puts a new one in its place (`land`, `read`).
  const [first, setFirst] = useState<{ path: string | null; asked: number; shown: Data<T> } | null>(null);
  const current = first !== null && first.path === path && first.asked === asked;
  if (path !== null && !current) setFirst({ path, asked, shown });
  useEffect(() => {
    if (described) void readNow(described);
    // The path and the ask decide: a new description of the same read reads nothing again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, asked]);
  const since = path !== null && current && shown !== first.shown && !shown.loading && !shown.refreshing;
  if (!since) return { data: null, error: null };
  return { data: shown.error === null ? shown.data : null, error: shown.error, more: shown.more };
}

// What each of several described reads holds, in their order: for a part that shows a number of reads it learns
// as it goes, such as one for each of a goal's repos or one for each page of a long list. Each is held, shared
// and read again as useData holds one.
export function useDataEach<T>(described: readonly Read<T>[]): Data<T>[] {
  const id = useId();
  const now = described.map(entry);
  // The pace each read asks for now. A part may describe a read at another pace once it has seen its answer.
  const asked = described.map((of) => of.about.every?.ms ?? 0).join();
  // The same entries as the last render keep their subscription: a new one only when the reads change.
  const held = useRef(now);
  if (now.length !== held.current.length || now.some((found, i) => found !== held.current[i])) held.current = now;
  const founds = held.current;
  useEffect(() => {
    const paces = asked.split(",").map(Number);
    founds.forEach((found, i) => {
      found.paces.set(id, paces[i]);
      retime(found);
    });
    return () => {
      for (const found of founds) {
        found.paces.delete(id);
        retime(found);
      }
    };
  }, [founds, id, asked]);
  // When the reads change, React leaves the old ones before it watches the new: each is left a moment later, so a
  // read in both lists keeps its watcher and is not read again as if first shown.
  const watch = useMemo(() => (tell: () => void) => {
    const offs = founds.map((found) => subscribe(found)(tell));
    return () => queueMicrotask(() => offs.forEach((off) => off()));
  }, [founds]);
  // The same array while nothing changed, as useSyncExternalStore asks.
  const last = useRef<Data<unknown>[]>([]);
  const snapshot = () => {
    const shown = founds.map((found) => found.shown);
    if (shown.length !== last.current.length || shown.some((data, i) => data !== last.current[i])) last.current = shown;
    return last.current;
  };
  return useSyncExternalStore(watch, snapshot) as Data<T>[];
}

// Hands a read's first answer to seed, once each time the key changes: the field it starts is the person's after
// that, whatever a later read of the same thing says. The store reads again when a change touches the read, when
// the tab comes back into view, when the stream of changes opens again and after a failed read, so a form starts
// a field from what it reads here, never in an effect on each answer. It returns what the field calls when the
// person enters a value: what they typed while the read failed is theirs, and the first answer leaves it.
export function useFirst<T>(data: T | null, seed: (data: T) => void, key = ""): () => void {
  // The key whose field is the person's now.
  const theirs = useRef<string | null>(null);
  useEffect(() => {
    if (theirs.current === key) return;
    // Another key, not read yet: its first answer seeds, even for a key seeded before.
    if (data === null) {
      theirs.current = null;
      return;
    }
    theirs.current = key;
    seed(data);
  }, [data, key]);
  return () => {
    theirs.current = key;
  };
}

// Reads everything on screen again, or notes that for a tab out of view.
function readShown(): void {
  if (hidden()) noted = "all";
  for (const found of [...kept.values()]) if (found.watching.size && (!hidden() || found.read.about.always)) void readAgain(found);
}

// Whether the stream of changes is open (changes.ts says): null before it has opened or failed once.
let open: boolean | null = null;
let behind: ReturnType<typeof setInterval> | undefined;
// Whether the frame says updates run late: the stream has been down this long. A stream that drops and opens
// again within it, as a deploy's restart makes it do, says nothing.
let late = false;
let lateAfter: ReturnType<typeof setTimeout> | undefined;
const lateWatching = new Set<() => void>();
// How often everything on screen is read while the stream is down.
export const DOWN_MS = 15_000;
export const LATE_AFTER_MS = 5000;

// The stream opened, or it ended. A stream that opens may have missed what changed before it did, so
// everything on screen is read once. While it is down, everything on screen is read on one pace, and the
// console's frame says its updates run late (`useLate`).
export function streamIs(up: boolean): void {
  if (up === open) return;
  open = up;
  if (behind !== undefined) clearInterval(behind);
  behind = up ? undefined : setInterval(readShown, DOWN_MS);
  clearTimeout(lateAfter);
  lateAfter = up ? undefined : setTimeout(() => isLate(true), LATE_AFTER_MS);
  if (up) {
    isLate(false);
    readShown();
  }
}

function isLate(now: boolean): void {
  if (late === now) return;
  late = now;
  for (const tell of lateWatching) tell();
}

const watchLate = (tell: () => void) => {
  lateWatching.add(tell);
  return () => void lateWatching.delete(tell);
};

// Whether the console's updates run late: the stream of changes has been down for a few seconds.
export function useLate(): boolean {
  return useSyncExternalStore(watchLate, () => late);
}

if (typeof document !== "undefined") {
  // A tab that was out of view reads what it heard meanwhile as soon as it is looked at again, with every read
  // on a pace, whose turns it skipped, and every read whose answer went out of date at a time it named.
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    const heard = noted;
    const rowsNamed = namedAway;
    noted = [];
    namedAway = nobody();
    if (heard === "all") {
      readShown();
      return tell(rowsNamed);
    }
    if (heard.length) void changed(heard);
    for (const found of kept.values()) if (found.watching.size && !found.read.about.once && (found.every > 0 || found.shown.error || renewing(found.shown.data) || overdue(found))) void read(found, true);
  });
}

// Ends when the store next forgets what it read: a send begun before then changes nothing in the store after it
// (action.ts).
export function untilForgotten(): AbortSignal {
  return forgetting.signal;
}

// Forget everything between sessions and tests, including unfinished reads and sends.
export function forget(): void {
  forgetting.abort();
  forgetting = new AbortController();
  for (const found of kept.values()) {
    if (found.timer !== undefined) clearInterval(found.timer);
    clearTimeout(found.again);
    clearTimeout(found.due);
  }
  kept.clear();
  rows.clear();
  deleted.clear();
  noted = [];
  namedAway = nobody();
  if (behind !== undefined) clearInterval(behind);
  behind = undefined;
  clearTimeout(lateAfter);
  lateAfter = undefined;
  late = false;
  open = null;
}
