import { Button, Group, Loader, Modal, Select, Stack, Text, TextInput } from "@mantine/core";
import { useState } from "react";
import { ConfirmButton } from "../../components/ConfirmButton";
import { chatroomApi as api, type Entry } from "./api";
import { choicesUnavailable } from "./Composer";
import { usePages } from "./pages";

export function Comparison({ first, close, open }: { first: Entry; close: () => void; open: (entry: Entry) => void }) {
  const [repo, setRepo] = useState("");
  const [second, setSecond] = useState("");
  const [request, setRequest] = useState(() => crypto.randomUUID());
  const list = usePages({ view: "log", kind: "insight" });
  const others = list.entries.filter((e) => e.repo_id !== first.repo_id && !e.pair);
  const repos = new Map(others.map((e) => [e.repo_id, e.repo_name]));
  const matches = others.filter((e) => e.repo_id === repo);
  const valid = !!second.trim() && (!!list.notice || matches.some((entry) => entry.id === second));
  const choose = (id: string) => {
    setRequest(crypto.randomUUID());
    setSecond(id);
  };
  const narrow = (value: string) => {
    setRepo(value);
    choose("");
  };
  return (
    <Modal opened onClose={close} title="Compare" centered>
      <Stack>
        <Text fw={600}>{first.repo_name}</Text>
        <Text size="sm" className="chat-quote">{first.text}</Text>
        {list.notice}
        {list.loading && <Loader size="sm" />}
        {!list.loading && !list.notice && !list.more && !others.length && <Text>No insight from another repo is available to compare.</Text>}
        {list.notice ? (
          <>
            <TextInput label="Other repo" description={choicesUnavailable} value={repo} onChange={(e) => narrow(e.currentTarget.value)} />
            <TextInput label="Other insight" placeholder="Insight ID" value={second} onChange={(e) => choose(e.currentTarget.value)} />
          </>
        ) : (others.length > 0 || !!repo) && (
          <>
            <Select label="Other repo" searchable value={repo || null} onChange={(value) => narrow(value ?? "")}
              data={[...repos].map(([value, label]) => ({ value, label }))} error={!!repo && !repos.has(repo) && "No longer available"} />
            <Select label="Other insight" searchable disabled={!repo} value={second || null} onChange={(value) => choose(value ?? "")}
              data={matches.map((e) => ({ value: e.id, label: [e.subject, e.text].filter(Boolean).join(" · ") }))}
              error={!!second && !valid && "No longer available"} />
          </>
        )}
        {list.more && <Button variant="default" onClick={list.more}>Show older</Button>}
        <Group justify="flex-end">
          <Button variant="default" onClick={close}>Cancel</Button>
          {valid && repo.trim() && <ConfirmButton label="Start comparison" title="Start comparison?" cancel="Cancel"
            says="Let agents discuss these two insights together? Only this thread can use both. Replies count toward both Agent Chat limits."
            onConfirm={async (run) => open(await run(api.compareChatInsights(first.id, second.trim(), request)))} />}
        </Group>
      </Stack>
    </Modal>
  );
}

export function StopComparison({ root }: { root: string }) {
  return (
    <ConfirmButton label="Stop comparing" size="xs" title="Stop comparing?" cancel="Cancel" variant="default"
      says="Stop agent replies here? You can still read the thread." onConfirm={(run) => run(api.stopChatComparison(root))} />
  );
}
