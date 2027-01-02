import { through } from "../connect/through";
import { draftingSince, planningElapsed } from "./planClock";
import { TicketText } from "../../components/TicketText";
import { useNow } from "../../clock";
import { speaking } from "../speech/SpeakButton";
import { useEffect, useMemo, useState, useRef } from "react";
import { readNow, useData } from "../../data";
import { Anchor, Badge, Button, Card, Checkbox, Code, Collapse, Group, List, Loader, Modal, Paper, Select, SegmentedControl, Stack, Switch, TagsInput, Text, TextInput, Textarea, UnstyledButton } from "@mantine/core";
import { IconCheck, IconChevronDown, IconChevronRight, IconEdit, IconPlus, IconRefresh, IconTrash } from "@tabler/icons-react";
import { Link, useSearchParams } from "react-router-dom";
import { groupingOf, groupsOf, inManyRepos, stageNumbers, type Grouping } from "./planGroups";
import { api, type Goal, type GoalPlan as Plan, type PlanDecision, type PlanDraft, type PlanItem } from "../../api";
import { ApiError, refusedAs } from "../../client";
import { OWN, goalSource, refLabel, trackerTitle } from "../trackers/refs";
import { SIGNED_ISSUES } from "./provenance";
import { Became, IssueDecisions, LeftOut, Names, OrderOfWork, planSentence, standings, tasksOf, type Stand } from "./PlanReview";
import { PlannedEarlier } from "./PlannedEarlier";
import { APPROVE_PLAN, FixFacts, REPLAN } from "./PlannerUpdates";
import { offeredByNeed } from "./needOwners";
import { ALL_DONE } from "./noTasks";
import { useGoalNeeds } from "../overview/needsYou";
import { may } from "./moves";
import { useUnsavedChanges } from "../../components/UnsavedChanges";
import { AiTyping } from "../../components/AiWriting";
import { ModelCall } from "../../components/ModelCall";
import { Said } from "../../components/Said";
import { ErrorAlert, ScrollFold, SectionTitle, SubTitle } from "../../components/ui";
import { ActionButton } from "../../components/ActionButton";
import { CommandButton } from "../../components/CommandButton";
import { buttonLabel, described } from "../../commands";
import { PLAN } from "./planCommands";
import { useAction, type Run } from "../../action";
import { sayEach } from "./sayEach";
import { PlanSteps } from "./PlanSteps";
import { dateTimeWithZone, durationWords } from "../../display";
import { Notice } from "../../components/Notice";

const CHECKS = /^##\s+acceptance checks\s*$/im;
// The one name of the link to the run that writes, or wrote, the plan shown.
const OPEN_RUN = "Open the planning run";

// The drafts with each one after the drafts it depends on, otherwise as given. A cycle is left as it stands:
// the planner names it among the plan's reasons.
export function inOrder(drafts: PlanDraft[]): PlanDraft[] {
  const byId = new Map(drafts.map((d) => [d.draft_id, d]));
  const placed: PlanDraft[] = [];
  const seen = new Set<string>();
  const place = (draft: PlanDraft) => {
    if (seen.has(draft.draft_id)) return;
    seen.add(draft.draft_id);
    for (const dep of draft.depends_on) if (byId.has(dep)) place(byId.get(dep)!);
    placed.push(draft);
  };
  drafts.forEach(place);
  return placed;
}

// The plan's tasks by stage, in the order the work can be done: the first stage waits for none of the plan's
// tasks, and each later one waits only on tasks in the stages before it. A task that waits on something the
// plan does not hold (an issue the goal already had) is placed by its other waits.
export function stagesOf(drafts: PlanDraft[]): PlanDraft[][] {
  const byId = new Map(drafts.map((d) => [d.draft_id, d]));
  const level = new Map<string, number>();
  const depth = (draft: PlanDraft, seen: Set<string>): number => {
    const known = level.get(draft.draft_id);
    if (known !== undefined) return known;
    // A cycle is the plan's own fault, said where the plan says why it cannot be approved: here it ends the walk.
    if (seen.has(draft.draft_id)) return 0;
    seen.add(draft.draft_id);
    const found = Math.max(-1, ...draft.depends_on.filter((dep) => byId.has(dep)).map((dep) => depth(byId.get(dep)!, seen))) + 1;
    level.set(draft.draft_id, found);
    return found;
  };
  const stages: PlanDraft[][] = [];
  for (const draft of drafts) (stages[depth(draft, new Set())] ??= []).push(draft);
  return stages.filter(Boolean);
}

// The most tasks a plan shows unfolded: past this they are counted by stage, and a stage opens to its tasks.
export const TASKS_SHOWN_UNFOLDED = 5;

// The plan's tasks as groups (by stage or by repo), each folded to its count: a plan of sixty tasks reads as a handful
// of lines, and a group opens to its tasks. A plan of a few tasks shows them all. Each group says the most it may spend.
function Stages({ drafts, saved, by, card, first }: { drafts: PlanDraft[]; saved: PlanDraft[]; by: Grouping; card: (draft: PlanDraft, index: number) => React.ReactNode; first?: string }) {
  const groups = useMemo(() => groupsOf(drafts, by, saved), [drafts, by, saved]);
  const stageOf = useMemo(() => stageNumbers(drafts), [drafts]);
  const few = drafts.length <= TASKS_SHOWN_UNFOLDED;
  const [open, setOpen] = useState<Set<string>>(new Set());
  const index = new Map(drafts.map((d, i) => [d.draft_id, i]));
  return (
    <Stack gap="sm" data-testid="plan-stages">
      {groups.map((group, n) => {
        const shown = few || open.has(group.key);
        const toggle = () => setOpen((now) => { const next = new Set(now); if (next.has(group.key)) next.delete(group.key); else next.add(group.key); return next; });
        return (
          <Paper key={group.key} withBorder radius="md" p="sm" data-testid={by === "stage" ? `plan-stage-${n + 1}` : `plan-repo-${group.name}`}>
            <UnstyledButton onClick={toggle} aria-expanded={shown} disabled={few} style={{ width: "100%" }}>
              <Group gap="xs" wrap="nowrap">
                {!few && (shown ? <IconChevronDown size={16} /> : <IconChevronRight size={16} />)}
                <Text fw={600} size="sm">{group.name}</Text>
                <Badge variant="light" tt="none" radius="sm">{group.drafts.length} task{group.drafts.length === 1 ? "" : "s"}</Badge>
                {by === "stage" && <Text size="sm" c="dimmed">{n === 0 ? first ?? "can start as soon as you approve" : `after stage ${n}`}</Text>}
                {group.limit && <Text size="sm" c="dimmed" data-testid="group-limit">up to {group.limit}</Text>}
              </Group>
            </UnstyledButton>
            <Collapse expanded={shown}>
              <Stack gap="sm" mt="sm">
                {shown && group.drafts.map((draft) => (
                  <div key={draft.draft_id}>
                    {by === "repo" && <Text size="xs" c="dimmed" mb={4}>Stage {stageOf.get(draft.draft_id)}</Text>}
                    {card(draft, index.get(draft.draft_id) ?? 0)}
                  </div>
                ))}
              </Stack>
            </Collapse>
          </Paper>
        );
      })}
    </Stack>
  );
}

