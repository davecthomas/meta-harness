import { useEffect, useRef, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Anchor, Button, Group, Loader, Paper, Stack, Text } from "@mantine/core";
import { api, type AutoscaleStanding, type NamedServer } from "../../api";
import type { Run } from "../../action";
import { useMayChange } from "../../access";
import { described } from "../../commands";
import { CommandButton } from "../../components/CommandButton";
import { InlineField } from "../../components/InlineField";
import { StateLabel } from "../../components/StateLabel";
import { ErrorAlert, Facts } from "../../components/ui";
import { useData } from "../../data";
import { counted, monthDay, moneyWhole, number, time } from "../../display";
import { ADVANCED_REMOVED, advancedSetting } from "../config/advanced";
import { withoutRemoved } from "../config/ConfigViews";
import { SCALE, askedToRaise } from "./scaleCommands";
import { LIMIT_FIELD } from "./scaleLink";
import { REMOVE_ONE, addWords, listed, raiseWords } from "./serverWords";

// Auto-scaling: whether Muxxy adds and removes servers for task sandboxes as its work needs, the most they may cost, and
// one sentence on where that stands, with the button that case has. The services work it out (costs/autoscale.py). This
// only says it.

// A number of task sandboxes in words: "28 task sandboxes".
export const taskSandboxes = (count: number): string => counted(count, "task sandbox", "task sandboxes");

export const NO_TYPE_SAID = "No machine type in Machine prices holds 1 to 8 task sandboxes.";

export function OpenMachinePrices() {
  return useMayChange() ? <Button variant="default" component={Link} to="/config?kind=machine_prices">Open Machine prices</Button> : null;
}

// unstarted: why GitHub started no deploy for the last press on this page, "" when it did. onStarted: told of each
// press's. opens: how many times the page asked for the limit's field, which opens at each.
export function ScaleAutoscale({ autoscale, deploysUrl, unstarted, onStarted, opens }: {
  autoscale: AutoscaleStanding;
  deploysUrl: string;
  unstarted: string;
  onStarted: (why: string) => void;
  opens: number;
}) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (opens) box.current?.scrollIntoView?.({ block: "center" });
  }, [opens]);
  const { waits } = autoscale;
  const said = standingSaid(autoscale);
  const buttons = standingButtons(autoscale, onStarted);
  // Where a server's Keep it shows, here or beside the server, to one who may press it.
  const keepsOff = useMayChange() && autoscale.on && (waits === "removing" || waits === "remove_waits");
  const deploys = waits === "adding" || waits === "removing_now" || waits === "failed" || !!unstarted;
  return (
    <Paper withBorder p="md" ref={box} data-testid="scale-autoscale">
      <Stack gap="sm">
        <Text fw={650}>Auto-scaling</Text>
        <AutoscaleFields autoscale={autoscale} opens={opens} />
        <Group justify="space-between" align="center" wrap="wrap" gap="md">
          <Stack gap={4} style={{ flex: "1 1 20rem" }}>
            {waits === "failed" ? <StateLabel state="attention" testId="scale-autoscale-said">{said}</StateLabel> : <Text data-testid="scale-autoscale-said">{said}</Text>}
            {keepsOff && <Text size="sm">Keep it turns Auto-scaling off.</Text>}
            {unstarted && <StateLabel state="attention" testId="scale-unstarted">GitHub did not start a deploy: {unstarted}</StateLabel>}
            {deploys && deploysUrl && <Anchor href={deploysUrl} target="_blank" rel="noreferrer" size="sm">Deploys on GitHub</Anchor>}
          </Stack>
          {buttons && <Group gap="sm">{buttons}</Group>}
        </Group>
      </Stack>
    </Paper>
  );
}

// The button a case has, none where Muxxy goes on by itself and there is nothing to press.
function standingButtons(autoscale: AutoscaleStanding, onStarted: (why: string) => void): ReactNode {
  const { waits, more, goes, comes, raise_to: raise } = autoscale;
  const done = (answer: { why: string }) => onStarted(answer.why);
  const about = { server: (goes[0] ?? comes[0])?.key ?? "" };
  const keep = goes.length === 1 && <CommandButton variant="default" command={SCALE.keep_server} given={about} doing="Keeping…" onDone={done} />;
  switch (waits) {
    case "off_more":
      return <CommandButton command={SCALE.add_server} given={{ count: more }} label={addWords(more)} doing="Adding…" onDone={done} />;
    case "off_less":
      return <CommandButton variant="default" command={SCALE.remove_server} given={about} label={REMOVE_ONE} doing="Removing…" onDone={done} />;
    case "add_waits":
      return <CommandButton command={SCALE.start_now} given={about} label="Add it now" doing="Adding…" onDone={done} />;
    case "remove_waits":
      return <><CommandButton variant="default" command={SCALE.start_now} given={about} label="Remove it now" doing="Removing…" onDone={done} />{keep}</>;
    case "removing":
      return keep || null;
    case "limit": {
      if (raise === null) return null;
      const cost = autoscale.server && more * autoscale.server.usd_per_month;
      return <CommandButton command={askedToRaise(SCALE.raise_limit, { limit: raise, more, usd_per_month: cost, autoscale: autoscale.on })} given={{ amount: raise }} label={raiseWords(raise)} onDone={done} />;
    }
    case "no_type":
      return <OpenMachinePrices />;
    case "failed":
      return <CommandButton command={SCALE.try_again} given={about} doing="Asking…" onDone={done} />;
    default:
      return null;
  }
}

