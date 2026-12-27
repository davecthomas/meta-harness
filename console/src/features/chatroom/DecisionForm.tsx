import { Button, Checkbox, Divider, Group, List, Loader, Radio, Stack, Text, Textarea } from "@mantine/core";
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { type Run } from "../../action";
import { ApiError } from "../../client";
import { ActionButton } from "../../components/ActionButton";
import { AiTyping } from "../../components/AiWriting";
import { ConfirmDialog } from "../../components/ConfirmButton";
import { ModelCall } from "../../components/ModelCall";
import { ReadFailed } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { StateLabel, type State } from "../../components/StateLabel";
import { PartTitle } from "../../components/ui";
import { useData } from "../../data";
import { date } from "../../display";
import { chatroomApi as api, type DecisionDraft, type Entry, type Made, type Verdict, type Written } from "./api";
import { fieldError, shortcut } from "./Composer";
import { useDraft, type Drafts } from "./drafts";

export const MAKE = "Make this a decision";
export const SETTLE = "Settle proposal";
export const ADD = "Add to the repo's ADR";

const views: Record<Written["view"], { state: State; says: string }> = {
  ready: { state: "good", says: "Ready to save" },
  settle: { state: "warn", says: "Settle this first" },
  decided: { state: "info", says: "Already decided" },
};

const open = (entry: Entry) => entry.kind === "proposal" && entry.state === "open";

// What a post's button for a decision says, or null for a post that offers none. A decision made before the repo had an
// ADR can still go into it. `decision_id` is not there at all while an older service answers.
export function decides(entry: Entry): string | null {
  if (open(entry)) return entry.verdict_choices.length ? SETTLE : null;
  if (entry.kind !== "decision") return MAKE;
  return entry.state === "accepted" && !entry.replaced_by && entry.decision_id === null ? ADD : null;
}

interface Props {
  drafts: Drafts;
  entry: Entry;
  // The last post of the thread its owner read, and whether the thread or the post changed since.
  seen: number;
  changed: boolean;
  latest: () => void;
  done: () => void;
  cancel: () => void;
}

