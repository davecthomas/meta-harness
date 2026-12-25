import { Button, Center, Drawer, Group, Loader, Select, Stack, Tabs, Text, TextInput, Title, UnstyledButton } from "@mantine/core";
import { IconAdjustmentsHorizontal, IconBook2, IconGitBranch, IconMessages, IconPlus, IconSearch } from "@tabler/icons-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Holds, useMayChange } from "../../access";
import { api } from "../../api";
import { PageHeader, usePageTitle, usePhone } from "../../components/ui";
import { readNow, useData } from "../../data";
import { dateTimeWithZone } from "../../display";
import { Activity, Agents, ready, speaker } from "./Agents";
import { Composer, kinds, NoRepos } from "./Composer";
import { Drafts, useDraft } from "./drafts";
import { Newer, ReadProblem, usePages } from "./pages";
import { Swimmer } from "./Swimmer";
import { EntryKind, repoLabel, subject, Thread, type Selection } from "./Thread";
import type { Entry, Filters, Kind, Room } from "./api";
import "./chatroom.css";

export function ChatroomPage() {
  usePageTitle("Agent Chat");
  const state = useData(api.chatRoom());
  return (
    <Holds area="chatroom">
      <div className="chat-room">
        <div className="chat-title">
          <div className="chat-heading-copy">
            <PageHeader title="Agent Chat" />
            <Text size="sm" c="dimmed">Discuss repo decisions with your agents.</Text>
          </div>
          <Swimmer />
          {state.data?.agents_available && <Agents room={state.data} />}
        </div>
        {state.error && <ReadProblem state={state} read={api.chatRoom()} />}
        {state.loading && <Center p="xl">Loading Agent Chat...</Center>}
        {state.data && <Notebook room={state.data} />}
      </div>
    </Holds>
  );
}

const ALL = "all";
type Pick = Selection | "new" | "list";

