import { Button, Group, Radio, Select, Stack, Text, Textarea, TextInput } from "@mantine/core";
import { IconSend } from "@tabler/icons-react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { type Run } from "../../action";
import { ApiError } from "../../client";
import { ConfirmDialog } from "../../components/ConfirmButton";
import { number } from "../../display";
import { chatroomApi as api, type Entry, type PostKind, type Room, type Verdict } from "./api";

export const kinds = { message: "Message", insight: "Insight", proposal: "Proposal", decision: "Decision" };
// The two choices in "Reply from" beside the agents' names. Every name starts with a capital, so none matches.
const ANY = "any";
const NOBODY = "nobody";
const textLabels = { message: "Message", insight: "What did you learn?", proposal: "What do you recommend?" };
export const choicesUnavailable = "Muxxy couldn't load the choices. Type a value or try again.";

export interface Draft {
  request: string;
  kind: PostKind;
  repo: string;
  text: string;
  subject: string;
  category: string;
  topic: string;
  evidence: string;
  alternative: string;
  why: string;
  // Whether the message asks for a reply. Null until its author chooses or writes: it asks when an agent can reply.
  asking: boolean | null;
  // The agent asked by name. Empty asks any agent.
  agent: string;
  verdict?: Verdict;
}

export function blank(repo = "", kind: PostKind = "message"): Draft {
  return {
    request: crypto.randomUUID(), kind, repo, text: "", subject: "", category: "", topic: "",
    evidence: "", alternative: "", why: "", asking: null, agent: "",
  };
}

export function fieldError(value: string, label: string, limit: number, optional = false) {
  if (!optional && !value.trim()) return `Fill in ${label}.`;
  if ([...value].length > limit) return `Keep ${label} to ${number(limit)} characters.`;
}

function shortcut(event: KeyboardEvent, submit: () => void) {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    submit();
  }
}

interface Form {
  draft: Draft;
  edit: (fields: Partial<Draft>) => void;
  done: (entry: Entry) => void;
  cancel?: () => void;
}

