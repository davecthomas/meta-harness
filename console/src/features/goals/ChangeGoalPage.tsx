// Created by the meta-harness in run t-c6a75019b11a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ActionIcon, Alert, Anchor, Badge, Breadcrumbs, Button, Center, Group, Loader, Stack, Text, Textarea, TextInput, Title, VisuallyHidden } from "@mantine/core";
import { IconPencil } from "@tabler/icons-react";
import { api, goalTitle, type Goal, type Tracker } from "../../api";
import { aiWriting } from "../../components/AiWriting";
import { ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { useUnsavedChanges } from "../../components/UnsavedChanges";
import { useData } from "../../data";
import { speaking } from "../speech/SpeakButton";
import { NotSent, useAction, type Run } from "../../action";
import { CeilingRefused } from "./budget";
import { Failed } from "../../components/Failed";
import { moneyShort } from "../../display";
import { sayEach } from "./sayEach";
import { ImproveGoal } from "./ImproveGoal";
import { IssuesPicker } from "./IssuesPicker";
import { MadeOfStep } from "./steps/MadeOfStep";
import { RunsStep, inMore } from "./steps/RunsStep";
import { SourceStep } from "./steps/SourceStep";
import { SelfHealingSet } from "./steps/SelfHealingSet";
import { WhereStep } from "./steps/WhereStep";
import { changesOf } from "./steps/changed";
import { offers } from "./steps/sources";
import { useGoalForm, valuesOf } from "./steps/useGoalForm";
import { Refused, WhatHappens, useWhatHappens } from "./WhatHappens";
import type { IssueSource } from "../../api";
import type { GoalChange, GoalSave } from "./api";
import { may } from "./moves";
import { whoChanges } from "../../access";

// What a goal keeps once it is made: its source, its tracker and its settings, and these values. Its stop shows as
// Stop after, as New goal shows it, and no save sends it.
const LOCKED: ReadonlySet<string> = new Set(["source", "tracker", "spec", "createEpic", "stopAfter", "startAfter"]);
// A pull request goal keeps its pull request, its repo and its words: it plans nothing, so a change would only plan it.
const PULL_LOCKED: ReadonlySet<string> = new Set([...LOCKED, "pull", "repos", "description"]);
const NO_TRACKERS: Tracker[] = [];
const noop = () => undefined;
const sameSet = (a: string[], b: string[]): boolean => JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());

// The Change goal page: the four steps of New goal, filled from the goal and folded to their answers. The open step
// is in the address, as on New goal, so Back closes it. A goal that has ended shows no steps, and nor does one whose
// row offers its reader no change (moves.ts), such as another user's goal a sysadmin reads.
export function ChangeGoalPage() {
  const { goalId = "" } = useParams();
  const read = useData(api.goal(goalId));
  const goal = read.data;
  usePageTitle(goal ? `Change ${goalTitle(goal)}` : null, "Goal");
  if (!goal) {
    return read.error ? <><PageHeader title="Change goal" /><ErrorAlert error={read.error} next="Check your connection, then reload the page." /></> : <Center h={240}><Loader /></Center>;
  }
  if (goal.ended) return <Unchangeable goal={goal} says="This goal has ended. Reopen it on its page to change it." testId="goal-ended" />;
  // Who can change it, in the words the goal's page says it with (access.ts).
  if (!may(goal, "change")) return <Unchangeable goal={goal} says={whoChanges(goal)} testId="goal-not-yours" />;
  return <ChangeForm goal={goal} />;
}

function Trail({ goal }: { goal: Goal }) {
  return (
    <Breadcrumbs mb="sm" style={{ flexWrap: "wrap", minWidth: 0, maxWidth: "100%" }} styles={{ breadcrumb: { whiteSpace: "normal", minWidth: 0, maxWidth: "100%", overflowWrap: "anywhere" } }} data-testid="change-trail">
      <Anchor component={Link} to="/goals" size="sm">Goals</Anchor>
      <Anchor component={Link} to={`/goals/${goal.id}`} size="sm" style={{ overflowWrap: "anywhere", wordBreak: "break-word", minWidth: 0, maxWidth: "100%", whiteSpace: "normal" }}>{goalTitle(goal)}</Anchor>
      <Text size="sm">Change</Text>
    </Breadcrumbs>
  );
}

