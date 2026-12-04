import { useEffect, useMemo, useRef, useState } from "react";
import { Alert, Anchor, Autocomplete, Badge, Button, Checkbox, Group, Loader, Modal, MultiSelect, Select, Stack, Table, Text, Tooltip, type ComboboxItem } from "@mantine/core";
import { LabelOption, useLabelSuggestions } from "./LabelField";
import { IconPlus } from "@tabler/icons-react";
import { api, issueUrl, type IssueProgress, type IssueSource, type SizingRecord } from "../../api";
import { ErrorAlert } from "../../components/ui";
import { errorText } from "../../components/ReadFailed";
import { FixIssue, fixable, withSizing } from "./FixIssue";
import { SizingDoubts, gapText } from "./sizing";
import { close, index, keyOf, keysIn, match } from "./findIssues";
import { PAUSE_MS, finder, useDescriptions, useOpenIssues, type FoundIssue, type FoundKey } from "./issueFinder";
import { holderLabel, holderName, isSystemHolder } from "./holder";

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

// Open issues to add to a goal, found by key or text: the field suggests them as they are typed, and each one
// picked is a chip in it. The table shows the same issues, to check one at a time or a page at a time. An issue
// a goal already holds can't be picked. The list is read once and kept, so typing asks the service for nothing
// but a search of descriptions, once it pauses.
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
  const [available, setAvailable] = useState<string[]>([]);
  const [repo, setRepo] = useState<string>("all");
  const [label, setLabel] = useState("");
  const [text, setText] = useState("");
  // Issues read by key, which the kept list may not have yet, and why a typed or pasted key gave none.
  const [byKey, setByKey] = useState<Record<string, FoundIssue>>({});
  const [looked, setLooked] = useState<{ text: string; found: FoundKey[] } | null>(null);
  const [refused, setRefused] = useState<string[]>([]);
  const [adding, setAdding] = useState(false);
  const [page, setPage] = useState(0);
  const [picked, setPicked] = useState<Set<string>>(new Set(props.chosen ?? []));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The goal's own issues as the planner sized them, by ref: a row it marks offers Fix with AI.
  const [sized, setSized] = useState<Record<string, IssueProgress>>({});

  useEffect(() => {
    if (!props.opened || !props.goalId) return;
    let stale = false;
    // The marks only add to the list: when they cannot be read, the picker works as before without them.
    api.goalIssues(props.goalId).then(
      (found) => !stale && setSized(Object.fromEntries(found.map((i) => [i.ref, i]))),
      () => !stale && setSized({}),
    );
    return () => {
      stale = true;
    };
  }, [props.opened, props.goalId]);

  useEffect(() => {
    if (!props.opened) return;
    setPicked(new Set(props.chosen ?? []));
    setText("");
    setRefused([]);
    if (props.repos.length) setAvailable(props.repos);
    else api.repos().then((r) => setAvailable(r.map((x) => x.name)), (err) => setError(errorText(err)));
  }, [props.opened, props.repos, props.chosen]);

  // Set while the field is being left: Mantine then clears its text, which would change the table's rows
  // under a click on one of them.
  const leaving = useRef(false);
  const { list, failed, again } = useOpenIssues(props.opened, available, props.source);
  const typed = text.trim();
  const keys = useMemo(() => keysIn(typed), [typed]);
  // A key is in no description worth searching for.
  const described = useDescriptions(props.opened, keys.length ? "" : typed, available, props.source);

  // One full key the list does not have, such as a new issue's, is read by itself once the typing pauses.
  const indexed = useMemo(() => {
    const all = new Map((list?.issues ?? []).map((i) => [i.ref, i]));
    Object.values(byKey).forEach((i) => all.set(i.ref, i));
    return index([...all.values()]);
  }, [list, byKey]);
  const matched = useMemo(() => match(indexed, text), [indexed, text]);
  const full = keys.length === 1 && (!/^\d+$/.test(typed) || !matched.length);
  const listed = full && matched.some((i) => keyOf(i.ref).toLowerCase() === typed.toLowerCase() || String(i.number) === typed.replace(/^#/, ""));
  const lookUp = props.opened && available.length > 0 && (list !== null || failed !== "") && full && !listed && looked?.text !== typed;
  useEffect(() => {
    if (!lookUp) return;
    let stale = false;
    const pause = setTimeout(() => {
      finder.find([typed], available, props.source).then(
        ({ found }) => !stale && keep(found, typed),
        (err) => !stale && setLooked({ text: typed, found: [{ key: typed, issue: null, why: errorText(err) }] }),
      );
    }, PAUSE_MS);
    return () => {
      stale = true;
      clearTimeout(pause);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lookUp, typed]);

  function keep(found: FoundKey[], asked?: string) {
    const usable = found.filter((f) => f.issue && !f.why).map((f) => f.issue!);
    setByKey((now) => ({ ...now, ...Object.fromEntries(usable.map((i) => [i.ref, i])) }));
    if (asked !== undefined) setLooked({ text: asked, found });
  }

  const inFilters = (row: FoundIssue) =>
    // An issue whose repo is known only from its description is never filtered out by repo.
    (repo === "all" || !row.repo || row.repo.toLowerCase() === repo.toLowerCase()) &&
    (!label.trim() || row.labels.includes(label.trim()));
  const { rows, near } = useMemo(() => {
    const seen = new Set(matched.map((i) => i.ref));
    const found = [...matched, ...described.issues.filter((i) => !seen.has(i.ref))].filter(inFilters);
    if (found.length || !typed || described.searching) return { rows: found, near: false };
    return { rows: close(indexed, typed).filter(inFilters), near: true };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [matched, described.issues, described.searching, indexed, typed, repo, label]);
  const total = rows.length;
  useEffect(() => setPage(0), [text, repo, label]);

  const shown = useMemo(() => rows.slice(page * PAGE, page * PAGE + PAGE), [rows, page]);
  const labeled = useMemo(() => new Set(props.viaLabel ?? []), [props.viaLabel]);
  const free = (row: FoundIssue) => !row.held_by || row.held_by === props.goalId;
  const pickable = shown.filter((row) => free(row) && !labeled.has(row.ref));
  // The picker's Label filter suggests the labels of the repo it shows, as the goal's Label field does.
  const filterRepos = useMemo(() => (repo === "all" ? available : [repo]), [repo, available]);
  // From the tracker it browses, and only once it is open: the picker sits closed on every goal form.
  const suggested = useLabelSuggestions(filterRepos, props.opened ? props.source : null);
  const allOnPage = pickable.length > 0 && pickable.every((r) => picked.has(r.ref));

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
    gone.forEach((ref) => toggle(ref, false));
    added.forEach((ref) => toggle(ref, true));
    if (added.length) setText("");
  }

  async function addKeys(pasted: string[]) {
    setAdding(true);
    setRefused([]);
    try {
      const { found } = await finder.find(pasted, available, props.source);
      keep(found);
      const why: string[] = [];
      for (const { key, issue, why: reason } of found) {
        if (!issue || reason) why.push(reason || `${key} was not found`);
        else if (!free(issue)) why.push(`${key} is already in ${holderName(issue.held_by ?? "")}`);
        else if (!labeled.has(issue.ref)) toggle(issue.ref, true);
      }
      setRefused(why);
    } catch (err) {
      setRefused([`${pasted.join(", ")} could not be read: ${errorText(err)}. Paste them again.`]);
    } finally {
      setAdding(false);
    }
  }

  const lookedWhy = looked?.text === typed ? looked.found.map((f) => f.why).filter(Boolean) : [];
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
        <Group grow align="flex-end">
          <Select label="Repo" value={repo} onChange={(v) => setRepo(v ?? "all")} data={[{ value: "all", label: "Every repo" }, ...available.map((r) => ({ value: r, label: r }))]} />
          <Autocomplete
            label="Label"
            placeholder="Any label"
            value={label}
            onChange={setLabel}
            data={suggested.options.map((o) => o.label)}
            maxDropdownHeight={280}
            renderOption={({ option }) => {
              const row = suggested.byName.get(option.value);
              return row ? <LabelOption row={row} /> : option.value;
            }}
          />
        </Group>
        <MultiSelect
          label="Find issues by key or text"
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
            if (!leaving.current) setText(value);
            leaving.current = false;
          }}
          onPaste={(e) => {
            const pasted = keysIn(e.clipboardData.getData("text"));
            if (pasted.length < 2) return;
            e.preventDefault();
            void addKeys(pasted);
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
          nothingFoundMessage={busyFinding ? "Searching…" : "No open issue matches."}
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
        <Table.ScrollContainer minWidth={520}>
        <Table striped highlightOnHover>
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={36}>
                <Checkbox
                  aria-label="Select every issue on this page"
                  checked={allOnPage}
                  onChange={(e) => pickable.forEach((r) => toggle(r.ref, e.currentTarget.checked))}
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
                    <Checkbox aria-label={`Pick ${row.ref}`} disabled={!free(row)} checked={picked.has(row.ref)} onChange={(e) => toggle(row.ref, e.currentTarget.checked)} />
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
                      onFixed={(sizing) => sizing && setSized((all) => ({ ...all, [row.ref]: withSizing(all[row.ref], sizing) }))}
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
        {total === 0 && !busyFinding && !failed && <Text size="sm" c="dimmed">No open issue matches. Change the repo, label or search text.</Text>}
        <Group justify="space-between">
          <Group gap="xs">
            <Button size="xs" variant="default" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</Button>
            <Text size="xs" c="dimmed">{total ? `${page * PAGE + 1}–${Math.min(total, (page + 1) * PAGE)} of ${total}` : ""}</Text>
            <Button size="xs" variant="default" disabled={(page + 1) * PAGE >= total} onClick={() => setPage(page + 1)}>Next</Button>
          </Group>
          <Group gap="xs">
            <Text size="sm" c="dimmed">{picked.size} selected</Text>
            <Button leftSection={<IconPlus size={16} />} disabled={!picked.size} loading={busy} onClick={pick}>{props.action}</Button>
          </Group>
        </Group>
      </Stack>
    </Modal>
  );
}
