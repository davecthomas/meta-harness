// What Muxxy says to a person about its work, beside src/meta_harness/said.py.
//
// A status change or decision recorded with a kind comes with the server's words for it at every tone and detail
// (`sayServed`): the console draws those. A reason from before kinds was written for the log: it may carry a
// commit hash, a model's id, a code host's API path and the JSON it answered, a field name or an exception's
// text. `say` cleans it, by the same rules as the server's cleaner, at the tone and detail of the reader's own
// voice setting. The reason as written stays one click away under Details.
//
// tests/said_cases.json holds the cases this and the Python writer must both meet, so they cannot drift apart.

export type Tone = "casual" | "balanced" | "formal";
export type Detail = "low" | "medium" | "high";
export interface Voice { tone: Tone; detail: Detail }

export const DEFAULT_VOICE: Voice = { tone: "casual", detail: "low" };
const WORDS: Record<Detail, number> = { low: 30, medium: 50, high: 120 };

// The signed-in user's voice: their own setting, else the sysadmin's default. App sets it once at sign-in and
// Settings sets it again on a save, so every page writes in the same voice.
let current: Voice = DEFAULT_VOICE;

export function setVoice(voice: Partial<Record<keyof Voice, string | null | undefined>> | null | undefined): void {
  const tone = voice?.tone, detail = voice?.detail;
  current = {
    tone: tone === "casual" || tone === "balanced" || tone === "formal" ? tone : DEFAULT_VOICE.tone,
    detail: detail === "low" || detail === "medium" || detail === "high" ? detail : DEFAULT_VOICE.detail,
  };
}

export function voice(): Voice {
  return current;
}

// Reasons whose plain words are known: the first that matches gives the words.
const KNOWN: [RegExp, string][] = [
  [/required status checks? (?:is|are) expected/i, "GitHub hasn't run this pull request's required checks yet, so it can't merge. Muxxy starts them again once GitHub Actions is running."],
];

// The shape of every sentence outside.py `says` writes: kept as it is.
const OUTSIDE = /^[^{}/]+ (?:is having an outage|is not answering), so [^{}/]+ Muxxy picks up when it (?:recovers|is back)\. Nothing is needed from you\.$/;

// Pieces of a log reason a person never needs, each with what takes its place.
const SCRUB: [RegExp, string][] = [
  [/GitHub (?:GET|PUT|POST|PATCH|DELETE) \/\S+ answered \d{3}:?\s*(?:\{[\s\S]*\})?/g, "GitHub refused it"],
  [/\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}/g, ""],
  [/\(\s*[a-z]+(?:_[a-z]+)+(?: [\w-]+)?\s*\)/g, ""],
  [/\b(?:GET|PUT|POST|PATCH|DELETE) \/\S+/g, ""],
  [/\s*\b(?:by|on|with|from) [\w.-]+:[\w.-]+\/[\w.-]+:[\w.:-]+/g, ""],
  [/\s*\b[\w.-]+:[\w.-]+\/[\w.-]+:[\w.:-]+/g, ""],
  [/,?\s*\b(?:at|on|from|to) (?:commit )?[0-9a-f]{7,40}\b/g, ""],
  [/\b[0-9a-f]{12,40}\b/g, ""],
  [/\s\/(?:repos|v1|api)\/\S+/g, ""],
  [/\b[A-Z][A-Za-z]+(?:Error|Exception)\b:?\s*/g, ""],
  [/\bt-[0-9a-f]{8,}\b/g, "this task"],
];

const CASUAL: [string, string][] = [
  ["does not", "doesn't"], ["do not", "don't"], ["did not", "didn't"], ["is not", "isn't"], ["are not", "aren't"],
  ["was not", "wasn't"], ["has not", "hasn't"], ["have not", "haven't"], ["cannot", "can't"], ["will not", "won't"],
  ["would not", "wouldn't"],
];

function scrub(raw: string): string {
  let text = raw;
  for (const [pattern, put] of SCRUB) text = text.replace(pattern, put);
  text = text.replace(/\b[a-z]+(?:_[a-z]+)+\b/g, (m) => m.replace(/_/g, " "));
  text = text.replace(/\(\s*\)/g, "");
  text = text.replace(/\s+([,.;:])/g, "$1");
  text = text.replace(/\b(?:at|on|by|with|from)\s*(?=[;.,]|$)/g, "");
  text = text.replace(/[,:]\s*(?=[;.]|$)/g, "");
  return text.replace(/\s{2,}/g, " ").replace(/^[ ;,:]+|[ ;,:]+$/g, "");
}

