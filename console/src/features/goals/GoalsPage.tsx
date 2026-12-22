import { withParam } from "../../components/withParam";
import { useEffect, useState } from "react";
import { TIPS } from "../help/tips";
import { DeleteCanceled } from "./DeleteCanceled";
import { forSystemHealth } from "./GoalHistory";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Link } from "react-router-dom";
import { Anchor, Badge, Button, Checkbox, Group, Progress, SegmentedControl, Stack, Text, Tooltip } from "@mantine/core";
import { IconPlus } from "@tabler/icons-react";
import { OPEN_GOAL_STATUSES, goalLabel, goalTitle, api, type Goal } from "../../api";
import { goalBadge } from "../../components/Outside";
import { useReadPages } from "../../readPages";
import { Refreshing } from "../../components/Refreshing";
import { PAGE } from "./goalsToWaitFor";
import { useRowKeys } from "../../components/rowKeys";
import { issueSourceLabel } from "./issueSource";
import { budgetColor, budgetOf } from "./budget";
import { budgetLine, costOf, spendHidden, totals, usedPercent } from "./goalCost";
import type { GoalSort } from "./api";
import { ColumnTable, type Column } from "../../components/ColumnTable";
import { useSort, type Direction } from "../../components/sort";
import { dateTimeWithZone, money } from "../../display";
import { may } from "./moves";
import { Empty, ErrorAlert, PageHeader, StatusBadge, TitleLink, usePageTitle } from "../../components/ui";
import { useAccess } from "../../access";

const FILTERS: Record<string, { label: string; statuses: string[] }> = {
  open: { label: "Open", statuses: OPEN_GOAL_STATUSES },
  met: { label: "Met", statuses: ["met"] },
  canceled: { label: "Canceled", statuses: ["canceled"] },
  ended: { label: "Ended", statuses: ["met", "canceled"] },
  all: { label: "All", statuses: [] },
};

// Each column by its key, its heading, the sort key the server takes for it and the direction its first press
// takes. User shows only to a reader whose list holds other people's goals.
const COLUMNS: { key: string; label: string; sort: GoalSort; first?: Direction }[] = [
  { key: "name", label: "Goal", sort: "title" },
  { key: "user", label: "User", sort: "user" },
  { key: "status", label: "Status", sort: "status" },
  { key: "cost", label: "Cost", sort: "cost", first: -1 },
  { key: "budget", label: "Budget", sort: "budget", first: -1 },
  { key: "source", label: "Issues come from", sort: "source" },
  { key: "label", label: "Label", sort: "label" },
  { key: "repos", label: "Repos", sort: "repos" },
  { key: "created", label: "Created", sort: "created", first: -1 },
];
// The columns whose names a new user may not know, each with its "i".
const COLUMN_TIPS: Record<string, string> = { Cost: TIPS.cost, Budget: TIPS.budget, "Issues come from": TIPS.issuesFrom, Label: TIPS.label, Repos: TIPS.repos };
// The page opens on the newest goals.
const NEWEST = { column: "created", direction: -1 } as const;

