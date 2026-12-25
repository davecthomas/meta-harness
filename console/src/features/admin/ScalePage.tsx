import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Anchor, Box, Center, Group, Loader, Paper, Stack, Text, UnstyledButton } from "@mantine/core";
import { api, type Scale, type ServersCost, type ServersModel, type VmDemand } from "../../api";
import { useData } from "../../data";
import { ErrorAlert, LabelTip, PageHeader, usePageTitle } from "../../components/ui";
import { Refreshing } from "../../components/Refreshing";
import { StatGrid, StatTile } from "../../components/StatTile";
import { StepSlider } from "../../components/StepSlider";
import { bucketLabel } from "../../components/SeriesChart";
import { counted, cssPercent, money, moneyWhole, number, percent } from "../../display";
import { ScaleAutoscale, taskSandboxes } from "./ScaleAutoscale";
import { ScaleChanges } from "./ScaleChanges";
import { ScaleDemand, nextDays } from "./ScaleDemand";
import { ScaleMemory } from "./ScaleMemory";
import { ScaleNow } from "./ScaleNow";
import { ScaleServers } from "./ScaleServers";
import { FIELD_PARAM, LIMIT_FIELD, SERVERS_PARAM } from "./scaleLink";

// Scale and cost: how many task sandboxes are in use now, each server and the tasks on it, with the buttons to add and
// remove one (ScaleServers), how Muxxy adds and removes them by itself (ScaleAutoscale), the demand (ScaleDemand), then
// what Muxxy would cost per month and per task with each number of added servers the limit allows, and how many task
// sandboxes they run (GET /v1/costs/scale, costs/scale.py). The slider and the rows pick a number to model, which the
// address keeps and which changes nothing. The services work out every cost. This only shows it.

// The name of the slider over the numbers of added servers.
const ADDED = "Added servers";
const ADDED_INFO = "Servers that hold only task sandboxes. The slider shows what another number would cost, and changes nothing.";
const NO_TASK_MERGED = "No task's pull request merged in these days.";
const SERVERS_COLOR = "var(--series-1)";
const OTHER_COLOR = "var(--series-2)";

// The change from now, in words: "$833 less per month than now".
function fromNow(picked: number, now: number, said: (n: number) => string, unit: string): string {
  const change = picked - now;
  if (Math.abs(change) < 0.005) return "Same as now";
  return `${said(Math.abs(change))} ${change > 0 ? "more" : "less"} ${unit} than now`;
}

// A number of added servers and what all the servers run: "1 added server, 19 task sandboxes".
const servesSaid = (row: ServersCost): string => `${counted(row.servers, "added server")}, ${taskSandboxes(row.slots)}`;

// How the demand Muxxy sizes for would go with a number of servers.
function waits(row: ServersCost, needed: number): string {
  if (needed <= row.slots) return "All run";
  return `${number(row.slots)} run, ${number(needed - row.slots)} wait`;
}

function DemandTile({ demand, row, now }: { demand: VmDemand; row: ServersCost; now: ServersCost }) {
  const needed = demand.slots_needed;
  const spare = demand.spare_percent ? ` Muxxy keeps room for that plus ${percent(demand.spare_percent)} spare.` : "";
  return (
    <StatTile
      label="At the demand Muxxy sizes for"
      value={needed ? waits(row, needed) : demand.days_recorded ? "None wanted" : "–"}
      explains={!demand.days_recorded}
      note={
        needed
          ? `${taskSandboxes(needed)} at once. Now: ${waits(now, needed).toLowerCase()}`
          : demand.days_recorded
            ? undefined
            : "No day's demand is recorded yet."
      }
      info={`The most task sandboxes work wanted for ${counted(demand.minutes, "minute")} in a row on ${number(demand.repeat_days)} of the last ${counted(demand.days_read, "day")}, against how many these servers run.${nextDays(demand)}${spare}`}
    />
  );
}

