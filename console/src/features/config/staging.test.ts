import { expect, test } from "vitest";
import { countChanges, describeChanges, getIn, isChanged, lineDiff, reasonTarget, setIn, shapeProblems } from "./staging";

test("the diff marks removed and added lines and keeps the rest", () => {
  expect(lineDiff("a\nb\nc", "a\nB\nc")).toEqual([
    { sign: " ", text: "a" },
    { sign: "-", text: "b" },
    { sign: "+", text: "B" },
    { sign: " ", text: "c" },
  ]);
});

test("a value is set at a path without touching the original, and undefined removes it", () => {
  const doc = { tiers: [{ name: "a", models: ["x"] }], profiles: { p: { image: "i", tools: ["read"] } } };
  const next = setIn(doc, ["tiers", 0, "models"], ["x", "y"]);
  expect(getIn(next, ["tiers", 0, "models"])).toEqual(["x", "y"]);
  expect(doc.tiers[0].models).toEqual(["x"]);
  expect(setIn(doc, ["profiles", "p", "image"], undefined).profiles.p).toEqual({ tools: ["read"] });
  expect(isChanged(doc, next, ["tiers", 0, "models"])).toBe(true);
  expect(isChanged(doc, next, ["profiles"])).toBe(false);
});

test("changes are counted by value: a list of strings is one, and tiers are compared one by one", () => {
  const before = { tiers: [{ name: "a", description: "d", models: ["x"] }], default_tier: "a" };
  expect(countChanges(before, before)).toBe(0);
  const after = { tiers: [{ name: "a", description: "e", models: ["x", "y", "z"] }], default_tier: "a", on_exhausted: "fail" };
  expect(countChanges(before, after)).toBe(3);
});

test("a refused save's reasons go to the profile, repo or field they name", () => {
  // AI models places nothing by a reason's words: the service gives each problem with its place (AiModelsView.test.tsx).
  const models = { router: { tiers: [{ name: "standard" }] }, jobs: { plan: {} } };
  for (const reason of ["Plan a goal has no model. Add at least one", "tier standard: thinking huge is not allowed", "default_tier is required", "the classifiers use an unknown model"]) {
    expect(reasonTarget("ai_models", models, reason), reason).toBeNull();
  }
  expect(reasonTarget("profiles", { profiles: { "pi-lean": {} } }, "pi-lean: max_turns must be a positive number")).toBe("profile:pi-lean:max_turns");
  expect(reasonTarget("profiles", { profiles: { "pi-lean": {} } }, "pi-lean: resources.memory_gb must be a positive number")).toBe("profile:pi-lean:resources.memory_gb");
  expect(reasonTarget("profiles", { profiles: { "pi-lean": {} } }, "pi-lean: unknown tools teleport")).toBe("profile:pi-lean:tools");
  expect(reasonTarget("profiles", { profiles: { "pi-lean": {} } }, "pi-lean: a harness profile is an object")).toBe("profile:pi-lean");
  expect(reasonTarget("profiles", { profiles: { "pi-lean": {} } }, "tier standard still names harness profile pi-gone")).toBeNull();
  expect(reasonTarget("repos", { repos: { "o/a": {} } }, "o/a: default_checks must be a list of commands")).toBe("repo:o/a:default_checks");
  expect(reasonTarget("repos", { repos: { "o/a": {} } }, "o/a: tracker must be one of github")).toBe("repo:o/a:tracker");
  expect(reasonTarget("repos", { repos: { "o/a": {} } }, "o/a: a repo's entry is an object")).toBe("repo:o/a");
  expect(reasonTarget("task_policy", {}, "max_parallel 12 is more than the 8 task sandboxes the server can run")).toBe("max_parallel");
  expect(reasonTarget("task_policy", {}, "reviewer x names harness profile y, which the profiles lack")).toBe("reviewers");
  expect(reasonTarget("task_policy", {}, 'max_goal_usd must be an amount above 0 and at most 1000, such as "100.00"')).toBe("max_goal_usd");
  expect(reasonTarget("task_policy", {}, "max_task_usd must be an amount above 0 and at most 1000")).toBe("max_task_usd");
  expect(reasonTarget("task_policy", {}, "max_task_usd is $30.00, below the $40.00 spend limit of a large task on the Advanced tab")).toBe("max_task_usd");
  // Advanced: a reason about one size goes on that size's field, any other on its setting's.
  expect(reasonTarget("advanced", {}, "max_usd_by_size.large is $150.00, above $100.00, the most one task may spend")).toBe("max_usd_by_size.large");
  expect(reasonTarget("advanced", {}, "max_usd_by_size: huge is not an issue size. Use small, medium or large")).toBe("max_usd_by_size");
  expect(reasonTarget("advanced", {}, "max_usd_by_size must be an object from issue size (small, medium, large) to an amount")).toBe("max_usd_by_size");
  expect(reasonTarget("advanced", {}, 'default_task_usd must be an amount above $0.00 and at most $1,000.00, such as "10.00"')).toBe("default_task_usd");
  expect(reasonTarget("advanced", {}, "max_parallel is not an Advanced setting. Remove it")).toBeNull();
  expect(reasonTarget("advanced", {}, "added_servers_month_usd must be a whole number of dollars from $0 to $1,500")).toBe("added_servers_month_usd");
});

