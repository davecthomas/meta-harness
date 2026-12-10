import { useCallback, useEffect, useRef, useState } from "react";
import { Anchor, Button, Group, Stack, Text, Title } from "@mantine/core";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../../api";
import { errorText } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { Empty, ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { reloadNeeds } from "../overview/needsYou";
import type { HealthList, HealthProblem } from "./api";
import { HealthCard, KINDS, Named } from "./HealthCard";
import { HealthFilters } from "./HealthFilters";
import { counts, DEFAULTS, isDefault, quietShown, readFilters, servicesOf, shown, writeFilters, type Filters } from "./healthQuery";
import { notMoved } from "../../client";

// The sysadmin's Health page (docs/technical-design.md): each problem the services logged in the last week,
// by kind, in the planner's order (defects first, dismissed last, high before normal), as a card each. A log line is a fact about the deployment, so it
// is listed here and never asked of anyone in Needs you. The planner decides each card's order and buttons, and
// which problems need attention; the search, view and filters only pick among what it served.

export function HealthPage() {
  usePageTitle("Muxxy Health");
  const [list, setList] = useState<HealthList | null>(null);
  const [commit, setCommit] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showQuiet, setShowQuiet] = useState(false);
  const [params, setParams] = useSearchParams();
  // Whether the address's last change was typed in the search box.
  const typed = useRef(false);
  // How many times the filters were cleared: a new count draws the search box afresh.
  const [cleared, setCleared] = useState(0);

  const load = useCallback(async () => {
    try {
      setList(await notMoved(api.health()));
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
    notMoved(api.version()).then((v) => setCommit(v.commit), () => setCommit(null));
  }, [load]);

  // The kinds in the planner's section order, defects first, then any other kind it serves.
  const kinds = [...Object.keys(KINDS), ...(list?.kinds ?? []).filter((kind) => !KINDS[kind])];
  const filters = readFilters(params, kinds);
  const titles = list?.titles ?? {};
  const problems = list?.problems ?? [];
  const quiet = list?.quiet ?? [];
  const showing = shown(problems, filters, titles);
  // Quiet problems are folded apart from the views, and the search and filters narrow them too.
  const quietShowing = quietShown(quiet, filters, titles);
  const counted = counts(problems, filters, titles);
  const services = [...new Set([...problems, ...quiet].flatMap(servicesOf))].sort();
  // A search's first keystroke is a step Back undoes, and the rest of its typing replaces that step; every other
  // choice is a step of its own.
  const choose = (next: Filters, typing = false) => {
    setParams(writeFilters(next), { replace: typing && typed.current });
    typed.current = typing;
  };
  const clear = () => {
    choose(DEFAULTS);
    setCleared((n) => n + 1);
  };
  // A section for each kind, in the planner's order, its problems in the order picked.
  const groups = kinds.map((kind) => ({ kind, rows: showing.filter((p) => p.kind === kind) })).filter((g) => g.rows.length);
  // Nothing needs attention, with nothing else narrowing the list: what is open is one press away, when any is.
  const calm = filters.view === "attention" && isDefault({ ...filters, view: DEFAULTS.view }) && !showing.length;
  const card = (problem: HealthProblem) => <HealthCard key={problem.signature} problem={problem} list={list!} commit={commit} onDone={changed} />;

  return (
    <>
      <PageHeader title="Muxxy Health" />
      <ErrorAlert error={error} />
      {list && !list.suggestions && (
        <Group gap="sm" mb="sm" data-testid="health-suggestions-off">
          <Text size="sm">Suggestions are off, so Muxxy suggests no fixes.</Text>
          <Button size="xs" variant="default" component={Link} to="/config?kind=system_health">Turn them on</Button>
        </Group>
      )}
      {list && list.suggestions && list.filing?.mode === "off" && (
        <Group gap="sm" mb="sm" data-testid="health-filing-off">
          {/* The planner's one short sentence for this banner (settings.stopped), drawn whole. */}
          <Text size="sm">{list.filing.off_because}</Text>
          <Button size="xs" variant="default" component={Link} to="/config?kind=system_health">Fix the settings</Button>
        </Group>
      )}
      {list?.summaries_wait?.why && (
        <Group gap="sm" mb="sm" data-testid="health-summaries-wait">
          {/* The planner's sentence for why summaries wait (health/summary.py), drawn whole. */}
          <Text size="sm" component="div" style={{ overflowWrap: "anywhere" }}>Summaries wait: <Said raw={list.summaries_wait.why} inline /></Text>
          {list.summaries_wait.config && (
            <Button size="xs" variant="default" component={Link} to={`/config?kind=${list.summaries_wait.config}`}>Open the settings</Button>
          )}
        </Group>
      )}
      {list && list.problems.length === 0 && list.quiet.length === 0 && <Empty>No problems in the last week.</Empty>}
      {list && problems.length + quiet.length > 0 && (
        <HealthFilters key={cleared} filters={filters} counts={counted} kinds={kinds} services={services} onChange={choose} onClear={clear} />
      )}
      {list && problems.length > 0 && !showing.length && (
        calm ? (
          <Group gap="sm" py="md" data-testid="health-calm">
            {counted.views.open > 0 ? (
              <>
                <Text size="sm">Nothing needs attention.</Text>
                <Anchor component="button" type="button" size="sm" onClick={() => choose({ ...filters, view: "open" })}>
                  {`All open ${counted.views.open}`}
                </Anchor>
              </>
            ) : (
              <Text size="sm">Nothing needs attention, and every problem this week is dismissed.</Text>
            )}
          </Group>
        ) : (
          <Group gap="sm" py="md" data-testid="health-no-match">
            <Text size="sm">No problems match.</Text>
            <Button size="xs" variant="default" onClick={clear}>Clear filters</Button>
          </Group>
        )
      )}
      {groups.map(({ kind, rows }) => (
        <Stack key={kind} gap="xs" mb="lg" data-testid={`health-${kind}`}>
          <Title order={2} size="h4">{`${KINDS[kind]?.title ?? kind} ${rows.length}`}</Title>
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
      {quietShowing.length > 0 && (
        // Problems quiet for over a week are kept only for a choice a sysadmin made, which stays undoable here.
        <Stack gap="xs" mb="lg" data-testid="health-quiet">
          <Group>
            <Button size="xs" variant="subtle" onClick={() => setShowQuiet((open) => !open)}>
              {showQuiet ? "Hide" : "Show"} {quietShowing.length} quiet {quietShowing.length === 1 ? "problem" : "problems"} with a choice kept
            </Button>
          </Group>
          {showQuiet && quietShowing.map(card)}
        </Stack>
      )}
    </>
  );
}
