import { expect, test } from "vitest";
import { inputsOf } from "./spoken";

test("a question's inputs read by name: a spec by its file or issue, repos as a list, the level by its name", () => {
  expect(inputsOf({ goal: "Speed up", "spec.path": "docs/spec.md", "spec.repo": "acme/api", repos: ["acme/api", "acme/web"], autonomy: "full", max_usd: 40, watch: true, round_count: 2, none: "" })).toEqual([
    ["Spec", ["File docs/spec.md in acme/api"]],
    ["Repos", ["acme/api", "acme/web"]],
    ["Level", ["Assertive"]],
    ["Budget", ["$40"]],
    ["Watch", ["Yes"]],
    ["Round count", ["2"]],
  ]);
  expect(inputsOf({ "spec.ref": "acme/api#4" })).toEqual([["Spec", ["Issue acme/api#4"]]]);
});
