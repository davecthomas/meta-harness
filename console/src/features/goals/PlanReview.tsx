import { useState } from "react";
import { Link } from "react-router-dom";
import { IssueLink, PrLink, StatusBadge } from "../../components/ui";
import { Anchor, Badge, Button, Card, Code, Group, MultiSelect, SegmentedControl, Stack, Text, TextInput } from "@mantine/core";
import { IconArrowRight } from "@tabler/icons-react";
import type { PlanDecision, PlanDraft, PlanItem } from "../../api";
import type { IssueProgress } from "./api";
import { Said } from "../../components/Said";
import { refLabel } from "../trackers/refs";
import { opening, reasonShown } from "./planReasons";
import { Notice } from "../../components/Notice";

// The parts of a goal's plan that are about the whole of it: what the planner says of it, the order its tasks
// can be worked in, and its decisions on the issues the goal already had. GoalPlan puts them on the page with
// the plan's new tasks and its actions.

export type PlanIssue = { ref: string; repo: string; title: string };

const DECISIONS: { value: PlanDecision; label: string }[] = [
  { value: "keep", label: "Run as it is" },
  { value: "split", label: "Split" },
  { value: "leave_out", label: "Leave out" },
];

// One task the plan runs: an issue it keeps, or a new task it wrote.
export interface PlanTask {
  // The name other tasks wait on it by: an issue's ref, or a new task's draft_id.
  key: string;
  title: string;
  kind: "issue" | "new";
  depends_on: string[];
}

// The tasks an approved plan would run, each after the ones it waits on, otherwise as given: the issues it
// keeps and its new tasks. A split issue and one left out run nothing, so they are not here.
export function tasksOf(drafts: PlanDraft[], items: PlanItem[], issues: PlanIssue[]): PlanTask[] {
  const titles = new Map(issues.map((i) => [i.ref, i.title]));
  const all: PlanTask[] = [
    ...items.filter((i) => i.decision === "keep").map((i) => ({ key: i.ref, title: titles.get(i.ref) ?? i.ref, kind: "issue" as const, depends_on: i.depends_on })),
    ...drafts.map((d) => ({ key: d.draft_id, title: d.title, kind: "new" as const, depends_on: d.depends_on })),
  ];
  const byKey = new Map(all.map((t) => [t.key, t]));
  const placed: PlanTask[] = [];
  const seen = new Set<string>();
  const place = (task: PlanTask) => {
    if (seen.has(task.key)) return;
    seen.add(task.key);
    for (const dep of task.depends_on) if (byKey.has(dep)) place(byKey.get(dep)!);
    placed.push(task);
  };
  all.forEach(place);
  return placed;
}

// A task's name as people read it: an issue by its key, a new task by its id.
export const taskName = (task: { key: string; kind: "issue" | "new" }) => (task.kind === "issue" ? refLabel(task.key) : task.key);

// The issues a plan's new task became once the plan was approved, in order: its one issue, or its parts, when it was too
// large for one run (planner/plans.py made_of, whose keys these are). None before then.
function madeOf(created: Record<string, string>, draftId: string): string[] {
  const parts: string[] = [];
  for (let ref = created[`${draftId}:part 1`]; ref; ref = created[`${draftId}:part ${parts.length + 1}`]) parts.push(ref);
  return parts.length ? parts : created[draftId] ? [created[draftId]] : [];
}

// An issue whose work has started or ended, so what the plan said would come of it no longer holds. Null for any other.
const begunOf = (now: IssueProgress | undefined): IssueProgress | null => (now && (now.task_id || now.shown === "closed") ? now : null);

// Where one of a plan's tasks stands now. status: the one status it shows, null while nothing has started: done once each
// issue it became is, else that of the first still going. issues: the ones a new task became; none for a kept issue.
export interface Stand {
  status: string | null;
  done: boolean;
  issues: IssueProgress[];
}

// Where each task of an approved plan stands, by its key. created: the issue each new task became, as the plan names
// it. progress: where each of the goal's issues stands now, given only for an approved plan.
export function standings(created: Record<string, string> | undefined, tasks: PlanTask[], progress: IssueProgress[] | undefined): Map<string, Stand> {
  const nowOf = new Map((progress ?? []).map((now) => [now.ref, now]));
  return new Map(tasks.map((task) => {
    const refs = task.kind === "issue" ? [task.key] : madeOf(created ?? {}, task.key);
    const issues = refs.map((ref) => nowOf.get(ref));
    const done = issues.length > 0 && issues.every((now) => now?.shown === "closed");
    const going = issues.map(begunOf).find((now) => now && now.shown !== "closed");
    const status = done ? "closed" : going?.shown ?? going?.task_status ?? null;
    return [task.key, { status, done, issues: task.kind === "new" ? issues.filter((now) => now !== undefined) : [] }];
  }));
}

