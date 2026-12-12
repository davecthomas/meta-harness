// Created by the meta-harness in run t-f875ba38030a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

// Whether one text only repeats what other texts on the same card or box already say. Used by pages that draw
// several served sentences side by side (saysOnce.ts is the test that holds them to it).

const SMALL = new Set(["this", "that", "with", "from", "have", "been", "will", "then", "than", "when", "into", "does", "were", "their", "there"]);

// The words that carry a sentence's facts, cut to five letters so "merged" and "merges" meet.
function stems(text: string): string[] {
  return (text.toLowerCase().match(/\p{L}{4,}/gu) ?? []).filter((w) => !SMALL.has(w)).map((w) => w.slice(0, 5));
}

// True when at least three quarters of the text's fact words (and at least two) appear in the others.
export function covered(text: string, others: (string | null | undefined)[]): boolean {
  const mine = [...new Set(stems(text))];
  if (mine.length < 2) return false;
  const known = new Set(others.flatMap((o) => stems(o ?? "")));
  return mine.filter((w) => known.has(w)).length / mine.length >= 0.75;
}

// The sentences of a text, split by the one rule in said.ts, for the pages that compare them with `covered`.
export { sentences } from "./said";
