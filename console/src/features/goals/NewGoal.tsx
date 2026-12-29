import { SourceStep } from "./steps/SourceStep";
import { WhereStep } from "./steps/WhereStep";
import { MadeOfStep } from "./steps/MadeOfStep";
import { RunsStep } from "./steps/RunsStep";
import { LabelIssues } from "./steps/LabelIssues";
import { useGoalForm } from "./steps/useGoalForm";
import { SelfHealingSet } from "./steps/SelfHealingSet";
import { SpokenGoal } from "./steps/SpokenGoal";
import { blocked, cardsFor, cardsOf, isSource, offers, type Source } from "./steps/sources";
import { adminApi } from "../admin/api";
import { speaking } from "../speech/SpeakButton";
import type { Conversation } from "../speech/conversation";
import type { WhyNot } from "../speech/form";
import { talk } from "../speech/talk";
import { useTalking } from "../speech/useSpokenForm";
import { usePageTitle } from "../../components/ui";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import {
  Anchor,
  ActionIcon,
  Alert,
  Button,
  Group,
  Loader,
  Stack,
  Text,
  Textarea,
  TextInput,
  Title,
  VisuallyHidden,
} from "@mantine/core";
import {
  IconDeviceFloppy,
  IconPencil,
  IconPlayerPlay,
} from "@tabler/icons-react";
import { errorText } from "../../components/ReadFailed";
import { IssuesPicker } from "./IssuesPicker";
import { useUnsavedChanges } from "../../components/UnsavedChanges";
import { api, type IssueSource, type Tracker, type UserSettings } from "../../api";
import { NeedButton, type Need } from "./needActions";
import { startsWhen } from "./goalsToWaitFor";
import { aiWriting } from "../../components/AiWriting";
import { useSimilarGoals } from "./SimilarGoals";
import { ImproveGoal, useImprove } from "./ImproveGoal";
import { useSpecDraft } from "./SpecDraft";
import { ConnectButton } from "../github/GitHubConnect";
import { AUTONOMY, approvesItself, mergesItself } from "./autonomy";
import { sayEach } from "./sayEach";
import { DescriptionIssues, useDescriptionKeys, type TakenKeys } from "./DescriptionKeys";
import { keysInText, withoutKeys } from "./findIssues";
import { fresh, useData, useDataEach, useFirst } from "../../data";
import { useLatestAction } from "./useLatestAction";
import { useSent } from "./useSent";
import { failureText, useAction, type Run } from "../../action";
import { CeilingRefused } from "./budget";
import { Failed } from "../../components/Failed";
import { moneyShort } from "../../display";
import { useAccess } from "../../access";

// A new goal, one decision at a time (docs/technical-design.md): where the work comes from, where it
// is, what the goal is made of, and how it runs. Each panel opens once the one before is answered, and folds to
// its answer with a pencil to change it. The title is never asked for: it is written from what the goal is, and
// shown as the page's title, with a pencil. While a spoken conversation is on, Muxxy can fill the form in too
// (steps/SpokenGoal.tsx).

// New goal locks no field.
const NONE_LOCKED: ReadonlySet<string> = new Set();
const SAVE_CANNOT_WAIT = "Save does not start the goal, so it cannot wait. Press Save and start to wait, or clear Start after.";
// How long the chosen issues stand before the description is written from them.
const DRAFT_PAUSE_MS = 400;

export { LabelIssues };

