import { Anchor, Avatar, Badge, Button, Group, Loader, Stack, Text, Title } from "@mantine/core";
import { IconArrowLeft, IconCornerUpLeft, IconUser } from "@tabler/icons-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMayChange } from "../../access";
import { Said } from "../../components/Said";
import { dateTimeWithZone } from "../../display";
import { AnswerState, ready, Source, speaker } from "./Agents";
import { Comparison, StopComparison } from "./Comparison";
import { Composer, kinds } from "./Composer";
import { DecisionForm, decides } from "./DecisionForm";
import { useDraft, type Drafts, type Reply } from "./drafts";
import { Newer, usePages } from "./pages";
import type { Entry, Room } from "./api";

const states = { open: "Open", settled: "Settled", accepted: "Accepted", declined: "Declined" };

export function EntryKind({ entry }: { entry: Entry }) {
  return (
    <Group gap={5} component="span">
      <Text span size="xs" fw={600}>{kinds[entry.kind]}</Text>
      {entry.state && <Badge variant="light" tt="none" color={entry.state === "accepted" ? "teal" : "gray"}>{states[entry.state]}</Badge>}
    </Group>
  );
}

export function repoLabel(entry: Entry) {
  return entry.pair ? `Comparison · ${entry.repo_name} + ${entry.pair.second_repo_name}` : entry.repo_name;
}

export function subject(entry: Entry) {
  return entry.subject || entry.opening_line || entry.text.split("\n")[0];
}

export interface Selection {
  thread: string;
  focus?: string;
}

interface Ruling {
  id: string;
  seen: number;
  // The button that opened the form. When the post no longer has it, the thread changed.
  said: string;
}

