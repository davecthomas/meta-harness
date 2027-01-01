import { useMemo, useState, type ReactElement, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Anchor, Badge, Box, Button, Group, SegmentedControl, Stack, Text, Tooltip } from "@mantine/core";
import { StepList, summary } from "./StepList";
import { IconArrowBackUp, IconNote } from "@tabler/icons-react";
import { boxIcon, boxKind, KIND_COLORS } from "./kinds";
import { useNow } from "../../clock";
import type { MhEvent, PullChecks, TaskStanding } from "../../api";
import { Said } from "../../components/Said";
import { dateTimeWithZone, duration, durationWords, money, timeWithZone } from "../../display";
import { type BoxColor } from "../../components/boxBorder";
import { DiagramCard } from "../../diagram/Card";
import { LINE, LINE_WIDTH } from "../../diagram/line";
import { checksLine, useCommitChecks, type ChecksRead } from "./Checks";
import { stillGoing } from "./checkState";
import { CheckDiagram, FoldRow, pictureWidth } from "./CheckFlow";
import { ReadFailed } from "../../components/ReadFailed";
import { Empty, usePhone } from "../../components/ui";
import { WaitsOnOutside } from "../../components/Outside";
import { stepOwner } from "./owners";
import { taskLive } from "./shownStatus";
import { Timeline } from "./Timeline";
import { COLUMNS, candidateName, isChecks, linkLabel, over, pictured, rows, steps, took, totals, withWait, type Step, type Tone } from "./path";

// The picture's measures, in pixels: a stage's column, the gap between two, and the strip a loop back is drawn in.
const WIDE = 184;
const GAP = 16;
const BACK = 34;
// The boxes opened on a step nobody has opened one on.
const NONE: ReadonlySet<string> = new Set();
// The set with this one in it, or without it when it was there: what an arrow does.
const toggled = (set: ReadonlySet<string>, key: string): ReadonlySet<string> => new Set(set.has(key) ? [...set].filter((k) => k !== key) : [...set, key]);

// The center of each stage, in pixels. A stage is wider when it holds a picture of a commit's checks, so the line
// through a row follows the stages as they are drawn, not an even grid.
function centers(widths: number[]): number[] {
  const at: number[] = [];
  let x = 0;
  for (const width of widths) {
    at.push(x + width / 2);
    x += width + GAP;
  }
  return at;
}

// How a step went, shown on the box's left edge. The icon's color is the box's kind, never one of these.
export const COLORS: Record<Tone, string> = { ok: "teal", bad: "red", warn: "yellow", plain: "gray" };
// The border color each tone's left edge is drawn in. A plain step's edge is the neutral border.
export const EDGES: Record<Tone, BoxColor> = { ok: "teal", bad: "red", warn: "yellow", plain: "neutral" };

// A step's numbers on one line: how long, what it cost, how many turns.
// How often a step that is still going shows its time again.
const TICK_MS = 1000;

export function numbers(step: Step, now: number): string {
  const parts: string[] = [];
  if (step.times && step.times > 1) parts.push(`${step.times} times over ${durationWords(over(step, now))}`);
  else if (step.start !== step.end) parts.push(`${duration(took(step, now))}${step.end ? "" : " so far"}`);
  if (step.usd !== undefined) parts.push(money(step.usd));
  if (step.turns) parts.push(`${step.turns} turns`);
  return parts.join(" · ");
}

// The box cuts a line this long or longer short, so the hover gives it whole.
const CUT = 80;

// What the hover adds to the box: never what the box already shows. When it happened, a line the box cut
// short, and what the box has no room for (a review's summary and findings, a run's plan). A review's box
// opens its round, said last.
export function About({ step }: { step: Step }) {
  const cut = [step.detail, ...step.notes].filter((t): t is string => !!t && t.length >= CUT);
  return (
    <Stack gap={4} maw={420}>
      {/* Inside a tooltip, whose background is dark in light mode too: the tooltip's own text color, softened. */}
      <Text size="xs" c="inherit" opacity={0.85}>
        {dateTimeWithZone(step.start)}
        {step.end && step.end !== step.start ? ` to ${timeWithZone(step.end)}` : step.end ? "" : ", still going"}
      </Text>
      {cut.map((t, i) => <Text key={`c${i}`} size="xs">{t}</Text>)}
      {(step.more ?? []).map((t, i) => <Text key={`m${i}`} size="xs" style={{ whiteSpace: "pre-wrap" }}>{t}</Text>)}
      {step.kind === "review" && step.round !== undefined && <Text size="xs" c="inherit" opacity={0.85}>Click to open round {step.round} in Reviews.</Text>}
    </Stack>
  );
}

