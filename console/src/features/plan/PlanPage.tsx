import { useEffect, useState, type ReactNode } from "react";
import { Alert, Anchor, Badge, Button, Collapse, Group, List, Loader, Paper, Stack, Switch, Text, TextInput, Timeline, UnstyledButton } from "@mantine/core";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { type Goal, type GoalPlan as Plan, type PlanAsk, type PlanFinding, type PlanGlance, type PlanVersion } from "../../api";
import { planApi } from "./api";
import { covered } from "../../covered";
import { ErrorAlert, PageHeader, SectionTitle, when, usePageTitle } from "../../components/ui";
import { ApprovedPlan, GoalPlan, replanSaying, useTrackNewTasks } from "../goals/GoalPlan";
import { APPROVE_PLAN, FixFacts, REPLAN } from "../goals/PlannerUpdates";
import { EVENT_BY_DO } from "../goals/needActions";
import { ChooseIssues } from "../goals/NotReady";
import { OWN, trackerTitle } from "../trackers/refs";
import { ActionButton } from "../../components/ActionButton";
import { CommandButton } from "../../components/CommandButton";
import { described } from "../../commands";
import { PLAN } from "../goals/planCommands";
import { Failed } from "../../components/Failed";
import { Said } from "../../components/Said";
import { PartlyDone, useAction, type Action, type Run } from "../../action";
import type { Send } from "../../client";
import { useData } from "../../data";
import { usdShort } from "../../money";

// The plan's page. A plan is what the operator decides on before any work starts, so it has a page of its own,
// laid out for that decision: what is being asked, with its buttons; a few figures; what changed and why, as
// counts; the questions still open; the tasks; and the versions it has had. Everything on it helps the
// decision and costs as little reading as the decision allows.

// What each state of a plan is called on its chip.
const STATE_NAMES: Record<PlanAsk["state"], string> = {
  none: "No plan",
  waiting: "Waiting to start",
  stopped: "Waiting for you",
  choosing: "Waiting for your choice",
  drafting: "Drafting",
  improving: "Being revised",
  fix_waiting: "A fix is waiting",
  incomplete: "Not finished",
  cannot_approve: "Cannot be approved",
  asks: "Needs your answer",
  ready: "Ready to approve",
  approved: "Approved",
  not_approved: "Not approved",
};
const STATE_COLORS: Partial<Record<PlanAsk["state"], string>> = { ready: "teal", approved: "teal", cannot_approve: "red", asks: "orange", incomplete: "yellow", fix_waiting: "yellow", choosing: "yellow", stopped: "yellow" };

// What a review's state is called beside its title.
const REVIEW_STATES: Record<string, { label: string; color: string }> = {
  running: { label: "Running", color: "blue" },
  done: { label: "Done", color: "teal" },
  partial: { label: "Stopped early", color: "yellow" },
  failed: { label: "Did not finish", color: "red" },
  canceled: { label: "Canceled", color: "gray" },
};

// The most of a list shown before it is counted: a person deciding reads a few, never a page.
export const SHOWN_BEFORE_COUNTING = 5;

// What each of the decision's buttons says while it runs. Approving, planning again and raising the budget open a
// dialog or a page, so they are busy only for the press.
const DOING: Record<PlanAsk["buttons"][number]["action"], string> = {
  approve_plan: "Opening…",
  replan: "Opening…",
  raise_budget: "Opening…",
  accept_fix: "Saving…",
  dismiss_fix: "Saving…",
  fix_findings: "Starting the fix…",
  review_plan: "Asking for the review…",
};

// Sends each in turn, so one press settles every open one: a plan with seven of them asked for seven presses.
// When one fails after others went through, the failure says how many did and what to press for the rest.
async function each(run: Run, sends: Send<unknown>[], again: string): Promise<void> {
  let done = 0;
  try {
    for (const one of sends) {
      await run(one);
      done += 1;
    }
  } catch (err) {
    throw done ? new PartlyDone(err, `${done} of ${sends.length} went through. Press ${again} again for the rest.`) : err;
  }
}

