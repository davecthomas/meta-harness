// The console's only way to Muxxy: the /v1 REST API, through the edge (src/meta_harness/edge).
// In the cloud the edge needs a Google sign-in session (/auth); locally it names the operator itself.

// What a refusal says when its body is no sentence: the list of what was wrong with each field, as words, and
// never the JSON itself. "" when there is nothing a person can read: the status's own words are shown then.
function plainDetail(detail: unknown): string {
  if (!Array.isArray(detail)) return "";
  return detail
    .map((d) => {
      if (!d || typeof d !== "object" || typeof (d as { msg?: unknown }).msg !== "string") return "";
      const where = ((d as { loc?: unknown[] }).loc ?? []).filter((l) => l !== "body" && l !== "query").join(" ").replace(/_/g, " ");
      return where ? `${where}: ${(d as { msg: string }).msg}` : (d as { msg: string }).msg;
    })
    .filter(Boolean)
    .join("; ");
}

export class ApiError extends Error {
  // `reasons`: every reason a configuration save was refused, when the service listed them.
  // `code`: the error's name for code to read (src/meta_harness/errors.py, `code`), or "" when the answer names none.
  // `fixField`: the Advanced setting the error names, by key (errors.py `fix_field`), such as a daily cap that was
  // reached: a sysadmin sees a link to its field beside the error (components/SettingLink.tsx). "" for none.
  constructor(public status: number, public detail: string, public reasons: string[] = [], public code = "", public fixField = "") {
    super(detail);
  }
}

// The error codes a page tells one refusal from another by. Each is the name of an error class in the services,
// and the class keeps its name. tests/test_console_error_codes.py fails a code here that no such class has.
export const ERROR_CODES = ["IssueInRun", "ApprovalRunning", "NoPickupStatus"] as const;
export type ErrorCode = (typeof ERROR_CODES)[number];

// Whether a request was refused with this error. A page branches on the code alone, never on `detail`: the words
// are for people, and the service may change them.
export function refusedAs(err: unknown, code: ErrorCode): err is ApiError {
  return err instanceof ApiError && err.code === code;
}

// Whether a request was refused with 401: the session ended, and only signing in again helps. The status alone says
// so, never the words: a setting error such as "Jira is not signed in" is no lost session.
export function sessionEnded(err: unknown): err is ApiError {
  return err instanceof ApiError && err.status === 401;
}

// Whether the edge refused access with 403 (such as a deprovisioned user): retrying the same request will not help.
export function forbidden(err: unknown): err is ApiError {
  return err instanceof ApiError && err.status === 403;
}

// A refusal (a 4xx other than a timeout): the service answered no, so nothing changed. Anything else, such as a
// lost connection or a gateway's 502, can come after the service did the work, and "nothing changed" would invite
// a second press. What a failed press says next is action.ts's (`failure`).
export function refused(err: unknown): boolean {
  return err instanceof ApiError && err.status >= 400 && err.status < 500 && err.status !== 408;
}

// Sent on window when the edge answers that nobody is signed in: a session that expired while a page was open.
// The app answers it with the sign-in screen, and the page the operator was on is where they come back to.
export const SIGNED_OUT = "mh:signed-out";

// Sent with a change that saves nothing, such as a draft: the edge sends it again when a service's restart cuts it
// short (edge/app.py, REPEATABLE).
export const SAVES_NOTHING = { "X-MH-Repeatable": "1" };

// How the console tries again. A test sets baseMs to 0.
export const retries = { attempts: 4, baseMs: 400, capMs: 4000 };
// The edge and its host answer these when a service could not: a restart, a timeout, a dropped connection.
const READ_AGAIN = new Set([408, 425, 429, 500, 502, 503, 504]);
// A change goes again only when the edge says it never sent it on: it marks that 503 with this header.
const NOT_SENT = "X-MH-Not-Sent";

// How long to wait before the try after `attempt`: what the answer asks for, else longer each time, never the
// same twice. A connection that is opened again waits the same way (features/speech/conversation.ts).
export function waitBefore(attempt: number, response?: Response): number {
  const asked = Number(response?.headers.get("Retry-After"));
  if (retries.baseMs === 0) return 0;
  if (Number.isFinite(asked) && asked > 0) return Math.min(asked * 1000, retries.capMs);
  const ceiling = Math.min(retries.capMs, retries.baseMs * 2 ** (attempt - 1));
  return ceiling / 2 + Math.random() * (ceiling / 2);
}