// A step's title on its card.
function Title({ step }: { step: Step }) {
  return <Text size="sm" fw={600} lh={1.25} style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere" }} data-testid="step-title">{step.title}</Text>;
}

// What a step's card says under its title: why or how it ended, its model, its numbers and its notes. progress: how
// the checks it waits for stand.
function Words({ step, now, progress }: { step: Step; now: number; progress?: string }) {
  return (
    <>
      {step.detail && <Text size="xs" c={step.tone === "bad" ? "red" : "dimmed"} lineClamp={2} style={{ overflowWrap: "anywhere" }}><Said raw={step.detail} inline /></Text>}
      {step.candidate && <Text size="xs" c="dimmed" truncate>{candidateName(step.candidate)}</Text>}
      {numbers(step, now) && <Text size="xs" ff="monospace">{numbers(step, now)}</Text>}
      {progress !== undefined && <Text size="xs" data-testid="step-checks">{progress}</Text>}
      {step.notes.map((n, i) => (
        <Group key={i} gap={4} wrap="nowrap" align="flex-start">
          <IconNote size={12} style={{ flexShrink: 0, marginTop: 3 }} />
          <Text size="xs" lineClamp={2} style={{ minWidth: 0, overflowWrap: "anywhere" }}>{n}</Text>
        </Group>
      ))}
    </>
  );
}

// The hover of a step's card, on the part of it that is a control.
function Hover({ step, children }: { step: Step; children: ReactElement }) {
  return <Tooltip label={<About step={step} />} multiline withArrow openDelay={250} position="bottom">{children}</Tooltip>;
}

// How the pictures of a path's checks steps are drawn. held: an outside system holds the task, so a failure raises no
// alarm. stacked: the jobs run down the page. opened, onToggle: the workflow boxes a person opened, by step.
// onShowRow: a job with no log asks the page to open the Checks tab at its row, on the step's commit.
interface Drawing {
  now: number;
  held: boolean;
  stacked: boolean;
  opened: (step: Step) => ReadonlySet<string>;
  onToggle: (step: Step, box: string) => void;
  onShowRow?: (name: string, sha?: string) => void;
}

// What a checks step draws from: its commit's checks as they were read. Empty until its card is opened.
type StepRead = Partial<ChecksRead>;

// What an opened checks step shows in both views: its commit's workflows, or why there are none to draw.
function StepChecks({ step, read, now, held, stacked, opened, onToggle, onShowRow }: Drawing & { step: Step; read: StepRead }) {
  const { checks, error, more, retries } = read;
  return (
    <>
      {error && <ReadFailed what="this commit's checks" error={error} more={more} retries={retries} stale={!!checks} />}
      {!checks && !error && <Empty>Reading the checks…</Empty>}
      {checks && !checks.flows?.length && <Empty>No workflow to draw for this commit. The Checks tab lists its checks.</Empty>}
      {checks && (
        <CheckDiagram
          checks={checks}
          past={!waitsForChecks(step)}
          held={held}
          now={now}
          stacked={stacked}
          opened={opened(step)}
          onToggle={(box) => onToggle(step, box)}
          onRow={onShowRow && ((name) => onShowRow(name, step.sha))}
        />
      )}
    </>
  );
}

// The same picture under a step opened in the Steps view, whose commit is read only then. It keeps its own clock: a
// replaced commit's check can still be going once the task, and the page's clock with it, has stopped.
function ReadStepChecks({ taskId, sha, ...drawn }: Omit<Drawing, "now"> & { taskId: string; sha: string; step: Step }) {
  const [read] = useCommitChecks(taskId, [sha]);
  const now = useNow(!!read.checks && stillGoing(read.checks), TICK_MS);
  return <StepChecks {...drawn} read={read} now={now} />;
}

