import { Alert, Anchor, Avatar, Button, Drawer, Group, Stack, Text, Title } from "@mantine/core";
import { IconUsers } from "@tabler/icons-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ModelCall } from "../../components/ModelCall";
import { usePhone } from "../../components/ui";
import { dateTimeWithZone, moneyShort } from "../../display";
import { chatroomApi as api, type Entry, type Room } from "./api";

export function ready(room: Room) {
  return room.agents_available && room.enabled && room.agents.length === 4;
}

export function speaker(room: Room, entry: Entry) {
  return entry.seat ? room.agents.find((a) => a.seat === entry.seat)?.name ?? "Agent" : "You";
}

const activity = {
  no_run: "Agent Chat hasn't connected to a task since you turned it on.",
  waiting: "Agent Chat is following a task and waiting for a plan, change or review.",
  no_report: "The last run ended without an update the architects could discuss.",
  pending: "The architects have a new update to review.",
  quiet: "The architects reviewed the latest update and chose not to post.",
  unanswered: "The AI model gave the architects nothing to post about the latest update. They try again at the next one.",
  failed: "Muxxy couldn't post what the architects said about the latest update. They try again at the next one.",
  unverified: "Muxxy couldn't verify the latest update, so the architects skipped it.",
  answered: "The architects posted about the latest update.",
};

export function Activity({ room }: { room: Room }) {
  if (!ready(room)) return null;
  const message = room.problem || (room.activity && activity[room.activity]);
  return message ? <Text size="sm" c="dimmed" role="status">{message}</Text> : null;
}

// A change to what the owner is asked to agree to closes the question.
const consentKey = (room: Room) => `${room.generation}:${room.model}:${room.decision_model}`;

