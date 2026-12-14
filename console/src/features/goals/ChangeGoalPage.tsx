// Created by the meta-harness in run t-c6a75019b11a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ActionIcon, Alert, Anchor, Badge, Breadcrumbs, Button, Center, Group, Loader, Stack, Text, Textarea, TextInput, Title, VisuallyHidden } from "@mantine/core";
import { IconPencil } from "@tabler/icons-react";
import { api, goalTitle, type Goal, type Tracker } from "../../api";
import { aiWriting } from "../../components/AiWriting";
import { ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { useUnsavedChanges } from "../../components/UnsavedChanges";
import { useData } from "../../data";
import { speaking } from "../speech/SpeakButton";
import { useAction } from "../../action";
import { WhatHappens, type RunningChoice } from "./WhatHappens";
import { ImproveGoal } from "./ImproveGoal";
import { IssuesPicker } from "./IssuesPicker";
import { MadeOfStep } from "./steps/MadeOfStep";
import { RunsStep } from "./steps/RunsStep";
import { SourceStep } from "./steps/SourceStep";
import { WhereStep } from "./steps/WhereStep";
import { changesOf } from "./steps/changed";
import { offers } from "./steps/sources";
import { useGoalForm } from "./steps/useGoalForm";
import type { IssueSource } from "../../api";

// What a goal keeps once it is made: its source, its tracker and its settings, and these three values.
const LOCKED: ReadonlySet<string> = new Set(["source", "tracker", "spec", "createEpic", "planOnly", "startAfter"]);
const NO_TRACKERS: Tracker[] = [];
const noop = () => undefined;

// The Change goal page: the four steps of New goal, filled from the goal and folded to their answers. The open step
// is in the address, as on New goal, so Back closes it. A goal that has ended shows no steps.
export function ChangeGoalPage() {
  const { goalId = "" } = useParams();
  const read = useData(api.goal(goalId));
  const goal = read.data;
  usePageTitle(goal ? `Change ${goalTitle(goal)}` : null, "Goal");
  if (!goal) {
    return read.error ? <><PageHeader title="Change goal" /><ErrorAlert error={read.error} next="Check your connection, then reload the page." /></> : <Center h={240}><Loader /></Center>;
  }
  return goal.ended ? <Ended goal={goal} /> : <ChangeForm goal={goal} />;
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

function Ended({ goal }: { goal: Goal }) {
  return (
    <>
      <Trail goal={goal} />
      <Title order={1} size="h2" mb="lg">{goalTitle(goal)}</Title>
      <Alert color="gray" data-testid="goal-ended">
        <Text size="sm" mb={6}>This goal has ended. Reopen it on its page to change it.</Text>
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
  const { source, chosen, tracker, trackerSettings, label, refs, statement, title, asked, viaLabel } = form;
  const [editingTitle, setEditingTitle] = useState(false);
  const [more, setMore] = useState(false);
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

  const trackersRead = listed.data !== null || listed.error !== null;
  const readable = trackersRead;
  const issueSource = useMemo<IssueSource | undefined>(() => (tracker ? { tracker, settings: trackerSettings } : undefined), [tracker, trackerSettings]);
  const parentAsked = asked.some((s) => s.name === "parent");
  const parent = parentAsked ? (trackerSettings.parent ?? "").trim() : "";
  // The epic's choice shows only when the goal set it, and it is locked.
  const asksEpic = parentAsked && !parent && offers(source, "epic") && goal.create_epic === true;

  const changes = changesOf(form, goal);
  // What saving would do. The box shows once the form differs from the goal. It keeps the last answer on screen
  // while a new one is read.
  const described = form.statement !== goal.statement || form.text.trim() !== "";
  const preview = useData(changes.any ? api.changePreview(goal.id, { repos: chosen, label, refs, described }) : null, { keep: true });
  // The choices the box asks for. The Save button, in a later change, waits on mustWait and sends both.
  const [running, setRunning] = useState<RunningChoice>(null);
  const [closeThem, setCloseThem] = useState(true);
  const trackerName = trackers.find((t) => t.scheme === tracker)?.title ?? tracker;
  const unsaved = useUnsavedChanges({
    dirty: changes.any,
    describe: `the goal "${goalTitle(goal).slice(0, 60)}"`,
    ownsQuery: true,
    // Saving comes with the Save button, in a later change. Until then leaving can only keep editing or discard.
    save: async () => false,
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
        {!editingTitle && (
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
        <SourceStep form={form} locked={LOCKED} open={step === 1} onEdit={() => go(1)} onChoose={noop} trackersRead={trackersRead} hasTracker />
        <WhereStep
          form={form}
          locked={LOCKED}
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
        />
        <MadeOfStep
          form={form}
          locked={LOCKED}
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
        />
        <RunsStep
          form={form}
          locked={LOCKED}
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
        {changes.any && preview.data && (
          <WhatHappens
            preview={preview.data}
            reposChanged={preview.data.removed.length > 0 || preview.data.added.length > 0}
            repos={chosen}
            autonomy={form.autonomy}
            tracker={trackerName}
            running={running}
            onRunning={setRunning}
            close={closeThem}
            onClose={setCloseThem}
          />
        )}
        {changes.any && preview.error && <ErrorAlert error={preview.error} next="Change something or reload the page to try again." />}
        <Group justify="flex-end" maw={960}>
          <Button variant="default" onClick={() => unsaved.confirm(() => navigate(`/goals/${goal.id}`))}>Cancel</Button>
        </Group>
      </Stack>
    </>
  );
}
