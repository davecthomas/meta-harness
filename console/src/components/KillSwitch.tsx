import { useEffect, useState } from "react";
import { Alert, Button, Group, Modal, Stack, Text, TextInput, Tooltip } from "@mantine/core";
import { IconAlertTriangle, IconHourglass, IconPlayerPlay, IconPlayerStop } from "@tabler/icons-react";
import { api, type KillSwitch } from "../api";
import { changed, forget as forgetData, put, useData } from "../data";
import { errorMore, errorOpen } from "./ReadFailed";
import { Details, Said, SaidDetails } from "./Said";
import { when } from "./ui";

// The kill switch on every page: a Stop everything button in the header for an admin, and while it is on, or a
// deploy drains, a banner over every page saying so, with who did it, when and why, and the way back.

// How often the console reads the switch again, so a change made elsewhere shows.
const REFRESH_MS = 15_000;

// One reading shared by the header button and the banner (data.ts).
const KEY = "kill-switch";
// Reads the switch again now: after a change made on the Kill switch page.
export function read() {
  void changed(KEY);
}
// Forgets the reading: between tests, which each start with their own switch.
export const forget = forgetData;
function useKillSwitch() {
  const { data: state, error, readAt } = useData<KillSwitch>(KEY, api.killSwitch, REFRESH_MS);
  return { state, error, readAt };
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
    says: "While a deploy replaces the VM, no new task starts. The deploy lets tasks start again when it is done. Do this by hand only if no deploy is running. Sysadmin, Deploys links to the deploy runs.",
    button: "Let tasks start again",
    color: "teal",
    fallback: "let tasks start again from the console",
  },
};

// Asks before changing the switch, with an optional reason that is recorded with the change.
function Confirm(props: { change: Change | null; onClose: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [more, setMore] = useState("");
  useEffect(() => {
    setReason("");
    setError(null);
  }, [props.change]);
  if (!props.change) return null;
  const ask = ASK[props.change];
  const change = props.change;
  async function go() {
    setBusy(true);
    try {
      const reasonGiven = reason.trim() || ask.fallback;
      const state =
        change === "stop" ? await api.setKillSwitch(true, reasonGiven)
        : change === "lift" ? await api.setKillSwitch(false, reasonGiven)
        : await api.setKillSwitchMode("off", reasonGiven);
      put(KEY, state);
      props.onClose();
    } catch (err) {
      setError(`${errorOpen(err)}. Try again; if it keeps failing, Sysadmin, Logs has the warning that says why.`);
      setMore(errorMore(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal opened onClose={props.onClose} title={ask.title} centered>
      <Stack gap="md">
        <Text size="sm">{ask.says}</Text>
        <TextInput label="Reason" description="Recorded with the change, and shown to everyone while it lasts." value={reason} onChange={(e) => setReason(e.currentTarget.value)} data-autofocus />
        {error && <Alert color="red">{error}{more && <Details>{more}</Details>}</Alert>}
        <Group justify="flex-end">
          <Button variant="default" onClick={props.onClose}>Cancel</Button>
          <Button color={ask.color} loading={busy} onClick={go}>{ask.button}</Button>
        </Group>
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
export function KillSwitchBanner({ admin }: { admin: boolean }) {
  const { state, error, readAt } = useKillSwitch();
  const [change, setChange] = useState<Change | null>(null);
  if (error && !state) {
    return (
      <Alert color="yellow" mb="md" title="Could not read the kill switch">
        {error.replace(/\.$/, "").replace(/\. Try again$/, "")}. It tries again in 15 seconds; reload to try now.
      </Alert>
    );
  }
  if (!state || (!state.engaged && !state.draining)) return null;
  const by = `${state.changed_by}, ${when(state.changed_at)}`;
  return (
    <>
      <Alert
        mb="md"
        color={state.engaged ? "red" : "yellow"}
        icon={state.engaged ? <IconAlertTriangle /> : <IconHourglass />}
        title={state.engaged ? "Kill switch is on: nothing runs" : "A deploy is in progress: no new task starts, and running ones finish"}
        data-testid="kill-switch-banner"
      >
        <Group justify="space-between" wrap="wrap" gap="sm">
          <Stack gap={2}>
            <Text size="sm">{by}{state.reason ? <>: <Said raw={state.reason} inline /></> : null}</Text>
            <SaidDetails raw={state.reason} />
            {error && (
              <Text size="xs" data-testid="kill-switch-stale">
                Muxxy could not read this again{readAt ? ` (last read ${when(new Date(readAt).toISOString())})` : ""}, so it may have changed: {error.replace(/\.$/, "").replace(/\. Try again$/, "")}. It tries again every 15 seconds.
              </Text>
            )}
          </Stack>
          {admin ? (
            <Button size="xs" color="teal" onClick={() => setChange(state.engaged ? "lift" : "end-drain")}>
              {state.engaged ? "Lift the kill switch" : "Let tasks start again"}
            </Button>
          ) : (
            <Text size="sm">
              {state.engaged ? "An admin can lift it." : "It ends when the deploy finishes."}
            </Text>
          )}
        </Group>
      </Alert>
      <Confirm change={change} onClose={() => setChange(null)} />
    </>
  );
}