// The one form a decision is made in, from any post. The ADR agent writes it and its owner steers, so no field holds the
// decision or its rule. The owner types it only when the ADR agent can't write, or to decline a proposal.
export function DecisionForm({ drafts, entry, seen, changed, latest, done, cancel }: Props) {
  const { draft: choice, edit, clear } = useDraft(drafts, `decision:${entry.id}`, entry.repo_name);
  const [check, setCheck] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [conflict, setConflict] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const proposal = open(entry);
  const verdict: Verdict | undefined = proposal ? choice.verdict : "accept";
  const accepts = verdict === "accept";
  const read = useData(accepts ? api.chatDraft(entry.id) : null);
  const form = accepts ? read.data : null;
  const written = form?.draft ?? null;
  const adding = entry.kind === "decision";
  const typed = !!verdict && !adding && (!accepts || (!!form?.problem && !written && !form.writing));
  const add = !!written && !!form?.adds && (adding || !choice.roomOnly);
  const text = fieldError(choice.text, "What stands now?", 600);
  const why = fieldError(choice.why, "Why", 300);
  const valid = typed ? entry.verdict_choices.includes(verdict) || !proposal ? !text && !why : false
    : !!written && !form?.writing && (!adding || add);
  const stale = changed || conflict;
  const title = adding ? ADD : proposal ? SETTLE : MAKE;
  const view = written && !form?.writing ? views[written.view] : null;
  useLayoutEffect(() => {
    box.current?.scrollIntoView({ block: "nearest" });
    (box.current?.querySelector("input") ?? box.current)?.focus({ preventScroll: true });
  }, []);
  const submit = () => {
    setCheck(true);
    if (valid) setConfirm(true);
  };
  async function save(run: Run) {
    const replaces = choice.replaces ?? [];
    const words = { verdict: verdict!, text: choice.text.trim(), why: choice.why.trim() };
    const ruling = written && accepts ? {
      draft: written.id, add,
      replaces: add ? written.decisions.filter((one) => replaces.includes(one.id)).map((one) => one.id) : [],
      lines: add ? written.lines.filter((line) => replaces.includes(line.text)).map((line) => line.number) : [],
    } : words;
    try {
      await run(api.decideInChat(entry.id, { ...ruling, seen }, choice.request));
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) setConflict(true);
      throw error;
    }
    clear();
    done();
  }
  return (
    <Stack gap="sm" ref={box} tabIndex={-1} role="group" aria-label={title} className="chat-decision">
      <Group justify="space-between" gap="xs">
        <Text fw={600}>{title}</Text>
        {view && !stale && <StateLabel state={view.state}>{view.says}</StateLabel>}
      </Group>
      {stale ? (
        <>
          <Text size="sm">This thread changed. Read the latest replies or decision before you rule.</Text>
          <Button onClick={latest}>Open thread</Button>
        </>
      ) : (
        <>
          {proposal && (
            <Radio.Group aria-label="Your answer" value={verdict ?? ""} onChange={(value) => edit({ verdict: value as Verdict })} error={check && !verdict && "Choose a listed verdict."}>
              <Group>
                {entry.verdict_choices.map((v) => <Radio key={v} value={v} label={v === "accept" ? "Accept" : "Decline"} />)}
              </Group>
            </Radio.Group>
          )}
          {accepts && !form && (read.error ? <ReadFailed what="this decision's form" error={read.error} more={read.more} /> : <Loader size="sm" />)}
          {form && (
            <Asked key={written?.id ?? "first"} drafts={drafts} entry={entry} form={form} add={add} replaces={choice.replaces ?? []}
              replace={(replaces) => edit({ replaces })} cancel={!written && !typed ? cancel : undefined} />
          )}
          {typed && (
            <Stack gap="sm" role="presentation" onKeyDown={(e) => shortcut(e, submit)}>
              <Textarea label="What stands now?" value={choice.text} onChange={(e) => edit({ text: e.currentTarget.value })} error={(check || choice.text) && text} />
              <Textarea label="Why" value={choice.why} onChange={(e) => edit({ why: e.currentTarget.value })} error={(check || choice.why) && why} />
            </Stack>
          )}
        </>
      )}
      {written && !stale && <Divider />}
      {(stale || typed || written || !form || !!form.problem) && (
        <Group justify="flex-end" gap="xs">
          {written && !stale && !adding && form?.adds && (
            <Checkbox mr="auto" label={`Add to ${entry.repo_name}'s ADR and ${form.file}`} checked={add} onChange={(e) => edit({ roomOnly: !e.currentTarget.checked })} />
          )}
          <Button variant="default" onClick={cancel}>Cancel</Button>
          {!stale && (typed || written || (proposal && !verdict)) && <Button disabled={!typed && !!verdict && !valid} onClick={submit}>Save decision</Button>}
        </Group>
      )}
      <ConfirmDialog opened={confirm && valid && !stale} title="Save decision?" confirm="Save decision" cancel="Cancel" onClose={() => setConfirm(false)} onConfirm={save}
        says={add ? `Add this decision to ${entry.repo_name}'s ADR? Everyone who works in the repo can read the decision and its rule.` : "Record this decision? This changes no task."} />
    </Stack>
  );
}

