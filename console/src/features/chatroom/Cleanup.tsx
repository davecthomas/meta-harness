import { Button, Group, Loader, Modal, Stack, Text } from "@mantine/core";
import { useState } from "react";
import { CHECK_FIRST, NotSent, type Run } from "../../action";
import { ApiError, refused } from "../../client";
import { ConfirmButton } from "../../components/ConfirmButton";
import { LabelTip } from "../../components/ui";
import { readNow, useData } from "../../data";
import { counted, dateTimeWithZone, number } from "../../display";
import { speaker } from "./Agents";
import { chatroomApi as api, type CleanupThread, type Room } from "./api";
import type { Drafts } from "./drafts";
import { ReadProblem, usePages } from "./pages";
import { PostText, subject } from "./Thread";

const LIMIT = 500;
const protectedThreads = "Muxxy keeps threads with your posts, decisions, drafts or pending work. It also keeps comparisons and threads that other threads cite.";

interface Props {
  repoId?: string;
  scope: string;
  room: Room;
  drafts: Drafts;
  done: (deleted: string[]) => void;
}

export function Cleanup(props: Props) {
  const [opened, setOpened] = useState(false);
  return (
    <>
      <LabelTip named="About Clean up" info={`Choose which agent threads to delete permanently. ${protectedThreads}`}
        label={<Button variant="subtle" size="compact-sm" onClick={() => setOpened(true)}>Clean up</Button>} />
      {opened && <Preview {...props} close={() => setOpened(false)} />}
    </>
  );
}

function Preview({ repoId, scope, room, drafts, done, close }: Props & { close: () => void }) {
  const read = api.chatCleanup(repoId);
  const state = useData(read);
  const [checked, setChecked] = useState(new Map<string, number>());
  const [notice, setNotice] = useState("");
  const unsent = drafts.unsent();
  const threads = (state.data?.threads ?? []).slice().sort((a, b) => a.seen - b.seen);
  const available = threads.filter((thread) => !unsent.has(thread.root_id));
  const selected = available.filter(({ root_id, seen }) => checked.get(root_id) === seen);
  const blocked = state.refreshing || !!state.error;
  const count = counted(selected.length, "thread");

  // A new reply or a missing thread cancels the whole confirmation. Never substitute a newer sequence
  // or silently delete a smaller batch, even if the thread comes back on the next read.
  if (checked.size && (selected.length !== checked.size || state.error)) {
    setChecked(new Map());
    setNotice("The list changed. Check the threads again.");
  }
  const choose = (next: Map<string, number>) => {
    setNotice("");
    setChecked(next);
  };
  const toggle = ({ root_id, seen }: CleanupThread) => {
    const next = new Map(checked);
    if (next.has(root_id)) next.delete(root_id);
    else next.set(root_id, seen);
    choose(next);
  };
  async function remove(run: Run) {
    const pending = drafts.unsent();
    if (blocked || selected.some((thread) => pending.has(thread.root_id))) {
      throw new NotSent("Check the latest list before deleting threads.", "Close this and check the threads again.");
    }
    try {
      const { deleted } = await run(api.deleteChatThreads(selected.map(({ root_id, seen }) => ({ root_id, seen }))));
      done(deleted);
      close();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        setChecked(new Map());
        setNotice(error.detail);
        void readNow(read);
      } else if (!refused(error)) {
        setChecked(new Map());
        setNotice(CHECK_FIRST);
      }
      throw error;
    }
  }
  return (
    <Modal opened onClose={close} title="Clean up agent threads" size="lg" closeButtonProps={{ "aria-label": "Close" }}>
      <Stack gap="sm">
        <Text size="sm"><strong>{scope}</strong> · Oldest first. Only agents posted in these threads. Search and other filters don't apply.</Text>
        <Text size="sm" c="dimmed">{protectedThreads}</Text>
        {state.loading && <Loader size="sm" />}
        {state.error && <ReadProblem read={read} state={state} />}
        {notice && <Text role="alert" size="sm">{notice}</Text>}
        {state.data && !state.error && !threads.length && <Text size="sm">No threads to clean up.</Text>}
        {threads.length > 0 && (
          <>
            <Group gap="xs">
              <Button size="compact-sm" variant="subtle" disabled={blocked || !available.length}
                onClick={() => choose(new Map(available.slice(0, LIMIT).map((thread) => [thread.root_id, thread.seen])))}>
                {available.length > LIMIT ? `Select oldest ${number(LIMIT)}` : "Select all"}
              </Button>
              <Button size="compact-sm" variant="subtle" disabled={!checked.size} onClick={() => choose(new Map())}>Select none</Button>
            </Group>
            <div className="chat-cleanup" role="region" aria-label="Agent threads" aria-busy={state.refreshing} tabIndex={0}>
              {threads.map((thread) => {
                const draft = unsent.has(thread.root_id);
                const picked = checked.has(thread.root_id);
                const title = subject(thread);
                return (
                  <div key={`${thread.root_id}:${thread.seen}`} className="chat-candidate">
                    <label>
                      <input type="checkbox" checked={picked} onChange={() => toggle(thread)}
                        disabled={blocked || draft || (!picked && checked.size >= LIMIT)} />
                      <strong>{title}</strong>
                    </label>
                    <Text size="xs" c="dimmed">{thread.repo_name} · {counted(thread.posts, "post")} · {dateTimeWithZone(thread.at)}</Text>
                    {thread.text !== title && <Text size="sm" className="chat-text">{thread.text}</Text>}
                    {draft && <Text size="sm" fw={600}>You have an unsent draft in this thread.</Text>}
                    {thread.posts > 1 && <Replies root={thread.root_id} room={room} />}
                  </div>
                );
              })}
            </div>
          </>
        )}
        <Group justify="flex-end" gap="xs">
          <Button variant="default" onClick={close}>Cancel</Button>
          <ConfirmButton key={JSON.stringify([...checked])} color="red" disabled={blocked || !selected.length}
            label={`Delete ${count}`} title={`Permanently delete ${count}?`} confirm="Delete permanently" cancel="Cancel"
            says="This deletes every post and reply in the selected threads. You can't undo this." onConfirm={remove} />
        </Group>
      </Stack>
    </Modal>
  );
}

function Replies({ root, room }: { root: string; room: Room }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="chat-evidence" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Read replies</summary>
      {open && <ReplyList root={root} room={room} />}
    </details>
  );
}

function ReplyList({ root, room }: { root: string; room: Room }) {
  const feed = usePages({ view: "discussions", thread_of: root });
  return (
    <Stack gap="xs" mt="xs" className="chat-quote">
      {feed.notice}
      {feed.loading && <Loader size="sm" />}
      {feed.more && <Button size="compact-sm" variant="default" onClick={feed.more}>Show earlier</Button>}
      {feed.entries.filter((entry) => entry.id !== root).map((entry) => (
        <PostText key={entry.id} entry={entry} by={speaker(room, entry)} />
      ))}
    </Stack>
  );
}