// The issues a new task became, each with where its work stands once it has started or ended.
export function Became({ issues }: { issues: IssueProgress[] }) {
  return issues.map((now) => (
    <Group key={now.ref} gap="xs" data-testid={`plan-now-${now.ref}`}>
      <IssueLink issueRef={now.ref} mono size="sm" />
      {begunOf(now) && <Standing now={now} />}
    </Group>
  ));
}

// Where an issue's work stands: its status, its task and its pull request.
function Standing({ now }: { now: IssueProgress }) {
  const status = now.shown ?? now.task_status;
  return (
    <Group gap="xs">
      {status && <StatusBadge status={status} />}
      {now.task_id && <Anchor component={Link} to={`/tasks/${now.task_id}`} size="xs">Open the task</Anchor>}
      {now.pr_url && (
        <Group gap={4}>
          <Text size="xs" c="dimmed">Pull request</Text>
          <PrLink url={now.pr_url} size="xs" />
          {now.pr_state && <Text size="xs" c="dimmed">{now.pr_state}</Text>}
        </Group>
      )}
    </Group>
  );
}

// The order of work: each task with what it waits on, and how many can start at once. stands: where each task of an
// approved plan stands (standings). Once one has started, the line counts what is done, since what could start first is past.
export function OrderOfWork({ tasks, stands }: { tasks: PlanTask[]; stands: Map<string, Stand> }) {
  const keys = new Set(tasks.map((t) => t.key));
  const kinds = new Map(tasks.map((t) => [t.key, t.kind]));
  const first = tasks.filter((t) => !t.depends_on.some((dep) => keys.has(dep))).length;
  const done = tasks.filter((t) => stands.get(t.key)?.done).length;
  const said = tasks.some((t) => stands.get(t.key)?.status)
    ? `${done === tasks.length ? "All are done." : done ? `${done} done.` : "None is done yet."}${first === tasks.length ? "" : ` An arrow points to the task that ${done === tasks.length ? "waited" : "waits"}.`}`
    : first === tasks.length ? "None waits on another." : `${first} can start at once. Each of the rest waits on the tasks shown before its arrow.`;
  return (
    <Stack gap={4} data-testid="plan-order">
      <Text size="sm" c="dimmed">
        {tasks.length} {tasks.length === 1 ? "task" : "tasks"}. {said}
      </Text>
      {tasks.map((task, i) => {
        const after = task.depends_on.filter((dep) => keys.has(dep));
        return (
          <Group key={task.key} gap={6} wrap="nowrap">
            <Text size="xs" c="dimmed" w={18}>{i + 1}.</Text>
            {after.map((dep) => (
              <Group key={dep} gap={4} wrap="nowrap">
                <Code>{taskName({ key: dep, kind: kinds.get(dep) ?? "new" })}</Code>
                <IconArrowRight size={12} />
              </Group>
            ))}
            <Code fw={700}>{taskName(task)}</Code>
            <Text size="xs" lineClamp={1}>{task.title}</Text>
            {stands.get(task.key)?.status ? <StatusBadge status={stands.get(task.key)!.status!} /> : task.kind === "new" && <Badge size="xs" variant="light" color="indigo" tt="none">new</Badge>}
          </Group>
        );
      })}
    </Stack>
  );
}

// The issues the plan leaves out, each with its key, title and reason, so that whoever approves sees what will
// never run. Nothing when the plan leaves none out.
export function LeftOut({ issues, items }: { issues: PlanIssue[]; items: PlanItem[] }) {
  const titles = new Map(issues.map((i) => [i.ref, i.title]));
  const out = items.filter((i) => i.decision === "leave_out");
  if (!out.length) return null;
  return (
    <Stack gap={2} data-testid="plan-left-out">
      <Text size="sm" fw={600}>Left out, and will not run:</Text>
      {out.map((item) => (
        <Text key={item.ref} size="sm">
          <IssueLink issueRef={item.ref} /> {titles.get(item.ref) ?? item.ref}
          {reasonShown(item) && <Text span c="dimmed"> {"\u2013"} <Said raw={reasonShown(item)} /></Text>}
        </Text>
      ))}
    </Stack>
  );
}