// A goal this page does not change, with why and the way to its page.
function Unchangeable({ goal, says, testId }: { goal: Goal; says: string; testId: string }) {
  return (
    <>
      <Trail goal={goal} />
      <Title order={1} size="h2" mb="lg">{goalTitle(goal)}</Title>
      <Alert color="gray" data-testid={testId}>
        <Text size="sm" mb={6}>{says}</Text>
        <Anchor component={Link} to={`/goals/${goal.id}`} size="sm">Open the goal's page</Anchor>
      </Alert>
    </>
  );
}

function ChangeForm({ goal }: { goal: Goal }) {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  // Which step is open lives in the address. Zero is none: every step starts folded.
  const step = Math.min(4, Math.max(0, Number(params.get("step")) || 0));
  function go(next: number) {
    const kept = new URLSearchParams(params);
    kept.set("step", String(next));
    setParams(kept);
  }

  const listed = useData(api.trackers());
  const trackers = useMemo<Tracker[]>(() => (listed.data?.trackers ?? NO_TRACKERS).filter((t) => t.configured), [listed.data]);
  const registered = useData(api.goalRepos());
  const repos = useMemo(() => (registered.data ?? []).map((x) => x.name), [registered.data]);
  const systemParallel = useData(api.limits()).data?.max_parallel ?? null;
  const form = useGoalForm(goal, { trackers });
  const { source, chosen, tracker, trackerSettings, label, refs, drop, statement, title, asked, viaLabel, text } = form;
  // The Self-healing system's card set everything but its budget per month and its level: its page shows what the
  // card set and offers those two, as New goal does, in the same steps.
  const selfHealing = source === "self_healing";
  const [editingTitle, setEditingTitle] = useState(false);
  // A link to a field under More opens More, so the field is drawn and can take focus.
  const field = params.get("field");
  const [more, setMore] = useState(() => field !== null && inMore(field, form.source, form.watching));
  const focused = useRef(false);
  useEffect(() => {
    if (focused.current || !field || !/^\w+$/.test(field) || step !== 4) return;
    const input = document.querySelector<HTMLElement>(`[data-field="${field}"]`);
    if (!input) return;
    focused.current = true;
    input.scrollIntoView?.({ block: "center" });
    input.focus();
  });
  const [picking, setPicking] = useState(false);
  const improver = useAction();
  const picker = useAction();
  // Muxxy's reason for each repo it picked, kept for the save to send as repo_reasons.
  const [reasons, setReasons] = useState<Record<string, string>>({});
  // The sentence the server gives when Muxxy finds no repo.
  const [noneSaid, setNoneSaid] = useState<string | null>(null);
  const pickAgain = () =>
    picker.act(async (run) => {
      const answer = await run(api.pickRepos(goal.id, statement));
      const picked = answer.repos;
      const names = Object.keys(picked);
      setNoneSaid(names.length ? null : (answer.said ?? null));
      if (!names.length) return;
      form.setChosen(names);
      setReasons(picked);
    });

  // The issues the goal holds now, which step 3 lists so the person can take one out. Unread, step 3 shows only
  // the issues being added.
  const holds = useData(api.goalIssuesChecked(goal.id)).data;
  const existing = useMemo(() => holds?.issues.map((i) => ({ ref: i.ref, title: i.title || i.ref })), [holds]);

  const trackersRead = listed.data !== null || listed.error !== null;
  const readable = trackersRead;
  const issueSource = useMemo<IssueSource | undefined>(() => (tracker ? { tracker, settings: trackerSettings } : undefined), [tracker, trackerSettings]);
  const parentAsked = asked.some((s) => s.name === "parent");
  const parent = parentAsked ? (trackerSettings.parent ?? "").trim() : "";
  // The epic's choice shows only when the goal set it, and it is locked.
  const asksEpic = parentAsked && !parent && offers(source, "epic") && goal.create_epic === true;

  const changes = changesOf(form, goal);
  // The change as the preview and the save take it, once the form differs from the goal. It is described when it
  // edits the description or says in words what should change.
  const change = useMemo<GoalChange | null>(
    () => (changes.any ? { repos: chosen, label: label.trim(), refs, drop, described: statement !== valuesOf(goal).statement || Boolean(text.trim()) } : null),
    [changes.any, chosen, label, refs, drop, statement, text, goal],
  );
  // What the save would do, the running tasks' choice, the close box and whether Save waits: the Save button and
  // its request read them.
  const whatHappens = useWhatHappens(goal.id, change);
  const trackerName = trackers.find((t) => t.scheme === tracker)?.title ?? tracker;
  const saver = useAction();
  const preview = whatHappens.preview.data;

  // Sends the whole change in one request: each setting that differs from the goal, Muxxy's repo reasons, the
  // picked issues, the described change and the choices the box asked for. A setting the goal keeps from its
  // creation is never sent.
  async function commit(run: Run): Promise<void> {
    if (!change || whatHappens.saveWaits) throw new NotSent("The change is not ready to save.", "Choose what happens to the running tasks, fix what the page says is wrong, then save again.");
    const was = valuesOf(goal);
    const fields: Record<string, unknown> = {};
    if (form.title.trim() && form.title.trim() !== was.title) fields.title = form.title.trim();
    if (statement !== was.statement) fields.statement = statement;
    if (label.trim() !== was.label.trim()) fields.label = label.trim() || null;
    if (!sameSet(chosen, was.chosen)) {
      fields.repos = chosen;
      const why = Object.fromEntries(Object.entries(reasons).filter(([repo]) => chosen.includes(repo)));
      if (Object.keys(why).length) fields.repo_reasons = why;
    }
    if (form.autonomy !== was.autonomy) fields.autonomy = form.autonomy;
    if (form.reviews !== was.reviews) fields.adversarial_review = form.reviews;
    if (String(form.budget) !== String(was.budget)) fields.max_usd = form.budget === "" ? null : String(form.budget);
    // Emptied, the overage goes back to Default overage for a new goal, once that is read; until then it stays.
    const overage = form.overage === "" ? form.overageDefault : Number(form.overage) || 0;
    if (overage !== null && String(overage) !== String(was.overage)) fields.budget_overage_percent = overage;
    if (String(form.priority) !== String(was.priority)) fields.priority = Number(form.priority) || 0;
    if (String(form.parallel) !== String(was.parallel)) fields.max_parallel = form.parallel === "" ? null : Number(form.parallel);
    const body: GoalSave = {
      fields,
      refs,
      drop,
      text: text.trim(),
      ...(whatHappens.running ? { running: whatHappens.running } : {}),
      close_not_started: whatHappens.closeIssues && Boolean(preview?.not_started.some((issue) => issue.created)),
    };
    const saved = await run(api.saveGoalChange(goal.id, body));
    // Each line is why no planning run started, or a step another system refused: the change is saved all the same.
    sayEach(saved.said);
    sayEach(saved.done?.errors);
  }

  const save = () =>
    saver.act(async (run) => {
      await commit(run);
      unsaved.release();
      navigate(`/goals/${goal.id}`);
    });
  const planAgain = preview?.plan === "now";
  const saveLabel = planAgain ? `Save and plan again${preview?.planning_usd ? ` (up to ${moneyShort(preview.planning_usd)})` : ""}` : "Save";

  const unsaved = useUnsavedChanges({
    dirty: changes.any,
    describe: `the goal "${goalTitle(goal).slice(0, 60)}"`,
    ownsQuery: true,
    save: async (run) => {
      await commit(run);
      return true;
    },
    discard: () => form.fromGoal(goal),
  });

  const moreLine = more ? "" : `budget, plan review, priority, parallel tasks, overage${source !== "issues" ? ", label" : ""}`;
  const describing = (
    <>
      <Textarea
        label="Description"
        description={source === "describe" ? "Ask for anything. The planner splits it into tasks." : "Edit it to change what the goal says."}
        autosize
        minRows={source === "describe" ? 4 : 2}
        value={statement}
        onChange={(e) => {
          form.setStatement(e.currentTarget.value);
          form.setStatementOwn(Boolean(e.currentTarget.value.trim()));
        }}
        {...aiWriting(improver.busy, statement, "AI is improving it")}
        {...speaking(statement, (next) => {
          form.setStatement(next);
          form.setStatementOwn(true);
        })}
        data-testid="description"
      />
      <ImproveGoal
        statement={statement}
        action={improver}
        context={{
          ...(title.trim() ? { title: title.trim() } : {}),
          repos: chosen,
          ...(tracker ? { tracker } : {}),
          ...(label.trim() ? { label: label.trim() } : {}),
          issues: refs.map((ref) => ({ ref })).slice(0, 200),
        }}
        onAccept={(next) => {
          form.setStatement(next);
          form.setStatementOwn(true);
        }}
      />
    </>
  );

  return (
    <>
      <Trail goal={goal} />
      <Group gap="xs" mb="xs" wrap="nowrap" data-testid="goal-title">
        {editingTitle ? (
          <>
            <VisuallyHidden><Title order={1}>{goalTitle(goal)}</Title></VisuallyHidden>
            <TextInput
              autoFocus
              size="lg"
              maxLength={80}
              aria-label="The goal's title"
              value={title}
              onChange={(e) => {
                form.setTitle(e.currentTarget.value);
                form.setTitleOwn(true);
              }}
              onBlur={() => setEditingTitle(false)}
              onKeyDown={(e) => e.key === "Enter" && setEditingTitle(false)}
              style={{ flex: 1, maxWidth: 720 }}
            />
          </>
        ) : (
          <Title order={1} size="h2" style={{ overflowWrap: "anywhere", minWidth: 0 }}>{title.trim() || goalTitle(goal)}</Title>
        )}
        {!editingTitle && !selfHealing && (
          <ActionIcon variant="subtle" aria-label="Change the goal's title" onClick={() => setEditingTitle(true)}>
            <IconPencil size={18} />
          </ActionIcon>
        )}
      </Group>
      <Group gap="sm" mb="lg">
        <Badge variant="light" color="orange">Changing this goal</Badge>
        <Text size="sm" c="dimmed">Open a step to change it. Nothing changes until you save.</Text>
      </Group>
      {unsaved.element}
      <Stack gap="sm">
        <SourceStep form={form} locked={source === "pull_request" ? PULL_LOCKED : LOCKED} open={step === 1} onEdit={() => go(1)} onChoose={noop} trackersRead={trackersRead} hasTracker />
        {!selfHealing && <WhereStep
          form={form}
          locked={source === "pull_request" ? PULL_LOCKED : LOCKED}
          open={step === 2}
          done
          changed={changes.where}
          onEdit={() => go(2)}
          onContinue={() => go(3)}
          ready
          offered={registered.data !== null ? repos : null}
          picksRepos={false}
          marks={{ removed: goal.repos.filter((r) => !chosen.includes(r)), added: chosen.filter((r) => !goal.repos.includes(r)) }}
          reasons={reasons}
          pickAgain={{ onPick: () => void pickAgain(), busy: picker.busy, failed: picker.failed, none: noneSaid }}
          trackers={trackers}
          onTracker={noop}
          onSettings={noop}
        />}
        {!selfHealing && <MadeOfStep
          form={form}
          locked={source === "pull_request" ? PULL_LOCKED : LOCKED}
          open={step === 3}
          done
          changed={changes.made}
          onEdit={() => go(3)}
          onContinue={() => go(4)}
          ready
          readable={readable}
          issueSource={issueSource}
          onPickIssues={() => setPicking(true)}
          trackers={trackers}
          onTracker={noop}
          onSettings={noop}
          parentAsked={parentAsked}
          parent={parent}
          asksEpic={asksEpic}
          specStarts="repo"
          describing={describing}
          asksChange
          existing={existing}
        />}
        <RunsStep
          form={form}
          locked={source === "pull_request" ? PULL_LOCKED : LOCKED}
          n={selfHealing ? 2 : 4}
          sets={selfHealing ? <SelfHealingSet title={goalTitle(goal)} label={goal.label ?? ""} tracker={goal.tracker ?? "github"} project={goal.tracker_settings?.project ?? ""} repo={goal.watch?.repos[0] ?? ""} /> : undefined}
          open={step === 4}
          done
          changed={changes.runs}
          onEdit={() => go(4)}
          describing={describing}
          asksEpic={asksEpic}
          more={more}
          onMore={() => setMore((now) => !now)}
          moreLine={moreLine}
          onReviewTouched={noop}
          systemParallel={systemParallel}
          readable={readable}
          issueSource={issueSource}
        />
        <IssuesPicker opened={picking} onClose={() => setPicking(false)} repos={chosen} chosen={refs} viaLabel={viaLabel} action="Use these issues" onPick={form.setRefs} source={issueSource} />
        {change && <WhatHappens state={whatHappens} repos={chosen} autonomy={form.autonomy} tracker={trackerName} />}
        {change && <Refused reasons={whatHappens.preview.data?.refused} />}
        <Group justify="flex-end" maw={960}>
          {planAgain && <Text size="sm" c="dimmed">One save, one new plan, however many steps you change.</Text>}
          <Button loading={saver.busy} disabled={!change || whatHappens.saveWaits} onClick={() => void save()}>{saveLabel}</Button>
          <Button variant="default" disabled={saver.busy} onClick={() => unsaved.confirm(() => navigate(`/goals/${goal.id}`))}>Cancel</Button>
        </Group>
        {saver.failed && (
          <Alert color="red" title="The goal was not changed" data-testid="goal-not-changed" maw={960}>
            <Failed failure={saver.failed} />
            <CeilingRefused said={saver.failed.said} />
          </Alert>
        )}
      </Stack>
    </>
  );
}
