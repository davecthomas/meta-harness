import { useState } from "react";
import { Anchor, Group, SegmentedControl, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api, type MhEvent } from "../../api";
import { DataTable, ErrorAlert } from "../../components/ui";
import { candidateName } from "../tasks/path";
import { useData } from "../../data";
import { Refreshing } from "../../components/Refreshing";
import { dateTimeWithZone, share } from "../../display";

// The decisions a model or Muxxy's own rules made about the work, newest first: which model a task was sent
// to, what a reviewer said of a pull request, and what was done to get a stuck task moving. Each row says who
// decided and what they decided, in columns of their own.
//
// It once listed every run and merge as a "decision" in one sentence, and every row read "A task run on…":
// a run ending is a result, and nothing was decided. Those are on each task's page.

export const DECISIONS: Record<string, string> = {
  task_routed: "Choosing a model",
  pull_request_reviewed: "Reviewing a pull request",
  remedy_applied: "Fixing a stuck task",
};

export interface Decision {
  kind: string;
  // Who decided: a model, the classifier, the Task Manager or the Goal Planner.
  by: string;
  // What they decided.
  what: string;
}

export function decisionOf(e: MhEvent): Decision {
  const p = e.payload ?? {};
  const kind = DECISIONS[e.event_type] ?? e.event_type;
  switch (e.event_type) {
    case "task_routed": {
      const first = Array.isArray(p.candidates) && p.candidates.length ? candidateName(String(p.candidates[0])) : "";
      const sure = p.method === "classifier" && typeof p.confidence === "number" ? `, ${share(p.confidence)} sure` : "";
      // The classifier that picked the tier, by name: a fallback answers when the main one cannot. A route from
      // before Muxxy recorded it says only that the classifier did.
      const named = typeof p.classifier === "string" ? p.classifier : "";
      const by = p.method === "classifier" || named ? (named || "The classifier model") : `Muxxy's routing rules (${p.method})`;
      return { kind, by, what: `Sent the task to the ${p.tier} tier${sure}${first ? `. It runs first on ${first}` : ""}` };
    }
    case "pull_request_reviewed": {
      const found = Number(p.findings) || 0;
      const what = p.verdict === "clean" ? `Approved it, in review ${p.round}` : `Asked for changes in review ${p.round}: ${found} problem${found === 1 ? "" : "s"} found`;
      return { kind, by: candidateName(String(p.reviewer ?? "")), what };
    }
    case "remedy_applied":
      return {
        kind,
        by: e.actor === "planner" ? "The Goal Planner" : "The Task Manager",
        what: `${String(p.did ?? "")}${p.because ? `, because ${String(p.because).replace(/\.$/, "")}` : ""}`,
      };
    default:
      return { kind, by: e.actor ?? "", what: e.event_type };
  }
}

export function Decisions() {
  const [kind, setKind] = useState("all");
  const types = kind === "all" ? Object.keys(DECISIONS) : [kind];
  const { data: found, error, refreshing } = useData(api.recentEvents(types, 200), { keep: true });
  // Newest first.
  const events = found && [...found].reverse();
  return (
    <>
      <Group mb="md" gap="sm">
        <SegmentedControl
          size="xs"
          value={kind}
          onChange={setKind}
          data={[{ value: "all", label: "All" }, ...Object.entries(DECISIONS).map(([value, label]) => ({ value, label }))]}
        />
        <Refreshing on={refreshing} />
      </Group>
      <ErrorAlert error={error} />
      {events && events.length > 0 && (
        <DataTable head={["When", "Task", "About", "Decided by", "What was decided"]} minWidth={900}>
          {events.map((e) => {
            const decided = decisionOf(e);
            return (
              <Table.Tr key={e.event_id} data-testid="decision">
                {/* The short columns stay on one line, so the decision itself has the width. */}
                <Table.Td style={{ whiteSpace: "nowrap" }}><Text size="sm" c="dimmed">{dateTimeWithZone(e.time_utc)}</Text></Table.Td>
                <Table.Td style={{ whiteSpace: "nowrap" }}>{e.task_id ? <Anchor component={Link} to={`/tasks/${e.task_id}`} size="sm" ff="monospace">{e.task_id}</Anchor> : <Text size="sm" c="dimmed">No task</Text>}</Table.Td>
                <Table.Td style={{ whiteSpace: "nowrap" }}><Text size="sm">{decided.kind}</Text></Table.Td>
                <Table.Td style={{ whiteSpace: "nowrap" }}><Text size="sm" fw={500}>{decided.by}</Text></Table.Td>
                <Table.Td><Text size="sm">{decided.what}</Text></Table.Td>
              </Table.Tr>
            );
          })}
        </DataTable>
      )}
    </>
  );
}
