// Created by the meta-harness in run t-0390fb18f7ff:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { api, type Goal } from "../../../api";
import { useGoalForm } from "./useGoalForm";
import { useData } from "../../../data";
import { stopAfterTip, TIPS } from "../../help/tips";

const GOAL = {
  id: "g-1",
  title: "Hourly billing export",
  statement: "Export billing every hour.",
  repos: ["o/a", "o/b"],
  label: "billing",
  tracker: "jira",
  tracker_settings: { project: "BILL" },
  modality: "feature",
  status: "active",
  auto_merge: false,
  autonomy: "full",
  adversarial_review: true,
  create_epic: false,
  stop: "plan",
  source: ["billing"],
  max_usd: "25.50",
  budget_overage_percent: 15,
  start_after: ["g-0"],
  waits_for: [{ id: "g-0", title: "Earlier goal", status: "active" }],
  max_parallel: 3,
  priority: 2,
  created_by: "me",
  created_at: "2026-01-01T00:00:00Z",
  started_at: null,
  closed_at: null,
} as Goal;

test("fromGoal fills each value from a goal row", () => {
  const { result } = renderHook(() => useGoalForm());
  act(() => result.current.fromGoal(GOAL));
  const f = result.current;
  expect(f.source).toBe("issues");
  expect(f.chosen).toEqual(["o/a", "o/b"]);
  expect(f.tracker).toBe("jira");
  expect(f.trackerSettings).toEqual({ project: "BILL" });
  expect(f.label).toBe("billing");
  expect(f.refs).toEqual([]);
  expect(f.title).toBe("Hourly billing export");
  expect(f.statement).toBe("Export billing every hour.");
  expect(f.spec).toBeNull();
  expect(f.createEpic).toBe(false);
  expect(f.stopAfter).toBe("plan");
  expect(f.autonomy).toBe("full");
  expect(f.budget).toBe(25.5);
  expect(f.overage).toBe(15);
  expect(f.priority).toBe(2);
  expect(f.parallel).toBe(3);
  expect(f.reviews).toBe(true);
  expect(f.startAfter).toEqual(["g-0"]);
  expect(f.startNames).toEqual({ "g-0": "Earlier goal" });
  expect(f.whereAnswer).toContain("o/a, o/b");
  expect(f.madeAnswer).toBe("label billing");
});

afterEach(() => vi.unstubAllGlobals());

// The goal types as the planner serves them: issues may stop after plan or build, a watch after build only.
function serveTypes() {
  const kind = (name: string, may_stop_after: string[]) => ({ name, stages: ["plan", "build"], may_stop_after, sysadmin: false });
  const types = { types: [kind("issues", ["plan", "build"]), kind("watch", ["build"])] };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(types), { status: 200, headers: { "Content-Type": "application/json" } })));
}

test("the stop is the one picked while the goal's type offers it, else the type's last stage", async () => {
  serveTypes();
  const { result } = renderHook(() => useGoalForm());
  act(() => result.current.fromGoal(GOAL));
  await waitFor(() => expect(result.current.stopChoices).toEqual(["plan", "build"]));
  expect(result.current.stopsAfter).toBe("plan");
  expect(result.current.stopShown).toBe("plan");
  // The stop shows in step 3's answer, and step 4's no longer names it.
  expect(result.current.madeAnswer).toMatch(/ \u00b7 Stop after Plan$|^Stop after Plan$/);
  expect(result.current.runsAnswer).not.toContain("Stop after");
  act(() => result.current.setStopAfter(null));
  expect(result.current.stopsAfter).toBe("build");
  expect(result.current.stopShown).toBe("build");
  expect(result.current.madeAnswer).not.toContain("Stop after");
  // A type with one stop shows no Stop after and sends none: the planner stops it after its last stage.
  act(() => result.current.setSource("watch"));
  expect(result.current.stopsAfter).toBeNull();
  // The slider still shows it, fixed.
  expect(result.current.stopShown).toBe("build");
  // The Self-healing system's stop is named in step 4, where its slider is.
  act(() => result.current.setSource("self_healing"));
  expect(result.current.madeAnswer).not.toContain("Stop after");
});