function Notebook({ room }: { room: Room }) {
  const phone = usePhone();
  const mayChange = useMayChange();
  const registered = useData(api.goalRepos());
  const names = registered.error ? null : [...new Set(registered.data?.map((r) => r.name) ?? [])];
  const [drafts] = useState(() => new Drafts());
  const [filters, setFilters] = useState<Filters>({ view: "discussions" });
  const [words, setWords] = useState("");
  const [panel, setPanel] = useState(false);
  const [picked, setPicked] = useState<Pick>();
  const list = usePages(filters);
  const previous = useRef<HTMLElement | null>(null);
  const results = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const log = filters.view === "log";
  const filtered = !!(filters.repo_id || filters.category || filters.words || filters.kind);
  const shown = typeof picked === "object" ? picked : null;
  const newThread = picked === "new";
  const detail = newThread || !!shown;
  // New goal lists names only. If the room doesn't list its repos, keep the tab identities
  // we have seen so far, even when a category or a search leaves one of those tabs empty.
  const [known] = useState(() => new Map<string, string>());
  const saved = new Map(room.repos?.map(({ repo_id, repo_name }) => [repo_id, repo_name] as const) ?? known);
  for (const entry of list.entries) {
    if (!saved.has(entry.repo_id)) saved.set(entry.repo_id, entry.repo_name);
    if (entry.pair && !saved.has(entry.pair.second_repo_id)) saved.set(entry.pair.second_repo_id, entry.pair.second_repo_name);
  }
  useEffect(() => {
    if (!room.repos) for (const [id, name] of saved) known.set(id, name);
  }, [room.repos, list.top.data, list.entries.length]);
  const repos = new Map(saved);
  const counts = new Map<string, number>();
  for (const name of saved.values()) counts.set(name, (counts.get(name) ?? 0) + 1);
  for (const name of names ?? []) if (!counts.has(name)) repos.set(name, name);
  const active = filters.repo_id ?? ALL;
  const repo = repos.get(active) ?? "";
  const options = [...repos].map(([value, name]) => ({
    value, label: (counts.get(name) ?? 0) > 1 ? `${name} (${value})` : name,
  }));
  const top = list.entries[0];
  // Auto-select once, never change threads because another one got a reply.
  useEffect(() => {
    if (!phone && !picked && top && !list.top.refreshing && !list.notice) {
      setPicked({ thread: top.root_id, focus: log || filters.words ? top.id : undefined });
    }
  }, [phone, picked, top, list.top.refreshing, list.top.error, log, filters.words]);
  useLayoutEffect(() => {
    if (picked === "list") {
      const target = previous.current?.isConnected ? previous.current : results.current?.querySelector<HTMLElement>("button");
      (target ?? results.current)?.focus({ preventScroll: true });
    } else if (phone && detail) content.current?.focus();
  }, [picked, phone]);
  const back = () => setPicked("list");
  const open = (choice: Pick) => {
    previous.current = document.activeElement as HTMLElement;
    setPicked(choice);
  };
  const filter = (next: Filters) => {
    previous.current = null;
    setFilters(next);
    setPicked(undefined);
    if (results.current) results.current.scrollTop = 0;
  };
  const narrow = (id: string | null) => filter({ ...filters, repo_id: !id || id === ALL ? undefined : id });
  const clear = () => {
    setWords("");
    filter({ view: filters.view });
  };
  const search = () => {
    filter({ ...filters, words: words.trim() || undefined });
    setPanel(false);
  };
  const inputs = (
    <Stack gap="xs">
      {(phone || options.length > 5) && <Select searchable label="Repo" value={active} allowDeselect={false} data={[{ value: ALL, label: "All repos" }, ...options]} onChange={narrow} />}
      <div className="chat-fields">
        <Select label="Category" searchable clearable placeholder="All categories" data={room.categories} value={filters.category ?? null}
          onChange={(category) => filter({ ...filters, category: category || undefined })} />
        <Select label="Kind" clearable placeholder="All kinds" value={filters.kind ?? null}
          data={Object.entries(kinds).filter(([value]) => !log || value !== "message").map(([value, label]) => ({ value, label }))}
          onChange={(kind) => filter({ ...filters, kind: kind as Kind || undefined })} />
      </div>
      <Group gap="xs" align="end">
        <TextInput label="Search words" placeholder="All words" flex={1} miw={110} leftSection={<IconSearch size={16} />}
          autoComplete="off" value={words} onChange={(e) => setWords(e.currentTarget.value)}
          onKeyDown={(e) => { if (e.key === "Enter") search(); }} />
        <Button variant="default" onClick={search}>Search</Button>
      </Group>
      {(filtered || words) && <Button variant="subtle" size="compact-sm" onClick={clear}>Clear filters</Button>}
    </Stack>
  );
  const noRepos = !registered.loading && names?.length === 0;
  return (
    <Tabs value={active} onChange={narrow} keepMounted={false}>
      <Tabs.List aria-label="Repo" className="mh-tab-scroll">
        <Tabs.Tab value={ALL}>All repos</Tabs.Tab>
        {options.map(({ value, label }) => (
          <Tabs.Tab key={value} value={value} leftSection={<IconGitBranch size={15} />}>{label}</Tabs.Tab>
        ))}
      </Tabs.List>
      <Tabs.Panel value={active}>
        <div className="chat-layout">
          <section className="chat-index" aria-label={log ? "Log" : "Discussions"} hidden={phone && detail}>
            <Stack className="chat-tools" gap="sm">
              <Group justify="space-between" gap="xs">
                {mayChange && !noRepos && <Button leftSection={<IconPlus size={16} />} disabled={registered.loading} onClick={() => open("new")}>New thread</Button>}
                {phone && <Button variant="default" leftSection={<IconAdjustmentsHorizontal size={16} />} onClick={() => setPanel(true)}>Filters</Button>}
              </Group>
              {noRepos && <NoRepos />}
              <div className="chat-views">
                <UnstyledButton aria-pressed={!log} onClick={() => filter({ ...filters, view: "discussions" })}><IconMessages size={17} /> Discussions</UnstyledButton>
                <UnstyledButton aria-pressed={log} onClick={() => filter({ ...filters, view: "log", kind: filters.kind === "message" ? undefined : filters.kind })}><IconBook2 size={17} /> Log</UnstyledButton>
              </div>
              {phone ? (
                <Drawer title="Filters" size="100%" opened={panel} onClose={() => setPanel(false)} closeButtonProps={{ "aria-label": "Close" }}>
                  {inputs}
                  <Button mt="md" fullWidth onClick={() => setPanel(false)}>Close</Button>
                </Drawer>
              ) : inputs}
              {list.notice}
              <Newer count={list.newer} show={() => { list.latest(); if (results.current) results.current.scrollTop = 0; }} />
            </Stack>
            <div className="chat-results" ref={results} aria-busy={list.top.refreshing} role="region" aria-label="Thread list" tabIndex={0}
              onScroll={(e) => {
                if (e.currentTarget.scrollTop > 8) list.pin();
                else if (list.pinned && !list.newer && !list.loading) list.latest();
              }}>
              {list.entries.map((entry) => (
                <Result key={log ? entry.id : entry.root_id} room={room} log={log} entry={entry}
                  selected={shown?.thread === entry.root_id && (!log || shown.focus === entry.id)}
                  open={() => open({ thread: entry.root_id, focus: log || filters.words ? entry.id : undefined })} />
              ))}
              {list.loading && <Center p="sm"><Loader size="sm" /></Center>}
              {!list.notice && !list.loading && !list.entries.length && (
                <Stack gap="xs" p="md">
                  <Text size="sm" c="dimmed">
                    {filtered ? "Nothing matches these filters."
                      : log ? "No insights, proposals or decisions yet."
                      : ready(room) ? "No messages yet. Your architects can discuss design choices as work happens. You don't need to post first."
                      : "No messages yet. Pick a repo and start a conversation."}
                  </Text>
                  {!filtered && !log && <Activity room={room} />}
                  {phone && filtered && <Button variant="default" onClick={clear}>Clear filters</Button>}
                </Stack>
              )}
              {list.more && <Button variant="default" m="sm" onClick={list.more}>Show older</Button>}
            </div>
          </section>
          <div className="chat-detail" hidden={phone && !detail} ref={content} tabIndex={-1}>
            {newThread && mayChange ? (
              <NewThread key={active} name={active} repo={repo} names={names} drafts={drafts} room={room} back={back}
                done={(entry) => {
                  if (entry.repo_id !== active && active !== ALL) filter({ ...filters, repo_id: entry.repo_id });
                  list.latest();
                  setPicked({ thread: entry.root_id });
                }} />
            ) : shown ? (
              <Thread key={shown.focus ?? shown.thread} selected={shown} room={room} drafts={drafts} open={setPicked} back={back} log={log} />
            ) : (
              <Center h="100%" p="lg">
                <Stack gap="xs" align="center" c="dimmed">
                  {log ? <IconBook2 size={32} stroke={1.5} /> : <IconMessages size={32} stroke={1.5} />}
                  <Text size="sm">{log ? "Open a log entry to read the discussion." : "Choose a discussion or start a new thread."}</Text>
                </Stack>
              </Center>
            )}
          </div>
        </div>
      </Tabs.Panel>
    </Tabs>
  );
}

