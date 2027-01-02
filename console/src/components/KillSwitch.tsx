import { useEffect, useState } from "react";
import { Button, Group, Modal, Stack, Text, TextInput, Tooltip } from "@mantine/core";
import { IconAlertTriangle, IconHourglass, IconPlayerPlay, IconPlayerStop } from "@tabler/icons-react";
import { useAccess } from "../access";
import { api } from "../api";
import { forget as forgetData, readNow, READS_AGAIN, useData } from "../data";
import { Details, Said } from "./Said";
import { openText } from "./ReadFailed";
import { useAction } from "../action";
import { Failed } from "./Failed";
import { dateTimeWithZone } from "../display";
import { Notice } from "./Notice";

// The kill switch on every page: a Stop everything button in the header for whoever changes it (a sysadmin, by the
// access table's kill_switch area), and while it is on, or a deploy drains, a banner over every page saying so, with
// who did it, when and why, and the way back.

// One reading shared by the header button and the banner (data.ts).
// Reads the switch again now: after a change made on the Kill switch page, or for the banner's Try again.
export function read() {
  void readNow(api.killSwitch());
}
// Forgets the reading: between tests, which each start with their own switch.
export const forget = forgetData;
function useKillSwitch() {
  const { data: state, error, more, readAt, refreshing } = useData(api.killSwitch());
  return { state, error, more, readAt, refreshing };
}

type Change = "stop" | "lift" | "end-drain";

const ASK: Record<Change, { title: string; says: string; button: string; color: string; fallback: string }> = {
  stop: {
    title: "Stop everything?",
    says: "This stops every running task, and no task starts until someone lifts the kill switch. Pull requests already open stay open.",
    button: "Stop everything",
    color: "red",
    fallback: "stopped from the console",
  },
  lift: {
    title: "Lift the kill switch?",
    says: "Queued tasks start again as there is room for them. Tasks the kill switch stopped stay stopped. Retry them from their pages.",
    button: "Lift the kill switch",
    color: "teal",
    fallback: "lifted",
  },
  "end-drain": {
    title: "Let tasks start again?",
    says: "While a deploy replaces the main server, no new task starts. The deploy lets tasks start again when it is done. Do this by hand only if no deploy is running. Sysadmin, Deploys links to the deploy runs.",
    button: "Let tasks start again",
    color: "teal",
    fallback: "let tasks start again from the console",
  },
};

// Asks before changing the switch, with an optional reason that is recorded with the change. The switch's own
// button is busy from the press until the banner shows the new state, and a failure shows beside it.
function Confirm(props: { change: Change | null; onClose: () => void }) {
  const [reason, setReason] = useState("");
  const { busy, failed, act, clear } = useAction();
  useEffect(() => {
    setReason("");
    clear();
  }, [props.change, clear]);
  if (!props.change) return null;
  const ask = ASK[props.change];
  const change = props.change;
  async function go() {
    const reasonGiven = reason.trim() || ask.fallback;
    // The answer is the switch as it now stands, and every part showing it shows it at once (api.ts).
    const done = await act((run) => run(change === "end-drain" ? api.setKillSwitchMode("off", reasonGiven) : api.setKillSwitch(change === "stop", reasonGiven)));
    if (done) props.onClose();
  }
  return (
    <Modal opened onClose={() => !busy && props.onClose()} title={ask.title} centered>
      <Stack gap="md">
        <Text size="sm">{ask.says}</Text>
        <TextInput label="Reason" description="Recorded with the change, and shown to everyone while it lasts." value={reason} onChange={(e) => setReason(e.currentTarget.value)} data-autofocus />
        <Group justify="flex-end">
          <Button variant="default" disabled={busy} onClick={props.onClose}>Cancel</Button>
          <Button color={ask.color} loading={busy} aria-busy={busy || undefined} onClick={() => void go()}>{ask.button}</Button>
        </Group>
        {failed && <Failed failure={failed} />}
      </Stack>
    </Modal>
  );
}