test("while the list of goal types cannot be read, the form says why and offers every stop but a watch's", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ detail: "No such list." }), { status: 404, headers: { "Content-Type": "application/json" } })));
  const { result } = renderHook(() => useGoalForm());
  act(() => result.current.setSource("describe"));
  await waitFor(() => expect(result.current.typesFailed?.error).toBeTruthy());
  expect(result.current.stopChoices).toEqual(["review", "improve", "plan", "build"]);
  expect(result.current.stopsAfter).toBe("build");
  expect(result.current.reviewsFirst).toBe(false);
  // A goal with no document has no stage before its plan, so its button never says it reviews.
  act(() => result.current.setStopAfter("improve"));
  expect(result.current.stopsBeforePlan).toBe(false);
  act(() => result.current.setStopAfter("plan"));
  expect([result.current.stopsBeforePlan, result.current.plansOnly]).toEqual([false, true]);
  // A document is reviewed before it is planned, whatever the list would say: a stop before the plan, in the order of
  // every stage.
  act(() => result.current.setSource("spec"));
  expect(result.current.reviewsFirst).toBe(true);
  act(() => result.current.setStopAfter("improve"));
  expect(result.current.stopsBeforePlan).toBe(true);
  // A watching goal plans each issue as it comes: it is offered no stop.
  act(() => result.current.setSource("watch"));
  expect([result.current.stopChoices, result.current.stopsAfter]).toEqual([[], null]);
});

test("Stop after's tip says what each stage offered does, and only those", () => {
  expect(stopAfterTip(["plan", "build"])).toBe(`${TIPS.stopAfter} Plan makes the issues and builds nothing. Build makes the issues and builds them.`);
  expect(stopAfterTip(["plan", "build"])).not.toContain("document");
  expect(stopAfterTip(["review", "improve", "plan", "build"])).toContain("Improve fixes the document in a pull request.");
});

test("fromGoal reads a spec goal and a watch", () => {
  const { result } = renderHook(() => useGoalForm());
  act(() => result.current.fromGoal({ ...GOAL, spec: { name: "plan.md", chars: 10 } }));
  expect(result.current.source).toBe("spec");
  expect(result.current.spec).toEqual({ name: "plan.md", text: "" });
  expect(result.current.madeAnswer).toBe("plan.md");
  act(() => result.current.fromGoal({ ...GOAL, watch: { repos: [], stopped_at: null, since: "", last: null } }));
  expect(result.current.source).toBe("watch");
});

test("a form that starts from a goal holds its values", () => {
  const { result } = renderHook(() => useGoalForm(GOAL));
  expect(result.current.priority).toBe(2);
  expect(result.current.chosen).toEqual(["o/a", "o/b"]);
});

test("a new goal's overage is Default overage for a new goal until the person sets one", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(new Response(JSON.stringify(url === "/v1/me/defaults" ? { default_overage_percent: 25 } : { detail: "not stubbed" }), { status: url === "/v1/me/defaults" ? 200 : 404, headers: { "Content-Type": "application/json" } })),
  );
  const { result } = renderHook(() => useGoalForm());
  // Not read yet: no number of the console's own.
  expect(result.current.overage).toBe("");
  await waitFor(() => expect(result.current.overage).toBe(25));
  act(() => result.current.setOverage(40));
  expect(result.current.overage).toBe(40);
  // Emptied by the person, it stays empty, and New goal then sends none.
  act(() => result.current.setOverage(""));
  expect(result.current.overage).toBe("");
});

test("a goal's own overage wins over the default", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(new Response(JSON.stringify(url === "/v1/me/defaults" ? { default_overage_percent: 25 } : { detail: "not stubbed" }), { status: url === "/v1/me/defaults" ? 200 : 404, headers: { "Content-Type": "application/json" } })),
  );
  // The form beside the read it takes the default from, to wait until that is answered.
  const { result } = renderHook(() => ({ form: useGoalForm(GOAL), defaults: useData(api.settingDefaults()).data }));
  await waitFor(() => expect(result.current.defaults?.default_overage_percent).toBe(25));
  expect(result.current.form.overage).toBe(15);
});

test("a follow-on fills only the listed values, and the description starts with Follow on from", () => {
  const { result } = renderHook(() => useGoalForm());
  act(() => result.current.followOn(GOAL, ["https://github.com/o/a/pull/7"]));
  const f = result.current;
  expect(f.chosen).toEqual(["o/a", "o/b"]);
  expect(f.tracker).toBe("jira");
  expect(f.trackerSettings).toEqual({ project: "BILL" });
  expect(f.budget).toBe(25.5);
  expect(f.overage).toBe(15);
  expect(f.parallel).toBe(3);
  expect(f.priority).toBe(2);
  expect(f.autonomy).toBe("full");
  expect(f.statement).toBe("Follow on from Hourly billing export (https://github.com/o/a/pull/7): ");
  // What it does not fill stays as it was.
  expect(f.label).toBe("");
  expect(f.title).toBe("");
  expect(f.createEpic).toBe(true);
  expect(f.stopAfter).toBeNull();
  expect(f.reviews).toBe(false);
  expect(f.startAfter).toEqual([]);
  expect(f.spec).toBeNull();
  expect(f.source).toBeNull();
});
