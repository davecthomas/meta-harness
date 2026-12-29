import { Button, Chip, Group, SegmentedControl, Select, Stack } from "@mantine/core";
import { SearchField } from "../../components/SearchField";
import { KINDS } from "./HealthCard";
import { DEFAULTS, isDefault, SEEN, SORTS, VIEWS, type Counts, type Filters } from "./healthQuery";

// The Health page's search box, view, filters and sort. Each choice says how many problems it would show.
// The page draws it again (a new key) when the filters are cleared, so nothing typed and not yet written outlives
// the clearing.
export function HealthFilters({ filters, counts, kinds, services, onChange, onClear }: {
  filters: Filters;
  counts: Counts;
  // The kinds the planner serves, and the services the problems name, which the choices are picked from.
  kinds: string[];
  services: string[];
  onChange: (next: Filters, typing?: boolean) => void;
  onClear: () => void;
}) {
  const set = (more: Partial<Filters>) => onChange({ ...filters, ...more });
  const n = (count: number | undefined) => ` ${count ?? 0}`;
  // A service the address names that no problem names now is kept, so the field shows what was picked.
  const serviceNames = filters.service && !services.includes(filters.service) ? [...services, filters.service] : services;

  return (
    <Stack gap="xs" mb="md" data-testid="health-filters">
      <Group gap="sm" wrap="wrap" align="flex-end">
        <SearchField
          size="xs"
          label="Search problems"
          placeholder="Search messages, services, paths, tasks and goals"
          value={filters.q}
          onSearch={(q) => onChange({ ...filters, q }, true)}
          style={{ flex: "1 1 260px" }}
        />
        <Select
          size="xs"
          w={160}
          aria-label="Sort problems"
          value={filters.sort}
          onChange={(sort) => set({ sort: (sort as Filters["sort"]) ?? DEFAULTS.sort })}
          data={SORTS.map(([value, label]) => ({ value, label }))}
          allowDeselect={false}
        />
      </Group>
      <SegmentedControl
        size="xs"
        aria-label="Which problems"
        value={filters.view}
        onChange={(view) => set({ view: view as Filters["view"] })}
        data={VIEWS.map(([value, label]) => ({ value, label: `${label}${n(counts.views[value])}` }))}
        style={{ alignSelf: "flex-start", maxWidth: "100%", overflowX: "auto" }}
      />
      <Group gap="sm" wrap="wrap" align="center">
        <Chip.Group multiple value={filters.kinds} onChange={(picked) => set({ kinds: kinds.filter((k) => picked.includes(k)) })}>
          <Group gap={6} wrap="wrap" aria-label="Kind">
            {kinds.map((kind) => (
              <Chip key={kind} value={kind} size="xs" variant="outline">{`${KINDS[kind]?.title ?? kind}${n(counts.kinds[kind])}`}</Chip>
            ))}
          </Group>
        </Chip.Group>
        <SegmentedControl
          size="xs"
          aria-label="Priority"
          value={filters.priority}
          onChange={(priority) => set({ priority: priority as Filters["priority"] })}
          data={[{ value: "any", label: `Any priority${n(counts.priority.any)}` }, { value: "high", label: `High${n(counts.priority.high)}` }]}
        />
        <Select
          size="xs"
          w={200}
          aria-label="Service"
          placeholder="Any service"
          clearable
          value={filters.service || null}
          onChange={(service) => set({ service: service ?? "" })}
          data={serviceNames.map((value) => ({
            value,
            label: services.includes(value) ? `${value}${n(counts.services[value])}` : `${value} (no problems now)`,
          }))}
        />
        <SegmentedControl
          size="xs"
          aria-label="Seen in"
          value={filters.seen}
          onChange={(seen) => set({ seen: seen as Filters["seen"] })}
          data={SEEN.map(([value, label]) => ({ value, label: `${label}${n(counts.seen[value])}` }))}
        />
        {!isDefault(filters) && (
          <Button size="xs" variant="default" onClick={onClear}>Clear filters</Button>
        )}
      </Group>
    </Stack>
  );
}
