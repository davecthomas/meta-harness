import { Badge, Group, Stack, Text } from "@mantine/core";
import { IconBrandGithub } from "@tabler/icons-react";
import { api, type Goal } from "../../api";
import { ErrorAlert } from "../../components/ui";
import { ConnectButton } from "../github/GitHubConnect";
import { heldBy, WaitsOnOutside } from "../../components/Outside";
import { READS_AGAIN, useData } from "../../data";
import { CommandButton } from "../../components/CommandButton";
import { GOAL } from "./goalCommands";

// Whose GitHub access the goal uses, from GET /v1/goals/{id}/acts-as.
export interface ActsAsShown {
  acts_as: string | null;
  login: string | null;
  state: "connected" | "broken" | "none" | null;
  mine: boolean;
  can_take: boolean;
}

// The goal page's row for whose GitHub access the goal uses: the operator's account its pull requests come
// from, or the GitHub App. A connection that no longer works says so, with the button that fixes it. Another
// operator with a connection can take the goal over.
export function ActsAs({ goal, readOnly }: { goal: Goal; readOnly: boolean }) {
  // A takeover answers whose access the goal now uses, and the store shows it at once (features/github/api.ts).
  // A read that failed is read again by the store, so the row says when rather than asking for a reload.
  const { data: found, error: unread } = useData(api.goalActsAs(goal.id));
  if (!found) return unread ? <ErrorAlert error={unread} next={READS_AGAIN} /> : <Text size="sm" c="dimmed">Reading…</Text>;
  // While an outside system holds the goal, a connection that does not answer is that system's doing: the
  // goal says what it waits on, and nobody is sent to reconnect an account that is fine.
  const system = heldBy(goal);
  const stopped = !system && found.acts_as !== null && found.state !== "connected";
  return (
    <Stack gap={6} data-testid="acts-as">
      <Group gap="xs" wrap="wrap">
        <IconBrandGithub size={16} />
        {found.acts_as === null ? (
          <Text size="sm">The Muxxy GitHub App</Text>
        ) : (
          <Text size="sm"><b>{found.login ?? found.acts_as}</b>{found.mine ? " (you)" : ""}</Text>
        )}
        {stopped && <Badge variant="light" color="red" tt="none" radius="sm">{found.state === "broken" ? "GitHub refused the connection" : "Disconnected"}</Badge>}
        {/* Busy from the press until the row shows the new account, and a refusal shows under it (action.ts). */}
        {!readOnly && found.can_take && <CommandButton command={GOAL.act_as_me} given={{ goal: goal.id }} size="compact-xs" variant="default" doing="Taking over…" />}
      </Group>
      <Text size="xs" c="dimmed">
        {found.acts_as === null
          ? "Its pull requests come from the app, and it works only in repos the app is installed on."
          : "Its clones, pushes and pull requests use this account's access."}
      </Text>
      {system && <WaitsOnOutside system={system} size="xs" />}
      {stopped && (
        <Stack gap={4}>
          <Text size="sm" c="red">The goal will stop the next time it needs GitHub.{found.mine ? " Reconnect to carry on." : ` Its owner can reconnect in Settings${!readOnly && found.can_take ? ", or you can take it over" : ""}.`}</Text>
          {found.mine && <ConnectButton label="Reconnect GitHub" size="xs" />}
        </Stack>
      )}
    </Stack>
  );
}
