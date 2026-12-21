import { trackersApi, type IssueSource, type Trackers } from "./api";
import { readNow, shown } from "../../data";

// An issue's ref names its tracker by its first part: github:owner/repo#12, jira:PROJ-12. These say what a ref
// reads as and where its issue is, for any tracker, from what GET /v1/trackers says of each.

let known: Trackers | null = null;

// The supported trackers, read once and kept. Null when they could not be read: links to another tracker's
// issues are then left out, and GitHub's still work.
export async function loadTrackers(): Promise<Trackers | null> {
  if (known) return known;
  const described = trackersApi.trackers();
  await readNow(described);
  known = shown(described);
  return known;
}

// Sets what loadTrackers found: for tests, and after the configuration is saved.
export function setTrackers(found: Trackers | null) {
  known = found;
}

export function trackerOf(ref: string): string {
  const at = ref.indexOf(":");
  return at > 0 ? ref.slice(0, at) : "";
}

// The scheme of the meta-harness's own tracker: a task kept in the meta-harness and in no outside tracker.
export const OWN = "mh";

// Whether the issue is one kept in the meta-harness alone: a plan's task that no tracker has.
export function isOwn(ref: string): boolean {
  return trackerOf(ref) === OWN;
}

// A ref as people read it, without its tracker: owner/repo#12, PROJ-12. A task kept in the meta-harness has no
// name anywhere else, so it reads as that, with the end of its id to tell two apart.
export function refLabel(ref: string): string {
  if (isOwn(ref)) return `Muxxy task · ${ref.slice(-6)}`;
  return ref.replace(/^[a-z]+:/, "");
}

// The tracker's name for people: "GitHub Issues", "Jira"; the scheme itself until the trackers are read.
export function trackerTitle(scheme: string): string {
  return known?.trackers.find((t) => t.scheme === scheme)?.title ?? (scheme === "github" ? "GitHub" : scheme);
}

// A ref as the end of a request path, the one way the console puts a ref in a path. Each part is encoded, so a
// `#`, `?` or `%` in it reaches the service as itself. The slash between owner and repo stays a slash, since the
// routes take the rest of the path as the ref.
export function refInPath(ref: string): string {
  return ref.split("/").map(encodeURIComponent).join("/");
}

// Where a person reads the issue, or null when the ref's tracker gives no address.
export function issueUrl(ref: string): string | null {
  const github = ref.match(/^github:([\w.-]+\/[\w.-]+)#(\d+)$/);
  if (github) return `https://github.com/${github[1]}/issues/${github[2]}`;
  const prefix = known?.trackers.find((t) => t.scheme === trackerOf(ref))?.issue_url_prefix;
  return prefix ? `${prefix}${encodeURIComponent(refLabel(ref))}` : null;
}

// Which issues are a goal's: its tracker (GitHub for a goal from before goals named one) and what it told it.
export function goalSource(goal: { tracker?: string | null; tracker_settings?: Record<string, string> | null }): IssueSource {
  return { tracker: goal.tracker ?? "github", settings: goal.tracker_settings ?? undefined };
}

// A piece of a text: words, or a ticket with the words that name it and its ref.
export type TicketPart = string | { ticket: string; ref: string };

const KEY = "[A-Z][A-Z0-9_]+-\\d+";
const REPO = "[\\w.-]+\\/[\\w.-]+#\\d+";
const TICKET = new RegExp(
  [
    `(?<![\\w:/.#-])((?:github|jira):(?:${REPO}|${KEY})|mh:[\\w-]+)(?![\\w])`,
    `(?<![\\w./#-])(${REPO})(?![\\w])`,
    `(?<![\\w:/.#-])(${KEY})(?![\\w])`,
  ].join("|"),
  "g",
);

// Splits a text into words and tickets: a full ref (jira:VL-12), owner/repo#12, and a bare key (VL-12) whose project
// a tracker lists. UTF-8 and the key of an unlisted project stay words. The address of a ticket is issueUrl's.
export function ticketsIn(text: string): TicketPart[] {
  const projects = new Set((known?.trackers ?? []).flatMap((t) => t.project_keys ?? []));
  const out: TicketPart[] = [];
  let last = 0;
  for (const m of text.matchAll(TICKET)) {
    let ref: string;
    if (m[1] !== undefined) ref = m[1];
    else if (m[2] !== undefined) ref = `github:${m[2]}`;
    else if (projects.has(m[3].slice(0, m[3].lastIndexOf("-")))) ref = `jira:${m[3]}`;
    else continue;
    if (m.index > last) out.push(text.slice(last, m.index));
    out.push({ ticket: m[0], ref });
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
