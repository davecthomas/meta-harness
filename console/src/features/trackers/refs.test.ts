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