// The header button: Stop everything while the switch is off, Lift while it is on. Admins only.
export function KillSwitchButton() {
  const { state, error } = useKillSwitch();
  const [change, setChange] = useState<Change | null>(null);
  if (!state) {
    // The switch could not be read, which is when the services are unwell and a stop may be needed most: the
    // button is offered all the same. Before the first read answers, nothing shows.
    if (!error) return null;
    return (
      <>
        <Tooltip label="Muxxy could not read the kill switch. This still stops every running task and starts no new ones">
          <Button className="header-stop" aria-label="Stop everything" size="xs" color="red" variant="light" leftSection={<IconPlayerStop size={14} />} onClick={() => setChange("stop")}>
            Stop everything
          </Button>
        </Tooltip>
        <Confirm change={change} onClose={() => setChange(null)} />
      </>
    );
  }
  // Stop everything is offered only while a task runs: with nothing running there is nothing to stop. An older
  // scheduler that does not say how many run keeps the button.
  if (!state.engaged && state.running === 0) return null;
  return (
    <>
      {state.engaged ? (
        <Button className="header-stop" aria-label="Lift kill switch" size="xs" color="teal" leftSection={<IconPlayerPlay size={14} />} onClick={() => setChange("lift")}>
          Lift kill switch
        </Button>
      ) : (
        <Tooltip label="Kill switch: stops every running task and starts no new ones">
          <Button className="header-stop" aria-label="Stop everything" size="xs" color="red" variant="light" leftSection={<IconPlayerStop size={14} />} onClick={() => setChange("stop")}>
            Stop everything
          </Button>
        </Tooltip>
      )}
      <Confirm change={change} onClose={() => setChange(null)} />
    </>
  );
}

// The banner over every page while the switch is on or a deploy drains. Nothing while it is off.
export function KillSwitchBanner() {
  const changes = useAccess().changes("kill_switch");
  const { state, error, more, readAt, refreshing } = useKillSwitch();
  const [change, setChange] = useState<Change | null>(null);
  if (error && !state) {
    return (
      <Notice tone="warning" mb="md" title="Could not read the kill switch" action={<Button size="xs" variant="default" loading={refreshing} onClick={read}>Try again</Button>}>
        {openText(error)}. {READS_AGAIN}
        {more && <Details>{more}</Details>}
      </Notice>
    );
  }
  if (!state || (!state.engaged && !state.draining)) return null;
  const by = `${state.changed_by}, ${dateTimeWithZone(state.changed_at)}`;
  return (
    <>
      <Notice
        mb="md"
        tone={state.engaged ? "error" : "warning"}
        icon={state.engaged ? <IconAlertTriangle /> : <IconHourglass />}
        title={state.engaged ? "Kill switch is on: nothing runs" : "A deploy is in progress: no new task starts, and running ones finish"}
        data-testid="kill-switch-banner"
        action={
          changes ? (
            <Button size="xs" color="teal" onClick={() => setChange(state.engaged ? "lift" : "end-drain")}>
              {state.engaged ? "Lift the kill switch" : "Let tasks start again"}
            </Button>
          ) : state.engaged ? { none: "elsewhere" } : { none: "ends" }
        }
      >
        <Stack gap={2}>
          <Text size="sm">{by}{state.reason ? <>: <Said raw={state.reason} inline /></> : null}</Text>
          {error && (
            <div data-testid="kill-switch-stale">
              <Text size="xs">
                Muxxy could not read this again{readAt ? ` (last read ${dateTimeWithZone(new Date(readAt).toISOString())})` : ""}, so it may have changed: {openText(error)}. {READS_AGAIN}
              </Text>
              {more && <Details>{more}</Details>}
            </div>
          )}
          {!changes && <Text size="sm">{state.engaged ? "An admin can lift it." : "It ends when the deploy finishes."}</Text>}
        </Stack>
      </Notice>
      <Confirm change={change} onClose={() => setChange(null)} />
    </>
  );
}
