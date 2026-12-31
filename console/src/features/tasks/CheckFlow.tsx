import { useState } from "react";
import { Text } from "@mantine/core";
import { IconChecks, IconCircleX, IconClock, IconPlayerStop } from "@tabler/icons-react";
import type { PullCheck, PullChecks, PullFlow } from "../../api";
import { StatusIcon } from "../../components/StatusIcon";
import { duration } from "../../display";
import { DiagramCard } from "../../diagram/Card";
import { Flow, type FlowNode } from "../../diagram/Flow";
import { KIND_COLORS } from "./kinds";
import { ended, endedAs, ran, replacedNote } from "./checkState";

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

function JobCard({ node, held, onBase, now }: { node: JobNode; held: boolean; onBase: boolean; now: number }) {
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
      title={<Text size="sm" fw={600} lh={1.25} style={{ flex: 1, minWidth: 0, overflowWrap: "anywhere" }}>{check.name}</Text>}
      href={check.url || undefined}
      onClick={check.url ? undefined : () => showRow(check.name)}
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

function OneFlow({ flow, byName, held, onBase, now }: { flow: PullFlow; byName: Map<string, PullCheck>; held: boolean; onBase: (name: string) => boolean; now: number }) {
  const nodes = nodesOf(flow, byName);
  // Set when the user opens a workflow that has passed. The closed box is drawn only while the checks have
  // passed: a later read whose checks are running or failed shows the jobs, even if this one was closed before.
  const [opened, setOpened] = useState(false);
  if (!nodes.length) return null;
  if (passed(flow, byName) && !opened) {
    return (
      <DiagramCard
        edge="teal"
        icon={<IconChecks size={15} color={KIND_COLORS.checks} style={{ flexShrink: 0, marginTop: 2 }} />}
        title={<Text size="sm" fw={600} style={{ flex: 1 }}>{flow.name}</Text>}
        onClick={() => setOpened(true)}
        testId={`flow-closed-${flow.path}`}
      >
        <Text size="xs" c="dimmed">{passedLine(flow, byName)}</Text>
      </DiagramCard>
    );
  }
  return (
    <div>
      <Text size="sm" fw={650} mb={8}>{flow.name}</Text>
      <Flow nodes={nodes} label={`${flow.name}: the jobs in the order they run`} card={(node) => <JobCard node={node} held={held} onBase={onBase(node.id)} now={now} />} />
    </div>
  );
}

// The commit's workflows, each as the jobs that wait on each other. One whose checks have all passed starts
// closed. A check that is no job of these is drawn with the others, with no lines. now: the clock the page
// counts a running job by, the same one the table uses.
export function CheckDiagram({ checks, held, now }: { checks: PullChecks; held: boolean; now: number }) {
  const flows = checks.flows ?? [];
  const byName = new Map(checks.checks.map((check) => [check.name, check]));
  if (!flows.length) return null;
  const named = new Set(flows.flatMap((flow) => flow.jobs.flatMap((job) => job.checks)));
  const loose = checks.checks.filter((check) => !named.has(check.name));
  const onBase = (name: string) => new Set(checks.inherited ?? []).has(name);
  return (
    <div data-testid="check-flows" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {flows.map((flow) => (
        <OneFlow
          key={flow.path}
          flow={flow}
          byName={byName}
          held={held}
          onBase={onBase}
          now={now}
        />
      ))}
      {loose.length > 0 && (
        <div>
          <Text size="sm" fw={650} mb={8}>Other checks</Text>
          <Flow
            nodes={loose.map((check) => ({ id: check.name, needs: [], check }))}
            label="Checks that are not a job of a workflow"
            card={(node) => <JobCard node={node} held={held} onBase={onBase(node.id)} now={now} />}
          />
        </div>
      )}
    </div>
  );
}
