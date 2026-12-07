import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Badge, Box, Button, Code, Group, Modal, ScrollArea, Select, Switch, Table, Text, TextInput } from "@mantine/core";
import { api, type LogEntry } from "../../api";
import { Empty, ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { Said } from "../../components/Said";
import { errorText } from "../../components/ReadFailed";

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
const COLORS: Record<string, string> = { WARNING: "yellow", ERROR: "red", CRITICAL: "red", ALERT: "red", EMERGENCY: "red", INFO: "blue" };
const FOLLOW_MS = 5000;
// Each entry is one line of this height, so the page draws only the rows on screen, however many are loaded.
const ROW = 30;
// Rows drawn above and below the screen, so a quick scroll shows no gap.
const OVERSCAN = 15;
// The list's height before it is measured.
const VIEW = 600;
// Older reads in a row that find nothing before the page waits for a press: each read is up to five of Google's
// 60 requests a minute.
const EMPTY_READS = 3;

type Shown = { entries: LogEntry[]; next: string | null; start: string; end: string | null };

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
  const [units, setUnits] = useState<string[]>([]);
  const [shown, setShown] = useState<Shown | null>(null);
  const [open, setOpen] = useState<LogEntry | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [readingOlder, setReadingOlder] = useState(false);
  const [olderFailed, setOlderFailed] = useState(false);
  const [empties, setEmpties] = useState(0);
  const [scrollTop, setScrollTop] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const latest = useRef<Shown | null>(null);
  latest.current = shown;
  // Each change of filters starts a new read; an answer to an earlier one is dropped.
  const generation = useRef(0);
  const reading = useRef(false);

  const filters = useMemo(() => {
    const base = { unit: unit ?? undefined, severity: severity ?? undefined, q: q.trim() || undefined };
    if (minutes !== CUSTOM) return { ...base, minutes: Number(minutes) };
    const start = isoOf(from);
    return start ? { ...base, start, end: isoOf(to) } : null;
  }, [unit, severity, minutes, from, to, q]);

  const first = useCallback(async () => {
    if (!filters) return;
    const mine = ++generation.current;
    try {
      const found = await api.logs(filters);
      if (mine !== generation.current) return;
      setShown({ entries: found.entries, next: found.next, start: found.start, end: found.end });
      setUnits(found.units);
      setError(null);
      setEmpties(0);
      setOlderFailed(false);
      list.current?.scrollTo?.({ top: 0 });
      setScrollTop(0);
    } catch (err) {
      if (mine === generation.current) setError(errorText(err));
    }
  }, [filters]);

  // Follow reads only the newest page, from the start the first read used, and keeps the older entries loaded.
  const newest = useCallback(async () => {
    const now = latest.current;
    if (!filters || !now) return;
    const mine = generation.current;
    try {
      const found = await api.logs({ ...filters, minutes: undefined, start: now.start, end: now.end ?? undefined });
      if (mine !== generation.current) return;
      setShown((was) => was && { ...was, entries: merged(found.entries, was.entries) });
      setError(null);
    } catch (err) {
      if (mine === generation.current) setError(errorText(err));
    }
  }, [filters]);

  // The next older page, with the filter and start its token came from.
  const older = useCallback(async () => {
    const now = latest.current;
    if (!filters || !now?.next || reading.current) return;
    reading.current = true;
    setReadingOlder(true);
    const mine = generation.current;
    try {
      const found = await api.logs({ ...filters, minutes: undefined, start: now.start, end: now.end ?? undefined, page: now.next });
      if (mine !== generation.current) return;
      setShown((was) => was && { ...was, entries: merged(was.entries, found.entries), next: found.next });
      setEmpties((n) => (found.entries.length ? 0 : n + 1));
      setOlderFailed(false);
      setError(null);
    } catch (err) {
      if (mine === generation.current) {
        setError(errorText(err));
        setOlderFailed(true);
      }
    } finally {
      reading.current = false;
      setReadingOlder(false);
    }
  }, [filters]);

  useEffect(() => {
    const wait = setTimeout(() => void first(), 300);
    return () => clearTimeout(wait);
  }, [first]);

  useEffect(() => {
    if (!follow) return;
    const timer = setInterval(() => void newest(), FOLLOW_MS);
    return () => clearInterval(timer);
  }, [follow, newest]);

  const entries = shown?.entries ?? [];
  const height = list.current?.clientHeight || VIEW;

  // Reads the next older page when the end of the list is on screen.
  useEffect(() => {
    const atEnd = scrollTop + height >= (entries.length - OVERSCAN) * ROW;
    if (shown?.next && atEnd && !readingOlder && !olderFailed && empties < EMPTY_READS) void older();
  }, [shown, scrollTop, height, entries.length, readingOlder, olderFailed, empties, older]);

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
  const pickRange = (value: string | null) => {
    const next = value ?? "60";
    if (next === CUSTOM && !from) setFrom(inputTime(new Date(Date.now() - Number(minutes === CUSTOM ? 1440 : minutes) * 60000)));
    setMinutes(next);
  };
  const waits = !!shown?.next && !readingOlder && (olderFailed || empties >= EMPTY_READS);

  return (
    <>
      <PageHeader title="Logs" />
      <Group mb="md" align="flex-end" wrap="wrap">
        <Select label="Service" placeholder="Every service" clearable value={unit} onChange={setUnit} data={units} w={180} />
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
      {shown && entries.length === 0 && !shown.next && (
        <Empty>No log entries match. The page starts with the last hour's warnings and errors: widen the time, lower the severity, or clear the search.</Empty>
      )}
      {shown && (entries.length > 0 || shown.next) && (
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
                <Table.Tr key={keyOf(line)} onClick={() => setOpen(line)} style={{ cursor: "pointer", height: ROW }}>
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
            {waits && <Button variant="default" size="xs" onClick={() => { setEmpties(0); setOlderFailed(false); }}>Read older entries</Button>}
            {!shown.next && entries.length > 0 && (
              <Text size="sm" c="dimmed">No older entries in this time range. Cloud Logging keeps this project's logs for 30 days unless its retention was changed.</Text>
            )}
          </Group>
        </Box>
      )}
      <Modal opened={open !== null} onClose={() => setOpen(null)} title="Log entry" size="xl">
        <ScrollArea.Autosize mah="70vh">
          <Code block>{JSON.stringify(open?.entry, null, 2)}</Code>
        </ScrollArea.Autosize>
      </Modal>
    </>
  );
}