// A transient failure is tried again with backoff before the page hears of it. A read is repeated after any of
// them; a change only when the edge marks it as never sent. Every retry is logged to the browser's console.
// ends: once it ends, nothing waits for the answer any more (data.ts `forget`), so no further try is sent.
async function exchange(path: string, init: RequestInit, ends?: AbortSignal, privateRead = false): Promise<Response> {
  const method = (init.method ?? "GET").toUpperCase();
  const reads = method === "GET" || method === "HEAD" || privateRead;
  for (let attempt = 1; ; attempt++) {
    ends?.throwIfAborted();
    let response: Response | undefined;
    let failure: unknown;
    try {
      // A read skips the browser's cache, which holds nothing of ours (every answer is no-store) and would send
      // identical reads one at a time: eight at once took 0.66 seconds in Chrome, and 0.18 this way.
      response = await fetch(path, reads ? { cache: "no-store", ...init } : init);
      const again = reads ? READ_AGAIN.has(response.status) : response.status === 503 && response.headers.get(NOT_SENT) === "1";
      if (response.ok || !again) return response;
    } catch (err) {
      failure = err;
      // The network failed, and a change may have arrived before it did.
      if (!reads) throw err;
    }
    if (attempt >= retries.attempts) {
      if (response) return response;
      throw failure;
    }
    ends?.throwIfAborted();
    const wait = waitBefore(attempt, response);
    const reason = response ? response.status : privateRead ? "network error" : String(failure);
    console.warn(`${method} ${path.split("?")[0]}: ${reason}; try ${attempt} of ${retries.attempts} failed, trying again in ${Math.round(wait)}ms`);
    await new Promise((done) => setTimeout(done, wait));
  }
}

// ends: stops the tries once it ends (`exchange`).
export function call<T>(path: string, init?: RequestInit, ends?: AbortSignal): Promise<T> {
  return request(path, init, ends, false);
}

async function request<T>(path: string, init: RequestInit | undefined, ends: AbortSignal | undefined, privateRead: boolean): Promise<T> {
  const headers = { "Content-Type": "application/json", ...(init?.headers ?? {}) };
  const response = await exchange(path, { ...init, headers }, ends, privateRead);
  const text = await response.text();
  // An old session's late 401 must not sign out the next person.
  ends?.throwIfAborted();
  let body: any = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    // A host's own error page is not JSON: the status below says what happened. An answer that says it worked and
    // is not JSON says nothing of what to do next: a read shows it beside what the store reads again (data.ts), and
    // a press beside what to check (action.ts).
    if (response.ok) throw new ApiError(response.status, "The console could not read Muxxy's answer.");
  }
  if (!response.ok) {
    const reasons: string[] = Array.isArray(body?.detail?.reasons) ? body.detail.reasons : [];
    const detail = body && typeof body.detail === "string" ? body.detail : reasons.join("; ") || plainDetail(body?.detail ?? body);
    const code = typeof body?.error === "string" ? body.error : "";
    const fixField = typeof body?.fix_field === "string" ? body.fix_field : "";
    const error = new ApiError(response.status, detail || response.statusText || "The request failed. Try again.", reasons, code, fixField);
    // A sign-in that failed is the sign-in screen's to say, not a sign-out.
    if (sessionEnded(error) && !path.startsWith("/auth/")) window.dispatchEvent(new Event(SIGNED_OUT));
    throw error;
  }
  return body as T;
}

// The kinds of change an event names, in the service's own words (CHANGED in src/meta_harness/events/types.py).
// tests/events/test_changes.py fails this list when the two differ.
export const KINDS = ["task", "issue", "goal", "plan", "needs", "spend", "report", "repo", "account", "config", "sandboxes", "outside", "users", "user_activity", "health", "muxxy_health", "notices"] as const;
export type Kind = (typeof KINDS)[number];

// Something changed: its kinds, and the task and the goal it names when it names one.
export interface Change {
  kinds: readonly Kind[];
  task?: string | null;
  goal?: string | null;
}

// What a task or a goal is on every page: one row, held once (data.ts).
export type RowKind = "task" | "goal";
export interface Row {
  id: string;
}

// That a read's answer holds a list of rows: which kind, where they are in the answer, and whether a row
// belongs in this list. One function builds the path's query and `holds` from the same parameters. A list with
// no `holds` has rows only the service can pick: it shows each row's news, and a change of its kind reads it.
export interface Rows<T> {
  kind: RowKind;
  holds?: (row: any) => boolean;
  of: (answer: T) => Row[];
  put: (answer: T, rows: Row[]) => T;
}

