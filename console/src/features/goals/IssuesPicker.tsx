import { useEffect, useMemo, useRef, useState } from "react";
import { Alert, Anchor, Badge, Button, Checkbox, Group, Loader, Modal, MultiSelect, Stack, Table, Text, Tooltip, type ComboboxItem } from "@mantine/core";
import { IconPlus } from "@tabler/icons-react";
import { api, issueUrl, type IssueProgress, type IssueSource, type SizingRecord } from "../../api";
import { ErrorAlert } from "../../components/ui";
import { errorText } from "../../components/ReadFailed";
import { FixIssue, fixable, withSizing } from "./FixIssue";
import { SizingDoubts, gapText } from "./sizing";
import { close, index, keyOf, keysIn, linksIn, match } from "./findIssues";
import { PAUSE_MS, finder, readKeys, useDescriptions, useOpenIssues, type FoundIssue, type FoundKey } from "./issueFinder";
import { holderLabel, holderName, isSystemHolder } from "./holder";
import { useData } from "../../data";

const PAGE = 50;
// How many issues the field suggests at once. The table has the rest.
const SUGGESTED = 20;

function ageText(seconds: number): string {
  const minutes = Math.max(1, Math.round(seconds / 60));
  return minutes < 120 ? `${minutes} minute${minutes === 1 ? "" : "s"} ago` : `${Math.round(minutes / 60)} hours ago`;
}

// What the goal's sizing marks on one of its issues in the list, and Fix with AI for it.
// It stays mounted once fixed, to say what the fix added.
function MarkedRow(props: { goalId: string; issue: IssueProgress; onFixed: (sizing: SizingRecord | null) => void }) {
  const gap = fixable(props.issue) ? gapText(props.issue.missing) : null;
  return (
    <Stack gap={2} data-testid={`picker-marks-${props.issue.ref}`}>
      {gap && <Text size="xs" c="yellow.8">{gap}</Text>}
      <SizingDoubts issue={props.issue} />
      <FixIssue goalId={props.goalId} issue={props.issue} onAccepted={props.onFixed} />
    </Stack>
  );
}

