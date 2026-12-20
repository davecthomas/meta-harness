import { useEffect, useState, type ReactNode } from "react";
import { TIPS } from "../help/tips";
import { DeleteCanceled } from "./DeleteCanceled";
import { forSystemHealth } from "./GoalHistory";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Link } from "react-router-dom";
import { Anchor, Badge, Button, Checkbox, Group, Progress, SegmentedControl, Select, Stack, Table, Text, Tooltip } from "@mantine/core";
import { IconPlus } from "@tabler/icons-react";
import { OPEN_GOAL_STATUSES, goalLabel, goalTitle, api, type Goal } from "../../api";
import { goalBadge } from "../../components/Outside";
import { useReadPages } from "../../readPages";
import { Refreshing } from "../../components/Refreshing";
import { PAGE } from "./goalsToWaitFor";
import { useRowKeys } from "../../components/rowKeys";
import { issueSourceLabel } from "./issueSource";
import { budgetColor, budgetOf } from "./budget";
import { budgetLine, costOf, sortGoals, spendHidden, totals, usedPercent, type SortKey } from "./goalCost";
import { dateTimeWithZone, money } from "../../display";
import { RowCards } from "../../components/RowCards";
import { may } from "./moves";
import { type Head, DataTable, Empty, ErrorAlert, PageHeader, StatusBadge, TitleLink, NameCell, usePageTitle } from "../../components/ui";
import { useAccess } from "../../access";

const FILTERS: Record<string, { label: string; statuses: string[] }> = {
  open: { label: "Open", statuses: OPEN_GOAL_STATUSES },
  met: { label: "Met", statuses: ["met"] },
  canceled: { label: "Canceled", statuses: ["canceled"] },
  ended: { label: "Ended", statuses: ["met", "canceled"] },
  all: { label: "All", statuses: [] },
};

// Each column by its heading and the cell it draws (goalCells). User shows only to a sysadmin, whose list holds
// every user's goals.
const COLUMNS = [
  ["Goal", "name"],
  ["User", "user"],
  ["Status", "status"],
  ["Cost", "cost"],
  ["Budget", "budget"],
  ["Issues come from", "source"],
  ["Label", "label"],
  ["Repos", "repos"],
  ["Created", "created"],
] as const;
type Column = (typeof COLUMNS)[number];
// The columns whose names a new user may not know, each with its "i".
const COLUMN_TIPS: Record<string, string> = { Cost: TIPS.cost, Budget: TIPS.budget, "Issues come from": TIPS.issuesFrom, Label: TIPS.label, Repos: TIPS.repos };
const headOf = ([name]: Column): Head => (COLUMN_TIPS[name] ? [name, COLUMN_TIPS[name]] as const : name);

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

// The address with one part set, or dropped for null, and the rest kept: the filter and Only mine stay as they were.
function withParam(was: URLSearchParams, name: string, value: string | null): URLSearchParams {
  const next = new URLSearchParams(was);
  if (value === null) next.delete(name);
  else next.set(name, value);
  return next;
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
  const columns = COLUMNS.filter(([name]) => others || name !== "User");
  const choose = (name: string, value: string | null) => setParams((was) => withParam(was, name, value));
  // Read through the store: a goal that changes shows in place, and one that leaves the filter leaves the list.
  const goals = useReadPages((offset, limit) => api.goals(FILTERS[show].statuses, offset, limit, mine), 50, `goals:${show}:${mine}`, PAGE);
  // With nothing open, the page opens on the goals that were met, so it shows something useful.
  useEffect(() => {
    if (!asked && goals.total === 0) setParams((was) => withParam(was, "show", "met"), { replace: true });
  }, [asked, goals.total, setParams]);

  // j and k move through the goals, Enter opens the one picked.
  const navigate = useNavigate();
  const [sort, setSort] = useState<SortKey>("newest");
  const shown = sortGoals(goals.items.filter((g) => forSystemHealth(g) === system), sort);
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
  const heads = columns.map(headOf);
  const head = pickable
    ? [
        <Checkbox
          key="all"
          aria-label="Select all"
          checked={ids.length === deletable.length}
          indeterminate={!!ids.length && ids.length < deletable.length}
          onChange={(e) => setChecked(e.currentTarget.checked ? deletable.map((g) => g.id) : [])}
        />,
        ...heads,
      ]
    : heads;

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
          <Select
            size="xs"
            w={200}
            aria-label="Sort goals"
            value={sort}
            onChange={(value) => setSort((value as SortKey) ?? "newest")}
            data={[
              { value: "newest", label: "Newest first" },
              { value: "cost", label: "Most expensive first" },
              { value: "used", label: "Most budget used first" },
            ]}
            allowDeselect={false}
          />
          {deleting && goals.total !== null && <DeleteCanceled ids={ids} titles={Object.fromEntries(shown.map((g) => [g.id, goalTitle(g)]))} onChanged={() => setChecked([])} />}
          <Refreshing on={goals.refreshing} />
          {goals.total !== null && !system && <Text size="sm" c="dimmed">{shown.length} of {goals.total - (goals.items.length - shown.length)}</Text>}
        </Group>
      </Group>
      <ErrorAlert error={goals.error} />
      {goals.items.length ? (
        <>
        <RowCards
          table={
            <DataTable head={head} minWidth={980}>
              {shown.map((g, i) => {
                const c = goalCells(g);
                return (
                  <Table.Tr key={g.id} data-picked={picked === i || undefined} bg={picked === i ? "var(--mantine-color-default-hover)" : undefined}>
                    {pickable && <Table.Td>{pick(g)}</Table.Td>}
                    {columns.map(([, cell]) =>
                      cell === "name" ? (
                        <NameCell key={cell}>{c.name}</NameCell>
                      ) : (
                        <Table.Td key={cell} miw={cell === "budget" ? 150 : undefined} data-testid={cell === "cost" || cell === "budget" || cell === "user" ? `${cell}-${g.id}` : undefined}>
                          {c[cell]}
                        </Table.Td>
                      ),
                    )}
                  </Table.Tr>
                );
              })}
            </DataTable>
          }
          cards={shown.map((g, i) => {
            const c = goalCells(g);
            return {
              key: g.id,
              name: pickable && may(g, "delete") ? (
                <Group gap="xs" wrap="nowrap">
                  {pick(g)}
                  {c.name}
                </Group>
              ) : c.name,
              picked: picked === i,
              fields: columns.filter(([, cell]) => cell !== "name").map(([name, cell]) => [name, c[cell]] as [string, ReactNode]),
            };
          })}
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
