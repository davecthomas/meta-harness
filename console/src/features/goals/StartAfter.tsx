// Created by the meta-harness in run t-df9bb3bc3db7:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useEffect, useMemo, useState } from "react";
import { MultiSelect, TextInput } from "@mantine/core";
import { api, goalTitle, type Goal } from "../../api";
import { errorOpen } from "../../components/ReadFailed";
import { OPEN_STATUSES, PAGE, offeredFirst } from "./goalsToWaitFor";
import { notMoved } from "../../client";

// Every goal that has not ended, read page by page until the total is reached, so an older open goal shows.
async function openGoals(): Promise<Goal[]> {
  const found: Goal[] = [];
  for (;;) {
    const page = await notMoved(api.goals(OPEN_STATUSES, found.length, PAGE));
    found.push(...page.items);
    if (!page.items.length || found.length >= page.total) return found;
  }
}

// Start after: the open goals the new goal waits for, picked from the list. The goals in the new goal's repos
// come first. When the list cannot be read, the field says why and still takes a goal's id typed in.
export function StartAfter({ repos, value, onChange, onNames }: { repos: string[]; value: string[]; onChange: (ids: string[]) => void; onNames: (names: Record<string, string>) => void }) {
  const [goals, setGoals] = useState<Goal[] | null>(null);
  const [why, setWhy] = useState<string | null>(null);
  const [typed, setTyped] = useState(value.join(", "));
  useEffect(() => {
    let stale = false;
    openGoals().then(
      (found) => {
        if (stale) return;
        setGoals(found);
        onNames(Object.fromEntries(found.map((g) => [g.id, goalTitle(g)])));
      },
      (err) => !stale && setWhy(errorOpen(err)),
    );
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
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