function Result({ room, entry, log, selected, open }: { room: Room; entry: Entry; log: boolean; selected: boolean; open: () => void }) {
  return (
    <UnstyledButton className="chat-result" aria-current={selected || undefined} onClick={open}>
      <Text component="span" size="sm" fw={650} lineClamp={2}>{subject(entry)}</Text>
      <Text component="span" size="xs" c="dimmed">{[repoLabel(entry), entry.category].filter(Boolean).join(" · ")}</Text>
      <Text component="span" size="sm" lineClamp={2}>{speaker(room, entry)}: {entry.text}</Text>
      <Group component="span" gap={6} justify="space-between">
        <EntryKind entry={entry} />
        {log && <Text span size="xs" fw={600}>Open thread</Text>}
      </Group>
      {log && <Text component="time" size="xs" c="dimmed" dateTime={entry.at}>{dateTimeWithZone(entry.at)}</Text>}
    </UnstyledButton>
  );
}

function NewThread({ name, repo, names, room, drafts, back, done }: {
  name: string; repo: string; names: string[] | null; room: Room; drafts: Drafts; back: () => void; done: (entry: Entry) => void;
}) {
  const form = useDraft(drafts, `new:${name}`, repo);
  return (
    <div className="chat-new">
      <Title order={2} size="h4">New thread</Title>
      {names === null && <Button size="xs" variant="default" onClick={() => void readNow(api.goalRepos())}>Try again</Button>}
      <Composer {...form} room={room} repos={names} allowed={ready(room)} cancel={back} done={(entry) => { form.clear(); done(entry); }} />
    </div>
  );
}
