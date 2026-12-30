import { useState, type CSSProperties } from "react";
import { Link } from "react-router-dom";
import { Button, Center, Group, Loader, Paper, Stack, Text } from "@mantine/core";
import { MAIN_SERVER, api, type AutoscaleStanding, type SandboxRun, type ServerState, type TaskServer } from "../../api";
import { useMayChange } from "../../access";
import { useNow } from "../../clock";
import { described } from "../../commands";
import { CommandButton } from "../../components/CommandButton";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ReadFailed, retriesOf } from "../../components/ReadFailed";
import { Said } from "../../components/Said";
import { StateLabel, type State } from "../../components/StateLabel";
import { useData } from "../../data";
import { durationWords, moneyWhole, number } from "../../display";
import { TaskList, type TaskRow } from "../tasks/TaskList";
import { useNeededTasks } from "../tasks/shownStatus";
import { NO_TYPE_SAID, OpenMachinePrices, taskSandboxes, tasksFinish } from "./ScaleAutoscale";
import { SCALE } from "./scaleCommands";

// The servers on the Scale and cost page: how each stands, what it costs, which of its task sandboxes are in use and by
// which task, and what waits for one, with a sysadmin's buttons to add a server and to remove one. A reader of no other
// user is sent no task, and sees each server and its boxes.

const STATES: Record<ServerState, { state: State; said: string }> = {
  ready: { state: "good", said: "Ready" },
  starting: { state: "info", said: "Starting" },
  updating: { state: "info", said: "Updating" },
  finishing: { state: "info", said: "Finishing its tasks" },
  not_answering: { state: "attention", said: "Not answering" },
  not_ready: { state: "warn", said: "Not ready" },
};
// One that is to go, and holds no task any more.
const EMPTIED = { state: "info", said: "To be removed" } as const;

// The buttons need where adding and removing servers stands (autoscale). onStarted: told why GitHub started no deploy for
// a press, "" when it did. onChangeLimit: opens the limit's field.
interface Changes {
  autoscale?: AutoscaleStanding;
  onStarted: (why: string) => void;
  onChangeLimit: () => void;
}

export function ScaleServers({ autoscale, onStarted, onChangeLimit }: Changes) {
  const { data: found, error, more } = useData(api.costsScaleServers());
  const failed = error && <ReadFailed what="the servers" error={error} more={more} retries={retriesOf(api.costsScaleServers())} />;
  if (!found) return failed || <Center h={96}><Loader size="sm" aria-label="Loading the servers" /></Center>;
  return (
    <Paper withBorder p="md" data-testid="scale-servers">
      <Text fw={650} mb="sm">Servers</Text>
      {failed}
      <Stack gap="xl">
        {found.servers.map((server) => <ServerBlock key={server.name} server={server} autoscale={autoscale} onStarted={onStarted} />)}
        {autoscale && <AddServer autoscale={autoscale} onStarted={onStarted} onChangeLimit={onChangeLimit} />}
        {!!found.waiting?.length && <Waiting runs={found.waiting} total={found.waiting_total ?? found.waiting.length} />}
      </Stack>
    </Paper>
  );
}

function ServerBlock({ server, autoscale, onStarted }: { server: TaskServer } & Pick<Changes, "autoscale" | "onStarted">) {
  // The run whose box and row are lit, while the pointer or the keyboard is on either.
  const [lit, setLit] = useState<string | null>(null);
  const { state, said } = server.state === "finishing" && !server.in_use ? EMPTIED : STATES[server.state];
  // A reader who is sent no reason can do nothing about it, so for them no state is drawn as a warning.
  const icon = server.why === undefined && state !== "good" ? "info" : state;
  const runs = server.runs ?? [];
  return (
    <Stack component="section" gap="xs" aria-label={server.name} data-testid="scale-server">
      <Group gap="4px var(--mantine-spacing-md)" wrap="wrap">
        <Text fw={600}>{server.name}</Text>
        {server.machine_type && <Text size="sm" c="dimmed">{server.machine_type}</Text>}
        <StateLabel state={icon} testId="server-state">{server.why ? <Said raw={`${said}: ${server.why}`} inline /> : said}</StateLabel>
        <Text size="sm">{inUseSaid(server)}</Text>
        {server.usd_per_month != null && <Text size="sm">{moneyWhole(server.usd_per_month)} per month</Text>}
        {autoscale && server.key !== MAIN_SERVER && <ServerButton server={server} autoscale={autoscale} onStarted={onStarted} />}
      </Group>
      <Boxes server={server} lit={lit} onLight={setLit} />
      {runs.length > 0 && <SandboxTasks runs={runs} lit={lit} onLight={setLit} />}
    </Stack>
  );
}