export function ScalePage() {
  usePageTitle("Scale and cost");
  // Read again each minute, so a deploy's progress shows as it adds and removes servers.
  const { data: found, error, refreshing } = useData(api.costsScale());
  const [address] = useSearchParams();
  // Why GitHub started no deploy for the last press that asked for one, "" when it did.
  const [unstarted, setUnstarted] = useState("");
  // How many times the limit's field was asked for: by the link that opened the page, and by Change the limit.
  const [opens, setOpens] = useState(address.get(FIELD_PARAM) === LIMIT_FIELD ? 1 : 0);
  if (!found)
    return (
      <>
        <PageHeader title="Scale and cost" />
        {error ? <ErrorAlert error={error} /> : <Center h={240}><Loader /></Center>}
      </>
    );
  return (
    <>
      <PageHeader title="Scale and cost" actions={<Refreshing on={refreshing} />} />
      <ErrorAlert error={error} />
      <Stack gap="md" mb="md">
        <ScaleNow />
        <ScaleServers autoscale={found.autoscale} onStarted={setUnstarted} onChangeLimit={() => setOpens((times) => times + 1)} />
        {found.autoscale && <ScaleAutoscale autoscale={found.autoscale} deploysUrl={found.deploys_url} unstarted={unstarted} onStarted={setUnstarted} opens={opens} />}
        {found.demand && (
          <>
            {found.demand.days_recorded > 0 && <ScaleDemand demand={found.demand} />}
            {found.memory && <ScaleMemory memory={found.memory} days={found.demand.days_read} />}
          </>
        )}
      </Stack>
      {found.by_servers && <CostModel model={found.by_servers} basis={found} />}
      {!!found.resizes?.length && <Box mt="md"><ScaleChanges changes={found.resizes} /></Box>}
    </>
  );
}

