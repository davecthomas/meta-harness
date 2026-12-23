import { Button, Group, Paper, Stack, Text } from "@mantine/core";
import type { VmDemand, VmPlan } from "../../api";
import { counted, monthDay, number } from "../../display";

// The size of VM the work's demand calls for, in a sentence from the plan the planner keeps (costs/sizing.py), and a
// button that picks that size on the page. It works nothing out: the plan says which case holds.

export function ScalePlan({ plan, demand, onPick }: { plan: VmPlan | null; demand: VmDemand; onPick?: (machineType: string) => void }) {
  const moves = plan?.case === "larger" || plan?.case === "smaller";
  return (
    <Paper withBorder p="md" data-testid="scale-plan">
      <Group justify="space-between" align="center" wrap="wrap" gap="md">
        <Stack gap={4} style={{ flex: "1 1 20rem" }}>
          <Text fw={650}>What Muxxy would do</Text>
          <Text data-testid="scale-plan-said">{plan ? planSaid(plan) : nothingYet(demand)}</Text>
        </Stack>
        {moves && onPick && <Button variant="default" onClick={() => onPick(plan.machine_type)}>Pick {plan.machine_type}</Button>}
      </Group>
    </Paper>
  );
}

function nothingYet(demand: VmDemand): string {
  return demand.days_recorded ? "Muxxy has not worked out a size yet." : "Muxxy has no record of demand yet.";
}

export function planSaid(plan: VmPlan): string {
  const slots = plan.runs?.slots ?? null;
  const holds = slots === null ? "" : ` The VM holds ${number(slots)}.`;
  const wanted = `${demandSaid(plan, slots)}.${nextDaysSaid(plan, slots)}${holds}`;
  switch (plan.case) {
    case "keep":
      return slots !== null && plan.slots_needed > slots
        ? `${wanted} No size in Machine prices holds more, so Muxxy would keep ${plan.machine_type}.`
        : `${wanted} Muxxy would keep ${plan.machine_type}.`;
    case "larger":
    case "smaller":
      return `${wanted} Muxxy would move it to ${plan.machine_type}.`;
    case "later":
      return `${demandSaid(plan, slots, false)}.${nextDaysSaid(plan, slots)} Muxxy would move the VM to ${plan.later_machine_type} once it has ${counted(plan.days_read, "day")} of records. It has ${number(plan.days_recorded)}.`;
    default:
      return `${wanted} Muxxy would pick ${plan.machine_type}.`;
  }
}

// The sandboxes the work wanted, as the needs list says it (planner/actions.py demand_said): a level the VM cannot
// hold with its days, else the most it wanted. "At most" would be untrue of a level some days passed, too few of them
// for the rule. span: whether to name the days read, which are those with a record while some have none.
function demandSaid(plan: VmPlan, slots: number | null, span = true): string {
  const needed = plan.slots_needed;
  const sandboxes = counted(needed, "sandbox", "sandboxes");
  const minutes = counted(plan.minutes, "minute");
  const all = plan.days_recorded >= plan.days_read;
  const read = !span ? "" : all ? ` of the last ${number(plan.days_read)}` : ` of the ${number(plan.days_recorded)} recorded`;
  const above = plan.days_above;
  if (!needed) {
    if (above) return `Work wanted a sandbox for ${minutes} in a row on only ${counted(above, "day")}${read}`;
    const days = !span ? "" : all ? ` in the last ${counted(plan.days_read, "day")}` : ` on the ${counted(plan.days_recorded, "day")} recorded`;
    return `Work wanted no sandbox for ${minutes} in a row${days}`;
  }
  if (slots === null || needed > slots) return `Work wanted ${sandboxes} for ${minutes} on ${listed(plan.days.map((d) => monthDay(d.day)))}`;
  if (above) return `Work wanted more than ${sandboxes} on only ${counted(above, "day")}${read}`;
  return `Work wanted at most ${sandboxes}${span ? ` on ${counted(plan.repeat_days, "day")}${read}` : ""}`;
}

// The sentence after demandSaid's when the days it counts are more than the rule counts, since some are next to each
// other: two days in a row may be one burst (planner/actions.py next_days_said).
function nextDaysSaid(plan: VmPlan, slots: number | null): string {
  if (slots === null || plan.slots_needed > slots || plan.days_above === plan.counted_above) return "";
  return ` Those days count as ${counted(plan.counted_above, "day")}, since ${plan.days_above === 2 ? "they" : "some"} are next to each other.`;
}

// "Dec 4", "Dec 4 and Dec 10", "Dec 4, Dec 6 and Dec 10".
function listed(names: string[]): string {
  return names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}
