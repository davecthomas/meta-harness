// Matches what is typed in the issue picker against the open issues it keeps, with no call for each letter.

import type { FoundIssue } from "./issueFinder";

// An issue with what it is matched on, worked out once for the whole list.
export interface Indexed {
  issue: FoundIssue;
  key: string;
  number: string;
  title: string;
  words: string[];
}

const words = (text: string) => text.toLowerCase().match(/[\p{L}\p{N}_]+/gu) ?? [];

// What people call an issue: VL-12, o/r#12.
export const keyOf = (ref: string) => ref.replace(/^[a-z]+:/, "");

export function index(issues: FoundIssue[]): Indexed[] {
  return issues.map((issue) => ({
    issue,
    key: keyOf(issue.ref).toLowerCase(),
    number: String(issue.number),
    title: issue.title.toLowerCase(),
    words: words(issue.title),
  }));
}

// Punctuation that opens or closes a key in a sentence.
const EDGE = /^[("'[]+|[)"'\].,;:!?]+$/g;

// The keys typed, when every part of the text could be one: VL-12, vl-12, 12, #12, o/r#12. Punctuation around a
// key is no part of it, so "VL-12:" or "(VL-12)", copied from a sentence, is VL-12.
const KEY = /^(?:(?:jira:)?[a-z][a-z0-9_]+-\d+|(?:github:)?[\w.-]+\/[\w.-]+#\d+|#?\d+)$/i;
export function keysIn(text: string): string[] {
  const parts = text.split(/[\s,]+/).map((part) => part.replace(EDGE, "")).filter(Boolean);
  return parts.length && parts.every((part) => KEY.test(part)) ? [...new Set(parts)] : [];
}

// The keys written among other words, by the same pattern: VL-12, jira:VL-12, o/r#12. In a sentence a bare number
// is a number, and a Jira key is written in capitals, so "3 bugs" and "utf-8" are no keys.
export function keysAmong(text: string): string[] {
  const parts = text.split(/[\s,]+/).map((part) => part.replace(EDGE, ""));
  const lowercase = (part: string) => /^(?:jira:)?[A-Za-z][A-Za-z0-9_]+-\d+$/.test(part) && /[a-z]/.test(part.replace(/^jira:/, ""));
  const found = parts.filter((part) => KEY.test(part) && !/^#?\d+$/.test(part) && !lowercase(part));
  return [...new Set(found)];
}

// The keys a description holds: every part when it is nothing but keys, else the keys among its words.
export const keysInText = (text: string): string[] => {
  const only = keysIn(text);
  return only.length ? only : keysAmong(text);
};

// The text with these keys taken out, and the commas and spaces they leave behind tidied away.
export function withoutKeys(text: string, keys: string[]): string {
  if (!keys.length) return text;
  const escaped = keys.map((key) => key.replace(/[.*+?^${}()|[\]\\/#]/g, "\\$&"));
  // A key with the comma that follows it, as in a list of them.
  const key = new RegExp(`(^|[\\s,(\\["'])(?:${escaped.join("|")})(?:[ \\t]*,)?(?=$|[\\s,.;:!?)\\]"'])`, "g");
  return text
    .replace(key, "$1")
    .replace(/\(\s*\)|\[\s*\]/g, "")
    .replace(/[ \t]*,(?:[ \t]*,)+/g, ",")
    .replace(/(^|\n)[ \t]*,[ \t]*/g, "$1")
    .replace(/[ \t]*,[ \t]*(?=[.;:!?]|\n|$)/g, "")
    .replace(/[ \t]+([.,;:!?])/g, "$1")
    .replace(/[ \t]{2,}/g, " ")
    .replace(/[ \t]+(?=\n|$)/g, "")
    .replace(/(^|\n)[ \t]+/g, "$1")
    .trim();
}

// How many letters apart two words are, counting a swapped pair as one; stops once past most.
function apart(a: string, b: string, most: number): number {
  if (Math.abs(a.length - b.length) > most) return most + 1;
  let before: number[] = [];
  let last = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const row = [i];
    for (let j = 1; j <= b.length; j++) {
      let cost = Math.min(last[j] + 1, row[j - 1] + 1, last[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) cost = Math.min(cost, before[j - 2] + 1);
      row.push(cost);
    }
    if (Math.min(...row) > most) return most + 1;
    before = last;
    last = row;
  }
  return last[b.length];
}

const newest = (a: Indexed, b: Indexed) => b.issue.updated_at.localeCompare(a.issue.updated_at);

// The issues the text finds: an exact key, then keys that start with it, then titles with every word, the last
// of which may be unfinished. All of them, newest first, when nothing is typed.
export function match(all: Indexed[], text: string): FoundIssue[] {
  const typed = text.trim().toLowerCase().replace(/^(?:jira|github):/, "");
  if (!typed) return [...all].sort(newest).map((x) => x.issue);
  const bare = typed.replace(/^#/, "");
  const rank = (x: Indexed): number => {
    if (x.key === typed || x.number === bare) return 0;
    if (x.key.startsWith(typed) || (/^\d+$/.test(bare) && x.number.startsWith(bare))) return 1;
    if (!asked.length) return -1;
    return asked.every((w, i) => (i < asked.length - 1 ? x.words.includes(w) : x.words.some((y) => y.startsWith(w)))) ? 2 : -1;
  };
  const asked = words(typed);
  const ranked = all.map((x) => ({ x, at: rank(x) })).filter(({ at }) => at >= 0);
  return ranked.sort((a, b) => a.at - b.at || newest(a.x, b.x)).map(({ x }) => x.issue);
}

// Titles a letter or two away from what was typed, for when nothing matches. Never for a key or a number: a
// near key is another issue.
export function close(all: Indexed[], text: string, most = 8): FoundIssue[] {
  if (/\d/.test(text)) return [];
  const asked = words(text).filter((w) => w.length > 3);
  if (!asked.length) return [];
  const near = (w: string, y: string) => y.startsWith(w) || apart(w, y, w.length > 6 ? 2 : 1) <= (w.length > 6 ? 2 : 1);
  // Each typed word is compared once with each distinct word of the titles, not once for every issue.
  const close = asked.map((w) => new Set([...vocabulary(all)].filter((y) => near(w, y))));
  return all.filter((x) => close.every((ok) => x.words.some((y) => ok.has(y)))).sort(newest).slice(0, most).map((x) => x.issue);
}

// The distinct words of every title, kept for each list.
const vocabularies = new WeakMap<Indexed[], Set<string>>();
function vocabulary(all: Indexed[]): Set<string> {
  let found = vocabularies.get(all);
  if (!found) vocabularies.set(all, (found = new Set(all.flatMap((x) => x.words))));
  return found;
}
