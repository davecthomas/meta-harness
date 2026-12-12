import { expect, test } from "vitest";
import { close, index, keysAmong, keysIn, keysInText, match, namesIssue, withoutKeys } from "./findIssues";
import type { FoundIssue } from "./issueFinder";

const issue = (ref: string, title: string, updated_at = "2026-11-01"): FoundIssue => ({
  ref, number: Number(ref.match(/\d+$/)![0]), title, labels: [], status: "", repo: "", updated_at, held_by: null,
});
const ALL = index([
  issue("jira:VL-4321", "Goal page tabs", "2026-11-03"),
  issue("jira:VL-432", "Pause the timer", "2026-11-01"),
  issue("jira:VL-9", "Timer for 4321 goals", "2026-11-02"),
  issue("github:o/r#853", "Docs deploy nothing"),
]);
const refs = (found: FoundIssue[]) => found.map((i) => i.ref);

test.each([
  ["VL-4321", "jira:VL-4321"],
  ["vl-4321", "jira:VL-4321"],
  ["jira:VL-4321", "jira:VL-4321"],
  ["4321", "jira:VL-4321"],
  ["#853", "github:o/r#853"],
  ["853", "github:o/r#853"],
  ["o/r#853", "github:o/r#853"],
])("%s finds its issue first", (typed, ref) => expect(refs(match(ALL, typed))[0]).toBe(ref));

test("a key in any case, with its tracker or without, or a number with or without # names its issue", () => {
  const vl = issue("jira:VL-4321", "Goal page tabs");
  const gh = issue("github:o/r#853", "Docs deploy nothing");
  for (const text of ["VL-4321", "vl-4321", "Vl-4321", " VL-4321 ", "jira:VL-4321", "JIRA:vl-4321", "4321", "#4321"]) {
    expect(namesIssue(text, vl), text).toBe(true);
  }
  for (const text of ["o/r#853", "O/R#853", "github:o/r#853", "853", "#853"]) expect(namesIssue(text, gh), text).toBe(true);
  for (const text of ["VL-432", "VL-43210", "432", "##4321", "tabs", ""]) expect(namesIssue(text, vl), text).toBe(false);
  for (const text of ["o/r#85", "x/r#853", "VL-853"]) expect(namesIssue(text, gh), text).toBe(false);
});

test("an exact key comes before keys that start with it, and those before titles", () => {
  expect(refs(match(ALL, "vl-432"))).toEqual(["jira:VL-432", "jira:VL-4321"]);
  expect(refs(match(ALL, "4321"))).toEqual(["jira:VL-4321", "jira:VL-9"]);
});

test("every word must be in the title, in any order and any case, and only the last can be unfinished", () => {
  expect(refs(match(ALL, "TIMER pau"))).toEqual(["jira:VL-432"]);
  expect(refs(match(ALL, "timer"))).toEqual(["jira:VL-9", "jira:VL-432"]);
  expect(refs(match(ALL, "tim pause"))).toEqual([]);
  expect(refs(match(ALL, "!!!"))).toEqual([]);
  expect(refs(match(ALL, ""))[0]).toBe("jira:VL-4321");
});

test("a typo has close titles, and a key or number never does", () => {
  expect(refs(close(ALL, "tiemr"))).toEqual(["jira:VL-9", "jira:VL-432"]);
  expect(refs(close(ALL, "deplyo nothing"))).toEqual(["github:o/r#853"]);
  for (const text of ["vl-4322", "4322", "xyzzy", "tmr"]) expect(close(ALL, text)).toEqual([]);
});

test("text is keys only when every part is one", () => {
  expect(keysIn("VL-1, vl-2\n#3 o/r#4 VL-1")).toEqual(["VL-1", "vl-2", "#3", "o/r#4"]);
  expect(keysIn("fix VL-1")).toEqual([]);
  expect(keysIn(" ")).toEqual([]);
  // Copied from a sentence: the punctuation around a key is no part of it.
  expect(keysIn("VL-15301:")).toEqual(["VL-15301"]);
  expect(keysIn("(VL-1), VL-2.")).toEqual(["VL-1", "VL-2"]);
});

