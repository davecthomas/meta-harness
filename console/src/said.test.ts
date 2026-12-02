import { describe, expect, it } from "vitest";
import { leaks, say, sayInline, setVoice, voice, type Voice } from "./said";
import shared from "../../tests/said_cases.json";

// The cases the Python writer (src/meta_harness/said.py) is held to as well.
const CASES = shared as { raw: string; voice: Voice; text: string }[];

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

describe("an outside system's sentence", () => {
  it("is kept as the planner wrote it", () => {
    const sentence = "The machine that runs tasks is having an outage, so task runs are waiting. Muxxy picks up when it recovers. Nothing is needed from you.";
    expect(say(sentence, { tone: "casual", detail: "low" })).toBe(sentence);
  });
});