// The edge of the step that waits for these checks: blue until they end, then how they ended.
function waitingEdge(checks: PullChecks): BoxColor {
  if (stillGoing(checks)) return "blue";
  return checks.state === "failed" ? "red" : checks.state === "passed" ? "teal" : checks.state === "stopped" ? "neutral" : "blue";
}

// A step whose commit's workflows a person can open inside it, and close again. The card stays the step it was: its
// mark, its edge, its words and its time, and the dashed box of a task a stopped check left waiting for its operator.
// While the step waits for the checks, the edge follows them and a line sums them up. The box holds links and buttons,
// so it is no control itself: its title does what the plain card does, which for a checks step is to open the Checks
// tab.
function ChecksStep({ step, picked, onPick, read, open, onFold, ...drawing }: Drawing & { step: Step; picked: boolean; onPick: () => void; read: StepRead; open: boolean; onFold: () => void }) {
  const { now } = drawing;
  const kind = boxKind(step);
  const Icon = boxIcon(step);
  const awaited = waitsForChecks(step) ? read.checks : null;
  const edge = awaited ? waitingEdge(awaited) : EDGES[step.tone];
  return (
    <DiagramCard
      edge={edge}
      dashed={step.kind === "parked"}
      pressed={picked}
      tone={awaited ? undefined : step.tone}
      icon={<Icon size={15} color={KIND_COLORS[kind]} style={{ flexShrink: 0, marginTop: 2 }} data-testid="step-icon" data-kind={kind} />}
      title={(
        <Hover step={step}>
          <Anchor component="button" type="button" c="var(--mantine-color-text)" ta="left" underline="hover" onClick={onPick} style={{ flex: 1, minWidth: 0 }}><Title step={step} /></Anchor>
        </Hover>
      )}
      testId={`step-${step.key}`}
    >
      {!awaited ? <Words step={step} now={now} /> : (
        <>
          <Text size="xs" ff="monospace" c={edge === "blue" ? "blue" : undefined} fw={edge === "blue" ? 600 : undefined}>{`${duration(took(step, now))} so far`}</Text>
          <Text size="xs" c="dimmed" data-testid="step-checks">{checksLine(awaited, now)}</Text>
        </>
      )}
      <Box mt={4}>
        <FoldRow open={open} onToggle={onFold}><Text size="sm">Workflows</Text></FoldRow>
      </Box>
      {open && <Box mt={4}><StepChecks {...drawing} step={step} read={read} /></Box>}
    </DiagramCard>
  );
}

// checks: how the code host's checks stand, said on the step that waits for them. read: what a step that can draw its
// commit's workflows draws them from. Any other step is a plain card. open, onFold: whether the card shows them, and
// what opens or closes it. press: a button the step offers. Its card holds that control, so it is none itself.
function StepCard({ step, picked, onPick, checks, read, open, onFold, planner, press, ...drawing }: Drawing & { planner?: boolean; step: Step; picked: boolean; onPick: () => void; checks?: PullChecks | null; read?: StepRead; open: boolean; onFold: () => void; press?: ReactNode }) {
  if (read) return <ChecksStep {...drawing} step={step} picked={picked} onPick={onPick} read={read} open={open} onFold={onFold} />;
  const { now } = drawing;
  const kind = boxKind(step, planner);
  const Icon = boxIcon(step, planner);
  return (
    <Hover step={step}>
      <DiagramCard
        edge={EDGES[step.tone]}
        dashed={step.kind === "wait" || step.kind === "parked"}
        pressed={picked}
        tone={step.tone}
        onClick={press ? undefined : onPick}
        testId={`step-${step.key}`}
        icon={<Icon size={15} color={KIND_COLORS[kind]} style={{ flexShrink: 0, marginTop: 2 }} data-testid="step-icon" data-kind={kind} />}
        title={<Title step={step} />}
        aside={step.chosen ? <Badge size="xs" color="teal" variant="light" style={{ flexShrink: 0 }}>Chosen</Badge> : undefined}
      >
        <Words step={step} now={now} progress={waitsForChecks(step) && checks ? checksLine(checks, now) : undefined} />
        {press && <Box mt={4}>{press}</Box>}
      </DiagramCard>
    </Hover>
  );
}

