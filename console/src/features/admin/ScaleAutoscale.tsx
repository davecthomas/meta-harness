import { useEffect, useRef, useState, type ReactNode } from "react";
import { Anchor, Button, Group, Loader, Paper, Stack, Text } from "@mantine/core";
import { api, type AutoscaleStanding, type SizeRestart, type VmDemand, type VmPlan } from "../../api";
import type { Run } from "../../action";
import { ActionButton } from "../../components/ActionButton";
import { CommandButton } from "../../components/CommandButton";
import { InlineField } from "../../components/InlineField";
import { PickedName } from "../../components/PickedName";
import { StateLabel } from "../../components/StateLabel";
import { ErrorAlert, Facts } from "../../components/ui";
import { useData } from "../../data";
import { counted, monthDay, moneyWhole, number, time } from "../../display";
import { advancedSetting, emptiedHint } from "../config/advanced";
import { SCALE } from "./scaleCommands";
import { spareSaid, withSpare } from "./ScaleDemand";

// Auto-scaling: whether Muxxy moves the VM to the size its work needs, between which sizes and what each costs, and where
// the next move stands, with the button that state has. The sentences work nothing out: the plan says what the work
// wanted (costs/sizing.py), and `autoscale` the sizes and why Muxxy has not moved (costs/autoscale.py). field: the
// setting a link opened.

export function ScaleAutoscale({ autoscale, plan, demand, listed, deploysUrl, field, onPick }: {
  autoscale: AutoscaleStanding;
  plan: VmPlan | null;
  demand: VmDemand;
  // The machine types in Machine prices.
  listed: string[];
  deploysUrl: string;
  field: string | null;
  onPick?: (machineType: string) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (field) box.current?.scrollIntoView?.({ block: "center" });
  }, [field]);
  const { waits, machine_type: target } = autoscale;
  // Why GitHub started no deploy for the last press here, "" when it did.
  const [unstarted, setUnstarted] = useState("");
  const pressed = (answer: SizeRestart) => setUnstarted(answer.why);
  const runs = plan?.runs?.machine_type;
  const waiting = waits === "quiet" || waits === "next_deploy";
  const range = rangeSaid(autoscale);
  return (
    <Paper withBorder p="md" ref={box} data-testid="scale-autoscale">
      <Stack gap="sm">
        <Text fw={650}>Auto-scaling</Text>
        <AutoscaleFields field={field} autoscale={autoscale} />
        {range && <Text data-testid="scale-autoscale-range">{range}</Text>}
        <Group justify="space-between" align="center" wrap="wrap" gap="md">
          <Stack gap={4} style={{ flex: "1 1 20rem" }}>
            <Text data-testid="scale-autoscale-said">{autoscaleSaid(autoscale, plan, demand, listed)}</Text>
            {unstarted && waits === "next_deploy" && <StateLabel state="attention" testId="scale-unstarted">GitHub did not start a deploy: {unstarted}</StateLabel>}
            {(waits === "deploy" || waits === "failed" || unstarted) && deploysUrl && (
              <Anchor href={deploysUrl} target="_blank" rel="noreferrer" size="sm">Deploys on GitHub</Anchor>
            )}
          </Stack>
          <Group gap="sm">
            {waiting && target && <CommandButton command={SCALE.move_now} given={{ machine_type: target }} doing="Asking…" onDone={pressed} />}
            {/* Asking for the size the VM runs cancels Muxxy's ask and turns auto-scaling off (costs/restart.py). */}
            {waiting && runs && <ActionButton variant="default" doing="Asking…" run={(run) => run(api.costsRestart(runs))}>Stay on {runs}</ActionButton>}
            {waits === "failed" && target && <CommandButton command={SCALE.try_again} given={{ machine_type: target }} doing="Asking…" onDone={pressed} />}
            {waits === "off" && target && onPick && <Button variant="default" onClick={() => onPick(target)}>Pick {target}</Button>}
          </Group>
        </Group>
      </Stack>
    </Paper>
  );
}

// What the version history says of a value saved here.
export const SAVED_HERE = "Changed on Scale and cost";

