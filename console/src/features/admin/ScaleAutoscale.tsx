import { useEffect, useRef, useState, type ReactNode } from "react";
import { Anchor, Button, Group, Loader, Paper, Stack, Text } from "@mantine/core";
import { api, type AutoscaleStanding, type SizeRestart, type VmDemand, type VmPlan, type VmSizeCost } from "../../api";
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

// Auto-scaling: whether Muxxy moves the VM to the size its work needs, the most and the fewest task sandboxes it may
// have and what each costs, what the VM runs now, and where the next move stands, with the button that state has. The sentences work nothing out: the plan says what the work
// wanted (costs/sizing.py), and `autoscale` the sizes and why Muxxy has not moved (costs/autoscale.py). field: the
// setting a link opened.

// A number of task sandboxes in words: "28 task sandboxes".
export const taskSandboxes = (count: number): string => counted(count, "task sandbox", "task sandboxes");

// A size in a sentence, as the services say it (costs/machine.py server_said): "a server for 28 task sandboxes
// (n2-highmem-32)", or its machine type alone when its slots are not known.
export const serverSaid = (machineType: string, slots: number | null | undefined): string =>
  slots == null ? machineType : `a server for ${taskSandboxes(slots)} (${machineType})`;

// A size as a limit shows it: "28, $1,529 per month".
const limitSaid = (size: VmSizeCost): string => `${number(size.slots)}, ${moneyWhole(size.usd_per_month)} per month`;