// What Muxxy costs with each number of added servers. basis: the days and the costs the model is made of.
function CostModel({ model, basis }: { model: ServersModel; basis: Scale }) {
  const [address, setAddress] = useSearchParams();
  const { rows, now, pick: muxxys } = model;
  const prices = <Anchor component={Link} to="/config?kind=machine_prices" size="sm">Configuration, Machine prices</Anchor>;
  if (!rows.length || !now)
    return <Text c="dimmed" data-testid="scale-unpriced">Machine prices has no price for {model.unpriced}. To see what the servers cost, add it in {prices}.</Text>;
  const nowAt = rows.findIndex((row) => row.servers === now.servers);
  const picked = rows.findIndex((row) => String(row.servers) === address.get(SERVERS_PARAM));
  // The servers there are when the address names no number the limit allows, or the most it allows when they are more.
  const at = picked >= 0 ? picked : nowAt >= 0 ? nowAt : rows.length - 1;
  const row = rows[at];
  const pick = (i: number) =>
    setAddress((before) => {
      before.set(SERVERS_PARAM, String(rows[i].servers));
      return before;
    }, { replace: true });
  const widest = Math.max(...rows.map((r) => r.per_month), 1);
  return (
    <Stack gap="md">
      <Paper withBorder p="md" data-testid="scale-slider">
        <Group justify="space-between" wrap="wrap" gap="xs" mb="sm">
          <Text fw={600} component="div"><LabelTip label={ADDED} named={`About ${ADDED}`} info={ADDED_INFO} /></Text>
          <Text fw={600} data-testid="scale-pick">{servesSaid(row)}</Text>
        </Group>
        <StepSlider
          name={ADDED}
          steps={rows.map((r, i) => ({ key: String(r.servers), label: `${number(r.servers)}${i === nowAt ? " now" : ""}` }))}
          value={at}
          disabled={rows.length < 2}
          onChange={pick}
        />
      </Paper>

      <StatGrid data-testid="scale-figures">
        <StatTile
          label="Per month with these servers"
          value={moneyWhole(row.per_month)}
          note={fromNow(row.per_month, now.per_month, moneyWhole, "per month")}
          info="The last 7 full days' AI and Google Cloud cost per day apart from Compute Engine, times 30.4, plus the servers. Each server costs its machine and its disk, at the prices in Machine prices."
        />
        <StatTile
          label="Per task with these servers"
          value={row.per_task === null ? "–" : money(row.per_task)}
          explains={row.per_task === null}
          note={row.per_task === null || now.per_task === null ? NO_TASK_MERGED : fromNow(row.per_task, now.per_task, money, "per task")}
          info="What 7 days with these servers cost, divided by the tasks whose pull request merged in those days."
        />
        {basis.demand && <DemandTile demand={basis.demand} row={row} now={now} />}
      </StatGrid>

      <Paper withBorder p="md" data-testid="scale-costs">
        <Group justify="space-between" wrap="wrap" gap="xs" mb="sm">
          <Text fw={650}>Per month, by added servers</Text>
          <Group gap="md">
            <Group gap={6}><Swatch color={SERVERS_COLOR} /><Text size="sm" c="dimmed">Servers</Text></Group>
            <Group gap={6}><Swatch color={OTHER_COLOR} /><Text size="sm" c="dimmed">AI and other cloud</Text></Group>
          </Group>
        </Group>
        <Stack gap={6}>
          {rows.map((r, i) => {
            const marks = [i === nowAt && "now", r.servers === muxxys && "Muxxy's pick"].filter(Boolean).join(", ");
            return (
              <UnstyledButton
                key={r.servers}
                aria-pressed={i === at}
                onClick={() => pick(i)}
                data-servers={r.servers}
                className="mh-scale-servers"
                style={{
                  gap: "var(--mantine-spacing-md)",
                  alignItems: "center",
                  padding: "8px 10px",
                  borderRadius: 8,
                  border: `1px solid ${i === at ? "var(--mantine-primary-color-filled)" : "transparent"}`,
                  background: i === at ? "var(--mantine-color-default-hover)" : undefined,
                }}
              >
                <span>
                  <Text fw={600}>{servesSaid(r)}</Text>
                  {marks && <Text size="sm">{marks[0].toUpperCase() + marks.slice(1)}</Text>}
                </span>
                <span style={{ display: "flex", gap: 2, height: 22, opacity: i === at ? 1 : 0.55 }}>
                  <span title={`Servers ${moneyWhole(r.servers_per_month)} per month`} style={{ width: cssPercent((r.servers_per_month / widest) * 100), background: SERVERS_COLOR }} />
                  <span title={`AI and other cloud ${moneyWhole(model.other_per_month)} per month`} style={{ width: cssPercent((model.other_per_month / widest) * 100), background: OTHER_COLOR, borderRadius: "0 4px 4px 0" }} />
                </span>
                <span style={{ textAlign: "right", fontVariantNumeric: "tabular-nums" }}>
                  <Text>{moneyWhole(r.per_month)} per month</Text>
                  <Text size="sm" c="dimmed">{r.per_task === null ? "No cost per task" : `${money(r.per_task)} per task`}</Text>
                </span>
              </UnstyledButton>
            );
          })}
        </Stack>
      </Paper>

      <Text size="sm" c="dimmed" data-testid="scale-basis">
        From {bucketLabel(basis.from, "day")} to {bucketLabel(basis.to, "day")}: {basis.delivered === null ? "" : `${counted(basis.delivered, "task")} merged, `}
        {money(basis.ai_usd)} of AI
        {basis.cloud_connected
          ? ` and ${money(basis.cloud_usd)} of Google Cloud, ${money(basis.compute_engine_usd)} of it Compute Engine`
          : ". Google Cloud is not connected, so the model counts AI alone"}
        .{basis.delivered === null && " The merged tasks could not be read."}{" "}
        Machine prices for {basis.region} come from {prices}.
      </Text>
    </Stack>
  );
}

function Swatch({ color }: { color: string }) {
  return <span style={{ display: "inline-block", width: 10, height: 10, borderRadius: 2, background: color }} />;
}
