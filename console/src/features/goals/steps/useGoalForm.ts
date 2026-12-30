// Created by the meta-harness in run t-0390fb18f7ff:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useMemo, useState } from "react";
import { api, type Goal, type LabelIssue, type Stage, type Tracker, STAGES, stageLabel } from "../../../api";
import { useData } from "../../../data";
import { type Autonomy, AUTONOMY } from "../autonomy";
import { type GoalSpec } from "../SpecField";
import { specName } from "../SpecDraft";
import { pullOf, type PullPick } from "../PullRequestPick";
import { moneyShort } from "../../../display";
import { withSetting } from "../../trackers/GoalTrackerFields";
import { isSource, offers, type Source } from "./sources";

export type LabeledIssue = LabelIssue & { repo: string };
type Amount = string | number;

// Every value the New goal form holds, as it starts.
export interface Values {
  source: Source | null;
  chosen: string[];
  tracker: string;
  trackerSettings: Record<string, string>;
  label: string;
  refs: string[];
  // Issues the goal holds that the Change goal page takes out of it.
  drop: string[];
  // What should change, as a note for the planner. Only the Change goal page asks for it.
  text: string;
  title: string;
  titleOwn: boolean;
  statement: string;
  statementOwn: boolean;
  spec: GoalSpec | null;
  // A pull request goal's pull request (PullRequestPick).
  pull: PullPick | null;
  createEpic: boolean;
  // The stage the person picked under Stop after. Null: none picked, so the goal stops after its type's last stage.
  stopAfter: Stage | null;
  autonomy: Autonomy;
  budget: Amount;
  // The allowed overage, in percent. "": none of its own, so the form takes Default overage for a new goal.
  overage: Amount;
  priority: Amount;
  parallel: Amount;
  reviews: boolean;
  startAfter: string[];
  startNames: Record<string, string>;
}

const EMPTY: Values = {
  source: null,
  chosen: [],
  tracker: "",
  trackerSettings: {},
  label: "",
  refs: [],
  drop: [],
  text: "",
  title: "",
  titleOwn: false,
  statement: "",
  statementOwn: false,
  spec: null,
  pull: null,
  createEpic: true,
  stopAfter: null,
  autonomy: "standard",
  budget: "",
  overage: "",
  priority: 0,
  parallel: "",
  reviews: false,
  startAfter: [],
  startNames: {},
};

// What a goal was created from, as the form's source. The goal row does not say outright: a watch, a spec and a
// prompt each leave their mark, and anything else was made of issues. A watch only a sysadmin sees is the
// Self-healing system: only its card makes a sysadmin goal that watches (planner/self_healing.py).
function sourceOf(goal: Goal): Source {
  // The planner's own word for the type. A planner older than it sends none, and the fields say.
  if (isSource(goal.type)) return goal.type;
  if (goal.pull_request) return "pull_request";
  if (goal.watch) return goal.audience === "sysadmin" ? "self_healing" : "watch";
  if (goal.spec) return "spec";
  if (goal.source?.includes("prompt") || (!goal.source?.length && !goal.label)) return "describe";
  return "issues";
}

// The form's values for a goal row. The row holds no picked issue refs, and a spec's name but not its text, so
// refs start empty and the spec keeps its name.
export function valuesOf(goal: Goal): Values {
  return {
    source: sourceOf(goal),
    chosen: [...goal.repos],
    tracker: goal.tracker ?? "",
    trackerSettings: { ...(goal.tracker_settings ?? {}) },
    label: goal.label ?? "",
    refs: [],
    drop: [],
    text: "",
    title: goal.title ?? "",
    titleOwn: Boolean(goal.title),
    statement: goal.statement,
    statementOwn: Boolean(goal.statement.trim()),
    spec: goal.spec ? { name: goal.spec.name, text: "" } : null,
    pull: goal.pull_request ? pullOf(goal.pull_request, goal.title ?? "") : null,
    createEpic: goal.create_epic ?? true,
    stopAfter: STAGES.includes(goal.stop as Stage) ? (goal.stop as Stage) : null,
    autonomy: goal.autonomy ?? "standard",
    budget: goal.max_usd ? Number(goal.max_usd) : "",
    overage: goal.budget_overage_percent ?? "",
    priority: goal.priority ?? 0,
    parallel: goal.max_parallel ?? "",
    reviews: Boolean(goal.adversarial_review),
    startAfter: [...(goal.start_after ?? [])],
    startNames: Object.fromEntries((goal.waits_for ?? []).map((w) => [w.id, w.title])),
  };
}