// The choice between the two groupings, kept in the address as ?group=repo.
function GroupSwitch({ by, onChange }: { by: Grouping; onChange: (by: Grouping) => void }) {
  return (
    <SegmentedControl
      size="xs"
      value={by}
      onChange={(v) => onChange(v as Grouping)}
      data={[{ value: "stage", label: "By stage" }, { value: "repo", label: "By repo" }]}
      aria-label="Group the new tasks"
      data-testid="group-switch"
    />
  );
}

// A draft's body as two parts: what to build, and its acceptance checks, which the card sets apart.
export function splitBody(body: string): { text: string; checks: string | null } {
  const found = CHECKS.exec(body);
  if (!found) return { text: body.trim(), checks: null };
  return { text: body.slice(0, found.index).trim(), checks: body.slice(found.index + found[0].length).trim() };
}

// stand: where the task stands, for an approved plan (standings). One that has started shows that in place of "new".
function DraftCard({ draft, index, onEdit, onRemove, picked, onPick, stand }: { draft: PlanDraft; index: number; onEdit?: () => void; onRemove?: () => void; picked?: boolean; onPick?: (on: boolean) => void; stand?: Stand }) {
  const { text, checks } = splitBody(draft.body);
  // The body is written for the agent that does the task. It stays folded so the plan reads as a short list;
  // one click shows it.
  const [open, setOpen] = useState(false);
  return (
    <Card withBorder padding="md" data-testid={`draft-${draft.draft_id}`}>
      <Stack gap="xs">
        <Group justify="space-between" wrap="wrap" align="flex-start" gap="xs">
          <Group gap="xs" wrap="nowrap" style={{ flex: "1 1 280px", minWidth: 0 }}>
            {onPick && <Checkbox checked={!!picked} onChange={(e) => onPick(e.currentTarget.checked)} aria-label={`Select ${draft.draft_id}`} />}
            <Badge variant="light" radius="sm">{index + 1}</Badge>
            <Text fw={650}>{draft.title || "(no title)"}</Text>
            {!stand?.status && <Badge size="xs" variant="light" color="indigo" tt="none">new</Badge>}
          </Group>
          <Group gap="xs" wrap="wrap" justify="flex-end">
            <Code>{draft.draft_id}</Code>
            <Badge variant="outline" tt="none" radius="sm">{draft.repo}</Badge>
            {onEdit && <Button size="compact-xs" variant="subtle" leftSection={<IconEdit size={14} />} onClick={onEdit} aria-label={`Edit ${draft.draft_id}`}>Edit</Button>}
            {onRemove && <Button size="compact-xs" variant="subtle" color="red" leftSection={<IconTrash size={14} />} onClick={onRemove} aria-label={`Remove ${draft.draft_id}`}>Remove</Button>}
          </Group>
        </Group>
        <Became issues={stand?.issues ?? []} />
        <Group>
          <Anchor component="button" type="button" size="sm" aria-expanded={open} aria-label={`${open ? "Hide" : "Show"} the details of ${draft.draft_id}`} onClick={() => setOpen((v) => !v)}>
            {open ? "Hide details" : "Show details"}
          </Anchor>
        </Group>
        {open && text && <Text size="sm" style={{ whiteSpace: "pre-wrap" }}>{text}</Text>}
        {checks !== null ? (
          open && (
            <Paper withBorder p="xs">
              <Text size="sm" fw={600}>Acceptance checks</Text>
              <Text size="sm" ff="monospace" style={{ whiteSpace: "pre-wrap" }}>{checks || "(none listed)"}</Text>
            </Paper>
          )
        ) : (
          <Notice
            tone="ask"
            p="xs"
            action={onEdit ? <Button size="compact-xs" variant="default" onClick={onEdit} aria-label={`Edit ${draft.draft_id} to add its checks`}>Edit</Button> : { none: "beside" }}
          >
            No acceptance checks: the body needs a "## Acceptance checks" section.
          </Notice>
        )}
        {(draft.depends_on.length > 0 || draft.labels.length > 0) && (
          <Group gap="xs">
            <Names label={stand?.done ? "Waited on" : "Waits on"} names={draft.depends_on} />
            {draft.labels.map((label) => <Badge key={label} size="sm" variant="outline" color="gray" tt="none">{label}</Badge>)}
          </Group>
        )}
      </Stack>
    </Card>
  );
}