// The one thing the plan asks now, in a sentence or two, beside the buttons that answer it: the first is the
// recommended one. The service decides what it says and offers; this draws it. It stays in view as the page
// scrolls, so the decision is never more than a glance away. action: the plan's one press at a time, shared by
// every control in the box, so the one pressed shows it is busy and why it failed, and the others wait.
export function DecisionBar({ decision, onAct, action, gaps = [], extra, onSend, onDismissGap, onDismissAllGaps, planningUsd, choices, choose }: { decision: PlanAsk; choose?: ReactNode; onAct: (chosen: PlanAsk["buttons"][number]["action"], run: Run) => Promise<unknown> | unknown; action?: Action; gaps?: string[]; extra?: ReactNode; onSend?: (gap: string, answer: string, run: Run) => Promise<unknown>; onDismissGap?: (gap: string, run: Run) => Promise<unknown>; onDismissAllGaps?: (gaps: string[], run: Run) => Promise<unknown>; planningUsd?: string | null; choices?: Record<string, string[]> }) {
  const working = decision.state === "drafting" || decision.state === "improving" || !!decision.acts;
  // A plan that waits on a question shows it, with its answers, though it offers no button of its own.
  const weigh = decision.buttons.length > 0 || decision.state === "asks" ? gaps : [];
  const weighFirst = weigh.length > 0 || !!extra;
  // The sentence that nothing needs the reader is left out when the ask already says it.
  const waits = /nothing (else )?needs you|no (answer|decision) is needed/i.test(decision.says) ? "" : "Nothing needs you until this finishes.";
  const buttons = (
    <Group gap="xs">
      {decision.buttons.map((button, i) => (
        <ActionButton key={button.action + button.label} color={i === 0 ? "teal" : undefined} variant={i === 0 ? "filled" : "default"} action={action} doing={DOING[button.action]} run={(run) => onAct(button.action, run)}>
          {button.label}
        </ActionButton>
      ))}
      {/* A way through that is not the recommended course: a button like the others, never the filled one. */}
      {decision.link && <ActionButton variant="default" action={action} doing={DOING[decision.link.action]} run={(run) => onAct(decision.link!.action, run)}>{decision.link.label}</ActionButton>}
      {decision.state === "choosing" && choose}
    </Group>
  );
  // In a row, the sentence takes the room the buttons leave. In a column, a flex basis would be a height: the
  // sentence then sat in a tall empty box.
  const says = (
    <Group gap="sm" wrap="nowrap" style={weighFirst ? undefined : { flex: "1 1 320px" }}>
      {working && <Loader size="sm" />}
      <Stack gap={2}>
        <Text size="lg" fw={600} lh={1.35} data-testid="plan-decision-says">{decision.says}</Text>
        {/* While the planner or its reviewer works, nothing is asked: the page follows it as it goes. */}
        {working && (waits || decision.link) && (
          <Text size="sm" c="dimmed" data-testid="plan-decision-waits">
            {waits}{waits && decision.link ? " " : ""}{decision.link ? `${decision.link.label} skips the rest of the check.` : ""}
          </Text>
        )}
      </Stack>
    </Group>
  );
  // What to weigh before deciding is part of the decision: it is in this one box, over the buttons, so it is
  // read before they are reached. With nothing to weigh, the sentence and the buttons share a line.
  return (
    // Kept in view as the page scrolls only while it is one line: a taller box would cover what is read under it.
    <Paper withBorder p="md" radius="md" shadow="sm" data-testid="plan-decision" style={weighFirst ? undefined : { position: "sticky", top: "var(--app-shell-header-height, 72px)", zIndex: 5 }}>
      {!weighFirst ? (
        <Group justify="space-between" wrap="wrap" gap="md">{says}{buttons}</Group>
      ) : (
        <Stack gap="sm">
          {says}
          {weigh.length > 0 && <OpenQuestions gaps={weigh} action={action} onSend={onSend} onDismiss={onDismissGap} onDismissAll={onDismissAllGaps} planningUsd={planningUsd} choices={choices} />}
          {extra}
          <Group justify="flex-end">{buttons}</Group>
        </Stack>
      )}
    </Paper>
  );
}

// The plan's figures in one line under the decision: what it may spend, how many tasks and where, how many can
// start at once. Big tiles broke the read from the decision to what the decision is about.
export function Glance({ glance }: { glance: PlanGlance }) {
  const repos = glance.repos.length === 1 ? glance.repos[0].split("/").pop()! : `${glance.repos.length} repos`;
  const known = glance.may_spend_usd !== null;
  const over = known && !!glance.budget_usd && Number(glance.may_spend_usd) > Number(glance.budget_usd);
  const budget = !glance.budget_usd ? "" : over ? `, more than your ${usdShort(glance.budget_usd)} budget` : ` of your ${usdShort(glance.budget_usd)} budget`;
  const parts = [
    `${glance.tasks} task${glance.tasks === 1 ? "" : "s"}${glance.unsized ? ` (${glance.unsized} with no size yet)` : ""} in ${repos}`,
    known ? `may spend up to ${usdShort(glance.may_spend_usd)}${budget}` : `the spend limit shows once every task has a size${glance.budget_usd ? `; your budget is ${usdShort(glance.budget_usd)}` : ""}`,
    ...(glance.can_start === null ? [] : [`${glance.can_start} can start right away`]),
  ];
  return (
    <Text size="sm" c={over ? "red" : "dimmed"} data-testid="plan-glance">{parts.join(" · ")}</Text>
  );
}

