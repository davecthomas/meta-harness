import { Details, Said } from "../../components/Said";
import { useEffect, useRef, useState } from "react";
import { Badge, Code, Collapse, Group, Paper, Stack, Text, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight, IconFile, IconRobot, IconSettings } from "@tabler/icons-react";
import type { MhEvent } from "../../api";
import { callDuration, modelName, modelNames, money } from "../../display";
import { ModelCall } from "../../components/ModelCall";
import { ToolCall } from "../../components/ToolCall";
import { callModel, callOf, callTitle, modelCallText } from "../../toolCalls";
import { provenanceLine } from "./provenanceHeaders";
import { writingLine } from "./writing";
import { summaryLine } from "./summaries";
import { handedOver } from "./handover";

// One entry on the timeline: a turn with what happened in it, or an event between turns.
export type Entry =
  | { kind: "turn"; turn: number; position: number; text: string; models: MhEvent[]; tools: Tool[]; files: string[]; compacted: boolean; planned: boolean }
  // raw: what the event recorded for the log, drawn after the line through Said.
  // hidden: what the event recorded that names paths and ids, drawn only under Details.
  | { kind: "status"; position: number; text: string; error: boolean; raw?: string; hidden?: string }
  | { kind: "prompt"; position: number; template: string; prompt: string; runKind: string };

export interface Tool {
  id: string;
  tool: string;
  args: unknown;
  output: unknown;
  ok: boolean | null;
  duration_ms: number | null;
}

// What an event recorded for the log under these names, joined: a page draws it through Said.
function recorded(payload: Record<string, unknown>, ...names: string[]): string {
  return names.map((name) => payload[name]).filter(Boolean).map(String).join(": ");
}

function short(value: unknown, n: number): string {
  const text = typeof value === "string" ? value : JSON.stringify(value ?? "");
  return text.length > n ? `${text.slice(0, n)}…` : text;
}

// The task's events as turns, in order. Events of a turn are the ones between its turn_started and the next.
export function entries(events: MhEvent[]): Entry[] {
  const out: Entry[] = [];
  let turn: Extract<Entry, { kind: "turn" }> | null = null;
  const tools = new Map<string, Tool>();
  for (const e of [...events].sort((a, b) => a.position - b.position)) {
    const p = e.payload ?? {};
    switch (e.event_type) {
      case "run_prompt":
        // Recorded before its run starts, so it heads that run's turns.
        out.push({ kind: "prompt", position: e.position, template: String(p.template ?? ""), prompt: String(p.prompt ?? ""), runKind: String(p.kind ?? "") });
        turn = null;
        break;
      case "turn_started":
        turn = { kind: "turn", turn: Number(p.turn) || 0, position: e.position, text: "", models: [], tools: [], files: [], compacted: false, planned: false };
        out.push(turn);
        break;
      case "model_call":
        turn?.models.push(e);
        break;
      case "tool_call": {
        const tool: Tool = { id: String(p.tool_call_id ?? e.position), tool: String(p.tool ?? "?"), args: p.args, output: null, ok: null, duration_ms: null };
        tools.set(tool.id, tool);
        turn?.tools.push(tool);
        break;
      }
      case "tool_result": {
        const tool = tools.get(String(p.tool_call_id));
        if (tool) Object.assign(tool, { output: p.output, ok: !p.is_error, duration_ms: p.duration_ms ?? null });
        break;
      }
      case "file_changed":
        if (turn && !turn.files.includes(String(p.path))) turn.files.push(String(p.path));
        break;
      case "compacted":
        if (turn) turn.compacted = true;
        break;
      case "plan_updated":
        if (turn) turn.planned = true;
        break;
      case "turn_finished":
        if (turn && p.text) turn.text = String(p.text);
        break;
      case "task_routed":
        out.push({ kind: "status", position: e.position, text: `Routed to tier ${p.tier}`, hidden: modelNames(p.candidates ?? []), error: false });
        break;
      case "attempt_finished":
        out.push({ kind: "status", position: e.position, text: `Attempt ${p.attempt}: ${p.decision}, ${money(p.spent_usd)}`, raw: recorded(p, "detail"), hidden: modelName(String(p.candidate ?? "")), error: p.decision !== "finished" && !handedOver(p) });
        turn = null;
        break;
      case "run_finished":
        out.push({ kind: "status", position: e.position, text: `Run ${p.status}`, raw: recorded(p, "end_reason", "error"), error: p.status !== "FINISHED" && !handedOver(p) });
        turn = null;
        break;
      case "pull_request_opened":
        out.push({ kind: "status", position: e.position, text: `Pull request opened: ${p.pr_url}`, error: false });
        break;
      case "operator_message":
        out.push({ kind: "status", position: e.position, text: `${e.actor ?? "Operator"}: ${p.when === "stop" ? "stop after this turn" : `${p.text} (${p.when === "after_stop" ? "after it stops" : "next turn"})`}`, error: false });
        break;
      case "task_question_asked":
        out.push({ kind: "status", position: e.position, text: `${e.actor ?? "Operator"} asks`, raw: String(p.question ?? ""), error: false });
        break;
      case "task_question_answered":
        out.push({ kind: "status", position: e.position, text: "Muxxy", raw: String(p.answer ?? ""), error: false });
        break;
      case "task_held":
        out.push({ kind: "status", position: e.position, text: "Waiting its turn", hidden: recorded(p, "reason"), error: false });
        break;
      case "task_admitted":
        out.push({ kind: "status", position: e.position, text: "The task's turn came, so its run starts", error: false });
        break;
      case "writing_checked":
        out.push({ kind: "status", position: e.position, text: writingLine(p), error: false });
        break;
      case "provenance_added":
        out.push({ kind: "status", position: e.position, text: provenanceLine(p), error: false });
        break;
      case "pull_request_summary":
        out.push({ kind: "status", position: e.position, text: summaryLine(p), error: false });
        break;
      case "task_status_changed":
        out.push({ kind: "status", position: e.position, text: `Status ${p.from} → ${p.to}`, raw: recorded(p, "reason"), error: p.to === "failed" });
        break;
    }
  }
  return out;
}