// What the version history says of a value saved here.
export const SAVED_HERE = "Changed on Scale and cost";

// The switch, which saves the Advanced settings as a version, and the limit, which the servers' own route saves, so
// Muxxy acts on it at once.
function AutoscaleFields({ autoscale, opens }: { autoscale: AutoscaleStanding; opens: number }) {
  const kinds = useData(api.configKinds());
  const saved = useData(api.config("advanced"));
  const document = saved.data?.document;
  if (!document || !kinds.data) {
    const error = saved.error ?? kinds.error;
    return error ? <ErrorAlert error={error} /> : <Loader size="sm" />;
  }
  const range = kinds.data.advanced?.[LIMIT_FIELD];
  const on = document.autoscale === true;
  const save = (next: boolean, run: Run) => run(api.saveConfig("advanced", { ...withoutRemoved(document, ADVANCED_REMOVED), autoscale: next }, SAVED_HERE)).then(() => undefined);
  const switched = advancedSetting("autoscale");
  const limit = advancedSetting(LIMIT_FIELD);
  return (
    <Facts
      items={[
        [switched.label, <InlineField kind="switch" label={switched.label} nameByLabel value={on} switchLabel={on ? "On" : "Off"} onCommit={save} />, switched.tip],
        [
          limit.label,
          <Group gap="xs" align="baseline">
            <InlineField
              key={opens}
              kind="number"
              label={limit.label}
              value={autoscale.limit}
              decimalScale={0}
              unit="dollars"
              min={Number(range?.least ?? 0)}
              max={range?.most === undefined ? undefined : Number(range.most)}
              empty="Muxxy cannot read it"
              opened={opens > 0}
              onCommit={(value, run) => run(described(SCALE.set_limit, { amount: value ?? 0 })).then(() => undefined)}
            />
            {autoscale.limit !== null && autoscale.server && <Text size="sm" data-testid="scale-up-to">Up to {counted(autoscale.up_to, "server")}</Text>}
          </Group>,
          limit.tip,
        ],
      ]}
    />
  );
}

const names = (servers: NamedServer[]): string => listed(servers.map((server) => server.name));

// Where adding and removing servers stands, in one sentence for each case.
export function standingSaid(autoscale: AutoscaleStanding): string {
  const { waits, more, goes, comes, tasks, after, needed, can_run: room, usd_per_month: cost } = autoscale;
  const next = `at the next deploy${after ? `, or by itself after ${monthDay(after)} at ${time(after)}` : ""}`;
  const servers = more === 1 ? "a server" : counted(more, "server");
  switch (waits) {
    case "off_more":
    case "more":
    case "off_less":
    case "less":
      return `Work needs ${taskSandboxes(needed ?? 0)}, and the servers can run ${number(room ?? 0)}.`;
    case "days":
      return `Muxxy removes a server once it has ${counted(autoscale.days_read, "day")} of demand on record.`;
    case "adding":
      return `${goes.length ? `${names(comes)} ${comes.length === 1 ? "is" : "are"} taking ${placeOf(goes)}` : `Muxxy is adding ${servers}`}. Running tasks keep going.`;
    case "add_waits":
      return `Muxxy adds ${servers} ${next}.`;
    case "removing":
      return `${names(goes)} ${goes.length === 1 ? "goes" : "go"} once ${goes.length === 1 ? "its" : "their"} ${tasksFinish(tasks)}.`;
    case "remove_waits":
      return `Muxxy removes ${names(goes)} ${next}.`;
    case "removing_now":
      return `Muxxy is removing ${names(goes)}. Running tasks keep going.`;
    case "replacing":
      return `${names(comes)} ${comes.length === 1 ? "takes" : "take"} ${placeOf(goes)} at the next deploy or within 24 hours.`;
    case "limit":
      return `Work needs ${counted(more, "more server")} than the ${moneyWhole(autoscale.limit ?? 0)} limit allows.`;
    case "no_type":
      return NO_TYPE_SAID;
    case "failed":
      return `Muxxy could not ${changeSaid(autoscale)} in ${counted(autoscale.tries, "deploy")}.`;
    default:
      if (room === null) return "Muxxy has not read yet what the main server can run.";
      return `The servers can run ${taskSandboxes(room)} at once${cost === null ? "" : `, for about ${moneyWhole(cost)} per month`}.`;
  }
}

// "3 tasks finish", "task finishes".
export const tasksFinish = (tasks: number): string => (tasks === 1 ? "task finishes" : `${number(tasks)} tasks finish`);

// "Server 1's place", "the place of Server 1 and Server 2".
const placeOf = (goes: NamedServer[]): string => (goes.length === 1 ? `${goes[0].name}'s place` : `the place of ${names(goes)}`);

// What no deploy could do, as the needs list says it (planner/actions.py failed_servers_said).
function changeSaid({ goes, comes }: AutoscaleStanding): string {
  if (comes.length && goes.length) return `replace ${names(goes)}`;
  if (comes.length) return comes.length === 1 ? "add a server" : `add ${counted(comes.length, "server")}`;
  return `remove ${names(goes)}`;
}
