import { Button, Checkbox, Group, Select, Stack, Text, Textarea, TextInput } from "@mantine/core";
import { IconSend } from "@tabler/icons-react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { useAction, type Run } from "../../action";
import { ActionButton } from "../../components/ActionButton";
import { ConfirmDialog } from "../../components/ConfirmButton";
import { number } from "../../display";
import { chatroomApi as api, type Entry, type PostKind, type Room, type Verdict } from "./api";

export const kinds = { message: "Message", insight: "Insight", proposal: "Proposal", decision: "Decision" };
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
  // Remember whether agents were on when typing began. Turning them on must not change an existing draft.
  asking: boolean | null;
  // A decision's own choices: settle a proposal how, keep it out of the repo's ADR, and what it takes the place of there.
  verdict?: Verdict;
  roomOnly?: boolean;
  replaces?: string[];
}

export function blank(repo = "", kind: PostKind = "message"): Draft {
  return {
    request: crypto.randomUUID(), kind, repo, text: "", subject: "", category: "", topic: "",
    evidence: "", alternative: "", why: "", asking: null,
  };
}

export function fieldError(value: string, label: string, limit: number, optional = false) {
  if (!optional && !value.trim()) return `Fill in ${label}.`;
  if ([...value].length > limit) return `Keep ${label} to ${number(limit)} characters.`;
}

export function shortcut(event: KeyboardEvent, submit: () => void) {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    submit();
  }
}

interface Form {
  draft: Draft;
  edit: (fields: Partial<Draft>) => void;
  done: (entry: Entry) => void;
  cancel: () => void;
}

export function Composer({ room, repos, draft, edit, done, cancel, parent, replace, allowed }: Form & {
  room: Room;
  repos: string[] | null;
  parent?: string;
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
  const label = textLabels[kind];
  const inline = !root && kind === "message";
  const sending = useAction();
  const errors = {
    repo: root && (!repo.trim() || stale) ? stale ? "No longer available" : "Choose a listed repo." : undefined,
    subject: root ? fieldError(draft.subject, "Subject", 80, true) : undefined,
    category: staleCategory ? "No longer available" : undefined,
    topic: root ? fieldError(draft.topic, "Topic", 60, true) : undefined,
    text: fieldError(draft.text, label, 600),
    evidence: kind === "insight" ? fieldError(draft.evidence, "Evidence", 300) : undefined,
    alternative: kind === "proposal" ? fieldError(draft.alternative, "Alternative", 300) : undefined,
    why: kind !== "message" ? fieldError(draft.why, kind === "proposal" ? "Why" : "Why it matters", 300) : undefined,
  };
  const outdated = !root && kind === "proposal" && !replace;
  const valid = !outdated && !unavailable && !Object.values(errors).some(Boolean);
  const submit = () => {
    setCheck(true);
    if (!valid) return;
    if (inline) void sending.act(submitPost);
    else setConfirm(true);
  };
  const action = kind === "insight" ? "Save insight" : kind === "proposal" ? "Post proposal" : "Post";
  const says = "Add this to your room? You can reply later but can't edit it."
    + (allowed && (asking || kind !== "message") ? " Agent replies count toward both Agent Chat limits." : "");
  useEffect(() => {
    if (parent) input.current?.focus();
  }, [parent]);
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
      ...(asking ? { ask_any: true } : {}),
    }, draft.request));
    setCheck(false);
    done(entry);
  }
  return (
    <Stack gap="xs" role="presentation" className="chat-composer" onKeyDown={inline ? undefined : (e) => shortcut(e, submit)}>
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
          <Select label="Kind" size="sm" w={150} allowDeselect={false}
            data={Object.keys(textLabels).map((value) => ({ value, label: kinds[value as PostKind] }))}
            value={kind} onChange={(value) => value && edit({ kind: value as PostKind })} />
        </>
      )}
      {(replace || outdated) && (
        <Checkbox label="Propose a change to this decision" checked={kind === "proposal"} disabled={sending.busy}
          onChange={(e) => edit({ kind: e.currentTarget.checked ? "proposal" : "message" })}
          error={outdated && "A newer decision stands. Reply to that decision to propose a change."} />
      )}
      {unavailable && (
        <Group gap="xs">
          <Text size="sm">Agent replies are off.</Text>
          <Button variant="default" size="xs" onClick={() => edit({ asking: false })}>Keep as a message</Button>
        </Group>
      )}
      <Textarea ref={input} label={inline ? undefined : label} aria-label={label} placeholder={inline ? "Write a reply…" : undefined}
        minRows={root ? 4 : 2} maxRows={6} autosize value={draft.text} disabled={sending.busy}
        onKeyDown={(e) => {
          if (inline && e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            submit();
          }
        }}
        onChange={(e) => edit({ text: e.currentTarget.value, asking: draft.asking ?? allowed })} error={(check || draft.text) && errors.text} />
      {kind === "insight" && <Textarea label="Evidence" value={draft.evidence} onChange={(e) => edit({ evidence: e.currentTarget.value })} error={(check || draft.evidence) && errors.evidence} />}
      {kind === "proposal" && <Textarea label="Alternative" value={draft.alternative} onChange={(e) => edit({ alternative: e.currentTarget.value })} error={(check || draft.alternative) && errors.alternative} />}
      {kind !== "message" && <Textarea label={kind === "proposal" ? "Why" : "Why it matters"} value={draft.why} onChange={(e) => edit({ why: e.currentTarget.value })} error={(check || draft.why) && errors.why} />}
      <Group justify="flex-end" gap="xs">
        <Button variant={inline ? "subtle" : "default"} disabled={sending.busy} onClick={cancel}>Cancel</Button>
        {inline ? (
          <ActionButton action={sending} run={submitPost} doing="Sending…" aria-label="Send" disabled={!valid}>
            <IconSend size={16} />
          </ActionButton>
        ) : !unavailable && <Button leftSection={<IconSend size={16} />} disabled={outdated} onClick={submit}>{action}</Button>}
      </Group>
      <ConfirmDialog opened={confirm && valid} onClose={() => setConfirm(false)} title={`${action}?`} says={says} confirm={action} cancel="Cancel" onConfirm={submitPost} />
    </Stack>
  );
}

export function NoRepos() {
  return <Text size="sm">No repos available. Connect GitHub in <Link to="/settings">Settings</Link>.</Text>;
}
