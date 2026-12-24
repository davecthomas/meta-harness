import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Anchor, Box, Center, Group, Loader, Paper, Stack, Text, UnstyledButton } from "@mantine/core";
import { api, type ScaleSize, type VmDemand } from "../../api";
import { useData } from "../../data";
import { ErrorAlert, LabelTip, PageHeader, usePageTitle } from "../../components/ui";
import { Refreshing } from "../../components/Refreshing";
import { StatGrid, StatTile } from "../../components/StatTile";
import { StepSlider } from "../../components/StepSlider";
import { bucketLabel } from "../../components/SeriesChart";
import { TASK_SANDBOX_INFO } from "../config/advanced";
import { counted, cssPercent, money, moneyWhole, number, percent } from "../../display";
import { ScaleAutoscale, taskSandboxes } from "./ScaleAutoscale";
import { ScaleChanges } from "./ScaleChanges";
import { ScaleDemand, nextDays } from "./ScaleDemand";
import { ScaleMemory } from "./ScaleMemory";
import { ScaleNow } from "./ScaleNow";
import { ScaleServers } from "./ScaleServers";
import { FIELD_PARAM, LIMIT_FIELD, SIZE_PARAM } from "./scaleLink";

// Scale and cost: how many task sandboxes are in use now, each server and the tasks on it, with the buttons to add and
// remove one (ScaleServers), how Muxxy adds and removes them by itself (ScaleAutoscale), the demand (ScaleDemand), then
// what Muxxy would cost per month and per task on each machine type its main server can run on, and how many runs each
// holds (GET /v1/costs/scale, costs/scale.py). The slider and the rows pick a size to model, which the address keeps and
// which changes nothing. The machine types and their prices are a Configuration kind.

// The name of the slider over the sizes.
const AT_ONCE = "Task sandboxes at once";
const VM_COLOR = "var(--series-1)";
const OTHER_COLOR = "var(--series-2)";
const MONTH = 30.4;

// What the VM alone costs per month at a size, as the services work it out (costs/scale.py a_month).
const vmPerMonth = (size: ScaleSize): number => size.usd_per_hour * 24 * MONTH;

// The change from now, in words: "$833 less per month than now".
function fromNow(picked: number, now: number, said: (n: number) => string, unit: string): string {
  const change = picked - now;
  if (Math.abs(change) < 0.005) return "Same as now";
  return `${said(Math.abs(change))} ${change > 0 ? "more" : "less"} ${unit} than now`;
}

// How the demand Muxxy sizes for would go at a size.
function waits(size: ScaleSize, needed: number): string {
  if (needed <= size.slots) return "All run";
  return `${number(size.slots)} run, ${number(needed - size.slots)} wait`;
}

function DemandTile({ demand, size, now }: { demand: VmDemand; size: ScaleSize; now: ScaleSize | null }) {
  const needed = demand.slots_needed;
  const spare = demand.spare_percent ? ` Muxxy keeps room for that plus ${percent(demand.spare_percent)} spare.` : "";
  return (
    <StatTile
      label="At the demand Muxxy sizes for"
      value={needed ? waits(size, needed) : demand.days_recorded ? "None wanted" : "–"}
      explains={!demand.days_recorded}
      note={
        needed
          ? `${taskSandboxes(needed)} at once${now ? `. Now: ${waits(now, needed).toLowerCase()}` : ""}`
          : demand.days_recorded
            ? undefined
            : "No day's demand is recorded yet."
      }
      info={`The most task sandboxes work wanted for ${counted(demand.minutes, "minute")} in a row on ${number(demand.repeat_days)} of the last ${counted(demand.days_read, "day")}, against how many this size can run.${nextDays(demand)}${spare}`}
    />
  );
}