// The service's words for a remedy it refuses (`check_task_policy` in config/kinds.py). remedies.retry is the start
// of remedies.retry_stronger, so a reason lands on a remedy only when it names that remedy whole.
test("a refused save's reason about a remedy lands on that remedy, named whole", () => {
  expect(reasonTarget("task_policy", {}, "remedies.retry must be a whole number from 0 to 3: how many tries it makes (0 turns it off)")).toBe("retry");
  expect(reasonTarget("task_policy", {}, "remedies.retry_stronger must be a whole number from 0 to 3: how many tries it makes (0 turns it off)")).toBe("retry_stronger");
  expect(reasonTarget("task_policy", {}, "remedies.start_over must be a whole number from 0 to 3: how many tries it makes (0 turns it off)")).toBe("start_over");
  expect(reasonTarget("task_policy", {}, "remedies.restart_checks must be 0 or 1: Muxxy restarts a pull request's checks once for each commit, or not at all (0)")).toBe("restart_checks");
  expect(reasonTarget("task_policy", {}, "remedies.rerun_checks must be a whole number from 0 to 3: how many tries it makes (0 turns it off)")).toBe("rerun_checks");
  // A name that is no remedy, and the remedies as a whole, have no control: they show above the view.
  expect(reasonTarget("task_policy", {}, "remedies.retry_forever is no remedy; the remedies with tries are retry")).toBeNull();
  expect(reasonTarget("task_policy", {}, "remedies must be an object of remedy names and how many tries each makes")).toBeNull();
});

test("a refused save's reason about a task policy switch or the modes lands on its control", () => {
  expect(reasonTarget("task_policy", {}, "autonomy_modes must be a list of one or more of ask, standard: the levels a user may pick for a goal")).toBe("autonomy_modes");
  expect(reasonTarget("task_policy", {}, "budget_policy must be one of block, track: block stops work")).toBe("budget_policy");
  expect(reasonTarget("task_policy", {}, "writing_pass must be true or false: false posts what a run wrote")).toBe("writing_pass");
  expect(reasonTarget("task_policy", {}, "credential_redaction must be true or false. True replaces tokens")).toBe("credential_redaction");
  expect(reasonTarget("task_policy", {}, "review.hold_minutes must be a whole number of minutes, 0 or more")).toBe("hold_minutes");
  expect(reasonTarget("task_policy", {}, "max_parallel 9 is more than the 8 task sandboxes the server can run")).toBe("max_parallel");
});

test("shapeProblems names each container a kind's view can't read, and passes a document it can", () => {
  // AI models: only what the page reads. The service checks the rest of a draft and gives each problem with its place.
  expect(shapeProblems("ai_models", { jobs: {}, router: { tiers: [{ name: "standard", models: ["claude:a"] }], classifier: {} } })).toEqual([]);
  expect(shapeProblems("ai_models", { jobs: [], router: "x" })).toEqual(["router must be an object", "jobs must be an object of named entries"]);
  expect(shapeProblems("ai_models", { router: { tiers: "standard", classifier: 3 } })).toEqual(["router.classifier must be an object", "router.tiers must be a list", "jobs must be an object of named entries"]);
  expect(shapeProblems("ai_models", { jobs: { plan: 3 }, router: { tiers: [{ models: [] }, 3] } })).toEqual(["router.tiers[0] needs a name", "router.tiers[1] must be an object", "jobs.plan must be an object"]);
  expect(shapeProblems("profiles", { profiles: { lean: { tools: "bash", resources: 2 } } })).toEqual([
    "profiles.lean.tools must be a list of tool names",
    "profiles.lean.resources must be an object",
  ]);
  expect(shapeProblems("repos", { repos: [] })).toEqual(["repos must be an object of named entries"]);
  expect(shapeProblems("task_policy", { review: { reviewers: "x" } })).toEqual(["review.reviewers must be a list of reviewers"]);
  expect(shapeProblems("advanced", { max_usd_by_size: ["10.00"] })).toEqual(["max_usd_by_size must be an object from issue size to a value"]);
  expect(shapeProblems("advanced", { max_usd_by_size: { small: "x" }, default_task_usd: "y" })).toEqual([]);
});

test("the review says each change in words, by where it is, one line for each change counted", () => {
  const before = { default_tier: "fast", tiers: [{ name: "fast", thinking: "low", models: ["a", "b"] }], repos: { "o/a": { default_checks: ["make test"] } } };
  const after = { default_tier: "fast", tiers: [{ name: "fast", thinking: "high", models: ["b", "c"] }], repos: { "o/b": { default_checks: [] } } };
  const said = describeChanges(before, after);
  expect(said).toEqual([
    "tiers › fast › thinking: low to high",
    "tiers › fast › models: added c; removed a",
    "repos › o/a: removed",
    "repos › o/b: added",
  ]);
  expect(said.length).toBe(countChanges(before, after));
  expect(describeChanges(before, before)).toEqual([]);
  expect(describeChanges({ models: ["a", "b"] }, { models: ["b", "a"] })).toEqual(["models: reordered"]);
});