// What makes a read's answer out of date.
export interface About<T = unknown> {
  // The kinds of change that do.
  on: readonly Kind[];
  // The one goal or task the answer is about, when it is about one: a change that names another leaves it alone.
  goal?: string;
  task?: string;
  // The answer is a task's or a goal's row.
  row?: RowKind;
  // The answer holds a list of rows.
  rows?: Rows<T>;
  // The time the answer itself names when it goes out of date with nothing to hear of it: a hold's end, or the end of
  // a day. The store reads once then. None while the answer names no such time.
  until?: (answer: T) => string | number | null | undefined;
  // A pace, only for a read no event describes and whose answer names no time, with why.
  every?: { ms: number; why: string };
  // Read while the tab is out of view too: for what the person is notified of.
  always?: boolean;
  // Each read of the answer is a paid model call, as a search by meaning is. The store reads it when a part starts to
  // show it and when a person asks (`readNow`), and at no other time: no change, reopened stream, pace or failure
  // starts one. A change reads the rows it holds alone, so what they show stays current.
  once?: boolean;
}

// A read, described once where its path is: what it asks for and what makes the answer out of date. It is no
// promise, so a page cannot run it. The store runs it (`useData` in data.ts).
export interface Read<T> {
  readonly path: string;
  // Read-only searches have no query string. Neither the body nor its in-memory key is a URL or log field.
  readonly post?: string;
  readonly key?: string;
  readonly about: About<T>;
  // What the page is given, from what the service sent.
  readonly shape?: (answer: any) => T;
}

// What a described read answers.
export type Answer<R> = R extends Read<infer T> ? T : never;

export function read<T>(path: string, about: About<T>, shape?: (answer: any) => T, body?: object): Read<T> {
  if (body) {
    const post = JSON.stringify(body);
    return { path, about, shape, post, key: `${path}\n${post}` };
  }
  return { path, about, shape };
}

// The list an answer holds under `name`, for a read's shape. An answer with none is no answer a page can use:
// the read fails, and what was shown stays.
export function listed<T>(answer: unknown, name: string): T[] {
  const list = (answer as Record<string, unknown> | null)?.[name];
  if (!Array.isArray(list)) throw new Error(`The answer holds no ${name}.`);
  return list as T[];
}

// Runs a described read, for the store and nothing else. ends: the store forgot the read (data.ts `forget`).
export function run<T>(described: Read<T>, ends?: AbortSignal): Promise<T> {
  const { path, post, shape } = described;
  const init = post ? { method: "POST", body: post, headers: SAVES_NOTHING } : undefined;
  return request<unknown>(path, init, ends, !!post).then((answer) => (shape ? shape(answer) : (answer as T)));
}

// What a send's answer means (data.ts `sent`).
export interface SendAbout {
  // The answer is this task's or goal's whole row as it now stands, as the row's own read answers it: every page
  // shows it at once. A send that makes the row names no id: the answer holds it. A route that answers less than
  // the whole row names the row in `changes` instead, so it is read again.
  row?: { kind: RowKind; id?: string };
  // The send deleted this row.
  gone?: { kind: RowKind; id: string };
  // What else the send changes: read again at the answer.
  changes?: readonly Change[];
  // The answer is the new state of what this read shows: `as` makes the read's answer from it and what the read
  // shows now (null before the read has an answer), or gives null when it cannot. Every page shows it at once, and
  // the changes the send names do not read it again.
  shows?: { read: Read<any>; as: (answer: any, shown: any) => unknown };
}

// That a send's answer is the new state of what `read` shows, typed for both.
export function shows<A, T>(read: Read<T>, as: (answer: A, shown: T | null) => T | null): SendAbout["shows"] {
  return { read, as };
}

// A send, described once where its path is: what it sends and what its answer means. Like a read, it is no
// promise: `useAction` runs it (action.ts).
export interface Send<T> {
  readonly path: string;
  readonly init: RequestInit;
  readonly about: SendAbout;
  readonly shape?: (answer: any) => T;
}

export function send<T>(path: string, init: RequestInit, about: SendAbout = {}, shape?: (answer: any) => T): Send<T> {
  return { path, init, about, shape };
}

// Runs a described send, for useAction and nothing else. ends: the store forgot what the send was for.
export function transmit<T>(described: Send<T>, ends?: AbortSignal): Promise<T> {
  return call<unknown>(described.path, described.init, ends).then((answer) => (described.shape ? described.shape(answer) : (answer as T)));
}

export function query(params: Record<string, string | number | undefined | null>): string {
  const pairs = Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "");
  return pairs.length ? "?" + new URLSearchParams(pairs.map(([k, v]) => [k, String(v)])).toString() : "";
}