// Open issues to add to a goal, found by key, link or text: the field suggests them as they are typed, and each one
// picked is a chip in it. It lists only what the person asks for: a tracker holds thousands of issues that have
// nothing to do with the goal. With nothing typed, the table holds the goal's own issues, what is picked and what
// the goal's label takes; with text typed, what matches it. An issue a goal already holds can't be picked. The list is read once
// and kept, so typing asks the service for nothing but a search of descriptions, once it pauses.
export function IssuesPicker(props: {
  opened: boolean;
  onClose: () => void;
  // The repos to browse: the goal's, or every registered repo when empty.
  repos: string[];
  // Refs already chosen, shown checked.
  chosen?: string[];
  // The goal the picker adds to, so its own issues read as held by it.
  goalId?: string;
  // Refs the goal's label already takes: shown checked and locked, since unchecking could not leave them out.
  viaLabel?: string[];
  action: string;
  onPick: (refs: string[]) => Promise<void> | void;
  // Which issues to browse: the goal's tracker and what it told it. The default tracker's when left out.
  source?: IssueSource;
}) {
  // The repos the picker looks in: the ones given, or every registered one.
  const registered = useData(props.opened && !props.repos.length ? api.repos() : null);
  const registeredNames = useMemo(() => registered.data?.map((x) => x.name), [registered.data]);
  const reposKey = props.repos.join(",");
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const available = useMemo(() => (props.repos.length ? props.repos : registeredNames ?? []), [reposKey, registeredNames]);
  const [text, setText] = useState("");
  // Issues read by key, which the kept list may not have yet, and why a typed or pasted key gave none.
  const [byKey, setByKey] = useState<Record<string, FoundIssue>>({});
  const [looked, setLooked] = useState<{ text: string; found: FoundKey[] } | null>(null);
  const [refused, setRefused] = useState<string[]>([]);
  const [adding, setAdding] = useState(false);
  const [page, setPage] = useState(0);
  const [picked, setPicked] = useState<Set<string>>(new Set(props.chosen ?? []));
  const [busy, setBusy] = useState(false);
  const [failedAction, setError] = useState<string | null>(null);
  const error = failedAction ?? registered.error;
  // The goal's own issues as the planner sized them, by ref: a row it marks offers Fix with AI.
  // The marks only add to the list: when they cannot be read, the picker works as before without them.
  const sizedRead = useData(props.opened && props.goalId ? api.goalIssuesChecked(props.goalId) : null).data;
  const [fixed, setFixed] = useState<Record<string, IssueProgress>>({});
  useEffect(() => setFixed({}), [sizedRead]);
  const sized = useMemo<Record<string, IssueProgress>>(
    () => ({ ...Object.fromEntries((sizedRead?.issues ?? []).map((i) => [i.ref, i])), ...fixed }),
    [sizedRead, fixed],
  );

  // The picker starts again each time it opens, and only then. A goal's page rebuilds its lists on each refresh,
  // and starting again on those would wipe what the person typed and picked every few seconds.
  useEffect(() => {
    if (!props.opened) return;
    setPicked(new Set(props.chosen ?? []));
    setText("");
    setRefused([]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.opened]);

  // Set while the field is being left: Mantine then clears its text, which would change the table's rows
  // under a click on one of them.
  const leaving = useRef(false);
  const { list, failed, again } = useOpenIssues(props.opened, available, props.source);
  const typed = text.trim();
  const keys = useMemo(() => keysIn(typed), [typed]);
  const links = useMemo(() => linksIn(typed), [typed]);
  // A key is in no description worth searching for.
  const described = useDescriptions(props.opened, keys.length ? "" : typed, available, props.source);

  // One full key the list does not have, such as a new issue's, is read by itself once the typing pauses.
  const indexed = useMemo(() => {
    const all = new Map((list?.issues ?? []).map((i) => [i.ref, i]));
    Object.values(byKey).forEach((i) => all.set(i.ref, i));
    return index([...all.values()]);
  }, [list, byKey]);
  // One key typed with punctuation around it, such as "VL-12:", is looked for as the key alone.
  const asked = keys.length === 1 ? keys[0] : typed;
  // A link is asked of the service as the link, which tells it the site: a key on another site is another issue.
  const link = keys.length === 1 ? links[asked] : undefined;
  const sent = link?.link ?? asked;
  const matched = useMemo(() => {
    const found = match(indexed, asked);
    if (!link) return found;
    // The list shows a link's issue only when it is of the link's own site, and never for a pull request. The
    // service's own answer to the link settles it too.
    const confirmed = looked?.text === sent ? looked.found.filter((f) => f.issue && !f.why).map((f) => f.issue!.ref) : [];
    const site = (ref: string) => (link.github ? ref.startsWith("github:") : new URL(issueUrl(ref) ?? "http://none").hostname.toLowerCase() === link.host);
    return link.pull ? [] : found.filter((i) => confirmed.includes(i.ref) || site(i.ref));
  }, [indexed, asked, link, looked, sent]);
  const full = keys.length === 1 && (!/^\d+$/.test(asked) || !matched.length);
  const listed = full && matched.some((i) => keyOf(i.ref).toLowerCase() === asked.toLowerCase() || String(i.number) === asked.replace(/^#/, ""));
  // Set while a single pasted key or link is in the field: it is picked without the pause.
  const pasted = useRef(false);
  const lookUp = props.opened && available.length > 0 && (list !== null || failed !== "") && full && !listed && looked?.text !== sent;
  useEffect(() => {
    if (!lookUp) return;
    let stale = false;
    const pause = setTimeout(() => {
      finder.find([sent], available, props.source).then(
        ({ found }) => !stale && keep(found, sent),
        (err) => !stale && setLooked({ text: sent, found: [{ key: asked, issue: null, why: errorText(err) }] }),
      );
    }, pasted.current ? 0 : PAUSE_MS);
    return () => {
      stale = true;
      clearTimeout(pause);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lookUp, sent]);

  function keep(found: FoundKey[], asked?: string) {
    const usable = found.filter((f) => f.issue && !f.why).map((f) => f.issue!);
    setByKey((now) => ({ ...now, ...Object.fromEntries(usable.map((i) => [i.ref, i])) }));
    if (asked !== undefined) setLooked({ text: asked, found });
  }

  const labeled = useMemo(() => new Set(props.viaLabel ?? []), [props.viaLabel]);
  const { rows, near } = useMemo(() => {
    if (!typed) {
      // Nothing asked for: only what the goal has, what is picked and what the label takes, as far as known.
      const known = new Map([...indexed.map((x) => x.issue), ...Object.values(byKey)].map((i) => [i.ref, i]));
      const held = props.goalId ? [...known.values()].filter((i) => i.held_by === props.goalId).map((i) => i.ref) : [];
      const refs = [...new Set([...held, ...labeled, ...picked])];
      return { rows: refs.flatMap((ref) => (known.has(ref) ? [known.get(ref)!] : [])), near: false };
    }
    const seen = new Set(matched.map((i) => i.ref));
    const found = [...matched, ...described.issues.filter((i) => !seen.has(i.ref))];
    if (found.length || described.searching) return { rows: found, near: false };
    return { rows: close(indexed, typed), near: true };
  }, [matched, described.issues, described.searching, indexed, byKey, typed, labeled, picked, props.goalId]);
  const total = rows.length;
  useEffect(() => setPage(0), [text]);

  const shown = useMemo(() => rows.slice(page * PAGE, page * PAGE + PAGE), [rows, page]);
  const free = (row: FoundIssue) => !row.held_by || row.held_by === props.goalId;
  const pickable = shown.filter((row) => free(row) && !labeled.has(row.ref));
  const allOnPage = pickable.length > 0 && pickable.every((r) => picked.has(r.ref));

  // Set when a pick clears the text: a late search change that repeats the cleared text is dropped.
  const cleared = useRef<string | null>(null);
  // Picks issues, and clears the text when it named them: every key in it is one of them. Text that named
  // something else, such as a title word, stays.
  function take(issues: { ref: string; number: number }[]) {
    issues.forEach((i) => toggle(i.ref, true));
    setText((now) => {
      const named = keysIn(now.trim());
      const all = named.length > 0 && named.every((k) => issues.some((i) => keyOf(i.ref).toLowerCase() === k.toLowerCase() || String(i.number) === k.replace(/^#/, "")));
      if (all) cleared.current = now;
      return all ? "" : now;
    });
  }
  // Issues the person unchecked by hand: the picker does not pick these again by itself.
  const byHand = useRef(new Set<string>());
  // The last issue the picker picked by itself, the text that named it and when, so typing on can take it back.
  const auto = useRef<{ ref: string; text: string; at: number } | null>(null);
  function release(ref: string) {
    byHand.current.add(ref);
    toggle(ref, false);
  }
  function check(row: FoundIssue, on: boolean) {
    if (on) take([row]);
    else release(row.ref);
  }

  // The one open issue a full key or link names. A bare number, part of a key and a title word name none.
  const exact = useMemo(() => {
    const name = asked.replace(/^(?:jira|github):/i, "").toLowerCase();
    if (keys.length !== 1 || /^#?\d+$/.test(name)) return undefined;
    const hits = matched.filter((i) => keyOf(i.ref).toLowerCase() === name);
    return hits.length === 1 ? hits[0] : undefined;
  }, [keys, asked, matched]);
  const exactRef = exact?.ref;
  const exactFree = exact ? free(exact) : false;
  // A key passes through shorter keys that may be issues, so a typed key is picked once the typing pauses. A
  // pasted one is whole, and is picked at once.
  useEffect(() => {
    if (!props.opened || !exactRef || !exactFree || picked.has(exactRef) || labeled.has(exactRef) || byHand.current.has(exactRef)) return;
    const whole = pasted.current;
    const pick = setTimeout(() => {
      auto.current = whole ? null : { ref: exactRef, text, at: Date.now() };
      pasted.current = false;
      take([exact!]);
    }, whole ? 0 : PAUSE_MS);
    return () => clearTimeout(pick);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [exactRef, exactFree, text, picked, labeled, props.opened]);

  function toggle(ref: string, on: boolean) {
    setPicked((now) => {
      const next = new Set(now);
      if (on) next.add(ref);
      else next.delete(ref);
      return next;
    });
  }

  // The goal's own issues stay out of the field: only what is picked now is a chip in it.
  const chips = [...picked].filter((ref) => !labeled.has(ref) && !(props.goalId && props.chosen?.includes(ref)));
  const option = (row: FoundIssue): ComboboxItem => ({ value: row.ref, label: keyOf(row.ref), disabled: !free(row) });
  const suggestedRows = rows.filter((r) => !picked.has(r.ref) && !labeled.has(r.ref)).slice(0, SUGGESTED);
  const byRef = new Map([...indexed.map((x) => x.issue), ...described.issues].map((i) => [i.ref, i]));
  const choices = new Map([...suggestedRows.map(option), ...chips.map((ref) => ({ value: ref, label: keyOf(ref) }))].map((o) => [o.value, o]));

  function choose(refs: string[]) {
    const gone = chips.filter((ref) => !refs.includes(ref));
    const added = refs.filter((ref) => !picked.has(ref));
    // What the search found stays known once the text is cleared, so its chip and row stay too.
    setByKey((now) => ({ ...now, ...Object.fromEntries(added.flatMap((ref) => (byRef.has(ref) ? [[ref, byRef.get(ref)!]] : []))) }));
    gone.forEach(release);
    added.forEach((ref) => toggle(ref, true));
    // A suggestion chosen is what the text asked for, even when it was picked already.
    if (added.length || (!gone.length && refs.length)) {
      cleared.current = text;
      setText("");
    }
  }

  async function addKeys(pasted: string[], pastedLinks: Record<string, { link: string }>) {
    setAdding(true);
    setRefused([]);
    try {
      const { found, taken, why } = await readKeys(pasted, available, props.source, props.goalId, pastedLinks);
      keep(found);
      take(taken.filter(({ issue }) => !labeled.has(issue.ref)).map(({ issue }) => issue));
      setRefused(why);
    } finally {
      setAdding(false);
    }
  }

  const lookedWhy = looked?.text === sent ? looked.found.map((f) => f.why).filter(Boolean) : [];
  const loading = !list && !failed && available.length > 0;
  const busyFinding = loading || adding || described.searching || lookUp;

  async function pick() {
    setBusy(true);
    try {
      await props.onPick([...picked]);
      props.onClose();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal opened={props.opened} onClose={props.onClose} title="Pick issues" size="xl">
      <Stack gap="sm">
        <ErrorAlert error={error} />
        <MultiSelect
          label="Find issues by key, link or text"
          data={[...choices.values()]}
          // What matches is worked out above, best first.
          filter={() => suggestedRows.length && near ? [{ group: "Close matches", items: suggestedRows.map(option) }] : suggestedRows.map(option)}
          value={chips}
          onChange={choose}
          searchable
          searchValue={text}
          onFocus={() => {
            leaving.current = false;
          }}
          onBlur={() => {
            leaving.current = true;
          }}
          onSearchChange={(value) => {
            // A change that brings back the text a pick cleared is dropped.
            if (cleared.current !== null && value === cleared.current) {
              leaving.current = false;
              return;
            }
            cleared.current = null;
            // Typing on soon after an automatic pick: the key was not finished. Take the pick back.
            const before = auto.current;
            auto.current = null;
            if (before && value && !leaving.current && Date.now() - before.at < PAUSE_MS) {
              toggle(before.ref, false);
              setText(before.text + value);
              return;
            }
            if (!leaving.current) setText(value);
            leaving.current = false;
          }}
          onKeyDown={(e) => {
            if (e.key !== "Enter") {
              cleared.current = null;
              pasted.current = false;
            }
          }}
          onPaste={(e) => {
            cleared.current = null;
            const clip = e.clipboardData.getData("text");
            const found = keysIn(clip);
            pasted.current = found.length === 1;
            if (found.length < 2) return;
            e.preventDefault();
            void addKeys(found, linksIn(clip));
          }}
          renderOption={({ option: { value } }) => {
            const row = byRef.get(value);
            if (!row) return keyOf(value);
            return (
              <Stack gap={0}>
                <Text size="sm" style={{ overflowWrap: "anywhere" }}>{row.title}</Text>
                <Text size="xs" c="dimmed">{[keyOf(row.ref), row.status, free(row) ? "" : `in ${holderName(row.held_by ?? "")}`].filter(Boolean).join(" · ")}</Text>
              </Stack>
            );
          }}
          maxDropdownHeight={320}
          // With nothing typed there is nothing to match, so no empty box covers the table.
          nothingFoundMessage={busyFinding ? "Searching…" : typed ? "No open issue matches." : undefined}
          rightSection={busyFinding ? <Loader size="xs" aria-label="Searching" /> : undefined}
        />
        {failed && (
          <Alert color="yellow" title="The issues could not be read">
            <Stack gap="xs" align="flex-start">
              <Text size="sm">{failed}</Text>
              {list && <Text size="sm">{`These were read ${ageText(list.age_seconds)}.`}</Text>}
              <Button size="xs" variant="default" onClick={again}>Try again</Button>
            </Stack>
          </Alert>
        )}
        <div role="status">
          {described.failed && <Text size="sm" c="dimmed">{`Descriptions were not searched: ${described.failed}`}</Text>}
          {described.more && <Text size="sm" c="dimmed">More descriptions match. Type another word to find them.</Text>}
          {[...refused, ...lookedWhy].map((why) => <Text key={why} size="sm">{why}</Text>)}
          {near && rows.length > 0 && <Text size="sm" fw={500}>Close matches</Text>}
        </div>
        {shown.length > 0 && (
        <Table.ScrollContainer minWidth={520}>
        <Table striped highlightOnHover>
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={36}>
                <Checkbox
                  aria-label="Select every issue on this page"
                  checked={allOnPage}
                  onChange={(e) => (e.currentTarget.checked ? take(pickable) : pickable.forEach((r) => release(r.ref)))}
                />
              </Table.Th>
              <Table.Th>Issue</Table.Th>
              <Table.Th>Labels</Table.Th>
              <Table.Th>Already in goal</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {shown.map((row) => (
              <Table.Tr key={row.ref} opacity={free(row) ? 1 : 0.55}>
                <Table.Td>
                  {labeled.has(row.ref) && free(row) ? (
                    <Tooltip label="This issue is in the goal because it has the goal's label. To leave it out, clear the label and pick issues by hand." multiline w={280}>
                      <Checkbox aria-label={`${row.ref} is in the goal by its label`} checked disabled readOnly />
                    </Tooltip>
                  ) : (
                    <Checkbox aria-label={`Pick ${row.ref}`} disabled={!free(row)} checked={picked.has(row.ref)} onChange={(e) => check(row, e.currentTarget.checked)} />
                  )}
                </Table.Td>
                <Table.Td>
                  <Group gap="xs">
                    <Text size="sm">{row.title}</Text>
                    {labeled.has(row.ref) && free(row) && <Badge size="xs" color="gray" variant="light" tt="none">via label</Badge>}
                  </Group>
                  <Anchor href={issueUrl(row.ref) ?? undefined} target="_blank" size="xs" ff="monospace">{row.ref.replace(/^github:/, "")}</Anchor>
                  {props.goalId && sized[row.ref] && (
                    <MarkedRow
                      goalId={props.goalId}
                      issue={sized[row.ref]}
                      onFixed={(sizing) => sizing && setFixed((all) => ({ ...all, [row.ref]: withSizing(sized[row.ref], sizing) }))}
                    />
                  )}
                </Table.Td>
                <Table.Td>
                  <Group gap={4}>{row.labels.map((l) => <Badge key={l} size="xs" variant="outline" tt="none">{l}</Badge>)}</Group>
                </Table.Td>
                <Table.Td><Text size="xs" ff={isSystemHolder(row.held_by) ? undefined : "monospace"} c="dimmed">{row.held_by && row.held_by !== props.goalId ? holderLabel(row.held_by) : ""}</Text></Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
        </Table.ScrollContainer>
        )}
        {total === 0 && typed && !busyFinding && !failed && <Text size="sm" c="dimmed">No open issue matches.</Text>}
        <Group justify="space-between">
          {total > PAGE ? (
            <Group gap="xs">
              <Button size="xs" variant="default" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</Button>
              <Text size="xs" c="dimmed">{`${page * PAGE + 1}–${Math.min(total, (page + 1) * PAGE)} of ${total}`}</Text>
              <Button size="xs" variant="default" disabled={(page + 1) * PAGE >= total} onClick={() => setPage(page + 1)}>Next</Button>
            </Group>
          ) : <span />}
          <Group gap="xs">
            <Text size="sm" c="dimmed">{picked.size} selected</Text>
            <Button leftSection={<IconPlus size={16} />} disabled={!picked.size} loading={busy} onClick={pick}>{props.action}</Button>
          </Group>
        </Group>
      </Stack>
    </Modal>
  );
}
