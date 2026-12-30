import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { useDebouncedValue } from "@mantine/hooks";
import { readNow, shown, useData } from "../../data";
import { useSearchParams } from "react-router-dom";
import { Badge, Box, Button, Group, Modal, ScrollArea, Select, Switch, Table, Text, TextInput } from "@mantine/core";
import { api, type LogEntry, type LogPage } from "../../api";
import { CodeBlock } from "../../code/Code";
import { JSON_CODE } from "../../code/languages";
import { Empty, ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { Said } from "../../components/Said";
import { Refreshing } from "../../components/Refreshing";
import { pressKeys } from "../../components/press";

const CUSTOM = "custom";
const RANGES = [
  { value: "15", label: "Last 15 minutes" },
  { value: "60", label: "Last hour" },
  { value: "360", label: "Last 6 hours" },
  { value: "1440", label: "Last day" },
  { value: "10080", label: "Last week" },
  { value: "20160", label: "Last 2 weeks" },
  { value: "43200", label: "Last 30 days" },
  { value: CUSTOM, label: "Custom" },
];
const SEVERITIES = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"];
// The HTTP Gateway's record of each model call, which names the person it was for and its repo. A call has no
// severity of its own: one that failed reads as a warning.
const MODEL_CALLS = "model-calls";
const COLORS: Record<string, string> = { WARNING: "yellow", ERROR: "red", CRITICAL: "red", ALERT: "red", EMERGENCY: "red", INFO: "blue" };
// Each entry is one line of this height, so the page draws only the rows on screen, however many are loaded.
const ROW = 30;
// Rows drawn above and below the screen, so a quick scroll shows no gap.
const OVERSCAN = 15;
// The list's height before it is measured.
const VIEW = 600;
// Older reads in a row that find nothing before the page waits for a press: each read is up to five of Google's
// 60 requests a minute.
const EMPTY_READS = 3;

// The older pages read for the first page whose path is `of`. asking: the token of the page being read.
type Older = { of: string; pages: LogPage[]; asking: string | null; empties: number };
const NONE: never[] = [];
const fresh = (of: string): Older => ({ of, pages: NONE, asking: null, empties: 0 });

// An entry's own id from Cloud Logging, so a page read twice shows each entry once.
const keyOf = (line: LogEntry) => String(line.entry?.insertId ?? [line.time, line.service, line.message].join("|"));
const when = (line: LogEntry) => Date.parse(line.time) || 0;

// Two lists of entries as one, each entry once, newest first.
function merged(a: LogEntry[], b: LogEntry[]): LogEntry[] {
  const seen = new Set<string>();
  return [...a, ...b].filter((line) => !seen.has(keyOf(line)) && !!seen.add(keyOf(line))).sort((x, y) => when(y) - when(x));
}

// A time as a datetime-local field shows it, in the person's own zone.
const inputTime = (at: Date) => new Date(at.getTime() - at.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
const isoOf = (local: string) => {
  const at = new Date(local);
  return local && !Number.isNaN(at.getTime()) ? at.toISOString() : undefined;
};

// The VM's services' logs and the edge's, from Cloud Logging, newest first. Older entries load as the list is
// scrolled to its end, until none are left.
export function LogsPage() {
  usePageTitle("Logs");
  const [unit, setUnit] = useState<string | null>(null);
  // Model calls only: the person they were for and their repo, each picked from its list.
  const [person, setPerson] = useState<string | null>(null);
  const [repo, setRepo] = useState<string | null>(null);
  const calls = unit === MODEL_CALLS;
  const people = useData(calls ? api.users() : null);
  const repos = useData(calls ? api.repos() : null);
  // Opens on warnings and errors: what went wrong, without the routine lines around it. A link may name the
  // search and the range, as a failed task's page does (?q=<task id>&minutes=1440).
  const [params] = useSearchParams();
  const [severity, setSeverity] = useState<string | null>("WARNING");
  const linked = params.get("minutes");
  const [minutes, setMinutes] = useState(RANGES.some((r) => r.value === linked && r.value !== CUSTOM) ? linked! : "60");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [q, setQ] = useState(params.get("q") ?? "");
  const [follow, setFollow] = useState(false);
  const [open, setOpen] = useState<LogEntry | null>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const list = useRef<HTMLDivElement>(null);

  const filters = useMemo(() => {
    const base = {
      unit: unit ?? undefined,
      severity: severity ?? undefined,
      q: q.trim() || undefined,
      user: calls ? person ?? undefined : undefined,
      repo: calls ? repo ?? undefined : undefined,
    };
    if (minutes !== CUSTOM) return { ...base, minutes: Number(minutes) };
    const start = isoOf(from);
    return start ? { ...base, start, end: isoOf(to) } : null;
  }, [unit, severity, minutes, from, to, q, calls, person, repo]);
  // A read waits until the filters stop changing for a moment, so typing a search reads once.
  const [settled] = useDebouncedValue(filters, 300);

  // The newest page for the filters. While a new filter's page is read, the store keeps the last one on screen.
  const described = settled ? api.logs(settled) : null;
  const firstRead = useData(described, { keep: true });
  const view = firstRead.data;
  // Whether the page shown is these filters' own, as the store holds it, and not the last filters' kept one.
  const own = described !== null && shown(described) !== null;
  // The filters whose entries are shown: these once their page lands, and the last ones until then.
  const path = described?.path ?? "";
  const [lastPath, setLastPath] = useState("");
  const viewPath = own ? path : lastPath;
  if (viewPath !== lastPath) setLastPath(viewPath);
  // Later reads use the start the first page answered, and the same filters.
  const from_ = view && settled && own ? { ...settled, minutes: undefined, start: view.start, end: view.end ?? undefined } : null;

  // The older pages read for the page shown: each answer, the page being read, and how many in a row were empty.
  const [older, setOlder] = useState<Older>(() => fresh(""));
  const mine = older.of === viewPath ? older : fresh(viewPath);
  const olderRead = useData(from_ && mine.asking ? api.logs({ ...from_, page: mine.asking }) : null);
  // An answer kept from an earlier read of the same token is taken only once a read after the press has landed,
  // and never when that read failed: the page keeps asking and shows the error.
  if (mine.asking && olderRead.data && !olderRead.refreshing && !olderRead.error) {
    const page = olderRead.data;
    setOlder({ of: viewPath, pages: [...mine.pages, page], asking: null, empties: page.entries.length ? 0 : mine.empties + 1 });
  }
  const readingOlder = !!mine.asking && !olderRead.error;
  const olderFailed = !!mine.asking && !!olderRead.error;

  // Follow reads only the newest page, from the start the first read used, on its pace (api.ts), and keeps every
  // entry it brought, with the older entries loaded.
  const followRead = useData(follow && from_ ? api.logsFollowed(from_) : null);
  const [heard, setHeard] = useState<{ of: string; seen: LogPage | null; entries: LogEntry[] }>({ of: "", seen: null, entries: [] });
  const followed = heard.of === viewPath ? heard : { of: viewPath, seen: null, entries: NONE };
  if (followRead.data && followRead.data !== followed.seen) {
    setHeard({ of: viewPath, seen: followRead.data, entries: merged(followRead.data.entries, followed.entries) });
  }

  const error = firstRead.error ?? olderRead.error ?? followRead.error;
  const next = (mine.pages.at(-1) ?? view)?.next ?? null;
  const entries = useMemo(
    () => (view ? merged(followed.entries, mine.pages.reduce((all, page) => merged(all, page.entries), view.entries)) : []),
    [view, followed.entries, mine.pages],
  );
  const units = view?.units ?? [];
  const height = list.current?.clientHeight || VIEW;

  // A new filter's entries start at the top of the list.
  useLayoutEffect(() => {
    list.current?.scrollTo?.({ top: 0 });
    setScrollTop(0);
  }, [viewPath]);

  // Reads the next older page when the end of the list is on screen.
  const atEnd = scrollTop + height >= (entries.length - OVERSCAN) * ROW;
  if (from_ && next && atEnd && !mine.asking && mine.empties < EMPTY_READS) setOlder({ ...mine, asking: next });

  // Entries Follow adds above keep the rows someone has scrolled to where they were.
  const top = useRef<string | null>(null);
  useLayoutEffect(() => {
    const el = list.current;
    const above = top.current ? entries.findIndex((line) => keyOf(line) === top.current) : -1;
    if (el && above > 0 && el.scrollTop > 0) el.scrollTop += above * ROW;
    top.current = entries.length ? keyOf(entries[0]) : null;
  }, [entries]);

  const firstRow = Math.max(0, Math.floor(scrollTop / ROW) - OVERSCAN);
  const lastRow = Math.min(entries.length, Math.ceil((scrollTop + height) / ROW) + OVERSCAN);
  // Model calls open on every call: the page's own start, warnings and up, would show only the failed ones.
  const pickUnit = (value: string | null) => {
    if (value === MODEL_CALLS && unit !== MODEL_CALLS) setSeverity(null);
    setUnit(value);
  };
  const pickRange = (value: string | null) => {
    const next = value ?? "60";
    if (next === CUSTOM && !from) setFrom(inputTime(new Date(Date.now() - Number(minutes === CUSTOM ? 1440 : minutes) * 60000)));
    setMinutes(next);
  };
  const waits = !!next && !readingOlder && (olderFailed || mine.empties >= EMPTY_READS);

  return (
    <>
      <PageHeader title="Logs" actions={<Refreshing on={firstRead.refreshing} />} />
      <Group mb="md" align="flex-end" wrap="wrap">
        <Select
          label="Service"
          placeholder="Every service"
          clearable
          value={unit}
          onChange={pickUnit}
          data={units.map((u) => ({ value: u, label: u === MODEL_CALLS ? "Model calls" : u }))}
          w={180}
        />
        {calls && (
          <>
            <Picked label="Person" what="person" list="people" typed="Type their email" value={person} onChange={setPerson} known={people.data?.map((u) => u.email) ?? null} unreadable={people.error} />
            <Picked label="Repo" what="repo" list="repos" typed="Type it as owner/name" value={repo} onChange={setRepo} known={repos.data?.map((r) => r.name) ?? null} unreadable={repos.error} />
          </>
        )}
        <Select label="At least" placeholder="Any severity" clearable value={severity} onChange={setSeverity} data={SEVERITIES} w={150} />
        <Select label="Time" value={minutes} onChange={pickRange} data={RANGES} w={170} />
        {minutes === CUSTOM && (
          <>
            <TextInput label="From" type="datetime-local" value={from} onChange={(e) => setFrom(e.currentTarget.value)} w={200} />
            <TextInput label="To" type="datetime-local" value={to} onChange={(e) => setTo(e.currentTarget.value)} w={200} />
          </>
        )}
        <TextInput label="Search" placeholder="Text in the entry" value={q} onChange={(e) => setQ(e.currentTarget.value)} style={{ flex: "1 1 200px" }} />
        <Switch label="Follow" checked={follow} onChange={(e) => setFollow(e.currentTarget.checked)} mb={8} />
      </Group>
      <ErrorAlert error={error} />
      {view && entries.length === 0 && !next && (
        <Empty>No log entries match. The page starts with the last hour's warnings and errors: widen the time, lower the severity, or clear the search.</Empty>
      )}
      {view && (entries.length > 0 || next) && (
        <Box
          ref={list}
          data-testid="log-list"
          onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
          style={{ height: "calc(100dvh - 280px)", minHeight: 320, overflow: "auto" }}
        >
          <Table withTableBorder stickyHeader layout="fixed" verticalSpacing={4} miw={720}>
            <Table.Thead>
              <Table.Tr>
                <Table.Th w={170}>Time</Table.Th>
                <Table.Th w={130}>Service</Table.Th>
                <Table.Th w={110}>Severity</Table.Th>
                <Table.Th>Message</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {firstRow > 0 && <Table.Tr><Table.Td colSpan={4} p={0} style={{ height: firstRow * ROW, border: 0 }} /></Table.Tr>}
              {entries.slice(firstRow, lastRow).map((line) => (
                // Each row opens its entry: with a click, or from the keyboard with Enter or Space. Its cells are its name.
                <Table.Tr
                  key={keyOf(line)}
                  role="button"
                  tabIndex={0}
                  aria-haspopup="dialog"
                  onClick={() => setOpen(line)}
                  onKeyDown={pressKeys(() => setOpen(line))}
                  style={{ cursor: "pointer", height: ROW }}
                >
                  <Table.Td><Text size="xs" ff="monospace" truncate="end">{line.time?.replace("T", " ").slice(0, 19)}</Text></Table.Td>
                  <Table.Td><Text size="xs" ff="monospace" truncate="end">{line.service}</Text></Table.Td>
                  <Table.Td><Badge size="xs" variant="light" color={COLORS[line.severity] ?? "gray"}>{line.severity}</Badge></Table.Td>
                  <Table.Td><Text size="xs" ff="monospace" truncate="end" title={line.message}><Said raw={line.message} inline /></Text></Table.Td>
                </Table.Tr>
              ))}
              {lastRow < entries.length && <Table.Tr><Table.Td colSpan={4} p={0} style={{ height: (entries.length - lastRow) * ROW, border: 0 }} /></Table.Tr>}
            </Table.Tbody>
          </Table>
          <Group justify="center" py="sm">
            {readingOlder && <Text size="sm" c="dimmed">Reading older entries</Text>}
            {waits && (
              <Button
                variant="default"
                size="xs"
                onClick={() => {
                  // A failed page is read again; after empty pages, the next one is read, from Cloud Logging and
                  // never from an answer the page kept for the same token.
                  if (olderFailed && from_ && mine.asking) void readNow(api.logs({ ...from_, page: mine.asking }));
                  else if (from_ && next) {
                    void readNow(api.logs({ ...from_, page: next }));
                    setOlder({ ...mine, asking: next, empties: 0 });
                  }
                }}
              >
                Read older entries
              </Button>
            )}
            {!next && entries.length > 0 && (
              <Text size="sm" c="dimmed">No older entries in this time range. Cloud Logging keeps this project's logs for 30 days unless its retention was changed.</Text>
            )}
          </Group>
        </Box>
      )}
      <Modal opened={open !== null} onClose={() => setOpen(null)} title="Log entry" size="xl">
        <ScrollArea.Autosize mah="70vh">
          <CodeBlock language={JSON_CODE} text={JSON.stringify(open?.entry, null, 2)} />
        </ScrollArea.Autosize>
      </Modal>
    </>
  );
}

// A filter picked from a service's list. When the list cannot be read, the field says why and takes a typed name.
function Picked(props: {
  label: string;
  // One of what the list holds, the list itself, and what to type when it cannot be read.
  what: string;
  list: string;
  typed: string;
  value: string | null;
  onChange: (value: string | null) => void;
  known: string[] | null;
  unreadable: unknown;
}) {
  if (props.unreadable) {
    return (
      <TextInput
        label={props.label}
        placeholder={props.typed}
        description={`The list of ${props.list} could not be read.`}
        value={props.value ?? ""}
        onChange={(e) => props.onChange(e.currentTarget.value.trim() || null)}
        w={220}
      />
    );
  }
  return (
    <Select
      label={props.label}
      placeholder={props.known === null ? "Loading…" : `Every ${props.what}`}
      searchable
      clearable
      value={props.value}
      onChange={props.onChange}
      data={props.known ?? []}
      nothingFoundMessage={`No ${props.what} by that name`}
      w={220}
    />
  );
}
