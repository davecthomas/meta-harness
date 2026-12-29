import { api, stageLabel, type IssueSource, type Tracker } from "../../../api";
import { failureText } from "../../../action";
import { errorText } from "../../../components/ReadFailed";
import { fresh, useData, useDataEach } from "../../../data";
import type { Conversation } from "../../speech/conversation";
import type { FieldChoice, PageButton, PageField, PageStep, WhyNot } from "../../speech/form";
import { useSpokenForm } from "../../speech/useSpokenForm";
import { listScope, withSetting } from "../../trackers/GoalTrackerFields";
import { AUTONOMY, useOffered } from "../autonomy";
import { overageRoom, useCeiling } from "../budget";
import { checkKeys, finder } from "../issueFinder";
import type { Improve } from "../ImproveGoal";
import { useLabelSuggestions } from "../LabelField";
import { pickOf, pullOf } from "../PullRequestPick";
import type { Similar } from "../SimilarGoals";
import { specOf } from "../SpecField";
import { offers, questionOf, type Card, type Source } from "./sources";
import type { GoalForm } from "./useGoalForm";

// New goal's form for a spoken conversation (speech/form.ts), given while one is on. It draws nothing and holds nothing:
// each value is the form's own, each setter and button runs what the page's own control does, and what a step lacks is
// what its Continue and the Save buttons go by. The names are the create route's (POST /v1/goals), so what a person
// asked for there fills in here. The assignee, the parent issue, Start after and an uploaded file are set by hand.

// The most a description and a title hold, as the planner takes them.
const DESCRIPTION_MAX = 4000;
const TITLE_MAX = 80;

// What the page saves with: null before the last step shows its Save buttons. held, startHeld: why Save and the start
// button cannot be pressed. last: the save a press began, which waits while the page asks about a similar goal.
export interface Saving {
  run: (started: boolean) => Promise<WhyNot>;
  held: string | null;
  startHeld: string | null;
  busy: boolean;
  last: () => Promise<WhyNot>;
}

