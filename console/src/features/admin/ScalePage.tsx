import { useState } from "react";
import { Link } from "react-router-dom";
import { Anchor, Group, Paper, Slider, Stack, Text, UnstyledButton } from "@mantine/core";
import { api, type ScaleSize } from "../../api";
import { useData } from "../../data";
import { ErrorAlert, PageHeader, usePageTitle, when } from "../../components/ui";
import { StatGrid, StatTile } from "../../components/StatTile";
import { bucketLabel, usd } from "../performance/CostChart";

// Scale and cost: what Muxxy would cost per month and per task on each machine type its VM can run on, and how many
// runs each holds (GET /v1/costs/scale, costs/scale.py). The slider and the rows pick a size to model, and nothing
// changes on the VM. The machine types and their prices are a Configuration kind.

const VM_COLOR = "var(--series-1)";
const OTHER_COLOR = "var(--series-2)";
const MONTH = 30.4;

const dollars = (n: number) => `$${Math.round(n).toLocaleString("en-US")}`;

// The change from now, in words: "$833 less per month than now".
function fromNow(picked: number, now: number, said: (n: number) => string, unit: string): string {
  const change = picked - now;
  if (Math.abs(change) < 0.005) return "Same as now";
  return `${said(Math.abs(change))} ${change > 0 ? "more" : "less"} ${unit} than now`;
}

// How the busiest moment of the week would have gone at a size.
function waits(size: ScaleSize, busiest: number): string {
  if (size.waits === 0) return "All run";
  return `${busiest - size.waits} run, ${size.waits} wait`;
}