// Remove, or Keep it for one that is to go. A server that a deploy is removing, or that another takes the place of, has
// neither.
function ServerButton({ server, autoscale: { goes, waits, on }, onStarted }: { server: TaskServer; autoscale: AutoscaleStanding; onStarted: (why: string) => void }) {
  const given = { server: server.key };
  const done = (answer: { why: string }) => onStarted(answer.why);
  // off_less and failed name the server that would go: nothing has asked for that, so it can be removed.
  if (goes.some((other) => other.key === server.key) && !["off_less", "less", "failed"].includes(waits))
    return waits === "removing" || waits === "remove_waits" ? <CommandButton size="compact-sm" variant="default" command={SCALE.keep_server} given={given} doing="Keeping…" onDone={done} /> : null;
  const goesWhen = server.in_use ? ` and goes once its ${tasksFinish(server.in_use)}` : ", and a deploy that starts now removes it";
  return (
    <ConfirmButton
      size="compact-sm"
      variant="default"
      label="Remove"
      aria-label={`Remove ${server.name}`}
      title={`Remove ${server.name}?`}
      says={`${server.name} takes no new tasks${goesWhen}.${on ? " Auto-scaling turns off." : ""}`}
      confirm={`Remove ${server.name}`}
      onConfirm={async (run) => done(await run(described(SCALE.remove_server, given)))}
    />
  );
}

// Add a server, with what one more holds and costs. Where the limit or Machine prices has no room for one, why, with the
// button that changes it.
function AddServer({ autoscale: { server, room_for_one: fits, limit, on, waits }, onStarted, onChangeLimit }: Changes & { autoscale: AutoscaleStanding }) {
  if (!useMayChange()) return null;
  // While work needs one, the Auto-scaling box says this.
  if (!server) return waits === "no_type" ? null : <Group gap="sm" data-testid="scale-add"><OpenMachinePrices /><Text size="sm">{NO_TYPE_SAID}</Text></Group>;
  if (!fits)
    return (
      <Group gap="sm" data-testid="scale-add">
        <Button variant="default" onClick={onChangeLimit}>Change the limit</Button>
        <Text size="sm">{limit === null ? "Muxxy cannot read the limit on added servers." : `Another server goes over the ${moneyWhole(limit)} limit.`}</Text>
      </Group>
    );
  return (
    <Group gap="sm" data-testid="scale-add">
      <CommandButton variant="default" command={SCALE.add_server} given={{ count: 1 }} doing="Adding…" onDone={(answer) => onStarted(answer.why)} />
      <Text size="sm">{number(server.slots)} more task {server.slots === 1 ? "sandbox" : "sandboxes"} for about {moneyWhole(server.usd_per_month)} per month.{on && " Auto-scaling turns off."}</Text>
    </Group>
  );
}

// "5 of 7 task sandboxes in use", or only how many while the server has no limit or has not said what it holds.
function inUseSaid({ in_use, room }: TaskServer): string {
  return `${room === null ? taskSandboxes(in_use) : `${number(in_use)} of ${taskSandboxes(room)}`} in use`;
}