// The clauses a person reads at this level of detail: the last says where things stand now.
function clauses(text: string, detail: Detail): string {
  const parts = text.split(/;\s+/).map((p) => p.trim()).filter(Boolean);
  const keep = detail === "low" ? 1 : detail === "medium" ? 2 : parts.length;
  return parts.slice(-keep).join("; ");
}

function words(text: string, most: number): string {
  const all = text.split(/\s+/).filter(Boolean);
  if (all.length <= most) return text;
  const cut = all.slice(0, most).join(" ");
  const end = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("? "));
  return end > Math.floor(cut.length / 3) ? cut.slice(0, end + 1) : `${cut.replace(/[,;:.]+$/, "")}…`;
}

function cap(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function toned(text: string, tone: Tone): string {
  let out = text;
  for (const [full, short] of CASUAL) {
    if (tone === "casual") out = out.replace(new RegExp(`\\b${full}\\b`, "g"), short).replace(new RegExp(`\\b${cap(full)}\\b`, "g"), cap(short));
    else if (tone === "formal") out = out.replace(new RegExp(`\\b${short}\\b`, "g"), full).replace(new RegExp(`\\b${cap(short)}\\b`, "g"), cap(full));
  }
  return out;
}

// The text with its contractions written out, so two texts that differ only in tone read as the same words.
export function formal(text: string): string {
  return toned(text, "formal");
}

function sentence(text: string): string {
  if (!text) return text;
  const capped = cap(text);
  return /[.?!…]$/.test(capped) ? capped : `${capped}.`;
}

// The plain words for a reason written for the log, at this voice (the signed-in user's when none is given).
export function say(raw: string | null | undefined, at: Voice = current): string {
  const given = (raw ?? "").trim();
  if (!given) return "";
  // The planner's sentence about an outside system that is down (outside.py `says`) is written for a person.
  if (OUTSIDE.test(given)) return given;
  for (const [pattern, known] of KNOWN) if (pattern.test(given)) return sentence(toned(known, at.tone));
  return sentence(toned(words(clauses(scrub(given), at.detail), WORDS[at.detail]), at.tone));
}

// The same words to go inside a sentence, after a name or a title: no capital, no stop.
export function sayInline(raw: string | null | undefined, at: Voice = current): string {
  const line = say(raw, at).replace(/[.…]$/, "");
  return /^[A-Z][a-z]/.test(line) && !/^(GitHub|Muxxy|Jira)\b/.test(line) ? line.charAt(0).toLowerCase() + line.slice(1) : line;
}

// What the server says a person reads for a status change or decision (said.py `served`): the kind's sentence,
// or the reason cleaned, worded for every tone and detail setting. The task read carries it as `said`, and
// task_status_changed v3 and task_standing v5 events carry it too.
export interface Served {
  text: string;
  raw: string;
  // Who wrote `raw`: Muxxy (a status or standing reason, a hold or wait it recorded), an outside system (its
  // error) or a person (their words). A record with no mark is Muxxy's.
  raw_by?: "muxxy" | "outside" | "person";
  kind: string | null;
  // The sentence for each tone and detail setting, by "tone.detail".
  wordings: Record<string, string>;
  // The same, as records saved before the rename call it. A later pull request drops it.
  voices?: Record<string, string>;
  // When what the sentence says happens next is due, as an ISO time; the sentence names it in UTC.
  until?: string | null;
  // Each issue, task, pull request or goal the sentence names. `label` is as the sentence writes it.
  refs?: Ref[];
  // At Assertive and YOLO the sentence is one sentence: the full ones, which a page shows under Details.
  details?: { text: string; wordings: Record<string, string>; refs?: Ref[] } | null;
}

export interface Ref {
  type: "issue" | "task" | "pull_request" | "goal";
  label: string;
  address: string;
}

// The words to show: the server's at the reader's voice when it sent them, else the reason cleaned here, which
// is what an event or a task from before kinds has.
export function sayServed(served: Partial<Served> | null | undefined, raw?: string | null, at: Voice = current): string {
  const { tone, detail } = at;
  const words = (served?.wordings ?? served?.voices)?.[`${tone}.${detail}`];
  if (words) return words;
  return say(served?.raw ?? raw, at);
}

// What words shown to a person may never hold, whatever the voice.
const LEAKS = [/\b[0-9a-f]{12,40}\b/, /\/repos\//, /[{}]/, /\b[a-z]+_[a-z_]+\b/, /\b[\w.-]+:[\w.-]+\/[\w.-]+:/, /\b(?:GET|PUT|POST|PATCH|DELETE) \//, /Error\b|Exception\b|Traceback/];

export function leaks(text: string): string[] {
  return LEAKS.map((p) => text.match(p)?.[0]).filter((m): m is string => !!m);
}