export function ScalePage() {
  usePageTitle("Scale and cost");
  const { data: found, error } = useData("costs-scale", () => api.costsScale());
  const [picked, setPicked] = useState<number | null>(null);
  if (!found) return <><PageHeader title="Scale and cost" />{error && <ErrorAlert error={error} />}</>;
  const sizes = found.sizes;
  const nowAt = sizes.findIndex((s) => s.current);
  const at = picked ?? (nowAt >= 0 ? nowAt : 0);
  const size = sizes[at];
  const now = nowAt >= 0 ? sizes[nowAt] : null;
  const busiest = found.busiest?.tasks ?? 0;
  const widest = Math.max(...sizes.map((s) => s.per_month), 1);
  const other = found.other_per_day * MONTH;
  const span = `${bucketLabel(found.from, "day")} to ${bucketLabel(found.to, "day")}`;
  return (
    <>
      <PageHeader title="Scale and cost" />
      <ErrorAlert error={error} />
      {!size ? (
        <Text c="dimmed">No machine type has a price. Add one in Configuration, Machine prices.</Text>
      ) : (
        <Stack gap="md">
          <Paper withBorder p="md" data-testid="scale-slider">
            <Group justify="space-between" wrap="wrap" gap="xs" mb="sm">
              <Text fw={600} id="run-slots">Run slots</Text>
              <Text fw={600} data-testid="scale-pick">
                {size.slots} on {size.machine_type}: {size.user_slots} for users, {found.system_slots} for System health
              </Text>
            </Group>
            <Slider
              aria-labelledby="run-slots"
              min={0}
              max={Math.max(sizes.length - 1, 1)}
              step={1}
              value={at}
              onChange={setPicked}
              label={null}
              restrictToMarks
              marks={sizes.map((s, i) => ({ value: i, label: `${s.slots}${s.current ? " now" : ""}` }))}
              mb="lg"
            />
          </Paper>

          <StatGrid data-testid="scale-figures">
            <StatTile
              label="Per month at this size"
              value={dollars(size.per_month)}
              note={now ? fromNow(size.per_month, now.per_month, dollars, "per month") : undefined}
              info="The last 7 days' AI and Google Cloud cost per day, less the VM, plus this machine's price for a day, times 30.4."
            />
            <StatTile
              label="Per task at this size"
              value={size.per_task === null ? "–" : usd(size.per_task)}
              explains={size.per_task === null}
              note={
                size.per_task === null
                  ? "No task's pull request merged in these days."
                  : now?.per_task != null
                    ? fromNow(size.per_task, now.per_task, usd, "per task")
                    : undefined
              }
              info="This size's cost for the 7 days, divided by the tasks whose pull request merged in them."
            />
            <StatTile
              label="At the week's busiest hour"
              value={found.busiest ? waits(size, busiest) : "None ran"}
              note={
                found.busiest
                  ? `${busiest} ${busiest === 1 ? "task" : "tasks"} at once, ${when(found.busiest.at)}${now ? `. Now: ${waits(now, busiest).toLowerCase()}` : ""}`
                  : undefined
              }
              info="The most user tasks that ran at once in the 7 days, against this size's slots for users. System health's own tasks run in slots of their own."
            />
          </StatGrid>

          <Paper withBorder p="md" data-testid="scale-sizes">
            <Group justify="space-between" wrap="wrap" gap="xs" mb="sm">
              <Text fw={650}>Per month, by size</Text>
              <Group gap="md">
                <Group gap={6}><Swatch color={VM_COLOR} /><Text size="sm" c="dimmed">VM</Text></Group>
                <Group gap={6}><Swatch color={OTHER_COLOR} /><Text size="sm" c="dimmed">AI and other cloud</Text></Group>
              </Group>
            </Group>
            <Stack gap={6}>
              {sizes.map((s, i) => (
                <UnstyledButton
                  key={s.machine_type}
                  aria-pressed={i === at}
                  onClick={() => setPicked(i)}
                  data-size={s.machine_type}
                  style={{
                    display: "grid",
                    gridTemplateColumns: "minmax(9rem, 12rem) minmax(0, 1fr) minmax(9rem, 11rem)",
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
                    <Text fw={600} span>{s.slots} slots</Text>
                    {s.current && <Text span>, now</Text>}
                    <Text size="sm" c="dimmed">{s.machine_type}</Text>
                  </span>
                  <span style={{ display: "flex", gap: 2, height: 22 }}>
                    <span title={`VM ${dollars(s.vm_per_day * MONTH)} per month`} style={{ width: `${((s.vm_per_day * MONTH) / widest) * 100}%`, background: VM_COLOR }} />
                    <span title={`AI and other cloud ${dollars(other)} per month`} style={{ width: `${(other / widest) * 100}%`, background: OTHER_COLOR, borderRadius: "0 4px 4px 0" }} />
                  </span>
                  <span style={{ textAlign: "right", fontVariantNumeric: "tabular-nums" }}>
                    <Text>{dollars(s.per_month)} per month</Text>
                    <Text size="sm" c="dimmed">{s.per_task === null ? "No cost per task" : `${usd(s.per_task)} per task`}</Text>
                  </span>
                </UnstyledButton>
              ))}
            </Stack>
          </Paper>

          <Text size="sm" c="dimmed" data-testid="scale-basis">
            From {span}: {found.delivered === null ? "" : `${found.delivered} ${found.delivered === 1 ? "task" : "tasks"} merged, `}
            {usd(found.ai_usd)} of AI{found.cloud_connected ? ` and ${usd(found.cloud_usd)} of Google Cloud` : ". Google Cloud is not connected, so the model counts AI alone"}.
            {found.delivered === null && " The merged tasks could not be read."}
            {found.unpriced.length > 0 && ` ${found.unpriced.join(" and ")} has no price, so its days count no VM cost.`}{" "}
            Machine prices for {found.region} come from{" "}
            <Anchor component={Link} to="/config?kind=machine_prices" size="sm">Configuration, Machine prices</Anchor>.
          </Text>
        </Stack>
      )}
    </>
  );
}

function Swatch({ color }: { color: string }) {
  return <span style={{ display: "inline-block", width: 10, height: 10, borderRadius: 2, background: color }} />;
}