// What a picked step opens: its run's terminal, its review round, its checks or its pull request, and
// under them what the step holds (inside) and the run's turns one by one.
function Picked({ step, inside, events, onOpenRun, onOpenReviews }: { step: Step; inside?: ReactNode; events: MhEvent[]; onOpenRun: (runId: string) => void; onOpenReviews: (round?: number) => void }) {
  return (
    <Stack gap="sm" mt="md" data-testid="picked">
      <Group gap="xs">
        <Text size="sm" fw={600}>{step.title}</Text>
        {step.runId && <Button size="compact-xs" variant="light" onClick={() => onOpenRun(step.runId!)}>Open its terminal</Button>}
        {step.kind === "review" && <Button size="compact-xs" variant="light" onClick={() => onOpenReviews(step.round)}>Open its review round</Button>}
        {/* A page of the console opens here; a pull request or a release opens on the code host. */}
        {step.url && (step.url.startsWith("/")
          ? <Anchor component={Link} to={step.url} size="sm">{linkLabel(step)}</Anchor>
          : <Anchor href={step.url} target="_blank" rel="noreferrer" size="sm">{linkLabel(step)}</Anchor>)}
      </Group>
      {step.detail && <Text size="sm" c={step.tone === "bad" ? "red" : undefined}><Said raw={step.detail} inline /></Text>}
      {step.notes.map((n, i) => <Text key={i} size="sm">{n}</Text>)}
      {inside}
      {step.runId && <Timeline events={events.filter((e) => e.run_id === step.runId || e.payload?.run_id === step.runId)} />}
    </Stack>
  );
}

// Whether a step is the wait for the code host's checks, still going.
export function waitsForChecks(step: Step | undefined): boolean {
  return !!step && !step.end && isChecks(step);
}

// What the task is doing now and for how long, counted by the second: the newest step of its path while that
// step is still going. For a place with no timeline on show: above the terminal, which prints nothing while a
// task waits for the code host's checks, and on a goal's board (compact: one short line, no explanation).
// checks: how those checks stand, said while the task waits for them.
export function NowLine({ events, checks, compact }: { events: MhEvent[]; checks?: PullChecks | null; compact?: boolean }) {
  const step = useMemo(() => {
    const all = steps(events);
    const last = all.at(-1);
    // A planning run's steps end as it records each task: while it runs on, the run is what goes on.
    return last?.kind === "planning" && last.end ? ([...all].reverse().find((s) => s.runId && !s.end) ?? last) : last;
  }, [events]);
  const going = !!step && !step.end;
  const now = useNow(going, TICK_MS);
  if (!step || !going) return null;
  const progress = waitsForChecks(step) && checks ? checksLine(checks, now) : "";
  if (compact) {
    return <Text size="xs" c="blue" data-testid="now-line">{step.title}, {duration(took(step, now))}</Text>;
  }
  return (
    <Text size="sm" mb="xs" data-testid="now-line">
      <Text span fw={600}>{step.title}</Text>, {duration(took(step, now))} so far. {progress || <Said raw={step.detail} inline />}
    </Text>
  );
}


// A task's path as a picture. Stages are columns and time runs left to right; each time the task goes
// back to an earlier stage (a review's findings to a fix run, a retry, a merge the supervisor asked for
// again) it starts a new row, so a loop shows as a return, not as a longer line.
// usd: what the task's runs have spent, as its Spend tab counts it; the path's own sum of its steps without it.
// Where a box's click goes: the tab that holds its details, or null for a box that opens below the path.
export function opens(step: Step): "reviews" | "terminal" | "checks" | "changes" | null {
  if (step.kind === "review" && step.round !== undefined) return "reviews";
  if (step.runId) return "terminal";
  if (isChecks(step)) return "checks";
  if (step.kind === "pull_request" || step.kind === "merged") return "changes";
  return null;
}

