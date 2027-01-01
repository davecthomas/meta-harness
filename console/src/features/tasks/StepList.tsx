import { useState, type ReactNode } from "react";
import { Anchor, Button, Group, Stack, Text, UnstyledButton } from "@mantine/core";
import { IconAlertTriangle, IconArrowBackUp, IconCheck, IconCloudOff, IconPointFilled, IconX } from "@tabler/icons-react";
import type { MhEvent, TaskStanding } from "../../api";
import { Said } from "../../components/Said";
import { ownerName, stepOwner } from "./owners";
import { taskLive } from "./shownStatus";
import { Timeline } from "./Timeline";
import { linkLabel, rows, type Step, type Tone } from "./path";
import { savesPlan } from "./PlanningBoard";
import { About, numbers } from "./TaskPath";

// How each step ended, as a mark that does not rely on its color: done, failed, a warning, or neither.
const MARKS: Record<Tone, { Icon: typeof IconCheck; color: string; label: string }> = {
  ok: { Icon: IconCheck, color: "teal", label: "Done" },
  bad: { Icon: IconX, color: "red", label: "Failed" },
  warn: { Icon: IconAlertTriangle, color: "yellow", label: "Needs a look" },
  plain: { Icon: IconPointFilled, color: "gray", label: "" },
};

// What stands between a step's title and its detail. Those of a saved plan are two sentences.
const between = (step: Step): string => (savesPlan(step) ? ". " : ": ");

// One part of the list: a try of the task, closed once a later try began. A try ends at a failed outcome that
// Muxxy ran again ("Earlier try failed", path.ts).
interface Try {
  items: { step: Step; again: string }[];
  ended: Step | null;
}

function tries(path: Step[]): Try[] {
  const out: Try[] = [{ items: [], ended: null }];
  for (const row of rows(path)) {
    row.steps.forEach((step, i) => {
      out.at(-1)!.items.push({ step, again: i === 0 ? row.back : "" });
      if (step.kind === "end" && step.title === "Earlier try failed") {
        out.at(-1)!.ended = step;
        out.push({ items: [], ended: null });
      }
    });
  }
  return out.filter((t) => t.items.length);
}

// The step the task is at, as the task's standing serves it, and who owns it. The path marks no step and predicts
// none: the supervisor names the step and its owner (moves.step_of). A task still going that has no standing yet
// (ended: whether the Task API says it has ended, taskLive) is at its newest step now, and nobody is named. A task
// that is over says its newest step as a past event, in the past tense.
export function summary(path: Step[], standing?: TaskStanding | null, ended?: boolean): string {
  const last = path.at(-1);
  if (!last) return "Nothing has happened yet.";
  const owner = ownerName(stepOwner({ standing }));
  if (standing?.step && !standing.over) return owner ? `${standing.step.name}: ${owner}` : standing.step.name;
  const { title, detail } = last;
  if (taskLive(standing, ended)) return `Now: ${title}`;
  return `${title}${detail ? `${between(last)}${detail}` : ""}.`;
}

