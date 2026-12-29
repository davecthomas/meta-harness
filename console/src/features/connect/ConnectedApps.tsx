import { Code, Group, Loader, Paper, Stack, Text, Title } from "@mantine/core";
import { api, type UserSettings } from "../../api";
import type { Run } from "../../action";
import { ConfirmButton } from "../../components/ConfirmButton";
import { InlineField } from "../../components/InlineField";
import { Refreshing } from "../../components/Refreshing";
import { CopyId } from "../../components/TaskName";
import { ErrorAlert } from "../../components/ui";
import { useData } from "../../data";
import { dateTime } from "../../display";
import type { ConnectedApp } from "./api";

// The AI apps the person connected, on their Settings page: each with when it connected and was last used and
// the way to disconnect it, whether an app may act on goals that merge themselves, then the address an app is given to
// connect. Disconnecting ends the app's access at once (planner/connections.py).
export function ConnectedApps({ mayMerge, save }: {
  // The person's setting for all their apps, which the apps' tools hold (edge/connect_goals.py).
  mayMerge: boolean;
  // Saves one change to the person's settings, its send through the field's `run`.
  save: (change: (s: UserSettings) => UserSettings, run: Run) => Promise<void>;
}) {
  const { data: found, error, more, refreshing } = useData(api.connectedApps());
  // The edge says where an app connects (edge/connect_oauth.py, `addresses`): an app refuses to sign in at any other
  // address, and the console may be open at a second one. It names none on a local stack, where it is this one.
  const config = useData(api.authConfig());
  const address = config.data || config.error ? config.data?.mcp_address ?? `${window.location.origin}/mcp` : null;
  const apps = found?.connections ?? null;
  return (
    <Paper p="md" withBorder maw={720} mb="lg" id="connected-apps" data-testid="connected-apps">
      <Group gap="xs" mb="sm">
        <Title order={2} size="h4">Connected apps</Title>
        <Refreshing on={refreshing} />
      </Group>
      <Text size="sm" c="dimmed" mb="md">An AI app you connect, such as Claude, can see your repos, goals and plans. It can create goals for you, and change and approve their plans.</Text>
      <ErrorAlert error={error} more={more} />
      {!found && !error && <Loader size="sm" />}
      {apps?.length === 0 && <Text size="sm" mb="md" data-testid="connected-apps-none">No app is connected.</Text>}
      {apps && apps.length > 0 && (
        <Stack gap="xs" mb="md">
          {apps.map((app) => <Connected key={app.id} app={app} />)}
        </Stack>
      )}
      <Stack gap={2} mb="md" data-testid="apps-may-merge">
        <InlineField
          kind="switch"
          label="Goals that merge themselves"
          switchLabel="Let connected apps create and approve goals that merge themselves"
          value={mayMerge}
          showSaved
          onCommit={(on, run) => save((s) => ({ ...s, apps_may_merge: on }), run)}
        />
        <Text size="xs" c="dimmed">These are Assertive and YOLO goals. Code an app asks for can then merge, and deploy where a merge deploys, with nobody asked. Each goal still needs a budget.</Text>
      </Stack>
      <Text size="sm" mb={6} data-testid="connected-apps-how">To connect an app, add this address to it as an MCP server. The app then opens Muxxy, where you allow it.</Text>
      {address ? (
        <Group gap={6}>
          <Code data-testid="mcp-address">{address}</Code>
          <CopyId id={address} what="the address" />
        </Group>
      ) : <Loader size="sm" />}
    </Paper>
  );
}

// One connected app, with the button that disconnects it. The button asks first: the app stops working at once.
function Connected({ app }: { app: ConnectedApp }) {
  return (
    <Group justify="space-between" wrap="wrap" gap="sm" data-testid={`connected-app-${app.id}`}>
      <Stack gap={0}>
        <Text size="sm" fw={600}>{app.app}</Text>
        <Text size="xs" c="dimmed">
          Connected {dateTime(app.created_at)}. {app.last_used_at ? `Last used ${dateTime(app.last_used_at)}.` : "Not used yet."}
        </Text>
      </Stack>
      <ConfirmButton
        size="xs"
        variant="default"
        color="red"
        label="Disconnect"
        aria-label={`Disconnect ${app.app}`}
        title={`Disconnect ${app.app}?`}
        says={`${app.app} can no longer see your repos, goals and plans, create goals or approve plans. To use it with Muxxy again, connect it again.`}
        onConfirm={(run) => run(api.disconnectApp(app.id))}
      />
    </Group>
  );
}