// What the ADR agent wrote, and the box that asks it to write or to change it. The page draws it anew for each answer, so
// the box starts empty once the answer to its note is here, and keeps the note when the ask gave none.
function Asked({ drafts, entry, form, add, replaces, replace, cancel }: {
  drafts: Drafts; entry: Entry; form: DecisionDraft; add: boolean; replaces: string[]; replace: (replaces: string[]) => void; cancel?: () => void;
}) {
  const written = form.draft;
  const note = useDraft(drafts, `note:${entry.id}:${written?.id ?? ""}`, entry.repo_name);
  const [asking, setAsking] = useState(false);
  const long = fieldError(note.draft.text, "the note", 600, true);
  async function ask(run: Run) {
    await run(api.askAdrAgent(entry.id, note.draft.text.trim(), form.model, note.draft.request));
    // The note stays while the ADR agent writes. The next ask is another one, whatever it says.
    note.edit({});
  }
  const button = written ? "Ask for a change" : "Ask the ADR agent to write it";
  return (
    <>
      {form.writing && <AiTyping>{written ? "The ADR agent is writing it again" : "The ADR agent is writing the decision"}</AiTyping>}
      {written && <Answer written={written} repo={entry.repo_name} add={add} replaces={replaces} replace={replace} writing={form.writing} />}
      {form.failed && !form.writing && <Text size="sm" c="red" role="alert">{form.failed}</Text>}
      {form.problem ? <Text size="sm">{form.problem}</Text> : (
        <>
          {!written && !form.writing && <Text size="sm">The ADR agent writes the decision, and the rule that goes into {entry.repo_name}'s {form.file}, from this post and its thread.</Text>}
          <Textarea label={written ? "Tell the ADR agent what to change" : "Note to the ADR agent"} placeholder={written ? undefined : "Say what to decide, or leave this empty."}
            autosize minRows={2} maxRows={6} value={note.draft.text} onChange={(e) => note.edit({ text: e.currentTarget.value })} error={long} />
          <Group justify="flex-end" gap="xs">
            {cancel && <Button variant="default" onClick={cancel}>Cancel</Button>}
            {written || form.writing || form.failed ? (
              <ActionButton variant={written ? "default" : "filled"} doing="Writing…" going={form.writing} disabled={!!long || (!!written && !note.draft.text.trim())} run={ask}>{button}</ActionButton>
            ) : <Button disabled={!!long} onClick={() => setAsking(true)}>{button}</Button>}
          </Group>
          <ConfirmDialog opened={asking} onClose={() => setAsking(false)} title={`${button}?`} confirm="Ask the ADR agent" cancel="Cancel" onConfirm={ask}
            says={`${form.model.includes(", ") ? `The ADR agent tries these models in order: ${form.model}.` : `The ADR agent uses ${form.model}.`} Each ask counts toward both Agent Chat limits.`} />
        </>
      )}
    </>
  );
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Stack gap={4}>
      <PartTitle>{title}</PartTitle>
      {children}
    </Stack>
  );
}

const made = (one: Made) => `A decision of ${date(one.decided_at)}: ${one.title}`;

// The ADR agent's answer. Nothing in it can be typed over. Its owner only picks what it takes the place of.
function Answer({ written, repo, add, replaces, replace, writing }: {
  written: Written; repo: string; add: boolean; replaces: string[]; replace: (replaces: string[]) => void; writing: boolean;
}) {
  const { file, said_by: said } = written;
  const inFile = (line: string) => `A line of ${file}: ${line}`;
  const against = [
    ...written.decisions.map((one) => ({ key: one.id, says: made(one), always: one.replaced })),
    ...written.lines.map((line) => ({ key: line.text, says: inFile(line.text), always: false })),
  ];
  return (
    <>
      {!writing && <ModelCall call={written.provenance} label="Written by the ADR agent" />}
      {written.question && <Part title="Settle this first"><Text size="sm">{written.question}</Text></Part>}
      {said && <Part title="Already decided"><Text size="sm">{said.decision ? made(said.decision) : inFile(said.line ?? "")}</Text></Part>}
      <Part title="Decision">
        <Text fw={600}>{written.title}</Text>
        <Text size="sm" className="chat-text">{written.stands}</Text>
        <Text size="sm" className="chat-text"><strong>Why: </strong><Said inline raw={written.why} /></Text>
      </Part>
      <Part title={add ? `Goes into ${repo}'s ${file}${written.heading ? `, under ${written.heading}` : ""}` : "Rule, kept in this room"}>
        <Text size="sm" className="chat-text chat-quote">{written.rule}</Text>
      </Part>
      {written.unread && <Text size="sm">No coding task has read {repo}'s rules file yet, so the ADR agent wrote this without it.</Text>}
      {written.points.length > 0 && (
        <Part title="What the ADR agent weighed">
          <List size="sm" spacing={4}>{written.points.map((point) => <List.Item key={point}>{point}</List.Item>)}</List>
        </Part>
      )}
      {against.length > 0 && (
        <Part title="Goes against">
          {against.map(({ key, says, always }) => {
            const on = always || replaces.includes(key);
            const label = on ? "Keep it" : "Replace it";
            return (
              <Group key={key} justify="space-between" wrap="nowrap" align="flex-start" gap="sm">
                <Text size="sm">{says}{add && on && <strong> This decision replaces it.</strong>}</Text>
                {add && !always && (
                  <Button variant="default" size="compact-sm" style={{ flexShrink: 0 }} aria-label={`${label}: ${says}`} disabled={writing}
                    onClick={() => replace(on ? replaces.filter((one) => one !== key) : [...replaces, key])}>{label}</Button>
                )}
              </Group>
            );
          })}
        </Part>
      )}
    </>
  );
}