// 24 px, so a finger or an unsteady pointer can press one (WCAG 2.5.8). A lit one has a ring clear of its edge.
const boxStyle = (used: boolean, lit: boolean): CSSProperties => ({
  display: "inline-block",
  width: 24,
  height: 24,
  borderRadius: 4,
  border: `1px solid ${used ? "var(--series-1)" : "var(--mh-control-border)"}`,
  background: used ? "var(--series-1)" : "transparent",
  outline: lit ? "2px solid var(--mantine-color-text)" : undefined,
  outlineOffset: lit ? 2 : undefined,
});

// One box for each task sandbox the server can run, filled while it is in use. It may hold more than its room for a
// while, as after its room shrinks. The words beside its name say the count, so only a box that opens a task is read out.
function Boxes({ server, lit, onLight }: { server: TaskServer; lit: string | null; onLight: (run: string | null) => void }) {
  const boxes = Math.max(server.room ?? 0, server.in_use);
  if (!boxes) return null;
  return (
    <Group gap={6} data-testid="server-boxes">
      {Array.from({ length: boxes }, (_, i) => {
        const run = server.runs?.[i];
        const used = i < server.in_use;
        const isLit = !!run && run.run_id === lit;
        const box = { "data-used": used || undefined, "data-lit": isLit || undefined, style: boxStyle(used, isLit) };
        if (!run) return <span key={i} {...box} aria-hidden />;
        const light = { onMouseEnter: () => onLight(run.run_id), onMouseLeave: () => onLight(null) };
        if (!run.task) return <span key={run.run_id} {...box} {...light} aria-hidden />;
        return (
          <Link
            key={run.run_id}
            to={`/tasks/${run.task.id}`}
            aria-label={run.task.name || run.task.title}
            {...box}
            {...light}
            onFocus={() => onLight(run.run_id)}
            onBlur={() => onLight(null)}
          />
        );
      })}
    </Group>
  );
}

const rowOf = (run: SandboxRun): TaskRow => ({
  key: run.run_id,
  task: run.task,
  issueRef: run.task?.external_ref,
  owner: run.owner,
  sandboxSince: run.since,
});

// The tasks in one server's task sandboxes, one row for each, so a task with two shows twice.
function SandboxTasks({ runs, lit, onLight }: { runs: SandboxRun[]; lit: string | null; onLight: (run: string | null) => void }) {
  const needed = useNeededTasks();
  const checks = new Set(runs.filter((run) => run.base_check).map((run) => run.run_id));
  const picked = runs.findIndex((run) => run.run_id === lit);
  return (
    <TaskList
      rows={runs.map(rowOf)}
      needed={needed}
      columns={{ owner: true, inSandbox: true }}
      statusExtra={(row) => checks.has(row.key) && <Text size="sm" c="dimmed">Checks the repo's default branch</Text>}
      picked={picked < 0 ? undefined : picked}
      onPoint={(row) => onLight(row?.key ?? null)}
    />
  );
}

// The clock here moves once a minute, so a wait that began since then has no length to say yet.
const waitedSaid = (ms: number): string => (ms < 60_000 ? "less than a minute" : durationWords(ms));

// total: how many wait in all, of which these are the next to start.
function Waiting({ runs, total }: { runs: SandboxRun[]; total: number }) {
  const needed = useNeededTasks();
  const now = useNow(true, 60_000);
  const since = new Map(runs.map((run) => [run.run_id, Date.parse(run.since)]));
  return (
    <section aria-label="Waiting for a task sandbox" data-testid="scale-waiting">
      <Group gap="4px var(--mantine-spacing-md)" mb="xs">
        <Text fw={600}>Waiting for a task sandbox</Text>
        {total > runs.length && <Text size="sm">The next {number(runs.length)} of {number(total)}</Text>}
      </Group>
      <TaskList
        rows={runs.map(rowOf)}
        needed={needed}
        columns={{ owner: true }}
        statusExtra={(row) => <Text size="sm" c="dimmed">Waiting {waitedSaid(now - since.get(row.key)!)}</Text>}
      />
    </section>
  );
}
