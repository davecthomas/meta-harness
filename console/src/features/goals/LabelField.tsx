import { errorText } from "../../components/ReadFailed";
import { useEffect, useMemo, useState } from "react";
import { Autocomplete, type AutocompleteProps, Group, Loader, Stack, Text } from "@mantine/core";
import { api, type IssueSource, type LabelCount } from "../../api";
import { holderName, isSystemHolder, SYSTEM_HOLDER } from "./holder";
import { notMoved } from "../../client";

// A label for the goal, suggested from the labels on the open issues of the picked repos (every
// registered repo when none is picked). Each suggestion shows its open-issue count, and is marked when
// open goals already hold all its issues. A label with no open issue can still be typed, and the field
// says so, so a typo shows. If the labels can't be read, the field is plain text and says why.
// fieldProps: what the goal page's in-place edit changes on the input, such as no label of its own.
// The labels to suggest for these repos, with each one's open-issue count, read once. Shared by the goal's
// Label field and the issue picker's Label filter, so both suggest the same labels the same way.
// source: which tracker's labels, and what it asks of a goal; the default tracker's when left out. null: not
// known yet, so nothing is read.
export function useLabelSuggestions(repos: string[], source?: IssueSource | null) {
  const [labels, setLabels] = useState<LabelCount[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    // An answer for a source no longer asked about is dropped: it arrives after the current one's as easily.
    let stale = false;
    setLabels(null);
    setError(null);
    if (source === null) return;
    notMoved(api.labels(undefined, source)).then(
      (r) => !stale && setLabels(r.labels),
      (err) => !stale && setError(errorText(err)),
    );
    return () => {
      stale = true;
    };
    // The source by what it says, not by which object says it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(source ?? null)]);
  const options = useMemo(() => suggestions(labels ?? [], repos), [labels, repos]);
  const byName = useMemo(() => new Map(options.map((o) => [o.label, o])), [options]);
  // Asked for and not answered yet: a Jira project's first read can take a few seconds.
  const loading = source !== null && labels === null && error === null;
  return { options, byName, error, loaded: labels !== null, loading };
}

// The goals that hold a label's issues, in words: "goal g-1, g-2", with a System health goal named apart.
export function heldByWords(holders: string[]): string {
  const goals = holders.filter((h) => !isSystemHolder(h));
  const parts = [goals.length ? `goal ${goals.join(", ")}` : "", holders.some(isSystemHolder) ? holderName(SYSTEM_HOLDER) : ""];
  return parts.filter(Boolean).join(" and ");
}

// One suggested label in the dropdown: its name, its open-issue count, and whether goals already hold them all.
export function LabelOption({ row }: { row: LabelSuggestion }) {
  return (
    <Group justify="space-between" wrap="nowrap" gap="md" w="100%">
      <Text size="sm" ff="monospace">{row.label}</Text>
      <Text size="xs" c={row.allHeld ? "orange" : "dimmed"} ta="right">
        {row.count} open{row.allHeld ? ` · all already in ${heldByWords(row.heldBy)}` : ""}{row.repos.length ? ` · ${row.repos.join(", ")}` : ""}
      </Text>
    </Group>
  );
}

export function LabelField({ value, onChange, repos, required = true, fieldProps, source }: { value: string; onChange: (label: string) => void; repos: string[]; required?: boolean; fieldProps?: Partial<AutocompleteProps>; source?: IssueSource | null }) {
  const { options, byName, error, loaded, loading } = useLabelSuggestions(repos, source);

  const typed = value.trim();
  let hint: string | null = null;
  if (error) hint = `Labels could not be loaded, so type it exactly: ${error}`;
  else if (loaded && typed && !byName.has(typed)) hint = "No open issue has this label yet.";

  return (
    <Stack gap={4}>
      <Autocomplete
        label="Label"
        description="An open issue with this label, in any of the goal's repos, becomes one of its tasks."
        required={required}
        placeholder="muxxy:bootstrap"
        value={value}
        onChange={onChange}
        data={options.map((o) => o.label)}
        maxDropdownHeight={280}
        rightSection={loading ? <Loader size="xs" aria-label="Loading labels" /> : undefined}
        {...fieldProps}
        renderOption={({ option }) => {
          const row = byName.get(option.value);
          return row ? <LabelOption row={row} /> : option.value;
        }}
      />
      {/* Advice, not a validation error: the label is still allowed. */}
      {hint && <Text size="xs" c={error ? "red" : "orange"}>{hint}</Text>}
    </Stack>
  );
}

export interface LabelSuggestion {
  label: string;
  count: number;
  repos: string[];
  allHeld: boolean;
  heldBy: string[];
}

// The labels in the picked repos (all of them when none is picked), counted in those repos, most first.
export function suggestions(labels: LabelCount[], picked: string[]): LabelSuggestion[] {
  const rows: LabelSuggestion[] = [];
  for (const row of labels) {
    if (row.everywhere) {
      rows.push({ label: row.label, count: row.total, repos: [], allHeld: row.held > 0 && row.held >= row.total, heldBy: row.held_by });
      continue;
    }
    const repos = Object.keys(row.repos).filter((r) => !picked.length || picked.includes(r)).sort();
    if (!repos.length) continue;
    const count = repos.reduce((n, r) => n + row.repos[r], 0);
    // Held counts span every repo: a label whose issues are all held is all held in the picked repos too.
    const allHeld = row.held > 0 && row.held >= row.total;
    rows.push({ label: row.label, count, repos, allHeld, heldBy: row.held_by });
  }
  return rows.sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
}