// Every value the New goal form holds, with the answer lines of steps 2 to 4: step 1 names its start from the cards it
// reads (SourceStep). `initial` is a goal the form starts from.
// `options.source` makes the page own the source (New goal keeps it in the address); `options.trackers` are the
// configured trackers, which the answer lines name.
export function useGoalForm(initial?: Goal, options: { source?: Source | null; trackers?: Tracker[] } = {}) {
  const start = useMemo(() => (initial ? valuesOf(initial) : EMPTY), []); // eslint-disable-line react-hooks/exhaustive-deps
  const [heldSource, setSource] = useState<Source | null>(start.source);
  const source = options.source !== undefined ? options.source : heldSource;
  const [chosen, setChosen] = useState<string[]>(start.chosen);
  const [tracker, setTracker] = useState(start.tracker);
  const [trackerSettings, setTrackerSettings] = useState<Record<string, string>>(start.trackerSettings);
  const [label, setLabel] = useState(start.label);
  const [refs, setRefs] = useState<string[]>(start.refs);
  const [drop, setDrop] = useState<string[]>(start.drop);
  const [text, setText] = useState(start.text);
  const [title, setTitle] = useState(start.title);
  // Whether the operator wrote the title: one they wrote is never written over.
  const [titleOwn, setTitleOwn] = useState(start.titleOwn);
  const [statement, setStatement] = useState(start.statement);
  // Whether the operator wrote or changed the description: a drafted one is written again as its issues change.
  const [statementOwn, setStatementOwn] = useState(start.statementOwn);
  const [spec, setSpec] = useState<GoalSpec | null>(start.spec);
  const [pull, setPull] = useState<PullPick | null>(start.pull);
  const [createEpic, setCreateEpic] = useState(start.createEpic);
  const [stopAfter, setStopAfter] = useState<Stage | null>(start.stopAfter);
  const [autonomy, setAutonomy] = useState<Autonomy>(start.autonomy);
  const [budget, setBudget] = useState<Amount>(start.budget);
  // The allowed overage the person or the goal set; null: none yet.
  const [ownOverage, setOverage] = useState<Amount | null>(start.overage === "" ? null : start.overage);
  // Default overage for a new goal, on Advanced, as GET /v1/me/defaults serves it.
  const servedOverage = useData(api.settingDefaults()).data?.default_overage_percent;
  // The allowed overage the form shows and sends: its own, else the served default. "" while that is not read, and
  // then New goal sends none, so the planner gives the goal the default.
  const overage: Amount = ownOverage ?? servedOverage ?? "";
  // What an emptied overage goes back to: the served default, or null while it is not read.
  const overageDefault = servedOverage ?? null;
  const [priority, setPriority] = useState<Amount>(start.priority);
  const [parallel, setParallel] = useState<Amount>(start.parallel);
  const [reviews, setReviews] = useState(start.reviews);
  const [startAfter, setStartAfter] = useState<string[]>(start.startAfter);
  const [startNames, setStartNames] = useState<Record<string, string>>(start.startNames);
  // The open issues the goal's label takes, in its repos.
  const [labeled, setLabeled] = useState<LabeledIssue[] | null>(null);

  const trackers = options.trackers ?? [];
  // The Self-healing system is a watch whose card set the label, the place and the title.
  const watching = source === "watch" || source === "self_healing";
  const current = trackers.find((t) => t.scheme === tracker);
  // What the tracker asks of a goal besides its repos, such as the Jira project its issues are in.
  const asked = current?.goal_settings ?? [];
  // No tracker: the goal has no issues to take in, so its tasks are planned and kept in Muxxy.
  const untracked = !!current?.built_in;
  const trackerTitle = current?.title ?? "the tracker";
  // The goal's type as the planner serves it (GET /v1/goals/types): its stages, and the ones it may stop after.
  const types = useData(api.goalTypes());
  const kind = types.data?.types?.find((type) => type.name === source);
  // Why the list of goal types could not be read, while it never was: Stop after says so above its choices.
  const typesFailed = !types.data && types.error ? { error: types.error, more: types.more } : null;
  // The type's stages in order, or while the list is not read every stage the type could have: comment and merge only
  // for a pull request goal, the one type that only reviews or merges by its stop (planner/goal_types.py).
  const fallback: readonly Stage[] = source === "pull_request" ? ["comment", "build", "merge"] : STAGES.filter((stage) => stage !== "comment" && stage !== "merge");
  const stages: readonly Stage[] = kind?.stages ?? fallback;
  // Stop after offers the stages the type may stop after, and shows only when it offers more than one. While the
  // list cannot be read it offers every stage, and the planner refuses one the type lacks. A watching goal plans
  // each issue as it comes, so it is offered none then. Until the first read ends it offers none.
  const stopChoices = kind ? STAGES.filter((stage) => kind.may_stop_after.includes(stage)) : typesFailed && source && !watching ? fallback : [];
  // Each stage's name as the type says it: a pull request goal's build is Review, comment, and fix (stageLabel).
  const stageLabels = kind?.labels ?? null;
  // Whether the type merges by its stop, not by its autonomy: it has a merge stage (goal_types.merges_by_stop).
  const mergesByStop = stages.includes("merge");
  // Whether the goal's document is reviewed before it is planned: its type's first stage is review. While the list
  // is not read, a goal from a document is.
  const reviewsFirst = kind ? kind.stages[0] === "review" : source === "spec";
  // What the goal is sent and the page says: only what this start shows. The stop picked while the type offers it,
  // else the type's last stage. Null while Stop after does not show, so the goal stops after its type's last stage.
  // The stop a new goal starts on: the type's own default, else its last stage (a pull request goal starts on build).
  const lastStage = kind?.default_stop ?? (source === "pull_request" ? "build" : stages[stages.length - 1]);
  const stopsAfter: Stage | null = stopChoices.length < 2 ? null : stopAfter && stopChoices.includes(stopAfter) ? stopAfter : lastStage;
  // The stage the Stop after slider shows: the one sent, else the only stop a type offers.
  const stopShown: Stage | null = stopsAfter ?? stopChoices[0] ?? null;
  const plansOnly = stopsAfter === "plan";
  // Whether the goal stops before it is planned: after its document's review, or once its fix lands. Only a goal
  // whose document is reviewed first has a stage before its plan, even while the list is not read and Stop after
  // offers every stage.
  const stopsBeforePlan = reviewsFirst && stopsAfter !== null && stages.includes("plan") && stages.indexOf(stopsAfter) < stages.indexOf("plan");
  const reviewing = offers(source, "more") && reviews;
  const viaLabel = useMemo(() => (labeled ?? []).filter((i) => !i.held_by).map((i) => i.ref), [labeled]);
  const takesAssigned = asked.some((s) => s.name === "assigned" && s.kind === "switch") && trackerSettings.assigned === "yes";

  const whereAnswer = source === "pull_request" ? chosen.join(", ") : `${chosen.length ? chosen.join(", ") : "Muxxy picks the repos"}${untracked ? " · no issue tracker" : ` · ${trackerTitle}`}${asked.filter((s) => s.required).map((s) => (trackerSettings[s.name] ? ` ${trackerSettings[s.name]}` : "")).join("")}`;
  const madeAnswer = watching
    ? `label ${label.trim()}`
    : source === "issues"
      ? [label.trim() && `label ${label.trim()}${labeled ? ` (${viaLabel.length} open)` : ""}`, refs.length && `${refs.length} picked`, takesAssigned && "assigned to Muxxy"].filter(Boolean).join(" · ")
      : source === "spec"
        ? spec ? specName(spec) : ""
        : source === "pull_request"
          ? pull ? `#${pull.number} ${pull.title}`.trim() : ""
          : statement.trim().slice(0, 90);
  const stopNamed = stopsAfter && stopsAfter !== lastStage ? `Stop after ${stageLabel(stopsAfter, stageLabels)}` : "";
  const madeLine = stopNamed && source !== "self_healing" ? [madeAnswer, stopNamed].filter(Boolean).join(" · ") : madeAnswer;
  const runsAnswer = `${stopNamed && source === "self_healing" ? `${stopNamed} · ` : ""}${AUTONOMY[autonomy].label}${reviewing ? " · adversarial plan review" : ""} · ${budget === "" ? "no budget" : `budget ${moneyShort(budget)}${watching ? " per month" : ""}`}`;

  // Picks where the goal stops. A goal that stops before its plan makes no work items, so it starts with no epic.
  // Moving the stop back to the plan or the build offers the epic again.
  function chooseStop(next: Stage): void {
    setStopAfter(next);
    const before = (stage: Stage | null) => stage !== null && stages.indexOf(stage) < stages.indexOf("plan");
    if (stages.includes("plan") && before(next) !== before(stopShown)) setCreateEpic(!before(next));
  }

  // The issue the goal's tasks go under, "" for none.
  function setParent(ref: string): void {
    setTrackerSettings(withSetting(trackerSettings, "parent", ref));
  }

  // Fills every value from a goal row.
  function fromGoal(goal: Goal): void {
    const v = valuesOf(goal);
    setSource(v.source);
    setChosen(v.chosen);
    setTracker(v.tracker);
    setTrackerSettings(v.trackerSettings);
    setLabel(v.label);
    setRefs(v.refs);
    setDrop(v.drop);
    setText(v.text);
    setTitle(v.title);
    setTitleOwn(v.titleOwn);
    setStatement(v.statement);
    setStatementOwn(v.statementOwn);
    setSpec(v.spec);
    setPull(v.pull);
    setCreateEpic(v.createEpic);
    setStopAfter(v.stopAfter);
    setAutonomy(v.autonomy);
    setBudget(v.budget);
    setOverage(v.overage === "" ? null : v.overage);
    setPriority(v.priority);
    setParallel(v.parallel);
    setReviews(v.reviews);
    setStartAfter(v.startAfter);
    setStartNames(v.startNames);
  }

  // The follow-on goal's fill-in from the goal it follows: its repos, tracker and settings, budget, allowed overage,
  // parallel tasks, priority and autonomy. The description starts with its name and merged pull requests; the
  // person writes the rest.
  function followOn(earlier: Goal, merged: string[]): void {
    const name = earlier.title || earlier.statement.slice(0, 80);
    setChosen(earlier.repos);
    if (earlier.tracker) setTracker(earlier.tracker);
    if (earlier.tracker_settings) setTrackerSettings({ ...earlier.tracker_settings });
    if (earlier.max_usd) setBudget(Number(earlier.max_usd));
    if (earlier.budget_overage_percent !== undefined) setOverage(earlier.budget_overage_percent);
    if (earlier.max_parallel != null) setParallel(earlier.max_parallel);
    setPriority(earlier.priority ?? 0);
    if (earlier.autonomy) setAutonomy(earlier.autonomy);
    setStatement(`Follow on from ${name}${merged.length ? ` (${merged.join(", ")})` : ""}: `);
    setStatementOwn(true);
  }

  return {
    source, setSource, chosen, setChosen, tracker, setTracker, trackerSettings, setTrackerSettings, label, setLabel,
    refs, setRefs, drop, setDrop, text, setText, title, setTitle, titleOwn, setTitleOwn, statement, setStatement, statementOwn, setStatementOwn,
    spec, setSpec, pull, setPull, createEpic, setCreateEpic, stopAfter, setStopAfter, autonomy, setAutonomy, budget, setBudget,
    overage, setOverage, overageDefault, priority, setPriority, parallel, setParallel, reviews, setReviews, startAfter, setStartAfter,
    startNames, setStartNames, labeled, setLabeled,
    watching, asked, untracked, trackerTitle, typesFailed, stages, stopChoices, stageLabels, mergesByStop, stopsAfter, stopShown, plansOnly, stopsBeforePlan, reviewsFirst, reviewing, viaLabel, takesAssigned,
    whereAnswer, madeAnswer: madeLine, runsAnswer, fromGoal, followOn, chooseStop, setParent,
  };
}

// What useGoalForm gives: every value the form holds, and the answer lines of steps 2 to 4.
export type GoalForm = ReturnType<typeof useGoalForm>;