// The switch and the two sizes, which are Advanced settings: each saves as it is committed, as a version of them. An
// empty size names the one that stands for it, once the page has read the sizes with none set there.
function AutoscaleFields({ field, autoscale }: { field: string | null; autoscale: AutoscaleStanding }) {
  const kinds = useData(api.configKinds());
  const saved = useData(api.config("advanced"));
  const document = saved.data?.document;
  if (!document || !kinds.data) {
    const error = saved.error ?? kinds.error;
    return error ? <ErrorAlert error={error} /> : <Loader size="sm" />;
  }
  const served = kinds.data.advanced;
  // An emptied value goes, so none is set.
  const save = (key: string, value: unknown, run: Run) => run(api.saveConfig("advanced", { ...document, [key]: value }, SAVED_HERE)).then(() => undefined);
  const on = document.autoscale === true;
  const switched = advancedSetting("autoscale");
  const { between, ceiling, floor } = autoscale;
  const ends: [string, string | undefined][] = [
    ["autoscale_ceiling", ceiling ? undefined : between?.largest.machine_type],
    ["autoscale_floor", floor ? undefined : between?.smallest.machine_type],
  ];
  const sizes = ends.map(([key, standsIn]): [string, ReactNode, string] => {
    const setting = advancedSetting(key);
    const value = document[key];
    return [
      setting.label,
      <PickedName
        key={key}
        label={setting.label}
        what={setting.what ?? ""}
        where={setting.where ?? ""}
        value={typeof value === "string" ? value : ""}
        empty={`${setting.empty}${standsIn ? ` (${standsIn})` : ""}`}
        emptied={emptiedHint(setting)}
        known={served?.[key]?.choices ?? null}
        unreadable={served?.[key]?.choices ? null : "the list was not sent"}
        strict
        testId={`${key}-unlisted`}
        opened={field === key}
        onCommit={(name, run) => save(key, name || undefined, run)}
      />,
      setting.tip,
    ];
  });
  return (
    <Facts
      items={[
        [switched.label, <InlineField kind="switch" label={switched.label} nameByLabel value={on} switchLabel={on ? "On" : "Off"} onCommit={(next, run) => save("autoscale", next, run)} />, switched.tip],
        ...sizes,
      ]}
    />
  );
}

// "Dec 23 at 4:10 PM".
const moment = (at: string) => `${monthDay(at)} at ${time(at)}`;

export function autoscaleSaid(autoscale: AutoscaleStanding, plan: VmPlan | null, demand: VmDemand, listed: string[]): string {
  if (!plan) return demand.days_recorded ? "Muxxy has not worked out a size yet." : "Muxxy has no record of demand yet.";
  const { waits, machine_type: target } = autoscale;
  const records = `once it has ${counted(plan.days_read, "day")} of records. It has ${number(plan.days_recorded)}.`;
  if (!autoscale.on) {
    const would = !target ? (plan.runs ? `keep ${plan.machine_type}.` : `pick ${plan.machine_type}.`) : `move the VM to ${target}${waits === "days" ? ` ${records}` : "."}`;
    return `Auto-scaling is off. Muxxy would ${would}`;
  }
  const slots = plan.runs?.slots ?? null;
  const spare = spareSaid(plan);
  const room = spare && ` With ${spare} the VM needs room for ${number(withSpare(plan))}.`;
  const wanted = `${demandSaid(plan, slots)}.${nextDaysSaid(plan, slots)}${room}`;
  const holds = slots === null ? "" : ` The VM holds ${number(slots)}.`;
  switch (waits) {
    case "days":
      return `Muxxy shrinks the VM to ${target} ${records}`;
    case "deploy":
      return `A deploy is moving the VM to ${target}.`;
    case "failed":
      return `Muxxy could not move the VM to ${target} in ${counted(autoscale.tries, "deploy")}.`;
    case "quiet":
    case "next_deploy":
      return `${wanted}${holds} Muxxy moves it to ${target} ${whenSaid(autoscale)}.`;
    case "largest":
      if (!autoscale.ceiling) return `${wanted}${holds} Machine prices lists no larger size.`;
      return listed.includes(autoscale.ceiling)
        ? `${wanted}${holds} The largest size Muxxy may grow to holds no more.`
        : `${wanted}${holds} Muxxy grows once you pick a largest size that is in Machine prices.`;
    default:
      return `${wanted}${holds}`;
  }
}

