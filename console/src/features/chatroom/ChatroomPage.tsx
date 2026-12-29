import { Anchor, Button, Center, Drawer, Group, Loader, Select, Stack, Tabs, Text, TextInput, Title, UnstyledButton } from "@mantine/core";
import { IconAdjustmentsHorizontal, IconGitBranch, IconMessages, IconPlus, IconSearch } from "@tabler/icons-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Holds, useMayChange } from "../../access";
import { api } from "../../api";
import { ReadFailed } from "../../components/ReadFailed";
import { PageHeader, usePageTitle, usePhone } from "../../components/ui";
import { readNow, useData } from "../../data";
import { dateTimeWithZone } from "../../display";
import { Agents, ready, speaker } from "./Agents";
import { Cleanup } from "./Cleanup";
import { Composer, kinds, NoRepos, type Draft } from "./Composer";
import { Drafts, useDraft } from "./drafts";
import { Offers } from "./Offers";
import { Newer, ReadProblem, usePages } from "./pages";
import { Swimmer } from "./Swimmer";
import { EntryKind, repoLabel, subject, Thread, type Selection } from "./Thread";
import type { Entry, Filters, Kind, Room } from "./api";
import { SUBTITLE } from "./subtitle";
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
            <Text size="sm" c="dimmed">{SUBTITLE}</Text>
          </div>
          <Swimmer />
          {state.data?.agents_available && <Agents room={state.data} />}
        </div>
        {state.error && <ReadProblem state={state} read={api.chatRoom()} />}
        {state.loading && <Center p="xl">Loading Agent Chat...</Center>}
        {state.data && <Contents room={state.data} />}
      </div>
    </Holds>
  );
}

// The decisions to approve, then the discussions behind one button. Once opened, the discussions stay on the page when
// hidden, so a draft started there is kept.
function Contents({ room }: { room: Room }) {
  const [params] = useSearchParams();
  const [linked] = useState(() => params.has("post") || params.has("change"));
  const offers = useData(api.chatOffers());
  const [drafts] = useState(() => new Drafts());
  const [opened, setOpened] = useState(linked);
  const [visible, setVisible] = useState(linked);
  const [asked, setAsked] = useState<Selection>();
  const [gone, setGone] = useState<string[]>();
  const discussions = useRef<HTMLDivElement>(null);
  const show = (next: boolean) => {
    setVisible(next);
    if (next) setOpened(true);
  };
  // The decisions above push the discussions down when they land.
  useEffect(() => {
    if (asked || linked) discussions.current?.scrollIntoView({ block: "start" });
  }, [asked, offers.loading]);
  return (
    <>
      <Offers room={room} state={offers}
        open={({ entry }) => {
          show(true);
          setAsked({ thread: entry.root_id, focus: entry.id });
        }}
        deleted={(threads) => {
          drafts.discard(threads);
          setGone(threads);
        }} />
      <div className="chat-discussions" ref={discussions}>
        <Button variant="default" leftSection={<IconMessages size={16} />} aria-expanded={visible} onClick={() => show(!visible)}>
          {visible ? "Hide discussions" : "Show discussions"}
        </Button>
        {opened && <div hidden={!visible}><Notebook room={room} drafts={drafts} asked={asked} gone={gone} /></div>}
      </div>
    </>
  );
}

const ALL = "all";
type Pick = Selection | "new" | "list";
type Search = Omit<Filters, "view" | "thread_of">;