// Names a plan gives and nobody changes here, each as a tag: what a task waits on, or what replaced an issue. A pick
// box that takes no pick would still say what to pick.
export function Names({ label, names }: { label: string; names: string[] }) {
  if (!names.length) return null;
  return (
    <Group gap="xs">
      <Text size="xs" c="dimmed">{label}</Text>
      {names.map((name) => <Badge key={name} size="sm" variant="dot" tt="none">{name}</Badge>)}
    </Group>
  );
}

// The plan's decision on each issue the goal already had: run it as it is, split it into new tasks, or leave it
// out, with the planner's reason. onChange: an operator changes one; absent, the decisions are only read.
export function IssueDecisions(props: {
  issues: PlanIssue[];
  items: PlanItem[];
  drafts: PlanDraft[];
  onChange?: (items: PlanItem[]) => void;
  // Removes new tasks from the plan, with the decisions' links to them, and returns what puts them back. Absent, no
  // removal is offered.
  onRemoveDrafts?: (ids: string[], decided?: { ref: string; decision: PlanDecision }) => () => void;
  // Where each issue stands now, for an approved plan (api.goalIssuesChecked). An issue that has started or ended shows
  // that state, its task and its pull request in place of the decision to run it, which is no longer to come, and the
  // planner's reason, true when it was written, moves under Details.
  progress?: IssueProgress[];
}) {
  const { issues, items, drafts, onChange, onRemoveDrafts, progress } = props;
  const nowOf = new Map((progress ?? []).map((p) => [p.ref, p]));
  // The tasks removed with an issue just switched away from Split: how many, and what undoes the switch.
  const [offer, setOffer] = useState<{ ref: string; count: number; undo: () => void } | null>(null);
  if (!issues.length) return null;
  const byRef = new Map(items.map((i) => [i.ref, i]));
  const set = (ref: string, change: Partial<PlanItem>) => onChange?.(items.map((i) => (i.ref === ref ? { ...i, ...change } : i)));
  const newTasks = drafts.map((d) => ({ value: d.draft_id, label: `${d.draft_id}: ${d.title}` }));
  // Each of these as it reads: a new task by its id and title, an issue by its key.
  const named = (keys: string[]) => keys.map((key) => newTasks.find((t) => t.value === key)?.label ?? refLabel(key));
  return (
    <Stack gap="xs" data-testid="plan-issues">
      {issues.map((issue) => {
        const item = byRef.get(issue.ref) ?? { ref: issue.ref, decision: "keep" as const, reason: "", depends_on: [], replaced_by: [] };
        // What it may wait on: the other issues the plan keeps, and the new tasks.
        const others = [
          ...items.filter((i) => i.ref !== issue.ref && i.decision === "keep").map((i) => ({ value: i.ref, label: refLabel(i.ref) })),
          ...newTasks,
        ];
        const now = !onChange && item.decision === "keep" ? nowOf.get(issue.ref) : undefined;
        const begun = begunOf(now);
        return (
          <Card key={issue.ref} withBorder padding="sm" data-testid={`plan-issue-${issue.ref}`} opacity={item.decision === "leave_out" ? 0.7 : 1}>
            <Stack gap="xs">
              <Group justify="space-between" wrap="wrap" gap="xs">
                <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
                  <IssueLink issueRef={issue.ref} mono size="sm" />
                  <Text size="sm" fw={600} lineClamp={1}>{issue.title}</Text>
                </Group>
                {onChange ? (
                  <SegmentedControl
                    size="xs"
                    aria-label={`What the plan does with ${refLabel(issue.ref)}`}
                    value={item.decision}
                    data={DECISIONS}
                    onChange={(decision) => {
                      // The tasks that replaced the issue go in the same edit, unless another issue's split uses them.
                      const free = (item.replaced_by ?? []).filter(
                        (id) => drafts.some((d) => d.draft_id === id) && !items.some((i) => i.ref !== issue.ref && i.decision === "split" && i.replaced_by.includes(id)),
                      );
                      const away = item.decision === "split" && decision !== "split";
                      if (away && onRemoveDrafts && free.length) {
                        const undo = onRemoveDrafts(free, { ref: issue.ref, decision: decision as PlanDecision });
                        setOffer({ ref: issue.ref, count: free.length, undo });
                      } else {
                        set(issue.ref, { decision: decision as PlanDecision });
                        setOffer(null);
                      }
                    }}
                  />
                ) : begun ? null : (
                  <Badge variant="light" tt="none" color={item.decision === "keep" ? "teal" : item.decision === "split" ? "indigo" : "gray"}>
                    {DECISIONS.find((d) => d.value === item.decision)?.label ?? item.decision}
                  </Badge>
                )}
              </Group>
              {offer?.ref === issue.ref && item.decision !== "split" && (
                <Notice
                  tone="warning"
                  data-testid={`plan-replaced-${issue.ref}`}
                  action={
                    <Button
                      size="compact-xs"
                      variant="default"
                      onClick={() => {
                        offer.undo();
                        setOffer(null);
                      }}
                    >
                      Undo
                    </Button>
                  }
                >
                  <Text size="sm">
                    {offer.count === 1 ? "Switching removes the 1 new task that replaced this issue." : `Switching removes the ${offer.count} new tasks that replaced this issue.`}
                  </Text>
                </Notice>
              )}
              {onChange ? (
                <TextInput size="xs" label={opening(item) || undefined} aria-label={`Why, for ${refLabel(issue.ref)}`} placeholder="Why" value={item.reason} onChange={(e) => set(issue.ref, { reason: e.currentTarget.value })} />
              ) : (
                reasonShown(item) && !begun && <Text size="sm" c="dimmed"><Said raw={reasonShown(item)} /></Text>
              )}
              {begun && (
                <Stack gap={4} data-testid={`plan-now-${issue.ref}`}>
                  <Standing now={begun} />
                  {reasonShown(item) && (
                    <details data-testid={`plan-details-${issue.ref}`}>
                      <summary style={{ cursor: "pointer", fontSize: "var(--mantine-font-size-xs)" }}>Details</summary>
                      <Text size="sm" c="dimmed">The planner wrote this when it made the plan: <Said raw={reasonShown(item)} /></Text>
                    </details>
                  )}
                </Stack>
              )}
              {item.decision === "split" && !onChange && <Names label="Replaced by" names={named(item.replaced_by)} />}
              {item.decision === "split" && onChange && (
                <MultiSelect
                  size="xs"
                  label="Replaced by these new tasks"
                  aria-label={`New tasks that replace ${refLabel(issue.ref)}`}
                  placeholder={newTasks.length ? "Pick the new tasks" : "Add the new tasks below first"}
                  data={newTasks}
                  value={item.replaced_by}
                  onChange={(replaced_by) => set(issue.ref, { replaced_by })}
                />
              )}
              {item.decision === "keep" && ((item.checks?.length ?? 0) > 0 || (item.paths?.length ?? 0) > 0) && (
                <Stack gap={2} data-testid={`plan-added-${issue.ref}`}>
                  <Text size="xs" fw={600}>Muxxy added</Text>
                  {(item.checks?.length ?? 0) > 0 && (
                    <Text size="xs" c="dimmed">Acceptance checks: {item.checks?.join("; ")}</Text>
                  )}
                  {(item.paths?.length ?? 0) > 0 && <Text size="xs" c="dimmed">Paths: {item.paths?.join(", ")}</Text>}
                </Stack>
              )}
              {item.decision === "keep" && !onChange && <Names label={now?.state === "closed" ? "Waited on" : "Waits on"} names={named(item.depends_on)} />}
              {item.decision === "keep" && onChange && (
                <MultiSelect
                  size="xs"
                  label="Waits on"
                  aria-label={`What ${refLabel(issue.ref)} waits on`}
                  placeholder="Nothing: it can start at once"
                  data={others}
                  value={item.depends_on}
                  onChange={(depends_on) => set(issue.ref, { depends_on })}
                />
              )}
            </Stack>
          </Card>
        );
      })}
    </Stack>
  );
}