function ToolRow({ tool }: { tool: Tool }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <UnstyledButton onClick={() => setOpen((o) => !o)} w="100%" aria-expanded={open}>
        <Group gap={6} wrap="nowrap">
          {open ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />}
          <Code>{tool.tool}</Code>
          <Text size="xs" ff="monospace" c="dimmed" truncate style={{ flex: 1 }}>{callTitle(tool.tool, tool.args)}</Text>
          {tool.duration_ms !== null && <Text size="xs" c="dimmed">{callDuration(tool.duration_ms)}</Text>}
          {tool.ok !== null && <Badge size="xs" variant="light" color={tool.ok ? "teal" : "red"}>{tool.ok ? "ok" : "error"}</Badge>}
        </Group>
      </UnstyledButton>
      <Collapse expanded={open}>
        <Stack gap={4} mt={4} ml={20}>
          <ToolCall tool={tool.tool} args={tool.args} output={tool.output} error={tool.ok === false} />
        </Stack>
      </Collapse>
    </div>
  );
}

// A run's prompt, collapsed to its template's name, opening to the full text the run was given.
function PromptRow({ entry }: { entry: Extract<Entry, { kind: "prompt" }> }) {
  const [open, setOpen] = useState(false);
  return (
    <Paper p="sm" withBorder data-testid="prompt">
      <UnstyledButton onClick={() => setOpen((o) => !o)} w="100%" aria-expanded={open}>
        <Group gap={6} wrap="nowrap">
          {open ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />}
          <Text size="xs" fw={600} c="dimmed">Prompt</Text>
          <Code>{entry.template}</Code>
          {entry.runKind && entry.runKind !== "task" && <Badge size="xs" variant="light">{entry.runKind} run</Badge>}
        </Group>
      </UnstyledButton>
      <Collapse expanded={open}>
        <Code block mt={6} style={{ whiteSpace: "pre-wrap" }}>{entry.prompt}</Code>
      </Collapse>
    </Paper>
  );
}

function ModelLine({ e }: { e: MhEvent }) {
  const p = e.payload ?? {};
  const call = callOf(p);
  if (!p.model) return (
    <div>
      <Text size="xs" c="red">Model call failed{p.latency_ms == null ? "" : ` after ${callDuration(Number(p.latency_ms))}`}: <Said raw={short(recorded(p, "error") || p.error_code, 200)} inline /></Text>
      {call && <Details><ModelCall call={call} /></Details>}
    </div>
  );
  return (
    <Group gap={8}>
      <IconRobot size={14} />
      <Text size="xs" c="dimmed">Model call · {modelCallText(p)}</Text>
      <Details label="Model">{call ? <ModelCall call={call} /> : callModel(p)}</Details>
    </Group>
  );
}

// A task's run as a timeline of turns: the agent's message, its model calls, its tool calls (each opening to
// its arguments and output), and the files it changed. It stays on the newest entry unless scrolled up.
export function Timeline({ events }: { events: MhEvent[] }) {
  const list = entries(events);
  const box = useRef<HTMLDivElement | null>(null);
  const pinned = useRef(true);
  useEffect(() => {
    if (pinned.current && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [list.length, events.length]);
  return (
    <div
      ref={box}
      data-testid="timeline"
      style={{ maxHeight: "70vh", overflowY: "auto" }}
      onScroll={(e) => {
        const el = e.currentTarget;
        pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
      }}
    >
      <Stack gap="sm">
        {list.length === 0 && <Text size="sm" c="dimmed">Nothing yet: the task hasn't started. Each event shows here as it happens.</Text>}
        {list.map((entry) =>
          entry.kind === "prompt" ? (
            <PromptRow key={entry.position} entry={entry} />
          ) : entry.kind === "status" ? (
            <Group key={entry.position} gap={6}>
              <IconSettings size={14} />
              <Text size="xs" c={entry.error ? "red" : "dimmed"}>{entry.text}{entry.raw ? <>: <Said raw={entry.raw} inline /></> : null}</Text>
              {entry.hidden && <Details>{entry.hidden}</Details>}
            </Group>
          ) : (
            <Paper key={entry.position} p="sm" withBorder data-testid={`turn-${entry.turn}`}>
              <Stack gap={6}>
                <Group justify="space-between">
                  <Text size="xs" fw={600} c="dimmed">Turn {entry.turn}</Text>
                  <Group gap={4}>
                    {entry.planned && <Badge size="xs" variant="light" color="grape">plan updated</Badge>}
                    {entry.compacted && <Badge size="xs" variant="light">context compacted</Badge>}
                  </Group>
                </Group>
                {entry.text && <Text size="sm" style={{ whiteSpace: "pre-wrap" }}>{entry.text}</Text>}
                {entry.models.map((m) => <ModelLine key={m.position} e={m} />)}
                {entry.tools.map((t) => <ToolRow key={t.id} tool={t} />)}
                {entry.files.map((f) => (
                  <Group key={f} gap={6}>
                    <IconFile size={14} />
                    <Text size="xs" ff="monospace">{f}</Text>
                  </Group>
                ))}
              </Stack>
            </Paper>
          ),
        )}
      </Stack>
    </div>
  );
}