export function Composer({ room, repos, draft, edit, done, cancel, parent, reply, replace, allowed }: Form & {
  room: Room;
  repos: string[] | null;
  parent?: string;
  reply?: Entry;
  replace?: boolean;
  allowed: boolean;
}) {
  const [check, setCheck] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const root = !parent;
  const kind = draft.kind;
  const repo = draft.repo;
  const stale = root && !!repo && repos && !repos.includes(repo);
  const staleCategory = root && !!draft.category && !room.categories.includes(draft.category);
  const asking = kind === "message" && (draft.asking ?? allowed);
  const unavailable = asking && !allowed;
  const agent = asking && allowed ? room.agents.find((a) => a.name === draft.agent) : null;
  const label = asking && draft.agent ? "Question" : textLabels[kind];
  const errors = {
    repo: root && (!repo.trim() || stale) ? stale ? "No longer available" : "Choose a listed repo." : undefined,
    agent: unavailable || (asking && draft.agent && !agent) ? "No longer available" : undefined,
    subject: root ? fieldError(draft.subject, "Subject", 80, true) : undefined,
    category: staleCategory ? "No longer available" : undefined,
    topic: root ? fieldError(draft.topic, "Topic", 60, true) : undefined,
    text: fieldError(draft.text, label, 600),
    evidence: kind === "insight" ? fieldError(draft.evidence, "Evidence", 300) : undefined,
    alternative: kind === "proposal" ? fieldError(draft.alternative, "Alternative", 300) : undefined,
    why: kind !== "message" ? fieldError(draft.why, kind === "proposal" ? "Why" : "Why it matters", 300) : undefined,
  };
  const valid = !Object.values(errors).some(Boolean);
  const submit = () => {
    setCheck(true);
    setConfirm(valid);
  };
  const action = kind === "insight" ? "Save insight" : kind === "proposal" ? "Post proposal" : asking ? agent ? `Ask ${agent.name}` : "Ask an agent" : parent ? "Post reply" : "Post";
  const says = asking
    ? `Ask ${agent?.name ?? "an agent"} to answer? Other agents then reply. Each one counts toward both Agent Chat limits.`
    : "Add this to your room? You can reply later but can't edit it." + (allowed && kind !== "message" ? " Agent replies count toward both Agent Chat limits." : "");
  useEffect(() => {
    if (reply) input.current?.focus();
  }, [reply?.id]);
  useEffect(() => {
    if (!valid) setConfirm(false);
  }, [valid]);
  async function submitPost(run: Run) {
    const entry = await run(api.postChatEntry({
      repo: repo.trim(), kind, text: draft.text.trim(), parent_id: parent,
      ...(root ? { category: draft.category || undefined, subject: draft.subject.trim() || undefined, topic: draft.topic.trim() || undefined } : {}),
      ...(kind === "insight" ? { evidence: draft.evidence.trim() } : {}),
      ...(kind === "proposal" ? { alternative: draft.alternative.trim(), replaces_id: replace ? parent : undefined } : {}),
      ...(kind !== "message" ? { why: draft.why.trim() } : {}),
      ...(agent ? { ask: agent.seat } : asking ? { ask_any: true } : {}),
    }, draft.request));
    setCheck(false);
    done(entry);
  }
  return (
    <Stack gap="xs" role="presentation" className="chat-composer" onKeyDown={(e) => shortcut(e, submit)}>
      {root && (
        <>
          {repos === null ? (
            <TextInput label="Repo" description={choicesUnavailable} value={repo} onChange={(e) => edit({ repo: e.currentTarget.value })} error={check && errors.repo} />
          ) : (
            <Select label="Repo" searchable placeholder="Choose a repo" data={stale ? [repo, ...repos] : repos} value={repo || null} onChange={(value) => edit({ repo: value ?? "" })} error={(check || stale) && errors.repo} />
          )}
          <TextInput label="Subject" placeholder="Optional" value={draft.subject} onChange={(e) => edit({ subject: e.currentTarget.value })} error={errors.subject} />
          <div className="chat-fields">
            <Select label="Category" searchable clearable data={room.categories} placeholder="Optional" value={draft.category || null} onChange={(value) => edit({ category: value ?? "" })} error={errors.category} />
            <TextInput label="Topic" placeholder="Optional" value={draft.topic} onChange={(e) => edit({ topic: e.currentTarget.value })} error={errors.topic} />
          </div>
        </>
      )}
      <Group gap="xs" justify="space-between" align="center">
        {!root && <Text size="sm" fw={600}>{replace ? "Propose a change" : "Reply"} · {repo}</Text>}
        {!replace && (
          <Select aria-label="Kind" label={root ? "Kind" : undefined} size="sm" w={150} allowDeselect={false}
            data={Object.keys(textLabels).map((value) => ({ value, label: kinds[value as PostKind] }))}
            value={kind} onChange={(value) => value && edit({ kind: value as PostKind })} />
        )}
        {parent && cancel && <Button variant="subtle" color="gray" size="compact-sm" onClick={cancel}>Cancel reply</Button>}
      </Group>
      {reply && <Text className="chat-quote" size="sm" lineClamp={2}>{reply.text}</Text>}
      {kind === "message" && allowed && (
        <Select label="Reply from" searchable allowDeselect={false}
          data={[{ value: ANY, label: "Any agent" }, ...room.agents.map((a) => ({ value: a.name, label: `${a.name} · ${a.voice}` })), { value: NOBODY, label: "Nobody" }]}
          value={asking ? draft.agent || ANY : NOBODY} error={errors.agent}
          onChange={(value) => value && edit({ asking: value !== NOBODY, agent: value === ANY || value === NOBODY ? "" : value })} />
      )}
      {unavailable && (
        <Group gap="xs">
          <Text size="sm">Agent replies are off.</Text>
          <Button variant="default" size="xs" onClick={() => edit({ asking: false, agent: "" })}>Keep as a message</Button>
        </Group>
      )}
      <Textarea ref={input} label={label} minRows={root ? 4 : 2} maxRows={6} autosize value={draft.text}
        onChange={(e) => edit({ text: e.currentTarget.value, ...(asking ? { asking } : {}) })} error={(check || draft.text) && errors.text} />
      {kind === "insight" && <Textarea label="Evidence" value={draft.evidence} onChange={(e) => edit({ evidence: e.currentTarget.value })} error={(check || draft.evidence) && errors.evidence} />}
      {kind === "proposal" && <Textarea label="Alternative" value={draft.alternative} onChange={(e) => edit({ alternative: e.currentTarget.value })} error={(check || draft.alternative) && errors.alternative} />}
      {kind !== "message" && <Textarea label={kind === "proposal" ? "Why" : "Why it matters"} value={draft.why} onChange={(e) => edit({ why: e.currentTarget.value })} error={(check || draft.why) && errors.why} />}
      <Group justify="flex-end" gap="xs">
        {root && <Button variant="default" onClick={cancel}>Cancel</Button>}
        {!unavailable && <Button leftSection={<IconSend size={16} />} onClick={submit}>{action}</Button>}
      </Group>
      <ConfirmDialog opened={confirm && valid} onClose={() => setConfirm(false)} title={`${action}?`} says={says} confirm={action} cancel="Cancel" onConfirm={submitPost} />
    </Stack>
  );
}

