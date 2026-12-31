import { useRef, useState } from "react";
import { Anchor, Button, Group, Stack, Text, Title } from "@mantine/core";
import { Link, useSearchParams } from "react-router-dom";
import { Holds, useAccess } from "../../access";
import { api } from "../../api";
import { Refreshing } from "../../components/Refreshing";
import { Said } from "../../components/Said";
import { Empty, ErrorAlert, PageHeader, usePageTitle } from "../../components/ui";
import { NoticesFor } from "../../components/NoticesFor";
import { counted as formatCount } from "../../display";
import type { HealthProblem } from "./api";
import { HealthCard, KINDS, Named } from "./HealthCard";
import { HealthEvents } from "./HealthEvents";
import { HealthFilters } from "./HealthFilters";
import { counts, DEFAULTS, isDefault, quietShown, readFilters, servicesOf, shown, writeFilters, type Filters } from "./healthQuery";
import { useData } from "../../data";

// The sysadmin's Health page (docs/technical-design.md): each problem the services logged in the last week,
// by kind, in the planner's order (defects first, dismissed last, high before normal), as a card each. A log line is a fact about the deployment, so it
// is listed here and never asked of anyone in Needs you. The planner decides each card's order and buttons, and
// which problems need attention; the search, view and filters only pick among what it served.

export function HealthPage() {
  usePageTitle("Muxxy Health");
  const access = useAccess();
  const { data: list, error, more, refreshing } = useData(api.health());
  // The deployed commit, for a link to the line that logged a problem.
  const commit = useData(api.version()).data?.commit ?? null;
  const [showQuiet, setShowQuiet] = useState(false);
  const [params, setParams] = useSearchParams();
  // Whether the address's last change was typed in the search box.
  const typed = useRef(false);
  // How many times the filters were cleared: a new count draws the search box afresh.
  const [cleared, setCleared] = useState(0);

  // The kinds in the planner's section order, defects first, then any other kind it serves.
  const kinds = [...Object.keys(KINDS), ...(list?.kinds ?? []).filter((kind) => !KINDS[kind])];
  const filters = readFilters(params, kinds);
  const titles = list?.titles ?? {};
  const problems = list?.problems ?? [];
  const quiet = list?.quiet ?? [];
  const showing = shown(problems, filters, titles);
  // The planner can put older expired decisions in the fold. They still count in their views.
  const quietShowing = quietShown(quiet, filters, titles);
  const counted = counts([...problems, ...quiet.filter((p) => p.freshness)], filters, titles);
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
  const unknown = problems.some((p) => p.freshness === "unknown");
  // An open dismissal or kind menu must not transfer to a different decision on refresh.
  const card = (problem: HealthProblem) => (
    <HealthCard key={JSON.stringify([problem.signature, problem.selection])} problem={problem} list={list!} commit={commit} stale={!!error} />
  );

  // A Muxxy dev reads every problem, and the cards draw none of the buttons that change one (access.ts Holds).
  return (
    <Holds area="health">
      <PageHeader title="Muxxy Health" actions={<Refreshing on={refreshing} />} />
      <ErrorAlert error={error} more={more} next={list && "The list may be out of date."} />
      <NoticesFor all="any" />
      {list && !list.suggestions && (
        <Group gap="sm" mb="sm" data-testid="health-suggestions-off">
          <Text size="sm">Suggestions are off, so Muxxy suggests no fixes.</Text>
          {access.changes("system_health") && <Button size="xs" variant="default" component={Link} to="/config?kind=system_health">Turn them on</Button>}
        </Group>
      )}
      {list && list.suggestions && list.filing?.mode === "off" && (
        <Group gap="sm" mb="sm" data-testid="health-filing-off">
          {/* The planner's one short sentence for this banner (settings.stopped), drawn whole. */}
          <Text size="sm">{list.filing.off_because}</Text>
          {access.changes("system_health") && <Button size="xs" variant="default" component={Link} to="/config?kind=system_health">Fix the settings</Button>}
        </Group>
      )}
      {list?.summaries_wait?.why && (
        <Group gap="sm" mb="sm" data-testid="health-summaries-wait">
          {/* The planner's sentence for why summaries wait (health/summary.py), drawn whole. */}
          <Text size="sm" component="div" style={{ overflowWrap: "anywhere" }}>Summaries wait: <Said raw={list.summaries_wait.why} inline /></Text>
          {list.summaries_wait.config && access.changes(list.summaries_wait.config) && (
            <Button size="xs" variant="default" component={Link} to={`/config?kind=${list.summaries_wait.config}`}>Open the settings</Button>
          )}
        </Group>
      )}
      <HealthEvents />
      {list && !error && list.problems.length === 0 && list.quiet.length === 0 && <Empty>No problems in the last week.</Empty>}
      {list && problems.length + quiet.length > 0 && (
        <HealthFilters key={cleared} filters={filters} counts={counted} kinds={kinds} services={services} onChange={choose} onClear={clear} />
      )}
      {list && !error && problems.length > 0 && counted.views[filters.view] === 0 && (
        calm ? (
          <Group gap="sm" py="md" data-testid="health-calm">
            <Text size="sm">
              {unknown
                ? "Muxxy cannot tell whether some problems still apply."
                : counted.views.dismissed === counted.views.all
                ? "Nothing needs attention, and every problem this week is dismissed."
                : "Nothing needs attention."}
            </Text>
            {counted.views.open > 0 && (
              <Anchor component="button" type="button" size="sm" onClick={() => choose({ ...filters, view: "open" })}>
                {`All open ${counted.views.open}`}
              </Anchor>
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
        // Older problems can still have an open issue, a dismissal or a manually assigned kind.
        <Stack gap="xs" mb="lg" data-testid="health-quiet">
          <Group>
            <Button size="xs" variant="subtle" aria-expanded={showQuiet} onClick={() => setShowQuiet((open) => !open)}>
              {showQuiet ? "Hide" : "Show"} {formatCount(quietShowing.length, "older problem")}
            </Button>
          </Group>
          {showQuiet && quietShowing.map(card)}
        </Stack>
      )}
    </Holds>
  );
}
