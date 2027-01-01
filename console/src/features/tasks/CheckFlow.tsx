import { useState, type ReactNode } from "react";
import { Text } from "@mantine/core";
import { IconChecks, IconCircleX, IconClock, IconPlayerStop } from "@tabler/icons-react";
import type { PullCheck, PullChecks, PullFlow } from "../../api";
import { StatusIcon } from "../../components/StatusIcon";
import { BOX_BORDER_WIDTH, BOX_EDGE_WIDTH, useBoxBorder, type BoxColor } from "../../components/boxBorder";
import { duration } from "../../display";
import { DiagramCard } from "../../diagram/Card";
import { columnsWidth, Flow, type FlowNode } from "../../diagram/Flow";
import { place } from "../../diagram/layout";
import { LINE, LINE_WIDTH } from "../../diagram/line";
import { KIND_COLORS } from "./kinds";
import { ended, endedAs, jobName, ran, replacedNote } from "./checkState";

// Room around the job columns: the checks card, the line the workflows share, and each workflow's own box.
// The task's path widens that stage by this, so the jobs sit side by side instead of scrolling inside the card.
const PICTURE_PAD = 110;

// A job still going uses the Working mark every other running thing uses (StatusIcon), and its edge is blue,
// the color the task's path uses for now. One that has not started is a wait: the clock, and a dashed box.
// One that finished uses the checks mark, or the mark a checks step on the path uses when it failed or stopped
// (kinds.ts). The edge says how it went. A failure of the default branch is not this change's, so it is drawn
// as a box with nothing the matter.
function face(check: PullCheck, held: boolean, onBase: boolean) {
  const icon = { size: 15, style: { flexShrink: 0, marginTop: 2 } as const };
  if (!ended(check)) {
    if (check.status === "queued") return { edge: "neutral" as const, dashed: true, mark: <IconClock {...icon} color={KIND_COLORS.wait} /> };
    return { edge: "blue" as const, dashed: false, mark: <span style={icon.style}><StatusIcon status="running" size={15} /></span> };
  }
  if (check.ended === "failed" && !held && !onBase) return { edge: "red" as const, dashed: false, mark: <IconCircleX {...icon} color={KIND_COLORS.checks} /> };
  if (endedAs(check) === "stopped" && !held && !onBase) return { edge: "neutral" as const, dashed: false, mark: <IconPlayerStop {...icon} color={KIND_COLORS.checks} /> };
  return { edge: "teal" as const, dashed: false, mark: <IconChecks {...icon} color={KIND_COLORS.checks} /> };
}

function detail(check: PullCheck, held: boolean, onBase: boolean): string | null {
  if (!ended(check)) return check.status === "queued" ? "Waiting to start" : null;
  if (onBase) return "Fails on the default branch too";
  if (held && endedAs(check) !== "passed") return "Did not pass";
  if (check.skipped) return "Skipped";
  if (endedAs(check) === "stopped" && check.said) return check.said;
  return null;
}

interface JobNode extends FlowNode {
  check: PullCheck;
}

function nodesOf(flow: PullFlow, byName: Map<string, PullCheck>): JobNode[] {
  const checksOf = new Map(flow.jobs.map((job) => [job.id, job.checks.filter((name) => byName.has(name))]));
  const nodes: JobNode[] = [];
  for (const job of flow.jobs) {
    const needs = job.needs.flatMap((id) => checksOf.get(id) ?? []);
    for (const name of checksOf.get(job.id) ?? []) {
      const check = byName.get(name);
      if (check) nodes.push({ id: name, needs, check });
    }
  }
  return nodes;
}

function passed(flow: PullFlow, byName: Map<string, PullCheck>): boolean {
  const known = flow.jobs.flatMap((job) => job.checks).map((name) => byName.get(name)).filter((check): check is PullCheck => !!check);
  return known.length > 0 && known.every((check) => ended(check) && endedAs(check) === "passed");
}

function passedLine(flow: PullFlow, byName: Map<string, PullCheck>): string {
  const known = flow.jobs.flatMap((job) => job.checks).map((name) => byName.get(name)).filter((check): check is PullCheck => !!check);
  const skipped = known.filter((check) => check.skipped).length;
  const parts: string[] = [];
  if (known.length - skipped) parts.push(`${known.length - skipped} passed`);
  if (skipped) parts.push(`${skipped} skipped`);
  return parts.join(", ");
}

function showRow(name: string) {
  document.getElementById(`check-${name}`)?.scrollIntoView({ block: "center" });
}

// Whether a workflow is drawn as one closed box: its checks have all passed, and nobody opened it. A later read whose
// checks are running or failed draws the jobs, even of a workflow that was closed before.
function closed(flow: PullFlow, byName: Map<string, PullCheck>, opened: ReadonlySet<string>): boolean {
  return passed(flow, byName) && !opened.has(flow.path);
}