// asked: the thread a decision above came from, once its owner asks to read it. gone: the threads they deleted there.
function Notebook({ room, drafts, asked, gone }: { room: Room; drafts: Drafts; asked?: Selection; gone?: string[] }) {
  const phone = usePhone();
  const mayChange = useMayChange();
  const registered = useData(api.goalRepos());
  const names = registered.error ? null : [...new Set(registered.data?.map((r) => r.name) ?? [])];
  const [filters, setFilters] = useState<Search>({});
  const [words, setWords] = useState("");
  const [panel, setPanel] = useState(false);
  // The ADR tab of Repos links here: `post` opens that post, and `change` proposes a change to that decision of the
  // repo's ADR. The address drops it once that post's thread is open, or the person picks something else.
  const [params, setParams] = useSearchParams();
  const [post, change] = [params.get("post"), params.get("change")];
  const [picked, setPicked] = useState<Pick | undefined>(post ? { thread: post, focus: post } : change ? "new" : undefined);
  // Show each matching record when looking for decisions, proposals or insights, even in the same discussion.
  const individual = !!filters.kind && filters.kind !== "message";
  const pinpoint = !!(filters.kind || filters.words);
  const list = usePages({ ...filters, view: individual ? "log" : "discussions" });
  const previous = useRef<HTMLElement | null>(null);
  const results = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const filtered = !!(filters.repo_id || filters.category || filters.words || filters.kind);
  const shown = typeof picked === "object" ? picked : null;
  const newThread = picked === "new";
  const detail = newThread || !!shown;
  // Only New thread needs the full repo list. Older rooms omit repos, so keep the ones
  // seen in discussions even when a search or category hides them.
  const [known] = useState(() => new Map<string, string>());
  const saved = new Map(room.repos?.map(({ repo_id, repo_name }) => [repo_id, repo_name] as const) ?? known);
  for (const entry of list.entries) {
    if (!saved.has(entry.repo_id)) saved.set(entry.repo_id, entry.repo_name);
    if (entry.pair && !saved.has(entry.pair.second_repo_id)) saved.set(entry.pair.second_repo_id, entry.pair.second_repo_name);
  }
  useEffect(() => {
    if (!room.repos) for (const [id, name] of saved) known.set(id, name);
  }, [room.repos, list.top.data, list.entries.length]);
  const counts = new Map<string, number>();
  for (const name of saved.values()) counts.set(name, (counts.get(name) ?? 0) + 1);
  const active = filters.repo_id ?? ALL;
  const repo = saved.get(active) ?? "";
  const options = [...saved].map(([value, name]) => ({
    value, label: (counts.get(name) ?? 0) > 1 ? `${name} (${value})` : name,
  }));
  const top = list.entries[0];
  // Auto-select once, never change threads because another one got a reply.
  useEffect(() => {
    if (!phone && !picked && top && !list.top.refreshing && !list.notice) {
      setPicked({ thread: top.root_id, focus: pinpoint ? top.id : undefined });
    }
  }, [phone, picked, top, list.top.refreshing, list.top.error, pinpoint]);
  useLayoutEffect(() => {
    if (picked === "list") {
      const target = previous.current?.isConnected ? previous.current : results.current?.querySelector<HTMLElement>("button");
      (target ?? results.current)?.focus({ preventScroll: true });
    } else if (phone && detail) content.current?.focus();
  }, [picked, phone]);
  const choose = (choice?: Pick) => {
    setPicked(choice);
    if (post || change) setParams({}, { replace: true });
  };
  useEffect(() => {
    previous.current = null;
    if (asked) choose(asked);
  }, [asked]);
  useEffect(() => {
    if (shown && gone?.includes(shown.thread)) choose(undefined);
  }, [gone]);
  const back = () => choose("list");
  const open = (choice: Pick) => {
    previous.current = document.activeElement as HTMLElement;
    choose(choice);
  };
  const filter = (next: Search) => {
    previous.current = null;
    setFilters(next);
    choose(undefined);
    if (results.current) results.current.scrollTop = 0;
  };
  const narrow = (id: string | null) => filter({ ...filters, repo_id: !id || id === ALL ? undefined : id });
  const clear = () => {
    setWords("");
    filter({});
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
          data={Object.entries(kinds).map(([value, label]) => ({ value, label }))}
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
  const starting: Starting = {
    names, drafts, room, back,
    done: (entry) => {
      if (entry.repo_id !== active && active !== ALL) filter({ ...filters, repo_id: entry.repo_id });
      list.latest();
      choose({ thread: entry.root_id });
    },
  };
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
          <section className="chat-index" aria-label="Discussions" hidden={phone && detail}>
            <Stack className="chat-tools" gap="sm">
              <Group justify="space-between" gap="xs">
                {mayChange && !noRepos && <Button leftSection={<IconPlus size={16} />} disabled={registered.loading} onClick={() => open("new")}>New thread</Button>}
                {mayChange && <Cleanup key={active} repoId={filters.repo_id} scope={options.find((option) => option.value === active)?.label ?? filters.repo_id ?? "All repos"}
                  drafts={drafts} room={room} done={(deleted) => {
                    if (shown && deleted.includes(shown.thread)) back();
                    if (list.pinned) list.latest();
                  }} />}
                {phone && <Button variant="default" leftSection={<IconAdjustmentsHorizontal size={16} />} onClick={() => setPanel(true)}>Filters</Button>}
              </Group>
              {noRepos && <NoRepos />}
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
                <Result key={entry.id} room={room} entry={entry}
                  selected={shown?.thread === entry.root_id && (!individual || shown.focus === entry.id)}
                  open={() => open({ thread: entry.root_id, focus: pinpoint ? entry.id : undefined })} />
              ))}
              {list.loading && <Center p="sm"><Loader size="sm" /></Center>}
              {!list.notice && !list.loading && !list.entries.length && (
                <Stack gap="xs" p="md">
                  <Text size="sm" c="dimmed">
                    {filtered ? "Nothing matches these filters."
                      : ready(room) ? "No messages yet. Your architects settle design choices as work happens. You don't need to post first."
                      : "No messages yet. Pick a repo and start a conversation."}
                  </Text>
                  {phone && filtered && <Button variant="default" onClick={clear}>Clear filters</Button>}
                </Stack>
              )}
              {list.more && <Button variant="default" m="sm" onClick={list.more}>Show older</Button>}
            </div>
          </section>
          <div className="chat-detail" hidden={phone && !detail} ref={content} tabIndex={-1}>
            {newThread && mayChange && change ? (
              registered.loading ? <Loader m="md" size="sm" /> : <ChangeThread key={change} id={change} {...starting} />
            ) : newThread && mayChange ? (
              <NewThread key={active} name={active} repo={repo} {...starting} />
            ) : shown ? (
              <Thread key={shown.focus ?? shown.thread} selected={shown} room={room} drafts={drafts} open={choose} back={phone ? back : undefined} />
            ) : (
              <Center h="100%" p="lg">
                <Stack gap="xs" align="center" c="dimmed">
                  <IconMessages size={32} stroke={1.5} />
                  <Text size="sm">Choose a discussion or start a new thread.</Text>
                </Stack>
              </Center>
            )}
          </div>
        </div>
      </Tabs.Panel>
    </Tabs>
  );
}