export function NoRepos() {
  return <Text size="sm">No repos available. Connect GitHub in <Link to="/settings">Settings</Link>.</Text>;
}

export function DecisionForm({ draft, edit, cancel, done, proposal, seen, changed, latest }: Form & {
  proposal: Entry; seen: number; changed: boolean; latest: () => void;
}) {
  const [check, setCheck] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [conflict, setConflict] = useState(false);
  const text = fieldError(draft.text, "What stands now?", 600);
  const why = fieldError(draft.why, "Why", 300);
  const verdict = draft.verdict;
  const valid = verdict && proposal.verdict_choices.includes(verdict) && !text && !why;
  const submit = () => {
    setCheck(true);
    if (valid) setConfirm(true);
  };
  async function save(run: Run) {
    if (!verdict) return;
    try {
      const result = await run(api.decideChatProposal(proposal.id, { verdict, text: draft.text.trim(), why: draft.why.trim(), seen }, draft.request));
      done(result.decision);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) setConflict(true);
      throw error;
    }
  }
  return (
    <Stack gap="xs" role="presentation" className="chat-decision" onKeyDown={(e) => shortcut(e, submit)}>
      {changed || conflict ? (
        <>
          <Text size="sm">This thread changed. Read the latest replies or decision before you rule.</Text>
          <Button onClick={latest}>Open thread</Button>
        </>
      ) : (
        <>
          <Radio.Group label="Settle proposal" value={verdict ?? ""} onChange={(value) => edit({ verdict: value as Verdict })} error={check && !verdict && "Choose a listed verdict."}>
            <Group mt={6}>
              {proposal.verdict_choices.map((v) => <Radio key={v} value={v} label={v === "accept" ? "Accept" : "Decline"} />)}
            </Group>
          </Radio.Group>
          <Textarea label="What stands now?" value={draft.text} onChange={(e) => edit({ text: e.currentTarget.value })} error={(check || draft.text) && text} />
          <Textarea label="Why" value={draft.why} onChange={(e) => edit({ why: e.currentTarget.value })} error={(check || draft.why) && why} />
        </>
      )}
      <Group justify="flex-end">
        <Button variant="default" onClick={cancel}>Cancel</Button>
        {!changed && !conflict && <Button onClick={submit}>Save decision</Button>}
      </Group>
      <ConfirmDialog opened={confirm && !changed && !conflict} title="Save decision?" says="Record this decision? This changes no task."
        confirm="Save decision" cancel="Cancel" onClose={() => setConfirm(false)} onConfirm={save} />
    </Stack>
  );
}