test("an issue link is read as the key it names", () => {
  expect(keysIn("https://example.atlassian.net/browse/VL-12")).toEqual(["VL-12"]);
  expect(keysIn("https://example.atlassian.net/browse/vl-12/?focusedId=5")).toEqual(["VL-12"]);
  expect(keysIn("https://example.atlassian.net/jira/software/projects/VL/boards/1?selectedIssue=VL-12")).toEqual(["VL-12"]);
  expect(keysIn("https://github.com/o/r/issues/12")).toEqual(["o/r#12"]);
  expect(keysIn("https://github.com/o/r/issues/12/?x=1#issuecomment-3")).toEqual(["o/r#12"]);
  expect(keysIn("https://github.com/o/r/pull/12")).toEqual(["o/r#12"]);
  // Copied from a sentence, and mixed with keys.
  expect(keysIn("(https://example.atlassian.net/browse/VL-12).")).toEqual(["VL-12"]);
  expect(keysIn("see: https://github.com/o/r/issues/3,")).toEqual([]);
  expect(keysIn("https://github.com/o/r/issues/3, VL-1\nhttps://example.atlassian.net/browse/VL-2;")).toEqual(["o/r#3", "VL-1", "VL-2"]);
  // Not issues.
  expect(keysIn("https://example.com/about")).toEqual([]);
  expect(keysIn("https://github.com/o/r")).toEqual([]);
});

test("links go out of a description of nothing else, and stay in a sentence", () => {
  const links = "https://example.atlassian.net/browse/VL-1 https://github.com/o/r/issues/2";
  expect(keysInText(links)).toEqual(["VL-1", "o/r#2"]);
  expect(withoutKeys(links, ["VL-1", "o/r#2"])).toBe("");
  const sentence = "Fix https://example.atlassian.net/browse/VL-1 soon";
  expect(keysInText(sentence)).toEqual([]);
  expect(withoutKeys(sentence, ["VL-1"])).toBe(sentence);
});

test("keys among words are full keys: never a bare number, and a Jira key in capitals", () => {
  expect(keysAmong("Fix the 3 bugs in VL-1 and (o/r#4), see VL-2.")).toEqual(["VL-1", "o/r#4", "VL-2"]);
  expect(keysAmong("Use utf-8 for #12 and covid-19 notes")).toEqual([]);
  expect(keysInText("VL-1 VL-2, VL-3")).toEqual(["VL-1", "VL-2", "VL-3"]);
  expect(keysInText("Make exports faster VL-7")).toEqual(["VL-7"]);
});

test("taking keys out of a description leaves its words tidy", () => {
  expect(withoutKeys("VL-1 VL-2, VL-3", ["VL-1", "VL-2", "VL-3"])).toBe("");
  expect(withoutKeys("Make exports faster. VL-7, VL-8", ["VL-7", "VL-8"])).toBe("Make exports faster.");
  expect(withoutKeys("Fix VL-1, the timer (VL-2).", ["VL-1", "VL-2"])).toBe("Fix the timer.");
  expect(withoutKeys("Fix VL-1 and VL-10", ["VL-1"])).toBe("Fix and VL-10");
  expect(withoutKeys("Fix VL-1", [])).toBe("Fix VL-1");
});

// The milliseconds the fastest of several runs of find takes. A machine busy with other tests can pause any one
// run, so one run's time says how busy the machine was. The fastest run says how fast the code is.
function fastest(find: () => unknown, runs = 5): number {
  let best = Infinity;
  for (let run = 0; run < runs; run++) {
    const before = performance.now();
    find();
    best = Math.min(best, performance.now() - before);
  }
  return best;
}

test("5,000 issues are matched, and their close titles found, within 100 ms", () => {
  const many = index(Array.from({ length: 5000 }, (_, n) => issue(`jira:VL-${n + 1}`, `Timer ${n} for goals whose planner pauses before review`)));
  for (const find of [() => match(many, "goals planner pau"), () => close(many, "plannre revieww")]) {
    expect(find().length).toBeGreaterThan(0);
    expect(fastest(find)).toBeLessThan(100);
  }
});