const KINDS: [string, string][] = [["added", "added"], ["removed", "removed"], ["reordered", "reordered"], ["changed", "changed"], ["reworded", "reworded"]];

// Whether the plan's changes since the version it is compared with are the review's own fixes: the review then
// says what they changed, and no part of the page repeats it.
export function reviewMadeTheChanges(plan: Plan): boolean {
  return !!plan.review && plan.review.counts.fixed > 0 && !plan.suggestion && !plan.applied_fix && !!plan.changes;
}

// What the review's fixes changed about the plan, as a sentence for the end of the review's own: " Fixing them
// reworded 1 task." Empty when the changes are not the review's.
export function changedByReview(plan: Plan): string {
  if (!reviewMadeTheChanges(plan)) return "";
  const diff = plan.changes?.diff ?? {};
  const parts = KINDS.filter(([kind]) => (diff[kind] ?? []).length > 0).map(([kind, word]) => `${word} ${diff[kind].length}`);
  if (!parts.length) return "";
  const tasks = KINDS.reduce((n, [kind]) => n + (diff[kind] ?? []).length, 0);
  return ` The fix${(plan.review?.counts.fixed ?? 0) === 1 ? "" : "es"} ${parts.join(", ")} task${tasks === 1 ? "" : "s"}.`;
}

// The work the plan leaves for later, one line each. A goal is built a few tasks at a time, so a person who
// reads a plan of five tasks for a large goal sees here that the rest is planned next. Nothing for a plan that
// names none.
export function LaterWork({ lines }: { lines: string[] }) {
  if (!lines.length) return null;
  return (
    <div data-testid="plan-later-work">
      <SectionTitle>Planned after these tasks</SectionTitle>
      <Paper withBorder p="md" radius="md">
        <Stack gap={4}>
          {lines.map((line) => <Text key={line} size="sm"><Said raw={line} inline /></Text>)}
        </Stack>
      </Paper>
    </div>
  );
}

// What changed about the plan and why: the reasons first, then a count for each kind of change. A count opens
// to its tasks. Never a line for each task, which is what nobody reads.
export function WhatChanged({ plan }: { plan: Plan }) {
  const [open, setOpen] = useState<string | null>(null);
  // A fix that waits is shown by what accepting it would change. With none, the plan is shown against the
  // version it is compared with, and a fix the planner applied gives the reasons.
  const waiting = plan.suggestion ?? null;
  const fix = waiting ?? plan.applied_fix ?? null;
  const changes = waiting ? null : plan.changes ?? null;
  if (!fix && !changes) return null;
  const diff = (waiting ? waiting.diff : changes?.diff) ?? {};
  const kinds = KINDS.filter(([kind]) => (diff[kind] ?? []).length > 0);
  const since = waiting ? undefined : changes?.from_version ?? plan.applied_fix?.from_version;
  return (
    <div data-testid="plan-what-changed">
      <SectionTitle>{since ? `What changed since version ${since}` : "What the fix would change"}</SectionTitle>
      <Paper withBorder p="md" radius="md">
        <Stack gap="sm">
          {fix && fix.fixes.length > 0 && (
            <div>
              <Text size="sm" c="dimmed" mb={4}>{plan.applied_fix ? "The planner fixed" : "The planner's fix would solve"}</Text>
              <FixFacts need={{ fixes: fix.fixes, changes: [] }} />
            </div>
          )}
          {kinds.length > 0 && (
            <Group gap={6} data-testid="plan-change-counts">
              {kinds.map(([kind, word]) => (
                <UnstyledButton key={kind} onClick={() => setOpen(open === kind ? null : kind)} aria-expanded={open === kind} data-testid={`plan-change-${kind}`}>
                  <Badge variant={open === kind ? "filled" : "default"} tt="none" radius="sm" size="lg" style={{ cursor: "pointer" }}>
                    {diff[kind].length} {word}
                  </Badge>
                </UnstyledButton>
              ))}
            </Group>
          )}
          {kinds.length === 0 && fix && <FixFacts need={{ fixes: [], changes: fix.changes }} />}
          <Collapse expanded={open !== null}>
            <List size="sm" spacing={2} data-testid="plan-change-list">
              {(open ? diff[open] ?? [] : []).map((task) => <List.Item key={task.id}>{task.title}</List.Item>)}
            </List>
          </Collapse>
          {plan.applied_fix && (
            <Group>
              <UndoFix goalId={plan.goal_id} />
            </Group>
          )}
        </Stack>
      </Paper>
    </div>
  );
}

