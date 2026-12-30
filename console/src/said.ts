// What Muxxy says to a person about its work, beside src/meta_harness/said.py.
//
// A status change or decision recorded with a kind comes with the server's words for it at every tone and detail
// (`sayServed`): the console draws those. A reason from before kinds was written for the log: it may carry a
// commit hash, a model's id, a code host's API path and the JSON it answered, a field name or an exception's
// text. `say` cleans it, by the same rules as the server's cleaner, at the tone and detail of the reader's own
// voice setting. The reason as written stays one click away under Details.
//
// tests/said_cases.json holds the cases this and the Python writer must both meet, so they cannot drift apart, and
// tests/sentences_cases.json those both splits into sentences must meet.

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

// The shape of every sentence outside.py writes (notice, says, waits and says_trouble): kept as it is.
const OUTSIDE = /^[^{}/]+ (?:is having an outage|is having trouble|is not answering), so [^{}/]+ Muxxy (?:picks up when it (?:recovers|is back)|keeps working)\.(?: Nothing is needed from you\.)?$/;

// Words whose own stop ends no sentence (`sentences`), as said.py ABBREVIATIONS.
const ABBREVIATIONS = ["e.g.", "i.e.", "etc.", "vs."];
// Where one sentence ends and the next starts: the space after a stop, unless the stop is an abbreviation's.
const SENTENCE_BREAK = new RegExp(
  "(?<=[.?!…])" + ABBREVIATIONS.map((word) => "(?<!\\b" + word.replace(/\./g, "\\.") + ")").join("") + "\\s+",
  "gi",
);
// What leads a line and is no sentence of its own: its indent, a quote's marks and a list item's marker.
const LINE_MARKER = /^\s*(?:>\s?)*(?:(?:\d{1,9}[.)]|[-*+])(?:\s+|$))?/;
// A code span, written with \x60 for its backtick.
const CODE_SPAN = /\x60[^\x60\n]+\x60/g;

// The sentences of a line, each with its stop, by the rules of said.py `sentences`. It is the one place the console
// splits text into sentences, so a sentence compared, kept or counted is a whole one. A stop ends none after a list
// item's number, in an abbreviation or in a code span. A marker stays with the sentence after it. A line with only
// its marker has none. tests/sentences_cases.json holds both languages to the same cases.
export function sentences(line: string): string[] {
  const text = line.trim();
  const marker = text.match(LINE_MARKER)?.[0] ?? "";
  const body = text.slice(marker.length);
  const code = Array.from(body.matchAll(CODE_SPAN), (span) => [span.index, span.index + span[0].length]);
  const parts: string[] = [];
  let start = 0;
  for (const gap of body.matchAll(SENTENCE_BREAK)) {
    if (code.some(([begin, end]) => begin < gap.index && gap.index < end)) continue;
    parts.push(body.slice(start, gap.index));
    start = gap.index + gap[0].length;
  }
  parts.push(body.slice(start));
  const found = parts.filter(Boolean);
  return found.length ? [marker + found[0], ...found.slice(1)] : [];
}

// A sentence without what leads its line (a list item's number, a quote's marks), so the same sentence numbered
// and unnumbered reads as one.
export function unmarked(sentence: string): string {
  return sentence.trim().replace(LINE_MARKER, "");
}

// Pieces of a log reason a person never needs, in the order `scrub` takes them out, each with what takes its place.
// `leak` is the mark `leaks` finds when such a piece is left in words shown to a person. Both read this one list.
// So what the cleaner takes out and what a page may never show cannot come apart.
const INTERNALS: { find: RegExp; put: string | ((piece: string) => string); leak?: RegExp }[] = [
  // A code host's answer: "GitHub PUT /repos/o/r/pulls/9/merge answered 405: {...}".
  { find: /GitHub (?:GET|PUT|POST|PATCH|DELETE) \/\S+ answered \d{3}:?\s*(?:\{[\s\S]*\})?/g, put: "GitHub refused it" },
  // JSON bodies.
  { find: /\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}/g, put: "", leak: /[{}]/ },
  // "(mergeable_state blocked)", "(max_tokens)" and the like.
  { find: /\(\s*[a-z]+(?:_[a-z]+)+(?: [\w-]+)?\s*\)/g, put: "" },
  // A bare request line: "GET /repos/o/r/pulls/9".
  { find: /\b(?:GET|PUT|POST|PATCH|DELETE) \/\S+/g, put: "", leak: /\b(?:GET|PUT|POST|PATCH|DELETE) \// },
  // A harness profile and model, with the word that leads to it: "by harness:pi-review/claude:claude-opus-5-5".
  { find: /\s*\b(?:by|on|with|from) [\w.-]+:[\w.-]+\/[\w.-]+:[\w.:-]+/g, put: "" },
  { find: /\s*\b[\w.-]+:[\w.-]+\/[\w.-]+:[\w.:-]+/g, put: "", leak: /\b[\w.-]+:[\w.-]+\/[\w.-]+:/ },
  // Commit hashes, with the "at" before them.
  { find: /,?\s*\b(?:at|on|from|to) (?:commit )?[0-9a-f]{7,40}\b/g, put: "" },
  { find: /\b[0-9a-f]{12,40}\b/g, put: "", leak: /\b[0-9a-f]{12,40}\b/ },
  // API paths.
  { find: /\s\/(?:repos|v1|api)\/\S+/g, put: "", leak: /\/repos\// },
  // Exception class names.
  { find: /\b[A-Z][A-Za-z]+(?:Error|Exception)\b:?\s*/g, put: "", leak: /Error\b|Exception\b|Traceback/ },
  // Task ids.
  { find: /\bt-[0-9a-f]{8,}\b/g, put: "this task" },
  // Field names, last, written as words: "mergeable_state" reads "mergeable state".
  { find: /\b[a-z]+(?:_[a-z]+)+\b/g, put: (piece) => piece.replace(/_/g, " "), leak: /\b[a-z]+_[a-z_]+\b/ },
];

const CASUAL: [string, string][] = [
  ["does not", "doesn't"], ["do not", "don't"], ["did not", "didn't"], ["is not", "isn't"], ["are not", "aren't"],
  ["was not", "wasn't"], ["has not", "hasn't"], ["have not", "haven't"], ["cannot", "can't"], ["will not", "won't"],
  ["would not", "wouldn't"],
];

function scrub(raw: string): string {
  let text = raw;
  for (const { find, put } of INTERNALS) text = typeof put === "string" ? text.replace(find, put) : text.replace(find, put);
  text = text.replace(/\(\s*\)/g, "");
  text = text.replace(/\s+([,;:]|\.(?!\w))/g, "$1");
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

// A first word that is written one way only: an address, a path or a code name (said.py capitalized). \x60: a backtick.
const WRITTEN_ONE_WAY = /^\S*(?:[@/\\_\x60]|\w[.:#]\w|[a-z][A-Z])/;

// The text with a capital first, unless its first word is an address, a path or a code name, which stays as it is.
export function cap(text: string): string {
  return WRITTEN_ONE_WAY.test(text) ? text : text.charAt(0).toUpperCase() + text.slice(1);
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

// What words shown to a person may never hold, whatever the voice: the marks of the pieces `scrub` takes out.
const LEAKS = INTERNALS.flatMap(({ leak }) => (leak ? [leak] : []));

export function leaks(text: string): string[] {
  return LEAKS.map((p) => text.match(p)?.[0]).filter((m): m is string => !!m);
}