export function ScaleAutoscale({ autoscale, plan, demand, listed, deploysUrl, field, onPick }: {
  autoscale: AutoscaleStanding;
  plan: VmPlan | null;
  demand: VmDemand;
  // The sizes in Machine prices.
  listed: VmSizeCost[];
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
  const range = nowSaid(autoscale);
  return (
    <Paper withBorder p="md" ref={box} data-testid="scale-autoscale">
      <Stack gap="sm">
        <Text fw={650}>Auto-scaling</Text>
        <AutoscaleFields field={field} autoscale={autoscale} listed={listed} />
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

// The switch and the two limits, which are Advanced settings: each saves as it is committed, as a version of them. A
// limit saves a machine type, and reads as how many task sandboxes that size runs and what it costs. An empty one reads
// as the size that stands for it, once the page has read the sizes with none set there.
function AutoscaleFields({ field, autoscale, listed }: { field: string | null; autoscale: AutoscaleStanding; listed: VmSizeCost[] }) {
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
  const ends: [string, VmSizeCost | undefined][] = [
    ["autoscale_ceiling", ceiling ? undefined : between?.largest],
    ["autoscale_floor", floor ? undefined : between?.smallest],
  ];
  const of = (name: unknown) => listed.find((size) => size.machine_type === name);
  const limits = ends.map(([key, standsIn]): [string, ReactNode, string] => {
    const setting = advancedSetting(key);
    const value = document[key];
    const size = of(value);
    return [
      setting.label,
      <PickedName
        key={key}
        label={setting.label}
        what={setting.what ?? ""}
        where={setting.where ?? ""}
        value={typeof value === "string" ? value : ""}
        shown={size && limitSaid(size)}
        said={(name) => {
          const named = of(name);
          return named ? `${limitSaid(named)} (${name})` : name;
        }}
        empty={`${setting.empty}${standsIn ? ` (${limitSaid(standsIn)})` : ""}`}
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
        ...limits,
      ]}
    />
  );
}

// "Dec 23 at 4:10 PM".
const moment = (at: string) => `${monthDay(at)} at ${time(at)}`;

export function autoscaleSaid(autoscale: AutoscaleStanding, plan: VmPlan | null, demand: VmDemand, listed: VmSizeCost[]): string {
  if (!plan) return demand.days_recorded ? "Muxxy has not worked out a size yet." : "Muxxy has no record of demand yet.";
  const { waits, machine_type: target } = autoscale;
  const runs = plan.runs?.slots ?? null;
  // A size's slots: what the VM is known to run at its own, else what Machine prices gives.
  const slotsOf = (name: string) => (name === plan.runs?.machine_type ? runs : null) ?? listed.find((size) => size.machine_type === name)?.slots ?? null;
  const said = (name: string) => serverSaid(name, slotsOf(name));
  const to = target ? said(target) : "";
  const records = `once it has ${counted(plan.days_read, "day")} of records. It has ${number(plan.days_recorded)}.`;
  if (!autoscale.on) {
    const would = !target ? `${plan.runs ? "stay on" : "pick"} ${said(plan.machine_type)}.` : `move to ${to}${waits === "days" ? ` ${records}` : "."}`;
    return `Auto-scaling is off. Muxxy would ${would}`;
  }
  const spare = spareSaid(plan);
  const wanted = `${demandSaid(plan, runs)}.${nextDaysSaid(plan, runs)}${spare && ` With ${spare}, the server needs room for ${number(withSpare(plan))}.`}`;
  const room = runs === null ? "" : spare ? ` It runs ${number(runs)}.` : ` The server can run ${number(runs)}.`;
  switch (waits) {
    case "days":
      return `Muxxy moves to ${to} ${records}`;
    case "deploy":
      return `A deploy is moving Muxxy to ${to}.`;
    case "failed":
      return `Muxxy could not move to ${to} in ${counted(autoscale.tries, "deploy")}.`;
    case "quiet":
    case "next_deploy":
      return `${wanted}${room} Muxxy moves to ${to} ${whenSaid(autoscale, target !== null && slotsOf(target) !== null)}.`;
    case "largest":
      if (!autoscale.ceiling) return `${wanted}${room} Machine prices lists no larger server.`;
      if (!listed.some((size) => size.machine_type === autoscale.ceiling))
        return `${wanted}${room} Muxxy moves to a larger server once you pick a size in Machine prices for ${advancedSetting("autoscale_ceiling").label}.`;
      return `${wanted}${room} ${runs === null ? "The server runs" : "That is"} the most task sandboxes auto-scaling may use.`;
    default:
      return `${wanted}${room}`;
  }
}

// How many task sandboxes the VM runs at once now, and what it costs per month. Empty when that is not known.
function nowSaid({ between }: AutoscaleStanding): string {
  const now = between?.now;
  if (!now || now.slots === null) return "";
  return `The server runs ${taskSandboxes(now.slots)} at once now${now.usd_per_month === null ? "" : `, for ${moneyWhole(now.usd_per_month)} per month`}.`;
}

// When a move happens: at the first quiet moment Muxxy may start a deploy in, or at a set time whatever runs. counts:
// whether the words before it count task sandboxes, which "none" then stands for.
function whenSaid({ waits, not_before: after, by }: AutoscaleStanding, counts: boolean): string {
  if (waits === "next_deploy") return `at the next deploy${by ? `, or on ${moment(by)}` : ""}`;
  if (by && by === after) return `on ${moment(by)}`;
  return `when ${counts ? "none" : "no task sandbox"} is in use${after ? ` after ${moment(after)}` : ""}${by ? `, or on ${moment(by)}` : ""}`;
}

// The task sandboxes the work wanted, as the needs list says it (planner/actions.py demand_said): a level the VM cannot
// hold with the spare, with its days, else the most it wanted. "At most" would be untrue of a level some days passed,
// too few of them for the rule. The days read are those with a record while some have none.
function demandSaid(plan: VmPlan, slots: number | null): string {
  const needed = plan.slots_needed;
  const sandboxes = taskSandboxes(needed);
  const minutes = counted(plan.minutes, "minute");
  const all = plan.days_recorded >= plan.days_read;
  const read = all ? ` of the last ${number(plan.days_read)}` : ` of the ${number(plan.days_recorded)} recorded`;
  const above = plan.days_above;
  if (!needed) {
    if (above) return `Work wanted a task sandbox for ${minutes} in a row on only ${counted(above, "day")}${read}`;
    const days = all ? ` in the last ${counted(plan.days_read, "day")}` : ` on the ${counted(plan.days_recorded, "day")} recorded`;
    return `Work wanted no task sandbox for ${minutes} in a row${days}`;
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