function UndoFix({ goalId }: { goalId: string }) {
  return <CommandButton command={PLAN.undo_fix} given={{ goal: goalId }} size="xs" variant="default" doing="Undoing…" />;
}

// The name the review switch's press goes by, so its failure shows under it and not beside a button.
const REVIEW_SETTING = "review-setting";

const KIND_NAMES: Record<string, string> = { missing_step: "Missing work", order: "Order", size: "Size", repo: "Repo", check: "Checks", risk: "Risk", scope: "Scope" };

// One problem the review left open, as a card: what is wrong, the change that would settle it, the tasks it
// names, and the two ways to settle it here. Fixing all of them at once is the decision bar's first button.
function FindingCard({ finding, action, onDismiss }: { finding: PlanFinding; action: Action; onDismiss: (run: Run) => Promise<unknown> }) {
  return (
    <Paper withBorder p="sm" radius="md" data-testid="plan-finding">
      <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm">
        <Stack gap={4} style={{ flex: "1 1 320px" }}>
          <Group gap={6}>
            {finding.kind && <Badge variant="light" color="red" tt="none" radius="sm">{KIND_NAMES[finding.kind] ?? finding.kind}</Badge>}
            {finding.tasks.map((task) => <Badge key={task} variant="outline" tt="none" radius="sm">{task}</Badge>)}
          </Group>
          <Text size="sm">{finding.says}</Text>
          {finding.change && <Text size="sm">To fix it: {finding.change}</Text>}
        </Stack>
        <ActionButton size="xs" variant="default" action={action} doing="Dismissing…" run={onDismiss}>Not a problem</ActionButton>
      </Group>
    </Paper>
  );
}

