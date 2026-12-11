// Created by the meta-harness in run t-df9bb3bc3db7:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useEffect, useMemo, useState } from "react";
import { MultiSelect, TextInput } from "@mantine/core";
import { api, goalTitle, type Goal } from "../../api";
import { openText } from "../../components/ReadFailed";
import { OPEN_STATUSES, PAGE, offeredFirst } from "./goalsToWaitFor";
import { shown, useDataEach } from "../../data";

// Start after: the open goals the new goal waits for, picked from the list. The goals in the new goal's repos
// come first. When the list cannot be read, the field says why and still takes a goal's id typed in.
export function StartAfter({ repos, value, onChange, onNames }: { repos: string[]; value: string[]; onChange: (ids: string[]) => void; onNames: (names: Record<string, string>) => void }) {
  // Every goal that has not ended, page by page up to the total the first page gives, so an older open goal shows.
  const total = shown(api.goals(OPEN_STATUSES, 0, PAGE))?.total ?? 0;
  const pages = useDataEach(Array.from({ length: Math.max(1, Math.ceil(total / PAGE)) }, (_, i) => api.goals(OPEN_STATUSES, i * PAGE, PAGE)));
  const goals: Goal[] | null = useMemo(() => (pages.every((page) => page.data) ? pages.flatMap((page) => page.data!.items) : null), [pages]);
  const failed = pages.find((page) => page.error !== null)?.error ?? null;
  const why = goals || failed === null ? null : openText(failed);
  const [typed, setTyped] = useState(value.join(", "));
  useEffect(() => {
    if (goals) onNames(Object.fromEntries(goals.map((g) => [g.id, goalTitle(g)])));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [goals]);
  const data = useMemo(() => {
    const { near, other } = offeredFirst(goals ?? [], repos);
    const item = (g: Goal) => ({ value: g.id, label: `${goalTitle(g)} (${g.id})` });
    // A picked goal the list lacks stays, so it can be removed.
    const known = new Set((goals ?? []).map((g) => g.id));
    const kept = value.filter((id) => !known.has(id)).map((id) => ({ value: id, label: id }));
    const groups = [
      { group: "In this goal's repos", items: near.map(item) },
      { group: "Other open goals", items: [...other.map(item), ...kept] },
    ];
    return groups.filter((g) => g.items.length);
  }, [goals, repos, value]);
  const label = "Start after";
  const description = "Optional. The goal starts when every goal you pick has ended. Leave it empty to start as usual.";
  if (why !== null) {
    return (
      <TextInput
        label={label}
        description={description}
        error={`Muxxy could not read the open goals: ${why}. You can type goal ids, separated by commas.`}
        value={typed}
        onChange={(e) => {
          setTyped(e.currentTarget.value);
          onChange(e.currentTarget.value.split(/[\s,]+/).filter(Boolean));
        }}
        placeholder="g-1234abcd, g-5678efgh"
        data-testid="start-after"
      />
    );
  }
  return (
    <MultiSelect
      label={label}
      description={description}
      data={data}
      value={value}
      onChange={onChange}
      searchable
      clearable
      limit={50}
      placeholder={value.length ? undefined : goals === null ? "Reading the open goals" : "Type to find a goal"}
      nothingFoundMessage="No open goal has that name."
      data-testid="start-after"
    />
  );
}
