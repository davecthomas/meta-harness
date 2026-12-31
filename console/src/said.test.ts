import { describe, expect, it } from "vitest";
import { leaks, say, sayInline, sayServed, sentences, setVoice, unmarked, voice, type Voice } from "./said";
import shared from "../../tests/said_cases.json";
import split from "../../tests/sentences_cases.json";

// The cases the Python writer (src/meta_harness/said.py) is held to as well.
const CASES = shared as { raw: string; voice: Voice; text: string }[];
// The cases said.sentences is held to as well (tests/test_sentences_cases.py).
const SPLITS = split as { text: string; sentences: string[] }[];

describe("the sentences of a text", () => {
  it.each(SPLITS)("splits $text as said.sentences does", (c) => {
    expect(sentences(c.text)).toEqual(c.sentences);
  });

  it("leaves out what leads a line, so a numbered sentence reads as the same sentence unnumbered", () => {
    expect(unmarked("1. Use e.g. a cache.")).toBe("Use e.g. a cache.");
    expect(unmarked("> - Then go.")).toBe("Then go.");
    expect(unmarked("Then go.")).toBe("Then go.");
  });
});

describe("what Muxxy says to a person", () => {
  it.each(CASES)("says $text", (c) => {
    expect(say(c.raw, c.voice)).toBe(c.text);
    expect(leaks(say(c.raw, c.voice))).toEqual([]);
  });

  it.each([
    'GitHub PUT /repos/o/r/pulls/9/merge answered 405: {"message":"nope"} (mergeable_state blocked)',
    "run 3 on harness:pi/claude:claude-sonnet-5-5 ended for good at 0123456789ab",
    'RuntimeError: Task API 500: {"detail": "boom"}',
    "its checks passed at eaa81f1b623e; merged as 0123456789abcdef",
  ])("shows nothing written for the log: %s", (raw) => {
    for (const tone of ["casual", "balanced", "formal"] as const) for (const detail of ["low", "medium", "high"] as const) expect(leaks(say(raw, { tone, detail }))).toEqual([]);
  });

  it.each([
    ["a commit", "merged as 0123456789abcdef"],
    ["a code host's path", "read /repos/o/r/pulls/9 again"],
    ["JSON", 'it answered {"message": "nope"}'],
    ["a field name", "the mergeable_state was blocked"],
    ["a harness and model", "run 3 on harness:pi/claude:claude-sonnet-5-5 ended"],
    ["a request line", "PUT /rest/api/2/issue/X-1 failed"],
    ["an exception", "RuntimeError: boom"],
  ])("takes out %s, which leaks finds when it is left in", (_, raw) => {
    expect(leaks(raw)).not.toEqual([]);
    expect(leaks(say(raw, { tone: "formal", detail: "high" }))).toEqual([]);
  });

  it("uses the signed-in user's voice, and the default for a setting it does not know", () => {
    setVoice({ tone: "formal", detail: "high" });
    expect(voice()).toEqual({ tone: "formal", detail: "high" });
    expect(say("it does not merge")).toBe("It does not merge.");
    setVoice({ tone: "loud", detail: null });
    expect(voice()).toEqual({ tone: "casual", detail: "low" });
    expect(say("it does not merge")).toBe("It doesn't merge.");
  });

  it("fits inside a sentence", () => {
    expect(sayInline("The run ended.")).toBe("the run ended");
    expect(sayInline("GitHub refused it")).toBe("GitHub refused it");
  });
});

describe("the server's words", () => {
  const served = { text: "Pull request #9 merged.", raw: "merged as 0123456789abcdef", kind: "merged", wordings: { "formal.high": "Pull request #9 merged. Its checks passed." } };

  it("are drawn at the reader's voice when the server sent them", () => {
    expect(sayServed(served, null, { tone: "formal", detail: "high" })).toBe("Pull request #9 merged. Its checks passed.");
  });

  it("give way to the cleaner for a record from before kinds", () => {
    expect(sayServed(null, "its checks passed at eaa81f1b623e", { tone: "casual", detail: "low" })).toBe("Its checks passed.");
    expect(leaks(sayServed({ ...served, wordings: {} }, null, { tone: "casual", detail: "low" }))).toEqual([]);
  });
});

describe("an outside system's sentence", () => {
  it("is kept as the planner wrote it", () => {
    const sentence = "The part of the main server that runs tasks is having an outage, so task runs are waiting. Muxxy picks up when it recovers. Nothing is needed from you.";
    expect(say(sentence, { tone: "casual", detail: "low" })).toBe(sentence);
  });
  it("about trouble short of an outage is kept too, for what waits and for what may be slow", () => {
    for (const sentence of [
      "GitHub Actions is having trouble, so this waits. Muxxy picks up when it recovers. Nothing is needed from you.",
      "GitHub Actions is having trouble, so some checks may be late. Muxxy keeps working. Nothing is needed from you.",
      // As a page's notice says it (outside.notice), beside other work that may need the reader.
      "GitHub Actions is having trouble, so some checks may be late. Muxxy keeps working.",
      "GitHub Actions is having an outage, so checks and merges are waiting. Muxxy picks up when it recovers.",
    ]) expect(say(sentence, { tone: "casual", detail: "low" })).toBe(sentence);
  });
});

it("a record saved before the rename, with voices, still reads at the reader's tone and detail", () => {
  const older = { text: "Pull request #9 merged.", raw: "", kind: "merged", voices: { "formal.high": "Pull request #9 merged. Its checks passed." } };
  expect(sayServed(older as never, null, { tone: "formal", detail: "high" })).toBe("Pull request #9 merged. Its checks passed.");
});