// The plan's adversarial review: a second model's attempt to find what is wrong with the plan. One line says
// what it found; only the problems still open are shown in full, and past a few they are grouped by kind. What
// the planner fixed and what was only advice are counts that open.
export function ReviewPart({ plan, goal, onChanged, openInDecision = false }: { plan: Plan; goal: Goal; onChanged: () => void; openInDecision?: boolean }) {
  const [open, setOpen] = useState<string | null>(null);
  const action = useAction();
  const review = plan.review ?? null;
  // Which findings are which, and what the section offers, are the plan's decision's (planner/actions.py).
  const decision = plan.decision;
  const planning = !!decision?.planning;
  // Each send changes the goal or its plan, and the page showing this part is told (onChanged).
  const change = async (run: Run, sent: Send<unknown>) => {
    await run(sent);
    onChanged();
  };
  // The switch is no button, so it shows its own press as busy, and its failure under it.
  const setting = action.by === REVIEW_SETTING;
  if (!planning && !review) return null;
  const findings = review?.findings ?? [];
  const groups = decision?.findings ?? { blocking: [], advice: [], fixed: [] };
  const pick = (ids: string[]) => findings.filter((f) => ids.includes(f.id));
  const still = pick(groups.blocking);
  const advice = pick(groups.advice);
  const fixed = pick(groups.fixed);
  const reviewButton = decision?.review_button ?? null;
  const kinds = [...new Set(still.map((f) => f.kind || "other"))];
  const grouped = still.length > SHOWN_BEFORE_COUNTING;
  // Said with no model id: a person reads what the review found, not which model read the plan.
  const said = !review
    ? "This plan has not been reviewed by a second model."
    : review.state === "running"
      ? "A second model is reviewing the plan now."
      : review.state === "canceled" && findings.length > 0
        ? `The plan review was canceled. It recorded ${findings.length} problem${findings.length === 1 ? "" : "s"}${review.version !== plan.plan?.version ? ` in version ${review.version} of the plan` : ""}.`
        : review.state === "failed" && review.started === false && review.summary
        // It could not start: why, and what to do about it, as the planner recorded them.
        ? `The plan review did not start: ${review.summary.replace(/\.?\s*$/, ".")}`
        : review.state === "failed" || review.state === "canceled"
        ? "The plan review did not finish, so this plan has not been reviewed."
        : review.counts.found === 0
          ? "The plan review looked for problems and found none."
          : `The plan review found ${review.counts.found} problem${review.counts.found === 1 ? "" : "s"}: ${review.counts.fixed} fixed, ${review.counts.open} open${review.state === "partial" ? ". It stopped before it finished" : ""}.${changedByReview(plan)}`;
  const lists: [string, string, PlanFinding[]][] = [["fixed", `${fixed.length} fixed`, fixed], ["advice", `${advice.length} suggestion${advice.length === 1 ? "" : "s"}`, advice]];
  return (
    <div data-testid="plan-review">
      <SectionTitle
        right={
          planning && (
            <Group gap="md">
              <Stack gap={2} data-testid="plan-review-setting">
                <Switch
                  size="xs"
                  label="Review this goal's plans"
                  checked={!!goal.adversarial_review}
                  disabled={action.busy}
                  aria-busy={(action.busy && setting) || undefined}
                  onChange={(event) => {
                    const on = event.currentTarget.checked;
                    void action.act((run) => change(run, planApi.setPlanReview(goal.id, on)), REVIEW_SETTING);
                  }}
                />
                {setting && action.failed && <Failed failure={action.failed} />}
              </Stack>
              {reviewButton && (
                <CommandButton command={PLAN.review} given={{ goal: goal.id }} label={reviewButton.label} size="xs" variant="default" action={action} doing="Asking for the review…" onDone={onChanged} />
              )}
            </Group>
          )
        }
      >
        <Group gap="xs" component="span" display="inline-flex" align="center">
          Adversarial review
          {/* Where the review stands, at a glance, beside its name. */}
          {review && <Badge variant="light" color={REVIEW_STATES[review.state]?.color ?? "gray"} tt="none" radius="sm" data-testid="plan-review-state">{REVIEW_STATES[review.state]?.label ?? review.state}</Badge>}
        </Group>
      </SectionTitle>
      <Stack gap="sm">
        <Text size="sm" data-testid="plan-review-says">{said}</Text>
        {/* Open findings are in the decision's box when the decision is about them: not said twice. */}
        {!openInDecision && !grouped && still.map((f) => <FindingCard key={f.id} finding={f} action={action} onDismiss={(run) => change(run, planApi.dismissPlanFinding(goal.id, f.id))} />)}
        {!openInDecision && grouped && (
          <Group gap={6} data-testid="plan-finding-kinds">
            {kinds.map((kind) => (
              <UnstyledButton key={kind} onClick={() => setOpen(open === kind ? null : kind)} aria-expanded={open === kind}>
                <Badge variant={open === kind ? "filled" : "light"} color="red" tt="none" radius="sm" size="lg" style={{ cursor: "pointer" }}>
                  {KIND_NAMES[kind] ?? "Other"}: {still.filter((f) => (f.kind || "other") === kind).length}
                </Badge>
              </UnstyledButton>
            ))}
          </Group>
        )}
        {!openInDecision && grouped && open && kinds.includes(open) && still.filter((f) => (f.kind || "other") === open).map((f) => <FindingCard key={f.id} finding={f} action={action} onDismiss={(run) => change(run, planApi.dismissPlanFinding(goal.id, f.id))} />)}
        {(fixed.length > 0 || advice.length > 0) && (
          <Group gap={6}>
            {lists.filter(([, , items]) => items.length > 0).map(([key, label]) => (
              <UnstyledButton key={key} onClick={() => setOpen(open === key ? null : key)} aria-expanded={open === key} data-testid={`plan-review-${key}`}>
                <Badge variant={open === key ? "filled" : "default"} tt="none" radius="sm" style={{ cursor: "pointer" }}>{label}</Badge>
              </UnstyledButton>
            ))}
          </Group>
        )}
        <Collapse expanded={open === "fixed" || open === "advice"}>
          <List size="sm" spacing={4} data-testid="plan-review-list">
            {(open === "fixed" ? fixed : open === "advice" ? advice : []).map((f) => (
              // One size and one color: what was wrong, then what settles it, read as one sentence after another.
              <List.Item key={f.id}>{f.says}{f.change ? ` ${f.change}` : ""}</List.Item>
            ))}
          </List>
        </Collapse>
      </Stack>
    </div>
  );
}

// What only the operator can settle, a few at most in view.
// With onSend and onDismiss, each item has "Fine as planned" and "Change it", which opens an answer field.
export function OpenQuestions({ gaps, action, onSend, onDismiss, onDismissAll, planningUsd, choices }: { gaps: string[]; action?: Action; onSend?: (gap: string, answer: string, run: Run) => Promise<unknown>; onDismiss?: (gap: string, run: Run) => Promise<unknown>; onDismissAll?: (gaps: string[], run: Run) => Promise<unknown>; planningUsd?: string | null; choices?: Record<string, string[]> }) {
  const [all, setAll] = useState(false);
  if (!gaps.length) return null;
  const shown = all ? gaps : gaps.slice(0, SHOWN_BEFORE_COUNTING);
  // What the planner says could change the decision, as a short list under one line, inside the decision's own
  // box and over its buttons (DecisionBar). Not every one is a question, so it is not called that.
  return (
    <Alert color="yellow" variant="light" p="sm" title="Read these before you decide" data-testid="plan-questions">
      <List size="sm" spacing={4}>
        {/* Keyed by the question, so an answer typed on one stays when another is dismissed. */}
        {shown.map((gap) => (
          <List.Item key={gap}>
            {gap}
            {onSend && onDismiss && <QuestionActions gap={gap} action={action} onSend={onSend} onDismiss={onDismiss} planningUsd={planningUsd} options={choices?.[gap]} />}
          </List.Item>
        ))}
      </List>
      {gaps.length > shown.length && <Anchor component="button" size="sm" mt={4} onClick={() => setAll(true)}>Show the other {gaps.length - shown.length}</Anchor>}
      {onDismissAll && gaps.length > 1 && (
        <Group justify="flex-end" mt={6}>
          <ActionButton size="xs" color="teal" variant="light" action={action} doing="Saving…" run={(run) => onDismissAll(gaps, run)}>All fine as planned</ActionButton>
        </Group>
      )}
    </Alert>
  );
}