// An existing issue typed by hand: owner/repo#12 or a Jira key.
const TYPED_ISSUE = /^(?:[a-z]+:)?(?:[\w.-]+\/[\w.-]+#\d+|[A-Z][A-Z0-9]+-\d+)$/;

function DraftForm({ draft, isNew, repos, others, goal, onSave, onCancel }: {
  draft: PlanDraft;
  isNew: boolean;
  repos: string[];
  // The goal, whose tracker's open issues Waits on offers.
  goal: Goal;
  // The other drafts' ids, which this one may wait on.
  others: string[];
  onSave: (draft: PlanDraft) => void;
  onCancel: () => void;
}) {
  const [form, setForm] = useState(draft);
  // The goal tracker's open issues, the read the New goal form's picker shows: each repo's, newest first. null
  // until read; unreadable holds why when none could be.
  const open = useData(api.openIssues(goal.repos, goalSource(goal)));
  const listed = useMemo(
    () => (Array.isArray(open.data?.issues) ? [...open.data.issues].sort((a, b) => b.updated_at.localeCompare(a.updated_at)).map((i) => ({ ref: i.ref, title: i.title })) : null),
    [open.data],
  );
  const unreadable = listed ? null : open.data ? "the tracker sent no list of issues" : open.error;
  const [refused, setRefused] = useState<string | null>(null);
  // The ref a typed entry names among the listed issues, written with or without its tracker.
  const listedAs = (entry: string) => (listed ?? []).find((i) => i.ref === entry || refLabel(i.ref) === refLabel(entry))?.ref;
  const known = (entry: string) => others.includes(entry) || listedAs(entry) !== undefined;
  // Entries saved earlier that no draft or listed issue matches now.
  const gone = listed ? form.depends_on.filter((d) => !known(d)) : [];
  const idTaken = isNew && others.includes(form.draft_id.trim());
  const ok = /^[a-z0-9][a-z0-9-]{0,39}$/.test(form.draft_id.trim()) && !idTaken && form.title.trim() !== "";
  return (
    <Modal opened onClose={onCancel} title={isNew ? "Add a new task" : `Edit ${draft.draft_id}`} size="xl">
      <Stack gap="md">
        <Group grow align="flex-start">
          <TextInput
            label="Task id"
            description="A short name other tasks use to wait on this one: lowercase letters, digits and hyphens."
            disabled={!isNew}
            value={form.draft_id}
            error={idTaken ? "Another task has this id. Choose another." : undefined}
            onChange={(e) => setForm({ ...form, draft_id: e.currentTarget.value })}
          />
          <Select label="Repo" data={repos} value={form.repo} allowDeselect={false} onChange={(repo) => setForm({ ...form, repo: repo ?? form.repo })} />
        </Group>
        <TextInput label="Title" maxLength={200} value={form.title} onChange={(e) => setForm({ ...form, title: e.currentTarget.value })} />
        <Textarea
          label="Body"
          description='Write it in Markdown. List its checks under "## Acceptance checks", and the files or folders it changes on a "Paths:" line.'
          autosize
          minRows={8}
          maxRows={24}
          value={form.body}
          onChange={(e) => setForm({ ...form, body: e.currentTarget.value })}
          styles={{ input: { fontFamily: "var(--mantine-font-family-monospace)", fontSize: 13 } }}
        />
        <TagsInput
          label="Waits on"
          description={
            listed
              ? "Other new tasks' ids, or one of the goal's open issues."
              : "Other new tasks' ids, or an existing issue typed as owner/repo#12 or a Jira key."
          }
          data={[...others, ...(listed ?? []).map((i) => ({ value: i.ref, label: `${refLabel(i.ref)} ${i.title}` }))]}
          value={form.depends_on}
          error={
            refused ??
            (unreadable
              ? `The goal's open issues could not be read (${unreadable}). You can still type an issue as owner/repo#12 or a Jira key.`
              : gone.length
                ? `No longer a task or open issue of the goal: ${gone.join(", ")}. Remove ${gone.length === 1 ? "it" : "them"}.`
                : undefined)
          }
          onChange={(entries) => {
            const kept: string[] = [];
            const bad: string[] = [];
            for (const entry of entries) {
              if (form.depends_on.includes(entry) || others.includes(entry)) kept.push(entry);
              else if (listed) {
                const ref = listedAs(entry);
                if (ref) kept.push(ref);
                else bad.push(entry);
              } else if (TYPED_ISSUE.test(entry)) kept.push(entry);
              else bad.push(entry);
            }
            setRefused(bad.length ? `Not a task id or an open issue of the goal: ${bad.join(", ")}. Pick one from the list.` : null);
            setForm({ ...form, depends_on: [...new Set(kept)] });
          }}
        />
        <Group justify="flex-end">
          <Button variant="default" onClick={onCancel}>Cancel</Button>
          <Button disabled={!ok} onClick={() => onSave({ ...form, draft_id: form.draft_id.trim(), title: form.title.trim() })}>
            {isNew ? "Add" : "Keep the change"}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}

// A goal's plan, for a goal in planning: what its planning task made of the goal and the issues it already
// has. It shows what the planner says of the plan, the order its tasks can be worked in, its decision on each
// existing issue, and the new tasks it wrote. The operator edits any of it (each save is a new version), asks
// for a new plan with a note, or approves it, choosing whether the new tasks go to the goal's tracker. Nothing
// is created or run before that.
// How long the planner has been planning, said while it does: the wait is otherwise time with nothing shown.
export function planningFor(asked: string | null | undefined, now: number): string {
  return asked ? `Planning for ${durationWords(planningElapsed(asked, now))}. ` : "";
}

// How long the planner took over the plan shown, and how long that plan has waited for its approval. Only for
// a plan the planner made: an edited version's time is the operator's own.
export function plannedIn(plan: { source: string; created_at: string }, asked: string | null | undefined, drafting: boolean, now: number): string {
  if (drafting || plan.source !== "planned") return "";
  const made = Date.parse(plan.created_at);
  const waited = `waiting ${durationWords(now - made)} for your approval. `;
  if (!asked || Date.parse(asked) > made) return waited.replace(/^w/, "W");
  return `Planned in ${durationWords(made - Date.parse(asked))}, ${waited}`;
}

// Whether a plan's new tasks go to the goal's tracker when it is approved, or stay in the meta-harness. It
// starts as the planning configuration says, until the operator chooses the other for this plan. A later read
// of the configuration keeps their choice.
export function useTrackNewTasks(): [boolean, (track: boolean) => void] {
  const configured = useData(api.limits()).data?.track_new_tasks !== false;
  const [chosen, setChosen] = useState<boolean | null>(null);
  return [chosen ?? configured, setChosen];
}

// A list with what was taken out of it back where it was, and what changed since kept.
function withBack<T>(now: T[], before: T[], taken: string[], id: (one: T) => string): T[] {
  const kept = new Map(now.map((one) => [id(one), one]));
  return [
    ...before.flatMap((one) => kept.get(id(one)) ?? (taken.includes(id(one)) ? [one] : [])),
    ...now.filter((one) => !before.some((was) => id(was) === id(one))),
  ];
}

// An edit, or null when it is the saved version again: there is then nothing to save.
const unlessSaved = <T,>(edit: T[], saved: T[]): T[] | null => (JSON.stringify(edit) === JSON.stringify(saved) ? null : edit);

// embedded: the section is part of the Plan page, which draws the plan's decision and its changes itself: the
// section then shows the tasks alone, with no Approve or Plan again of its own. onShown: told each plan read.
export function GoalPlan({ goal, onApproved, embedded = false, onShown }: { goal: Goal; onApproved: () => void; embedded?: boolean; onShown?: (plan: Plan | null) => void }) {
  // An approval this page started, or found running: its tasks are being created, and the count is watched.
  const [watching, setWatching] = useState(false);
  // The plan, read through the store, which reads it again when it changes: at each step the planner takes on its
  // draft, and at each task an approval creates.
  const read = useData(api.goalPlan(goal.id));
  const shown = read.data;
  // A Plan again the goal's needs offer is drawn there, once (needOwners.ts).
  const needsHere = useGoalNeeds()(goal.id);
  // Where each issue stands now: the read the goal's page shares.
  const nowRead = useData(api.goalIssuesChecked(goal.id)).data?.issues;
  useEffect(() => onShown?.(shown), [shown, onShown]);
  // The drafts as edited here and not yet saved; null when they are the saved version's.
  const [edited, setEdited] = useState<PlanDraft[] | null>(null);
  // The decisions on the goal's issues as edited here and not yet saved; null when they are the saved version's.
  const [editedItems, setEditedItems] = useState<PlanItem[] | null>(null);
  // The new tasks checked for removal.
  const [picked, setPicked] = useState<string[]>([]);
  const [track, setTrack] = useTrackNewTasks();
  const [search, setSearch] = useSearchParams();
  const [editing, setEditing] = useState<{ draft: PlanDraft; isNew: boolean } | null>(null);
  const [asking, setAsking] = useState<"approve" | "replan" | null>(null);
  const [note, setNote] = useState("");
  // The plan's changes (save a version, undo a fix, plan again): one press at a time, and the one pressed shows
  // that it is busy and why it failed.
  const changing = useAction();
  const approver = useAction();
  // Why an approval this page watched stopped, as the plan says it: the approval's own send was answered.
  const [stopped, setStopped] = useState<string | null>(null);

  // Whether the planning task is drafting the plan.
  const drafting = !!shown?.planning_task_id;
  // Whether the plan's tasks may be edited here: not while the planner drafts them, and only by a person who may
  // change the goal (moves.ts), not a sysadmin reading another user's goal.
  const locked = drafting || !may(goal, "change");
  // Planning with no plan and no planning task yet: the task waits its turn (for a sandbox, say). The server
  // serves that as the decision's state, and the page looks again for the task.
  const waiting = shown?.decision?.state === "waiting";
  // YOLO stopped on the plan, and it waits for its owner. Nothing is at work on it.
  const yoloStopped = shown?.decision?.state === "stopped";
  // The clock the planning times are told by, new each second.
  const now = useNow();

  // An approval writes each new task to the tracker, which can outlast the browser's wait for an answer. So
  // the page does not wait on the answer: it reads the plan as each task is created, shows how many exist so far,
  // and ends when the goal has started or the approval says why it stopped.
  const approving = watching || !!shown?.approving;
  useEffect(() => {
    if (!watching || !shown) return;
    // The plan's decision says when it is no longer being decided: the goal started.
    if (shown.decision && !shown.decision.planning) {
      setWatching(false);
      setAsking(null);
      onApproved();
    } else if (!shown.approving && shown.approve_error) {
      setWatching(false);
      setStopped(`${shown.approve_error}. Approve again to continue: Muxxy skips the tasks it already created.`);
    }
  }, [watching, shown, onApproved]);

  const plan = shown?.plan ?? null;
  const drafts = useMemo(() => inOrder(edited ?? plan?.drafts ?? []), [edited, plan]);

  // The approval's send. A refusal throws, so the approval's dialog opens again and says beside its button why,
  // and that nothing changed.
  const approval = (tracked: boolean) => async (send: Run) => {
    setStopped(null);
    setWatching(true);
    try {
      await send(described(tracked ? PLAN.approve : PLAN.approve_untracked, { goal: goal.id }));
    } catch (err) {
      // No answer in time, or a refusal whose code says another approval is running (ApprovalRunning in
      // planner/plan_api.py): the approval goes on, and the count on this page is how it is followed.
      const running = !(err instanceof ApiError) || err.status >= 500 || refusedAs(err, "ApprovalRunning");
      if (running) return void readNow(api.goalPlan(goal.id));
      setWatching(false);
      setAsking("approve");
      throw err;
    }
  };
  const approveNow = (tracked: boolean) => approver.act(approval(tracked));

  // After a send that made a new version of the plan: the edits are in it, and the dialog that asked for it closes.
  function changed() {
    setEdited(null);
    setEditedItems(null);
    setAsking(null);
    setNote("");
  }

  const dirty = edited !== null || editedItems !== null;
  // Saves the edits as the plan's next version. A failed save throws, and the control that ran it says why.
  async function save(send: Run): Promise<boolean> {
    if (!dirty) return true;
    await send(api.savePlan(goal.id, edited ?? plan?.drafts ?? [], editedItems ?? undefined));
    changed();
    return true;
  }
  const unsaved = useUnsavedChanges({
    dirty,
    describe: `the plan of ${goal.title ?? "this goal"}, edited from version ${plan?.version ?? 0}`,
    save,
    discard: () => {
      setEdited(null);
      setEditedItems(null);
    },
  });

  // "Approve the plan" in the planner's panel opens this plan's approval, where its counts are said first,
  // and its "Plan again" opens this plan's; a fix accepted there makes a new version, read here at once.
  // The decision bar's Approve approves at once: its box already says what approving does, and holds the
  // tracker choice, which the event carries. A second "Approve and start" in a dialog asked the same twice.
  const ready = useRef<{ can: boolean; untracked: boolean; track: boolean }>({ can: false, untracked: false, track: true });
  useEffect(() => {
    const approve = (event: Event) => {
      const asked = (event as CustomEvent<{ track?: boolean } | undefined>).detail;
      const now = ready.current;
      // Not ready (still planning, unsaved changes, not valid): the dialog says why, and approves nothing.
      if (!now.can) return setAsking("approve");
      void approveNow(now.untracked ? false : asked?.track ?? now.track);
    };
    const replan = () => setAsking("replan");
    window.addEventListener(APPROVE_PLAN, approve);
    window.addEventListener(REPLAN, replan);
    return () => {
      window.removeEventListener(APPROVE_PLAN, approve);
      window.removeEventListener(REPLAN, replan);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [goal.id]);

  // Until the plan is read the section says so, under its own title: a spinner alone said nothing was there.
  if (!shown) {
    return (
      <>
        <SectionTitle>The plan</SectionTitle>
        {read.error ? (
          <ErrorAlert error={read.error} />
        ) : (
          <Group gap="xs" mb="md" role="status" data-testid="plan-reading">
            <Loader size="xs" />
            <Text size="sm">Reading the plan.</Text>
          </Group>
        )}
      </>
    );
  }
  const change = (next: PlanDraft[]) => setEdited(next);
  const base = edited ?? plan?.drafts ?? [];
  const picks = picked.filter((id) => base.some((d) => d.draft_id === id));
  // Removes tasks in one step, as an edit of the next version. Decisions that named them stop naming them. Returns what
  // undoes it: the tasks, the decision and the names are back, and an edit made since stays.
  const removeDrafts = (ids: string[], decided?: { ref: string; decision: PlanDecision }) => {
    change(base.filter((d) => !ids.includes(d.draft_id)));
    const was = editedItems ?? plan?.items ?? [];
    if (decided || was.some((i) => i.replaced_by.concat(i.depends_on).some((id) => ids.includes(id)))) {
      setEditedItems(
        was.map((i) => ({
          ...i,
          ...(decided && i.ref === decided.ref ? { decision: decided.decision } : {}),
          replaced_by: i.replaced_by.filter((id) => !ids.includes(id)),
          depends_on: i.depends_on.filter((id) => !ids.includes(id)),
        })),
      );
    }
    setPicked((was) => was.filter((id) => !ids.includes(id)));
    const savedDrafts = plan?.drafts ?? [];
    const savedItems = plan?.items ?? [];
    return () => {
      setEdited((now) => unlessSaved(withBack(now ?? savedDrafts, base, ids, (d) => d.draft_id), savedDrafts));
      setEditedItems((now) => unlessSaved(
        (now ?? savedItems).map((i) => {
          const before = was.find((one) => one.ref === i.ref);
          if (!before) return i;
          return {
            ...i,
            ...(decided && i.ref === decided.ref ? { decision: before.decision } : {}),
            replaced_by: withBack(i.replaced_by, before.replaced_by, ids, (id) => id),
            depends_on: withBack(i.depends_on, before.depends_on, ids, (id) => id),
          };
        }),
        savedItems,
      ));
    };
  };
  const pick = (id: string, on: boolean) => setPicked((was) => (on ? [...was, id] : was.filter((x) => x !== id)));
  // Whether the plan may be approved is its decision's: it offers Approve, as a button or beside a running review.
  // Unsaved edits on this page are the one thing it cannot know.
  const asks = shown.decision;
  // Whether the Plan tab's decision bar says the decision's sentence above this section: it does, except for a
  // YOLO goal's quiet plan, which has no decision bar (yolo.for_page).
  const barSays = embedded && !asks?.quiet;
  const offers = (action: string) => may(goal, "change") && !!asks && (asks.buttons.some((b) => b.action === action) || asks.link?.action === action);
  const canApprove = !!plan && offers("approve_plan") && !dirty && !drafting;
  // Why the plan can't be approved, in a person's words. The plan's own `invalid` is written for the planning
  // model, with its draft ids: it is shown only by a planner too old to serve the plain form.
  const reasons = plan ? plan.invalid_said ?? plan.invalid : [];
  // At YOLO Muxxy plans again by itself when a version can't be approved (planner/yolo.py).
  const muxxyReplans = shown.decision?.acts === "replan";
  const issues = plan?.issues ?? [];
  const items = editedItems ?? plan?.items ?? [];
  const tasks = tasksOf(base, items, issues);
  // Only an approved version's tasks have started: progress is where they stand now.
  const progress = plan && approvedHere(shown, plan.version) ? nowRead : undefined;
  const stands = standings(plan?.created, tasks, progress);
  // A goal with no tracker keeps every task in the meta-harness: there is nowhere else to put them.
  const untracked = (goal.tracker ?? "github") === OWN;
  const tracker = trackerTitle(goal.tracker ?? "github");
  ready.current = { can: canApprove, untracked, track };

  return (
    <>
      <SectionTitle
        right={
          !locked && (
            <Group gap="xs">
              <Button size="xs" variant="default" leftSection={<IconPlus size={14} />} onClick={() => setEditing({ draft: { draft_id: "", repo: goal.repos[0], title: "", body: "\n\n## Acceptance checks\n\n- ", labels: [], depends_on: [] }, isNew: true })}>
                Add a task
              </Button>
              {!embedded && offers("replan") && !offeredByNeed(needsHere, "replan") && <Button size="xs" variant="default" leftSection={<IconRefresh size={14} />} disabled={dirty} onClick={() => setAsking("replan")}>Plan again</Button>}
              {!embedded && offers("approve_plan") && <Button size="xs" color="teal" leftSection={<IconCheck size={14} />} disabled={!canApprove} onClick={() => setAsking("approve")}>Approve the plan</Button>}
            </Group>
          )
        }
      >
        {embedded ? "Tasks" : "The plan"}
      </SectionTitle>
      {unsaved.element}
      {!embedded && offers("approve_plan") && <LeftOut issues={issues} items={items} />}
      <ErrorAlert error={stopped ?? read.error} />
      {!plan && !!asks?.steps?.length && <PlanSteps steps={asks.steps} />}
      {/* An approval in progress says so in the page, where the plan is: a popup over it asked for nothing. Once the
          plan says it is approving, the Plan tab's decision bar above says how many tasks exist so far (barSays):
          said there once, not here too. */}
      {approving && !(barSays && shown.approving) && (
        <Notice tone="info" mb="md" title="Starting the goal" data-testid="approve-progress" role="status" action={{ none: "ends" }}>
          <Group gap="xs">
            <Loader size="xs" />
            <Text size="sm">
              {plan && plan.drafts.length > 0
                ? `Creating its tasks: ${plan.drafts.filter((d) => d.draft_id in (plan.created ?? {})).length} of ${plan.drafts.length} so far.`
                : "Starting its tasks."}
            </Text>
          </Group>
        </Notice>
      )}
      {waiting && (
        <Stack gap={2} mb="md" data-testid="plan-waiting">
          <AiTyping>AI is planning this goal</AiTyping>
          <Text size="sm" c="dimmed">{goal.standing?.reason ? <Said raw={goal.standing.reason} /> : "Waiting for the planning task to start."}</Text>
        </Stack>
      )}
      {/* Why YOLO stopped is the decision's sentence (planner/actions.py), said once: here only when no decision
          bar above says it. */}
      {yoloStopped && !barSays && (
        <Text size="sm" mb="md" data-testid="plan-stopped"><TicketText>{shown.decision?.says ?? ""}</TicketText></Text>
      )}
      {drafting && (
        // What the planner is doing is the decision's sentence (planner/actions.py): the run writing the plan, or
        // the step Muxxy is on once it ended. On the Plan tab the decision bar above says it (barSays).
        <Notice
          tone="info"
          mb="md"
          title={barSays ? undefined : shown.decision?.says}
          data-testid="plan-drafting"
          action={<Anchor component={Link} to={`/tasks/${shown.planning_task_id}`} size="sm">{OPEN_RUN}</Anchor>}
        >
          <Group gap="xs">
            <Loader size="xs" />
            <Text size="sm">
              {planningFor(draftingSince(shown), now)}
              {/* What happens next at the goal's autonomy, as its plan's decision says (planner/actions.py): a YOLO
                  goal plans again and approves its plan itself. */}
              <TicketText>{shown.decision?.note ?? ""}</TicketText>
            </Text>
          </Group>
        </Notice>
      )}
      {plan && (
        <Stack gap="md">
          <Stack gap={4}>
          {embedded ? (
            // On the plan itself the decision bar and the figures say where it stands: one quiet line names
            // the version and leads to the run that planned it.
            <Group gap="xs" data-testid="plan-version-line">
              <Text size="xs" c="dimmed">
                {[`Version ${plan.version}`, versionWhen(shown!, plan)].filter(Boolean).join(" · ")}
              </Text>
              {plan.task_id && <Anchor component={Link} to={`/tasks/${plan.task_id}`} size="xs">{OPEN_RUN}</Anchor>}
            </Group>
          ) : (
          <Group gap="sm">
            <Text size="sm">
              {plannedIn(plan, shown.planning_asked_at, drafting, now)}Version {plan.version}, {plan.source === "planned" ? "made by the planner" : plan.source === "suggested" ? (plan.created_by === "planner" ? "with the planner's own fix" : `the planner's fix, accepted by ${plan.created_by}`) : `edited by ${through(plan.created_by, plan.created_by_app)}`}, {dateTimeWithZone(plan.created_at)}.
              {base.length > 0 && <> Its new tasks will carry the label <Badge variant="outline" tt="none" radius="sm">{shown.label}</Badge></>}
            </Text>
            {plan.task_id && <Anchor component={Link} to={`/tasks/${plan.task_id}`} size="sm">{OPEN_RUN}</Anchor>}
          </Group>
          )}
          <ModelCall call={plan.provenance} />
          </Stack>
          {shown.applied_fix && !dirty && !embedded && !locked && (
            <Notice
              tone="info"
              title={`The planner fixed ${shown.applied_fix.fixes.length === 1 ? "a gap" : `${shown.applied_fix.fixes.length} gaps`} in its plan`}
              data-testid="plan-applied-fix"
              action={<CommandButton command={PLAN.undo_fix} given={{ goal: goal.id }} size="xs" variant="default" action={changing} doing="Undoing…" onDone={changed} />}
            >
              <FixFacts need={shown.applied_fix} />
            </Notice>
          )}
          {dirty && (
            <Notice
              tone="warning"
              title="Edits not saved yet"
              action={
                <>
                  <ActionButton size="xs" action={changing} doing="Saving…" run={save}>Save as version {plan.version + 1}</ActionButton>
                  <Button
                    size="xs"
                    variant="default"
                    onClick={() => {
                      setEdited(null);
                      setEditedItems(null);
                      setPicked([]);
                    }}
                  >
                    Discard
                  </Button>
                </>
              }
            >
              <Text size="sm">Saving makes version {plan.version + 1}. You can approve the plan once it is saved.</Text>
            </Notice>
          )}
          {/* While the planner writes a new version, the last one's problems are being fixed: nothing to read here. */}
          {!dirty && !drafting && !plan.already_done && reasons.length > 0 && (
            <Notice
              tone={muxxyReplans ? "info" : "error"}
              title={muxxyReplans ? "This version had problems. Muxxy is planning again." : "This plan can't be approved yet"}
              role="alert"
              data-testid="plan-invalid"
              action={muxxyReplans ? { none: "ends" } : offers("replan") ? <Button size="xs" variant="default" onClick={() => setAsking("replan")}>Ask for a new plan</Button> : { none: "elsewhere" }}
            >
              <List size="sm" spacing={2}>{reasons.map((reason) => <List.Item key={reason}>{reason}</List.Item>)}</List>
            </Notice>
          )}
          {tasks.length > 1 && !embedded && (
            <div>
              <SubTitle>The order of work</SubTitle>
              <OrderOfWork tasks={tasks} stands={stands} />
            </div>
          )}
          {issues.length > 0 && (
            <div>
              <SubTitle>The goal's issues</SubTitle>
              {/* Drawn afresh for each version, so a switch saved with the last one is no longer offered its Undo. */}
              <IssueDecisions key={plan.version} issues={issues} items={items} drafts={base} progress={progress} onChange={locked ? undefined : setEditedItems} onRemoveDrafts={locked ? undefined : removeDrafts} />
            </div>
          )}
          {(drafts.length > 0 || issues.length > 0) && !plan.already_done && (
            <div>
              <SubTitle>New tasks</SubTitle>
              {drafts.length === 0 && <Text size="sm" c="dimmed">None. The goal's existing issues cover the work.</Text>}
              {drafts.length > 1 && !locked && (
                <Group gap="sm" mb="xs">
                  <Checkbox
                    label="Select all"
                    checked={picks.length === drafts.length}
                    indeterminate={!!picks.length && picks.length < drafts.length}
                    onChange={(e) => setPicked(e.currentTarget.checked ? drafts.map((d) => d.draft_id) : [])}
                  />
                  <Button size="compact-xs" variant="subtle" color="red" leftSection={<IconTrash size={14} />} disabled={!picks.length} onClick={() => removeDrafts(picks)}>
                    {picks.length ? `Remove selected (${picks.length})` : "Remove selected"}
                  </Button>
                </Group>
              )}
            </div>
          )}
          {embedded ? (
            <ScrollFold count={drafts.length} what={`the ${drafts.length} tasks`}>
            {inManyRepos(drafts) && (
              <GroupSwitch
                by={groupingOf(search.get("group"), drafts)}
                onChange={(by) => setSearch((now) => { if (by === "repo") now.set("group", "repo"); else now.delete("group"); return now; }, { replace: true })}
              />
            )}
            <Stages
              drafts={drafts}
              saved={plan?.drafts ?? []}
              by={groupingOf(search.get("group"), drafts)}
              first={shown.decision?.starts}
              card={(draft, index) => (
                <DraftCard
                  key={draft.draft_id}
                  draft={draft}
                  index={index}
                  stand={stands.get(draft.draft_id)}
                  onEdit={locked ? undefined : () => setEditing({ draft, isNew: false })}
                  onRemove={locked ? undefined : () => change(base.filter((d) => d.draft_id !== draft.draft_id))}
                  picked={picks.includes(draft.draft_id)}
                  onPick={locked ? undefined : (on) => pick(draft.draft_id, on)}
                />
              )}
            />
            </ScrollFold>
          ) : (
            drafts.map((draft, index) => (
              <DraftCard
                key={draft.draft_id}
                draft={draft}
                index={index}
                stand={stands.get(draft.draft_id)}
                onEdit={locked ? undefined : () => setEditing({ draft, isNew: false })}
                onRemove={locked ? undefined : () => change(base.filter((d) => d.draft_id !== draft.draft_id))}
                  picked={picks.includes(draft.draft_id)}
                  onPick={locked ? undefined : (on) => pick(draft.draft_id, on)}
              />
            ))
          )}
          {/* A plan that finds every part done has nothing to add or plan again: the goal's need is to finish it. */}
          {plan.already_done && <Text size="sm" data-testid="plan-already-done">{ALL_DONE}</Text>}
          {!plan.already_done && drafts.length === 0 && issues.length === 0 && <Text size="sm" c="dimmed">The plan has no tasks. Add one, or ask for a new plan.</Text>}
        </Stack>
      )}
      {editing && (
        <DraftForm
          draft={editing.draft}
          isNew={editing.isNew}
          repos={goal.repos}
          goal={goal}
          others={[
            ...base.map((d) => d.draft_id).filter((id) => id !== editing.draft.draft_id || editing.isNew),
            ...items.filter((i) => i.decision === "keep").map((i) => i.ref),
          ]}
          onCancel={() => setEditing(null)}
          onSave={(draft) => {
            change(editing.isNew ? [...base, draft] : base.map((d) => (d.draft_id === draft.draft_id ? draft : d)));
            setEditing(null);
          }}
        />
      )}
      <Modal opened={asking === "approve" && !approving && !canApprove} onClose={() => setAsking(null)} title={drafting ? "Still planning" : "Not ready to approve"}>
        <Stack gap="md" data-testid="approve-not-yet">
          <Text size="sm">
            {drafting
              ? "I'm still writing this plan. It takes a few minutes, and this page shows it as soon as it is ready. Nothing to approve yet."
              : dirty
                ? "You have changes to this plan that are not saved. Save them as its next version, then approve."
                : plan
                  ? reasons.length ? `This plan can't be approved yet. ${reasons.join(" ")}` : asks?.says ?? "This plan can't be approved yet."
                  : "There is no plan to approve yet."}
          </Text>
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setAsking(null)}>Close</Button>
          </Group>
        </Stack>
      </Modal>
      {/* Only for the main goal page's own Approve, or after a refusal: the decision bar approves at once. */}
      <Modal opened={asking === "approve" && !approving && canApprove} onClose={() => setAsking(null)} title={stopped || approver.failed ? "The plan was not approved" : PLAN.approve.asks.title} size="lg">
        <Stack gap="md">
          <Text size="sm" data-testid="approve-says">
            {planSentence(base, items)} Then the goal starts, and each task produces a pull request, in the order shown.
          </Text>
          <LeftOut issues={issues} items={items} />
          {base.length > 0 && !untracked && (
            <Switch
              data-testid="approve-track"
              checked={track}
              onChange={(e) => setTrack(e.currentTarget.checked)}
              label={`Add the ${base.length === 1 ? "new task" : `${base.length} new tasks`} to ${tracker} as ${base.length === 1 ? "an issue" : "issues"}`}
              description={
                track
                  ? `Each becomes an issue there, with the label ${shown.label}. ${SIGNED_ISSUES}`
                  : `Off: the new tasks exist only in Muxxy. Nothing is written to ${tracker}.`
              }
            />
          )}
          {base.length > 0 && untracked && (
            <Text size="sm" c="dimmed">This goal has no issue tracker, so its tasks exist only in Muxxy.</Text>
          )}
          {stopped && <Notice tone="error" title="The plan was not approved" role="alert" data-testid="approve-error" action={{ none: "beside" }}><Text size="sm">{stopped}</Text></Notice>}
          <Group justify="flex-end" align="flex-start">
            <Button variant="default" onClick={() => setAsking(null)}>Not yet</Button>
            <ActionButton color="teal" action={approver} doing="Approving…" run={approval(untracked ? false : track)}>{PLAN.approve.asks.confirm}</ActionButton>
          </Group>
        </Stack>
      </Modal>
      <Modal opened={asking === "replan"} onClose={() => setAsking(null)} title="Ask for a new plan">
        <Stack gap="md">
          <Text size="sm">The new plan replaces this one.</Text>
          <Textarea label="Note for the planner" placeholder="What to do differently" autosize minRows={3} value={note} onChange={(e) => setNote(e.currentTarget.value)} {...speaking(note, setNote)} />
          <Group justify="flex-end" align="flex-start">
            <Button variant="default" onClick={() => setAsking(null)}>Cancel</Button>
            <ActionButton
              action={changing}
              doing="Asking…"
              run={async (send) => {
                await replanSaying(send, goal.id, note.trim());
                changed();
              }}
            >
              {buttonLabel(PLAN.replan)}
            </ActionButton>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}

// Whether the plan read is an approved version: the approval is of this version, or of one the planner does not name.
function approvedHere(shown: Plan | undefined, version: number): boolean {
  return !!shown?.approved_at && (shown.approved_version == null || shown.approved_version === version);
}

// Who approved the version and when, such as "Approved by Muxxy, Dec 18, 2026, 3:05 PM CST".
function approvalSaid(shown: Plan): string {
  return `Approved${shown.approved_by ? ` by ${through(shown.approved_by, shown.approved_by_app)}` : ""}, ${dateTimeWithZone(shown.approved_at!)}`;
}

// When the version was approved, or else saved. Nothing for one a planning run wrote whose call's time shows below it.
function versionWhen(shown: Plan, plan: NonNullable<Plan["plan"]>): string {
  if (approvedHere(shown, plan.version)) return approvalSaid(shown);
  return plan.source === "planned" && plan.provenance?.at ? "" : dateTimeWithZone(plan.created_at);
}

// An approved plan, kept readable on the goal's page: what the planner said of it, and, when asked for, what it
// decided for each issue and the new tasks it added. It is read only: the goal is running it.
// A plan nobody approved (the decision's not_approved: its goal was canceled or paused while it planned) shows
// the same way, read only, with no word of what approving did: the decision's sentence above it says why.
// Plan again is offered when the plan's decision offers it (planner/actions.py: an active or stalled goal's
// approved plan), and a Plan again pressed elsewhere on the page (REPLAN) opens the same dialog.
// onPlanAgain: called once the goal went back to planning; given where this section draws its own button.
export function ApprovedPlan({ goal, onPlanAgain }: { goal: Goal; onPlanAgain?: () => void }) {
  const shown = useData(api.goalPlan(goal.id)).data;
  // Where each issue stands now: the read the goal's page shares.
  const progress = useData(api.goalIssuesChecked(goal.id)).data?.issues;
  const [open, setOpen] = useState(true);
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  // Run by the dialog's Plan again: a failure throws, and the button says why beside it.
  const planAgain = async (send: Run) => {
    await replanSaying(send, goal.id, note.trim());
    setAsking(false);
    onPlanAgain?.();
  };
  // Only for a person who may change the goal (moves.ts): a sysadmin reading another user's goal reads its plan.
  const needsHere = useGoalNeeds()(goal.id);
  const replan = (may(goal, "change") && shown?.decision?.buttons.find((b) => b.action === "replan")) || null;
  useEffect(() => {
    if (!replan) return;
    const open = () => setAsking(true);
    window.addEventListener(REPLAN, open);
    return () => window.removeEventListener(REPLAN, open);
  }, [replan]);
  const plan = shown?.plan;
  const approved = shown?.approved_at ?? null;
  const by = shown?.approved_by ? ` by ${through(shown.approved_by, shown.approved_by_app)},` : "";
  if (!plan || (!approved && shown?.decision?.state !== "not_approved")) return null;
  const drafts = inOrder(plan.drafts);
  const items = plan.items ?? [];
  const issues = plan.issues ?? [];
  const kept = plan.tracked === false || (goal.tracker ?? "github") === OWN;
  const tasks = tasksOf(drafts, items, issues);
  const stands = standings(plan.created, tasks, approved ? progress : undefined);
  return (
    <Stack gap="sm" mb="md" data-testid="approved-plan">
      <Group gap="sm">
        <Text size="sm" c="dimmed">
          {approved ? `Plan version ${plan.version}, approved${by} ${dateTimeWithZone(approved)}. ${planSentence(drafts, items).replace("Approving this plan", "It")}` : `Plan version ${plan.version}.`}
          {approved && drafts.length > 0 && (kept ? " The new tasks exist only in Muxxy." : ` The new tasks are issues in ${trackerTitle(goal.tracker ?? "github")}.`)}
        </Text>
        {(issues.length > 0 || drafts.length > 0) && (
          <Button size="compact-sm" variant="subtle" onClick={() => setOpen(!open)} aria-expanded={open}>{open ? "Hide the plan" : "Show the plan"}</Button>
        )}
        {onPlanAgain && replan && !offeredByNeed(needsHere, "replan") && <Button size="compact-sm" variant="subtle" leftSection={<IconRefresh size={14} />} onClick={() => setAsking(true)}>{replan.label}</Button>}
        {/* The task that wrote this version: approval ends the goal's link to its planning task, and the plan keeps it. */}
        {plan.task_id && <Anchor component={Link} to={`/tasks/${plan.task_id}`} size="sm">{OPEN_RUN}</Anchor>}
      </Group>
      <ModelCall call={plan.provenance} />
      {approved && <LeftOut issues={issues} items={items} />}
      <Modal opened={asking} onClose={() => setAsking(false)} title={PLAN.replan.asks.title}>
        <Stack gap="md">
          <Text size="sm">
            Running tasks carry on. No new task starts until you approve the new plan.
          </Text>
          <Textarea label="Note for the planner" placeholder="What changed, or what to do differently" autosize minRows={3} value={note} onChange={(e) => setNote(e.currentTarget.value)} {...speaking(note, setNote)} />
          <Group justify="flex-end" align="flex-start">
            <Button variant="default" onClick={() => setAsking(false)}>Cancel</Button>
            <ActionButton doing="Asking…" run={planAgain}>{buttonLabel(PLAN.replan)}</ActionButton>
          </Group>
        </Stack>
      </Modal>
      {open && (
        <Stack gap="md">
          {tasks.length > 1 && <OrderOfWork tasks={tasks} stands={stands} />}
          <IssueDecisions issues={issues} items={items} drafts={drafts} progress={approved ? progress : undefined} />
          {drafts.map((draft, index) => <DraftCard key={draft.draft_id} draft={draft} index={index} stand={stands.get(draft.draft_id)} />)}
        </Stack>
      )}
      <PlannedEarlier goalId={goal.id} />
    </Stack>
  );
}

// Plan again with a note, saying why no planning run started when its start was refused: the note is saved as a
// change all the same, so the dialog closes.
export async function replanSaying(send: Run, goalId: string, note: string): Promise<Plan> {
  const answer = await send(described(PLAN.replan, { goal: goalId, words: note }));
  sayEach(answer.said);
  return answer;
}
