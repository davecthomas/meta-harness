import { useState } from "react";
import { Anchor, Badge, Button, Group, Stack, Text, UnstyledButton } from "@mantine/core";
import { IconAlertTriangle, IconArrowBackUp, IconCheck, IconCircleDot, IconCloudOff, IconPointFilled, IconX } from "@tabler/icons-react";
import type { MhEvent } from "../../api";
import { sayInline } from "../../said";
import { Timeline } from "./Timeline";
import { rows, type Step, type Tone } from "./path";
import { About, numbers } from "./TaskPath";

// How each step ended, as a mark that does not rely on its color: done, failed, a warning, or neither.
const MARKS: Record<Tone, { Icon: typeof IconCheck; color: string; label: string }> = {
  ok: { Icon: IconCheck, color: "teal", label: "Done" },
  bad: { Icon: IconX, color: "red", label: "Failed" },
  warn: { Icon: IconAlertTriangle, color: "yellow", label: "Needs a look" },
  plain: { Icon: IconPointFilled, color: "gray", label: "" },
};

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

// What the task is doing now and why, then what comes next, from its newest step. doing: what its status
// says it is doing, when it is at work: the run service's own words for the step.
export function summary(path: Step[], doing?: string | null): { now: string; next: string } {
  const last = path.at(-1);
  if (!last) return { now: "Nothing has happened yet.", next: "Each step shows here as it happens." };
  if (!last.now) return { now: `${last.title}${last.detail ? `: ${last.detail}` : ""}.`, next: "" };
  const working = sayInline(doing);
  const now = working ? `Muxxy is working: ${working}.` : `Now: ${last.title}${last.detail ? `. ${last.detail}` : ""}.`;
  const next: Partial<Record<Step["kind"], string>> = {
    wait: "Next, a run starts.",
    run: "Next, Muxxy opens or updates the pull request.",
    pull_request: "Next, its checks run.",
    checks: "Next, a review once the checks pass, or a fix if they fail.",
    review: "Next, a fix for what it finds, or the merge.",
    merged: "Next, Muxxy waits for the checks on the merge.",
    merge_checks: "Next, the task ends once these pass.",
  };
  return { now, next: next[last.kind] ?? "" };
}

// A task's steps as one list, oldest first, the current one last and marked Now. Earlier tries are closed.
// A step that came again says why. A step opens to show its times, its notes and its run.
// pick: the step a link named, open from the start, in a try that shows.
export function StepList(props: { path: Step[]; events: MhEvent[]; now: number; pick?: string | null; onOpenRun: (runId: string) => void; onOpenReviews: (round?: number) => void }) {
  const all = tries(props.path);
  const [open, setOpen] = useState<string | null>(props.pick ?? null);
  const [shown, setShown] = useState<Set<number>>(() => new Set(all.flatMap((t, n) => (t.items.some((i) => i.step.key === props.pick) ? [n] : []))));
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
                <Text size="sm" fw={600}>{`${closed ? "▸" : "▾"} Try ${n + 1}: ${t.ended!.detail}`}</Text>
              </UnstyledButton>
            )}
            {!closed && (
              <Stack gap={2} component="ol" style={{ listStyle: "none", padding: 0, margin: 0, marginLeft: earlier ? 16 : 0 }}>
                {t.items.map(({ step, again }) => (
                  <li key={step.key}>
                    {again && (
                      <Group gap={4} wrap="nowrap" c="dimmed">
                        <IconArrowBackUp size={13} aria-hidden />
                        <Text size="xs" c="dimmed" data-testid="step-again">{again}</Text>
                      </Group>
                    )}
                    <Line step={step} now={props.now} open={open === step.key} onToggle={() => setOpen(open === step.key ? null : step.key)} />
                    {open === step.key && <Opened step={step} events={props.events} onOpenRun={props.onOpenRun} onOpenReviews={props.onOpenReviews} />}
                  </li>
                ))}
              </Stack>
            )}
          </li>
        );
      })}
    </Stack>
  );
}

function Line({ step, now, open, onToggle }: { step: Step; now: number; open: boolean; onToggle: () => void }) {
  const mark = step.now
    ? { Icon: IconCircleDot, color: "blue", label: "Now" }
    : step.kind === "outside"
      ? { Icon: IconCloudOff, color: "gray", label: "Waiting on a service" }
      : MARKS[step.tone];
  const said = [step.title, step.detail].filter(Boolean).join(": ");
  const figures = numbers(step, now);
  return (
    <UnstyledButton onClick={onToggle} aria-expanded={open} w="100%" data-testid={`list-step-${step.key}`} py={2}>
      <Group gap={8} wrap="nowrap" align="flex-start">
        <mark.Icon size={16} color={`var(--mantine-color-${mark.color}-6)`} style={{ flexShrink: 0, marginTop: 2 }} aria-label={mark.label || undefined} />
        <Text size="sm" style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere" }} fw={step.now ? 600 : undefined}>
          {said}
          {figures && <Text span size="xs" c="dimmed" ff="monospace">{` · ${figures}`}</Text>}
        </Text>
        {step.now && <Badge size="xs" color="blue" variant="filled" style={{ flexShrink: 0 }}>Now</Badge>}
      </Group>
    </UnstyledButton>
  );
}

// A step opened: when it ran, all of its words, and its run's turns.
function Opened({ step, events, onOpenRun, onOpenReviews }: { step: Step; events: MhEvent[]; onOpenRun: (runId: string) => void; onOpenReviews: (round?: number) => void }) {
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
        {step.url && <Anchor href={step.url} target="_blank" rel="noreferrer" size="xs">{step.kind === "checks" ? "Open its checks" : "Open the pull request"}</Anchor>}
      </Group>
      {step.runId && <Timeline events={events.filter((e) => e.run_id === step.runId || e.payload?.run_id === step.runId)} />}
    </Stack>
  );
}