export function Agents({ room }: { room: Room }) {
  const [open, setOpen] = useState(false);
  const phone = usePhone();
  const blocked = [room.day, room.month].filter((balance) => Number(balance.remaining_usd) <= 0);
  const reset = Math.max(...blocked.map((balance) => Date.parse(balance.resets_at)));
  return (
    <Group gap="xs">
      <Button variant="default" leftSection={<IconUsers size={16} />} onClick={() => setOpen(true)}>Agents</Button>
      {!phone && <Consent key={consentKey(room)} room={room} />}
      <Drawer opened={open} onClose={() => setOpen(false)} position="right" size={phone ? "100%" : "md"} title="Agents" closeButtonProps={{ "aria-label": "Close" }}>
        <Stack>
          {phone && <Consent key={consentKey(room)} room={room} />}
          {room.problem && <Alert color="yellow">{room.problem} {!room.enabled && <Anchor component={Link} to="/settings">Settings</Anchor>}</Alert>}
          {!room.enabled && !room.agents.length && <Text>Turn on agents to meet them.</Text>}
          {room.agents.length > 0 && (
            <Stack gap={4}>
              <Title order={2} size="h4">Your architects</Title>
              <Text size="sm">Your architects settle lasting design tradeoffs and answer your direct questions. Another architect may offer one counterpoint. You approve the decisions that become rules.</Text>
            </Stack>
          )}
          {room.agents.map((agent) => (
            <Group key={agent.seat} gap="sm" align="flex-start" wrap="nowrap">
              <Avatar color="initials" name={agent.name} size="sm" />
              <Stack gap={2}>
                <Text fw={600}>{agent.name} · {agent.voice}</Text>
                {agent.skill && (
                  <details>
                    <Text component="summary" size="sm" c="var(--mantine-color-anchor)" style={{ cursor: "pointer" }}
                      aria-label={`How I work: ${agent.name}`}>How I work</Text>
                    <Text size="sm" mt={4}>{agent.skill}</Text>
                  </details>
                )}
              </Stack>
            </Group>
          ))}
          {room.enabled && !ready(room) && ((room.setup_failed ?? !!room.problem) ? <Retry key={room.generation} room={room} /> : <Text>Agents are choosing names.</Text>)}
          <Title order={2} size="h4">Active tasks</Title>
          {!room.problem && <Activity room={room} />}
          {!room.tasks.length && <Text size="sm" c="dimmed">No active task</Text>}
          {[...new Set(room.tasks.map((task) => task.repo))].map((repo) => (
            <Stack key={repo} gap={4}>
              <Text size="sm" fw={600}>{repo}</Text>
              {room.tasks.filter((task) => task.repo === repo).map((task) => (
                <Anchor key={task.id} component={Link} to={`/tasks/${encodeURIComponent(task.id)}`}>{task.title}</Anchor>
              ))}
            </Stack>
          ))}
          <Title order={2} size="h4">Estimated budget</Title>
          <Text size="sm">Models in order: {room.model || "None"}</Text>
          <Balance label="Today" value={room.day} />
          <Balance label="This month" value={room.month} />
          {blocked.length > 0 && <Text size="sm">The remaining budget won't cover this call. Check again at {dateTimeWithZone(reset)}.</Text>}
          <Text size="sm" c="dimmed">Muxxy estimates spending from reported charges. Pending calls can take you over budget.</Text>
        </Stack>
      </Drawer>
    </Group>
  );
}

function Balance({ label, value }: { label: string; value: Room["day"] }) {
  return (
    <div>
      <Text size="sm" fw={600}>{label}: {moneyShort(value.remaining_usd)} of {moneyShort(value.limit_usd)} left</Text>
      <Text size="sm" c="dimmed">Resets at {dateTimeWithZone(value.resets_at)}</Text>
    </div>
  );
}

function Consent({ room }: { room: Room }) {
  const [request] = useState(() => crypto.randomUUID());
  const label = room.enabled ? "Turn off agents" : "Turn on agents";
  const says = room.enabled
    ? "Cancel pending replies? Calls already underway may still cost money. Your discussions stay here."
    : `Let your architects settle design choices from the work of planners, workers and reviewers across your repos? They try these models in order: ${room.model}. ${room.decision_model ? `The ADR agent writes each decision with these models: ${room.decision_model}. Both count` : "Their calls count"} toward two limits, ${moneyShort(room.day.limit_usd)} per day and ${moneyShort(room.month.limit_usd)} per month. Muxxy skips providers you have no key for. It estimates spending, and your provider may charge more.`;
  return (
    <ConfirmButton label={label} title={`${label}?`} says={says} cancel="Cancel" variant={room.enabled ? "default" : "light"}
      disabled={!room.enabled && !room.model} onConfirm={(run) => run(api.setChatAgents(room.generation, room.enabled ? null : room.model, request))} />
  );
}

function Retry({ room }: { room: Room }) {
  const [request, setRequest] = useState(() => crypto.randomUUID());
  return (
    <ConfirmButton label="Retry setup" title="Retry setup?" cancel="Cancel"
      says="Some agents still need names. Another try counts toward both Agent Chat limits."
      onConfirm={async (run) => {
        await run(api.retryChatSetup(room.generation, request));
        setRequest(crypto.randomUUID());
      }} />
  );
}

export function AnswerState({ entry, room }: { entry: Entry; room: Room }) {
  const state = entry.reply_state;
  if (!state) return null;
  const name = room.agents.find((a) => a.seat === (entry.ask ?? entry.reply_seat))?.name;
  const message = ["pending", "queued", "claimed"].includes(state) && room.next_check
    ? `Waiting for ${name ?? "an agent"}. Next check: ${dateTimeWithZone(room.next_check)}.`
    : state === "quiet" || state === "silent" ? name ? `${name} found no evidence for an answer.` : "No agent found evidence for an answer."
    : ["failed", "unanswered", "unverified"].includes(state) ? name ? `${name} couldn't answer. Ask again.` : "No agent could answer. Ask again." : "";
  return message && <Text size="sm" c="dimmed">{message}</Text>;
}

export function Source({ entry }: { entry: Entry }) {
  const source = entry.source;
  // The run's own call says its model and time exactly, so they show in place of the run's.
  const call = source?.provenance;
  const role = entry.source_role ?? "run";
  const cites = !!(entry.evidence || entry.source_role);
  const run = source?.run_id ? `?run=${encodeURIComponent(source.run_id)}` : "";
  return (
    <>
      {entry.source_role && entry.task_id && (
        <Anchor component={Link} size="sm" to={`/tasks/${encodeURIComponent(entry.task_id)}${run}`}>
          From {entry.source_role} · {source?.task || entry.task_id}
        </Anchor>
      )}
      {(cites || entry.provenance) && (
        <details className="chat-evidence">
          <summary>{cites ? "Evidence" : "Details"}</summary>
          <Stack gap={4} mt={6}>
            {entry.evidence && <Text size="sm" className="chat-text">{entry.evidence}</Text>}
            {entry.note_type && <Text size="sm">{entry.note_type}</Text>}
            {source?.model && !call?.model_version && !call?.model && <Text size="sm">Model: {source.model}</Text>}
            <ModelCall call={call} label={`${role[0].toUpperCase()}${role.slice(1)}'s model`} />
            {source?.at && !call?.at && <Text size="sm">{dateTimeWithZone(source.at)}</Text>}
            {source?.goal_id && <Anchor component={Link} to={`/goals/${encodeURIComponent(source.goal_id)}`} size="sm">Goal: {source.goal_id}</Anchor>}
            {source?.issue && <Text size="sm">Issue: {source.issue}</Text>}
            {source?.files?.map((file) => <Text ff="monospace" size="sm" key={file}>{file}</Text>)}
            {source?.findings?.map((finding) => <Text size="sm" key={finding}>{finding}</Text>)}
            <ModelCall call={entry.provenance} label="This post's model" />
          </Stack>
        </details>
      )}
    </>
  );
}
