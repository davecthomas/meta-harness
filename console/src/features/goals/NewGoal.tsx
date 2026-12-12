import { speaking } from "../speech/SpeakButton";
import { IssueLink, usePageTitle } from "../../components/ui";
import { useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import {
  Checkbox,
  Anchor,
  ActionIcon,
  Alert,
  Badge,
  Button,
  Collapse,
  Group,
  Loader,
  NumberInput,
  Paper,
  SimpleGrid,
  Stack,
  Switch,
  Text,
  Textarea,
  TextInput,
  Title,
  VisuallyHidden,
  UnstyledButton,
} from "@mantine/core";
import {
  IconArrowRight,
  IconCheck,
  IconChevronDown,
  IconChevronRight,
  IconDeviceFloppy,
  IconEye,
  IconFileDescription,
  IconListCheck,
  IconPencil,
  IconPlayerPlay,
  IconWriting,
} from "@tabler/icons-react";
import { errorText } from "../../components/ReadFailed";
import { IssuesPicker } from "./IssuesPicker";
import { useUnsavedChanges } from "../../components/UnsavedChanges";
import { api, type IssueSource, type LabelIssue, type Tracker, type UserSettings } from "../../api";
import { GoalTrackerFields } from "../trackers/GoalTrackerFields";
import { LabelField } from "./LabelField";
import { NeedButton, type Need } from "./needActions";
import { StartAfter } from "./StartAfter";
import { startsWhen } from "./goalsToWaitFor";
import { RepoPick } from "./RepoPick";
import { FailingBases } from "../repos/RepoMarker";
import { aiWriting } from "../../components/AiWriting";
import { useSimilarGoals } from "./SimilarGoals";
import { ImproveGoal } from "./ImproveGoal";
import { SpecField, type GoalSpec } from "./SpecField";
import { specName, useSpecDraft } from "./SpecDraft";
import { PARALLEL_HELP } from "./parallel";
import { ConnectButton } from "../github/GitHubConnect";
import { AUTONOMY, AutonomyPicker, approvesItself, mergesItself, type Autonomy } from "./autonomy";
import { sayEach } from "./sayEach";
import { DescriptionIssues, useDescriptionKeys, type TakenKeys } from "./DescriptionKeys";
import { keysInText, withoutKeys } from "./findIssues";
import { fresh, useData, useDataEach, useFirst } from "../../data";
import { useLatestAction } from "./useLatestAction";
import { useSent } from "./useSent";
import { useAction, type Run } from "../../action";
import { Failed } from "../../components/Failed";
import { usdShort } from "../../money";

// A new goal, one decision at a time (docs/technical-design.md): where the work comes from, where it
// is, what the goal is made of, and how it runs. Each panel opens once the one before is answered, and folds to
// its answer with a pencil to change it. The title is never asked for: it is written from what the goal is, and
// shown as the page's title, with a pencil.

type LabeledIssue = LabelIssue & { repo: string };
const SHOWN = 8;
const SAVE_CANNOT_WAIT = "Save does not start the goal, so it cannot wait. Press Save and start to wait, or clear Start after.";
// How long the chosen issues stand before the description is written from them.
const DRAFT_PAUSE_MS = 400;

// Where the goal's work comes from: issues that exist, a spec or an epic, or what the operator describes.
export type Source = "issues" | "spec" | "describe" | "watch";
const SOURCES: { value: Source; label: string; says: string; icon: typeof IconListCheck }[] = [
  { value: "issues", label: "Issues that already exist", says: "Muxxy works on open issues as they are. Choose them by label, pick them by hand, or use the ones assigned to Muxxy.", icon: IconListCheck },
  { value: "spec", label: "A spec or an epic", says: "A planner splits a document or an epic into tasks. Planning costs money. You approve the plan before any task runs.", icon: IconFileDescription },
  { value: "describe", label: "I'll describe it", says: "A planner splits your description into tasks. Planning costs money. You approve the plan before any task runs.", icon: IconWriting },
  { value: "watch", label: "Watch a label", says: "Muxxy takes in each open issue with a label, now and later, and plans and fixes it. You set a budget for each month.", icon: IconEye },
];

// The choices a start shows besides what the goal is made of. The form shows each one only where its start offers
// it, and the goal sends it only then: what the person cannot see is never sent. The person's choice stays in the
// form, so going back to a start that offers it shows it as they left it.
// more: what More holds (plan review, priority, parallel tasks, allowed overage). A watching goal asks only for a
// budget per month, and the server decides the rest.
type Offered = "plan_only" | "start_after" | "more" | "epic";
const OFFERS: Record<Source, readonly Offered[]> = {
  issues: ["plan_only", "start_after", "more"],
  spec: ["plan_only", "start_after", "more", "epic"],
  describe: ["plan_only", "start_after", "more", "epic"],
  watch: [],
};
const offers = (source: Source | null, choice: Offered): boolean => !!source && OFFERS[source].includes(choice);

// What the goal's label brings in: its open issues in the goal's repos, by title. Issues another goal holds
// are listed apart, since this goal will not get them.
export function LabelIssues({ label, issues }: { label: string; issues: LabeledIssue[] | null }) {
  if (!label.trim() || issues === null) return null;
  const free = issues.filter((i) => !i.held_by);
  const held = issues.length - free.length;
  // The label field already says no open issue has it; this says only what then happens.
  if (!issues.length) return <Text size="sm" c="dimmed">Issues given this label later join the goal.</Text>;
  return (
    <Stack gap={4} data-testid="label-issues">
      <Text size="sm" fw={600}>
        {free.length} open {free.length === 1 ? "issue" : "issues"} with this label{held ? `, and ${held} more that another goal already has` : ""}
      </Text>
      {free.slice(0, SHOWN).map((i) => (
        <Text key={i.ref} size="sm">
          {i.title} <IssueLink issueRef={i.ref} mono />
        </Text>
      ))}
      {free.length > SHOWN && <Text size="xs" c="dimmed">and {free.length - SHOWN} more</Text>}
      <Text size="sm" c="dimmed">The goal works on every open issue with this label, including issues labeled later. Use Pick issues to add others.</Text>
    </Stack>
  );
}

// One panel of the flow: its number and question, and once answered and closed, its answer with a pencil.
function Panel(props: { n: number; question: string; answer: string; open: boolean; done: boolean; onEdit: () => void; children: ReactNode }) {
  return (
    <Paper withBorder p={props.done && !props.open ? "sm" : "lg"} radius="md" maw={960} data-testid={`step-${props.n}`} data-open={props.open || undefined}>
      <Group justify="space-between" wrap="nowrap" align="center">
        <Group gap="sm" wrap="nowrap">
          <Badge size="lg" circle variant={props.done && !props.open ? "light" : "filled"} color={props.done && !props.open ? "teal" : undefined}>
            {props.done && !props.open ? <IconCheck size={14} /> : props.n}
          </Badge>
          <Stack gap={0}>
            <Text fw={600}>{props.question}</Text>
            {!props.open && props.done && <Text size="sm" c="dimmed" data-testid={`answer-${props.n}`}>{props.answer}</Text>}
          </Stack>
        </Group>
        {!props.open && props.done && (
          <ActionIcon variant="subtle" aria-label={`Change: ${props.question}`} onClick={props.onEdit}>
            <IconPencil size={18} />
          </ActionIcon>
        )}
      </Group>
      {/* Shown at once, not animated: a panel that opens is where the eye already is. */}
      {props.open && <Stack gap="md" mt="md">{props.children}</Stack>}
    </Paper>
  );
}

export function NewGoal() {
  usePageTitle("New goal");
  const navigate = useNavigate();
  // Which panel is open, and the source chosen, live in the address: Back steps back one panel.
  const [params, setParams] = useSearchParams();
  const step = Math.min(4, Math.max(1, Number(params.get("step")) || 1));
  const source = (["issues", "spec", "describe", "watch"].includes(params.get("from") ?? "") ? params.get("from") : null) as Source | null;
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
  const watching = source === "watch";
  const watchingNow = useRef(false);
  watchingNow.current = watching;
  // The registered repos, read through the store. Whether they have been read: only then does "none" mean there
  // are none.
  const registered = useData(api.goalRepos());
  const repos = useMemo(() => (registered.data ?? []).map((x) => x.name), [registered.data]);
  const reposRead = registered.data !== null;
  const [chosen, setChosen] = useState<string[]>([]);
  const [title, setTitle] = useState("");
  // Whether the operator wrote the title: one they wrote is never written over.
  const [titleOwn, setTitleOwn] = useState(false);
  const [editingTitle, setEditingTitle] = useState(false);
  const [statement, setStatement] = useState("");
  // Whether the operator wrote or changed the description: a drafted one is written again as its issues change.
  const [statementOwn, setStatementOwn] = useState(false);
  const [draftError, setDraftError] = useState<string | null>(null);
  // Counts up to write the description again for the same issues.
  const [again, setAgain] = useState(0);
  // Improve with AI, whose busy the description field shows inside it while the model rewrites the description.
  const improver = useAction();
  // Issues picked by ref: the goal holds these besides its label's, and needs no label when there are some.
  const [refs, setRefs] = useState<string[]>([]);
  const [picking, setPicking] = useState(false);
  const [label, setLabel] = useState("");
  // The issue tracker the goal uses, one for all its issues: the default one until another is chosen.
  const [tracker, setTracker] = useState("");
  const listed = useData(api.trackers());
  const trackers = useMemo<Tracker[]>(() => (listed.data?.trackers ?? []).filter((t) => t.configured), [listed.data]);
  // Until the trackers are read, what the goal's tracker asks of it is not known, so no issues are read for it.
  const trackersRead = listed.data !== null || listed.error !== null;
  // What the tracker asks of a goal besides its repos, such as the Jira project its issues are in.
  const [trackerSettings, setTrackerSettings] = useState<Record<string, string>>({});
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
  const asked = trackers.find((t) => t.scheme === tracker)?.goal_settings ?? [];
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
  const builtIn = (scheme: string) => !!trackers.find((t) => t.scheme === scheme)?.built_in;
  const untracked = builtIn(tracker);
  const realTrackers = trackers.filter((t) => !t.built_in);
  const missing = asked.filter((s) => s.required && !(trackerSettings[s.name] ?? "").trim());
  const takesAssigned = asked.some((s) => s.name === "assigned" && s.kind === "switch") && trackerSettings.assigned === "yes";
  const issueSource = useMemo<IssueSource | undefined>(() => (tracker ? { tracker, settings: trackerSettings } : undefined), [tracker, trackerSettings]);
  const readable = trackersRead && missing.length === 0;
  const trackerTitle = trackers.find((t) => t.scheme === tracker)?.title ?? "the tracker";

  const [budget, setBudget] = useState<string | number>("");
  const [overage, setOverage] = useState<string | number>(10);
  const [parallel, setParallel] = useState<string | number>("");
  const systemParallel = useData(api.limits()).data?.max_parallel ?? null;
  const [priority, setPriority] = useState<string | number>(0);
  const [autonomy, setAutonomy] = useState<Autonomy>("standard");
  // Whether a second model reviews the goal's plan before it is approved. Starts from the last choice saved.
  const [reviews, setReviews] = useState(false);
  const reviewTouched = useRef(false);
  // The operator's settings as read, to keep the autonomy chosen here as the next goal's start.
  const saved = useRef<UserSettings | null>(null);
  const [spec, setSpec] = useState<GoalSpec | null>(null);
  // The goals this one waits for (Start after), by id and by name for what the page says of them.
  const [startAfter, setStartAfter] = useState<string[]>([]);
  const [startNames, setStartNames] = useState<Record<string, string>>({});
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
      const name = earlier.title || earlier.statement.slice(0, 80);
      const merged = [...new Set(issues.filter((i) => i.pr_state === "merged" && i.pr_url).map((i) => i.pr_url as string))];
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
  const [labeled, setLabeled] = useState<LabeledIssue[] | null>(null);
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
  const viaLabel = useMemo(() => (labeled ?? []).filter((i) => !i.held_by).map((i) => i.ref), [labeled]);

  // The issue the goal names as its parent, where its tracker has parents: its description can be the spec.
  const parentAsked = asked.some((s) => s.name === "parent");
  const parent = parentAsked ? (trackerSettings.parent ?? "").trim() : "";
  // A goal planned into new issues gets an epic for them, where its tracker has parents and it names none.
  const [createEpic, setCreateEpic] = useState(true);
  // A goal that only plans: approving its plan creates the issues, and nothing is built until Build this plan.
  const [planOnly, setPlanOnly] = useState(false);
  // What the goal is sent and the page says: only what this start shows.
  const plansOnly = offers(source, "plan_only") && planOnly;
  const reviewing = offers(source, "more") && reviews;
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
  const sourceAnswer = SOURCES.find((s) => s.value === source)?.label ?? "";
  // A goal planned from its description or from a specification file may leave the repos to Muxxy, which picks
  // them as it saves the goal. A goal over issues or a picked specification issue names them, and so does one
  // given a label: the label takes issues in the goal's repos (the planner's repos_may_be_left_out).
  const picksRepos = (source === "describe" || (source === "spec" && !(spec && "ref" in spec))) && !label.trim();
  const whereReady = (chosen.length > 0 || picksRepos || watching) && missing.length === 0 && ((source !== "issues" && !watching) || !untracked) && (source !== "spec" || !spec || !("ref" in spec) || !untracked);
  const whereAnswer = `${chosen.length ? chosen.join(", ") : "Muxxy picks the repos"}${untracked ? " · no issue tracker" : ` · ${trackerTitle}`}${asked.filter((s) => s.required).map((s) => trackerSettings[s.name] ? ` ${trackerSettings[s.name]}` : "").join("")}`;
  const madeReady =
    watching
      ? Boolean(label.trim())
      : source === "issues"
      ? Boolean(label.trim() || refs.length || takesAssigned)
      : source === "spec"
        ? Boolean(spec)
        : Boolean(statement.trim());
  const madeAnswer =
    watching
      ? `label ${label.trim()}`
      : source === "issues"
      ? [label.trim() && `label ${label.trim()}${labeled ? ` (${viaLabel.length} open)` : ""}`, refs.length && `${refs.length} picked`, takesAssigned && "assigned to Muxxy"].filter(Boolean).join(" · ")
      : source === "spec"
        ? spec ? specName(spec) : ""
        : statement.trim().slice(0, 90);
  // Every goal is planned before its work starts. The main button names what pressing it sets going: at a level
  // that approves its own plan, the build too.
  const builds = approvesItself(autonomy) && !plansOnly;
  const startLabel = watching ? "Start watching" : builds ? "Save, plan, and build" : "Save and plan";
  const runsAnswer = `${plansOnly ? "Plan only · " : ""}${AUTONOMY[autonomy].label}${reviewing ? " · adversarial plan review" : ""} · ${budget === "" ? "no budget" : `budget ${usdShort(budget)}${watching ? " per month" : ""}`}`;

  // Issues write the title and description as soon as they are chosen, here in the step that chooses them, and
  // again when the choice changes. What the operator wrote is kept, even when they write it while a draft runs.
  // What More holds, and while it is closed, each of its settings that is not at its default.
  const moreHolds = `budget, plan review, priority, parallel tasks, overage${source !== "issues" ? ", label" : ""}`;
  const moreChanged = [budget !== "" && `Budget ${usdShort(budget)}`, reviews && "plan review on"].filter(Boolean).join(" \u00b7 ");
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
      setLabel("");
      setRefs([]);
      setDraftError(null);
      keyDrafts.current += 1;
      keys.clear();
      if (!statementOwn) setStatement("");
      if (!titleOwn) setTitle("");
    }
    // The repos a watch names are a limit, so a choice made for another start does not carry over.
    if (next === "watch" && source !== "watch") setChosen([]);
    setReached((now) => Math.max(now, 2));
    go(2, next);
  }

  // What the goal still needs before it can be saved; null once it has what it needs.
  const lacking: string | null = !source
    ? "Choose what the goal starts from, in step 1."
    : !whereReady
      ? "Choose the goal's repositories and tracker in step 2."
      : !madeReady
        ? source === "issues" ? "Choose the goal's issues in step 3." : source === "spec" ? "Choose the spec in step 3." : "Describe the goal in step 3."
        : watching
          ? budget === "" || !(Number(budget) > 0)
            ? "Set a budget per month in step 4."
            : null
        : writing || specDraft.writing
          ? "Writing the description…"
          : !statement.trim()
            ? source === "describe" ? "Describe the goal in step 3." : "Muxxy is writing the description. If it does not appear, type one in step 4."
            : null;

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
  const sent = JSON.stringify([title, statement, chosen, label, tracker, trackerSettings, refs, budget, overage, parallel, priority, autonomy, reviews, createEpic, planOnly, source, spec, startAfter]);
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
    if (!started && waits) return null;
    if (lacking) {
      setError(lacking);
      setFailedFor(sent);
      return null;
    }
    const goal = await run(api.createGoal({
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
            ...(budget === "" ? {} : { budget_overage_percent: Number(overage) || 0 }),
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
      ...(plansOnly ? { plan_only: true } : {}),
      ...(source === "spec" && spec ? { spec } : {}),
      // Where its issues come from: issues that exist, which its plan decides on, or its plan's own.
      modality: (source === "issues" && !untracked) || watching ? "fix" : "feature",
    }));
    // What happened to an issue another goal had, said once the goal page opens.
    sayEach(goal.said);
    if (started && waits) sayEach([startsWhen(startAfter.map((id) => startNames[id] ?? id))]);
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

  async function submit(event: FormEvent) {
    event.preventDefault();
    // A press tries again, so the last failure no longer stands.
    setError(null);
    // A similar open goal still showing is asked about once, before the goal is made.
    if (!(await similar.beforeSave())) return;
    const started = start.current;
    let id: string | null = null;
    await saver.act(async (run) => {
      id = await create(started, run);
    }, started ? "start" : "save");
    if (id) {
      similar.saved(id);
      unsaved.release();
      navigate(`/goals/${id}`);
    }
  }

  const dirty = Boolean(source || statementOwn || label.trim() || refs.length || spec);
  const unsaved = useUnsavedChanges({
    dirty,
    describe: `the new goal${title.trim() ? ` "${title.trim().slice(0, 60)}"` : ""}`,
    // The open panel is in the address: stepping between panels is not leaving.
    ownsQuery: true,
    // Save here saves the goal without starting it, so leaving never starts work.
    // A send that failed throws, so the prompt says why and what to do next: with no answer, Muxxy may have
    // made the goal anyway.
    save: async () => (await create(false, sender.send)) !== null,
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
                      ? "Muxxy writes this from the spec. Change it, or add anything the spec leaves out."
                      : "Muxxy writes this from the issues you choose. You can edit it."
                }
                required={source === "describe"}
                autosize
                minRows={source === "describe" ? 4 : 2}
                value={statement}
                onChange={(e) => {
                  setStatement(e.currentTarget.value);
                  setStatementOwn(Boolean(e.currentTarget.value.trim()));
                  keys.onChange(e.currentTarget.value);
                }}
                onPaste={keys.onPaste}
                onBlur={(e) => keys.onBlur(e.currentTarget.value)}
                {...aiWriting(specDraft.writing || writing || improver.busy, statement, improver.busy ? "AI is improving it" : "AI is writing")}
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
              <ImproveGoal
                statement={statement}
                action={improver}
                context={{
                  ...(title.trim() ? { title: title.trim() } : {}),
                  repos: chosen,
                  ...(tracker ? { tracker } : {}),
                  ...(trackerSettings.project ? { project: trackerSettings.project } : {}),
                  ...(label.trim() ? { label: label.trim() } : {}),
                  issues: [
                    ...(labeled ?? []).filter((i) => !i.held_by).map((i) => ({ ref: i.ref, title: i.title })),
                    ...refs.filter((r) => !viaLabel.includes(r)).map((ref) => ({ ref })),
                  ].slice(0, 200),
                }}
                onAccept={(next) => {
                  setStatement(next);
                  setStatementOwn(true);
                }}
              />
    </>
  );

  return (
    <>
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
        {!editingTitle && (title.trim() || reached > 3) && (
          <ActionIcon variant="subtle" aria-label="Change the goal's title" onClick={() => setEditingTitle(true)}>
            <IconPencil size={18} />
          </ActionIcon>
        )}
      </Group>
      {unsaved.element}
      <form onSubmit={submit}>
        <Stack gap="sm">
          <Panel n={1} question="What does the goal start from?" answer={sourceAnswer} open={open(1)} done={!!source} onEdit={() => go(1)}>
            <SimpleGrid cols={{ base: 1, sm: 2, md: 4 }} spacing="md">
              {SOURCES.map((s) => {
                const blocked = s.value === "issues" && trackersRead && !realTrackers.length;
                return (
                  <UnstyledButton key={s.value} disabled={blocked} onClick={() => chooseSource(s.value)} data-testid={`source-${s.value}`} aria-pressed={source === s.value}>
                    <Paper withBorder p="md" radius="md" h="100%" className="mh-choice" data-chosen={source === s.value || undefined} style={{ opacity: blocked ? 0.5 : 1 }}>
                      <Stack gap={6}>
                        <s.icon size={22} />
                        <Text fw={600}>{s.label}</Text>
                        <Text size="sm" c="dimmed">{blocked ? "No issue tracker is set up yet. An admin adds one under Configuration, Trackers." : s.says}</Text>
                      </Stack>
                    </Paper>
                  </UnstyledButton>
                );
              })}
            </SimpleGrid>
          </Panel>

          {reached >= 2 && source && (
            <Panel n={2} question="Which repositories and issue tracker?" answer={whereAnswer} open={open(2)} done={done(2)} onEdit={() => go(2)}>
              <SimpleGrid cols={{ base: 1, md: 2 }} spacing="xl">
                <RepoPick offered={reposRead ? repos : null} value={chosen} onChange={setChosen} label="Repositories" required={!picksRepos && !watching} description={picksRepos && !chosen.length ? "Muxxy picks the repos when you save the goal." : watching ? "Optional. Pick repos to limit the goal." : undefined} placeholder={watching ? "Every repo you can push to" : undefined} />
                <FailingBases repos={chosen} />
                <Stack gap="xs">
                  <GoalTrackerFields
                    trackers={source === "issues" || watching ? realTrackers : trackers}
                    tracker={tracker}
                    onTracker={chooseTracker}
                    settings={trackerSettings}
                    onSettings={chooseSettings}
                    repos={chosen}
                    shows={(s) => s.required}
                  />
                  <Text size="sm" c="dimmed">
                    {source === "issues" || watching
                      ? "The goal takes its issues from this tracker."
                      : untracked
                        ? "With no tracker, the planned tasks exist only in Muxxy. Outside Muxxy, the pull requests are the only record."
                        : `Muxxy creates the planned tasks as issues in ${trackerTitle}.`}
                  </Text>
                  {(source === "issues" || watching) && untracked && <Text size="sm" c="orange">Choose the tracker the issues are in.</Text>}
                </Stack>
              </SimpleGrid>
              <Group justify="flex-end">
                <Button rightSection={<IconArrowRight size={16} />} disabled={!whereReady} onClick={() => answer(2)}>Continue</Button>
              </Group>
            </Panel>
          )}

          {reached >= 3 && source && (
            <Panel n={3} question={watching ? "Which label?" : source === "issues" ? "Which issues?" : source === "spec" ? "Which spec?" : "What should it do?"} answer={madeAnswer} open={open(3)} done={done(3)} onEdit={() => go(3)}>
              {watching && (
                <Stack gap="md" data-testid="watch-label">
                  <LabelField value={label} onChange={setLabel} repos={chosen} source={readable ? issueSource : null} />
                  <LabelIssues label={label} issues={labeled} />
                  <Text size="sm" c="dimmed">Muxxy takes in each open issue with this label, and each one labeled later. It plans and fixes each issue. The goal ends when you stop watching.</Text>
                </Stack>
              )}
              {source === "issues" && (
                <Stack gap="md" data-testid="existing-issues">
                  <LabelField value={label} onChange={setLabel} repos={chosen} source={readable ? issueSource : null} required={false} />
                  <LabelIssues label={label} issues={labeled} />
                  <Group gap="sm">
                    <Button variant="default" leftSection={<IconListCheck size={16} />} disabled={!readable} onClick={() => setPicking(true)}>Pick issues</Button>
                    <Text size="sm" c="dimmed">{refs.length ? `${refs.length} picked by hand.` : "Optional."}</Text>
                  </Group>
                  {/* What the tracker asks besides where the issues are: who gets them, and which come in by themselves. */}
                  <GoalTrackerFields trackers={trackers} tracker={tracker} onTracker={chooseTracker} settings={trackerSettings} onSettings={chooseSettings} repos={chosen} settingsOnly shows={(s) => !s.required && s.name !== "parent"} />
                  <Text size="sm" c="dimmed">A planner reads the issues first. It proposes an order, which issues to split, and anything missing. Planning costs money. You approve the plan before any task runs.</Text>
                </Stack>
              )}
              {source === "spec" && (
                <SpecField
                  value={spec}
                  onChange={setSpec}
                  repos={chosen}
                  tracker={tracker}
                  project={(trackerSettings.project ?? "").trim()}
                  asksProject={asked.some((s) => s.name === "project")}
                  untracked={untracked}
                  parentAsked={parentAsked}
                  parent={parent}
                  starts={params.get("spec") === "issue" ? "issue" : "repo"}
                  open
                  onParent={(ref) => {
                    const { parent: _gone, ...rest } = trackerSettings;
                    setTrackerSettings(ref ? { ...rest, parent: ref } : rest);
                  }}
                />
              )}
              {source === "describe" && describing}
              {asksEpic && (
                <Checkbox
                  label="Create an epic for this goal, and add child work items"
                  checked={createEpic}
                  onChange={(e) => setCreateEpic(e.currentTarget.checked)}
                  data-testid="create-epic"
                />
              )}
              {offers(source, "plan_only") && <Checkbox
                label="Plan and decompose the work only. Don't build yet."
                checked={planOnly}
                onChange={(e) => setPlanOnly(e.currentTarget.checked)}
                data-testid="plan-only"
              />}
              <Group justify="flex-end">
                <Button rightSection={<IconArrowRight size={16} />} disabled={!madeReady} onClick={() => answer(3)}>Continue</Button>
              </Group>
            </Panel>
          )}

          {reached >= 4 && source && (
            <Panel n={4} question="How should it run?" answer={runsAnswer} open={open(4)} done={done(4) || reached >= 4} onEdit={() => go(4)}>
              {/* Written by Muxxy from the issues or the spec: shown here, where the goal is looked over before it is saved. */}
              {source !== "describe" && !watching && describing}
              {asksEpic && createEpic && (
                <Text size="sm" data-testid="creates-epic">Approving the plan creates an epic in {(trackerSettings.project ?? "").trim() || trackerTitle}, with the plan's tasks under it.</Text>
              )}
              {plansOnly && (
                <Text size="sm" data-testid="plans-only">{approvesItself(autonomy) ? "Muxxy approves the plan and creates the issues, then the goal stops." : "Approving the plan creates the issues, then the goal stops."} Nothing is built until you press Build this plan on the goal's page.</Text>
              )}
              <div>
                <Text size="sm" fw={500} mb={4}>How much Muxxy does without asking</Text>
                <AutonomyPicker label="How much Muxxy does without asking" value={autonomy} onChange={setAutonomy} />
              </div>
              {watching && (
                <NumberInput
                  label="Budget per month"
                  description="The most the goal spends in a month. It stops taking in issues when it reaches this."
                  required
                  prefix="$"
                  min={0}
                  decimalScale={2}
                  maw={260}
                  value={budget}
                  onChange={setBudget}
                  data-testid="watch-budget"
                />
              )}
              {offers(source, "start_after") && <StartAfter repos={chosen} value={startAfter} onChange={setStartAfter} onNames={setStartNames} />}
              {waits && <Text size="sm" data-testid="starts-when">{startsWhen(startAfter.map((id) => startNames[id] ?? id))}</Text>}
              {offers(source, "more") && <div>
                <UnstyledButton onClick={() => setMore((now) => !now)} aria-expanded={more} data-testid="more-settings">
                  <Group gap={6}>
                    {more ? <IconChevronDown size={16} /> : <IconChevronRight size={16} />}
                    <Text size="sm" fw={500}>More</Text>
                    <Text size="sm" c="dimmed" data-testid="more-line">{moreLine}</Text>
                  </Group>
                </UnstyledButton>
                <Collapse expanded={more}>
                  {more && <Stack gap="md" mt="sm">
                    <Switch
                      label="Adversarial plan review"
                      description="A second model looks for problems in the plan before you approve it, and the planner fixes the serious ones. This can add up to three more paid planning runs."
                      checked={reviews}
                      onChange={(event) => { reviewTouched.current = true; setReviews(event.currentTarget.checked); }}
                      data-testid="new-goal-plan-review"
                    />
                    <NumberInput
                      label="Budget"
                      description="Leave empty for no budget: each task still stops at its own spend limit."
                      prefix="$"
                      min={0}
                      decimalScale={2}
                      maw={260}
                      value={budget}
                      onChange={setBudget}
                    />
                    {budget !== "" && (
                      <NumberInput
                        label="Allowed overage"
                        description="How far over budget the goal may run before stopping. 0 stops exactly at the budget."
                        suffix="%"
                        min={0}
                        allowDecimal={false}
                        maw={260}
                        value={overage}
                        onChange={setOverage}
                      />
                    )}
                    <Group grow align="flex-start">
                      <NumberInput label="Priority" description="A goal with a higher number runs first." value={priority} onChange={setPriority} />
                      <NumberInput
                        label="Parallel tasks"
                        description={PARALLEL_HELP}
                        placeholder={systemParallel ? `System setting: ${systemParallel}` : "System setting"}
                        min={1}
                        max={systemParallel ?? undefined}
                        allowDecimal={false}
                        value={parallel}
                        onChange={setParallel}
                      />
                    </Group>
                    {source !== "issues" && !untracked && (
                      <LabelField
                        value={label}
                        onChange={setLabel}
                        repos={chosen}
                        source={readable ? issueSource : null}
                        required={false}
                        fieldProps={{ description: "Optional. If you leave it empty, the goal gets its own label for the issues it creates." }}
                      />
                    )}
                  </Stack>}
                </Collapse>
              </div>}
            </Panel>
          )}

          <IssuesPicker opened={picking} onClose={() => setPicking(false)} repos={chosen} chosen={refs} viaLabel={viaLabel} action="Use these issues" onPick={setRefs} source={issueSource} />

          {reached >= 4 && (
            <Stack gap="xs" maw={960}>
              <Text size="sm" c="dimmed" ta="right" data-testid="plan-note">
                {watching
                  ? "Start watching makes the goal active at once. Muxxy plans each issue as it comes in. Stop watching on the goal's page lets the goal finish what it holds and end."
                  : approvesItself(autonomy)
                  ? `${startLabel} starts the planner. At ${AUTONOMY[autonomy].label} Muxxy approves the plan itself${untracked ? "" : `, creates its issues in ${trackerTitle}`}${plansOnly ? " and stops there" : " and starts the tasks"}. Choose another level to approve the plan yourself.`
                  : `Save and plan starts the planner. The planned tasks then show on the goal's page, where you edit and approve them before any task runs${untracked ? "" : `. Nothing is created in ${trackerTitle} until you approve`}.`}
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
                  {notSaved.includes("add a model key first") && <Button component={Link} to="/settings" size="xs" mt={6}>Open Settings</Button>}
                  {!saver.failed && <Text size="sm" mt={4}>Nothing was created. Fix the problem above, then save again.</Text>}
                </Alert>
              )}
              {lacking && !shownError && <Text size="sm" c="dimmed" ta="right" data-testid="goal-lacking">{lacking}</Text>}
              {waits && <Text size="sm" c="dimmed" ta="right" data-testid="save-cannot-wait">{SAVE_CANNOT_WAIT}</Text>}
              <Group justify="flex-end">
                <Button variant="default" onClick={() => navigate(-1)}>Cancel</Button>
                {!watching && <Button type="submit" variant="default" leftSection={<IconDeviceFloppy size={16} />} loading={saver.busy && saver.by === "save"} disabled={(saver.busy && saver.by !== "save") || sender.busy || !!lacking || waits} onClick={() => (start.current = false)}>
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