// What an operator does about one open question. The planner has usually decided something and said so, so the
// answer most often is yes: one press settles it. Typing is asked of nobody.
// - When the planner offered answers (options), each is a button. The first is what the plan does now, and
//   pressing it settles the question as planned. Any other plans again with that answer.
// - With none offered, "Fine as planned" settles it.
// "Something else" (or "Change it") opens the answer field for an operator who wants what no button says.
function QuestionActions({ gap, action, onSend, onDismiss, planningUsd, options }: { gap: string; action?: Action; onSend: (gap: string, answer: string, run: Run) => Promise<unknown>; onDismiss: (gap: string, run: Run) => Promise<unknown>; planningUsd?: string | null; options?: string[] }) {
  // While another of the plan's controls runs, the buttons that only open or close the answer field wait too.
  const busy = !!action?.busy;
  const [changing, setChanging] = useState(false);
  const [answer, setAnswer] = useState("");
  const text = answer.trim();
  const offered = options && options.length >= 2 ? options : null;
  const again = planningUsd ? ` (up to ${usdShort(planningUsd)})` : "";
  if (!changing) {
    return (
      <Stack gap={2} mt={4}>
        <Group gap="xs" wrap="wrap" data-testid="question-answers">
          {offered ? (
            <>
              <ActionButton size="xs" color="teal" variant="light" action={action} doing="Saving…" run={(run) => onDismiss(gap, run)}>{offered[0]}, as planned</ActionButton>
              {offered.slice(1).map((option) => (
                <ActionButton key={option} size="xs" variant="default" action={action} doing="Sending…" run={(run) => onSend(gap, option, run)}>{option}</ActionButton>
              ))}
            </>
          ) : (
            <ActionButton size="xs" color="teal" variant="light" action={action} doing="Saving…" run={(run) => onDismiss(gap, run)}>Fine as planned</ActionButton>
          )}
          <Button size="xs" variant="default" disabled={busy} onClick={() => setChanging(true)}>{offered ? "Something else" : "Change it"}</Button>
        </Group>
        {offered && <Text size="xs" c="dimmed">If you pick any answer but the first, the planner writes the plan again{again}.</Text>}
      </Stack>
    );
  }
  return (
    <Group gap="xs" mt={4} wrap="wrap" align="flex-end">
      <TextInput size="xs" style={{ flex: "1 1 220px" }} aria-label={`What to change: ${gap}`} placeholder="What you want instead" autoFocus value={answer} onChange={(event) => setAnswer(event.currentTarget.value)} />
      <ActionButton size="xs" variant="default" action={action} disabled={!text} doing="Sending…" run={(run) => onSend(gap, text, run)}>
        {`Send to the planner${again}`}
      </ActionButton>
      <Button size="xs" variant="subtle" color="gray" disabled={busy} onClick={() => { setChanging(false); setAnswer(""); }}>Cancel</Button>
    </Group>
  );
}

const MADE_BY: Record<string, string> = { planned: "The planner wrote it", suggested: "The planner fixed it", edited: "Edited" };

// The plan's versions, newest first: who or what made each, and how many tasks it had.
export function History({ versions }: { versions: PlanVersion[] }) {
  if (versions.length < 2) return null;
  return (
    <div data-testid="plan-history">
      <SectionTitle>History</SectionTitle>
      <Timeline bulletSize={14} lineWidth={2}>
        {[...versions].reverse().map((v) => (
          <Timeline.Item key={v.version} title={<Text size="sm" fw={600}>Version {v.version}</Text>}>
            <Text size="sm" c="dimmed">
              {MADE_BY[v.source] ?? v.source}{v.source === "edited" ? ` by ${v.created_by}` : ""} · {v.tasks} task{v.tasks === 1 ? "" : "s"} · {when(v.created_at)}
              {v.stopped_at ? ` · stopped at its ${v.stopped_at} limit` : ""}
            </Text>
          </Timeline.Item>
        ))}
      </Timeline>
    </div>
  );
}