// A task's steps as one list, oldest first, and under them the step the task is at, while it is still going
// (taskLive): the one its standing names, with its owner, or before its first standing its newest step.
// Earlier tries are closed. A step that came again says why. A step opens to show its times, its notes and its run.
// ended: whether the Task API says the task has ended. pick: the step a link named, open from the start, in a try
// that shows. picture: what an opened step draws under its words, such as its commit's checks. press: a button a step
// offers, which shows whether the step is open or not.
export function StepList(props: { picture?: (step: Step) => ReactNode; press?: (step: Step) => ReactNode; standing?: TaskStanding | null; ended?: boolean; path: Step[]; events: MhEvent[]; now: number; pick?: string | null; onOpenRun: (runId: string) => void; onOpenReviews: (round?: number) => void }) {
  const all = tries(props.path);
  const [open, setOpen] = useState<string | null>(props.pick ?? null);
  const [shown, setShown] = useState<Set<number>>(() => new Set(all.flatMap((t, n) => (t.items.some((i) => i.step.key === props.pick) ? [n] : []))));
  // With more than one try, each try takes a number and its steps carry it: 2.1, 2.2.
  const byTry = all.length > 1 || !!all[0]?.ended;
  const label = (n: number, i: number): string => (byTry ? `${n + 1}.${i + 1}` : `${i + 1}`);
  const last = all.length - 1;
  const standingLabel = byTry ? label(last, all[last]?.items.length ?? 0) : `${(all[0]?.items.length ?? 0) + 1}`;
  return (
    <Stack gap={4} data-testid="step-list" component="ol" style={{ listStyle: "none", padding: 0, margin: 0 }}>
      {all.map((t, n) => {
        const earlier = !!t.ended;
        const closed = earlier && !shown.has(n);
        return (
          <li key={t.items[0].step.key}>
            {earlier && (
              <UnstyledButton
                onClick={() => setShown((s) => (s.has(n) ? new Set([...s].filter((x) => x !== n)) : new Set([...s, n])))}
                aria-expanded={!closed}
                data-testid={`try-${n + 1}`}
              >
                <Text size="sm" fw={600}>{`${closed ? "▸" : "▾"} Try ${n + 1}: `}<Said raw={t.ended!.detail} inline /></Text>
              </UnstyledButton>
            )}
            {!closed && (
              <Stack gap={2} component="ol" style={{ listStyle: "none", padding: 0, margin: 0, marginLeft: earlier ? 16 : 0 }}>
                {t.items.map(({ step, again }, i) => (
                  <li key={step.key}>
                    {again && (
                      <Group gap={4} wrap="nowrap" c="dimmed">
                        <IconArrowBackUp size={13} aria-hidden />
                        <Text size="xs" c="dimmed" data-testid="step-again">{again}</Text>
                      </Group>
                    )}
                    <Line step={step} number={label(n, i)} width={label(n, t.items.length - 1).length} now={props.now} open={open === step.key} onToggle={() => setOpen(open === step.key ? null : step.key)} />
                    {props.press?.(step)}
                    {open === step.key && <Opened step={step} picture={props.picture?.(step)} events={props.events} onOpenRun={props.onOpenRun} onOpenReviews={props.onOpenReviews} />}
                  </li>
                ))}
              </Stack>
            )}
          </li>
        );
      })}
      {taskLive(props.standing, props.ended) && (
        <li data-testid="standing-step" data-owner={stepOwner({ standing: props.standing })}>
          <Text size="sm" fw={600}><Text span ff="monospace" data-testid="step-number">{`${standingLabel}. `}</Text>{summary(props.path, props.standing, props.ended)}</Text>
        </li>
      )}
    </Stack>
  );
}

function Line({ step, number, width, now, open, onToggle }: { step: Step; number: string; width: number; now: number; open: boolean; onToggle: () => void }) {
  const mark = step.kind === "outside" ? { Icon: IconCloudOff, color: "gray", label: "Waiting on a service" } : MARKS[step.tone];
  const figures = numbers(step, now);
  return (
    <UnstyledButton onClick={onToggle} aria-expanded={open} w="100%" data-testid={`list-step-${step.key}`} py={2}>
      <Group gap={8} wrap="nowrap" align="flex-start">
        <Text size="sm" ff="monospace" data-testid="step-number" style={{ flexShrink: 0, minWidth: `${width + 1}ch`, textAlign: "right" }}>{`${number}.`}</Text>
        <mark.Icon size={16} color={`var(--mantine-color-${mark.color}-6)`} style={{ flexShrink: 0, marginTop: 2 }} aria-label={mark.label || undefined} />
        <Text size="sm" style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere" }}>
          {step.title}
          {step.detail && <>{between(step)}<Said raw={step.detail} inline /></>}
          {figures && <Text span size="xs" c="dimmed" ff="monospace">{` · ${figures}`}</Text>}
        </Text>
      </Group>
    </UnstyledButton>
  );
}

// A step opened: when it ran, all of its words, its picture, and its run's turns.
function Opened({ step, picture, events, onOpenRun, onOpenReviews }: { step: Step; picture?: ReactNode; events: MhEvent[]; onOpenRun: (runId: string) => void; onOpenReviews: (round?: number) => void }) {
  return (
    <Stack gap={6} ml={24} my={4} data-testid="list-opened">
      <About step={step} />
      {step.notes.map((n, i) => <Text key={i} size="xs">{n}</Text>)}
      {step.raw && (
        <details data-testid="list-step-raw">
          <summary style={{ cursor: "pointer", fontSize: "var(--mantine-font-size-xs)" }}>Details</summary>
          <Text size="xs" c="dimmed" ff="monospace" style={{ overflowWrap: "anywhere" }}>{step.raw}</Text>
        </details>
      )}
      <Group gap="xs">
        {step.runId && <Button size="compact-xs" variant="light" onClick={() => onOpenRun(step.runId!)}>Open its terminal</Button>}
        {step.kind === "review" && <Button size="compact-xs" variant="light" onClick={() => onOpenReviews(step.round)}>Open its review round</Button>}
        {step.url && <Anchor href={step.url} target="_blank" rel="noreferrer" size="xs">{linkLabel(step)}</Anchor>}
      </Group>
      {picture}
      {step.runId && <Timeline events={events.filter((e) => e.run_id === step.runId || e.payload?.run_id === step.runId)} />}
    </Stack>
  );
}