export function SpokenGoal(props: {
  conversation: Conversation;
  form: GoalForm;
  // The open step, by its number in the address, and the number the last step shows.
  step: number;
  runsAt: number;
  lacks: Record<number, string | null>;
  // The starts this person can pick now, the registered repos, and the trackers the start can use.
  cards: Card[];
  repos: string[];
  needsRepos: boolean;
  trackers: Tracker[];
  // Where the goal's issues are read from, or null while that is not known.
  issueSource: IssueSource | null | undefined;
  parentAsked: boolean;
  asksEpic: boolean;
  // Whether Muxxy is writing the description, or reading what it writes it from.
  writing: boolean;
  onSource: (next: Source) => void;
  onTracker: (next: string) => void;
  onSettings: (next: Record<string, string>) => void;
  onStatement: (next: string) => void;
  onReviews: (on: boolean) => void;
  // Opens More, where some of step 4's fields are.
  onMore: () => void;
  onStep: (next: number) => void;
  onContinue: (step: number) => void;
  improve: Improve;
  similar: Similar;
  startLabel: string;
  save: Saving | null;
}): null {
  const { form, step, lacks, trackers, similar, improve, save } = props;
  const { source, watching, chosen, tracker, trackerSettings, asked, untracked, statement, title, budget } = form;
  const pulled = source === "pull_request";
  const selfHealing = source === "self_healing";
  // The Self-healing system's card sets steps 2 and 3, and its last step shows as step 2.
  const at = (n: number) => (n === 4 ? props.runsAt : n);
  const placed = !!source && !selfHealing;
  // A setting of the tracker's shows where the page shows it: what it requires in step 2, and the rest in step 3 of a
  // goal over issues.
  const settings = placed && !pulled ? asked.filter((s) => s.name !== "parent" && s.name !== "assignee" && (s.required || source === "issues")) : [];
  const current = trackers.find((t) => t.scheme === tracker);

  // The lists the fields' choices come from: the page's own reads, shared through the store.
  const lists = settings.filter((s) => s.kind === "choice").map((s) => ({ name: s.name, ...listScope(current, s.name, trackerSettings, chosen) }));
  const listReads = useDataEach(lists.filter((s) => !s.waiting).map((s) => api.trackerChoiceList(tracker, s.name, s.scope)));
  const labels = useLabelSuggestions(chosen, placed && !pulled && !untracked ? props.issueSource : null);
  const pullsOf = pulled ? chosen[0] : undefined;
  const pulls = useData(pullsOf ? api.repoPulls(pullsOf) : null);
  const { ceiling } = useCeiling();
  const levels = useOffered();

  const overIssues = source === "issues";
  const described = source === "describe";
  const needs = (n: number, empty: boolean) => lacks[n] !== null && empty;
  // A list that is still being read offers nothing yet, and one that cannot be read takes the words as they are said.
  const pick = (choices: FieldChoice[], failed: boolean, reading: boolean): Pick<PageField, "kind" | "choices" | "reading"> =>
    failed ? { kind: "words" } : { kind: "choice", choices, ...(reading ? { reading } : {}) };
  const words = (value: string, name: string): FieldChoice => ({ value, words: [name] });

  const fields: PageField[] = [
    {
      name: "source",
      label: questionOf(1, source),
      step: 1,
      kind: "choice",
      value: source,
      choices: props.cards.map((card) => words(card.value, card.label)),
      needed: needs(1, !source),
      set: (next: Source | null) => (next ? props.onSource(next) : "A goal needs a start. Choose another one in its place."),
    },
  ];

  if (placed) {
    fields.push({
      name: "repos",
      label: pulled ? "Repository" : "Repositories",
      step: 2,
      kind: "repos",
      value: chosen,
      choices: props.repos.map((name) => ({ value: name })),
      needed: props.needsRepos && !chosen.length,
      set: (next: string[] | null) => (pulled && next && next.length > 1 ? "This goal takes one repository." : form.setChosen(next ?? [])),
    });
  }
  if (placed && !pulled && trackers.length) {
    fields.push({
      name: "tracker",
      label: "Issue tracker",
      step: 2,
      kind: "choice",
      value: tracker,
      choices: trackers.map((t) => words(t.scheme, t.title)),
      needed: needs(2, untracked && (overIssues || watching)),
      set: (next: string | null) => {
        if (!next) return "The goal needs an issue tracker. Choose another one in its place.";
        if (next !== tracker) props.onTracker(next);
      },
    });
  }
  for (const setting of settings) {
    const read = listReads[lists.filter((s) => !s.waiting).findIndex((s) => s.name === setting.name)];
    const value = trackerSettings[setting.name] ?? "";
    fields.push({
      name: `tracker_settings.${setting.name}`,
      label: setting.label,
      step: setting.required ? 2 : 3,
      ...(setting.kind === "switch"
        ? { kind: "switch" as const, value: value === "yes" }
        : { ...(setting.kind === "choice" ? pick((read?.data?.choices ?? []).map((c) => words(c.value, c.label)), !read?.data && !!read?.error, !!read && !read.data && !read.error) : { kind: "words" as const }), value }),
      needed: setting.required && !value.trim(),
      set: (next: string | boolean | null) => props.onSettings(withSetting(trackerSettings, setting.name, next === true ? "yes" : next || "")),
    });
  }

  // The goal's label: what a watch and a goal over issues are made of, and for any other under More in step 4.
  if (placed && !pulled && !untracked) {
    const main = overIssues || watching;
    fields.push({
      name: "label",
      label: "Label",
      step: main ? 3 : 4,
      ...pick(labels.options.map((o) => ({ value: o.label })), !!labels.error, labels.loading),
      value: form.label,
      needed: main && needs(3, !form.label.trim()),
      set: (next: string | null) => {
        if (!main) props.onMore();
        form.setLabel(next ?? "");
      },
    });
  }
  if (overIssues) {
    fields.push({
      name: "refs",
      label: "Issues",
      step: 3,
      kind: "issues",
      value: form.refs,
      needed: needs(3, !form.refs.length),
      // Read and checked as a key pasted into Pick issues is: one that another goal holds is not taken.
      set: async (next: string[] | null) => {
        if (!next?.length) return form.setRefs([]);
        try {
          const { taken, why } = checkKeys((await finder.find(next, chosen, props.issueSource ?? undefined)).found);
          if (taken.length) form.setRefs(taken.map(({ issue }) => issue.ref));
          return why.length ? `${why.join(". ")}.` : null;
        } catch (err) {
          return `The issues could not be read: ${errorText(err)}`;
        }
      },
    });
  }
  if (source === "spec") {
    const { spec } = form;
    const ref = spec && "ref" in spec ? spec.ref : "";
    const useIssue = (next: string) => {
      if (props.parentAsked) form.setParent(next);
      form.setSpec(next ? { ref: next, source: "issue" } : null);
    };
    fields.push({
      name: "spec.path",
      label: "Document, a file in the repository",
      step: 3,
      kind: "spec",
      value: spec && "name" in spec ? spec.name : "",
      ...(chosen[0] ? { repo: chosen[0] } : {}),
      needed: needs(3, !spec),
      set: async (next: string | null) => {
        if (!next) return form.setSpec(null);
        if (!chosen[0]) return "Choose the goal's repository first.";
        try {
          const file = await fresh(api.specFileText(chosen[0], next));
          if (ref) useIssue("");
          form.setSpec(specOf(chosen[0], file));
          return null;
        } catch (err) {
          return `${next} could not be read: ${errorText(err)}`;
        }
      },
    });
    if (!untracked) {
      fields.push({
        name: "spec.ref",
        label: "Document, an epic or issue",
        step: 3,
        kind: "issues",
        value: ref ? [ref] : [],
        needed: needs(3, !spec),
        set: (next: string[] | null) => (next && next.length > 1 ? "The goal is planned from one issue." : useIssue(next?.[0] ?? "")),
      });
    }
  }
  if (pulled) {
    const open = (pulls.data?.pulls ?? []).filter((pull) => pull.offered);
    fields.push({
      name: "pull_request",
      label: "Pull request",
      step: 3,
      ...pick(open.map((pull) => ({ value: pull.url, words: [`#${pull.number} ${pull.title}`, `#${pull.number}`, String(pull.number), pull.title] })), !pulls.data && !!pulls.error, !!pullsOf && !pulls.data && !pulls.error),
      value: form.pull?.url ?? null,
      needed: needs(3, !form.pull),
      set: (next: string | null) => {
        const pull = open.find((one) => one.url === next);
        const typed = next && !pull ? pullOf(next) : null;
        if (next && !pull && !typed) return "That is not a pull request's address.";
        return form.setPull(pull && pullsOf ? pickOf(pullsOf, pull) : typed);
      },
    });
  }

  // The description: a described goal's answer to step 3, what to check for a pull request, and otherwise Muxxy's
  // own words in step 4.
  const describedAt = described || pulled ? 3 : overIssues || source === "spec" ? 4 : 0;
  if (describedAt) {
    fields.push({
      name: "statement",
      label: pulled ? "What to check or fix" : "Description",
      step: describedAt,
      kind: "words",
      value: statement,
      written: !form.statementOwn,
      longest: DESCRIPTION_MAX,
      needed: !pulled && !props.writing && needs(describedAt, !statement.trim()),
      // Improve with AI is on the same step.
      stays: described,
      set: (next: string | null) => props.onStatement(next ?? ""),
    });
  }
  if (placed && form.stopChoices.length > 1) {
    fields.push({
      name: "stops_after",
      label: "Stop after",
      step: 3,
      kind: "choice",
      value: form.stopsAfter,
      choices: form.stopChoices.map((stage) => words(stage, stageLabel(stage, form.stageLabels))),
      set: (next) => (next ? form.chooseStop(next) : form.setStopAfter(null)),
    });
  }
  if (props.asksEpic) {
    fields.push({ name: "create_epic", label: "Create an epic for this goal", step: 3, kind: "switch", value: form.createEpic, set: (on: boolean | null) => form.setCreateEpic(!!on) });
  }

  if (source) {
    if (!watching && !pulled) {
      fields.push({
        name: "title",
        label: "Title",
        step: at(4),
        kind: "words",
        value: title,
        written: !form.titleOwn,
        longest: TITLE_MAX,
        set: (next: string | null) => {
          form.setTitle(next ?? "");
          form.setTitleOwn(Boolean(next));
        },
      });
    }
    fields.push(
      {
        name: "autonomy",
        label: "How much Muxxy does without asking",
        step: at(4),
        kind: "choice",
        value: form.autonomy,
        choices: levels.map((level) => words(level, AUTONOMY[level].label)),
        set: (next) => (next ? form.setAutonomy(next) : "A goal needs a level. Choose another one in its place."),
      },
      {
        name: "max_usd",
        label: watching ? "Budget per month" : "Budget",
        step: at(4),
        kind: "amount",
        value: budget === "" ? null : Number(budget),
        least: 0,
        ...(ceiling !== null ? { most: ceiling } : {}),
        needed: watching && needs(4, budget === ""),
        set: (next: number | null) => {
          if (offers(source, "more")) props.onMore();
          form.setBudget(next ?? "");
        },
      },
    );
  }
  if (offers(source, "more")) {
    const more = (set: () => void) => {
      props.onMore();
      set();
    };
    fields.push(
      { name: "adversarial_review", label: "Adversarial plan review", step: 4, kind: "switch", value: form.reviews, set: (on: boolean | null) => more(() => props.onReviews(!!on)) },
      { name: "priority", label: "Priority", step: 4, kind: "number", value: Number(form.priority) || 0, set: (next: number | null) => more(() => form.setPriority(next ?? 0)) },
      { name: "max_parallel", label: "Parallel tasks", step: 4, kind: "number", value: form.parallel === "" ? null : Number(form.parallel), least: 1, set: (next: number | null) => more(() => form.setParallel(next ?? "")) },
    );
    if (budget !== "") {
      fields.push({
        name: "budget_overage_percent",
        label: "Allowed overage",
        step: 4,
        kind: "number",
        value: form.overage === "" ? null : Number(form.overage),
        least: 0,
        ...(ceiling !== null ? { most: overageRoom(budget, ceiling) } : {}),
        set: (next: number | null) => more(() => form.setOverage(next)),
      });
    }
  }

  const answers: Record<number, string> = { 1: props.cards.find((card) => card.value === source)?.label ?? "", 2: form.whereAnswer, 3: form.madeAnswer, 4: form.runsAnswer };
  const steps: PageStep[] = (source ? (selfHealing ? [1, 4] : [1, 2, 3, 4]) : [1]).map((n) => ({ step: at(n), question: questionOf(n, source), answer: answers[n], lacks: lacks[n] }));

  const goesOn = step === 2 || (step === 3 && placed);
  const buttons: PageButton[] = [];
  if (goesOn) buttons.push({ label: "Continue", why: lacks[step], press: () => props.onContinue(step) });
  if (step > 1) buttons.push({ label: "Back", why: null, press: () => props.onStep(selfHealing ? 1 : step - 1) });
  if (describedAt === step && !pulled) {
    buttons.push({
      label: "Improve with AI",
      why: !statement.trim() ? "Write a description first." : improve.improving.busy ? "AI is improving it now." : null,
      press: async () => {
        const failed = await improve.ask();
        return failed && failureText(failed);
      },
    });
  }
  // While the page asks about a similar goal, its answers are what can be pressed.
  if (similar.asks) {
    for (const { label, press, goesOn: saves } of similar.answers) {
      buttons.push({
        label,
        why: null,
        answers: true,
        press: () => {
          press();
          return saves && save ? save.last() : null;
        },
      });
    }
  } else if (save) {
    const saver = (label: string, started: boolean, held: string | null) =>
      buttons.push({
        label,
        why: save.busy ? "Muxxy is saving the goal now." : held,
        asks: true,
        press: () => {
          // A save that waits for the page's question is answered by the question.
          const asks = similar.asksFirst();
          const saved = save.run(started);
          return asks ? null : saved;
        },
      });
    if (!watching) saver("Save", false, save.held);
    saver(props.startLabel, true, save.startHeld);
  }

  useSpokenForm(props.conversation, {
    name: "New goal",
    page: "/goals/new",
    about: title.trim() || statement.trim().slice(0, TITLE_MAX),
    step: at(step),
    steps,
    fields,
    buttons,
    next: goesOn && !lacks[step] ? () => props.onContinue(step) : null,
    nextLabel: "Continue",
    busy: props.writing,
    asks: similar.asks,
    questions: improve.done?.questions ?? [],
  });
  return null;
}
