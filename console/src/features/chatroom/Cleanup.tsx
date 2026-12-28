import { Button, Group, Loader, Modal, Stack, Text } from "@mantine/core";
import { useState } from "react";
import { CHECK_FIRST, NotSent, type Run } from "../../action";
import { ApiError, refused } from "../../client";
import { ConfirmButton } from "../../components/ConfirmButton";
import { LabelTip } from "../../components/ui";
import { readNow, useData } from "../../data";
import { counted, dateTimeWithZone } from "../../display";
import { speaker } from "./Agents";
import { chatroomApi as api, type CleanupThread, type Room } from "./api";
import type { Drafts } from "./drafts";
import { ReadProblem, usePages } from "./pages";
import { PostText, subject } from "./Thread";

const warning = "Deleting a thread removes every post, including yours, and all drafts, even unsent replies. "
  + "It cancels pending replies and deletes decisions saved only in chat. Repo ADRs stay.";

function version({ root_id, seen, draft, personal, decision }: CleanupThread) {
  return { root_id, seen, draft, personal, decision };
}

// Local drafts count toward confirmation but never leave this tab.
function stamp(thread: CleanupThread, unsent: Map<string, string[]>): string {
  return JSON.stringify([version(thread), unsent.get(thread.root_id)]);
}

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
      <LabelTip named="About Clean up" info={`Choose which threads to delete permanently. ${warning}`}
        label={<Button variant="subtle" size="compact-sm" onClick={() => setOpened(true)}>Clean up</Button>} />
      {opened && <Preview {...props} close={() => setOpened(false)} />}
    </>
  );
}

function Preview({ repoId, scope, room, drafts, done, close }: Props & { close: () => void }) {
  const read = api.chatCleanup(repoId);
  const state = useData(read);
  const [checked, setChecked] = useState(new Set<string>());
  const [notice, setNotice] = useState("");
  const unsent = drafts.unsent();
  const threads = (state.data?.threads ?? []).slice().sort((a, b) => a.seen - b.seen)
    .map((thread) => ({ thread, key: stamp(thread, unsent) }));
  const selected = threads.filter(({ key }) => checked.has(key)).map(({ thread }) => thread);
  const blocked = state.refreshing || !!state.error;
  const count = counted(selected.length, "thread");

  // A changed or missing thread cancels the whole confirmation, even if it comes back on the next read.
  if (checked.size && (selected.length !== checked.size || state.error)) {
    setChecked(new Set());
    setNotice("The list changed. Check the threads again.");
  }
  const choose = (next: Set<string>) => {
    setNotice("");
    setChecked(next);
  };
  const toggle = (key: string) => {
    const next = new Set(checked);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    choose(next);
  };
  async function remove(run: Run) {
    const pending = drafts.unsent();
    if (blocked || selected.some((thread) => !checked.has(stamp(thread, pending)))) {
      throw new NotSent("Check the latest list before deleting threads.", "Close this and check the threads again.");
    }
    try {
      const { deleted } = await run(api.deleteChatThreads(selected.map(version)));
      drafts.discard(deleted);
      done(deleted);
      close();
    } catch (error) {
      // Any refusal needs a fresh preview. A lost answer may mean the deletion already went through.
      setChecked(new Set());
      if (error instanceof ApiError && refused(error)) {
        setNotice(error.detail);
        void readNow(read);
      } else {
        setNotice(CHECK_FIRST);
      }
      throw error;
    }
  }
  return (
    <Modal opened onClose={close} title="Clean up threads" size="lg" closeButtonProps={{ "aria-label": "Close" }}>
      <Stack gap="sm">
        <Text size="sm"><strong>{scope}</strong> · Oldest first. Search and other filters don't apply.</Text>
        <Text size="sm">{warning}</Text>
        {state.loading && <Loader size="sm" />}
        {state.error && <ReadProblem read={read} state={state} />}
        {notice && <Text role="alert" size="sm">{notice}</Text>}
        {state.data && !state.error && !threads.length && <Text size="sm">No threads to clean up.</Text>}
        {threads.length > 0 && (
          <>
            <Group gap="xs">
              <Button size="compact-sm" variant="subtle" disabled={blocked}
                onClick={() => choose(new Set(threads.map(({ key }) => key)))}>
                Select all
              </Button>
              <Button size="compact-sm" variant="subtle" disabled={!checked.size} onClick={() => choose(new Set())}>Select none</Button>
            </Group>
            <div className="chat-cleanup" role="region" aria-label="Chat threads" aria-busy={state.refreshing} tabIndex={0}>
              {threads.map(({ thread, key }) => {
                const notes = [
                  thread.personal && "Your posts", thread.decision && "Decision", thread.draft && "ADR draft",
                  unsent.has(thread.root_id) && "Unsent draft",
                ].filter(Boolean).join(" · ");
                const repo = thread.second_repo_name ? `Comparison · ${thread.repo_name} + ${thread.second_repo_name}` : thread.repo_name;
                const title = subject(thread);
                return (
                  <div key={`${thread.root_id}:${thread.seen}`} className="chat-candidate">
                    <label>
                      <input type="checkbox" checked={checked.has(key)} onChange={() => toggle(key)} disabled={blocked}
                        aria-describedby={`cleanup-${thread.root_id}`} />
                      <strong>{title}</strong>
                    </label>
                    <div id={`cleanup-${thread.root_id}`}>
                      <Text size="xs" c="dimmed">{repo} · {counted(thread.posts, "post")} · {dateTimeWithZone(thread.at)}</Text>
                      {notes && <Text size="sm" fw={600}>{notes}</Text>}
                    </div>
                    <PostText entry={thread} title={title} />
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
            says={`${warning} You can't undo this.`} onConfirm={remove} />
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