function Result({ room, entry, selected, open }: { room: Room; entry: Entry; selected: boolean; open: () => void }) {
  return (
    <UnstyledButton className="chat-result" aria-current={selected || undefined} onClick={open}>
      <Text component="span" size="sm" fw={650} lineClamp={2}>{subject(entry)}</Text>
      <Text component="span" size="xs" c="dimmed">{[repoLabel(entry), entry.category].filter(Boolean).join(" · ")}</Text>
      <Text component="span" size="sm" lineClamp={2}>{speaker(room, entry)}: {entry.text}</Text>
      <Group component="span" gap={6} justify="space-between">
        <EntryKind entry={entry} />
        <Text component="time" size="xs" c="dimmed" dateTime={entry.at}>{dateTimeWithZone(entry.at)}</Text>
      </Group>
    </UnstyledButton>
  );
}

// What each form that starts a thread takes.
interface Starting {
  names: string[] | null;
  room: Room;
  drafts: Drafts;
  back: () => void;
  done: (entry: Entry) => void;
}

// A proposal to change a decision of a repo's ADR. It starts a thread of its own, since the one the decision came from
// is private to the person who made it.
function ChangeThread({ id, ...starting }: Starting & { id: string }) {
  const { data, error, more } = useData(api.decisions());
  const repo = data?.find((one) => one.decisions.some((decision) => decision.id === id));
  const title = repo?.decisions.find((decision) => decision.id === id)?.title;
  if (repo && title) {
    return <NewThread name={`change:${id}`} repo={repo.repo} start={{ kind: "proposal", subject: title, text: `Change this decision: ${title}\n\n` }} {...starting} />;
  }
  return (
    <div className="chat-new">
      {data ? (
        <Text size="sm">Another decision replaced this one, or you can't read it now. <Anchor component={Link} to="/repos?tab=adr" inherit>See the current decisions</Anchor></Text>
      ) : error ? <ReadFailed what="the decision" error={error} more={more} /> : <Loader size="sm" />}
    </div>
  );
}

function NewThread({ name, repo, start, names, room, drafts, back, done }: Starting & { name: string; repo: string; start?: Partial<Draft> }) {
  const form = useDraft(drafts, `new:${name}`, repo, undefined, start);
  return (
    <div className="chat-new">
      <Title order={2} size="h4">New thread</Title>
      {names === null && <Button size="xs" variant="default" onClick={() => void readNow(api.goalRepos())}>Try again</Button>}
      <Composer {...form} room={room} repos={names} allowed={ready(room)} cancel={back} done={(entry) => { form.clear(); done(entry); }} />
    </div>
  );
}