// The sizes the VM stays between and what it costs per month at each, then the size it runs now, unless the one size
// Muxxy keeps it at says that already. Empty when the sizes are not known.
function rangeSaid({ on, between }: AutoscaleStanding): string {
  if (!between) return "";
  const { smallest, largest, now } = between;
  const one = smallest.machine_type === largest.machine_type;
  const cost = (usd: number | null) => (usd === null ? "" : `, at ${moneyWhole(usd)} per month`);
  const kept = one
    ? `at ${counted(smallest.slots, "sandbox", "sandboxes")}${cost(smallest.usd_per_month)}`
    : `between ${number(smallest.slots)} and ${number(largest.slots)} sandboxes, at ${moneyWhole(smallest.usd_per_month)} to ${moneyWhole(largest.usd_per_month)} per month`;
  const said = `${on ? "Muxxy" : "When on, Muxxy"} keeps the VM ${kept}.`;
  if (!now || now.slots === null || (one && now.machine_type === smallest.machine_type)) return said;
  return `${said} It holds ${number(now.slots)} now${cost(now.usd_per_month)}.`;
}

// When a move happens: at the first quiet moment Muxxy may start a deploy in, or at a set time whatever runs.
function whenSaid({ waits, not_before: after, by }: AutoscaleStanding): string {
  if (waits === "next_deploy") return `at the next deploy${by ? `, or on ${moment(by)}` : ""}`;
  if (by && by === after) return `on ${moment(by)}`;
  return `when no sandbox is alive${after ? ` after ${moment(after)}` : ""}${by ? `, or on ${moment(by)}` : ""}`;
}

// The sandboxes the work wanted, as the needs list says it (planner/actions.py demand_said): a level the VM cannot
// hold with the spare, with its days, else the most it wanted. "At most" would be untrue of a level some days passed,
// too few of them for the rule. The days read are those with a record while some have none.
function demandSaid(plan: VmPlan, slots: number | null): string {
  const needed = plan.slots_needed;
  const sandboxes = counted(needed, "sandbox", "sandboxes");
  const minutes = counted(plan.minutes, "minute");
  const all = plan.days_recorded >= plan.days_read;
  const read = all ? ` of the last ${number(plan.days_read)}` : ` of the ${number(plan.days_recorded)} recorded`;
  const above = plan.days_above;
  if (!needed) {
    if (above) return `Work wanted a sandbox for ${minutes} in a row on only ${counted(above, "day")}${read}`;
    const days = all ? ` in the last ${counted(plan.days_read, "day")}` : ` on the ${counted(plan.days_recorded, "day")} recorded`;
    return `Work wanted no sandbox for ${minutes} in a row${days}`;
  }
  if (slots === null || withSpare(plan) > slots) return `Work wanted ${sandboxes} for ${minutes} on ${named(plan.days.map((d) => monthDay(d.day)))}`;
  if (above) return `Work wanted more than ${sandboxes} on only ${counted(above, "day")}${read}`;
  return `Work wanted at most ${sandboxes} on ${counted(plan.repeat_days, "day")}${read}`;
}

// The sentence after demandSaid's when the days it counts are more than the rule counts, since some are next to each
// other: two days in a row may be one burst (planner/actions.py next_days_said).
function nextDaysSaid(plan: VmPlan, slots: number | null): string {
  if (slots === null || withSpare(plan) > slots || plan.days_above === plan.counted_above) return "";
  return ` Those days count as ${counted(plan.counted_above, "day")}, since ${plan.days_above === 2 ? "they" : "some"} are next to each other.`;
}

// "Dec 4", "Dec 4 and Dec 10", "Dec 4, Dec 6 and Dec 10".
function named(names: string[]): string {
  return names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}
