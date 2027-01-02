import { Link } from "react-router-dom";
import { Anchor, List, Text } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import { useAccess } from "../../access";
import { api } from "../../api";
import type { SupervisorState } from "../tasks/api";
import { ReadFailed } from "../../components/ReadFailed";
import { useData } from "../../data";
import { useOutside } from "../../components/Outside";
import { Said } from "../../components/Said";
import { Notice } from "../../components/Notice";

// The Needs you list is the supervisor's: what it found an operator to have. So the Overview says when the
// supervisor itself is off or failing, and when a goal's sweep cannot finish, since either means the list below may be
// missing something. Nothing when both are well. No event says that a pass did not run, so the card does not either.

// What is wrong with the supervisor, as sentences; empty when nothing is.
export function supervisorTrouble(state: SupervisorState): string[] {
  if (state.every_seconds === 0) return ["The Task Manager is turned off (MH_SUPERVISOR_SECONDS is 0): nothing checks that tasks are still moving."];
  return (state.last_pass?.errors ?? []).map((error) => `The Task Manager could not check a task: ${error}`);
}

export function SupervisorHealth() {
  const { data: state, error: failed, more } = useData(api.supervisor());
  const down = useOutside();
  const readsLogs = useAccess().reads("logs");
  // The supervisor is what finds the tasks that need someone: when it cannot be read, the list may be missing some.
  if (failed) return <ReadFailed what="how the Task Manager is doing, so the list below may be missing something" error={failed} more={more} />;
  if (!state) return null;
  const trouble = supervisorTrouble(state);
  const sweeps = Object.entries(state.sweeps_failing ?? {});
  // The server says a failed pass, and when the next one comes (said.py).
  const failedPass = state.every_seconds !== 0 && !!state.last_pass?.error;
  if (!trouble.length && !sweeps.length && !failedPass) return null;
  return (
    <Notice tone="warning" icon={<IconAlertTriangle size={18} />} mb="md" title="This list may be missing something" data-testid="supervisor-health" action={readsLogs ? <Anchor component={Link} to="/sysadmin/logs" size="sm">Open the Logs page</Anchor> : { none: "elsewhere" }}>
      <List size="sm" spacing={2}>
        {failedPass && <List.Item key="pass-failed"><Said served={state.said} raw={state.last_pass?.error} /></List.Item>}
        {trouble.map((line) => <List.Item key={line}>{line}</List.Item>)}
        {sweeps.map(([goalId, sweep]) => (
          <List.Item key={goalId}>
            The planner's regular check of goal <Anchor component={Link} to={`/goals/${goalId}`} ff="monospace" size="sm">{goalId}</Anchor> could not finish: {sweep.errors.join("; ")}
          </List.Item>
        ))}
      </List>
      {down.length > 0 && (
        <Text size="sm" mt={4} data-testid="supervisor-outside">
          {down.map((d) => d.name).join(" and ")} {down.length === 1 ? "is" : "are"} down now, so a check that needs {down.length === 1 ? "it" : "them"} cannot finish.
        </Text>
      )}
      <Text size="sm" c="dimmed" mt={4}>An admin can find the cause in the planner's log on the Logs page. Until the planner's check works again, a goal it could not check takes in no new issues and ends no tasks.</Text>
    </Notice>
  );
}