// Which view of the steps a person last chose, kept in their browser.
const VIEW_KEY = "mh:task-steps-view";
function readView(): "list" | "diagram" {
  try {
    return localStorage.getItem(VIEW_KEY) === "diagram" ? "diagram" : "list";
  } catch {
    return "list";
  }
}

// The view of the steps the page shows, and what chooses it.
export type StepsView = "list" | "diagram";
export function useStepsView(): [StepsView, (next: StepsView) => void] {
  const [view, setView] = useState<StepsView>(readView);
  const choose = (next: StepsView) => {
    setView(next);
    try {
      localStorage.setItem(VIEW_KEY, next);
    } catch {
      // The choice holds for this page only.
    }
  };
  return [view, choose];
}

export function StepsViewControl({ view, onChoose }: { view: StepsView; onChoose: (next: StepsView) => void }) {
  return <SegmentedControl size="xs" mb="sm" value={view} onChange={(next) => onChoose(next as StepsView)} data={[{ value: "list", label: "Steps" }, { value: "diagram", label: "Diagram" }]} aria-label="How the steps are shown" />;
}

// The steps as a picture shows them: one that failed in a task an outside system holds raises no alarm.
export const calmed = (path: Step[], system?: string | null): Step[] => (system ? path.map((s) => (s.tone === "bad" ? { ...s, tone: "plain" as const } : s)) : path);

// The step the task is at, or how it ended, in one line. The step list draws the line of a task still going under its
// steps, so it is drawn once; the diagram has no such line, and this draws it.
export function PathSummary({ path, view, standing, ended, system }: { path: Step[]; view: StepsView; standing?: TaskStanding | null; ended?: boolean; system?: string | null }) {
  const listed = view === "list" && taskLive(standing, ended);
  return (
    <Stack gap={2} mb="sm" data-testid="path-summary">
      {system ? <WaitsOnOutside system={system} /> : listed ? null : (
        <Text size="md" fw={600} data-owner={stepOwner({ standing })}>{summary(path, standing, ended)}</Text>
      )}
    </Stack>
  );
}

// What opens from a step: a run's terminal, a review's round, and the tabs that hold a step's details.
export interface Opening {
  onOpenRun: (runId: string) => void;
  onOpenReviews: (round?: number) => void;
  onPickRun?: (runId: string) => void;
  onOpenTab?: (tab: "checks" | "changes", sha?: string) => void;
  onShowRow?: (name: string, sha?: string) => void;
}

// standing: the task's standing, which names the step it is at and who owns it; the path draws no step from itself.
// ended: whether the Task API says the task has ended, which says whether it is still going before it has a
// standing (taskLive).
// system: the outside system that holds the task, when one does. Its steps then raise no alarm (a step that
// failed there is drawn as any other) and the summary says what it waits on.
// checks: how the checks the task waits for now stand, for the step that waits. Every other checks step reads its own
// commit's (path.ts pictured) once a person opens it.
// inside: what a step holds beside its words, drawn where the step opens, such as the plan a planning run saved.
interface Drawn extends Opening {
  taskId: string;
  system?: string | null;
  standing?: TaskStanding | null;
  ended?: boolean;
  events: MhEvent[];
  checks?: PullChecks | null;
  pick?: string | null;
  planner?: boolean;
  inside?: (step: Step) => ReactNode;
}