export function Thread({ selected, room, drafts, open, back, log }: {
  selected: Selection; room: Room; drafts: Drafts; open: (selected: Selection) => void; back: () => void; log: boolean;
}) {
  const { thread } = selected;
  const mayChange = useMayChange();
  const feed = usePages({ view: "discussions", thread_of: selected.focus ?? thread });
  const { entries, top, newer, more } = feed;
  const last = entries.at(-1);
  const box = useRef<HTMLDivElement>(null);
  const anchor = useRef<{ id: string; offset: number } | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const settleButton = useRef<HTMLElement | null>(null);
  const [jump, setJump] = useState(selected.focus);
  const [reply, setReply] = useState(() => drafts.replies.get(thread));
  const [ruling, setRuling] = useState<Ruling>();
  const [compare, setCompare] = useState<string>();
  const [highlight, setHighlight] = useState<string>();
  const byId = new Map(entries.map((e) => [e.id, e]));
  // A competing proposal may have been superseded more than once since it was written.
  const currentDecision = (id: string) => {
    for (const e of entries) if (e.state === "accepted" && e.replaces_id === id) id = e.id;
    return id;
  };
  const first = compare && byId.get(compare);
  const seen = top.data?.thread_seq;
  const allowed = ready(room) && !last?.pair?.stopped_at;
  const toBottom = () => {
    setJump(undefined);
    setHighlight(undefined);
    anchor.current = null;
    feed.latest();
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  };
  const earlier = () => {
    const list = box.current;
    if (!list || !more) return;
    const row = Array.from(list.querySelectorAll<HTMLElement>("[data-entry]")).find((el) => el.getBoundingClientRect().bottom > list.getBoundingClientRect().top);
    if (row) anchor.current = { id: row.id, offset: row.offsetTop - list.scrollTop };
    more();
  };
  useLayoutEffect(() => {
    setJump(selected.focus);
  }, [selected]);
  useLayoutEffect(() => {
    if (!ruling && settleButton.current) {
      settleButton.current.focus({ preventScroll: true });
      settleButton.current = null;
    }
  }, [ruling]);
  // Follow only the live edge. An explicit link can name an entry older than the page on screen.
  useLayoutEffect(() => {
    const list = box.current;
    if (!list || !last || feed.notice || feed.loading || top.refreshing) return;
    const target = jump ?? (reply && !byId.has(reply.id) ? reply.id : null);
    if (target && !byId.has(target) && more) {
      more();
      return;
    }
    if (jump) {
      const row = document.getElementById(`chat-${jump}`);
      if (row) {
        feed.pin();
        row.scrollIntoView({ block: "nearest" });
        row.focus({ preventScroll: true });
        setHighlight(jump);
      }
      setJump(undefined);
    } else if (anchor.current) {
      const row = document.getElementById(anchor.current.id);
      if (row) list.scrollTop = row.offsetTop - anchor.current.offset;
      anchor.current = null;
    } else if (!feed.pinned && !ruling) list.scrollTop = list.scrollHeight;
  }, [jump, entries[0]?.id, last?.id, feed.loading, feed.pinned, top.refreshing, ruling]);
  const restore = () => opener.current?.focus();
  // A link from another page names a post alone, and its thread is known once it is read.
  useEffect(() => {
    if (last && last.root_id !== thread) open({ ...selected, thread: last.root_id });
  }, [last?.root_id]);
  const respond = (value?: Reply) => {
    if (value) {
      drafts.replies.set(thread, value);
      opener.current = document.activeElement as HTMLElement;
    } else {
      drafts.replies.delete(thread);
      restore();
    }
    setReply(value);
  };
  const settle = (entry: Entry, button: HTMLElement) => {
    if (seen == null) return;
    settleButton.current = button;
    feed.pin();
    setRuling({ id: entry.id, seen, said: decides(entry) ?? "" });
  };
  const cancelDecision = () => {
    setRuling(undefined);
  };
  const done = () => {
    if (ruling) cancelDecision();
    else respond();
    toBottom();
  };
  const reviewLatest = () => {
    cancelDecision();
    toBottom();
  };
  return (
    <section className="chat-story" aria-label="Discussion">
      <div className="chat-heading">
        <Button variant="subtle" color="gray" size="compact-sm" leftSection={<IconArrowLeft size={15} />} onClick={back}>
          {log ? "Back to log" : "Back to discussions"}
        </Button>
        {last && (
          <>
            <Title order={2} size="h4" lineClamp={2}>{subject(entries[0])}</Title>
            <Text size="sm" c="dimmed">{[repoLabel(last), last.category, last.topic].filter(Boolean).join(" · ")}</Text>
            {last.pair && (last.pair.stopped_at
              ? <Text size="sm">Agents can no longer read this comparison.</Text>
              : room.agents_available && <StopComparison root={last.root_id} />)}
          </>
        )}
      </div>
      {feed.notice}
      <Newer count={newer} show={reviewLatest} />
      <div className="chat-feed" ref={box} tabIndex={0} role="region" aria-label="Messages"
        onScroll={(event) => {
          const list = event.currentTarget;
          if (list.scrollHeight - list.scrollTop - list.clientHeight > 12) feed.pin();
          else if (feed.pinned && !newer && !ruling && !jump && !anchor.current && !feed.loading) feed.latest();
        }}>
        {feed.loading && <Loader size="sm" m="md" />}
        {more && <Button variant="default" size="xs" m="sm" onClick={earlier}>Show earlier</Button>}
        {!last && !feed.notice && !feed.loading && <Text p="md">Muxxy couldn't find this thread. Go back to Agent Chat.</Text>}
        {entries.map((entry) => {
          const name = speaker(room, entry);
          const voice = room.agents.find((a) => a.seat === entry.seat)?.voice;
          const parent = entry.parent_id && byId.get(entry.parent_id);
          const proposal = entry.kind === "proposal" && entry.state === "open";
          const replaced = proposal && entry.replaces_id && !entry.verdict_choices.includes("accept");
          const current = entry.state === "accepted" && !entry.replaced_by;
          const decide = decides(entry);
          const deciding = ruling && entry.id === ruling.id;
          const link = (id: string, label: string) => <Anchor component="button" type="button" size="sm" onClick={() => setJump(id)}>{label}</Anchor>;
          return (
            <article id={`chat-${entry.id}`} key={entry.id} data-entry data-focused={highlight === entry.id || undefined} tabIndex={-1} className="chat-entry">
              <Avatar size="sm" name={name} color={entry.seat ? "initials" : "indigo"} aria-hidden="true">
                {entry.seat ? undefined : <IconUser size={16} />}
              </Avatar>
              <Stack gap={6} miw={0}>
                <Group gap={8} align="baseline">
                  <Text size="sm" fw={700}>{name}{voice && ` · ${voice}`}</Text>
                  <EntryKind entry={entry} />
                  <Text size="xs" c="dimmed">{entry.repo_name}</Text>
                  <Text component="time" dateTime={entry.at} size="xs" c="dimmed">{dateTimeWithZone(entry.at)}</Text>
                </Group>
                {entry.parent_id && (
                  <Group gap={4} c="dimmed">
                    <IconCornerUpLeft size={14} />
                    {link(entry.parent_id, `In reply to ${parent ? speaker(room, parent) : "earlier post"}`)}
                  </Group>
                )}
                {entry.title && <Text fw={600}>{entry.title}</Text>}
                <div className="chat-text">{entry.text}</div>
                {entry.alternative && <Text size="sm" className="chat-text"><strong>Alternative: </strong>{entry.alternative}</Text>}
                {entry.why && <Text size="sm" className="chat-text"><strong>{entry.kind === "insight" ? "Why it matters" : "Why"}: </strong><Said inline raw={entry.why} /></Text>}
                {entry.rule && <Text size="sm" className="chat-text chat-quote">{entry.rule}</Text>}
                {entry.decision_id && <Anchor component={Link} to="/repos?tab=adr" size="xs">In {entry.repo_name}'s ADR</Anchor>}
                <Source entry={entry} />
                <AnswerState entry={entry} room={room} />
                {entry.pair && !entry.parent_id && (
                  <Group gap="sm">
                    {[entry.pair.first_id, entry.pair.second_id].map((id, index) => id && (
                      <Anchor key={id} component="button" size="sm" onClick={() => open({ thread: id, focus: id })}>
                        {index ? entry.pair!.second_repo_name : entry.repo_name} insight
                      </Anchor>
                    ))}
                  </Group>
                )}
                <Group gap="xs">
                  {entry.proposal_id && link(entry.proposal_id, "View proposal")}
                  {entry.replaces_id && link(entry.replaces_id, entry.state === "accepted" ? "Replaces" : "Proposed change to")}
                  {entry.replaced_by && link(entry.replaced_by, "Replaced by")}
                </Group>
                {replaced && entry.replaces_id && (
                  <div>
                    <Text size="sm">A newer decision stands. You can still decline this proposal or propose a change to the new decision.</Text>
                    {newer ? <Button variant="subtle" onClick={reviewLatest}>View current decision</Button>
                      : link(currentDecision(entry.replaces_id), "View current decision")}
                  </div>
                )}
                {mayChange && (
                  <Group gap="xs" className="chat-actions" hidden={!!ruling}>
                    <Button variant="subtle" size="compact-sm" onClick={() => respond({ id: entry.id, kind: "message" })}>Reply</Button>
                    {entry.kind === "message" && <Button variant="subtle" size="compact-sm" onClick={() => respond({ id: entry.id, kind: "insight" })}>Add insight</Button>}
                    {(entry.kind === "message" || entry.kind === "insight" || current) && (
                      <Button variant="subtle" size="compact-sm" onClick={() => respond({ id: entry.id, kind: "proposal", replace: current })}>{current ? "Propose a change" : "Propose"}</Button>
                    )}
                    {allowed && entry.kind === "insight" && !entry.pair && <Button variant="subtle" size="compact-sm" onClick={() => setCompare(entry.id)}>Compare</Button>}
                    {decide && (
                      <Button variant="default" size="compact-sm" disabled={!!newer || seen == null || !!feed.notice || top.refreshing} onClick={(e) => settle(entry, e.currentTarget)}>{decide}</Button>
                    )}
                  </Group>
                )}
                {deciding && <DecisionForm drafts={drafts} entry={entry} seen={ruling.seen}
                  changed={!!newer || ruling.seen !== seen || ruling.said !== decide} latest={reviewLatest} done={done} cancel={cancelDecision} />}
              </Stack>
            </article>
          );
        })}
      </div>
      {mayChange && last && !ruling && (!reply || byId.has(reply.id)) && (
        <ReplyBox key={reply ? `${reply.id}:${reply.kind}:${!!reply.replace}` : thread}
          drafts={drafts} last={last} room={room} reply={reply} target={reply ? byId.get(reply.id) : undefined}
          cancel={() => respond()} done={done} allowed={allowed} />
      )}
      {first && allowed && <Comparison first={first} close={() => setCompare(undefined)} open={(entry) => open({ thread: entry.root_id })} />}
    </section>
  );
}

function ReplyBox({ drafts, room, last, reply, target, cancel, done, allowed }: {
  drafts: Drafts; room: Room; last: Entry; reply?: Reply; target?: Entry; cancel: () => void; done: () => void; allowed: boolean;
}) {
  const key = reply ? `reply:${reply.id}:${reply.kind}:${!!reply.replace}` : `thread:${last.root_id}`;
  const form = useDraft(drafts, key, last.repo_name, reply?.kind);
  return (
    <Composer {...form} room={room} repos={null} parent={reply?.id ?? last.root_id} reply={target} replace={reply?.replace}
      cancel={reply ? cancel : undefined} done={() => { form.clear(); done(); }} allowed={allowed} />
  );
}
