import { useCallback, useEffect, useState } from "react";
import { Anchor, Button, Group, Stack, Text, Title } from "@mantine/core";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../../api";
import { errorText } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { Empty, ErrorAlert, PageHeader } from "../../components/ui";
import { reloadNeeds } from "../overview/needsYou";
import type { HealthList, HealthProblem } from "./api";
import { HealthCard, KINDS, Named } from "./HealthCard";
import { HealthFilters } from "./HealthFilters";
import { counts, DEFAULTS, isDefault, readFilters, shown, writeFilters, type Filters } from "./healthQuery";

// The sysadmin's Health page (docs/specs/system-health.md): each problem the services logged in the last week,
// by kind, in the planner's order (defects first, dismissed last, high before normal), as a card each. A log line is a fact about the deployment, so it
// is listed here and never asked of anyone in Needs you. The planner decides each card's order and buttons, and
// which problems need attention; the search, view and filters only pick among what it served.

export function HealthPage() {
  const [list, setList] = useState<HealthList | null>(null);
  const [commit, setCommit] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showQuiet, setShowQuiet] = useState(false);
  const [params, setParams] = useSearchParams();

  const load = useCallback(async () => {
    try {
      setList(await api.health());
      setError(null);
    } catch (err) {
      setError(errorText(err));
    }
  }, []);
  // What changed a problem can change what needs the sysadmin, so every page showing that list reads it again.
  const changed = useCallback(async () => {
    await load();
    void reloadNeeds();
  }, [load]);

  useEffect(() => {
    void load();
    api.version().then((v) => setCommit(v.commit), () => setCommit(null));
  }, [load]);

  // The kinds in the planner's section order, defects first, then any other kind it serves.
  const kinds = [...Object.keys(KINDS), ...(list?.kinds ?? []).filter((kind) => !KINDS[kind])];
  const filters = readFilters(params, kinds);
  const titles = list?.titles ?? {};
  const problems = list?.problems ?? [];
  const showing = shown(problems, filters, titles);
  const counted = counts(problems, filters, titles);
  const services = [...new Set(problems.map((p) => p.service))].sort();
  // Typing replaces the address as it goes; every other choice is a step Back undoes.
  const choose = (next: Filters, typing = false) => setParams(writeFilters(next), { replace: typing });
  // A section for each kind, in the planner's order, its problems in the order picked.
  const groups = kinds.map((kind) => ({ kind, rows: showing.filter((p) => p.kind === kind) })).filter((g) => g.rows.length);
  // Nothing needs attention, with nothing else narrowing the list: the open problems are one press away.
  const calm = filters.view === "attention" && isDefault({ ...filters, view: DEFAULTS.view }) && !showing.length;
  const card = (problem: HealthProblem) => <HealthCard key={problem.signature} problem={problem} list={list!} commit={commit} onDone={changed} />;

  return (
    <>
      <PageHeader title="Health" />
      <ErrorAlert error={error} />
      {list && !list.suggestions && (
        <Group gap="sm" mb="sm" data-testid="health-suggestions-off">
          <Text size="sm">Suggestions are off, so Muxxy suggests no fixes.</Text>
          <Button size="xs" variant="default" component={Link} to="/config?kind=system_health">Turn them on</Button>
        </Group>
      )}
      {list && list.suggestions && list.filing?.mode === "off" && (
        <Group gap="sm" mb="sm" data-testid="health-filing-off">
          <Text size="sm" component="div"><Said raw={list.filing.off_because} inline /></Text>
          <Button size="xs" variant="default" component={Link} to="/config?kind=system_health">Fix the settings</Button>
        </Group>
      )}
      {list && list.problems.length === 0 && list.quiet.length === 0 && <Empty>No problems in the last week.</Empty>}
      {list && problems.length > 0 && (
        <HealthFilters filters={filters} counts={counted} kinds={kinds} services={services} onChange={choose} />
      )}
      {list && problems.length > 0 && !showing.length && (
        calm ? (
          <Group gap="sm" py="md" data-testid="health-calm">
            <Text size="sm">Nothing needs attention.</Text>
            <Anchor component="button" type="button" size="sm" onClick={() => choose({ ...filters, view: "open" })}>
              {`All open ${counted.views.open}`}
            </Anchor>
          </Group>
        ) : (
          <Group gap="sm" py="md" data-testid="health-no-match">
            <Text size="sm">No problems match.</Text>
            <Button size="xs" variant="default" onClick={() => choose(DEFAULTS)}>Clear filters</Button>
          </Group>
        )
      )}
      {groups.map(({ kind, rows }) => (
        <Stack key={kind} gap="xs" mb="lg" data-testid={`health-${kind}`}>
          <Title order={3} size="h4">{`${KINDS[kind]?.title ?? kind} ${rows.length}`}</Title>
          {kind === "work"
            ? // A work problem belongs to the task or goal it names, so it is listed under that.
              [...new Set(rows.map((p) => p.under))].map((under) => (
                <Stack key={under || "none"} gap="xs">
                  {under && <Group gap={4}><Text size="sm">Under</Text><Named id={under} /></Group>}
                  {rows.filter((p) => p.under === under).map(card)}
                </Stack>
              ))
            : rows.map(card)}
        </Stack>
      ))}
      {list && list.quiet.length > 0 && (
        // Problems quiet for over a week are kept only for a choice a sysadmin made, which stays undoable here.
        <Stack gap="xs" mb="lg" data-testid="health-quiet">
          <Group>
            <Button size="xs" variant="subtle" onClick={() => setShowQuiet((open) => !open)}>
              {showQuiet ? "Hide" : "Show"} {list.quiet.length} quiet {list.quiet.length === 1 ? "problem" : "problems"} with a choice kept
            </Button>
          </Group>
          {showQuiet && list.quiet.map(card)}
        </Stack>
      )}
    </>
  );
}