// conversation: the console's one, unless a test holds another.
export function NewGoal({ conversation = talk }: { conversation?: Conversation }) {
  usePageTitle("New goal");
  const navigate = useNavigate();
  // Which panel is open, and the source chosen, live in the address: Back steps back one panel.
  const [params, setParams] = useSearchParams();
  const step = Math.min(4, Math.max(1, Number(params.get("step")) || 1));
  // Only one who changes the goals Muxxy runs on itself (a sysadmin) sees a sysadmin's card, such as the Self-healing
  // system's, so for anyone else an address that names it names no start. The cards are step 1's, from the list of
  // goal types.
  const startsSystemGoals = useAccess().changes("system_goal");
  const types = useData(api.goalTypes());
  const offered = cardsFor(cardsOf(types.data?.types), startsSystemGoals);
  const from = params.get("from");
  const source = isSource(from) && offered.some((card) => card.value === from) ? from : null;
  function go(next: number, from: Source | null = source) {
    const kept = new URLSearchParams(params);
    kept.set("step", String(next));
    if (from) kept.set("from", from);
    setParams(kept);
  }
  // The furthest panel answered: a panel before it shows its answer, one after it is not reached yet.
  // An address that names the source and the second panel (from new user setup) has answered the first.
  const [reached, setReached] = useState(source && params.get("follow") ? 3 : source && step === 2 ? 2 : 1);

  // A watching goal leaves Repositories empty unless the person limits it, so no saved choice fills it.
  const watchingNow = useRef(false);
  // The registered repos, read through the store. Whether they have been read: only then does "none" mean there
  // are none.
  const registered = useData(api.goalRepos());
  const repos = useMemo(() => (registered.data ?? []).map((x) => x.name), [registered.data]);
  const reposRead = registered.data !== null;
  const listed = useData(api.trackers());
  const trackers = useMemo<Tracker[]>(() => (listed.data?.trackers ?? []).filter((t) => t.configured), [listed.data]);
  // Every value the form holds, and each step's answer line.
  const form = useGoalForm(undefined, { source, trackers });
  // A watch, the Self-healing system's included.
  const { watching } = form;
  watchingNow.current = watching;
  // The Self-healing system card sets what steps 2 and 3 ask, so its page asks only how the goal runs, as step 2.
  // Its goal starts only while no open goal watches System health's label: the card links to that one instead.
  const selfHealing = source === "self_healing";
  const healing = useData(startsSystemGoals ? adminApi.selfHealing() : null);
  const running = healing.data?.goal ?? null;
  const canHeal = selfHealing && healing.data !== null && !running;
  const runsAt = selfHealing ? 2 : 4;
  useEffect(() => {
    if (selfHealing) setReached((now) => Math.max(now, 4));
  }, [selfHealing]);
  const { chosen, setChosen, title, setTitle, titleOwn, setTitleOwn, statement, setStatement, statementOwn, setStatementOwn, refs, setRefs, label, setLabel, tracker, setTracker, trackerSettings, setTrackerSettings, spec, setSpec, createEpic, autonomy, setAutonomy, budget, setBudget, overage, priority, parallel, reviews, setReviews, startAfter, startNames, labeled, setLabeled } = form;
  const { asked, untracked, trackerTitle, plansOnly, stopsAfter, stopsBeforePlan, reviewsFirst, viaLabel, takesAssigned, madeAnswer } = form;
  const [editingTitle, setEditingTitle] = useState(false);
  const [draftError, setDraftError] = useState<string | null>(null);
  // Counts up to write the description again for the same issues.
  const [again, setAgain] = useState(0);
  const [picking, setPicking] = useState(false);
  // Until the trackers are read, what the goal's tracker asks of it is not known, so no issues are read for it.
  const trackersRead = listed.data !== null || listed.error !== null;
  // What the tracker asks of a goal besides its repos, such as the Jira project its issues are in.
  useFirst(listed.data, (found) => {
    setTracker((now) => now || found.default);
    // A goal starts with what its tracker's setup says a new one does: Jira's default project.
    const defaults = found.trackers.find((t) => t.scheme === found.default)?.goal_defaults ?? {};
    setTrackerSettings((now) => (Object.keys(now).length ? now : { ...defaults }));
  });
  // Another tracker's issues, or another project's, are other issues: the picked ones start again.
  function chooseTracker(next: string) {
    setTracker(next);
    setTrackerSettings({ ...(trackers.find((t) => t.scheme === next)?.goal_defaults ?? {}) });
    setRefs([]);
    // An issue of the tracker left behind is no longer the specification.
    setSpec((now) => (now && "ref" in now ? null : now));
  }
  // The settings that say where the issues are.
  const places = asked.filter((s) => s.kind !== "switch" && s.name !== "assignee" && s.name !== "parent");
  // The assignee is picked from the project's or the repos' people: another place's list starts it again.
  const chosenRepos = chosen.join(",");
  useEffect(() => {
    setTrackerSettings(({ assignee: _old, ...rest }) => rest);
  }, [chosenRepos]);
  function chooseSettings(next: Record<string, string>) {
    const moved = places.some((s) => (next[s.name] ?? "") !== (trackerSettings[s.name] ?? ""));
    const { assignee: _old, ...rest } = next;
    setTrackerSettings(moved ? rest : next);
    // A switch changes which issues come in by themselves, and the assignee who gets them. Neither changes
    // where the issues are, so the picked ones stay.
    if (moved) setRefs([]);
  }
  // No tracker: the goal has no issues to take in, so its tasks are planned and kept in Muxxy.
  const realTrackers = trackers.filter((t) => !t.built_in);
  const missing = asked.filter((s) => s.required && !(trackerSettings[s.name] ?? "").trim());
  const issueSource = useMemo<IssueSource | undefined>(() => (tracker ? { tracker, settings: trackerSettings } : undefined), [tracker, trackerSettings]);
  const readable = trackersRead && missing.length === 0;

  // Whether a second model reviews the goal's plan before it is approved. Starts from the last choice saved.
  const reviewTouched = useRef(false);
  // The operator's settings as read, to keep the autonomy chosen here as the next goal's start.
  const saved = useRef<UserSettings | null>(null);
  // The goals this one waits for (Start after), by id and by name for what the page says of them.
  // Only a start that shows Start after waits.
  const waits = offers(source, "start_after") && startAfter.length > 0;
  // The settings most goals leave as they are, folded away until asked for.
  const [more, setMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The form as it was when a save failed: once it changes, that error no longer applies.
  const [failedFor, setFailedFor] = useState<string | null>(null);
  // Whether the press starts the goal: Save and start (true) or Save (false). Each press names its button to the
  // save's action (saver, below), so only the button pressed shows it is busy.
  const start = useRef(true);

  // The goal this one follows on from: its repos and settings fill the form, and the statement starts with its
  // title and merged pull requests. The person writes the rest.
  const follow = params.get("follow") ?? "";
  const earlierRead = useData(follow ? api.goal(follow) : null);
  // The pull requests it merged come from its issues; a goal whose issues cannot be read has none to name.
  const earlierIssues = useData(follow ? api.goalIssuesChecked(follow) : null);
  const earlierAnswer = earlierRead.data && (earlierIssues.data || earlierIssues.error) ? { earlier: earlierRead.data, issues: earlierIssues.data?.issues ?? [] } : null;
  useEffect(() => {
    if (earlierRead.error) setError(earlierRead.error);
  }, [earlierRead.error]);
  useFirst(
    earlierAnswer,
    ({ earlier, issues }) => {
      const merged = [...new Set(issues.filter((i) => i.pr_state === "merged" && i.pr_url).map((i) => i.pr_url as string))];
      form.followOn(earlier, merged);
    },
    follow,
  );

  useEffect(() => {
    if (registered.error) setError(registered.error);
  }, [registered.error]);
  // A single registered repo is the only choice there is, so it starts chosen.
  useFirst(registered.data, (r) => {
    if (r.length === 1) setChosen((now) => (now.length || watchingNow.current ? now : [r[0].name]));
  });
  // The form starts from the user's planner defaults, filling only what they haven't touched yet.
  const mySettings = useData(api.settings());
  useEffect(() => {
    if (mySettings.data) saved.current = mySettings.data;
  }, [mySettings.data]);
  useFirst(mySettings.data, (s) => {
    setChosen((now) => (now.length || watchingNow.current ? now : s.planner.repos));
    setBudget((now) => (now === "" && s.planner.max_usd ? Number(s.planner.max_usd) : now));
    // What was chosen last time is where this goal starts.
    const last = s.planner.autonomy ?? (s.planner.auto_merge ? "full" : "standard");
    setAutonomy((now) => (now === "standard" && !follow ? last : now));
    if (!reviewTouched.current) setReviews(s.planner.plan_review ?? false);
  });

  // The open issues the goal's label takes, in its repos, so the form shows what the goal will run.
  // Which issues are chosen: what the description is written from. Who they are assigned to is no part of it.
  const selection = JSON.stringify([label.trim(), label.trim() ? [] : refs, chosen, tracker, places.map((s) => trackerSettings[s.name] ?? "")]);
  // The choice that labeled was read for: while a label is typed or changed, labeled can be another label's.
  const [labeledFor, setLabeledFor] = useState("");
  // The choice once it has stood for 300 ms, so a label being typed is not read at each letter.
  const [settled, setSettled] = useState<{ name: string; repos: string[]; source?: IssueSource; selection: string } | null>(null);
  useEffect(() => {
    const name = label.trim();
    if (!name || !chosen.length || !readable) {
      setSettled(null);
      setLabeled(null);
      return;
    }
    const wait = setTimeout(() => setSettled({ name, repos: chosen, source: issueSource, selection }), 300);
    return () => clearTimeout(wait);
  }, [label, chosen, issueSource, readable, selection]);
  // Each repo's issues with the label, read through the store: a new issue with it shows as it is labeled.
  const labelReads = useDataEach(settled ? settled.repos.map((repo) => api.labelIssues(repo, settled.name, settled.source)) : []);
  // Until every repo has answered, the form shows what the choice before it brought in.
  const answered = useMemo(() => {
    if (!settled || !labelReads.every((read) => read.data !== null || read.error !== null)) return null;
    const found = labelReads.every((read) => read.data) ? labelReads.flatMap((read, i) => read.data!.map((issue) => ({ ...issue, repo: settled.repos[i] }))) : null;
    return { found, selection: settled.selection };
  }, [settled, labelReads]);
  useEffect(() => {
    if (!answered) return;
    setLabeled(answered.found);
    setLabeledFor(answered.selection);
  }, [answered]);

  // The issue the goal names as its parent, where its tracker has parents: its description can be the spec.
  const parentAsked = asked.some((s) => s.name === "parent");
  const parent = parentAsked ? (trackerSettings.parent ?? "").trim() : "";
  // A goal planned into new issues gets an epic for them, where its tracker has parents and it names none.
  // A goal that only plans: approving its plan creates the issues, and nothing is built until Build this plan.
  // What the goal is sent and the page says: only what this start shows.
  const asksEpic = parentAsked && !parent && offers(source, "epic");
  useEffect(() => {
    if (parentAsked) setSpec((now) => (now && "ref" in now && now.ref !== parent ? null : now));
  }, [parent, parentAsked]);

  // A spec that is chosen writes the title and description, where the operator has not.
  const specDraft = useSpecDraft({
    spec: source === "spec" ? spec : null,
    repos: chosen,
    tracker,
    trackerSettings,
    title: titleOwn ? title : "",
    statement: statementOwn ? statement : "",
    setTitle: (next) => !titleOwn && setTitle(next),
    setStatement: (next) => !statementOwn && setStatement(next),
  });

  // Each panel's answer, and whether it is answered enough to go on.
  // A goal planned from its description or from a specification file may leave the repos to Muxxy, which picks
  // them as it saves the goal. A goal over issues or a picked specification issue names them, and so does one
  // given a label: the label takes issues in the goal's repos (the planner's repos_may_be_left_out).
  const picksRepos = (source === "describe" || (source === "spec" && !(spec && "ref" in spec))) && !label.trim();
  // A pull request goal names the one repo its pull request is in, and asks for no tracker.
  const pulled = source === "pull_request";
  const needsRepos = pulled || (!picksRepos && !watching);
  const whereReady = pulled
    ? chosen.length === 1
    : (chosen.length > 0 || !needsRepos) && missing.length === 0 && ((source !== "issues" && !watching) || !untracked) && (source !== "spec" || !spec || !("ref" in spec) || !untracked);
  const madeReady =
    watching
      ? Boolean(label.trim())
      : pulled
      ? Boolean(form.pull && form.pull.repo.toLowerCase() === (chosen[0] ?? "").toLowerCase())
      : source === "issues"
      ? Boolean(label.trim() || refs.length || takesAssigned)
      : source === "spec"
        ? Boolean(spec)
        : Boolean(statement.trim());
  // Every goal is planned before its work starts. The main button names what pressing it sets going: at a level
  // that approves its own plan, the build too.
  // A goal from a document is reviewed first, and one that stops before its plan (stopsBeforePlan) is not planned.
  const builds = approvesItself(autonomy) && !plansOnly && !stopsBeforePlan;
  const improves = stopsAfter === "improve";
  const startLabel = watching
    ? "Start watching"
    : pulled
      ? stopsAfter === "comment" ? "Save and review" : stopsAfter === "merge" ? "Save, review, fix, and merge" : "Save, review, and fix"
    : stopsBeforePlan
      ? improves ? "Save, review, and improve" : "Save and review"
      : reviewsFirst
        ? builds ? "Save, review, improve, plan, and build" : "Save, review, improve, and plan"
        : builds ? "Save, plan, and build" : "Save and plan";
  // What the main button starts first: a document's review, or the planner.
  const startsFirst = reviewsFirst ? "Muxxy's review of the document. When a finding blocks, Muxxy fixes the document in a pull request. Once nothing in it blocks, Muxxy starts the planner" : "the planner";

  // Issues write the title and description as soon as they are chosen, here in the step that chooses them, and
  // again when the choice changes. What the operator wrote is kept, even when they write it while a draft runs.
  // What More holds, and while it is closed, each of its settings that is not at its default.
  const moreHolds = `budget, plan review, priority, parallel tasks, overage${source !== "issues" ? ", label" : ""}`;
  const moreChanged = [budget !== "" && `Budget ${moneyShort(budget)}`, reviews && "plan review on"].filter(Boolean).join(" \u00b7 ");
  const moreLine = !more && moreChanged ? moreChanged : moreHolds;

  // A label with no free issue, such as one half typed, has nothing to write from. One whose issues could not be
  // read here (labeled is null) may have some: the planner reads them itself.
  const draftReady = readable && chosen.length > 0 && (label.trim() ? labeledFor === selection && (labeled === null || viaLabel.length > 0) : refs.length > 0);
  // Each send the form starts for itself, and the saves a press makes, run through useAction.
  const drafter = useLatestAction();
  const keyDrafter = useLatestAction();
  const titler = useLatestAction();
  const needsAsker = useLatestAction();
  // The form's Save and Save and start.
  const saver = useAction();
  // The leave prompt's Save, which throws its failure for the prompt to show, and the choices kept for the next goal.
  const sender = useSent();
  // The description is being written from the issues: from the moment they are chosen until the draft is shown.
  const drafting = drafter.busy || keyDrafter.busy;
  const writing = drafting && !statementOwn;
  const own = useRef({ statement: statementOwn, title: titleOwn });
  own.current = { statement: statementOwn, title: titleOwn };
  useEffect(() => {
    if (source !== "issues" || own.current.statement) return;
    // What was written for other issues goes.
    setStatement("");
    if (!own.current.title) setTitle("");
    setDraftError(null);
    if (!draftReady) return;
    let stale = false;
    let stop: () => void = () => undefined;
    const stopped = new Promise<void>((done) => (stop = done));
    // The draft is busy from the choice: it waits a moment inside the action, so a choice that changes again at
    // once asks for one draft.
    drafter.start(async (run) => {
      await Promise.race([new Promise((done) => setTimeout(done, DRAFT_PAUSE_MS)), stopped]);
      if (stale) return;
      try {
        const drafted = await run(api.draftGoal({
          labels: label.trim() ? [label.trim()] : [],
          repos: chosen,
          refs: label.trim() ? [] : refs,
          ...(tracker ? { tracker } : {}),
          ...(Object.keys(trackerSettings).length ? { tracker_settings: trackerSettings } : {}),
        }));
        if (stale || own.current.statement) return;
        setStatement(drafted.statement);
        if (!own.current.title) setTitle(drafted.title);
      } catch (err) {
        if (!stale) setDraftError(errorText(err));
      }
    });
    return () => {
      stale = true;
      stop();
    };
    // The chosen issues alone decide: a change to any other field writes nothing again.
  }, [source, selection, draftReady, again]);

  // The description and issues as they are now, for an answer that arrives after a read.
  const now = useRef({ statement, refs });
  now.current = { statement, refs };
  // The description drafted from the issues: it needs no title written again from it.
  const draftedFor = useRef("");
  // Counts the drafts asked for from keys: another start for the goal drops the answer of one asked before.
  const keyDrafts = useRef(0);
  // A goal not made of issues that exist, drafted from the issues whose keys were its whole description.
  function draftFromRefs(from: string[]) {
    const asked = ++keyDrafts.current;
    const stale = () => asked !== keyDrafts.current;
    setDraftError(null);
    keyDrafter.start((run) => run(api
      .draftGoal({
        labels: [],
        repos: chosen,
        refs: from,
        ...(tracker ? { tracker } : {}),
        ...(Object.keys(trackerSettings).length ? { tracker_settings: trackerSettings } : {}),
      }))
      .then(
        (drafted) => {
          if (stale() || own.current.statement) return;
          draftedFor.current = drafted.statement;
          setStatement(drafted.statement);
          if (!own.current.title) setTitle(drafted.title);
        },
        (err) => !stale() && setDraftError(errorText(err)),
      ));
  }
  // Keys in the description join the goal's issues and leave the description. Nothing but keys: the title and
  // description are drafted from those issues.
  function tookKeys(taken: TakenKeys) {
    if (!taken.keys.length) return;
    const left = withoutKeys(now.current.statement, taken.keys);
    const joined = [...new Set([...now.current.refs, ...taken.refs])];
    setStatement(left);
    setStatementOwn(Boolean(left.trim()));
    own.current.statement = Boolean(left.trim());
    setRefs(joined);
    if (left.trim() || !taken.only) return;
    if (source === "issues") setAgain((n) => n + 1);
    else if (joined.length) draftFromRefs(joined);
  }
  const keys = useDescriptionKeys({ repos: chosen, source: issueSource, viaLabel, onTaken: tookKeys });

  const improve = useImprove({
    statement,
    context: {
      ...(title.trim() ? { title: title.trim() } : {}),
      repos: chosen,
      ...(tracker ? { tracker } : {}),
      ...(trackerSettings.project ? { project: trackerSettings.project } : {}),
      ...(label.trim() ? { label: label.trim() } : {}),
      issues: [
        ...(labeled ?? []).filter((i) => !i.held_by).map((i) => ({ ref: i.ref, title: i.title })),
        ...refs.filter((r) => !viaLabel.includes(r)).map((ref) => ({ ref })),
      ].slice(0, 200),
    },
    onAccept: (next) => {
      setStatement(next);
      setStatementOwn(true);
    },
  });

  // On the way to the last panel: a description that is still missing, and a described goal's title.
  function describe() {
    if (source === "issues" && !statement.trim() && !drafting) {
      if (draftReady && !draftError) setAgain((n) => n + 1);
      // Nothing to write from, or the writing failed: the goal still says which issues it runs.
      else setStatement(`Run the goal's issues: ${madeAnswer}.`);
    }
    // The title is written from the words: a key left in the description, one that could not be read, is no part of it.
    const words = withoutKeys(statement, keysInText(statement));
    if (source === "describe" && !titleOwn && words.trim() && draftedFor.current !== statement) {
      titler.start((run) => run(api.goalTitle(words)).then(
        (t) => !titleOwn && setTitle(t.title),
        () => undefined,
      ));
    }
  }

  function answer(n: number) {
    setReached((now) => Math.max(now, n + 1));
    if (n === 3) describe();
    go(n + 1);
  }
  function chooseSource(next: Source) {
    // Another source makes panel 3's answer another question: it starts again, and says so.
    if (next !== source) {
      setSpec(null);
      form.setPull(null);
      setLabel("");
      setRefs([]);
      setDraftError(null);
      keyDrafts.current += 1;
      keys.clear();
      improve.forget();
      if (!statementOwn) setStatement("");
      if (!titleOwn) setTitle("");
    }
    // The repos a watch names are a limit, so a choice made for another start does not carry over.
    if (next === "watch" && source !== "watch") setChosen([]);
    if (next === "self_healing") {
      setReached(4);
      go(4, next);
      return;
    }
    // Leaving the Self-healing system, steps 2 and 3 are not answered yet.
    setReached((now) => (source === "self_healing" ? 2 : Math.max(now, 2)));
    go(2, next);
  }

  // What each step still needs, by its number in the address, null once it lacks nothing, and what the goal needs before
  // it can be saved: the first of them.
  const lacks: Record<number, string | null> = {
    1: !source ? "Choose what the goal starts from, in step 1." : selfHealing && !canHeal ? "Open the goal that step 1 links to." : null,
    2: selfHealing || whereReady ? null : pulled ? "Choose the pull request's repository in step 2." : "Choose the goal's repositories and tracker in step 2.",
    3:
      selfHealing || madeReady
        ? null
        : source === "issues" ? "Choose the goal's issues in step 3." : source === "spec" ? "Choose the spec in step 3." : pulled ? "Choose the pull request in step 3." : "Describe the goal in step 3.",
    4: pulled
      ? null
      : watching
        ? budget === "" || !(Number(budget) > 0)
          ? `Set a budget per month in step ${runsAt}.`
          : null
        : writing || specDraft.writing
          ? "Writing the description…"
          : !statement.trim()
            ? source === "describe" ? "Describe the goal in step 3." : "Muxxy is writing the description. If it does not appear, type one in step 4."
            : null,
  };
  const lacking = lacks[1] ?? lacks[2] ?? lacks[3] ?? lacks[4];
  // Why Save cannot be pressed: what the goal lacks, or a wait, which only a start can hold.
  const saveHeld = lacking ?? (waits ? SAVE_CANNOT_WAIT : null);

  const similar = useSimilarGoals(statement);

  // The GitHub permission the goal's issues need before it starts, asked of the server from their Paths, and why
  // it could not be asked. The person gives the permission in another tab, so the form stays. The store reads the
  // connection again when it changes, and the need is asked again.
  const [permission, setPermission] = useState<Need[]>([]);
  const [permissionUnread, setPermissionUnread] = useState<string | null>(null);
  const connection = useData(api.githubConnection()).data;
  const askedFor = source === "issues" && reached >= 4 && (label.trim() || refs.length) ? JSON.stringify([chosen, label.trim(), refs, tracker, trackerSettings, connection]) : "";
  useEffect(() => {
    setPermissionUnread(null);
    if (!askedFor) return setPermission([]);
    let stale = false;
    needsAsker.start((run) => run(api.newGoalNeeds({ labels: label.trim() ? [label.trim()] : [], repos: chosen, refs, ...(tracker ? { tracker } : {}), tracker_settings: trackerSettings })).then(
      (found) => !stale && setPermission(found),
      (err) => {
        if (stale) return;
        setPermission([]);
        setPermissionUnread(errorText(err));
      },
    ));
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [askedFor]);

  // What a save sends, so an error from saving shows only while the form still holds what failed.
  const sent = JSON.stringify([title, statement, chosen, label, tracker, trackerSettings, refs, budget, overage, parallel, priority, autonomy, reviews, createEpic, stopsAfter, source, spec, startAfter]);
  const shownError = error && (failedFor === null || failedFor === sent) ? error : null;
  // Why the last press of Save failed, until the form changes: the failure is about what the form held then.
  const { clear: clearSaveFailure } = saver;
  useEffect(() => clearSaveFailure(), [sent, clearSaveFailure]);
  // What the goal-not-saved alert says, for the button that fixes it.
  const notSaved = saver.failed?.said ?? shownError ?? "";

  // Saves the goal through `run`, and gives its id; null when the form is not ready, which the form then says. A
  // failed send throws, for whoever pressed Save to show with what to do next.
  async function create(started: boolean, run: Run): Promise<string | null> {
    // Save starts nothing, so it holds no wait: the note beside the button says so, and nothing is saved.
    if (!started && !lacking && waits) return null;
    if (lacking) {
      setError(lacking);
      setFailedFor(sent);
      return null;
    }
    // The Self-healing system card sends its preset, the budget per month and the level: the server sets the rest
    // (planner/self_healing.py). Its source is the preset's name.
    // A pull request goal sends its pull request, its one repo and what to check, and no tracker or issues: the server
    // refuses those beside it (planner/pull_request_goal.py). Left empty, what to check says to review it, and to fix
    // it unless the goal stops after Review and comment.
    const pick = form.pull;
    const goal = await run(api.createGoal(selfHealing ? { watch: { preset: source }, max_usd: String(budget), autonomy } : pulled && pick ? {
      statement: statement.trim() || (stopsAfter === "comment" ? `Review pull request #${pick.number}.` : `Review and fix pull request #${pick.number}.`),
      repos: [pick.repo],
      pull_request: pick.url,
      max_usd: budget === "" ? null : String(budget),
      autonomy,
      start: started,
      ...(follow ? { follows: follow } : {}),
      ...(started && waits ? { start_after: startAfter } : {}),
      ...(stopsAfter ? { stops_after: stopsAfter } : {}),
      modality: "fix",
    } : {
      // A watching goal takes its title and words from its label: the server refuses any other.
      ...(title.trim() && !watching ? { title: title.trim() } : {}),
      statement: watching ? `Fix each open issue labeled ${label.trim()} as it appears.` : statement,
      ...(watching ? { watch: { repos: chosen } } : {}),
      repos: chosen,
      ...(label.trim() ? { label: label.trim() } : {}),
      ...(tracker ? { tracker } : {}),
      ...(Object.keys(trackerSettings).length ? { tracker_settings: trackerSettings } : {}),
      refs,
      max_usd: budget === "" ? null : String(budget),
      // What More holds goes only where More shows: a watching goal takes the server's defaults.
      ...(offers(source, "more")
        ? {
            // No overage yet: the planner gives the goal Default overage for a new goal.
            ...(budget === "" || overage === "" ? {} : { budget_overage_percent: Number(overage) || 0 }),
            max_parallel: parallel === "" ? null : Number(parallel),
            priority: Number(priority) || 0,
            adversarial_review: reviews,
          }
        : {}),
      autonomy,
      start: started,
      ...(follow ? { follows: follow } : {}),
      ...(started && waits ? { start_after: startAfter } : {}),
      ...(asksEpic ? { create_epic: createEpic } : {}),
      // The stop Stop after shows.
      ...(stopsAfter ? { stops_after: stopsAfter } : {}),
      ...(source === "spec" && spec ? { spec } : {}),
      // Where its issues come from: issues that exist, which its plan decides on, or its plan's own.
      modality: (source === "issues" && !untracked) || watching ? "fix" : "feature",
    }));
    // What happened to an issue another goal had, said once the goal page opens.
    sayEach(goal.said);
    if (started && waits) sayEach([startsWhen(startAfter.map((id) => startNames[id] ?? id))]);
    // The Self-healing system is the system's goal, so the sysadmin's choices for their own next goal stay as they are.
    if (selfHealing) return goal.id;
    // The choice made here is the next goal's default. Not saving it is no reason to fail the goal.
    // So are the repos it names: the next New goal starts with them chosen.
    const mine = saved.current;
    const sameRepos = mine && [...mine.planner.repos].sort().join("\n") === [...chosen].sort().join("\n");
    // So is its tracker's project: each user works in a Jira project of their own.
    const project = (trackerSettings.project ?? "").trim();
    const mineFor = mine?.planner.tracker_settings ?? {};
    const sameProject = !project || mineFor[tracker]?.project === project;
    // Plan review is kept only where the person saw it.
    const review = offers(source, "more");
    if (mine && (mine.planner.autonomy !== autonomy || (review && (mine.planner.plan_review ?? false) !== reviews) || (chosen.length > 0 && !sameRepos) || !sameProject)) {
      // Applied to the settings as they are now, so nothing else this form did not choose is put back.
      void fresh(api.settings())
        .then((now) => sender.send(api.saveSettings({ ...now, planner: { ...now.planner, autonomy, plan_review: review ? reviews : now.planner.plan_review, auto_merge: mergesItself(autonomy), repos: chosen.length ? chosen : now.planner.repos, tracker_settings: { ...(now.planner.tracker_settings ?? {}), ...(sameProject ? {} : { [tracker]: { ...((now.planner.tracker_settings ?? {})[tracker] ?? {}), project } }) } } })))
        .then((s) => (saved.current = s), () => undefined);
    }
    return goal.id;
  }

  // The save the last press began, which the similar goal question's answer lets go on.
  const saving = useRef<Promise<WhyNot>>(Promise.resolve(null));
  // Saves the goal and opens its page: started for Save and start, else Save. Resolves why it was not saved, or null.
  function save(started: boolean): Promise<WhyNot> {
    // A press tries again, so the last failure no longer stands.
    setError(null);
    saving.current = (async () => {
      // A similar open goal still showing is asked about once, before the goal is made.
      if (!(await similar.beforeSave())) return null;
      let id: string | null = null;
      const failed = await saver.outcome(async (run) => {
        id = await create(started, run);
      }, started ? "start" : "save");
      if (!id) return failed ? failureText(failed) : started ? lacking : saveHeld;
      similar.saved(id);
      unsaved.release();
      navigate(`/goals/${id}`);
      return null;
    })();
    return saving.current;
  }

  const dirty = Boolean(source || statementOwn || label.trim() || refs.length || spec);
  const unsaved = useUnsavedChanges({
    dirty,
    describe: `the new goal${title.trim() ? ` "${title.trim().slice(0, 60)}"` : ""}`,
    // The open panel is in the address: stepping between panels is not leaving.
    ownsQuery: true,
    // No Save here: a goal saved on leaving would be stored as paused, with no plan, and nothing leads back
    // to Plan and build. Leaving never makes a goal the person didn't choose to make.
    discard: () => {
      setStatement("");
      setLabel("");
      setRefs([]);
      setSpec(null);
    },
  });

  // Backed out to the first question, the goal starts again: the title written for what it was goes too.
  useEffect(() => {
    if (step === 1 && !source) {
      setTitle("");
      setTitleOwn(false);
      setEditingTitle(false);
      // Nothing is answered any more: the later panels, and the title's pencil, wait for the first answer again.
      setReached(1);
    }
  }, [step, source]);

  const open = (n: number) => step === n;
  const done = (n: number) => reached > n;
  // How the goal runs, and its Save buttons, once the earlier steps are answered: for the Self-healing system, once
  // its read says no open goal watches the label.
  const lastStep = reached >= 4 && !!source && (!selfHealing || canHeal);

  // The description as a person wrote it: one they emptied is Muxxy's to write again.
  function writeStatement(next: string) {
    setStatement(next);
    setStatementOwn(Boolean(next.trim()));
  }
  // Improve with AI, whose busy the description field shows inside it while the model rewrites the description.
  const improving = improve.improving.busy;

  // The description with what belongs to it. A described goal asks for it in step 3, as its answer. For issues
  // or a spec Muxxy writes it, so it shows in step 4.
  const describing = (
    <>
              <Textarea
                label="Description"
                description={
                  source === "describe"
                    ? "Ask for anything. The planner splits it into tasks."
                    : source === "spec"
                      ? "Muxxy writes this from the document. Change it, or add anything the document leaves out."
                      : "Muxxy writes this from the issues you choose. You can edit it."
                }
                required={source === "describe"}
                autosize
                minRows={source === "describe" ? 4 : 2}
                value={statement}
                onChange={(e) => {
                  writeStatement(e.currentTarget.value);
                  keys.onChange(e.currentTarget.value);
                }}
                onPaste={keys.onPaste}
                onBlur={(e) => keys.onBlur(e.currentTarget.value)}
                {...aiWriting(specDraft.writing || writing || improving, statement, improving ? "AI is improving it" : "AI is writing")}
                {...speaking(statement, (next) => {
                  setStatement(next);
                  setStatementOwn(true);
                })}
                data-testid="description"
              />
              <DescriptionIssues
                refs={refs}
                titles={keys.titles}
                why={keys.why}
                reading={keys.reading}
                listed={source !== "issues"}
                onRemove={(ref) => setRefs((all) => all.filter((r) => r !== ref))}
              />
              {draftError && !statementOwn && (
                <Text size="sm" c="orange" role="alert" data-testid="draft-failed">
                  The title and description were not written: {draftError}{" "}
                  <Anchor component="button" type="button" size="sm" onClick={() => (source === "issues" ? setAgain((n) => n + 1) : draftFromRefs(refs))}>Try again</Anchor>
                </Text>
              )}
              {similar.panel}
              {source === "spec" && specDraft.element}
              <ImproveGoal statement={statement} improve={improve} />
    </>
  );

  // What a pull request goal asks of its pull request, in place of a description: optional, since the pull request's
  // own description says what it is for.
  const pullText = (
    <Textarea
      label="What to check or fix"
      description="Optional. Left empty, Muxxy reviews the change as the pull request's description explains it."
      autosize
      minRows={2}
      maxLength={4000}
      value={statement}
      onChange={(e) => writeStatement(e.currentTarget.value)}
      data-testid="pull-text"
    />
  );

  // What the form starts from has been read, or could not be: only then is it given to a spoken conversation.
  const formRead = [registered, listed, types, mySettings].every((read) => read.data !== null || read.error !== null) && (!follow || earlierAnswer !== null || earlierRead.error !== null);
  // The label's issues are read a moment after it is chosen.
  const readingLabel = Boolean(label.trim() && chosen.length && readable && labeledFor !== selection);
  const talking = useTalking(conversation);

  return (
    <>
      {talking && formRead && (
        <SpokenGoal
          conversation={conversation}
          form={form}
          step={!source || (selfHealing && !canHeal) ? 1 : Math.min(step, reached)}
          runsAt={runsAt}
          lacks={lacks}
          cards={offered.filter((card) => !blocked(card.value, trackersRead, realTrackers.length > 0) && !(card.value === "self_healing" && running))}
          repos={repos}
          needsRepos={needsRepos}
          trackers={source === "issues" || watching ? realTrackers : trackers}
          issueSource={readable ? issueSource : null}
          parentAsked={parentAsked}
          asksEpic={asksEpic}
          writing={writing || specDraft.writing || keys.reading || readingLabel}
          onSource={chooseSource}
          onTracker={chooseTracker}
          onSettings={chooseSettings}
          onStatement={(next) => {
            writeStatement(next);
            if (!pulled) keys.onBlur(next);
          }}
          onReviews={(on) => {
            reviewTouched.current = true;
            setReviews(on);
          }}
          onMore={() => setMore(true)}
          onStep={go}
          onContinue={answer}
          improve={improve}
          similar={similar}
          startLabel={startLabel}
          save={lastStep ? { run: save, held: saveHeld, startHeld: lacking, busy: saver.busy || sender.busy, last: () => saving.current } : null}
        />
      )}
      {/* The goal's title is the page's title: "New goal" until one is written from what the goal is. */}
      <Group gap="xs" mb="lg" wrap="nowrap" data-testid="goal-title">
        {editingTitle ? (
          <>
          <VisuallyHidden><Title order={1}>New goal</Title></VisuallyHidden>
          <TextInput
            autoFocus
            size="lg"
            maxLength={80}
            aria-label="The goal's title"
            value={title}
            onChange={(e) => {
              setTitle(e.currentTarget.value);
              setTitleOwn(true);
            }}
            onBlur={() => setEditingTitle(false)}
            onKeyDown={(e) => e.key === "Enter" && setEditingTitle(false)}
            style={{ flex: 1, maxWidth: 720 }}
          />
          </>
        ) : (
          <Title order={1} size="h2">{title.trim() || "New goal"}</Title>
        )}
        {titler.busy && <Loader size="xs" aria-label="Writing a title" />}
        {/* A watching goal's title is its label's, and the Self-healing system's is the card's: neither is typed. */}
        {!editingTitle && !watching && (title.trim() || reached > 3) && (
          <ActionIcon variant="subtle" aria-label="Change the goal's title" onClick={() => setEditingTitle(true)}>
            <IconPencil size={18} />
          </ActionIcon>
        )}
      </Group>
      {unsaved.element}
      <form
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          void save(start.current);
        }}
      >
        <Stack gap="sm">
          <SourceStep form={form} locked={NONE_LOCKED} open={open(1) || !source || (selfHealing && !canHeal)} onEdit={() => go(1)} onChoose={chooseSource} trackersRead={trackersRead} hasTracker={realTrackers.length > 0} startsSystemGoals={startsSystemGoals} running={running} />

          {reached >= 2 && source && !selfHealing && (
            <WhereStep
              form={form}
              locked={NONE_LOCKED}
              open={open(2)}
              done={done(2)}
              onEdit={() => go(2)}
              onContinue={() => answer(2)}
              ready={whereReady}
              offered={reposRead ? repos : null}
              picksRepos={picksRepos}
              trackers={source === "issues" || watching ? realTrackers : trackers}
              onTracker={chooseTracker}
              onSettings={chooseSettings}
            />
          )}

          {reached >= 3 && source && !selfHealing && (
            <MadeOfStep
              form={form}
              locked={NONE_LOCKED}
              open={open(3)}
              done={done(3)}
              onEdit={() => go(3)}
              onContinue={() => answer(3)}
              ready={madeReady}
              readable={readable}
              issueSource={issueSource}
              onPickIssues={() => setPicking(true)}
              trackers={trackers}
              onTracker={chooseTracker}
              onSettings={chooseSettings}
              parentAsked={parentAsked}
              parent={parent}
              asksEpic={asksEpic}
              specStarts={params.get("spec") === "issue" ? "issue" : "repo"}
              describing={pulled ? pullText : describing}
            />
          )}

          {lastStep && (
            <RunsStep
              form={form}
              locked={NONE_LOCKED}
              n={runsAt}
              sets={selfHealing && healing.data ? <SelfHealingSet title={healing.data.title} label={healing.data.label} tracker={healing.data.tracker} project={healing.data.project} repo={healing.data.repo} /> : undefined}
              open={open(4)}
              done={done(4) || reached >= 4}
              onEdit={() => go(4)}
              describing={describing}
              asksEpic={asksEpic}
              more={more}
              onMore={() => setMore((now) => !now)}
              moreLine={moreLine}
              onReviewTouched={() => { reviewTouched.current = true; }}
              readable={readable}
              issueSource={issueSource}
            />
          )}

          <IssuesPicker opened={picking} onClose={() => setPicking(false)} repos={chosen} chosen={refs} viaLabel={viaLabel} action="Use these issues" onPick={setRefs} source={issueSource} />

          {lastStep && (
            <Stack gap="xs" maw={960}>
              <Text size="sm" c="dimmed" ta="right" data-testid="plan-note">
                {watching
                  ? "Start watching makes the goal active at once. Muxxy plans each issue as it comes in. Stop watching on the goal's page lets the goal finish what it holds and end."
                  : pulled
                  ? stopsAfter === "comment"
                    ? `${startLabel} starts at once, with no plan. Muxxy waits for the pull request's checks, has another model review it, and posts the review on it. Muxxy pushes nothing to the pull request and does not merge it.`
                    : `${startLabel} starts at once, with no plan. Muxxy waits for the pull request's checks and has another model review it. A fix runs for each failed check, conflict and finding until the review passes. ${stopsAfter === "merge" ? "Then Muxxy merges it." : "Then you merge it."} Muxxy never deletes its branch or starts it over.`
                  : stopsBeforePlan
                  ? `${startLabel} starts Muxxy's review of the document. ${improves ? "When a finding blocks, Muxxy fixes the document in a pull request and reviews it again. " : ""}The findings show on the goal's page. Muxxy plans nothing until you press Plan or Plan and build there.`
                  : approvesItself(autonomy)
                  ? `${startLabel} starts ${startsFirst}. At ${AUTONOMY[autonomy].label} Muxxy approves the plan itself${untracked ? "" : `, creates its issues in ${trackerTitle}`}${plansOnly ? " and stops there" : " and starts the tasks"}. Choose another level to approve the plan yourself.`
                  : `${startLabel} starts ${startsFirst}. The planned tasks then show on the goal's page, where you edit and approve them before any task runs${untracked ? "" : `. Nothing is created in ${trackerTitle} until you approve`}.`}
              </Text>
              {permission.map((need) => (
                <Alert key={need.scope} color="yellow" title="A GitHub permission is missing" data-testid="goal-permission">
                  <Text size="sm" mb={6}>{need.what}</Text>
                  <NeedButton need={need} planning={false} goalId="" label={null} onDone={() => undefined} />
                </Alert>
              ))}
              {permissionUnread && (
                <Text size="sm" c="orange" ta="right" data-testid="permission-unread">
                  Muxxy could not check which GitHub permissions these issues need: {permissionUnread}. You can still save. If one is missing, the goal's page shows a button to give it.
                </Text>
              )}
              {similar.question}
              {(saver.failed || shownError) && (
                <Alert color="red" title={saver.failed && !saver.failed.answered ? "Muxxy may have saved the goal" : "The goal was not saved"} data-testid="goal-not-saved">
                  {/* A failed save says what to do next: after no answer, check before saving again. */}
                  {saver.failed ? <Failed failure={saver.failed} /> : <Text size="sm">{shownError}</Text>}
                  {/* A goal works on GitHub as its creator: the ask comes with the button that connects. */}
                  {notSaved.includes("connect your GitHub account") && <ConnectButton />}
                  <CeilingRefused said={notSaved} />
                  {notSaved.includes("add a model key first") && <Button component={Link} to="/settings" size="xs" mt={6}>Open Settings</Button>}
                  {!saver.failed && <Text size="sm" mt={4}>Nothing was created. Fix the problem above, then save again.</Text>}
                </Alert>
              )}
              {lacking && !shownError && <Text size="sm" c="dimmed" ta="right" data-testid="goal-lacking">{lacking}</Text>}
              {waits && <Text size="sm" c="dimmed" ta="right" data-testid="save-cannot-wait">{SAVE_CANNOT_WAIT}</Text>}
              <Group justify="flex-end">
                <Button variant="default" onClick={() => navigate(-1)}>Cancel</Button>
                {!watching && <Button type="submit" variant="default" leftSection={<IconDeviceFloppy size={16} />} loading={saver.busy && saver.by === "save"} disabled={(saver.busy && saver.by !== "save") || sender.busy || !!saveHeld} onClick={() => (start.current = false)}>
                  Save
                </Button>}
                <Button type="submit" variant="filled" leftSection={<IconPlayerPlay size={16} />} loading={saver.busy && saver.by === "start"} disabled={(saver.busy && saver.by !== "start") || sender.busy || !!lacking} onClick={() => (start.current = true)}>
                  {startLabel}
                </Button>
              </Group>
            </Stack>
          )}
        </Stack>
      </form>
    </>
  );
}