// What each column shows for a goal, for the table's cells and the phone's cards alike.
function goalCells(g: Goal) {
  return {
    name: <TitleLink to={`/goals/${g.id}`} title={goalTitle(g)} id={g.id} />,
    // The goal's owner by name, as the planner serves it, with the address on hover.
    user: (
      <Tooltip label={g.owner ?? ""} disabled={!g.owner}>
        <Text size="sm">{g.owner_name ?? g.owner ?? ""}</Text>
      </Tooltip>
    ),
    status: <StatusBadge status={goalBadge(g)} label={goalLabel(g, goalBadge(g))} />,
    // A teammate's goal whose spend is its owner's alone (spendHidden) shows nothing in its cost and budget.
    cost: spendHidden(g) ? null : costOf(g) === null ? (
      <Tooltip label={`The cost could not be read: ${g.cost_unknown ?? "no answer"}. Reload to try again.`} multiline w={280}>
        <Text size="sm" c="dimmed" td="underline">unknown</Text>
      </Tooltip>
    ) : (
      <Text size="sm" ff="monospace">{money(costOf(g)!)}</Text>
    ),
    budget: spendHidden(g) ? null : g.max_usd ? (
      <Stack gap={3}>
        <Text size="sm" ff="monospace">{money(g.max_usd)}</Text>
        {usedPercent(g) !== null && (
          <Progress size="sm" value={Math.min(100, usedPercent(g)!)} color={budgetColor(budgetOf(g).state)} aria-label="Budget used" />
        )}
        <Text size="xs" c={budgetOf(g).words ? budgetColor(budgetOf(g).state) : "dimmed"}>
          {budgetLine(g)}
        </Text>
      </Stack>
    ) : (
      <Text size="xs" c="dimmed">no budget</Text>
    ),
    source: <Text size="sm">{issueSourceLabel(g.modality)}</Text>,
    label: g.label ? <Badge variant="outline" tt="none" radius="sm">{g.label}</Badge> : <Text size="xs" c="dimmed">Picked issues</Text>,
    repos: <>{g.repos.map((r) => <Text ff="monospace" size="xs" key={r}>{r}</Text>)}</>,
    created: <Text size="sm" c="dimmed">{dateTimeWithZone(g.created_at)}</Text>,
  };
}