// How wide the stage must be to hold this commit's jobs side by side: at least one job. While the step still waits,
// workflows close by themselves as they pass, and the stages must not move under someone watching. So the width is then
// the deepest workflow, open or closed. opened: the checks are over, and these are the workflows a person opened. Nothing
// closes by itself there, so the width is the deepest workflow drawn open, and a finished task keeps its stages narrow.
export function pictureWidth(checks: PullChecks, opened?: ReadonlySet<string>): number {
  const byName = new Map(checks.checks.map((check) => [check.name, check]));
  let columns = 1;
  for (const flow of checks.flows ?? []) {
    if (opened && closed(flow, byName, opened)) continue;
    const nodes = nodesOf(flow, byName);
    if (nodes.length) columns = Math.max(columns, place(nodes).columns.length);
  }
  return columnsWidth(columns) + PICTURE_PAD;
}

function JobCard({ node, held, onBase, now, onRow }: { node: JobNode; held: boolean; onBase: boolean; now: number; onRow?: (name: string) => void }) {
  const { check } = node;
  const shown = face(check, held, onBase);
  const took = ran(check, now);
  const note = detail(check, held, onBase);
  const instead = replacedNote(check);
  const going = !ended(check) && check.status !== "queued";
  return (
    <DiagramCard
      edge={shown.edge}
      dashed={shown.dashed}
      icon={shown.mark}
      title={<Text size="sm" fw={600} lh={1.25} style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere" }}>{jobName(check.name)}</Text>}
      href={check.url || undefined}
      onClick={check.url ? undefined : () => (onRow ? onRow(check.name) : showRow(check.name))}
      testId={`flow-${check.name}`}
    >
      {note && <Text size="xs" c="dimmed">{note}</Text>}
      {instead && <Text size="xs" c="dimmed">{instead}</Text>}
      {took !== null && (
        <Text size="xs" ff="monospace" c={going ? "blue" : undefined} fw={going ? 600 : undefined}>
          {`${duration(took)}${going ? " so far" : ""}`}
        </Text>
      )}
    </DiagramCard>
  );
}

const iconStyle = { flexShrink: 0, marginTop: 2 } as const;

// How a whole workflow stands, from its jobs. The edge is the same one a job uses. A failure that is not this
// change's (the default branch, or a hold) does not turn the workflow red.
function workflowFace(nodes: JobNode[], held: boolean, onBase: (name: string) => boolean): { edge: BoxColor; dashed: boolean; mark: ReactNode } {
  const icon = { size: 15, style: iconStyle };
  const checks = nodes.map((node) => node.check);
  if (checks.some((check) => !ended(check) && check.status !== "queued")) {
    return { edge: "blue", dashed: false, mark: <span style={iconStyle}><StatusIcon status="running" size={15} /></span> };
  }
  if (checks.every((check) => !ended(check))) return { edge: "neutral", dashed: true, mark: <IconClock {...icon} color={KIND_COLORS.wait} /> };
  if (checks.some((check) => check.ended === "failed" && !held && !onBase(check.name))) {
    return { edge: "red", dashed: false, mark: <IconCircleX {...icon} color={KIND_COLORS.checks} /> };
  }
  if (checks.some((check) => ended(check) && endedAs(check) === "stopped" && !held && !onBase(check.name))) {
    return { edge: "neutral", dashed: false, mark: <IconPlayerStop {...icon} color={KIND_COLORS.checks} /> };
  }
  return { edge: "teal", dashed: false, mark: <IconChecks {...icon} color={KIND_COLORS.checks} /> };
}

// One workflow's box. The left edge says how it stands, in the same widths as every other box.
function Frame({ edge, dashed, children, testId }: { edge: BoxColor; dashed?: boolean; children: ReactNode; testId?: string }) {
  const colors = useBoxBorder();
  return (
    <div data-testid={testId} style={{
      borderRadius: 10,
      borderStyle: dashed ? "dashed" : "solid",
      borderLeftStyle: "solid",
      borderTopWidth: BOX_BORDER_WIDTH,
      borderRightWidth: BOX_BORDER_WIDTH,
      borderBottomWidth: BOX_BORDER_WIDTH,
      borderLeftWidth: BOX_EDGE_WIDTH,
      borderTopColor: colors.neutral,
      borderRightColor: colors.neutral,
      borderBottomColor: colors.neutral,
      borderLeftColor: colors[edge],
      padding: "8px 10px 10px",
    }}>
      {children}
    </div>
  );
}

// The tick from the shared line into one workflow. The line says these run at the same time.
function Branch({ children }: { children: ReactNode }) {
  return (
    <div style={{ position: "relative" }}>
      <div aria-hidden style={{ position: "absolute", left: -16, top: 20, width: 16, height: LINE_WIDTH, background: LINE }} />
      {children}
    </div>
  );
}

function OneFlow({ flow, byName, held, onBase, now, stacked, opened, onOpen, onRow }: { flow: PullFlow; byName: Map<string, PullCheck>; held: boolean; onBase: (name: string) => boolean; now: number; stacked: boolean; opened: ReadonlySet<string>; onOpen: (path: string) => void; onRow?: (name: string) => void }) {
  const nodes = nodesOf(flow, byName);
  if (!nodes.length) return null;
  if (closed(flow, byName, opened)) {
    return (
      <Branch>
        <DiagramCard
          edge="teal"
          icon={<IconChecks size={15} color={KIND_COLORS.checks} style={iconStyle} />}
          title={<Text size="sm" fw={600} style={{ flex: 1 }}>{flow.name}</Text>}
          onClick={() => onOpen(flow.path)}
          testId={`flow-closed-${flow.path}`}
        >
          <Text size="xs" c="dimmed">{passedLine(flow, byName)}</Text>
        </DiagramCard>
      </Branch>
    );
  }
  const shown = workflowFace(nodes, held, onBase);
  return (
    <Branch>
      <Frame edge={shown.edge} dashed={shown.dashed} testId={`flow-open-${flow.path}`}>
        <div style={{ display: "flex", gap: 8, alignItems: "flex-start", marginBottom: 8 }}>
          {shown.mark}
          <Text size="sm" fw={700} style={{ flex: 1 }}>{flow.name}</Text>
        </div>
        <Flow stacked={stacked} nodes={nodes} label={`${flow.name}: the jobs in the order they run`} card={(node) => <JobCard node={node} held={held} onBase={onBase(node.id)} now={now} onRow={onRow} />} />
      </Frame>
    </Branch>
  );
}

// The commit's workflows, each its own box on one line: none waits on another. A workflow whose checks have
// all passed starts closed. A check that is no job of these is "Other checks", with no lines between them.
// stacked: the job columns run down the page. onRow: a job with no log, which the timeline uses to open the
// Checks tab at that row. now: the clock the page counts a running job by, the same one the table uses.
// past: the step no longer waits for these checks. opened, onOpen: the passed workflows a person opened, by their
// paths, for a caller that sizes the picture by them. Without them the diagram keeps its own.
export function CheckDiagram({ checks, held, now, past = false, stacked = false, opened, onOpen, onRow }: { checks: PullChecks; held: boolean; now: number; past?: boolean; stacked?: boolean; opened?: ReadonlySet<string>; onOpen?: (path: string) => void; onRow?: (name: string) => void }) {
  const [own, setOwn] = useState<ReadonlySet<string>>(new Set());
  const flows = checks.flows ?? [];
  const byName = new Map(checks.checks.map((check) => [check.name, check]));
  if (!flows.length) return null;
  const named = new Set(flows.flatMap((flow) => flow.jobs.flatMap((job) => job.checks)));
  const loose = checks.checks.filter((check) => !named.has(check.name));
  const onBase = (name: string) => new Set(checks.inherited ?? []).has(name);
  const looseNodes: JobNode[] = loose.map((check) => ({ id: check.name, needs: [], check }));
  const looseFace = looseNodes.length ? workflowFace(looseNodes, held, onBase) : null;
  const together = past
    ? "These ran at the same time. None waited on another."
    : checks.of === "merge"
      ? "These run at the same time. None waits on another. The task closes when every one has passed."
      : "These run at the same time. None waits on another. The review starts when every one has passed.";
  return (
    <div data-testid="check-flows">
      <Text size="xs" c="dimmed" mb={8} data-testid="checks-together">{together}</Text>
      <div style={{ position: "relative", marginLeft: 18, display: "flex", flexDirection: "column", gap: 12 }}>
        <div aria-hidden style={{ position: "absolute", left: -16, top: 18, bottom: 18, width: LINE_WIDTH, background: LINE }} />
        {flows.map((flow) => (
          <OneFlow key={flow.path} flow={flow} byName={byName} held={held} onBase={onBase} now={now} stacked={stacked} opened={opened ?? own} onOpen={onOpen ?? ((path) => setOwn((paths) => new Set(paths).add(path)))} onRow={onRow} />
        ))}
        {looseFace && (
          <Branch>
            <Frame edge={looseFace.edge} dashed={looseFace.dashed} testId="flow-other">
              <div style={{ display: "flex", gap: 8, alignItems: "flex-start", marginBottom: 8 }}>
                {looseFace.mark}
                <Text size="sm" fw={700} style={{ flex: 1 }}>Other checks</Text>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {looseNodes.map((node) => <JobCard key={node.id} node={node} held={held} onBase={onBase(node.id)} now={now} onRow={onRow} />)}
              </div>
            </Frame>
          </Branch>
        )}
      </div>
    </div>
  );
}
