import { useState, type ReactNode } from "react";
import { Button, Group } from "@mantine/core";
import { sortRows, type SortState } from "../../components/sort";
import { DataTable } from "../../components/ui";
import { modelRate } from "../../display";
import type { Entry } from "./catalog";
import { hasDescription } from "./ModelDescription";
import { ModelHelp, modelLabel } from "./ModelHelp";

const costs = ["input_per_1m", "output_per_1m"] as const;
type Cost = typeof costs[number];
const DESCRIPTION_HELP = "Choose More to read the full description and see any link to the model. Provider page opens that link in a new tab. Choose Less to collapse the details.";

// The gateway has no release dates. Compare version numbers only within the same family.
function byFamily(a: Entry, b: Entry): number {
  const first = a.listed?.model || a.name;
  const second = b.listed?.model || b.name;
  return Number(b.listed?.standing === "active") - Number(a.listed?.standing === "active")
    || first.split(/\d/, 1)[0].localeCompare(second.split(/\d/, 1)[0])
    || second.localeCompare(first, "en", { numeric: true });
}

export function ProviderModels({ provider, rows, children }: {
  provider: string; rows: Entry[]; children: (row: Entry, showDescription: boolean) => ReactNode;
}) {
  const [sort, setSort] = useState<SortState | null>(null);
  const by = costs.find((key) => key === sort?.column);
  const initial = [...rows].sort(byFamily);
  const ordered = by && sort ? sortRows(initial, (row) => {
    const value = modelRate(row.listed, by);
    return value === null ? null : Number(value);
  }, sort.direction) : initial;
  const press = (column: Cost) => setSort({ column, direction: by === column && sort?.direction === 1 ? -1 : 1 });
  const mark = (column: Cost) => by !== column ? "none" : sort?.direction === 1 ? "ascending" : "descending";
  const model = (
    <Group gap={4}>
      Model
      <ModelHelp about={`Sort ${provider} models`}>
        Active models come first, with higher numbers first in each model family. The gateway gives no release dates.
        Press Input cost or Output cost to sort by price per million tokens. Press again to reverse the order.
        Models without that price stay last. Sorting changes only this list.
      </ModelHelp>
      {sort && <Button size="compact-xs" variant="default" onClick={() => setSort(null)}>Default order</Button>}
    </Group>
  );
  const showDescription = rows.some(({ listed }) => hasDescription(listed));
  const beforeCosts = showDescription ? [model, modelLabel("Description", DESCRIPTION_HELP), "Type"] : [model, "Type"];
  const unsorted = beforeCosts.map(() => undefined);
  return (
    <div className="provider-models" data-descriptions={showDescription || undefined}>
      <DataTable minWidth={0} head={[...beforeCosts, "Input cost", "Output cost", "Status and usage"]}
        presses={[...unsorted, ...costs.map((key) => () => press(key))]}
        sorted={[...unsorted, ...costs.map(mark)]}>
        {ordered.map((row) => children(row, showDescription))}
      </DataTable>
    </div>
  );
}