// waits: what the task's open wait says now, as the task read serves it (path.ts withWait).
export function TaskPath({ waits, usd, ...props }: Drawn & { waits?: { title: string; detail: string; parked?: string } | null; usd?: number }) {
  const path = calmed(withWait(steps(props.events), waits), props.system);
  const [view, choose] = useStepsView();
  // The time so far is counted by the second while a step goes on, so the page is seen to be alive. Nothing is read
  // from the service for it.
  const now = useNow(path.some((s) => !s.end), TICK_MS);
  if (!path.length) return <Text size="sm" c="dimmed">Nothing yet: the task hasn't started. Each step shows here as it happens.</Text>;
  const sum = totals(path, now);
  const plannerUsd = path.filter((s) => s.kind === "planning").reduce((total, s) => total + (s.usd ?? 0), 0);
  // The working and waiting shown add up to the total shown.
  const shown = inUnit(sum.elapsed);
  const waitMs = Math.min(shown.total, shown.cut(sum.waited));
  const workMs = shown.total - waitMs;
  // Whether the task is still going: its standing says, or before it has one, the Task API's ended.
  const live = taskLive(props.standing, props.ended);
  return (
    <div data-testid="task-path">
      <Text size="sm" c="dimmed" mb="sm" data-testid="path-totals">
        <Elapsed ms={sum.elapsed} live={live} />{" "}
        from start to {live ? "now" : "end"}: {duration(workMs)} working{waitMs ? `, ${duration(waitMs)} waiting` : ""}{waitMs && sum.checks ? ` (${duration(sum.checks)} for checks)` : ""}
        {" · "}{sum.runs} run{sum.runs === 1 ? "" : "s"}{sum.rounds ? ` · ${sum.rounds} review round${sum.rounds === 1 ? "" : "s"}` : ""} · {money(usd ?? sum.usd - plannerUsd)}
        {/* The planner's sizing and writing pass are no run's: their cost is said apart, as their boxes say it. */}
        {plannerUsd > 0 && ` · ${money(plannerUsd)} for sizing and the writing pass`}
      </Text>
      <PathSummary path={path} view={view} standing={props.standing} ended={props.ended} system={props.system} />
      <StepsViewControl view={view} onChoose={choose} />
      <PathSteps {...props} path={path} view={view} />
    </div>
  );
}

// The time since the work began: the page's pulse, large, and counted by the second while the work goes on.
export function Elapsed({ ms, live }: { ms: number; live: boolean }) {
  return <Text span fz={28} fw={700} lh={1.1} ff="monospace" c={live ? "blue" : "var(--mantine-color-text)"} mr={4} data-testid="path-elapsed">{duration(ms)}</Text>;
}

// A time cut to the unit duration() shows for it (seconds, minutes from an hour, hours from a day), and what cuts its
// parts to the same unit, so the parts shown add up to the total shown.
export function inUnit(ms: number): { total: number; cut: (part: number) => number } {
  const sec = Math.max(0, Math.round(ms / 1000));
  const unit = sec >= 86400 ? 3600 : sec >= 3600 ? 60 : 1;
  const cut = (part: number) => Math.floor(Math.max(0, Math.round(part / 1000)) / unit) * unit * 1000;
  return { total: cut(ms), cut };
}