// The plan, laid out for its decision: what it asks with its buttons, its figures, what changed, its review,
// its open questions and its tasks. The goal's page shows this while the goal is planned, so the operator reads
// the plan where they land; the plan's own page shows it too, with its versions. onApproved: the plan was
// approved, and the goal is running its tasks now. onChanged: the goal changed (a review, a fix).
export function PlanBody({ goal, onApproved, onChanged }: { goal: Goal; onApproved: () => void; onChanged: () => void }) {
  const goalId = goal.id;
  const navigate = useNavigate();
  const planRead = useData(planApi.goalPlan(goalId));
  const plan = planRead.data ?? null;
  const action = useAction();
  const [track, setTrack] = useTrackNewTasks();

  const read = !planRead.loading;
  const error = planRead.error;

  // A link from another page can ask for the approval or for Plan again on arrival (`?do=`): done once the
  // plan's section is listening, then taken off the address so a reload does not do it again. Another `do`
  // (the goal page's own, such as the budget) is left for its page.
  const [search, setSearch] = useSearchParams();
  const asked = search.get("do");
  const ready = !!plan;
  useEffect(() => {
    if (!asked || !ready) return;
    const name = EVENT_BY_DO[asked];
    if (name !== APPROVE_PLAN && name !== REPLAN) return;
    const timer = window.setTimeout(() => {
      window.dispatchEvent(new CustomEvent(name));
      setSearch((now) => { now.delete("do"); return now; }, { replace: true });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [asked, ready, setSearch]);

  // Each control runs its sends through the plan's one action (`action`): one press at a time, since each changes
  // the plan, with the one pressed busy and its failure beside it.
  const dismissFinding = (id: string) => (run: Run) => run(planApi.dismissPlanFinding(goalId, id));
  const sendAnswer = (gap: string, answer: string, run: Run) => replanSaying(run, goalId, `About ${gap}: ${answer}`);
  // The questions are the plan's, so they show only once it is read, with its version.
  const version = plan?.plan?.version;
  const dismissGap = async (gap: string, run: Run) => {
    if (version !== undefined) await run(planApi.dismissPlanGap(goalId, version, gap));
  };
  const dismissAllGaps = async (gaps: string[], run: Run) => {
    if (version !== undefined) await each(run, gaps.map((g) => planApi.dismissPlanGap(goalId, version, g)), "All fine as planned");
  };

  const act = async (chosen: PlanAsk["buttons"][number]["action"], run: Run) => {
    // Approving and planning again open the plan section's own dialogs, which say what each will do first.
    if (chosen === "approve_plan") return void window.dispatchEvent(new CustomEvent(APPROVE_PLAN, { detail: { track } }));
    if (chosen === "replan") return void window.dispatchEvent(new CustomEvent(REPLAN));
    if (chosen === "raise_budget") return void navigate(`/goals/${goalId}?do=budget`);
    const command = chosen === "review_plan" ? PLAN.review : chosen === "fix_findings" ? PLAN.fix_findings : chosen === "accept_fix" ? PLAN.accept_fix : PLAN.dismiss_fix;
    await run(described(command, { goal: goalId }));
  };

  const decision = plan?.decision;
  const planning = !!decision?.planning;
  // Whether the plan's new tasks go to the goal's tracker: chosen in the decision box, over Approve, since it
  // is part of what approving does. Its default is the deployment's (Configuration, Planning).
  const newTasks = plan?.plan?.drafts?.length ?? 0;
  const tracked = (goal.tracker ?? "github") !== OWN;
  const approving = !!decision?.buttons.some((b) => b.action === "approve_plan");
  const trackChoice = planning && approving && tracked && newTasks > 0 ? (
    <Switch
      data-testid="approve-track"
      checked={track}
      onChange={(event) => setTrack(event.currentTarget.checked)}
      label={`Add the ${newTasks === 1 ? "new task" : `${newTasks} new tasks`} to ${trackerTitle(goal.tracker ?? "github")} as ${newTasks === 1 ? "an issue" : "issues"}`}
    />
  ) : undefined;
  const blocking = decision?.findings?.blocking ?? [];
  const openFindings = (plan?.review?.findings ?? []).filter((f) => blocking.includes(f.id));
  const aboutFindings = !!decision?.buttons.some((b) => b.action === "fix_findings") && openFindings.length > 0;
  const reviewFirst = !!decision?.review_first;
  const review = plan?.plan ? (
    <ReviewPart
      plan={plan}
      goal={goal}
      openInDecision={aboutFindings}
      onChanged={onChanged}
    />
  ) : null;
  // A review the goal asked for that did not finish is part of the decision: said in its box, over Approve,
  // with the button that runs it again.
  const again = decision?.review_again ?? null;
  const reviewAgain = again ? (
    <Alert color="yellow" variant="light" p="sm" data-testid="plan-review-failed">
      <Group justify="space-between" wrap="wrap" gap="sm">
        {/* Left out when the decision's own sentence already says it. */}
        {decision && covered(again.says, [decision.says]) ? <span /> : <Text size="sm">{again.says}</Text>}
        <CommandButton command={PLAN.review} given={{ goal: goalId }} label={again.label} size="xs" variant="default" action={action} doing="Asking for the review…" />
      </Group>
    </Alert>
  ) : null;
  const findingsHere = aboutFindings ? (
    <Stack gap="xs" data-testid="decision-findings">
      {openFindings.length > 1 && (
        <Group justify="flex-end">
          <ActionButton size="xs" variant="default" action={action} doing="Dismissing…" run={(run) => each(run, openFindings.map((f) => planApi.dismissPlanFinding(goalId, f.id)), "None of these is a problem")}>
            None of these is a problem
          </ActionButton>
        </Group>
      )}
      {openFindings.map((f) => (
        <FindingCard
          key={f.id}
          finding={f}
          action={action}
          onDismiss={dismissFinding(f.id)}
        />
      ))}
    </Stack>
  ) : null;
  const inBox = findingsHere || reviewAgain || trackChoice ? <Stack gap="sm">{findingsHere}{reviewAgain}{trackChoice}</Stack> : undefined;
  return (
    <Stack gap="xs" mb="md" data-testid="plan-body">
      <ErrorAlert error={error} />
      {/* A yolo goal's plan that holds nothing for its owner draws no decision: Muxxy takes each step itself. */}
      {decision && !decision.quiet && <DecisionBar decision={decision} choose={<ChooseIssues goalId={goalId} onDone={onChanged} />} onAct={act} action={action} gaps={planning ? plan?.plan?.gaps ?? [] : []} extra={inBox} onSend={sendAnswer} onDismissGap={dismissGap} onDismissAllGaps={dismissAllGaps} planningUsd={plan?.planning_usd} choices={plan?.plan?.gap_choices} />}
      {/* The figures once: not under a decision whose sentence already says what the plan may spend. */}
      {plan?.glance && !(decision && plan.glance.may_spend_usd !== null && decision.says.includes(usdShort(plan.glance.may_spend_usd))) && <Glance glance={plan.glance} />}
      {/* A review that still asks something (it is running, or left a problem open) comes before the tasks.
          One that is done and settled comes after them: the tasks are what the operator reads to decide. */}
      {reviewFirst && review}
      {!read && !plan ? (
        <Group gap="xs" role="status"><Loader size="xs" /><Text size="sm">Reading the plan.</Text></Group>
      ) : planning ? (
        <GoalPlan
          goal={goal}
          embedded
          onApproved={onApproved}
        />
      ) : (
        <ApprovedPlan goal={goal} />
      )}
      <LaterWork lines={plan?.plan?.later ?? []} />
      {!reviewFirst && review}
      {/* When the changes are the review's own fixes, the review has said them. */}
      {plan && !reviewMadeTheChanges(plan) && <WhatChanged plan={plan} />}
    </Stack>
  );
}

export function PlanPage() {
  const { goalId = "" } = useParams();
  const navigate = useNavigate();
  const goalRead = useData(planApi.goal(goalId));
  const goal = goalRead.data ?? null;
  const planRead = useData(planApi.goalPlan(goalId));
  const plan = planRead.data ?? null;
  usePageTitle(goal ? `${goal.title || goal.statement} \u00b7 Plan` : "Plan");
  const versionsRead = useData(planApi.planVersions(goalId));
  const versions = versionsRead.data?.versions ?? [];

  if (!goal) return goalRead.error ? <><PageHeader title="Plan" /><ErrorAlert error={goalRead.error} /></> : <Loader />;
  const decision = plan?.decision;
  return (
    <Stack gap="lg" data-testid="plan-page">
      <PageHeader
        title={goal.title || goal.statement}
      />
          <Group gap="xs">
            <Anchor component={Link} to={`/goals/${goal.id}`} size="sm">Back to the goal</Anchor>
            {plan?.plan && <Text size="sm" c="dimmed">· Plan version {plan.plan.version}</Text>}
            {decision && <Badge variant="light" color={STATE_COLORS[decision.state] ?? "gray"} tt="none" radius="sm" data-testid="plan-state">{STATE_NAMES[decision.state]}</Badge>}
          </Group>
      <ErrorAlert error={goalRead.error || planRead.error || versionsRead.error} />
      <PlanBody goal={goal} onChanged={() => undefined} onApproved={() => navigate(`/goals/${goal.id}`)} />
      <History versions={versions} />
    </Stack>
  );
}