export function ScalePage() {
  usePageTitle("Scale and cost");
  // Read again each minute, so a deploy's progress shows as it adds and removes servers.
  const { data: found, error, refreshing } = useData(api.costsScale());
  const [address, setAddress] = useSearchParams();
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
  const sizes = found.sizes;
  const nowAt = sizes.findIndex((s) => s.current);
  const picked = sizes.findIndex((s) => s.machine_type === address.get(SIZE_PARAM));
  const at = Math.max(picked >= 0 ? picked : nowAt, 0);
  const pick = (machineType: string) =>
    setAddress((before) => {
      before.set(SIZE_PARAM, machineType);
      return before;
    }, { replace: true });
  const size = sizes[at];
  const now = nowAt >= 0 ? sizes[nowAt] : null;
  // The slider steps through the run slot counts the sizes give, fewest first. Several machine types can give the
  // same count: a step picks the one Muxxy runs on, else the cheapest, and the rows pick any of them.
  const counts = [...new Set(sizes.map((s) => s.slots))];
  const step = (i: number) => {
    const same = sizes.filter((s) => s.slots === counts[i]);
    pick((same.find((s) => s.current) ?? same.reduce((a, b) => (b.per_month < a.per_month ? b : a))).machine_type);
  };
  const widest = Math.max(...sizes.map((s) => s.per_month), 1);
  const other = found.other_per_day * MONTH;
  const span = `${bucketLabel(found.from, "day")} to ${bucketLabel(found.to, "day")}`;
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
      {!size ? (
        <Text c="dimmed">No machine type has a price. Add one in Configuration, Machine prices.</Text>
      ) : (
        <Stack gap="md">
          <Paper withBorder p="md" data-testid="scale-slider">
            <Group justify="space-between" wrap="wrap" gap="xs" mb="sm">
              <Text fw={600} component="div"><LabelTip label={AT_ONCE} named={`About ${AT_ONCE}`} info={TASK_SANDBOX_INFO} /></Text>
              <Text fw={600} data-testid="scale-pick">
                {size.slots} on {size.machine_type}
              </Text>
            </Group>
            <StepSlider
              name={AT_ONCE}
              steps={counts.map((count) => ({ key: String(count), label: `${count}${now?.slots === count ? " now" : ""}` }))}
              value={counts.indexOf(size.slots)}
              onChange={step}
            />
          </Paper>

          <StatGrid data-testid="scale-figures">
            <StatTile
              label="Per month at this size"
              value={moneyWhole(size.per_month)}
              note={now ? fromNow(size.per_month, now.per_month, moneyWhole, "per month") : undefined}
              info="The last 7 full days' AI and Google Cloud cost per day apart from Compute Engine, plus this machine's price for a day, times 30.4."
            />
            <StatTile
              label="Per task at this size"
              value={size.per_task === null ? "–" : money(size.per_task)}
              explains={size.per_task === null}
              note={
                size.per_task === null
                  ? "No task's pull request merged in these days."
                  : now?.per_task != null
                    ? fromNow(size.per_task, now.per_task, money, "per task")
                    : undefined
              }
              info="This size's cost for the 7 days, divided by the tasks whose pull request merged in them."
            />
            {found.demand && <DemandTile demand={found.demand} size={size} now={now} />}
          </StatGrid>

          <Paper withBorder p="md" data-testid="scale-sizes">
            <Group justify="space-between" wrap="wrap" gap="xs" mb="sm">
              <Text fw={650}>Per month, by size</Text>
              <Group gap="md">
                <Group gap={6}><Swatch color={VM_COLOR} /><Text size="sm" c="dimmed">Server</Text></Group>
                <Group gap={6}><Swatch color={OTHER_COLOR} /><Text size="sm" c="dimmed">AI and other cloud</Text></Group>
              </Group>
            </Group>
            <Stack gap={6}>
              {sizes.map((s, i) => (
                <UnstyledButton
                  key={s.machine_type}
                  aria-pressed={i === at}
                  onClick={() => pick(s.machine_type)}
                  data-size={s.machine_type}
                  className="mh-scale-size"
                  style={{
                    gap: "var(--mantine-spacing-md)",
                    alignItems: "center",
                    padding: "8px 10px",
                    borderRadius: 8,
                    border: `1px solid ${i === at ? "var(--mantine-primary-color-filled)" : "transparent"}`,
                    background: i === at ? "var(--mantine-color-default-hover)" : undefined,
                    opacity: i === at ? 1 : 0.55,
                  }}
                >
                  <span>
                    <Text fw={600} span>{taskSandboxes(s.slots)}</Text>
                    {s.current && <Text span>, now</Text>}
                    <Text size="sm" c="dimmed">{s.machine_type}</Text>
                  </span>
                  <span style={{ display: "flex", gap: 2, height: 22 }}>
                    <span title={`Server ${moneyWhole(vmPerMonth(s))} per month`} style={{ width: cssPercent((vmPerMonth(s) / widest) * 100), background: VM_COLOR }} />
                    <span title={`AI and other cloud ${moneyWhole(other)} per month`} style={{ width: cssPercent((other / widest) * 100), background: OTHER_COLOR, borderRadius: "0 4px 4px 0" }} />
                  </span>
                  <span style={{ textAlign: "right", fontVariantNumeric: "tabular-nums" }}>
                    <Text>{moneyWhole(s.per_month)} per month</Text>
                    <Text size="sm" c="dimmed">{s.per_task === null ? "No cost per task" : `${money(s.per_task)} per task`}</Text>
                  </span>
                </UnstyledButton>
              ))}
            </Stack>
          </Paper>

          <Text size="sm" c="dimmed" data-testid="scale-basis">
            From {span}: {found.delivered === null ? "" : `${found.delivered} ${found.delivered === 1 ? "task" : "tasks"} merged, `}
            {money(found.ai_usd)} of AI
            {found.cloud_connected
              ? ` and ${money(found.cloud_usd)} of Google Cloud, ${money(found.compute_engine_usd)} of it Compute Engine`
              : ". Google Cloud is not connected, so the model counts AI alone"}
            .{found.delivered === null && " The merged tasks could not be read."}{" "}
            Machine prices for {found.region} come from{" "}
            <Anchor component={Link} to="/config?kind=machine_prices" size="sm">Configuration, Machine prices</Anchor>.
          </Text>
        </Stack>
      )}
      {!!found.resizes?.length && <Box mt="md"><ScaleChanges changes={found.resizes} /></Box>}
    </>
  );
}

function Swatch({ color }: { color: string }) {
  return <span style={{ display: "inline-block", width: 10, height: 10, borderRadius: 2, background: color }} />;
}