// The steps themselves, in the view chosen: the whole of one task's path, or one lane of an issue's (LaneView.tsx). path:
// the steps, as calmed gives them. press: a button a step offers, such as the one that answers a plan's wait.
export function PathSteps({ path, view, press, inside, ...props }: Drawn & { path: Step[]; view: StepsView; press?: (step: Step) => ReactNode }) {
  // A link that names a run opens on that run's step.
  const [picked, setPicked] = useState<string | null>(props.pick ?? null);
  // Below Mantine's sm breakpoint the diagram runs top to bottom, at the screen's width.
  const narrow = usePhone();
  // What a person opened: the checks steps' cards in the diagram, and in each step its workflow boxes, both by the
  // step's commit (foldKey). The path keeps both because a stage is as wide as what is open in it. Only a person
  // opens or closes one.
  const [cards, setCards] = useState<ReadonlySet<string>>(NONE);
  const [opened, setOpened] = useState<Readonly<Record<string, ReadonlySet<string>>>>({});
  // The commits the checks steps draw. Each view reads one only while its step is open.
  const waiting = path.find(waitsForChecks);
  const commits = pictured(path, waiting ? props.checks?.sha : undefined);
  // What a step's open card and boxes are kept under: its commit. A round that ends while a person watches it open is
  // another step on the same commit, and it stays as they left it.
  const foldKey = (s: Step): string => (s === waiting ? props.checks?.sha : commits.get(s.key)) ?? s.key;
  const openCommits = view === "diagram" ? [...commits].filter(([, sha]) => cards.has(sha)) : [];
  const read = useCommitChecks(props.taskId, openCommits.map(([, sha]) => sha));
  // What each checks step draws from, by the step's key. The step still waiting draws from the page's own read, which
  // the page makes for its count line, once that names a workflow.
  const shownChecks = props.system ? null : props.checks;
  const awaited: StepRead | null = shownChecks?.flows?.length ? { checks: shownChecks } : null;
  const reads = new Map<string, StepRead>([...commits.keys()].map((key) => [key, {}]));
  openCommits.forEach(([key], i) => reads.set(key, read[i]));
  if (waiting && awaited) reads.set(waiting.key, awaited);
  // Steps still going show their time so far, counted by the second, so the page is seen to be alive while a
  // run or a wait goes on. So does a check still going on a commit drawn. Nothing is read from the service for it.
  const going = path.some((s) => !s.end) || read.some(({ checks }) => !!checks && stillGoing(checks));
  const now = useNow(going, TICK_MS);
  const chosen = path.find((s) => s.key === picked) ?? null;
  const all = rows(path);
  const pick = (s: Step) => {
    // A box opens where its details are: a review its round in Reviews, a run its terminal, checks the
    // Checks tab, a pull request its changes. A wait, which has nowhere else to go, opens below the path.
    const target = opens(s);
    if (target === "reviews") return props.onOpenReviews(s.round);
    if (target === "terminal") return props.onOpenRun(s.runId!);
    if (target && props.onOpenTab) return target === "checks" && s.sha ? props.onOpenTab(target, s.sha) : props.onOpenTab(target);
    setPicked(picked === s.key ? null : s.key);
    if (s.runId && picked !== s.key) props.onPickRun?.(s.runId);
  };
  const drawing: Drawing = {
    now, held: !!props.system, stacked: narrow, onShowRow: props.onShowRow,
    opened: (s) => opened[foldKey(s)] ?? NONE,
    onToggle: (s, box) => setOpened((all) => ({ ...all, [foldKey(s)]: toggled(all[foldKey(s)] ?? NONE, box) })),
  };
  const card = (s: Step) => (
    <StepCard
      key={s.key} {...drawing} step={s} planner={props.planner} checks={shownChecks} read={reads.get(s.key)} open={cards.has(foldKey(s))}
      onFold={() => setCards((all) => toggled(all, foldKey(s)))} picked={picked === s.key} onPick={() => pick(s)}
      press={press?.(s)}
    />
  );
  // What a step a person opens in the Steps view draws: the same picture, for a checks step, or what the step holds.
  const underStep = (s: Step) => {
    const sha = commits.get(s.key);
    if (sha) return <ReadStepChecks {...drawing} taskId={props.taskId} sha={sha} step={s} />;
    return waitsForChecks(s) && awaited ? <StepChecks {...drawing} step={s} read={awaited} /> : inside?.(s);
  };
  // How wide a step's card is on a wide screen: one stage, or once it is open as wide as the picture it draws, from
  // before its read answers. A card keeps its own width in a stage that another step's picture widened, so a closed
  // card is not stretched across the jobs of a neighbor.
  const widthOf = (s: Step): number => {
    const drawn = cards.has(foldKey(s)) ? reads.get(s.key) : undefined;
    return drawn ? Math.max(WIDE, pictureWidth(drawn.checks ?? null, drawing.opened(s))) : WIDE;
  };
  // A stage is as wide as the widest card in it.
  const colWidths = COLUMNS.map((_, column) => Math.max(WIDE, ...path.filter((s) => s.column === column).map(widthOf)));
  const center = centers(colWidths);
  const width = colWidths.reduce((sum, w) => sum + w, 0) + GAP * (colWidths.length - 1);
  return (
    <>
      {view === "list" ? (
        <StepList standing={props.standing} ended={props.ended} path={path} events={props.events} now={now} pick={props.pick} picture={underStep} press={press} onOpenRun={props.onOpenRun} onOpenReviews={props.onOpenReviews} />
      ) : (
      <>
      {narrow ? (
        <Stack gap="md" data-testid="path-stacked" style={{ minWidth: 0 }}>
          {all.map((row, r) => (
            <Stack key={row.steps[0].key} gap="xs" data-testid={`path-row-${r}`}>
              {r > 0 && (
                <Group gap={4} wrap="nowrap">
                  <IconArrowBackUp size={13} color="var(--mantine-color-dimmed)" />
                  <Text size="xs" c="dimmed">{row.back}</Text>
                </Group>
              )}
              {COLUMNS.map((c, column) => {
                const here = row.steps.filter((s) => s.column === column);
                if (!here.length) return null;
                return (
                  <Stack key={c} gap={6} data-testid={`path-stage-${r}-${column}`}>
                    <Text size="xs" fw={700} c="dimmed" tt="uppercase">{c}</Text>
                    {here.map(card)}
                  </Stack>
                );
              })}
            </Stack>
          ))}
        </Stack>
      ) : (
      <div style={{ overflowX: "auto", paddingBottom: 8 }}>
        <div style={{ width, minWidth: width }}>
          <div data-testid="path-columns" style={{ display: "grid", gridTemplateColumns: colWidths.map((w) => `${w}px`).join(" "), columnGap: GAP, marginBottom: 8 }}>
            {COLUMNS.map((c) => <Text key={c} size="xs" fw={700} c="dimmed" tt="uppercase" ta="center">{c}</Text>)}
          </div>
          {all.map((row, r) => {
            const first = row.steps[0].column;
            const last = row.steps.at(-1)!.column;
            return (
              <div key={row.steps[0].key} data-testid={`path-row-${r}`}>
                {r > 0 && <Back fromX={center[all[r - 1].steps.at(-1)!.column]} toX={center[first]} label={row.back} />}
                <div style={{ position: "relative" }}>
                  {/* The line the row's steps sit on, from its first stage to its last. */}
                  <div style={{ position: "absolute", top: 18, left: center[first], width: center[last] - center[first], borderTop: `${LINE_WIDTH}px solid ${LINE}` }} />
                  {/* And down from its last step to the return below it, when the task came back again. */}
                  {r < all.length - 1 && <div data-testid={`path-drop-${r}`} style={{ position: "absolute", top: 18, bottom: 0, left: center[last] - LINE_WIDTH, borderLeft: `${LINE_WIDTH}px solid ${LINE}` }} />}
                  <div style={{ display: "grid", gridTemplateColumns: colWidths.map((w) => `${w}px`).join(" "), columnGap: GAP, position: "relative", alignItems: "start" }}>
                    {COLUMNS.map((_, column) => (
                      <Stack key={column} gap={6}>
                        {row.steps.filter((s) => s.column === column).map((s) => <div key={s.key} style={{ width: widthOf(s) }}>{card(s)}</div>)}
                      </Stack>
                    ))}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>
      )}
      {chosen && <Picked step={chosen} inside={inside?.(chosen)} events={props.events} onOpenRun={props.onOpenRun} onOpenReviews={props.onOpenReviews} />}
      </>
      )}
    </>
  );
}

// The return from one row's last stage to the next row's first: down, back to the left, and down again.
function Back({ fromX, toX, label }: { fromX: number; toX: number; label: string }) {
  const half = BACK / 2;
  return (
    <Box style={{ position: "relative", height: BACK }} data-testid="path-back">
      <div data-testid="path-back-right" style={{ position: "absolute", top: 0, left: toX, width: fromX - toX, height: half, borderRight: `${LINE_WIDTH}px solid ${LINE}`, borderBottom: `${LINE_WIDTH}px solid ${LINE}` }} />
      <div style={{ position: "absolute", top: half, left: toX, height: half, borderLeft: `${LINE_WIDTH}px solid ${LINE}` }} />
      <Group gap={4} wrap="nowrap" style={{ position: "absolute", top: half - 11, left: toX + 14, background: "var(--mantine-color-body)", padding: "0 6px" }}>
        <IconArrowBackUp size={13} color="var(--mantine-color-dimmed)" />
        <Text size="xs" c="dimmed" style={{ whiteSpace: "nowrap" }}>{label}</Text>
      </Group>
    </Box>
  );
}