// system: the goals System health started, which the sysadmin's own section of the left pane opens. The same
// page as every goal's, so the two never differ.
export function GoalsPage({ system = false }: { system?: boolean }) {
  usePageTitle(system ? "System Health Goals" : "Goals");
  const [params, setParams] = useSearchParams();
  const asked = params.get("show");
  const show = FILTERS[asked ?? "open"] ? (asked ?? "open") : "open";
  // The list holds the goals of others whom the person reads (the access table's others_goal and team_goal areas),
  // with whose each is, unless they pick Only mine, which the address keeps: a sysadmin's holds every user's, and a
  // Muxxy dev's the goals the devs share. Anyone else's holds their own goals, as the planner serves them. System
  // Health Goals lists the goals Muxxy runs on itself: those its reader changes, or for a Muxxy dev, who reads them,
  // the ones they read.
  const access = useAccess();
  const others = !system && (access.reads("others_goal") || access.reads("team_goal"));
  const onlyMine = params.get("mine") === "1";
  const mine = system ? access.changes("system_goal") : !others || onlyMine;
  const keys = COLUMNS.filter((c) => others || c.key !== "user");
  const sort = useSort(keys.map((c) => c.key), NEWEST);
  const order = { sort: COLUMNS.find((c) => c.key === sort.column)!.sort, descending: sort.direction === -1 };
  const choose = (name: string, value: string | null) => setParams((was) => withParam(was, name, value));
  // Read through the store: a goal that changes shows in place, and one that leaves the filter leaves the list.
  const goals = useReadPages((offset, limit) => api.goals(FILTERS[show].statuses, offset, limit, mine, order), 50, `goals:${show}:${mine}:${order.sort}:${order.descending}`, PAGE);
  // With nothing open, the page opens on the goals that were met, so it shows something useful.
  useEffect(() => {
    if (!asked && goals.total === 0) setParams((was) => withParam(was, "show", "met"), { replace: true });
  }, [asked, goals.total, setParams]);

  // j and k move through the goals, Enter opens the one picked.
  const navigate = useNavigate();
  // The server orders every goal the filter matches: the page keeps that order.
  const shown = goals.items.filter((g) => forSystemHealth(g) === system);
  const picked = useRowKeys(shown.length, (i) => navigate(`/goals/${shown[i].id}`));
  const sum = totals(shown);
  // Under Canceled, the goals the person checked to delete. A goal that left the list is dropped from the picks.
  // Only a goal whose row offers the delete move (planner/goal_moves.py) can be checked: a sysadmin reads
  // another user's canceled goal and deletes only their own.
  const [checked, setChecked] = useState<string[]>([]);
  const deleting = show === "canceled" && !system;
  const deletable = deleting ? shown.filter((g) => may(g, "delete")) : [];
  const pickable = deletable.length > 0;
  const ids = deletable.filter((g) => checked.includes(g.id)).map((g) => g.id);
  const toggle = (id: string, on: boolean) => setChecked((was) => (on ? [...was, id] : was.filter((x) => x !== id)));
  const pick = (g: Goal) =>
    may(g, "delete") ? <Checkbox aria-label={`Select ${goalTitle(g)}`} checked={checked.includes(g.id)} onChange={(e) => toggle(g.id, e.currentTarget.checked)} /> : null;
  // The cells are drawn once for the table and the phone's cards. The server sorts, so a column's value is only a
  // mark that it sorts.
  const cells = (g: Goal) => goalCells(g);
  const table: Column<Goal>[] = keys.map((c) => ({
    key: c.key,
    label: c.label,
    info: COLUMN_TIPS[c.label],
    cell: (g: Goal) => cells(g)[c.key as keyof ReturnType<typeof goalCells>],
    value: () => null,
    first: c.first,
    name: c.key === "name",
  }));

  return (
    <>
      <PageHeader
        title={system ? "System Health Goals" : "Goals"}
        actions={system ? undefined : <Button component={Link} to="/goals/new" leftSection={<IconPlus size={16} />}>New goal</Button>}
      />
      <Group mb="md" justify="space-between">
        <SegmentedControl
          value={show}
          onChange={(value) => choose("show", value)}
          data={Object.entries(FILTERS).map(([value, f]) => ({ value, label: f.label }))}
        />
        <Group gap="sm">
          {others && <Checkbox label="Only mine" checked={onlyMine} onChange={(e) => choose("mine", e.currentTarget.checked ? "1" : null)} />}
          {pickable && (
            <Checkbox
              aria-label="Select all"
              checked={ids.length === deletable.length}
              indeterminate={!!ids.length && ids.length < deletable.length}
              onChange={(e) => setChecked(e.currentTarget.checked ? deletable.map((g) => g.id) : [])}
            />
          )}
          {deleting && goals.total !== null && <DeleteCanceled ids={ids} titles={Object.fromEntries(shown.map((g) => [g.id, goalTitle(g)]))} onChanged={() => setChecked([])} />}
          <Refreshing on={goals.refreshing} />
          {goals.total !== null && !system && <Text size="sm" c="dimmed">{shown.length} of {goals.total - (goals.items.length - shown.length)}</Text>}
        </Group>
      </Group>
      <ErrorAlert error={goals.error} />
      {goals.items.length ? (
        <>
        <ColumnTable
          rows={shown}
          columns={table}
          rowKey={(g) => g.id}
          sort={sort}
          picked={picked ?? undefined}
          lead={pickable ? pick : undefined}
          cardActions={pickable ? pick : undefined}
          rowProps={(g, i) => ({ "data-testid": `goal-${g.id}`, "data-picked": picked === i || undefined, bg: picked === i ? "var(--mantine-color-default-hover)" : undefined })}
        />
        <Text size="sm" mt="xs" data-testid="goal-totals">
          {shown.length} goal{shown.length === 1 ? "" : "s"} listed: {money(sum.cost)} spent
          {sum.budget !== null ? ` of ${money(sum.budget)} budgeted` : ""}.
          {sum.unknown ? ` The cost of ${sum.unknown} could not be read. Reload to try again.` : ""}
          {sum.hidden === 1 ? " This leaves out a teammate's goal, whose spend only its owner sees." : sum.hidden ? ` This leaves out ${sum.hidden} teammates' goals, whose spend only their owners see.` : ""}
        </Text>
        </>
      ) : (
        goals.total !== null && (
          <Empty>
            {show === "open" || show === "all"
              ? <>No {show === "open" ? "open " : ""}goal yet. Start one from issues that already exist, or from a document. <Anchor component={Link} to="/goals/new">New goal</Anchor></>
              : `No goal is ${FILTERS[show].label.toLowerCase()} yet. A goal is met when every issue in it is done, and ended when it is met or canceled.`}
          </Empty>
        )
      )}
      <div ref={goals.sentinel} />
    </>
  );
}
