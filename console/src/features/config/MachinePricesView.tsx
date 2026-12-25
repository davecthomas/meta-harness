import { Button, Group, Stack, Table, Text } from "@mantine/core";
import { IconPlus, IconTrash } from "@tabler/icons-react";
import { InlineField } from "../../components/InlineField";
import { DataTable, Facts } from "../../components/ui";
import { changed, type Staging } from "./ConfigViews";
import { decimal, moneyAsSet } from "../../display";

// Machine prices: the machine types Muxxy's servers can run on and what each costs per hour, and what their disks cost
// (config/machine_prices.json, costs/scale.py). Scale and cost works out what a server holds and costs from them.

export const MAX_MACHINES = 20;

// The disk price's key in the document (costs/scale.py DISK_KEY), and what stands for it when it is not set (DISK_USD).
const DISK_KEY = "disk_usd_per_gb_month";
const DISK_LABEL = "Disk, per GB per month";
export const DISK_LIST_PRICE = "0.10";

type Machine = { machine_type?: string; vcpus?: number; memory_gib?: number; usd_per_hour?: string };

export function MachinePricesView({ staging: s }: { staging: Staging }) {
  const machines: Machine[] = Array.isArray(s.document.machines) ? s.document.machines : [];
  const region = typeof s.document.region === "string" ? s.document.region : "";
  const diskPrice = s.document[DISK_KEY] === undefined || s.document[DISK_KEY] === "" ? null : (s.document[DISK_KEY] as string | number);
  const put = (at: number, change: Machine) => s.stage(["machines"], machines.map((m, i) => (i === at ? { ...m, ...change } : m)));
  const add = () => s.stage(["machines"], [...machines, { machine_type: "", vcpus: 8, memory_gib: 64, usd_per_hour: "0.0000" }]);
  return (
    <Stack gap="md" data-testid="machine-prices">
      <Facts
        items={[
          [
            "Region",
            <InlineField
              kind="text"
              label="Region"
              value={region}
              changed={changed(s, ["region"])}
              reasons={s.reasons("region")}
              readOnly={s.readOnly}
              onCommit={(v) => s.stage(["region"], v.trim())}
            />,
            "The Google Cloud region these prices are for, such as us-central1.",
          ],
          [
            DISK_LABEL,
            <InlineField
              kind="number"
              label={DISK_LABEL}
              value={diskPrice === null ? null : Number(diskPrice)}
              min={0}
              decimalScale={4}
              unit="dollars"
              allowEmpty
              display={<Text size="sm">{diskPrice === null ? `${moneyAsSet(DISK_LIST_PRICE)}, the default` : moneyAsSet(diskPrice)}</Text>}
              changed={changed(s, [DISK_KEY])}
              reasons={s.reasons(DISK_KEY)}
              readOnly={s.readOnly}
              onCommit={(v) => s.stage([DISK_KEY], v === null ? undefined : String(v))}
            />,
            "What Google Cloud charges for a server's disk. Each server for task sandboxes has 150 GB.",
          ],
        ]}
      />
      <DataTable head={["Machine type", "CPUs", "Memory", "Price per hour", ""]} minWidth={640}>
        {machines.map((m, at) => {
          const place = `machines.${at + 1}`;
          const name = m.machine_type || `Machine ${at + 1}`;
          return (
            <Table.Tr key={at} data-testid="machine-entry">
              <Table.Td>
                <InlineField
                  kind="text"
                  label={`Machine type of ${name}`}
                  value={m.machine_type ?? ""}
                  changed={changed(s, ["machines", at, "machine_type"])}
                  reasons={[...s.reasons(`${place}.machine_type`), ...s.reasons(place)]}
                  readOnly={s.readOnly}
                  onCommit={(v) => put(at, { machine_type: v.trim() })}
                />
              </Table.Td>
              <Table.Td>
                <InlineField
                  kind="number"
                  label={`CPUs of ${name}`}
                  value={m.vcpus ?? null}
                  min={1}
                  decimalScale={0}
                  changed={changed(s, ["machines", at, "vcpus"])}
                  reasons={s.reasons(`${place}.vcpus`)}
                  readOnly={s.readOnly}
                  onCommit={(v) => put(at, { vcpus: v === null ? undefined : Math.round(v) })}
                />
              </Table.Td>
              <Table.Td>
                <InlineField
                  kind="number"
                  label={`Memory of ${name}`}
                  value={m.memory_gib ?? null}
                  min={1}
                  decimalScale={0}
                  display={<Text size="sm">{m.memory_gib ? `${m.memory_gib} GiB` : "Not set"}</Text>}
                  changed={changed(s, ["machines", at, "memory_gib"])}
                  reasons={s.reasons(`${place}.memory_gib`)}
                  readOnly={s.readOnly}
                  onCommit={(v) => put(at, { memory_gib: v === null ? undefined : Math.round(v) })}
                />
              </Table.Td>
              <Table.Td>
                <InlineField
                  kind="number"
                  label={`Price per hour of ${name}`}
                  value={m.usd_per_hour === undefined || m.usd_per_hour === "" ? null : Number(m.usd_per_hour)}
                  min={0}
                  decimalScale={4}
                  unit="dollars"
                  display={<Text size="sm">{m.usd_per_hour ? `${moneyAsSet(m.usd_per_hour)} per hour` : "Not set"}</Text>}
                  changed={changed(s, ["machines", at, "usd_per_hour"])}
                  reasons={s.reasons(`${place}.usd_per_hour`)}
                  readOnly={s.readOnly}
                  onCommit={(v) => put(at, { usd_per_hour: v === null ? undefined : decimal(v, 4) })}
                />
              </Table.Td>
              <Table.Td>
                {!s.readOnly && machines.length > 1 && (
                  <Button
                    size="compact-sm"
                    color="red"
                    variant="light"
                    leftSection={<IconTrash size={14} />}
                    aria-label={`Remove ${name}`}
                    onClick={() => s.stage(["machines"], machines.filter((_, i) => i !== at))}
                  >
                    Remove
                  </Button>
                )}
              </Table.Td>
            </Table.Tr>
          );
        })}
      </DataTable>
      {!s.readOnly && machines.length < MAX_MACHINES && (
        <Group>
          <Button variant="default" leftSection={<IconPlus size={14} />} onClick={add}>
            Add a machine type
          </Button>
        </Group>
      )}
    </Stack>
  );
}
