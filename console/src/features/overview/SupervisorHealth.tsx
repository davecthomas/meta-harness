import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Alert, Anchor, List, Text } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import { api } from "../../api";
import type { SupervisorState } from "../tasks/api";
import { errorText, ReadFailed } from "../../components/ReadFailed";
import { useOutside } from "../../components/Outside";
import { Said } from "../../components/Said";

// The Needs you list is the supervisor's: what it found an operator to have. So the Overview says when the
// supervisor itself is not keeping up (off, late, or failing), and when a goal's sweep cannot finish, since
// either means the list below may be missing something. Nothing when both are well.

// What is wrong with the supervisor, as sentences; empty when nothing is.
export function supervisorTrouble(state: SupervisorState, now = Date.now()): string[] {
  const trouble: string[] = [];
  const pass = state.last_pass;
  if (state.every_seconds === 0) return ["The Task Manager is turned off (MH_SUPERVISOR_SECONDS is 0): nothing checks that tasks are still moving."];
  // Whether it is late is the planner's to say (late); the minutes are only said.
  const at = pass?.at ? Date.parse(pass.at) : NaN;
  if (state.late && (!pass || Number.isNaN(at))) trouble.push("The Task Manager has not finished checking the tasks yet.");
  else if (state.late) trouble.push(`The Task Manager last finished checking the tasks ${Math.round((now - at) / 60000)} minutes ago. It should check every ${state.every_seconds} seconds.`);
  for (const error of pass?.errors ?? []) trouble.push(`It could not look at a task: ${error}`);
  return trouble;
}

export function SupervisorHealth() {
  const [state, setState] = useState<SupervisorState | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const down = useOutside();
  useEffect(() => {
    const load = () =>
      api.supervisor().then(
        (read) => {
          setState(read);
          setFailed(null);
        },
        (err) => setFailed(errorText(err)),
      );
    void load();
    const timer = setInterval(load, 60_000);
    return () => clearInterval(timer);
  }, []);
  // The supervisor is what finds the tasks that need someone: when it cannot be read, the list may be missing some.
  if (failed) return <ReadFailed what="how the Task Manager is doing, so the list below may be missing something" error={failed} />;
  if (!state) return null;
  const trouble = supervisorTrouble(state);
  const sweeps = Object.entries(state.sweeps_failing ?? {});
  // The server says a failed pass, and when the next one comes (said.py).
  const failedPass = state.every_seconds !== 0 && !!state.last_pass?.error;
  if (!trouble.length && !sweeps.length && !failedPass) return null;
  return (
    <Alert color="yellow" icon={<IconAlertTriangle size={18} />} mb="md" title="This list may be missing something" data-testid="supervisor-health">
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
          {down.map((d) => d.name).join(" and ")} {down.length === 1 ? "is" : "are"} down now, so a check that needs {down.length === 1 ? "it" : "them"} cannot finish. The notice at the top of the page says more.
        </Text>
      )}
      <Text size="sm" c="dimmed" mt={4}>An admin can find the cause in the planner's log on the Logs page. Until the planner's check works again, a goal it could not check takes in no new issues and ends no tasks.</Text>
    </Alert>
  );
}
