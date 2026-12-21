import { expect, test } from "vitest";
import { refInPath } from "./refs";

test("a ref in a request path decodes back to the ref, whatever it holds", () => {
  for (const ref of ["github:o/r#12", "jira:PROJ-12", "mh:3f2a9c", "jira:A?b", "jira:100%", "github:o/r#1#2", "jira:A%41"]) {
    expect(decodeURIComponent(refInPath(ref))).toBe(ref);
  }
});

test("a ref in a request path keeps the slash between owner and repo and encodes the rest", () => {
  expect(refInPath("github:o/r#12")).toBe("github%3Ao/r%2312");
  expect(refInPath("github:o/r#1#2")).toBe("github%3Ao/r%231%232");
  expect(refInPath("jira:A?b")).toBe("jira%3AA%3Fb");
  expect(refInPath("jira:100%")).toBe("jira%3A100%25");
});

import { beforeEach } from "vitest";
import { setTrackers, ticketsIn } from "./refs";
import type { Trackers } from "./api";

const refs = (text: string) => ticketsIn(text).filter((p) => typeof p !== "string").map((p) => (p as { ref: string }).ref);

beforeEach(() => {
  setTrackers({ trackers: [{ scheme: "jira", title: "Jira", issue_url_prefix: "https://x.atlassian.net/browse/", project_keys: ["VL"] }] } as unknown as Trackers);
});

test("ticketsIn finds each form at the start, middle and end of a sentence", () => {
  expect(ticketsIn("VL-12 is open")).toEqual([{ ticket: "VL-12", ref: "jira:VL-12" }, " is open"]);
  expect(refs("See o/r#12 now")).toEqual(["github:o/r#12"]);
  expect(refs("Blocked by jira:VL-12")).toEqual(["jira:VL-12"]);
  expect(refs("Blocked by github:o/r#3.")).toEqual(["github:o/r#3"]);
});

test("ticketsIn stops at punctuation and finds two in one text", () => {
  expect(refs("(VL-1), then VL-2; also o/r#3!")).toEqual(["jira:VL-1", "jira:VL-2", "github:o/r#3"]);
  expect(ticketsIn("a VL-1.").join("")).toContain("a ");
});

test("words, unlisted projects and keys inside longer words are not tickets", () => {
  expect(ticketsIn("UTF-8 and SHA-256")).toEqual(["UTF-8 and SHA-256"]);
  expect(refs("ZZ-12 is not listed")).toEqual([]);
  expect(refs("XVL-12 and VL-12x and VL_VL-12 and https://a.io/VL-12")).toEqual([]);
});