// What approving the plan would do, in numbers.
export function planCounts(drafts: PlanDraft[], items: PlanItem[]): { kept: number; split: number; out: number; fresh: number } {
  const count = (decision: PlanDecision) => items.filter((i) => i.decision === decision).length;
  return { kept: count("keep"), split: count("split"), out: count("leave_out"), fresh: drafts.length };
}

const many = (n: number, one: string, more: string) => `${n} ${n === 1 ? one : more}`;

// The same, in a sentence for the approval: "Runs 3 of the goal's issues as they are, replaces 1 with new tasks, leaves 1 out, and adds 2 new tasks."
export function planSentence(drafts: PlanDraft[], items: PlanItem[]): string {
  const { kept, split, out, fresh } = planCounts(drafts, items);
  const parts = [];
  if (kept) parts.push(`runs ${kept} of the goal's issues as ${kept === 1 ? "it is" : "they are"}`);
  if (split) parts.push(`replaces ${many(split, "issue", "issues")} with new tasks`);
  if (out) parts.push(`leaves ${many(out, "issue", "issues")} out`);
  if (fresh) parts.push(`adds ${many(fresh, "new task", "new tasks")}`);
  if (!parts.length) return "Approving this plan runs nothing.";
  const text = parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts.at(-1)}` : parts[0];
  return `Approving this plan ${text}.`;
}
